"""Regression coverage for the R02 preflight and default Node dependency drift."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from olympus.core.contracts import (
    ApprovalDecision,
    ApprovalRecord,
    ApprovalTarget,
    DeliverableKind,
    DeliveryCheck,
    DesignSpec,
    GoalSpec,
    RequirementItem,
    RunStatus,
    TaskPlan,
    TaskStatus,
)
from olympus.core.control import RunControl
from olympus.core.dag import PlanValidationError, delivery_coverage_issues, validate_plan
from olympus.core.store import RunStore
from olympus.graph.engine import GraphPaused
from olympus.graph.loader import WorkflowRuntime, _node_execute
from olympus.providers.base import LLMResponse, MockLLMProvider
from olympus.stages.align import AlignStage
from olympus.stages.orchestrate import OrchestrateStage
from olympus.stages.technology_stack import technology_stack_check
from olympus.stages.verify_product import verify_product_delivery


def _product() -> tuple[GoalSpec, DesignSpec, TaskPlan]:
    spec = GoalSpec(
        goal="小黑书", deliverable_kind=DeliverableKind.WEB_APP,
        requirements=[
            RequirementItem(
                id=f"R{i:02}", description=f"Feature {i}",
                acceptance_criteria=[f"Journey {n}" for n in range(1, count + 1)],
            )
            for i, count in enumerate([4, 4, 4, 3, 3, 3, 3], 1)
        ],
    )
    design = DesignSpec.model_validate({
        "spec_id": spec.spec_id, "spec_hash": spec.content_hash,
        "architecture_summary": "一个 Node.js 24 进程通过 Express 提供 Vue 3 响应式中文界面。",
        "modules": [{"id": "web", "name": "社区", "responsibility": "渲染页面",
                     "requirement_refs": ["R01"], "target_paths": ["src/"]}],
    })
    plan = TaskPlan.model_validate({
        "spec_id": spec.spec_id, "spec_hash": spec.content_hash,
        "design_id": design.design_id, "design_hash": design.content_hash,
        "tasks": [{
            "task_id": "T1", "title": "社区", "objective": "使用 Vue 3、TypeScript、Vite 和 SQLite",
            "requirement_refs": [r.id for r in spec.requirements], "write_scope": ["src/"],
            "acceptance_checks": [
                {"id": "C1", "kind": "command", "command": "npm test", "description": "unit"}
            ],
        }],
        "delivery_checks": [
            DeliveryCheck(requirement_id=r.id, criterion_index=i, command=f"npm run {r.id}-{i}")
            for r in spec.requirements for i in range(1, len(r.acceptance_criteria) + 1)
        ],
    })
    return spec, design, plan


def test_missing_criterion_cannot_be_hidden_by_equal_totals() -> None:
    spec, _, plan = _product()
    assert not validate_plan(plan, spec)
    assert not delivery_coverage_issues(plan, spec)
    stale = plan.model_copy(update={"spec_hash": "stale"})
    assert any("spec_hash" in issue for issue in delivery_coverage_issues(stale, spec))
    for replacement, problem in [
        (plan.delivery_checks[0], "Duplicate"),
        (plan.delivery_checks[-1].model_copy(update={"criterion_index": 4}), "unknown"),
    ]:
        broken = plan.model_copy(update={"delivery_checks": [
            *plan.delivery_checks[:-1], replacement,
        ]})
        errors = validate_plan(broken, spec)
        assert any(problem in e for e in errors)
        assert any("23/24" in e and "R07#3" in e for e in errors)


@pytest.mark.parametrize("workflow", ["full_sdlc_tdd", "full_sdlc_tdd_review"])
@pytest.mark.parametrize("covered", [0, 23])
def test_preflight_blocks_approval_and_legacy_resume_before_leasing(
    tmp_path: Path, workflow: str, covered: int,
) -> None:
    spec, _, plan = _product()
    plan = plan.model_copy(update={
        "design_id": None, "design_hash": None, "delivery_checks": plan.delivery_checks[:covered],
    })
    store = RunStore(tmp_path / "test.db")
    rid = store.create_run(title="R02", workflow_name=workflow)
    store.save_spec(rid, spec)
    provider = MockLLMProvider()
    AlignStage(store=store, provider=provider, workspace_root=tmp_path).confirm_spec(run_id=rid)
    store.save_plan(rid, plan)
    control = RunControl(store)
    for op in (None, "approve"):
        with pytest.raises(PlanValidationError, match=rf"{covered}/24.*R07#3"):
            control.approve_plan(rid, operation_id=op)
    assert not store.is_approved(
        run_id=rid, target=ApprovalTarget.TASK_PLAN,
        target_id=plan.plan_id, target_hash=plan.content_hash,
    )
    store.record_approval(ApprovalRecord(
        run_id=rid, target=ApprovalTarget.TASK_PLAN, target_id=plan.plan_id,
        target_hash=plan.content_hash, approver="legacy", decision=ApprovalDecision.APPROVED,
    ))
    before = store.get_run(rid)
    stage = OrchestrateStage(store=store, provider=provider, workspace_root=tmp_path)
    with pytest.raises(PlanValidationError, match="R07#3"):
        stage.run_execution(run_id=rid)
    runtime = WorkflowRuntime(
        store=store, workspace_root=tmp_path, artifacts_root=tmp_path, provider=provider,
    )
    with pytest.raises(GraphPaused, match="R07#3") as blocked:
        _node_execute({"run_id": rid, "_runtime": runtime}, {})
    assert blocked.value.state_updates["pause_kind"] == "blocked"
    assert store.get_run(rid)["state_revision"] == before["state_revision"]
    assert not any(e.event_type == "task.leased" for e in store.list_events(rid))


@pytest.mark.parametrize(("workflow", "count", "expected"), [
    ("repo_fast_patch", 1, RunStatus.COMPLETED),
    ("full_sdlc_tdd", 24, RunStatus.AWAITING_HUMAN),
    ("full_sdlc_tdd_review", 24, RunStatus.AWAITING_HUMAN),
])
def test_dispatch_matches_approval_and_rechecks_guards_after_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workflow: str, count: int, expected: RunStatus,
) -> None:
    spec, _, plan = _product()
    plan = plan.model_copy(update={
        "design_id": None, "design_hash": None, "delivery_checks": plan.delivery_checks[:count],
        "tasks": [plan.tasks[0].model_copy(update={"status": TaskStatus.ACCEPTED})],
    })
    store = RunStore(tmp_path / "test.db")
    rid = store.create_run(title="resume", workflow_name=workflow)
    store.save_spec(rid, spec)
    provider = MockLLMProvider()
    AlignStage(store=store, provider=provider, workspace_root=tmp_path).confirm_spec(run_id=rid)
    store.save_plan(rid, plan)
    RunControl(store).approve_plan(rid)
    stage = OrchestrateStage(store=store, provider=provider, workspace_root=tmp_path)
    assert stage._delivery_guards_ok(
        run_id=rid, spec=spec, plan=plan, snap=store.get_run(rid),
    )
    # Simulate a guard invalidated between preflight and final verification.
    monkeypatch.setattr(stage, "_delivery_guards_ok", lambda **_: False)
    assert stage.run_execution(run_id=rid)["status"] == expected


def test_planner_can_correct_missing_key_before_approval(tmp_path: Path) -> None:
    spec, _, plan = _product()
    store = RunStore(tmp_path / "test.db")
    rid = store.create_run(title="R02", workflow_name="full_sdlc_tdd")
    store.save_spec(rid, spec)
    prompts: list[str] = []

    def respond(messages, tools):
        prompts.append("\n".join(m.content for m in messages))
        candidate = plan.model_dump(mode="json")
        if len(prompts) == 1:
            candidate["delivery_checks"].pop()
        return LLMResponse(content=json.dumps(candidate))

    provider = MockLLMProvider(responder=respond)
    AlignStage(store=store, provider=provider, workspace_root=tmp_path).confirm_spec(run_id=rid)
    stage = OrchestrateStage(store=store, provider=provider, workspace_root=tmp_path)
    corrected = stage.propose_plan(run_id=rid, auto_approve=True)
    assert len(prompts) == 2 and "24 delivery_checks" in prompts[0]
    assert "23/24" in prompts[1] and "Missing: R07#3" in prompts[1]
    assert len(corrected.delivery_checks) == 24
    assert sum(e.event_type == "plan.saved" for e in store.list_events(rid)) == 1


def _node_app(root: Path) -> dict:
    (root / "index.html").write_text('<script type="module" src="/main.ts"></script>')
    (root / "main.ts").write_text("import {createApp} from 'vue'\ncreateApp({})")
    (root / "server.js").write_text("const express = require('express')\nexpress().listen(80)")
    return {
        "engines": {"node": "24.x"},
        "scripts": {"start": "node server.js", "build": "vite build"},
        "dependencies": {"express": "^5.1.0", "vue": "^3.5.22"},
        "devDependencies": {"vite": "^7.1.7"},
    }


def test_only_explicit_default_dependencies_and_entries_count(tmp_path: Path) -> None:
    _, design, plan = _product()
    pkg = _node_app(tmp_path)

    def check():
        (tmp_path / "package.json").write_text(json.dumps(pkg))
        return technology_stack_check(tmp_path, design, plan, entrypoint="npm start")

    assert check()["status"] == "passed"
    (tmp_path / "server.js").write_text("import type { Express } from 'express'")
    assert check()["status"] == "unverified"
    (tmp_path / "server.js").write_text("import express from 'express'\nexpress().listen(80)")
    pkg["engines"]["node"] = "20.x"
    result = check()
    assert result["status"] == "failed" and "expected Node.js 24" in result["detail"]
    pkg["engines"]["node"] = "24.x"
    pkg["dependencies"]["vue"] = "^2.7.0"
    result = check()
    assert result["status"] == "failed" and "found major 2" in result["detail"]
    pkg["dependencies"]["vue"] = "^3.5.22"
    pkg["scripts"]["build"] = "node fallback.js"
    (tmp_path / "fallback.js").write_text("// import vite from 'vite'\nimport('vite')")
    assert check()["status"] == "unverified"
    pkg["scripts"]["install:frameworks"] = "npm install --no-save express vue vite"
    del pkg["dependencies"], pkg["devDependencies"]
    result = check()
    assert result["status"] == "failed"
    assert all(f"{name} missing" in result["detail"] for name in ("vue", "express", "vite"))


def test_lockfile_and_unsafe_or_stale_evidence(tmp_path: Path) -> None:
    _, design, plan = _product()
    (tmp_path / "package.json").write_text(json.dumps(_node_app(tmp_path)))

    def check():
        return technology_stack_check(tmp_path, design, plan, entrypoint="npm start")

    lock = tmp_path / "package-lock.json"
    lock.write_text(json.dumps({"packages": {"": {}}}))
    assert check()["status"] == "failed"
    lock.write_text("{")
    assert check()["status"] == "unverified"
    lock.unlink()
    lock.symlink_to(tmp_path / "absent")
    assert check()["status"] == "unverified"
    lock.unlink()
    lock.symlink_to(tmp_path / "package.json")
    assert check()["status"] == "unverified"
    plan = plan.model_copy(update={"design_hash": "stale"})
    assert "binding mismatch" in check()["detail"]


def test_do_not_enforce_optional_or_rejected_frameworks(tmp_path: Path) -> None:
    _, design, plan = _product()
    design = design.model_copy(update={
        "architecture_summary": "可选 Vue 3 或 React。无需 Express。使用原生 JS。"
    })
    plan = plan.model_copy(update={
        "design_hash": design.content_hash,
        "tasks": [plan.tasks[0].model_copy(update={"objective": "不使用 Vite"})],
    })
    check = technology_stack_check(tmp_path, design, plan, entrypoint=None)
    assert check["status"] == "skipped"


def test_runtime_requires_a_direct_dependency_and_checks_locked_major(tmp_path: Path) -> None:
    _, design, plan = _product()
    pkg = _node_app(tmp_path)
    pkg["devDependencies"]["express"] = pkg["dependencies"].pop("express")
    (tmp_path / "package.json").write_text(json.dumps(pkg))
    result = technology_stack_check(tmp_path, design, plan, entrypoint="npm start")
    assert result["status"] == "failed" and "express missing" in result["detail"]

    (tmp_path / "package.json").write_text(json.dumps(_node_app(tmp_path)))
    (tmp_path / "package-lock.json").write_text(json.dumps({"packages": {
        "node_modules/express": {"version": "5.1.0"},
        "node_modules/vue": {"version": "2.7.0"},
        "node_modules/vite": {"version": "7.1.7"},
    }}))
    result = technology_stack_check(tmp_path, design, plan, entrypoint="npm start")
    assert result["status"] == "failed" and "expected vue 3" in result["detail"]

    lock = tmp_path / "package-lock.json"
    data = json.loads(lock.read_text())
    data["packages"]["node_modules/vue"]["version"] = "3.5.22"
    data["packages"]["node_modules/express"]["dev"] = True
    lock.write_text(json.dumps(data))
    result = technology_stack_check(tmp_path, design, plan, entrypoint="npm start")
    assert result["status"] == "failed" and "express is dev-only" in result["detail"]


def test_extensionless_react_directory_import(tmp_path: Path) -> None:
    _, design, plan = _product()
    design = design.model_copy(update={"architecture_summary": "Use React 19."})
    plan = plan.model_copy(update={
        "design_hash": design.content_hash,
        "tasks": [plan.tasks[0].model_copy(update={"objective": "Render the UI"})],
    })
    (tmp_path / "package.json").write_text('{"dependencies":{"react":"^19.0.0"}}')
    (tmp_path / "index.html").write_text('<script type="module" src="/main.jsx"></script>')
    (tmp_path / "main.jsx").write_text("import App from './App'")
    (tmp_path / "App").mkdir()
    (tmp_path / "App" / "index.tsx").write_text("import React from 'react'")
    assert technology_stack_check(tmp_path, design, plan, entrypoint=None)["status"] == "passed"


def test_entry_imports_stay_inside_delivery(tmp_path: Path) -> None:
    _, design, plan = _product()
    root = tmp_path / "delivery"
    root.mkdir()
    (root / "package.json").write_text(json.dumps(_node_app(root)))
    (root / "main.ts").write_text("import App from './views/App'")
    (root / "views").mkdir()
    app = root / "views" / "App.tsx"
    app.write_text("import '../shared/page.jsx'")
    (root / "shared").mkdir()
    (root / "shared" / "page.jsx").write_text("import {createApp} from 'vue'")

    def status():
        return technology_stack_check(root, design, plan, entrypoint="npm start")["status"]

    assert status() == "passed"
    (root / "views" / "App.vue").write_text("<script setup>import Vue from 'vue'</script>")
    assert status() == "unverified"  # Ambiguous .tsx and .vue resolutions.
    (root / "main.ts").write_text("import App from './views/App.vue'")
    assert status() == "passed"
    (root / "main.ts").write_text("import App from './views/App.tsx'")
    outside = tmp_path / "outside.js"
    outside.write_text("import {createApp} from 'vue'")
    app.write_text("import '../../outside.js'")
    assert status() == "unverified"
    app.write_text("import '../redirect'")
    (root / "redirect.js").symlink_to(outside)
    assert status() == "unverified"


@pytest.mark.parametrize(("summary", "expected"), [
    ("使用 Express 和 Vue 3（无需 Redis）", "failed"),
    ("Use Express and Vue 3 (no Redis)", "failed"),
    ("Use Express and Vue 3 without Redis", "failed"),
    ("Use badges to express status and react to changes.", "skipped"),
    ("Express (optional) or native HTTP.", "skipped"),
    ("Use Vue 3 (or React).", "skipped"),
])
def test_qualifiers_and_english_verbs(tmp_path: Path, summary: str, expected: str) -> None:
    _, design, plan = _product()
    design = design.model_copy(update={"architecture_summary": summary})
    plan = plan.model_copy(update={
        "design_hash": design.content_hash,
        "tasks": [plan.tasks[0].model_copy(update={"objective": "Render the UI"})],
    })
    (tmp_path / "package.json").write_text("{}")
    result = technology_stack_check(tmp_path, design, plan, entrypoint=None)
    assert result["status"] == expected
    if expected == "failed":
        assert "vue missing" in result["detail"] and "express missing" in result["detail"]


def test_healthy_rest_api_cannot_hide_a_missing_express_dependency(tmp_path: Path) -> None:
    spec, design, plan = _product()
    spec = spec.model_copy(update={"deliverable_kind": DeliverableKind.REST_API})
    design = design.model_copy(update={
        "spec_hash": spec.content_hash, "architecture_summary": "Use Express for the REST API.",
    })
    plan = plan.model_copy(update={
        "spec_hash": spec.content_hash, "design_hash": design.content_hash, "delivery_checks": [],
        "tasks": [plan.tasks[0].model_copy(update={"objective": "Serve the API"})],
    })
    repo = tmp_path / "repo"
    repo.mkdir()
    overlay = tmp_path / "run" / "accepted_overlay"
    overlay.mkdir(parents=True)
    (overlay / "package.json").write_text("{}")
    (overlay / "app.py").write_text("""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

ThreadingHTTPServer(('127.0.0.1', int(os.environ['PORT'])), Handler).serve_forever()
""")
    result = verify_product_delivery(
        spec=spec, plan=plan, design=design, workspace_root=repo, overlay_dir=overlay,
        run_dir=overlay.parent, sandbox_root=tmp_path / "sandboxes", boot_timeout_seconds=8,
    )
    checks = {check["name"]: check for check in result.checks}
    for boot in (1, 2):
        assert checks[f"primary-surface-{boot}"]["status"] == "passed"
    assert not result.passed and checks["technology_stack"]["status"] == "failed"
    assert "express missing" in checks["technology_stack"]["detail"]

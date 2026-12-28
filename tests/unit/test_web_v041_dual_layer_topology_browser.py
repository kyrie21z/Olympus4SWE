"""Playwright end-to-end visual & interaction tests for v0.4.1 dual-layer topology.

Verifies on a real isolated backend + Chromium browser (1440x900, light & dark):
1. L2 Dual-Layer In-Flight topology: solid completed/running workers + dashed soft-plan
   steps + deterministic tail fences (Test-Diff & Argus + L0 Delivery) + first-screen
   dg-inspector visibility + dashed node inspector metadata.
2. Dynamic replanning & in-place materialization: historical solid facts 100% preserved,
   materialized step deduplicated in place with `plan_step_id` attribution.
3. No-`update_plan` graceful fallback: tail physical fences automatically mounted with
   zero errors and zero false green.
4. Zeus main screen handoff progress card: synced `plan_progress` strip displaying
   completed facts, running facts, planned remaining (with verify fence), and next step.
"""

from __future__ import annotations

import importlib
import os
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from olympus.core.contracts import (
    BudgetPolicy,
    DelegationRecord,
    ProjectRecord,
    RunMode,
    RunStatus,
    WorkerRecord,
    utc_now,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.session.worker_orchestrator import WorkerOrchestrator
from olympus.web.server import AriadneApp, create_fastapi_app

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


def _start_server(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "workspace"
    repo.mkdir(parents=True, exist_ok=True)
    olympus_home = tmp_path / "olympus-home"
    store = RunStore(repo / ".olympus" / "state.db")
    app = AriadneApp(
        store=store,
        workspace_root=repo,
        olympus_home=olympus_home,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            create_fastapi_app(app),
            host="127.0.0.1",
            port=0,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn server did not start within 10s")
        time.sleep(0.01)
    assert server.servers
    port = server.servers[0].sockets[0].getsockname()[1]
    return {
        "app": app,
        "store": store,
        "repo": repo,
        "olympus_home": olympus_home,
        "url": f"http://127.0.0.1:{port}",
        "server": server,
        "thread": thread,
    }


def _stop_server(ctx: dict[str, Any]) -> None:
    ctx["server"].should_exit = True
    ctx["thread"].join(timeout=10.0)


@pytest.fixture
def browser():
    with playwright.sync_playwright() as runtime:
        chrome_path = os.environ.get("CHROME_PATH")
        if chrome_path:
            launched = runtime.chromium.launch(executable_path=chrome_path)
        else:
            try:
                launched = runtime.chromium.launch()
            except playwright.Error:
                if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1":
                    raise
                existing = sorted(
                    Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux*/chrome")
                )
                if not existing:
                    raise
                launched = runtime.chromium.launch(executable_path=str(existing[-1]))
        try:
            yield launched
        finally:
            launched.close()


def _attach_error_collectors(page: Any) -> tuple[list[str], list[str]]:
    console_errors: list[str] = []
    bad_responses: list[str] = []

    def _on_console(msg: Any) -> None:
        if msg.type == "error":
            console_errors.append(msg.text)

    def _on_pageerror(err: Any) -> None:
        console_errors.append(f"pageerror: {err}")

    def _on_response(resp: Any) -> None:
        if resp.status >= 400:
            bad_responses.append(f"{resp.status} {resp.url}")

    page.on("console", _on_console)
    page.on("pageerror", _on_pageerror)
    page.on("response", _on_response)
    return console_errors, bad_responses


def _set_theme(page: Any, theme: str) -> None:
    page.evaluate(
        """(t) => {
            document.documentElement.dataset.theme = t;
            document.documentElement.classList.toggle("dark", t === "dark");
            localStorage.setItem("ariadne.theme", t);
        }""",
        theme,
    )
    page.wait_for_timeout(160)


def _capture_dir() -> Path | None:
    raw = os.environ.get("OLYMPUS_CAPTURE_V041_DIR", "").strip()
    if not raw:
        return None
    target = Path(raw)
    target.mkdir(parents=True, exist_ok=True)
    return target


def test_v041_dual_layer_topology_l2_inflight_replan_fallback_and_zeus_card(
    tmp_path: Path, browser: Any
) -> None:
    ctx = _start_server(tmp_path)
    capture_dir = _capture_dir()
    try:
        store: RunStore = ctx["store"]
        repo: Path = ctx["repo"]
        olympus_home: Path = ctx["olympus_home"]
        now = utc_now()
        orch = WorkerOrchestrator(
            store=store, workspace_root=repo, state_dir=repo / ".olympus"
        )

        # ── Scenario 1: Dual-Layer In-Flight (Light & Dark) ─────────────
        run_inflight = "orch-v041-inflight"
        store.create_run(
            run_id=run_inflight,
            title="双态动态拓扑 · 支付对账模块升级",
            mode=RunMode.EXECUTION,
            workflow_name="hermes_orchestrator",
            workspace_root=str(repo),
            budget_policy=BudgetPolicy(max_llm_calls=40),
        )
        store.set_run_status(
            run_inflight, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator"
        )
        store.append_event(
            run_id=run_inflight,
            stage="orchestrate",
            event_type="graph.input_recorded",
            actor="zeus",
            payload={"raw_input": "升级支付对账接口、补齐前端进度拓扑并完成独立验货"},
        )
        orch.update_plan(
            [
                {
                    "id": "step-discover",
                    "label": "梳理对账流水接口与幂等键",
                    "phase": "discover",
                    "status": "done",
                },
                {
                    "id": "step-backend",
                    "label": "实现幂等对账 API 与 SQLite 迁移",
                    "phase": "implement",
                    "status": "in_progress",
                    "depends_on": ["step-discover"],
                },
                {
                    "id": "step-frontend",
                    "label": "前端对账明细抽屉与状态筛选",
                    "phase": "implement",
                    "status": "pending",
                    "depends_on": ["step-backend"],
                },
            ],
            thread_id="hth-v041-1",
            run_id=run_inflight,
            summary="拆解为 3 步并行/串行实现 + 尾端独立验货护栏",
        )
        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-disc-1",
                thread_id="hth-v041-1",
                run_id=run_inflight,
                delegation_id="del-v041-1",
                title="梳理对账流水接口与幂等键",
                worker_role="explorer",
                status="completed",
                driver_name="pi",
                model="gemini-4-neon",
                steps_taken=4,
                input_tokens=1800,
                output_tokens=540,
                plan_step_id="step-discover",
                final_summary="已定位 ledger_entries 索引与重复回调入口。",
                last_action="read_file · src/billing/reconcile.py",
                created_at=now - timedelta(seconds=90),
                updated_at=now - timedelta(seconds=50),
                finished_at=now - timedelta(seconds=50),
                last_activity_at=now - timedelta(seconds=50),
            )
        )
        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-be-2",
                thread_id="hth-v041-1",
                run_id=run_inflight,
                delegation_id="del-v041-1",
                title="实现幂等对账 API 与 SQLite 迁移",
                worker_role="builder",
                status="running",
                driver_name="pi",
                model="gemini-4-neon",
                steps_taken=5,
                input_tokens=3200,
                output_tokens=1100,
                plan_step_id="step-backend",
                changed_files=["src/billing/reconcile.py", "src/billing/store.py"],
                final_summary="",
                last_action="edit_file · src/billing/reconcile.py",
                created_at=now - timedelta(seconds=45),
                updated_at=now - timedelta(seconds=5),
                last_activity_at=now - timedelta(seconds=5),
            )
        )
        store.append_event(
            run_id=run_inflight,
            stage="orchestrate",
            event_type="hermes.worker_spawned",
            actor="hermes",
            payload={
                "worker_id": "wrk-be-2",
                "worker_role": "builder",
                "title": "实现幂等对账 API 与 SQLite 迁移",
                "plan_step_id": "step-backend",
            },
        )
        store.record_external_llm_usage(
            run_inflight,
            actor="hermes_worker:builder:wrk-be-2",
            purpose="build",
            input_tokens=3200,
            output_tokens=1100,
        )

        # ── Scenario 2: Replanned + In-Place Materialized ───────────────
        run_replan = "orch-v041-replan"
        store.create_run(
            run_id=run_replan,
            title="动态变轨原地充血验证",
            mode=RunMode.EXECUTION,
            workflow_name="hermes_orchestrator",
            workspace_root=str(repo),
            budget_policy=BudgetPolicy(max_llm_calls=40),
        )
        store.set_run_status(
            run_replan, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator"
        )
        orch.update_plan(
            [
                {"id": "old-probe", "label": "旧版探针脚本", "phase": "discover", "status": "done"},
                {
                    "id": "step-api",
                    "label": "实现后端契约",
                    "phase": "implement",
                    "status": "pending",
                },
                {
                    "id": "step-ui",
                    "label": "实现前端双态画布",
                    "phase": "implement",
                    "status": "pending",
                },
            ],
            thread_id="hth-v041-2",
            run_id=run_replan,
            summary="初始三步计划",
        )
        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-old-probe",
                thread_id="hth-v041-2",
                run_id=run_replan,
                title="旧版探针脚本",
                worker_role="explorer",
                status="completed",
                driver_name="pi",
                model="gemini-4-neon",
                steps_taken=3,
                input_tokens=900,
                output_tokens=300,
                plan_step_id="old-probe",
                final_summary="历史实线已完成，后续变轨不可抹除。",
                created_at=now - timedelta(seconds=120),
                updated_at=now - timedelta(seconds=80),
                finished_at=now - timedelta(seconds=80),
            )
        )
        # Replan drops old-probe and adds step-polish; step-api & step-ui materialize into workers
        orch.update_plan(
            [
                {"id": "step-api", "label": "实现后端契约", "phase": "implement", "status": "done"},
                {
                    "id": "step-ui",
                    "label": "实现前端双态画布",
                    "phase": "implement",
                    "status": "in_progress",
                    "depends_on": ["step-api"],
                },
                {
                    "id": "step-polish",
                    "label": "补齐暗黑主题对比度微调",
                    "phase": "verify",
                    "status": "pending",
                    "depends_on": ["step-ui"],
                },
            ],
            thread_id="hth-v041-2",
            run_id=run_replan,
            summary="变轨：移除已废弃探针，追加主题微调步骤",
        )
        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-api-mat",
                thread_id="hth-v041-2",
                run_id=run_replan,
                title="实现后端契约",
                worker_role="builder",
                status="completed",
                driver_name="pi",
                model="gemini-4-neon",
                steps_taken=6,
                input_tokens=2100,
                output_tokens=700,
                plan_step_id="step-api",
                changed_files=["src/olympus/web/projection.py"],
                final_summary="后端双态投影与单测已落盘。",
                created_at=now - timedelta(seconds=70),
                updated_at=now - timedelta(seconds=35),
                finished_at=now - timedelta(seconds=35),
            )
        )
        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-ui-mat",
                thread_id="hth-v041-2",
                run_id=run_replan,
                title="实现前端双态画布",
                worker_role="builder",
                status="running",
                driver_name="pi",
                model="gemini-4-neon",
                steps_taken=4,
                input_tokens=1900,
                output_tokens=640,
                plan_step_id="step-ui",
                last_action="edit_file · web/src/components/DynamicExecutionGraph.tsx",
                created_at=now - timedelta(seconds=30),
                updated_at=now - timedelta(seconds=3),
            )
        )

        # ── Scenario 3: No update_plan Graceful Fallback ────────────────
        run_fallback = "orch-v041-noplan"
        store.create_run(
            run_id=run_fallback,
            title="无软计划优雅退化验证",
            mode=RunMode.EXECUTION,
            workflow_name="hermes_orchestrator",
            workspace_root=str(repo),
            budget_policy=BudgetPolicy(max_llm_calls=40),
        )
        store.set_run_status(
            run_fallback, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator"
        )
        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-solo-1",
                thread_id="hth-v041-3",
                run_id=run_fallback,
                title="修复登录 Token 刷新竞态",
                worker_role="builder",
                status="running",
                driver_name="pi",
                model="gemini-4-neon",
                steps_taken=3,
                input_tokens=1100,
                output_tokens=380,
                last_action="pytest tests/test_auth.py",
                created_at=now - timedelta(seconds=25),
                updated_at=now - timedelta(seconds=4),
            )
        )

        # ── Scenario 4: Zeus Main Screen Progress Card ──────────────────
        proj_root = tmp_path / "blacknote-repo"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = olympus_home / "projects" / "blacknote-v2"
        proj_state_dir.mkdir(parents=True, exist_ok=True)
        proj_store = RunStore(proj_state_dir / "olympus.db")
        zeus_run_id = "orch-v041-zeus-card"
        proj_store.create_run(
            run_id=zeus_run_id,
            title="BlackNote 双态进度联动",
            mode=RunMode.EXECUTION,
            workflow_name="hermes_orchestrator",
            workspace_root=str(proj_root),
            budget_policy=BudgetPolicy(max_llm_calls=40),
        )
        proj_store.set_run_status(
            zeus_run_id, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator"
        )
        proj_orch = WorkerOrchestrator(
            store=proj_store, workspace_root=proj_root, state_dir=proj_state_dir
        )
        proj_orch.update_plan(
            [
                {"id": "z-1", "label": "梳理数据表结构", "phase": "discover", "status": "done"},
                {"id": "z-2", "label": "实现导出接口", "phase": "implement", "status": "done"},
                {
                    "id": "z-3",
                    "label": "前端交互与样式联调",
                    "phase": "implement",
                    "status": "in_progress",
                },
            ],
            thread_id="hth-zeus-card",
            run_id=zeus_run_id,
            delegation_id="del-zeus-card",
        )
        for wid, title, st, step_id, secs in [
            ("wrk-z-1", "梳理数据表结构", "completed", "z-1", 90),
            ("wrk-z-2", "实现导出接口", "completed", "z-2", 55),
            ("wrk-z-3", "前端交互与样式联调", "running", "z-3", 12),
        ]:
            proj_store.create_hermes_worker(
                WorkerRecord(
                    worker_id=wid,
                    thread_id="hth-zeus-card",
                    run_id=zeus_run_id,
                    delegation_id="del-zeus-card",
                    title=title,
                    worker_role="builder",
                    status=st,
                    driver_name="pi",
                    model="gemini-4-neon",
                    steps_taken=4,
                    plan_step_id=step_id,
                    last_action="edit_file · web/src/components/DynamicExecutionGraph.tsx",
                    created_at=now - timedelta(seconds=secs),
                    updated_at=now - timedelta(seconds=max(1, secs - 20)),
                    finished_at=(now - timedelta(seconds=secs - 20)) if st == "completed" else None,
                )
            )

        global_store = GlobalStore(olympus_home / "global.db")
        project = ProjectRecord(
            project_id="proj-bn",
            slug="blacknote-v2",
            name="BlackNote v2",
            root_path=str(proj_root),
            state_dir=str(proj_state_dir),
            context_path=str(proj_state_dir / "context.md"),
        )
        global_store.create_project(project)
        thread = global_store.get_or_create_zeus_thread(
            thread_id="zeus-v041-progress",
            title="BlackNote 双态进度同步",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="为 BlackNote v2 补齐双态进度拓扑与主屏进度联动。",
            project_id=project.project_id,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="已交棒 Hermes 编排执行，实时进度与后续必过验货护栏同步如下。",
            project_id=project.project_id,
        )
        global_store.create_delegation(
            DelegationRecord(
                delegation_id="del-zeus-card",
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="为 BlackNote v2 补齐双态进度拓扑与主屏进度联动",
                status="running",
                target_hermes_thread_id="hth-zeus-card",
                dispatched_run_ids=[zeus_run_id],
                summary="Hermes 正在编排执行，当前前端联调进行中",
            )
        )

        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)
        try:
            # 1) L2 Dual-Layer In-Flight (Light)
            page.goto(f"{ctx['url']}/runs/{run_inflight}?lang=zh", wait_until="domcontentloaded")
            page.wait_for_selector('[data-testid="dynamic-execution-graph"]', timeout=10000)
            _set_theme(page, "light")

            graph = page.locator('[data-testid="dynamic-execution-graph"]')
            progress_text = graph.locator('[data-testid="dg-plan-progress-pill"]').inner_text()
            assert "已完成 1 · 进行中 1 · 计划剩余 3（含独立验货）" in progress_text

            # Running actual worker auto-focused, dashed planned + fence nodes rendered
            inspector = graph.locator('[data-testid="dynamic-node-inspector"]')
            assert inspector.get_attribute("data-selected-node-id") == "worker:wrk-be-2"
            assert graph.locator('.dg-node[data-node-id="plan:step-frontend"]').is_visible()
            assert graph.locator('.dg-node[data-node-id="fence:argus-verify"]').is_visible()
            assert graph.locator('.dg-node[data-node-id="fence:l0-delivery"]').is_visible()
            # First-screen 1440x900 discipline: inspector top must remain inside viewport
            insp_box = inspector.bounding_box()
            assert insp_box is not None and insp_box["y"] < 820

            if capture_dir is not None:
                page.screenshot(path=str(capture_dir / "01-l2-dual-layer-inflight-light.png"))

            # 2) L2 Dual-Layer In-Flight (Dark) + click dashed ghost node
            _set_theme(page, "dark")
            graph.locator('.dg-node[data-node-id="plan:step-frontend"]').click()
            page.wait_for_selector('[data-testid="dynamic-node-plan-meta"]', timeout=5000)
            meta_text = graph.locator('[data-testid="dynamic-node-plan-meta"]').inner_text()
            assert "实现幂等对账 API 与 SQLite 迁移" in meta_text
            if capture_dir is not None:
                page.screenshot(path=str(capture_dir / "02-l2-dual-layer-inflight-dark.png"))

            # 3) L2 Replanned & In-Place Materialized (Light)
            page.goto(f"{ctx['url']}/runs/{run_replan}?lang=zh", wait_until="domcontentloaded")
            page.wait_for_selector('[data-testid="dynamic-execution-graph"]', timeout=10000)
            _set_theme(page, "light")
            assert graph.locator('.dg-node[data-node-id="worker:wrk-old-probe"]').is_visible()
            assert graph.locator('.dg-node[data-node-id="worker:wrk-api-mat"]').is_visible()
            assert graph.locator('.dg-node[data-node-id="worker:wrk-ui-mat"]').is_visible()
            assert graph.locator('.dg-node[data-node-id="plan:step-api"]').count() == 0
            assert graph.locator('.dg-node[data-node-id="plan:step-ui"]').count() == 0
            assert graph.locator('.dg-node[data-node-id="plan:step-polish"]').is_visible()
            if capture_dir is not None:
                page.screenshot(path=str(capture_dir / "03-l2-replan-materialized-light.png"))

            # 4) L2 No-update_plan Fallback (Light)
            page.goto(f"{ctx['url']}/runs/{run_fallback}?lang=zh", wait_until="domcontentloaded")
            page.wait_for_selector('[data-testid="dynamic-execution-graph"]', timeout=10000)
            _set_theme(page, "light")
            assert graph.locator('.dg-node[data-node-id="fence:argus-verify"]').is_visible()
            assert graph.locator('.dg-node[data-node-id="fence:l0-delivery"]').is_visible()
            fb_progress = graph.locator('[data-testid="dg-plan-progress-pill"]').inner_text()
            assert "计划剩余 2（含独立验货）" in fb_progress
            if capture_dir is not None:
                page.screenshot(path=str(capture_dir / "04-l2-no-plan-fallback-light.png"))

            # 5) Zeus Main Screen Progress Card (Light)
            page.goto(f"{ctx['url']}/?lang=zh", wait_until="domcontentloaded")
            page.wait_for_selector('[data-testid="zeus-plan-progress-summary"]', timeout=12000)
            _set_theme(page, "light")
            zeus_prog = page.locator(
                '[data-testid="zeus-plan-progress-summary"]'
            ).first.inner_text()
            assert "已完成 2 · 进行中 1 · 计划剩余 2（含独立验货）" in zeus_prog
            if capture_dir is not None:
                page.screenshot(path=str(capture_dir / "05-zeus-main-progress-card-light.png"))

            assert console_errors == [], f"Console/page errors: {console_errors}"
            assert bad_responses == [], f"HTTP >=400 responses: {bad_responses}"
        finally:
            context.close()
    finally:
        _stop_server(ctx)

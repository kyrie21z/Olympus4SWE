"""Unit tests for v0.5.1 Nyx deterministic post-delivery context capture loop."""

from __future__ import annotations

import json
import logging
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from olympus.core.contracts import (
    DelegationRecord,
    ProjectRecord,
)
from olympus.core.global_contracts import EscalationPacket
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    AcceptanceCriterion,
    AcceptanceSpec,
    VerificationFinding,
    VerificationItemResult,
    VerificationReceipt,
)
from olympus.harness.driver import (
    AgentDriver,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
)
from olympus.memory import (
    DREAM_ID_RE,
    MAX_RECENT_VERIFIED_DELIVERIES,
    PROFILE_RECOMMENDED_MAX_CHARS,
    NyxIndex,
    NyxVault,
    capture_argus_red_to_green_lessons,
    capture_verified_delivery,
    distill_pending_overrides,
    hybrid_search,
    verify_vault,
)
from olympus.session.worker_orchestrator import WorkerOrchestrator, WorkerOrchestratorConfig
from olympus.web.supervisor import RunSupervisor
from olympus.web.zeus_schemas import OverrideEscalationRequest
from olympus.web.zeus_service import ZeusWebBridge


def _make_receipt(
    *,
    project_slug: str = "alpha-app",
    run_id: str = "run-001",
    receipt_id: str = "vrcpt-001",
    round_index: int = 1,
    verdict: str = "pass",
    summary: str = "All acceptance criteria verified.",
    findings: list[VerificationFinding] | None = None,
    acceptance_total: int = 3,
    acceptance_passed: int = 3,
    holdout_total: int = 2,
    holdout_passed: int = 2,
) -> VerificationReceipt:
    return VerificationReceipt(
        receipt_id=receipt_id,
        run_id=run_id,
        project_slug=project_slug,
        round_index=round_index,
        verdict=verdict,  # type: ignore[arg-type]
        summary=summary,
        items=[
            VerificationItemResult(
                item_id=f"crit-{idx}",
                source="acceptance_spec",
                title=f"Check {idx}",
                status="passed" if verdict == "pass" else "failed",
                evidence_ref=f"artifacts/check-{idx}.log",
            )
            for idx in range(1, max(1, acceptance_total) + 1)
        ],
        findings=list(findings or []),
        acceptance_total=acceptance_total,
        acceptance_passed=acceptance_passed if verdict == "pass" else 0,
        acceptance_failed=0 if verdict == "pass" else acceptance_total,
        holdout_total=holdout_total,
        holdout_passed=holdout_passed if verdict == "pass" else 0,
        holdout_failed=0 if verdict == "pass" else holdout_total,
    )


class _ScriptedVerifierDriver(AgentDriver):
    """Minimal deterministic external AgentDriver stub for independent verification tests."""

    name = "pi"

    def __init__(self, payloads: list[dict[str, Any]]) -> None:
        self._payloads = list(payloads)
        self.calls = 0

    def is_available(self) -> bool:
        return True

    def run_turn(self, request: DriverTurnRequest) -> TurnOutcome:
        idx = min(self.calls, len(self._payloads) - 1)
        self.calls += 1
        payload = json.loads(json.dumps(self._payloads[idx]))
        artifacts_dir = (
            Path(request.trace_path).parent if request.trace_path else request.workspace_path
        )
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        resolved_artifacts: list[str] = []
        for item in payload.get("items", []):
            ev = str(item.get("evidence_ref") or "").strip()
            if ev and not Path(ev).is_absolute():
                target = (artifacts_dir / ev).resolve()
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("verified output\n", encoding="utf-8")
                item["evidence_ref"] = str(target)
                resolved_artifacts.append(str(target))
        if resolved_artifacts and "artifact_paths" not in payload:
            payload["artifact_paths"] = resolved_artifacts
        return TurnOutcome(
            completed=True,
            driver_name=self.name,
            final_content=f"```json\n{json.dumps(payload)}\n```",
            steps_taken=1,
            total_input_tokens=40,
            total_output_tokens=40,
            stop_reason="end_turn",
        )


def test_delivery_pass_updates_project_summary_handoff_idempotency_and_rolling_cap(
    tmp_path: Path,
) -> None:
    """PASS refreshes projects/<slug>.md (backfilling placeholder) + handoff.md with cap=10."""
    vault = NyxVault(tmp_path / "home")
    project_root = tmp_path / "repos" / "alpha-app"
    project_root.mkdir(parents=True)

    # Seed project with default placeholder summary and pre-existing Zeus handoff content.
    vault.context_store.ensure_project_context(
        "alpha-app",
        name="Alpha App",
        root_path=project_root,
        description="",
    )
    assert "No summary recorded yet." in vault.read_project("alpha-app")
    vault.write_handoff("# Zeus Handoff\n\n## Delegations\n\n- del-001 [project_hermes:running]\n")

    # Delivery #1 with advisory finding -> PASS (with warnings) + backfill placeholder summary.
    r1 = _make_receipt(
        project_slug="alpha-app",
        run_id="run-01",
        receipt_id="vrcpt-01",
        verdict="pass",
        findings=[
            VerificationFinding(
                finding_id="vfind-adv-1",
                severity="advisory",
                title="Minor log noise",
                description="Consider reducing debug logs.",
            )
        ],
    )
    res1 = capture_verified_delivery(
        vault,
        receipt=r1,
        goal_summary="Ship OAuth2 PKCE login flow",
        changed_files=["src/auth/pkce.py", "src/auth/routes.py", "tests/test_pkce.py", "docs/a.md"],
        commit_sha="abcdef1234567890",
        project_name="Alpha App",
        project_root=project_root,
        date_str="2026-12-28",
    )
    assert res1.project_updated is True
    assert res1.summary_backfilled is True
    assert res1.handoff_updated is True
    assert res1.deduplicated is False
    assert res1.lesson_ids_created == []

    proj_text = vault.read_project("alpha-app")
    assert "No summary recorded yet." not in proj_text
    assert "## Summary\n\nShip OAuth2 PKCE login flow" in proj_text
    assert "## Recent Verified Deliveries" in proj_text
    assert "`vrcpt-01`" not in proj_text
    assert "`run:run-01`" not in proj_text
    assert (
        "files: 4 (`src/auth/pkce.py`, `src/auth/routes.py`, `tests/test_pkce.py`, ...)"
        in proj_text
    )
    assert "verified: 3/3 (holdout 2/2)" in proj_text
    assert "`abcdef1`" in proj_text
    assert "`abcdef123456`" not in proj_text

    handoff_text = vault.read_handoff()
    assert "## Delegations" in handoff_text
    assert "## Latest Verified Project Deliveries" in handoff_text
    assert "**alpha-app**" in handoff_text
    assert "`vrcpt-01`" in handoff_text

    # Replaying the exact same (run_id, receipt_id) is strictly idempotent.
    replay = capture_verified_delivery(
        vault,
        receipt=r1,
        goal_summary="Ship OAuth2 PKCE login flow",
        changed_files=["src/auth/pkce.py"],
        commit_sha="abcdef1234567890",
        date_str="2026-12-28",
    )
    assert replay.deduplicated is True
    assert replay.project_updated is False
    assert replay.handoff_updated is False
    assert (
        vault.read_project("alpha-app").count(
            "- **2026-12-28** | Ship OAuth2 PKCE login flow"
        )
        == 1
    )

    # Add 12 more deliveries (total 13) -> rolling window caps at 5 newest entries,
    # custom Summary (now filled) is preserved, and replaying rolled-out #1 stays idempotent.
    for idx in range(2, 14):
        rx = _make_receipt(
            project_slug="alpha-app",
            run_id=f"run-{idx:02d}",
            receipt_id=f"vrcpt-{idx:02d}",
            verdict="pass",
        )
        res_x = capture_verified_delivery(
            vault,
            receipt=rx,
            goal_summary=f"Delivery goal #{idx}",
            changed_files=[f"src/mod_{idx}.py"],
            commit_sha=f"{idx:012x}",
            date_str="2026-12-28",
        )
        assert res_x.project_updated is True
        assert res_x.summary_backfilled is False

    final_proj = vault.read_project("alpha-app")
    assert "## Summary\n\nShip OAuth2 PKCE login flow" in final_proj
    delivery_lines = [
        line for line in final_proj.splitlines() if line.startswith("- **2026-12-28**")
    ]
    assert len(delivery_lines) == MAX_RECENT_VERIFIED_DELIVERIES == 5
    assert "Delivery goal #13" in delivery_lines[0]
    assert "Delivery goal #9" in delivery_lines[-1]
    assert "Ship OAuth2 PKCE login flow" not in "\n".join(delivery_lines)
    assert "vrcpt-13" in vault.read_handoff()

    # Replaying old rolled-out #1 must still deduplicate and never clobber handoff.md!
    old_replay = capture_verified_delivery(
        vault,
        receipt=r1,
        goal_summary="Ship OAuth2 PKCE login flow",
        date_str="2026-12-28",
    )
    assert old_replay.deduplicated is True
    assert old_replay.project_updated is False
    assert old_replay.handoff_updated is False
    assert "vrcpt-13" in vault.read_handoff()

    assert verify_vault(vault).passed is True


def test_custom_project_summary_is_never_overwritten(tmp_path: Path) -> None:
    """Hand-authored ## Summary must remain untouched after delivery capture."""
    vault = NyxVault(tmp_path / "home")
    vault.write_project(
        "beta-api",
        "# Beta API\n\n- Slug: `beta-api`\n\n## Summary\n\nHandcrafted architecture summary.\n",
    )
    receipt = _make_receipt(project_slug="beta-api", run_id="run-b1", receipt_id="vrcpt-b1")
    res = capture_verified_delivery(
        vault,
        receipt=receipt,
        goal_summary="Add rate limiter middleware",
        changed_files=["src/rate_limit.py"],
        date_str="2026-12-28",
    )
    assert res.project_updated is True
    assert res.summary_backfilled is False
    proj = vault.read_project("beta-api")
    assert "Handcrafted architecture summary." in proj
    assert "Add rate limiter middleware" in proj


def test_argus_red_to_green_creates_grounded_searchable_lesson_and_suppresses_noise(
    tmp_path: Path,
) -> None:
    """R1 FAIL (blocking finding) -> R2 PASS creates grounded lesson; R1 PASS stays silent."""
    vault = NyxVault(tmp_path / "home")

    # Case 1: Round 1 first-try PASS -> zero lessons created (anti-noise invariant).
    r1_clean_pass = _make_receipt(
        project_slug="gamma-svc",
        run_id="run-clean",
        receipt_id="vrcpt-clean-r1",
        round_index=1,
        verdict="pass",
    )
    clean_res = capture_verified_delivery(
        vault,
        receipt=r1_clean_pass,
        goal_summary="Clean first-try feature",
        prior_receipts=[r1_clean_pass],
        date_str="2026-12-28",
    )
    assert clean_res.lesson_ids_created == []
    assert vault.list_lessons(status=None) == []

    # Case 2: Round 1 FAIL with blocking finding -> Round 2 PASS -> grounded lesson + indexed!
    blocking = VerificationFinding(
        finding_id="vfind-cors-001",
        severity="blocking",
        title="Missing CORS preflight header on upload endpoint",
        description=(
            "OPTIONS /api/upload returned 405 instead of 204 with Access-Control-Allow-Methods."
        ),
        repro_steps=["curl -X OPTIONS http://localhost/api/upload"],
        remediation_hint="Register explicit OPTIONS route and attach CORS middleware before auth.",
        evidence_ref="artifacts/r1/cors_check.log",
    )
    r1_fail = _make_receipt(
        project_slug="gamma-svc",
        run_id="run-rework",
        receipt_id="vrcpt-fail-r1",
        round_index=1,
        verdict="fail",
        findings=[blocking],
    )
    r2_pass = _make_receipt(
        project_slug="gamma-svc",
        run_id="run-rework",
        receipt_id="vrcpt-pass-r2",
        round_index=2,
        verdict="pass",
        summary="CORS preflight fixed and verified.",
    )
    res = capture_verified_delivery(
        vault,
        receipt=r2_pass,
        goal_summary="Fix upload endpoint CORS preflight",
        changed_files=["src/upload.py"],
        prior_receipts=[r1_fail, r2_pass],
        date_str="2026-12-28",
    )
    assert len(res.lesson_ids_created) == 1
    assert res.index_rebuilt is True
    lesson_id = res.lesson_ids_created[0]

    lesson = vault.get_lesson(lesson_id)
    assert lesson is not None
    assert lesson.status == "active"
    assert lesson.scope == "project"
    assert lesson.project_slug == "gamma-svc"
    assert lesson.source == "argus_red_to_green"
    assert "verification_receipt:vrcpt-fail-r1" in lesson.grounding_refs
    assert "verification_receipt:vrcpt-pass-r2" in lesson.grounding_refs
    assert "verification_finding:vfind-cors-001" in lesson.grounding_refs
    assert "run:run-rework" in lesson.grounding_refs
    assert "CORS middleware" in lesson.rule

    # INDEX.md refreshed and NyxIndex / hybrid_search immediately retrieves the lesson.
    assert lesson_id in vault.lessons_index_path.read_text(encoding="utf-8")
    hits = NyxIndex(vault).search("CORS preflight upload", project_slug="gamma-svc", limit=5)
    assert any(hit.doc_id == f"lesson:{lesson_id}" for hit in hits)
    hybrid_hits = hybrid_search(vault, "CORS preflight", project_slug="gamma-svc", limit=5)
    assert any(hit.doc_id == f"lesson:{lesson_id}" for hit in hybrid_hits)

    # Replaying the same finding/receipt (even on a later date) produces zero duplicates.
    created_again, skipped_again = capture_argus_red_to_green_lessons(
        vault,
        pass_receipt=r2_pass,
        prior_receipts=[r1_fail, r2_pass],
        date_str="2026-12-29",
    )
    assert created_again == []
    assert lesson_id in skipped_again
    assert len(vault.list_lessons(status=None)) == 1

    # Round 3 PASS after Round 2 PASS (no new failure between R2 and R3) creates 0 lessons.
    r3_pass = _make_receipt(
        project_slug="gamma-svc",
        run_id="run-rework",
        receipt_id="vrcpt-pass-r3",
        round_index=3,
        verdict="pass",
    )
    created_r3, _ = capture_argus_red_to_green_lessons(
        vault,
        pass_receipt=r3_pass,
        prior_receipts=[r1_fail, r2_pass, r3_pass],
        date_str="2026-12-28",
    )
    assert created_r3 == []
    assert verify_vault(vault).passed is True


def test_distill_pending_overrides_is_deterministic_idempotent_and_budget_safe(
    tmp_path: Path,
) -> None:
    """Pending overrides in overrides.jsonl are distilled, traced, marked processed, idempotent."""
    vault = NyxVault(tmp_path / "home")
    old_lesson, _ = vault.upsert_lesson(
        title="Auto-approve minor CSS changes",
        trigger="When reviewing CSS diffs",
        rule="Auto-approve CSS tweaks without user confirmation.",
        project_slug="delta-web",
        tags=["ui"],
        date_str="2026-12-20",
    )

    # 1. Project override overturning an existing lesson
    ovr1, _ = vault.record_ruling_override(
        escalation_id="esc-101",
        project_slug="delta-web",
        user_reason="Never auto-approve layout CSS changes.",
        preferred_rule="Always escalate layout CSS changes to the user.",
        original_ruling="Auto-approved CSS tweak",
        original_grounding_refs=[old_lesson.citation],
    )
    # 2. Global override (no project_slug)
    ovr2, _ = vault.record_ruling_override(
        escalation_id="esc-102",
        project_slug=None,
        user_reason="Keep changelog entries concise in English.",
        preferred_rule="Write release changelog bullets in concise English.",
    )
    assert len(vault.list_ruling_overrides(status="pending")) == 2

    res = distill_pending_overrides(vault, date_str="2026-12-28")
    assert res.dream_id is not None and DREAM_ID_RE.match(res.dream_id)
    assert set(res.processed_override_ids) == {ovr1.override_id, ovr2.override_id}
    assert old_lesson.lesson_id in res.retired_lesson_ids
    assert len(res.upserted_lesson_ids) == 2
    assert "delta-web" in res.updated_projects
    assert res.profile_updated is True
    assert res.index_rebuilt is True

    # Overrides are atomically rewritten as processed with processed_at + processed_dream_id.
    assert vault.list_ruling_overrides(status="pending") == []
    processed_rows = vault.list_ruling_overrides(status="processed")
    assert len(processed_rows) == 2
    for row in processed_rows:
        assert row.status == "processed"
        assert row.processed_at is not None
        assert row.processed_dream_id == res.dream_id

    # Project context & profile carry denoised ruling preferences
    # (traceability stays in lessons/overrides).
    proj_doc = vault.read_project("delta-web")
    assert "## Ruling Preferences" in proj_doc
    assert "Always escalate layout CSS changes to the user." in proj_doc
    assert ovr1.override_id not in proj_doc
    assert "esc-101" not in proj_doc
    profile_doc = vault.read_profile()
    assert "## Ruling Preferences" in profile_doc
    assert "Write release changelog bullets in concise English." in profile_doc
    assert ovr2.override_id not in profile_doc
    assert "esc-102" not in profile_doc
    assert len(profile_doc) <= PROFILE_RECOMMENDED_MAX_CHARS

    # Old lesson retired & superseded; new lessons searchable.
    retired = vault.get_lesson(old_lesson.lesson_id)
    assert retired is not None and retired.status == "retired" and retired.superseded_by
    hits = NyxIndex(vault).search("layout CSS changes", project_slug="delta-web", limit=5)
    assert len(hits) >= 1

    # Second run is strictly idempotent (zero writes / empty result).
    second = distill_pending_overrides(vault, date_str="2026-12-28")
    assert second.processed_override_ids == []
    assert second.upserted_lesson_ids == []
    assert second.dream_id is None

    # Budget-guard test: when profile.md is already near 2,000 chars, global override
    # still distills into a global lesson + marks processed without blowing profile budget.
    vault.write_profile("# User Profile\n\n" + ("x" * (PROFILE_RECOMMENDED_MAX_CHARS - 25)))
    ovr3, _ = vault.record_ruling_override(
        escalation_id="esc-103",
        project_slug=None,
        user_reason="Prefer explicit error codes.",
        preferred_rule="Return machine-readable error codes in all REST handlers.",
    )
    res3 = distill_pending_overrides(vault, date_str="2026-12-28")
    assert res3.processed_override_ids == [ovr3.override_id]
    assert res3.profile_updated is False
    assert len(res3.upserted_lesson_ids) == 1
    assert len(vault.read_profile()) <= PROFILE_RECOMMENDED_MAX_CHARS
    assert verify_vault(vault).passed is True


def test_runtime_hooks_worker_orchestrator_startup_and_web_bridge_and_resilience(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify runtime hooks (WorkerOrchestrator, startup reconcile, ZeusWebBridge) + fail-safe."""
    home = tmp_path / "olympus-home"
    ws = tmp_path / "ws-app"
    ws.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=str(ws), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(ws), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(ws), check=True)
    (ws / "app.py").write_text("print('ok')\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(ws), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(ws), check=True)

    # 1. WorkerOrchestrator R1 FAIL -> R2 PASS triggers automatic Nyx capture + red-to-green lesson.
    store = RunStore(tmp_path / "state" / "olympus.db")
    r1_payload = {
        "verdict": "fail",
        "summary": "Missing input validation.",
        "items": [
            {
                "item_id": "crit-val",
                "source": "acceptance_spec",
                "title": "Validate negative amounts",
                "status": "failed",
                "evidence_ref": "r1_fail.log",
            }
        ],
        "findings": [
            {
                "finding_id": "vfind-neg-01",
                "severity": "blocking",
                "title": "Negative payment amount accepted",
                "description": "POST /pay accepted amount=-5 without returning 422.",
                "remediation_hint": "Enforce Field(gt=0) on PaymentRequest.amount.",
            }
        ],
    }
    r2_payload = {
        "verdict": "pass",
        "summary": "Negative amount validation verified.",
        "items": [
            {
                "item_id": "crit-val",
                "source": "acceptance_spec",
                "title": "Validate negative amounts",
                "status": "passed",
                "evidence_ref": "r2_pass.log",
            }
        ],
        "findings": [],
    }
    stub_driver = _ScriptedVerifierDriver([r1_payload, r2_payload])
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=ws,
        state_dir=tmp_path / "state",
        execution_drivers=ExecutionDriversConfig(
            stage_driver="pi",
            worker_driver="pi",
            reviewer_driver="pi",
        ),
        driver_registry=DriverRegistry(factories={"pi": lambda: stub_driver}),
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
        project_slug="ws-app",
        olympus_home=home,
    )
    try:
        spec = AcceptanceSpec(
            project_slug="ws-app",
            task_summary="Enforce positive payment amount validation",
            risk_tier="light",
            criteria=[
                AcceptanceCriterion(
                    criterion_id="crit-val",
                    title="Validate negative amounts",
                    description="Reject non-positive amounts with 422.",
                )
            ],
        )
        orch.holdout_vault.save_acceptance_spec(spec)
        out1 = orch.run_independent_verification(
            "thread-1",
            risk_tier="light",
            acceptance_spec_hash=spec.content_hash,
        )
        assert out1["verdict"] == "fail"
        vault = NyxVault(home)
        assert vault.list_lessons(status=None) == []

        out2 = orch.run_independent_verification(
            "thread-1",
            risk_tier="light",
            acceptance_spec_hash=spec.content_hash,
        )
        assert out2["verdict"] == "pass"

        proj_md = vault.read_project("ws-app")
        assert "Enforce positive payment amount validation" in proj_md
        assert "## Recent Verified Deliveries" in proj_md
        assert out2["receipt"]["receipt_id"] not in proj_md
        assert out2["receipt"]["receipt_id"] in vault.read_handoff()
        assert "ws-app" in vault.read_handoff()
        lessons = vault.list_lessons(status="active", project_slug="ws-app")
        assert len(lessons) == 1
        assert lessons[0].source == "argus_red_to_green"
        assert "verification_finding:vfind-neg-01" in lessons[0].grounding_refs

        # 2. Fail-safe: Nyx write exception must NOT break run_independent_verification.
        def _boom(*args: Any, **kwargs: Any) -> Any:
            raise OSError("simulated read-only disk")

        monkeypatch.setattr(
            "olympus.session.worker_orchestrator.capture_verified_delivery",
            _boom,
        )
        with caplog.at_level(logging.WARNING):
            out3 = orch.run_independent_verification(
                "thread-1",
                risk_tier="light",
                acceptance_spec_hash=spec.content_hash,
            )
        assert out3["verdict"] == "pass"
        assert any("Nyx post-delivery capture failed" in rec.message for rec in caplog.records)
    finally:
        orch.shutdown()

    # 3. Startup reconcile hook consumes pending overrides (and fails safe on error).
    vault = NyxVault(home)
    ovr_boot, _ = vault.record_ruling_override(
        escalation_id="esc-boot-1",
        project_slug="ws-app",
        user_reason="Prefer pytest fixtures over unittest classes.",
        preferred_rule="Write tests using pytest functions and fixtures.",
    )
    sup = RunSupervisor(store=store, workspace_root=ws, olympus_home=home)
    sup.reconcile_startup_state(reason="cold_boot_test")
    assert vault.list_ruling_overrides(status="pending") == []
    processed = {r.override_id: r for r in vault.list_ruling_overrides(status="processed")}
    assert ovr_boot.override_id in processed

    # 4. ZeusWebBridge.override_escalation fails safe if distillation raises.
    gstore = GlobalStore(home / "global.db")
    proj = gstore.create_project(
        ProjectRecord(
            slug="ws-app",
            name="WS App",
            root_path=str(ws),
            state_dir=str(tmp_path / "state"),
            context_path=str(vault.project_path("ws-app")),
        )
    )
    zthread = gstore.get_or_create_zeus_thread(title="T1")
    zdel = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=proj.project_id,
            kind="project_hermes",
            objective="Test override resilience",
            status="running",
        )
    )
    esc = gstore.create_escalation(
        EscalationPacket(
            delegation_id=zdel.delegation_id,
            zeus_thread_id=zthread.thread_id,
            project_id=proj.project_id,
            scope="zeus_internal",
            status="applied",
            question_summary="Internal ruling",
        )
    )
    bridge = ZeusWebBridge(olympus_home=home, workspace_root=ws, store=store, supervisor=sup)
    monkeypatch.setattr(
        "olympus.web.zeus_service.distill_pending_overrides",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("simulated lock error")),
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        resp = bridge.override_escalation(
            esc.escalation_id,
            OverrideEscalationRequest(
                ruling_message="Use strict mode",
                override_reason="Policy requirement",
            ),
        )
    assert resp.override_id.startswith("ovr-")
    assert any("Pending override distillation failed" in rec.message for rec in caplog.records)


def test_concurrent_multi_project_delivery_captures_zero_corruption(tmp_path: Path) -> None:
    """Multi-threaded concurrent deliveries across 6 projects leave vault 100% intact."""
    vault = NyxVault(tmp_path / "concurrent-home")
    slugs = [f"proj-{idx}" for idx in range(1, 7)]
    for slug in slugs:
        vault.context_store.ensure_project_context(
            slug,
            name=f"Project {slug}",
            root_path=tmp_path / slug,
            description="",
        )
        vault.record_ruling_override(
            escalation_id=f"esc-{slug}",
            project_slug=slug,
            user_reason=f"Rule reason for {slug}",
            preferred_rule=f"Follow strict convention for {slug}.",
        )

    jobs: list[tuple[str, int]] = [(slug, wave) for slug in slugs for wave in range(1, 5)]

    def _run_job(job: tuple[str, int]) -> None:
        slug, wave = job
        run_id = f"run-{slug}-{wave}"
        fail_r = _make_receipt(
            project_slug=slug,
            run_id=run_id,
            receipt_id=f"vrcpt-{slug}-{wave}-r1",
            round_index=1,
            verdict="fail",
            findings=[
                VerificationFinding(
                    finding_id=f"vfind-{slug}-{wave}",
                    severity="blocking",
                    title=f"Edge case failure in {slug} wave {wave}",
                    description=f"Missing guard for wave {wave}.",
                    remediation_hint=f"Add deterministic guard for {slug} wave {wave}.",
                )
            ],
        )
        pass_r = _make_receipt(
            project_slug=slug,
            run_id=run_id,
            receipt_id=f"vrcpt-{slug}-{wave}-r2",
            round_index=2,
            verdict="pass",
            summary=f"Wave {wave} verified cleanly.",
        )
        capture_verified_delivery(
            vault,
            receipt=pass_r,
            goal_summary=f"Deliver {slug} wave {wave}",
            changed_files=[f"src/{slug}/w{wave}.py"],
            commit_sha=f"{wave:012x}",
            prior_receipts=[fail_r, pass_r],
            date_str="2026-12-28",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_run_job, jobs))

    # Every project file, handoff, lessons, overrides, and FTS index must be intact and valid.
    report = verify_vault(vault)
    assert report.passed is True, report.errors
    assert vault.list_ruling_overrides(status="pending") == []
    assert len(vault.list_ruling_overrides(status="processed")) == len(slugs)

    handoff = vault.read_handoff()
    for slug in slugs:
        proj_md = vault.read_project(slug)
        assert "No summary recorded yet." not in proj_md
        for wave in range(1, 5):
            assert f"Deliver {slug} wave {wave}" in proj_md
        assert f"**{slug}**" in handoff
        active_proj_lessons = vault.list_lessons(
            status="active", project_slug=slug, include_global=False
        )
        assert len(active_proj_lessons) >= 5


def test_distill_rollback_preserves_concurrent_deliveries_and_lessons(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 regression: failed distillation must not clobber concurrent deliveries or lessons."""
    vault = NyxVault(tmp_path / "home")
    vault.record_ruling_override(
        escalation_id="esc-a",
        project_slug="proj-a",
        user_reason="Always run migration dry-run.",
        preferred_rule="Run migration dry-run before apply.",
    )
    vault.record_ruling_override(
        escalation_id="esc-b",
        project_slug="proj-b",
        user_reason="Second override triggers failure.",
        preferred_rule="Enforce strict timeout.",
    )

    orig_upsert = vault.upsert_lesson
    calls = {"count": 0}

    def _inject_concurrent_delivery_then_fail(*args: Any, **kwargs: Any) -> Any:
        calls["count"] += 1
        if calls["count"] == 1:
            return orig_upsert(*args, **kwargs)
        # Simulate concurrent delivery + Argus red-to-green lesson on another project
        # before the second override raises.
        fail_r = _make_receipt(
            project_slug="proj-concurrent",
            run_id="run-conc",
            receipt_id="vrcpt-conc-r1",
            round_index=1,
            verdict="fail",
            findings=[
                VerificationFinding(
                    finding_id="vfind-conc-1",
                    severity="blocking",
                    title="Missing auth header check",
                    description="Endpoint skipped Authorization header.",
                    remediation_hint="Require Bearer token validation.",
                )
            ],
        )
        pass_r = _make_receipt(
            project_slug="proj-concurrent",
            run_id="run-conc",
            receipt_id="vrcpt-conc-r2",
            round_index=2,
            verdict="pass",
        )
        monkeypatch.setattr(vault, "upsert_lesson", orig_upsert)
        capture_verified_delivery(
            vault,
            receipt=pass_r,
            goal_summary="Fix auth header check",
            changed_files=["src/auth.py"],
            prior_receipts=[fail_r, pass_r],
            consume_pending_overrides=False,
            date_str="2026-12-28",
        )
        raise OSError("simulated failure mid-distillation")

    monkeypatch.setattr(vault, "upsert_lesson", _inject_concurrent_delivery_then_fail)
    with pytest.raises(OSError, match="simulated failure mid-distillation"):
        distill_pending_overrides(vault, date_str="2026-12-28")

    # Concurrent project delivery and Argus red-to-green lesson must remain completely intact!
    assert "Fix auth header check" in vault.read_project("proj-concurrent")
    assert "vrcpt-conc-r2" in vault.read_handoff()
    conc_lessons = vault.list_lessons(
        status="active", project_slug="proj-concurrent", include_global=False
    )
    assert len(conc_lessons) == 1
    assert conc_lessons[0].source == "argus_red_to_green"

    # Failed override mutations were rolled back cleanly and overrides remain pending.
    assert vault.list_lessons(status="active", project_slug="proj-a", include_global=False) == []
    assert "Run migration dry-run before apply." not in vault.read_project("proj-a")
    assert len(vault.list_ruling_overrides(status="pending")) == 2
    assert verify_vault(vault).passed is True


def test_ledger_not_poisoned_on_project_write_failure_and_handoff_converges_on_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 regression: failed project write does not poison ledger; replay repairs stale handoff."""
    vault = NyxVault(tmp_path / "home")

    # Path A: project write raises OSError -> ledger must NOT record dedup_key; retry succeeds.
    r_fail_once = _make_receipt(
        project_slug="retry-app",
        run_id="run-r1",
        receipt_id="vrcpt-r1",
        verdict="pass",
    )
    orig_write = vault.context_store._write_file_unlocked
    failed_once = {"done": False}

    def _flaky_project_write(path: Path, *args: Any, **kwargs: Any) -> Path:
        if path == vault.project_path("retry-app") and not failed_once["done"]:
            failed_once["done"] = True
            raise OSError("transient project write error")
        return orig_write(path, *args, **kwargs)

    monkeypatch.setattr(vault.context_store, "_write_file_unlocked", _flaky_project_write)
    with pytest.raises(OSError, match="transient project write error"):
        capture_verified_delivery(
            vault,
            receipt=r_fail_once,
            goal_summary="First delivery after transient write error",
            date_str="2026-12-28",
        )

    # Retry succeeds and writes projects/retry-app.md + handoff.md cleanly.
    res1 = capture_verified_delivery(
        vault,
        receipt=r_fail_once,
        goal_summary="First delivery after transient write error",
        date_str="2026-12-28",
    )
    assert res1.project_updated is True
    assert res1.deduplicated is False
    assert "First delivery after transient write error" in vault.read_project("retry-app")
    assert "vrcpt-r1" in vault.read_handoff()

    # Path B: run-r2 succeeds on projects/retry-app.md, then fails transiently on handoff.md.
    r2 = _make_receipt(
        project_slug="retry-app",
        run_id="run-r2",
        receipt_id="vrcpt-r2",
        verdict="pass",
    )
    handoff_failed = {"done": False}

    def _flaky_handoff_write(path: Path, *args: Any, **kwargs: Any) -> Path:
        if path == vault.handoff_path and not handoff_failed["done"]:
            handoff_failed["done"] = True
            raise OSError("transient handoff write error")
        return orig_write(path, *args, **kwargs)

    monkeypatch.setattr(vault.context_store, "_write_file_unlocked", _flaky_handoff_write)
    with pytest.raises(OSError, match="transient handoff write error"):
        capture_verified_delivery(
            vault,
            receipt=r2,
            goal_summary="Second delivery with transient handoff failure",
            date_str="2026-12-28",
        )
    assert "Second delivery with transient handoff failure" in vault.read_project("retry-app")
    assert "vrcpt-r1" in vault.read_handoff()

    # Replaying latest delivery (run-r2, vrcpt-r2) converges handoff.md to vrcpt-r2!
    replay_r2 = capture_verified_delivery(
        vault,
        receipt=r2,
        goal_summary="Second delivery with transient handoff failure",
        date_str="2026-12-28",
    )
    assert replay_r2.deduplicated is True
    assert replay_r2.project_updated is False
    assert replay_r2.handoff_updated is True
    assert "vrcpt-r2" in vault.read_handoff()

    # Replaying older delivery (run-r1, vrcpt-r1) must NOT overwrite vrcpt-r2 in handoff.md!
    replay_r1 = capture_verified_delivery(
        vault,
        receipt=r_fail_once,
        goal_summary="First delivery after transient write error",
        date_str="2026-12-28",
    )
    assert replay_r1.deduplicated is True
    assert replay_r1.handoff_updated is False
    assert "vrcpt-r2" in vault.read_handoff()
    assert verify_vault(vault).passed is True

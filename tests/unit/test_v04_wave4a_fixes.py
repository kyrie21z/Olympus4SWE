"""Regression tests for v0.4.0 Wave 4A live acceptance defects (Issue #615)."""

from __future__ import annotations

from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from olympus.core.contracts import BudgetPolicy, ProjectRecord, RunMode, RunStatus, WorkerRecord
from olympus.core.store import RunStore
from olympus.harness.antigravity import AntigravityDriver, _Turn
from olympus.harness.driver import DriverTurnRequest, TurnOutcome
from olympus.web.projection import build_run_projection
from olympus.web.supervisor import RunSupervisor
from olympus.web.zeus_service import ZeusWebBridge


def test_antigravity_skips_snapshot_and_diff_gate_in_host_exec_mode(tmp_path: Path) -> None:
    """P0 regression: host_exec_mode (e.g. Zeus with workspace_path=/) must never hash workspace."""
    fake_agy = tmp_path / "agy"
    fake_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_agy.chmod(0o755)
    driver = AntigravityDriver(binary=str(fake_agy))

    req = DriverTurnRequest(
        task_id="zeus-host",
        workspace_path=tmp_path,
        env_root=tmp_path,
        system_prompt="sys",
        user_prompt="hi",
        actor="zeus",
        host_exec_mode=True,
        strict_scope=False,
        model="gemini-helium",
        thinking_level="high",
    )

    with (
        patch(
            "olympus.harness.antigravity.snapshot_sandbox_state",
            side_effect=AssertionError("snapshot_sandbox_state must not run in host_exec_mode"),
        ),
        patch(
            "olympus.harness.antigravity.run_diff_gate",
            side_effect=AssertionError("run_diff_gate must not run in host_exec_mode"),
        ),
        patch("olympus.harness.antigravity.subprocess.Popen") as mock_popen,
    ):
        proc = mock_popen.return_value.__enter__.return_value
        proc.stdin = StringIO()
        proc.stdout = iter([])
        proc.stderr = iter([])
        proc.poll.return_value = 0
        proc.wait.return_value = 0
        proc.returncode = 0
        out = driver._run_acp_turn(
            _Turn(driver, req, None),
            req,
            binary_path=str(fake_agy),
            base_model="gemini-helium",
            effective_thinking="high",
            on_handle=None,
        )
    assert isinstance(out, TurnOutcome)


def test_dynamic_graph_projects_benchmark_guard_and_live_worker_last_action(
    tmp_path: Path,
) -> None:
    """In-Flight observability: benchmark_guard, active hermes status & live worker action."""
    store = RunStore(tmp_path / "olympus.db")
    run_id = "orch-wave4a-bench"
    store.create_run(
        run_id=run_id,
        title="Hermes orchestration (hermes-wave4a)",
        workspace_root=str(tmp_path),
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        workflow_name="hermes_orchestrator",
    )
    store.set_run_status(run_id, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator")
    # Prior round Argus PASS
    store.append_event(
        run_id=run_id,
        stage="verification",
        event_type="verification.round_started",
        actor="argus",
        payload={"round": 1, "max_rounds": 2, "isolation_level": "os_bwrap"},
    )
    store.append_event(
        run_id=run_id,
        stage="verification",
        event_type="verification.round_completed",
        actor="argus",
        payload={"round": 1, "max_rounds": 2, "verdict": "pass", "blocking_count": 0},
    )
    # New wave benchmark_guard + running worker
    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="benchmark_guard.frozen",
        actor="hermes",
        payload={
            "guard_id": "bguard-1",
            "direction": "lower_is_better",
            "baseline_metric": 7.405,
        },
    )
    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="benchmark_guard.evaluated",
        actor="hermes",
        payload={
            "guard_id": "bguard-1",
            "direction": "lower_is_better",
            "baseline": 7.405,
            "best": 5.799,
            "current": 5.799,
            "delta_pct": -21.69,
            "decision": "keep",
            "hypothesis": "Fused single-pass renderInline",
        },
    )
    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="hermes.worker_spawned",
        actor="hermes",
        payload={"worker_id": "wrk-live-1", "worker_role": "builder", "title": "Hillclimb Iter 2"},
    )
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-live-1",
            thread_id="hermes-wave4a",
            run_id=run_id,
            title="Hillclimb Iter 2",
            worker_role="builder",
            status="running",
            driver_name="pi",
            model="google-ai-ultra/gemini-helium",
            last_action="bash · node benchmarks/markdown-bench.js",
            steps_taken=5,
        )
    )

    proj = build_run_projection(store=store, run_id=run_id, workspace_root=tmp_path)
    dg = proj["dynamic_execution_graph"]
    assert dg is not None
    bg = dg["benchmark_guard"]
    assert bg is not None
    assert bg["baseline"] == 7.405
    assert bg["best"] == 5.799
    assert bg["kept_count"] == 1
    assert bg["reverted_count"] == 0
    assert bg["latest_decision"] == "keep"

    # Active new-wave worker overrides stale prior PASS on Hermes node and top verdict pill
    hermes_node = next(n for n in dg["nodes"] if n["node_id"] == "hermes")
    assert hermes_node["status"] == "running"
    assert dg["latest_verdict"] is None

    # Live worker exposes last_action in its actions stream even after worker_spawned
    worker_node = next(n for n in dg["nodes"] if n["worker_id"] == "wrk-live-1")
    assert any("node benchmarks/markdown-bench.js" in a["label"] for a in worker_node["actions"])

    # P1 regression (Carbon R1 #3a): Once Wave 2 worker completes (e.g. during hillclimb gap
    # before Round 2 Argus), stale Wave 1 PASS must NOT snap back and hermes stays running.
    store.update_hermes_worker(
        WorkerRecord(
            worker_id="wrk-live-1",
            run_id=run_id,
            thread_id="hermes-wave4a",
            title="Hillclimb Iter 2",
            worker_role="builder",
            status="completed",
            last_action="Done",
        )
    )
    proj_gap = build_run_projection(store=store, run_id=run_id, workspace_root=tmp_path)
    dg_gap = proj_gap["dynamic_execution_graph"]
    assert dg_gap is not None
    assert dg_gap["latest_verdict"] is None
    hermes_gap = next(n for n in dg_gap["nodes"] if n["node_id"] == "hermes")
    assert hermes_gap["status"] == "running"

    # P1 regression (Carbon R1 #3b): A second benchmark_guard.frozen on the same run resets
    # prior session counters/delta instead of leaking stale hillclimb metrics.
    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="benchmark_guard.frozen",
        actor="hermes",
        payload={
            "guard_id": "bg-2",
            "baseline_metric": 12.0,
            "direction": "lower_is_better",
        },
    )
    proj_bg2 = build_run_projection(store=store, run_id=run_id, workspace_root=tmp_path)
    dg_bg2 = proj_bg2["dynamic_execution_graph"]
    assert dg_bg2 is not None
    bg2 = dg_bg2["benchmark_guard"]
    assert bg2 is not None
    assert bg2["guard_id"] == "bg-2"
    assert bg2["baseline"] == 12.0
    assert bg2["best"] == 12.0
    assert bg2["delta_pct"] is None
    assert bg2["rounds"] == 0
    assert bg2["kept_count"] == 0
    assert bg2["reverted_count"] == 0
    assert bg2["latest_decision"] == "frozen"
    assert bg2["latest_hypothesis"] == ""


def test_zeus_active_run_count_excludes_idle_created_orch_shell(tmp_path: Path) -> None:
    """Idle hermes_orchestrator runs in 'created' status must not inflate active_run_count."""
    home = tmp_path / "home"
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir(parents=True)
    state_dir = home / "projects" / "proj-1"
    state_dir.mkdir(parents=True)

    root_store = RunStore(home / "runs.db")
    sub_store = RunStore(state_dir / "olympus.db")
    sub_store.create_run(
        run_id="orch-idle",
        title="Hermes orchestration (idle)",
        workspace_root=str(proj_dir),
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        workflow_name="hermes_orchestrator",
    )
    sub_store.create_run(
        run_id="run-align-1",
        title="Spec Align",
        workspace_root=str(proj_dir),
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        workflow_name="spec_deliberate",
    )
    sub_store.set_run_status("run-align-1", RunStatus.ALIGNING, actor="prometheus", stage="align")

    bridge = ZeusWebBridge(
        olympus_home=home,
        workspace_root=tmp_path,
        store=root_store,
        supervisor=RunSupervisor(store=root_store, workspace_root=tmp_path),
    )
    proj = ProjectRecord(
        project_id="proj-1",
        slug="proj-1",
        name="Proj 1",
        root_path=str(proj_dir),
        state_dir=str(state_dir),
        context_path=str(home / "context.md"),
    )
    assert bridge._count_active_runs_for_project(proj) == 1


def test_stop_loss_resets_after_pass_verdicts_across_tasks_and_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prior PASS rounds on a persistent thread must not trigger stop-loss on later tasks."""
    import json
    import subprocess

    from olympus.harness.driver import DriverRegistry
    from olympus.session.worker_orchestrator import WorkerOrchestrator, WorkerOrchestratorConfig

    home = tmp_path / "olympus-home"
    monkeypatch.setenv("OLYMPUS_HOME", str(home))
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    verdict_mode = {"fail": False}
    criteria_ids: list[str] = []

    class _StubVerifierDriver:
        name = "pi"

        def is_available(self) -> bool:
            return True

        def run_turn(self, req: DriverTurnRequest) -> TurnOutcome:
            artifacts_dir = Path(req.write_scope[0])
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            shot = artifacts_dir / "shot.png"
            shot.write_bytes(b"\x89PNG\r\n\x1a\n")
            if verdict_mode["fail"]:
                payload = {
                    "summary": "Failed criterion",
                    "items": [
                        {
                            "source": "acceptance_spec",
                            "item_id": cid,
                            "title": f"Check {cid}",
                            "status": "failed",
                            "evidence_ref": str(shot.resolve()),
                            "observed": "broken",
                        }
                        for cid in criteria_ids
                    ],
                    "findings": [
                        {
                            "severity": "blocking",
                            "title": "Regression detected",
                            "description": "Assertion failed",
                        }
                    ],
                    "artifact_paths": [str(shot)],
                    "unverified_dependencies": [],
                }
            else:
                payload = {
                    "summary": "All criteria passed",
                    "items": [
                        {
                            "source": "acceptance_spec",
                            "item_id": cid,
                            "title": f"Check {cid}",
                            "status": "passed",
                            "evidence_ref": str(shot.resolve()),
                            "observed": "ok",
                        }
                        for cid in criteria_ids
                    ],
                    "findings": [],
                    "artifact_paths": [str(shot)],
                    "unverified_dependencies": [],
                }
            return TurnOutcome(
                completed=True,
                stop_reason="final_response",
                final_content=json.dumps(payload),
                steps_taken=1,
                driver_name="pi",
            )

    store = RunStore(tmp_path / "state.db")
    tid = "hermes-multi-task"
    stub_driver = _StubVerifierDriver()
    registry = DriverRegistry(factories={"pi": lambda: stub_driver})  # type: ignore[dict-item]

    orch1 = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        project_slug="demo",
        olympus_home=home,
        driver_registry=registry,
        config=WorkerOrchestratorConfig(),
    )
    try:
        prep = orch1.prepare_acceptance_spec(
            tid,
            task_summary="Multi-task check",
            risk_tier="light",
            freeze=True,
        )
        criteria_ids.extend(c["criterion_id"] for c in prep["acceptance_spec"]["criteria"])
        r1 = orch1.run_independent_verification(tid, driver="pi")
        assert r1["verdict"] == "pass"
        assert r1["round_index"] == 1
        r2 = orch1.run_independent_verification(tid, driver="pi")
        assert r2["verdict"] == "pass"
        assert r2["round_index"] == 2
        assert r2.get("blocked_by_stop_loss") is not True
    finally:
        orch1.shutdown()

    # Fresh orchestrator hydrates 2 historical PASS rounds -> Task 3 must NOT hit stop-loss!
    orch2 = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        project_slug="demo",
        olympus_home=home,
        driver_registry=registry,
        config=WorkerOrchestratorConfig(),
    )
    try:
        r3 = orch2.run_independent_verification(tid, driver="pi")
        assert r3.get("blocked_by_stop_loss") is not True
        assert r3["verdict"] == "pass"
        assert r3["round_index"] == 3
        assert r3["max_rounds"] == 4

        # Now two consecutive failures MUST still trigger 2-round stop-loss!
        verdict_mode["fail"] = True
        r4 = orch2.run_independent_verification(tid, driver="pi")
        assert r4["verdict"] == "fail"
        assert r4["stop_loss_triggered"] is False
        assert r4["round_index"] == 4
        assert r4["max_rounds"] == 5

        r5 = orch2.run_independent_verification(tid, driver="pi")
        assert r5["verdict"] == "fail"
        assert r5["stop_loss_triggered"] is True
        assert r5["round_index"] == 5
        assert r5["max_rounds"] == 5

        r6 = orch2.run_independent_verification(tid, driver="pi")
        assert r6["blocked_by_stop_loss"] is True
        assert r6["stop_loss_triggered"] is True
    finally:
        orch2.shutdown()

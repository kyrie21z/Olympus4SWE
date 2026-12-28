"""Regression tests for v0.4.0 Wave 4A live acceptance defects (Issue #615)."""

from __future__ import annotations

from io import StringIO
from pathlib import Path
from unittest.mock import patch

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

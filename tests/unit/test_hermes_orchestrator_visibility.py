"""Unit tests for Hermes orchestrator run status, live worker activity, and projection."""

from __future__ import annotations

import sqlite3
import subprocess
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

from olympus.core.contracts import (
    BudgetPolicy,
    RunMode,
    RunStatus,
    WorkerRecord,
    WorkerSpec,
    utc_now,
)
from olympus.core.store import RunStore
from olympus.harness.driver import (
    DriverEvent,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
)
from olympus.session.worker_orchestrator import WorkerOrchestrator, WorkerOrchestratorConfig
from olympus.web.projection import build_run_projection
from olympus.web.schemas import RunProjection


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)


class _DummyHandle:
    def __init__(self, cancelled: threading.Event | None = None) -> None:
        self._cancelled = cancelled

    def cancel(self, reason: str = "") -> None:  # noqa: ARG002
        if self._cancelled is not None:
            self._cancelled.set()


class _EventEmittingDriver:
    name = "fake_ext"

    def __init__(self, runner: Any) -> None:
        self._runner = runner

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: DriverEvent | None = None,
        on_handle: Any = None,
    ) -> TurnOutcome:
        cancelled = threading.Event()
        if on_handle is not None:
            on_handle(_DummyHandle(cancelled))
        try:
            return self._runner(request, on_event, cancelled)
        except TypeError:
            return self._runner(request, on_event)


def _make_orchestrator(
    tmp_path: Path,
    driver: _EventEmittingDriver,
    *,
    flush_interval_s: float = 1.5,
) -> tuple[Path, RunStore, WorkerOrchestrator]:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(worker_driver="fake_ext"),
        driver_registry=DriverRegistry(drivers={"fake_ext": driver}),
        config=WorkerOrchestratorConfig(
            budget_policy=BudgetPolicy(max_llm_calls=10),
            enable_holdout_isolation=False,
            use_bwrap_probe=False,
            activity_flush_interval_s=flush_interval_s,
        ),
    )
    return repo, store, orch


def test_spawn_worker_advances_backing_run_to_running_and_preserves_running_after_exit(
    tmp_path: Path,
) -> None:
    gate = threading.Event()

    def _run(_req: DriverTurnRequest, _on_event: DriverEvent | None) -> TurnOutcome:
        gate.wait(timeout=5.0)
        return TurnOutcome(
            completed=True, stop_reason="completed", final_content="done", steps_taken=3
        )

    _repo, store, orch = _make_orchestrator(tmp_path, _EventEmittingDriver(_run))
    try:
        worker = orch.spawn_worker(
            thread_id="hermes-t1",
            spec=WorkerSpec(
                title="Inspect repo",
                prompt="Check health with token=sk-ant-1234567890abcdef123456",
                worker_role="ops",
                read_only=True,
                workspace_isolation="shared",
            ),
        )
        run_snap = store.get_run(worker.run_id)
        assert run_snap["status"] == RunStatus.RUNNING
        # Secret in task_prompt is redacted on persistence.
        stored_worker = store.get_hermes_worker(worker.worker_id)
        assert stored_worker is not None
        assert "sk-ant-1234567890abcdef123456" not in stored_worker.task_prompt
        assert "[REDACTED:" in stored_worker.task_prompt

        gate.set()
        done = orch.check_workers(
            thread_id="hermes-t1", worker_ids=[worker.worker_id], wait=True, wait_for="all"
        )
        assert done[0].status == "completed"
        # Backing run stays RUNNING after workers exit so Hermes can continue orchestrating.
        assert store.get_run(worker.run_id)["status"] == RunStatus.RUNNING

        # Terminal statuses must never be overwritten back to RUNNING.
        store.set_run_status(worker.run_id, RunStatus.COMPLETED, actor="test", stage="test")
        orch._mark_backing_run_running(worker.run_id, worker_id="wrk-x", worker_role="ops")
        assert store.get_run(worker.run_id)["status"] == RunStatus.COMPLETED
    finally:
        gate.set()
        orch.shutdown()


def test_on_event_throttles_live_activity_updates_and_redacts_secrets(tmp_path: Path) -> None:
    mid_turn_ready = threading.Event()
    release_turn = threading.Event()

    def _run(_req: DriverTurnRequest, on_event: DriverEvent | None) -> TurnOutcome:
        assert on_event is not None
        # Structural event 1: tool started
        on_event(
            "agent.tool_started",
            {"step": 1, "tool": "write_file", "target_hint": "src/rednode/api.py"},
        )
        # Rapid burst of text deltas with secrets & long text (must be throttled & redacted).
        secret_text = (
            "Calling endpoint Authorization: Bearer supersecrettoken987654321 "
            "with api_key=sk-ant-secretvalue1234567890 "
            + ("x" * 240)
        )
        for idx in range(6):
            on_event("text_delta", {"text": f"{secret_text} #{idx}"})
        # Structural event 2: tool finished with secret in target/tool context
        on_event(
            "agent.tool_started",
            {
                "step": 2,
                "tool": "run_bash",
                "target": "curl -H 'Authorization: Bearer topsecretbearer9999' https://api.local",
            },
        )
        mid_turn_ready.set()
        release_turn.wait(timeout=5.0)
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="Implemented API endpoint",
            steps_taken=2,
        )

    _repo, store, orch = _make_orchestrator(
        tmp_path, _EventEmittingDriver(_run), flush_interval_s=30.0
    )
    touch_calls: list[dict[str, Any]] = []
    orig_touch = store.touch_hermes_worker_activity

    def _counting_touch(worker_id: str, **kwargs: Any) -> bool:
        touch_calls.append({"worker_id": worker_id, **kwargs})
        return orig_touch(worker_id, **kwargs)

    store.touch_hermes_worker_activity = _counting_touch  # type: ignore[method-assign]
    try:
        worker = orch.spawn_worker(
            thread_id="hermes-live",
            spec=WorkerSpec(
                title="Implement API",
                prompt="Build API endpoint",
                worker_role="builder",
                write_scope=["README.md"],
            ),
        )
        assert mid_turn_ready.wait(timeout=5.0)
        live_row = store.get_hermes_worker(worker.worker_id)
        assert live_row is not None
        assert live_row.status == "running"
        assert live_row.steps_taken == 2
        assert live_row.last_activity_at is not None
        assert len(live_row.last_action) <= 160
        assert "topsecretbearer9999" not in live_row.last_action
        assert "sk-ant-secretvalue1234567890" not in live_row.last_action
        assert "run_bash" in live_row.last_action
        assert "[REDACTED]" in live_row.last_action
        # Rapid burst of 6 text_delta events inside 30s flush window was throttled down to
        # just the 2 structural tool events (no per-delta DB spam).
        assert len(touch_calls) == 2

        release_turn.set()
        done = orch.check_workers(
            thread_id="hermes-live", worker_ids=[worker.worker_id], wait=True, wait_for="all"
        )
        assert done[0].status == "completed"
        assert done[0].steps_taken == 2
        # Post-exit activity touch cannot overwrite terminal row.
        assert orig_touch(worker.worker_id, steps_taken=99, last_action="stale") is False
    finally:
        release_turn.set()
        orch.shutdown()


def test_projection_exposes_hermes_workers_recent_progress_and_legacy_db_fallback(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.db")
    run_id = "orch-hermes-001"
    store.create_run(
        title="Hermes orchestration (hermes-e352e2f363e0)",
        mode=RunMode.EXECUTION,
        run_id=run_id,
        workflow_name="hermes_orchestrator",
        workspace_root=str(repo),
    )
    store.set_run_status(run_id, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator")
    now = utc_now()

    w_failed = WorkerRecord(
        worker_id="wrk-ops-1",
        thread_id="hermes-e352e2f363e0",
        run_id=run_id,
        title="Check host runtime",
        worker_role="ops",
        status="failed",
        driver_name="pi",
        model="gemini-4-neon",
        steps_taken=13,
        error_message="Probe failed with token=ghp_123456789012345678901234",
        created_at=now - timedelta(minutes=8),
        updated_at=now - timedelta(minutes=6),
        finished_at=now - timedelta(minutes=6),
    )
    w_completed = WorkerRecord(
        worker_id="wrk-ops-2",
        thread_id="hermes-e352e2f363e0",
        run_id=run_id,
        title="Bootstrap service environment",
        worker_role="ops",
        status="completed",
        driver_name="pi",
        model="gemini-4-neon",
        steps_taken=8,
        final_summary="Environment healthy",
        created_at=now - timedelta(minutes=5),
        updated_at=now - timedelta(minutes=3),
        finished_at=now - timedelta(minutes=3),
    )
    w_running = WorkerRecord(
        worker_id="wrk-builder-1",
        thread_id="hermes-e352e2f363e0",
        run_id=run_id,
        title="Implement RedNode gateway",
        worker_role="builder",
        status="running",
        driver_name="pi",
        model="gemini-4-neon",
        worktree_path=str(tmp_path / "sandboxes" / "wrk-builder-1"),
        write_scope=["src/rednode/**"],
        task_prompt="Implement RedNode gateway with api_key=sk-ant-999999999999999999",
        steps_taken=4,
        last_action="write_file · src/rednode/gateway.py",
        last_activity_at=now - timedelta(seconds=10),
        created_at=now - timedelta(minutes=2),
        updated_at=now - timedelta(seconds=10),
    )
    for rec in (w_failed, w_completed, w_running):
        store.create_hermes_worker(rec)

    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="hermes.worker_completed",
        actor="hermes_worker:ops:wrk-ops-2",
        payload={"worker_id": "wrk-ops-2", "steps_taken": 8},
    )
    proj_after_completed = build_run_projection(store, repo, run_id)
    assert proj_after_completed["recent_progress"]["summary"] == "ops 已完成（8 步）"

    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="hermes.worker_spawned",
        actor="hermes",
        payload={"worker_id": "wrk-builder-1", "worker_role": "builder"},
    )
    projection = build_run_projection(store, repo, run_id)
    validated = RunProjection.model_validate(projection)
    assert validated.status == "running"
    assert validated.recent_progress is not None
    assert validated.recent_progress.summary == "builder 运行中"
    assert [w.worker_id for w in validated.hermes_workers] == [
        "wrk-builder-1",
        "wrk-ops-2",
        "wrk-ops-1",
    ]
    assert validated.hermes_workers[0].step_count == 4
    assert validated.hermes_workers[0].last_action == "write_file · src/rednode/gateway.py"
    assert "sk-ant-999999999999999999" not in validated.hermes_workers[0].task_prompt
    assert "ghp_123456789012345678901234" not in (validated.hermes_workers[2].stop_reason or "")

    # Backward compatibility: legacy DB missing hermes_workers table returns empty list cleanly.
    conn = sqlite3.connect(tmp_path / "olympus.db")
    try:
        conn.execute("DROP TABLE hermes_workers")
        conn.commit()
    finally:
        conn.close()
    legacy_projection = build_run_projection(store, repo, run_id)
    assert legacy_projection["hermes_workers"] == []


def test_streaming_text_delta_accumulates_lines_and_redacts_split_token_secrets(
    tmp_path: Path,
) -> None:
    mid_secret_checked = threading.Event()
    proceed_to_summary = threading.Event()

    def _run(_req: DriverTurnRequest, on_event: DriverEvent | None) -> TurnOutcome:
        assert on_event is not None
        # Split Bearer token and API key across incremental replace=False text_delta chunks.
        on_event("text_delta", {"text": "Authorization: Bearer ", "replace": False})
        on_event("text_delta", {"text": "supersecrettoken987654321", "replace": False})
        on_event("text_delta", {"text": " api_key=sk-ant-", "replace": False})
        on_event("text_delta", {"text": "secretvalue1234567890", "replace": False})
        mid_secret_checked.set()
        proceed_to_summary.wait(timeout=5.0)

        # Structural tool event clears the prior text_delta buffer.
        on_event("agent.tool_started", {"step": 1, "tool": "run_bash"})
        # Incremental BPE tokens ending in punctuation must accumulate, not end as ".".
        on_event("text_delta", {"text": "Tests", "replace": False})
        on_event("text_delta", {"text": " pass", "replace": False})
        on_event("text_delta", {"text": ".", "replace": False})
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="Tests pass.",
            steps_taken=1,
        )

    _repo, store, orch = _make_orchestrator(
        tmp_path, _EventEmittingDriver(_run), flush_interval_s=0.0
    )
    try:
        worker = orch.spawn_worker(
            thread_id="hermes-stream",
            spec=WorkerSpec(
                title="Stream verification",
                prompt="Run tests",
                worker_role="builder",
                read_only=True,
                workspace_isolation="shared",
            ),
        )
        assert mid_secret_checked.wait(timeout=5.0)
        mid_row = store.get_hermes_worker(worker.worker_id)
        assert mid_row is not None
        assert "supersecrettoken987654321" not in mid_row.last_action
        assert "secretvalue1234567890" not in mid_row.last_action
        assert "[REDACTED]" in mid_row.last_action
        assert "[REDACTED:" in mid_row.last_action

        proceed_to_summary.set()
        done = orch.check_workers(
            thread_id="hermes-stream",
            worker_ids=[worker.worker_id],
            wait=True,
            wait_for="all",
        )
        assert done[0].status == "completed"
        assert done[0].last_action == "Tests pass."
    finally:
        proceed_to_summary.set()
        orch.shutdown()


def test_shutdown_pauses_backing_run_and_surfaces_cancelled_reason_in_projection(
    tmp_path: Path,
) -> None:
    started = threading.Event()

    def _blocking_run(
        _req: DriverTurnRequest,
        _on_event: DriverEvent | None,
        cancelled: threading.Event,
    ) -> TurnOutcome:
        started.set()
        cancelled.wait(timeout=5.0)
        return TurnOutcome(
            completed=False,
            stop_reason="cancelled",
            final_content="",
            steps_taken=1,
        )

    repo, store, orch = _make_orchestrator(tmp_path, _EventEmittingDriver(_blocking_run))
    worker = orch.spawn_worker(
        thread_id="hermes-shutdown",
        spec=WorkerSpec(
            title="Long running build",
            prompt="Run long build",
            worker_role="builder",
            read_only=True,
            workspace_isolation="shared",
        ),
    )
    assert started.wait(timeout=5.0)
    assert store.get_run(worker.run_id)["status"] == RunStatus.RUNNING

    orch.shutdown(wait=True)

    stored = store.get_hermes_worker(worker.worker_id)
    assert stored is not None
    assert stored.status == "cancelled"
    assert stored.error_message == "WorkerOrchestrator shutting down"
    assert store.get_run(worker.run_id)["status"] == RunStatus.PAUSED

    projection = build_run_projection(store, repo, worker.run_id)
    assert projection["status"] == "paused"
    assert projection["recent_progress"] is not None
    assert "WorkerOrchestrator shutting down" in (
        projection["recent_progress"].get("summary") or ""
    )

    # A subsequent orchestrator resuming the same backing run transitions PAUSED -> RUNNING.
    resumed_orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        execution_drivers=ExecutionDriversConfig(worker_driver="fake_ext"),
        driver_registry=DriverRegistry(
            drivers={
                "fake_ext": _EventEmittingDriver(
                    lambda _req, _ev: TurnOutcome(
                        completed=True,
                        stop_reason="completed",
                        final_content="ok",
                        steps_taken=1,
                    )
                )
            }
        ),
        config=WorkerOrchestratorConfig(
            budget_policy=BudgetPolicy(max_llm_calls=10),
            enable_holdout_isolation=False,
            use_bwrap_probe=False,
        ),
    )
    try:
        resumed_worker = resumed_orch.spawn_worker(
            thread_id="hermes-shutdown",
            spec=WorkerSpec(
                title="Resume build",
                prompt="Resume build",
                worker_role="builder",
                read_only=True,
                workspace_isolation="shared",
            ),
        )
        assert resumed_worker.run_id == worker.run_id
        assert store.get_run(worker.run_id)["status"] == RunStatus.RUNNING
        resumed_orch.check_workers(
            thread_id="hermes-shutdown",
            worker_ids=[resumed_worker.worker_id],
            wait=True,
            wait_for="all",
        )
    finally:
        resumed_orch.shutdown()


def test_hermes_worker_delegation_id_persists_migrates_and_projects(tmp_path: Path) -> None:
    """delegation_id propagates spawn_worker -> SQLite -> projection and migrates legacy DBs."""
    driver = _EventEmittingDriver(
        lambda _req, _ev: TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="indexed notes table",
            steps_taken=2,
        )
    )
    repo, store, orch = _make_orchestrator(tmp_path, driver)
    try:
        worker = orch.spawn_worker(
            thread_id="hermes-del-scope",
            delegation_id="del-perf-round-2",
            spec=WorkerSpec(
                title="Optimize query index",
                prompt="Inspect query plan",
                worker_role="builder",
                read_only=True,
                workspace_isolation="shared",
            ),
        )
        orch.check_workers(
            thread_id="hermes-del-scope",
            worker_ids=[worker.worker_id],
            wait=True,
            wait_for="all",
        )

        stored = store.get_hermes_worker(worker.worker_id)
        assert stored is not None
        assert stored.delegation_id == "del-perf-round-2"

        raw_projection = build_run_projection(store, repo, worker.run_id)
        projection = RunProjection.model_validate(raw_projection)
        assert len(projection.hermes_workers) == 1
        assert projection.hermes_workers[0].worker_id == worker.worker_id
        assert projection.hermes_workers[0].delegation_id == "del-perf-round-2"
        assert projection.hermes_workers[0].started_at
    finally:
        orch.shutdown()

    # Legacy DB without delegation_id column migrates idempotently on reopen.
    legacy_db = tmp_path / "legacy" / "olympus.db"
    legacy_store = RunStore(legacy_db)
    conn = sqlite3.connect(legacy_db)
    try:
        conn.execute("ALTER TABLE hermes_workers DROP COLUMN delegation_id")
        conn.commit()
        cols_before = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(hermes_workers)").fetchall()
        }
        assert "delegation_id" not in cols_before
    finally:
        conn.close()

    migrated = RunStore(legacy_db)
    assert migrated.list_hermes_workers() == []
    conn2 = sqlite3.connect(legacy_db)
    try:
        cols_after = {
            str(r[1]) for r in conn2.execute("PRAGMA table_info(hermes_workers)").fetchall()
        }
        assert "delegation_id" in cols_after
    finally:
        conn2.close()
    assert legacy_store is not None

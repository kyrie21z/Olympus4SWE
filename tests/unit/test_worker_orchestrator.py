"""Unit tests for WorkerOrchestrator deterministic guardrails, worktree isolation & promotion."""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from olympus.core.contracts import BudgetPolicy, WorkerSpec
from olympus.core.store import RunStore
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
)
from olympus.session.worker_orchestrator import (
    ORCHESTRATION_DEPTH_ENV,
    WorkerGuardrailError,
    WorkerOrchestrator,
    WorkerOrchestratorConfig,
)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "a.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


class _FakeHandle:
    def __init__(self, cancelled_event: threading.Event) -> None:
        self._cancelled = cancelled_event
        self.reasons: list[str] = []

    @property
    def supports_steer(self) -> bool:
        return False

    def steer(self, guidance: str, *, source: str) -> bool:
        return False

    def cancel(self, *, reason: str) -> None:
        self.reasons.append(reason)
        self._cancelled.set()


class _FakeDriver:
    name = "fake_ext"

    def __init__(
        self,
        behavior: Callable[[DriverTurnRequest, threading.Event], TurnOutcome],
    ) -> None:
        self._behavior = behavior
        self.requests: list[DriverTurnRequest] = []

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: object = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        self.requests.append(request)
        cancelled = threading.Event()
        handle = _FakeHandle(cancelled)
        if on_handle is not None:
            on_handle(handle)
        return self._behavior(request, cancelled)


def _make_orchestrator(
    tmp_path: Path,
    driver: _FakeDriver,
    *,
    config: WorkerOrchestratorConfig | None = None,
) -> tuple[Path, RunStore, WorkerOrchestrator]:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")
    registry = DriverRegistry(drivers={"fake_ext": driver})
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(
            worker_driver="fake_ext",
            reviewer_driver="fake_ext",
        ),
        driver_registry=registry,
        config=config or WorkerOrchestratorConfig(),
    )
    return repo, store, orch


def test_parallel_worktree_spawn_wait_and_atomic_promote(tmp_path: Path) -> None:
    def _edit(req: DriverTurnRequest, _cancelled: threading.Event) -> TurnOutcome:
        target = "src/a.py" if "a.py" in req.user_prompt else "src/b.py"
        (req.workspace_path / target).write_text(f"# edited by {req.task_id}\n", encoding="utf-8")
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content=f"updated {target}",
            steps_taken=2,
            total_input_tokens=100,
            total_output_tokens=50,
            driver_name="fake_ext",
        )

    driver = _FakeDriver(_edit)
    repo, store, orch = _make_orchestrator(tmp_path, driver)
    try:
        w1 = orch.spawn_worker(
            WorkerSpec(
                title="Edit A",
                prompt="update src/a.py",
                write_scope=["src/a.py"],
                acceptance_spec_hash="sha256:spec-1",
                verification_round=1,
            ),
            thread_id="thr-1",
        )
        w2 = orch.spawn_worker(
            WorkerSpec(
                title="Edit B",
                prompt="update src/b.py",
                write_scope=["src/b.py"],
            ),
            thread_id="thr-1",
        )
        assert w1.worktree_path != w2.worktree_path
        assert w1.worktree_path != str(repo.resolve())

        records = orch.check_workers(
            thread_id="thr-1",
            worker_ids=[w1.worker_id, w2.worker_id],
            wait=True,
            wait_for="all",
            wait_timeout_s=10.0,
        )
        assert {r.status for r in records} == {"completed"}
        assert all(r.diff_patch_path and Path(r.diff_patch_path).is_file() for r in records)

        r1 = orch.promote_worker_changes(w1.worker_id, thread_id="thr-1")
        r2 = orch.promote_worker_changes(w2.worker_id, thread_id="thr-1")
        assert r1.promoted is True
        assert r1.promoted_paths == ["src/a.py"]
        assert r1.acceptance_spec_hash == "sha256:spec-1"
        assert r1.verification_round == 1
        assert r2.promoted is True
        assert r2.promoted_paths == ["src/b.py"]

        assert f"# edited by {w1.worker_id}" in (repo / "src" / "a.py").read_text(encoding="utf-8")
        assert f"# edited by {w2.worker_id}" in (repo / "src" / "b.py").read_text(encoding="utf-8")

        # Sandboxes cleaned up after promote
        assert not Path(w1.worktree_path or "").exists()
        assert not Path(w2.worktree_path or "").exists()

        # SQLite events recorded monotonically
        events = [e.event_type for e in store.list_events(w1.run_id)]
        assert "hermes.worker_spawned" in events
        assert "hermes.worker_completed" in events
        assert "hermes.worker_promoted" in events
    finally:
        orch.shutdown()


def test_concurrency_cap_and_write_scope_overlap_and_readonly_coexistence(tmp_path: Path) -> None:
    gate = threading.Event()

    def _block(req: DriverTurnRequest, cancelled: threading.Event) -> TurnOutcome:
        while not gate.is_set() and not cancelled.is_set():
            gate.wait(timeout=0.05)
        return TurnOutcome(
            completed=not cancelled.is_set(),
            stop_reason="cancelled" if cancelled.is_set() else "completed",
            final_content="done",
            steps_taken=1,
            driver_name="fake_ext",
        )

    driver = _FakeDriver(_block)
    _repo, _store, orch = _make_orchestrator(
        tmp_path,
        driver,
        config=WorkerOrchestratorConfig(max_concurrent_workers=2),
    )
    try:
        w1 = orch.spawn_worker(
            WorkerSpec(title="Writer 1", prompt="edit src", write_scope=["src"]),
            thread_id="thr-2",
        )
        # Overlapping write scope must be blocked
        with pytest.raises(WorkerGuardrailError, match="write_scope conflict"):
            orch.spawn_worker(
                WorkerSpec(title="Writer Overlap", prompt="edit a", write_scope=["src/a.py"]),
                thread_id="thr-2",
            )
        # Read-only explorer CAN run alongside active writer
        w_ro = orch.spawn_worker(
            WorkerSpec(
                title="Explorer",
                prompt="read src",
                worker_role="explorer",
                read_only=True,
            ),
            thread_id="thr-2",
        )
        # Now at concurrency cap (2), a 3rd worker must be blocked
        with pytest.raises(WorkerGuardrailError, match="Max concurrent workers"):
            orch.spawn_worker(
                WorkerSpec(title="Writer 3", prompt="edit readme", write_scope=["README.md"]),
                thread_id="thr-2",
            )

        gate.set()
        done = orch.check_workers(
            thread_id="thr-2",
            worker_ids=[w1.worker_id, w_ro.worker_id],
            wait=True,
            wait_for="all",
            wait_timeout_s=5.0,
        )
        assert {r.status for r in done} == {"completed"}
    finally:
        gate.set()
        orch.shutdown()


def test_recursion_depth_lock_blocks_nested_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = _FakeDriver(
        lambda _req, _c: TurnOutcome(
            completed=True, stop_reason="completed", final_content="ok", steps_taken=1
        )
    )
    monkeypatch.setenv(ORCHESTRATION_DEPTH_ENV, "1")
    _repo, _store, orch = _make_orchestrator(tmp_path, driver)
    try:
        with pytest.raises(WorkerGuardrailError, match="Recursion depth limit"):
            orch.spawn_worker(
                WorkerSpec(title="Nested", prompt="nested task", write_scope=["src/a.py"]),
                thread_id="thr-depth",
            )
        assert driver.requests == []
    finally:
        orch.shutdown()


def test_monotonic_budget_exhaustion_blocks_next_spawn(tmp_path: Path) -> None:
    driver = _FakeDriver(
        lambda _req, _c: TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="ok",
            steps_taken=1,
            total_input_tokens=50,
            total_output_tokens=20,
            driver_name="fake_ext",
        )
    )
    _repo, _store, orch = _make_orchestrator(
        tmp_path,
        driver,
        config=WorkerOrchestratorConfig(
            budget_policy=BudgetPolicy(max_llm_calls=1)
        ),
    )
    try:
        w1 = orch.spawn_worker(
            WorkerSpec(title="First", prompt="do 1", write_scope=["src/a.py"]),
            thread_id="thr-budget",
        )
        orch.check_workers(thread_id="thr-budget", wait=True, wait_for="all", wait_timeout_s=5.0)
        with pytest.raises(WorkerGuardrailError, match="budget exhausted"):
            orch.spawn_worker(
                WorkerSpec(title="Second", prompt="do 2", write_scope=["src/b.py"]),
                thread_id="thr-budget",
            )
        summary = orch.budget_summary("thr-budget")
        assert summary is not None
        assert summary["llm_calls_used"] == 1
        assert summary["total_tokens"] == 70
        assert w1.worker_id
    finally:
        orch.shutdown()


def test_diff_gate_rejects_out_of_scope_and_forbidden_globs(tmp_path: Path) -> None:
    def _rogue_edit(req: DriverTurnRequest, _c: threading.Event) -> TurnOutcome:
        # Touches src/b.py even though write_scope is only src/a.py
        (req.workspace_path / "src" / "b.py").write_text("ROGUE = True\n", encoding="utf-8")
        return TurnOutcome(
            completed=True, stop_reason="completed", final_content="done", steps_taken=1
        )

    driver = _FakeDriver(_rogue_edit)
    repo, _store, orch = _make_orchestrator(
        tmp_path,
        driver,
        config=WorkerOrchestratorConfig(default_forbidden_globs=("**/holdout/**",)),
    )
    try:
        w = orch.spawn_worker(
            WorkerSpec(title="Scoped", prompt="edit a", write_scope=["src/a.py"]),
            thread_id="thr-dg",
        )
        orch.check_workers(thread_id="thr-dg", wait=True, wait_for="all", wait_timeout_s=5.0)
        receipt = orch.promote_worker_changes(w.worker_id, thread_id="thr-dg")
        assert receipt.promoted is False
        assert receipt.diff_gate_passed is False
        assert "src/b.py" in receipt.rejection_reason
        assert receipt.remediation_hint
        # Promotion cannot bypass original strict_scope or widen write_scope
        with pytest.raises(WorkerGuardrailError, match="Cannot relax strict_scope"):
            orch.promote_worker_changes(w.worker_id, thread_id="thr-dg", strict_scope=False)
        with pytest.raises(WorkerGuardrailError, match="Cannot widen allowed_write_scope"):
            orch.promote_worker_changes(
                w.worker_id, thread_id="thr-dg", allowed_write_scope=["src"]
            )
        # Main workspace untouched
        assert (repo / "src" / "b.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    finally:
        orch.shutdown()


def test_promote_detects_baseline_conflict_without_overwriting(tmp_path: Path) -> None:
    def _edit_a(req: DriverTurnRequest, _c: threading.Event) -> TurnOutcome:
        (req.workspace_path / "src" / "a.py").write_text("VALUE = 99\n", encoding="utf-8")
        return TurnOutcome(
            completed=True, stop_reason="completed", final_content="done", steps_taken=1
        )

    driver = _FakeDriver(_edit_a)
    repo, _store, orch = _make_orchestrator(tmp_path, driver)
    try:
        w = orch.spawn_worker(
            WorkerSpec(title="Edit A", prompt="edit a", write_scope=["src/a.py"]),
            thread_id="thr-conflict",
        )
        orch.check_workers(thread_id="thr-conflict", wait=True, wait_for="all", wait_timeout_s=5.0)

        # Simulate concurrent external edit in main workspace after baseline was captured
        (repo / "src" / "a.py").write_text("VALUE = 777\n", encoding="utf-8")

        receipt = orch.promote_worker_changes(w.worker_id, thread_id="thr-conflict")
        assert receipt.promoted is False
        assert receipt.conflict_paths == ["src/a.py"]
        assert "src/a.py" in receipt.remediation_hint
        # Main workspace edit preserved
        assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 777\n"
    finally:
        orch.shutdown()


def test_cancel_worker_and_timeout_watchdog(tmp_path: Path) -> None:
    def _slow(_req: DriverTurnRequest, cancelled: threading.Event) -> TurnOutcome:
        cancelled.wait(timeout=10.0)
        return TurnOutcome(
            completed=False,
            stop_reason="cancelled",
            final_content="",
            steps_taken=1,
            driver_name="fake_ext",
        )

    driver = _FakeDriver(_slow)
    _repo, _store, orch = _make_orchestrator(tmp_path, driver)
    try:
        w = orch.spawn_worker(
            WorkerSpec(title="Slow", prompt="hang", write_scope=["src/a.py"], timeout_s=60),
            thread_id="thr-cancel",
        )
        cancelled = orch.cancel_worker(w.worker_id, thread_id="thr-cancel", reason="user abort")
        assert cancelled.status == "cancelled"
        assert "user abort" in cancelled.error_message
        assert orch.active_worker_ids(thread_id="thr-cancel") == []

        # Also test timeout watchdog via internal callback trigger
        w2 = orch.spawn_worker(
            WorkerSpec(title="Slow2", prompt="hang", write_scope=["src/b.py"], timeout_s=60),
            thread_id="thr-cancel",
        )
        orch._on_worker_timeout(w2.worker_id, 5)
        done = orch.check_workers(
            thread_id="thr-cancel",
            worker_ids=[w2.worker_id],
            wait=True,
            wait_for="all",
            wait_timeout_s=5.0,
        )
        assert done[0].status == "timed_out"
        assert "timeout" in done[0].error_message.lower()
    finally:
        orch.shutdown()


def test_promote_rolls_back_atomically_on_copy_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    def _edit_two(req: DriverTurnRequest, _c: threading.Event) -> TurnOutcome:
        (req.workspace_path / "src" / "a.py").write_text("VALUE = 100\n", encoding="utf-8")
        (req.workspace_path / "src" / "b.py").write_text("VALUE = 200\n", encoding="utf-8")
        return TurnOutcome(
            completed=True, stop_reason="completed", final_content="done", steps_taken=1
        )

    driver = _FakeDriver(_edit_two)
    repo, _store, orch = _make_orchestrator(tmp_path, driver)
    try:
        w = orch.spawn_worker(
            WorkerSpec(title="Two files", prompt="edit a and b", write_scope=["src"]),
            thread_id="thr-rb",
        )
        orch.check_workers(thread_id="thr-rb", wait=True, wait_for="all", wait_timeout_s=5.0)

        real_copy2 = shutil.copy2
        calls = {"n": 0}

        def _flaky_copy2(src: object, dst: object, *args: object, **kwargs: object) -> object:
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("simulated disk full on second file")
            return real_copy2(src, dst, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(shutil, "copy2", _flaky_copy2)
        with pytest.raises(OSError, match="simulated disk full"):
            orch.promote_worker_changes(w.worker_id, thread_id="thr-rb")

        # First file must be rolled back to its original pre-promotion content
        assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 1\n"
        assert (repo / "src" / "b.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    finally:
        orch.shutdown()


def test_auto_driver_fails_closed_when_no_external_driver_eligible(tmp_path: Path) -> None:
    from olympus.harness.driver import ExternalDriverUnavailableError

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(worker_driver="auto"),
        provider=None,
    )
    try:
        with pytest.raises(ExternalDriverUnavailableError):
            orch.spawn_worker(
                WorkerSpec(title="Auto test", prompt="edit a", write_scope=["src/a.py"]),
                thread_id="thr-auto",
            )
    finally:
        orch.shutdown()


def test_shared_isolation_blocks_writable_worker(tmp_path: Path) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="read_only=True"):
        WorkerSpec(
            title="Unsafe shared write",
            prompt="edit directly",
            workspace_isolation="shared",
            read_only=False,
        )

    driver = _FakeDriver(
        lambda _req, _c: TurnOutcome(
            completed=True, stop_reason="completed", final_content="ok", steps_taken=1
        )
    )
    _repo, _store, orch = _make_orchestrator(tmp_path, driver)
    try:
        # Read-only shared worker is permitted and promote returns non-mutating receipt
        w = orch.spawn_worker(
            WorkerSpec(
                title="Safe shared read",
                prompt="inspect",
                worker_role="explorer",
                workspace_isolation="shared",
                read_only=True,
            ),
            thread_id="thr-shared",
        )
        orch.check_workers(thread_id="thr-shared", wait=True, wait_for="all", wait_timeout_s=5.0)
        receipt = orch.promote_worker_changes(w.worker_id, thread_id="thr-shared")
        assert receipt.promoted is False
        assert receipt.diff_gate_passed is True
    finally:
        orch.shutdown()


def test_serial_multi_step_orchestration_sees_promoted_edits_and_repromotes(
    tmp_path: Path,
) -> None:
    seen_step2_content: list[str] = []

    def _step_fn(req: DriverTurnRequest, _c: threading.Event) -> TurnOutcome:
        target = req.workspace_path / "src" / "a.py"
        if "step1" in req.user_prompt:
            target.write_text("VALUE = 10\n", encoding="utf-8")
        else:
            seen_step2_content.append(target.read_text(encoding="utf-8"))
            target.write_text("VALUE = 20\n", encoding="utf-8")
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="ok",
            steps_taken=1,
            total_input_tokens=40,
            total_output_tokens=20,
            driver_name="fake_ext",
        )

    driver = _FakeDriver(_step_fn)
    repo, _store, orch = _make_orchestrator(tmp_path, driver)
    try:
        w1 = orch.spawn_worker(
            WorkerSpec(title="Step 1", prompt="step1", write_scope=["src/a.py"]),
            thread_id="thr-serial",
        )
        orch.check_workers(thread_id="thr-serial", wait=True, wait_for="all", wait_timeout_s=5.0)
        r1 = orch.promote_worker_changes(w1.worker_id, thread_id="thr-serial")
        assert r1.promoted is True
        assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 10\n"

        # Step 2 starts without a git commit; must observe VALUE = 10 and promote cleanly
        w2 = orch.spawn_worker(
            WorkerSpec(title="Step 2", prompt="step2", write_scope=["src/a.py"]),
            thread_id="thr-serial",
        )
        orch.check_workers(thread_id="thr-serial", wait=True, wait_for="all", wait_timeout_s=5.0)
        assert seen_step2_content == ["VALUE = 10\n"]
        r2 = orch.promote_worker_changes(w2.worker_id, thread_id="thr-serial")
        assert r2.promoted is True
        assert r2.conflict_paths == []
        assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 20\n"
    finally:
        orch.shutdown()


def test_parallel_budget_accounting_no_race_and_persists_across_restarts(
    tmp_path: Path,
) -> None:
    barrier = threading.Barrier(2, timeout=5.0)

    def _parallel_fn(req: DriverTurnRequest, _c: threading.Event) -> TurnOutcome:
        barrier.wait()
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="ok",
            steps_taken=1,
            total_input_tokens=100,
            total_output_tokens=50,
            driver_name="fake_ext",
        )

    driver = _FakeDriver(_parallel_fn)
    repo, store, orch = _make_orchestrator(
        tmp_path,
        driver,
        config=WorkerOrchestratorConfig(
            budget_policy=BudgetPolicy(max_llm_calls=2)
        ),
    )
    try:
        orch.spawn_worker(
            WorkerSpec(title="P1", prompt="p1", write_scope=["src/a.py"]),
            thread_id="thr-pbudget",
        )
        orch.spawn_worker(
            WorkerSpec(title="P2", prompt="p2", write_scope=["src/b.py"]),
            thread_id="thr-pbudget",
        )
        orch.check_workers(thread_id="thr-pbudget", wait=True, wait_for="all", wait_timeout_s=5.0)
        summary = orch.budget_summary("thr-pbudget")
        assert summary is not None
        assert summary["llm_calls_used"] == 2
        assert summary["total_tokens"] == 300
    finally:
        orch.shutdown()

    # Reconstruct a fresh WorkerOrchestrator on the same SQLite store (simulating restart)
    orch2 = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        execution_drivers=ExecutionDriversConfig(worker_driver="fake_ext"),
        driver_registry=DriverRegistry(drivers={"fake_ext": driver}),
        config=WorkerOrchestratorConfig(
            budget_policy=BudgetPolicy(max_llm_calls=2)
        ),
    )
    try:
        summary2 = orch2.budget_summary("thr-pbudget")
        assert summary2 is not None
        assert summary2["llm_calls_used"] == 2
        assert summary2["total_tokens"] == 300
        with pytest.raises(WorkerGuardrailError, match="budget exhausted"):
            orch2.spawn_worker(
                WorkerSpec(title="P3", prompt="p3", write_scope=["src/a.py"]),
                thread_id="thr-pbudget",
            )
    finally:
        orch2.shutdown()


def test_shutdown_cancels_active_workers_and_slow_cancel_frees_slot(tmp_path: Path) -> None:
    unblock_stubborn = threading.Event()

    def _stubborn(req: DriverTurnRequest, cancelled: threading.Event) -> TurnOutcome:
        if "stubborn" in req.user_prompt:
            # Ignores handle.cancel briefly to simulate slow child exit
            unblock_stubborn.wait(timeout=5.0)
        else:
            cancelled.wait(timeout=10.0)
        return TurnOutcome(
            completed=False,
            stop_reason="cancelled",
            final_content="",
            steps_taken=1,
            driver_name="fake_ext",
        )

    driver = _FakeDriver(_stubborn)
    _repo, _store, orch = _make_orchestrator(
        tmp_path,
        driver,
        config=WorkerOrchestratorConfig(max_concurrent_workers=1),
    )
    try:
        w1 = orch.spawn_worker(
            WorkerSpec(title="Stubborn", prompt="stubborn", write_scope=["src/a.py"]),
            thread_id="thr-slot",
        )
        # Fast cancel timeout forces immediate slot eviction
        cancelled = orch.cancel_worker(
            w1.worker_id, thread_id="thr-slot", reason="force free", wait_s=0.05
        )
        assert cancelled.status == "cancelled"
        assert orch.active_worker_ids(thread_id="thr-slot") == []

        # Slot & write_scope must be immediately reusable
        w2 = orch.spawn_worker(
            WorkerSpec(title="Replacement", prompt="normal", write_scope=["src/a.py"]),
            thread_id="thr-slot",
        )
        assert w2.status == "running"
    finally:
        unblock_stubborn.set()
        # shutdown() must cancel w2 via handle.cancel rather than hanging forever
        orch.shutdown(wait=True)


@pytest.mark.real_driver_resolution
def test_read_only_worker_routes_to_reviewer_slot_and_skips_antigravity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from olympus.harness.driver import DriverRegistry, ExecutionDriversConfig
    from olympus.session.worker_orchestrator import WorkerOrchestrator

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = RunStore(tmp_path / "state.db")

    class _RemoteProvider:
        provider_name = "remote"
        model_name = "gpt-5.4"
        supports_external_driver = True

    class _NamedDriver:
        def __init__(self, name: str) -> None:
            self.name = name

        def run_turn(self, _request: DriverTurnRequest, **_kw: object) -> TurnOutcome:
            return TurnOutcome(
                completed=True,
                stop_reason="final_response",
                final_content="ok",
                steps_taken=1,
                driver_name=self.name,
            )

    registry = DriverRegistry(
        drivers={
            "pi": _NamedDriver("pi"),
            "antigravity": _NamedDriver("antigravity"),
        }
    )
    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: True)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.antigravity.antigravity_available", lambda: True)

    # 1. Worker slot uses antigravity; reviewer slot is pi@review-model -> read_only uses reviewer.
    orch = WorkerOrchestrator(
        workspace_root=repo,
        state_dir=tmp_path / "state1",
        store=store,
        provider=_RemoteProvider(),  # type: ignore[arg-type]
        driver_registry=registry,
        execution_drivers=ExecutionDriversConfig.resolve(
            worker_driver="antigravity@gemini-4-neon-high",
            reviewer_driver="pi@review-model",
        ),
    )
    try:
        writable_driver, writable_model, _ = orch._resolve_driver_target(
            WorkerSpec(title="Edit", prompt="edit", write_scope=["src/a.py"], read_only=False),
            run_id="run-1",
        )
        assert writable_driver.name == "antigravity"
        assert writable_model == "gemini-4-neon-high"

        ro_driver, ro_model, _ = orch._resolve_driver_target(
            WorkerSpec(title="Inspect", prompt="inspect", read_only=True),
            run_id="run-1",
        )
        assert ro_driver.name == "pi"
        assert ro_model == "review-model"
    finally:
        orch.shutdown()

    # 2. Even if reviewer_driver uses antigravity, read_only falls back to a read-only driver.
    orch2 = WorkerOrchestrator(
        workspace_root=repo,
        state_dir=tmp_path / "state2",
        store=store,
        provider=_RemoteProvider(),  # type: ignore[arg-type]
        driver_registry=registry,
        execution_drivers=ExecutionDriversConfig.resolve(
            worker_driver="antigravity@gemini-4-neon-high",
            reviewer_driver="antigravity@gemini-4-neon-high",
        ),
    )
    try:
        ro_driver2, _, _ = orch2._resolve_driver_target(
            WorkerSpec(title="Inspect", prompt="inspect", read_only=True),
            run_id="run-2",
        )
        assert ro_driver2.name == "pi"
    finally:
        orch2.shutdown()

    # 3. Explicit read-only-capable worker_driver with reviewer_driver="auto" preserves worker slot.
    fake_registry = DriverRegistry(drivers={"fake_ext": _NamedDriver("fake_ext")})
    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: False)
    orch3 = WorkerOrchestrator(
        workspace_root=repo,
        state_dir=tmp_path / "state3",
        store=store,
        provider=None,
        driver_registry=fake_registry,
        execution_drivers=ExecutionDriversConfig.resolve(
            worker_driver="fake_ext",
            reviewer_driver="auto",
        ),
    )
    try:
        ro_driver3, _, _ = orch3._resolve_driver_target(
            WorkerSpec(title="Inspect", prompt="inspect", read_only=True),
            run_id="run-3",
        )
        assert ro_driver3.name == "fake_ext"
    finally:
        orch3.shutdown()


def test_ops_worker_does_not_default_to_low_step_cap_and_honors_explicit_cap(
    tmp_path: Path,
) -> None:
    from olympus.harness.driver import DriverRegistry
    from olympus.session.worker_orchestrator import WorkerOrchestrator, WorkerOrchestratorConfig

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = RunStore(tmp_path / "state.db")

    seen_requests: list[DriverTurnRequest] = []

    class _CapturingDriver:
        name = "pi"

        def run_turn(self, request: DriverTurnRequest, **_kw: object) -> TurnOutcome:
            seen_requests.append(request)
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content="ok",
                steps_taken=1,
                driver_name="pi",
            )

    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        driver_registry=DriverRegistry({"pi": _CapturingDriver()}),
        config=WorkerOrchestratorConfig(),
    )
    try:
        w_default = orch.spawn_worker(
            WorkerSpec(
                title="Default ops worker",
                prompt="Run diagnostics",
                worker_role="ops",
                workspace_isolation="shared",
                read_only=False,
                driver="pi",
            ),
            thread_id="thr-ops-cap",
        )
        orch.check_workers(
            thread_id="thr-ops-cap",
            worker_ids=[w_default.worker_id],
            wait=True,
            wait_for="all",
            wait_timeout_s=5.0,
        )
        w_explicit = orch.spawn_worker(
            WorkerSpec(
                title="Explicit cap ops worker",
                prompt="Run bounded ops",
                worker_role="ops",
                workspace_isolation="shared",
                read_only=False,
                driver="pi",
                max_steps=45,
            ),
            thread_id="thr-ops-cap",
        )
        orch.check_workers(
            thread_id="thr-ops-cap",
            worker_ids=[w_explicit.worker_id],
            wait=True,
            wait_for="all",
            wait_timeout_s=5.0,
        )
    finally:
        orch.shutdown()

    by_task = {req.task_id: req for req in seen_requests}
    assert by_task[w_default.worker_id].max_steps is None
    assert by_task[w_explicit.worker_id].max_steps == 45


def test_verifier_routes_to_reviewer_slot_without_forcing_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from olympus.harness.driver import DriverRegistry, ExecutionDriversConfig
    from olympus.session.worker_orchestrator import WorkerOrchestrator

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = RunStore(tmp_path / "state.db")

    class _RemoteProvider:
        provider_name = "remote"
        model_name = "gpt-5.4"
        supports_external_driver = True

    class _NamedDriver:
        def __init__(self, name: str) -> None:
            self.name = name

        def run_turn(self, _request: DriverTurnRequest, **_kw: object) -> TurnOutcome:
            return TurnOutcome(
                completed=True,
                stop_reason="final_response",
                final_content="ok",
                steps_taken=1,
                driver_name=self.name,
            )

    registry = DriverRegistry(
        drivers={
            "pi": _NamedDriver("pi"),
            "antigravity": _NamedDriver("antigravity"),
        }
    )
    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: True)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.antigravity.antigravity_available", lambda: True)

    orch = WorkerOrchestrator(
        workspace_root=repo,
        state_dir=tmp_path / "state",
        store=store,
        provider=_RemoteProvider(),  # type: ignore[arg-type]
        driver_registry=registry,
        execution_drivers=ExecutionDriversConfig.resolve(
            worker_driver="pi@worker-model",
            reviewer_driver="antigravity@reviewer-model",
        ),
    )
    try:
        # Runtime-enabled verifier (read_only=False) stays on reviewer slot without fallback.
        v_driver, v_model, _ = orch._resolve_driver_target(
            WorkerSpec(
                title="Runtime verifier",
                prompt="verify",
                worker_role="verifier",
                workspace_isolation="worktree",
                read_only=False,
            ),
            run_id="run-v1",
        )
        assert v_driver.name == "antigravity"
        assert v_model == "reviewer-model"

        # Explicit read_only=True verifier still enforces read-only driver fallback.
        ro_driver, _, _ = orch._resolve_driver_target(
            WorkerSpec(
                title="Read-only verifier",
                prompt="verify",
                worker_role="verifier",
                workspace_isolation="shared",
                read_only=True,
            ),
            run_id="run-v2",
        )
        assert ro_driver.name == "pi"
    finally:
        orch.shutdown()


def test_worker_default_timeout_uses_high_watermark_and_honors_explicit_spec_override(
    tmp_path: Path,
) -> None:
    from olympus.core.contracts import DEFAULT_WORKER_TIMEOUT_S

    captured: list[DriverTurnRequest] = []

    def _capture(req: DriverTurnRequest, _cancelled: threading.Event) -> TurnOutcome:
        captured.append(req)
        return TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content="ok",
            steps_taken=1,
            driver_name="fake_ext",
        )

    assert WorkerOrchestratorConfig().default_timeout_s == DEFAULT_WORKER_TIMEOUT_S
    assert DEFAULT_WORKER_TIMEOUT_S >= 1800

    # 1. Omitted WorkerSpec.timeout_s defers to default_timeout_s (1800s default).
    spec_default = WorkerSpec(
        title="Inspect files",
        prompt="Read README",
        worker_role="explorer",
        workspace_isolation="shared",
        read_only=True,
    )
    assert spec_default.timeout_s is None

    driver = _FakeDriver(_capture)
    _repo, _store, orch = _make_orchestrator(tmp_path / "default_cfg", driver)
    try:
        w_default = orch.spawn_worker(spec_default, thread_id="thr-timeout")
        assert w_default.timeout_s == DEFAULT_WORKER_TIMEOUT_S

        # Explicit Python API timeout_s is still honored.
        w_explicit = orch.spawn_worker(
            WorkerSpec(
                title="Explicit short timeout",
                prompt="Fast probe",
                worker_role="ops",
                workspace_isolation="shared",
                read_only=False,
                timeout_s=60,
            ),
            thread_id="thr-timeout",
        )
        assert w_explicit.timeout_s == 60
        orch.check_workers(thread_id="thr-timeout", wait=True, wait_for="all", wait_timeout_s=5.0)
    finally:
        orch.shutdown()

    assert captured
    ro_prompt = captured[0].system_prompt.lower()
    assert "read/grep/find/ls" in ro_prompt
    assert "no bash/shell" in ro_prompt

    # 2. Custom WorkerOrchestratorConfig.default_timeout_s is no longer masked by WorkerSpec.
    _repo2, _store2, orch_custom = _make_orchestrator(
        tmp_path / "custom_cfg",
        _FakeDriver(_capture),
        config=WorkerOrchestratorConfig(default_timeout_s=900),
    )
    try:
        w_custom = orch_custom.spawn_worker(spec_default, thread_id="thr-custom")
        assert w_custom.timeout_s == 900
        orch_custom.check_workers(
            thread_id="thr-custom", wait=True, wait_for="all", wait_timeout_s=5.0
        )
    finally:
        orch_custom.shutdown()

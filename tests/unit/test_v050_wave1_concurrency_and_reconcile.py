"""v0.5.0 Wave 1 unit tests: backend concurrency foundation and cold reconciliation."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from olympus.core.contracts import (
    BudgetPolicy,
    DelegationRecord,
    RunMode,
    RunStatus,
    WorkerRecord,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore, _run_sqlite_retry
from olympus.providers.base import LLMProvider, ToolSpec
from olympus.providers.types import ChatMessage, LLMResponse
from olympus.session.hermes import active_delegation_scope
from olympus.session.provisioning import ProjectProvisioner
from olympus.session.zeus import (
    ZeusConfig,
    ZeusService,
    ZeusToolkit,
    build_default_project_hermes_bridge,
)
from olympus.session.zeus_mcp import ZeusMcpBridge
from olympus.web.server import AriadneApp, create_fastapi_app, serve_ariadne
from olympus.web.supervisor import (
    DEFAULT_SUPERVISOR_MAX_WORKERS,
    SUPERVISOR_MAX_WORKERS_ENV,
    RunSupervisor,
)


def _post_mcp(
    url: str,
    token: str,
    payload: dict[str, Any],
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - localhost test
        return json.loads(resp.read().decode("utf-8"))


class _SlowGateProvider(LLMProvider):
    """Thread-safe test provider that blocks calls matching a keyword until released."""

    provider_name = "mock"
    model_name = "mock-concurrent"

    def __init__(
        self,
        *,
        block_keyword: str,
        enter_event: threading.Event,
        release_event: threading.Event,
        fail_keyword: str | None = None,
        clarify_keyword: str | None = None,
    ) -> None:
        self._block_keyword = block_keyword
        self._enter_event = enter_event
        self._release_event = release_event
        self._fail_keyword = fail_keyword
        self._clarify_keyword = clarify_keyword

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        del tools, temperature, max_tokens
        joined = "\n".join(msg.content for msg in messages)
        if self._fail_keyword and self._fail_keyword in joined:
            raise RuntimeError("Simulated Hermes provider crash")
        if self._clarify_keyword and self._clarify_keyword in joined:
            return LLMResponse(
                content="Should we persist cache state in SQLite or PostgreSQL?",
                tool_calls=(),
            )
        if self._block_keyword in joined:
            self._enter_event.set()
            assert self._release_event.wait(timeout=10.0), "Timed out waiting to release Project A"
            return LLMResponse(content="Project A completed after unblock.", tool_calls=())
        return LLMResponse(content="Project B completed immediately.", tool_calls=())


# ---------------------------------------------------------------------------
# 1. SQLite per-db_path write lock & bounded busy retry
# ---------------------------------------------------------------------------


def test_run_store_8_thread_concurrent_writes_zero_locked(tmp_path: Path) -> None:
    """8 threads x 40 writes (320 txns) across distinct RunStore handles hit 0 locked errors."""
    db_path = tmp_path / "olympus.db"
    # Prime DB once and also let worker threads instantiate separate RunStore handles.
    RunStore(db_path)

    threads_count = 8
    writes_per_thread = 40
    errors: list[BaseException] = []
    created_ids: list[str] = []
    ids_lock = threading.Lock()
    barrier = threading.Barrier(threads_count)

    def _worker(tid: int) -> None:
        try:
            local_store = RunStore(db_path)
            barrier.wait(timeout=5.0)
            for idx in range(writes_per_thread):
                rid = local_store.create_run(
                    title=f"t{tid}-r{idx}",
                    mode=RunMode.EXECUTION,
                    budget_policy=BudgetPolicy(),
                )
                local_store.append_event(
                    run_id=rid,
                    stage="orchestrate",
                    event_type="task.note",
                    actor=f"worker-{tid}",
                    payload={"idx": idx},
                )
                local_store.set_run_status(
                    rid,
                    RunStatus.RUNNING,
                    actor=f"worker-{tid}",
                    stage="orchestrate",
                )
                with ids_lock:
                    created_ids.append(rid)
        except BaseException as exc:  # noqa: BLE001
            with ids_lock:
                errors.append(exc)

    workers = [threading.Thread(target=_worker, args=(i,)) for i in range(threads_count)]
    for t in workers:
        t.start()
    for t in workers:
        t.join(timeout=30.0)
        assert not t.is_alive()

    assert errors == [], f"Unexpected concurrent RunStore errors: {errors}"
    assert len(created_ids) == threads_count * writes_per_thread
    verify_store = RunStore(db_path)
    assert len(verify_store.list_runs(limit=1000)) == threads_count * writes_per_thread


def test_global_store_8_thread_concurrent_writes_zero_locked(tmp_path: Path) -> None:
    """8 threads x 40 delegation + message writes to GlobalStore hit 0 locked errors."""
    db_path = tmp_path / "global.db"
    bootstrap = GlobalStore(db_path)
    zthread = bootstrap.get_or_create_zeus_thread(title="Stress Zeus")

    threads_count = 8
    writes_per_thread = 40
    errors: list[BaseException] = []
    err_lock = threading.Lock()
    barrier = threading.Barrier(threads_count)

    def _worker(tid: int) -> None:
        try:
            local_store = GlobalStore(db_path)
            barrier.wait(timeout=5.0)
            for idx in range(writes_per_thread):
                rec = local_store.create_delegation(
                    DelegationRecord(
                        zeus_thread_id=zthread.thread_id,
                        kind="project_hermes",
                        objective=f"task-{tid}-{idx}",
                        status="dispatched",
                    )
                )
                local_store.update_delegation(
                    rec.delegation_id,
                    status="running",
                    summary=f"started-{tid}-{idx}",
                )
                local_store.update_delegation(
                    rec.delegation_id,
                    status="completed",
                    summary=f"done-{tid}-{idx}",
                )
        except BaseException as exc:  # noqa: BLE001
            with err_lock:
                errors.append(exc)

    workers = [threading.Thread(target=_worker, args=(i,)) for i in range(threads_count)]
    for t in workers:
        t.start()
    for t in workers:
        t.join(timeout=30.0)
        assert not t.is_alive()

    assert errors == [], f"Unexpected concurrent GlobalStore errors: {errors}"
    all_dels = bootstrap.list_delegations(zeus_thread_id=zthread.thread_id)
    assert len(all_dels) == threads_count * writes_per_thread
    assert all(d.status == "completed" for d in all_dels)


def test_sqlite_retry_recovers_transient_busy_and_bounds_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transient locked/busy OperationalErrors retry up to max_retries; non-busy fail fast."""
    sleeps: list[float] = []
    monkeypatch.setattr("olympus.core.store.time.sleep", sleeps.append)

    attempts = 0

    def _flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    assert _run_sqlite_retry(_flaky, max_retries=5) == "ok"
    assert attempts == 4
    assert len(sleeps) == 3

    always_busy_attempts = 0

    def _always_busy() -> str:
        nonlocal always_busy_attempts
        always_busy_attempts += 1
        raise sqlite3.OperationalError("database is busy")

    with pytest.raises(sqlite3.OperationalError, match="busy"):
        _run_sqlite_retry(_always_busy, max_retries=3)
    assert always_busy_attempts == 4

    non_busy_attempts = 0

    def _syntax_err() -> str:
        nonlocal non_busy_attempts
        non_busy_attempts += 1
        raise sqlite3.OperationalError("no such table: missing")

    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        _run_sqlite_retry(_syntax_err, max_retries=5)
    assert non_busy_attempts == 1


def test_per_db_path_locks_are_isolated_across_different_databases(tmp_path: Path) -> None:
    """Same canonical DB path shares one RLock; distinct DB files have distinct locks."""
    db_a = tmp_path / "proj_a" / "olympus.db"
    db_b = tmp_path / "proj_b" / "olympus.db"
    store_a1 = RunStore(db_a)
    store_a2 = RunStore(tmp_path / "proj_a" / "." / "olympus.db")
    store_b = RunStore(db_b)
    assert store_a1._write_lock is store_a2._write_lock
    assert store_a1._write_lock is not store_b._write_lock


# ---------------------------------------------------------------------------
# 2. Zeus non-blocking multi-project concurrent dispatch
# ---------------------------------------------------------------------------


def test_zeus_mcp_exec_lock_does_not_serialize_concurrent_tool_calls(tmp_path: Path) -> None:
    """ZeusMcpBridge runs concurrent tool calls without holding _exec_lock across I/O."""
    a_entered = threading.Event()
    b_finished = threading.Event()
    release_a = threading.Event()

    class _ConcurrentFakeToolkit:
        def tool_specs(self) -> list[ToolSpec]:
            return [
                ToolSpec(
                    name="delegate_to_project",
                    description="Fake concurrent delegate",
                    parameters={
                        "type": "object",
                        "properties": {"project_ref": {"type": "string"}},
                        "required": ["project_ref"],
                    },
                )
            ]

        def execute(self, name: str, arguments: dict[str, Any]) -> str:
            ref = str(arguments.get("project_ref") or "")
            if ref == "proj-a":
                a_entered.set()
                assert release_a.wait(timeout=5.0), "Project B was blocked by Project A!"
                return json.dumps({"ok": True, "project_slug": "proj-a"})
            b_finished.set()
            return json.dumps({"ok": True, "project_slug": ref})

    store = GlobalStore(tmp_path / "global.db")
    zthread = store.get_or_create_zeus_thread(title="MCP Concurrent")
    bridge = ZeusMcpBridge(
        toolkit=_ConcurrentFakeToolkit(),
        store=store,
        zeus_thread_id=zthread.thread_id,
        user_message_id="zmsg-1",
        olympus_home=tmp_path,
        max_tool_calls=10,
    )
    bridge.start()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(
                _post_mcp,
                bridge.mcp_url,
                bridge.token,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "delegate_to_project",
                        "arguments": {"project_ref": "proj-a"},
                    },
                },
            )
            assert a_entered.wait(timeout=5.0)

            t0 = time.monotonic()
            fut_b = pool.submit(
                _post_mcp,
                bridge.mcp_url,
                bridge.token,
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "delegate_to_project",
                        "arguments": {"project_ref": "proj-b"},
                    },
                },
            )
            res_b = fut_b.result(timeout=5.0)
            elapsed_b = time.monotonic() - t0
            assert b_finished.is_set()
            assert not fut_a.done(), "Project B must finish while Project A is still blocked"
            assert elapsed_b < 2.0

            release_a.set()
            res_a = fut_a.result(timeout=5.0)
            assert res_a["result"]["isError"] is False
            assert res_b["result"]["isError"] is False
        assert bridge.tool_calls_executed == 2
    finally:
        bridge.close()


def test_zeus_non_blocking_async_dispatch_project_a_never_blocks_project_b(
    tmp_path: Path,
) -> None:
    """Single Zeus dispatching Project A (slow) + Project B returns immediately for both."""
    olympus_home = tmp_path / "olympus-home"
    repos_root = tmp_path / "repos"
    repo_a = repos_root / "proj-a"
    repo_b = repos_root / "proj-b"
    repo_a.mkdir(parents=True)
    repo_b.mkdir(parents=True)
    (repo_a / "README.md").write_text("# Project A\n", encoding="utf-8")
    (repo_b / "README.md").write_text("# Project B\n", encoding="utf-8")

    provisioner = ProjectProvisioner(olympus_home=olympus_home, allowed_roots=(repos_root,))
    provisioner.register_project(root_path=repo_a, name="Project A", slug="proj-a")
    provisioner.register_project(root_path=repo_b, name="Project B", slug="proj-b")

    a_entered = threading.Event()
    release_a = threading.Event()
    provider = _SlowGateProvider(
        block_keyword="SLOW_TASK_A",
        enter_event=a_entered,
        release_event=release_a,
    )
    zeus = ZeusService(
        provider=provider,
        config=ZeusConfig(
            olympus_home=olympus_home,
            allowed_roots=(repos_root,),
            record_only=True,
            wait=False,
        ),
        provisioner=provisioner,
    )
    zthread = zeus.get_or_create_thread()
    toolkit = ZeusToolkit(
        service=zeus,
        thread_id=zthread.thread_id,
        user_message_id="zmsg-parallel",
    )

    try:
        t0 = time.monotonic()
        raw_a = toolkit.execute(
            "delegate_to_project",
            {"project_ref": "proj-a", "objective": "Run SLOW_TASK_A", "mode": "async"},
        )
        raw_b = toolkit.execute(
            "delegate_to_project",
            {"project_ref": "proj-b", "objective": "Run FAST_TASK_B", "mode": "async"},
        )
        dispatch_elapsed = time.monotonic() - t0
        res_a = json.loads(raw_a)
        res_b = json.loads(raw_b)

        assert dispatch_elapsed < 2.0
        assert res_a["ok"] is True
        assert res_b["ok"] is True
        del_a_id = res_a["delegation"]["delegation_id"]
        del_b_id = res_b["delegation"]["delegation_id"]
        assert del_a_id != del_b_id
        assert res_a["ground_truth"]["async_dispatched"] is True
        assert res_b["ground_truth"]["async_dispatched"] is True

        # Project A has entered Hermes and is blocked; Project B finishes independently.
        assert a_entered.wait(timeout=5.0)
        bridge = zeus.project_bridge
        assert hasattr(bridge, "wait_delegation")
        bridge.wait_delegation(del_b_id, timeout=5.0)

        # Wait briefly for post-turn writeback of B to commit while A is still blocked.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if zeus.store.get_delegation(del_b_id).status == "completed":
                break
            time.sleep(0.02)
        assert zeus.store.get_delegation(del_b_id).status == "completed"
        assert zeus.store.get_delegation(del_a_id).status == "running"

        # Now unblock Project A and verify clean completion writeback.
        release_a.set()
        bridge.wait_all(timeout=5.0)
        assert zeus.store.get_delegation(del_a_id).status == "completed"
        assert zeus.active_async_delegation_ids() == []
    finally:
        release_a.set()
        zeus.close(wait=True)


def test_zeus_async_dispatch_persists_failure_and_escalation_without_silent_drop(
    tmp_path: Path,
) -> None:
    """Async Hermes failure marks delegation failed; clarification materializes escalation."""
    olympus_home = tmp_path / "olympus-home"
    repos_root = tmp_path / "repos"
    repo_fail = repos_root / "proj-fail"
    repo_esc = repos_root / "proj-esc"
    repo_fail.mkdir(parents=True)
    repo_esc.mkdir(parents=True)
    provisioner = ProjectProvisioner(olympus_home=olympus_home, allowed_roots=(repos_root,))
    provisioner.register_project(root_path=repo_fail, name="Proj Fail", slug="proj-fail")
    provisioner.register_project(root_path=repo_esc, name="Proj Esc", slug="proj-esc")

    dummy_enter = threading.Event()
    dummy_release = threading.Event()
    dummy_release.set()
    provider = _SlowGateProvider(
        block_keyword="NEVER_MATCH",
        enter_event=dummy_enter,
        release_event=dummy_release,
        fail_keyword="CRASH_NOW",
        clarify_keyword="NEED_RULING",
    )
    zeus = ZeusService(
        provider=provider,
        config=ZeusConfig(
            olympus_home=olympus_home,
            allowed_roots=(repos_root,),
            record_only=True,
            wait=False,
        ),
        provisioner=provisioner,
    )
    zthread = zeus.get_or_create_thread()
    toolkit = ZeusToolkit(service=zeus, thread_id=zthread.thread_id, user_message_id="zmsg-err")

    try:
        res_fail = json.loads(
            toolkit.execute(
                "delegate_to_project",
                {"project_ref": "proj-fail", "objective": "Trigger CRASH_NOW", "mode": "async"},
            )
        )
        res_esc = json.loads(
            toolkit.execute(
                "delegate_to_project",
                {"project_ref": "proj-esc", "objective": "Trigger NEED_RULING", "mode": "async"},
            )
        )
        del_fail_id = res_fail["delegation"]["delegation_id"]
        del_esc_id = res_esc["delegation"]["delegation_id"]

        zeus.project_bridge.wait_all(timeout=5.0)  # type: ignore[attr-defined]

        failed_rec = zeus.store.get_delegation(del_fail_id)
        assert failed_rec.status == "failed"

        esc_rec = zeus.store.get_delegation(del_esc_id)
        assert esc_rec.status == "awaiting_human"
        escs = zeus.store.list_escalations(delegation_id=del_esc_id)
        assert len(escs) == 1
    finally:
        zeus.close(wait=True)


def test_default_bridge_sync_mode_remains_synchronous(tmp_path: Path) -> None:
    """mode='sync' executes synchronously and returns completed result directly."""
    olympus_home = tmp_path / "olympus-home"
    repos_root = tmp_path / "repos"
    repo = repos_root / "sync-app"
    repo.mkdir(parents=True)
    provisioner = ProjectProvisioner(olympus_home=olympus_home, allowed_roots=(repos_root,))
    project = provisioner.register_project(root_path=repo, name="Sync App", slug="sync-app").project

    enter = threading.Event()
    release = threading.Event()
    release.set()
    bridge = build_default_project_hermes_bridge(
        provider=_SlowGateProvider(
            block_keyword="NEVER",
            enter_event=enter,
            release_event=release,
        ),
        config=ZeusConfig(olympus_home=olympus_home, record_only=True, wait=False),
    )
    try:
        with active_delegation_scope(None):
            res = bridge(project, "Quick sync check", [], "sync")
        assert res.status == "completed"
        assert res.ground_truth.get("async_dispatched") is None
    finally:
        bridge.shutdown(wait=True)


def test_cross_instance_zeus_async_dispatch_serializes_same_project_and_shares_visibility(
    tmp_path: Path,
) -> None:
    """Separate ZeusService instances sharing olympus_home serialize same-project turns."""
    olympus_home = tmp_path / "olympus-home"
    repos_root = tmp_path / "repos"
    repo_a = repos_root / "proj-a"
    repo_a.mkdir(parents=True)
    provisioner = ProjectProvisioner(olympus_home=olympus_home, allowed_roots=(repos_root,))
    provisioner.register_project(root_path=repo_a, name="Proj A", slug="proj-a")

    t1_entered = threading.Event()
    t1_release = threading.Event()
    provider = _SlowGateProvider(
        block_keyword="TURN_ONE",
        enter_event=t1_entered,
        release_event=t1_release,
    )
    cfg = ZeusConfig(
        olympus_home=olympus_home,
        allowed_roots=(repos_root,),
        record_only=True,
        wait=False,
    )
    zeus1 = ZeusService(provider=provider, config=cfg, provisioner=provisioner)
    zeus2 = ZeusService(provider=provider, config=cfg, provisioner=provisioner)
    zthread = zeus1.get_or_create_thread()
    tk1 = ZeusToolkit(service=zeus1, thread_id=zthread.thread_id, user_message_id="zmsg-1")
    tk2 = ZeusToolkit(service=zeus2, thread_id=zthread.thread_id, user_message_id="zmsg-2")

    try:
        r1 = json.loads(
            tk1.execute(
                "delegate_to_project",
                {"project_ref": "proj-a", "objective": "Run TURN_ONE", "mode": "async"},
            )
        )
        del1_id = r1["delegation"]["delegation_id"]
        assert t1_entered.wait(timeout=5.0)
        # Second ZeusService instance sees Turn 1's in-flight delegation via shared coordinator.
        assert del1_id in zeus2.active_async_delegation_ids()

        # Dispatching Turn 2 from zeus2 queues behind Turn 1 on the same project lane.
        r2 = json.loads(
            tk2.execute(
                "delegate_to_project",
                {"project_ref": "proj-a", "objective": "Run TURN_TWO", "mode": "async"},
            )
        )
        del2_id = r2["delegation"]["delegation_id"]
        assert del2_id in zeus1.active_async_delegation_ids()
        assert zeus2.store.get_delegation(del2_id).status == "running"

        # Closing zeus1 without waiting must not break zeus2's queued turn on the shared lane.
        zeus1.close(wait=False)
        t1_release.set()
        zeus2.project_bridge.wait_all(timeout=5.0)  # type: ignore[attr-defined]

        # Both turns complete cleanly with zero ConcurrencyConflictError on Hermes thread seq.
        assert zeus2.store.get_delegation(del1_id).status == "completed"
        assert zeus2.store.get_delegation(del2_id).status == "completed"
        assert zeus2.active_async_delegation_ids() == []
    finally:
        t1_release.set()
        zeus1.close(wait=False)
        zeus2.close(wait=True)


def test_async_hermes_refresh_race_preserves_running_run_ids_and_dedups_escalation(
    tmp_path: Path,
) -> None:
    """Mid-flight refresh_delegation never completes early, wipes run IDs, or dupes escalations."""
    olympus_home = tmp_path / "olympus-home"
    repos_root = tmp_path / "repos"
    repo_a = repos_root / "proj-a"
    repo_a.mkdir(parents=True)
    provisioner = ProjectProvisioner(olympus_home=olympus_home, allowed_roots=(repos_root,))
    proj_a = provisioner.register_project(root_path=repo_a, name="Proj A", slug="proj-a").project

    t1_entered = threading.Event()
    t1_release = threading.Event()
    provider = _SlowGateProvider(
        block_keyword="HOLD_MIDFLIGHT",
        enter_event=t1_entered,
        release_event=t1_release,
    )
    cfg = ZeusConfig(
        olympus_home=olympus_home,
        allowed_roots=(repos_root,),
        record_only=True,
        wait=False,
    )
    zeus = ZeusService(provider=provider, config=cfg, provisioner=provisioner)
    zthread = zeus.get_or_create_thread()
    tk = ZeusToolkit(service=zeus, thread_id=zthread.thread_id, user_message_id="zmsg-race")

    try:
        res = json.loads(
            tk.execute(
                "delegate_to_project",
                {"project_ref": "proj-a", "objective": "Run HOLD_MIDFLIGHT", "mode": "async"},
            )
        )
        del_id = res["delegation"]["delegation_id"]
        hthread_id = res["hermes_thread_id"]
        assert t1_entered.wait(timeout=5.0)

        # Simulate a completed wave-1 orchestrator run + worker while Hermes turn is still active.
        pstore = RunStore(Path(proj_a.state_dir) / "olympus.db")
        orch_id = pstore.create_run(
            run_id="orch-wave1-race",
            title="Hermes Orchestrator Wave 1",
            workflow_name="hermes_orchestrator",
            workspace_root=str(repo_a),
        )
        pstore.set_run_status(orch_id, RunStatus.RUNNING, actor="hermes", stage="hermes")
        pstore.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-wave1-done",
                thread_id=hthread_id,
                run_id=orch_id,
                title="Wave 1 worker",
                status="completed",
                driver_name="pi",
            )
        )

        # Mid-flight refresh_delegation from a fresh ZeusService discovers orch_id,
        # but MUST keep status="running" because the async Hermes turn is still active.
        poller = ZeusService(provider=provider, config=cfg, provisioner=provisioner)
        try:
            receipt = poller.refresh_delegation(del_id)
            assert receipt["ok"] is True
            assert receipt["status"] == "running"
            assert orch_id in receipt["delegation"]["dispatched_run_ids"]
        finally:
            poller.close(wait=False)

        # Release async Hermes turn; final writeback must preserve orch_id (not wipe to []).
        t1_release.set()
        zeus.project_bridge.wait_all(timeout=5.0)  # type: ignore[attr-defined]
        final_del = zeus.store.get_delegation(del_id)
        assert final_del.status == "completed"
        assert orch_id in final_del.dispatched_run_ids

        # Duplicate escalation guard: if refresh already materialized (run_id, artifact_hash),
        # _handle_async_bridge_escalation must skip inserting a duplicate packet.
        from olympus.session.zeus import ZeusProjectDelegationResult

        draft = {
            "run_id": orch_id,
            "artifact_hash": "sha256:abc123",
            "question_summary": "Choose deployment target?",
            "risk_tier": "medium",
        }
        zeus._materialize_escalation_packet(
            delegation=final_del,
            zeus_thread_id=zthread.thread_id,
            draft=draft,
            round_index=0,
        )
        zeus._handle_async_bridge_escalation(
            proj_a,
            del_id,
            ZeusProjectDelegationResult(
                hermes_thread_id=hthread_id,
                dispatched_run_ids=[orch_id],
                status="awaiting_human",
                needs_human=True,
                escalation=draft,
            ),
        )
        assert len(zeus.store.list_escalations(delegation_id=del_id)) == 1
    finally:
        t1_release.set()
        zeus.close(wait=True)


# ---------------------------------------------------------------------------
# 3. RunSupervisor configurable concurrency pool (>= 8)
# ---------------------------------------------------------------------------


def test_supervisor_max_workers_default_and_configurable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RunSupervisor defaults to >= 8 workers and honors env var and constructor overrides."""
    store = RunStore(tmp_path / "sup.db")
    monkeypatch.delenv(SUPERVISOR_MAX_WORKERS_ENV, raising=False)
    sup_default = RunSupervisor(store=store, workspace_root=tmp_path)
    try:
        assert sup_default.max_workers == DEFAULT_SUPERVISOR_MAX_WORKERS
        assert sup_default.max_workers >= 8
        # Verify 8 tasks run truly concurrently without pool starvation.
        barrier = threading.Barrier(8)
        futs = [sup_default._executor.submit(barrier.wait, 5.0) for _ in range(8)]
        assert all(f.result(timeout=5.0) >= 0 for f in futs)
    finally:
        sup_default.shutdown()

    monkeypatch.setenv(SUPERVISOR_MAX_WORKERS_ENV, "10")
    sup_env = RunSupervisor(store=store, workspace_root=tmp_path)
    try:
        assert sup_env.max_workers == 10
    finally:
        sup_env.shutdown()

    monkeypatch.setenv(SUPERVISOR_MAX_WORKERS_ENV, "not-a-number")
    sup_bad_env = RunSupervisor(store=store, workspace_root=tmp_path)
    try:
        assert sup_bad_env.max_workers == DEFAULT_SUPERVISOR_MAX_WORKERS
    finally:
        sup_bad_env.shutdown()

    sup_explicit = RunSupervisor(store=store, workspace_root=tmp_path, max_workers=16)
    try:
        assert sup_explicit.max_workers == 16
    finally:
        sup_explicit.shutdown()


# ---------------------------------------------------------------------------
# 4. Multi-project cold reconciliation hardening & unified entrypoint
# ---------------------------------------------------------------------------


def test_multi_project_cold_reconcile_converges_orphans_and_reports_corrupt_db(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """3 healthy projects + 1 corrupt DB: all orphans converge to paused; corrupt DB reported."""
    olympus_home = tmp_path / "olympus-home"
    repos_root = tmp_path / "repos"
    provisioner = ProjectProvisioner(olympus_home=olympus_home, allowed_roots=(repos_root,))

    projects = []
    for slug in ("proj-1", "proj-2", "proj-3", "proj-corrupt"):
        ws = repos_root / slug
        ws.mkdir(parents=True)
        projects.append(
            provisioner.register_project(root_path=ws, name=slug.upper(), slug=slug).project
        )

    gstore = GlobalStore(olympus_home / "global.db")
    zthread = gstore.get_or_create_zeus_thread(title="Cold Reconcile Zeus")

    del_running = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=projects[0].project_id,
            objective="Orphan running",
            status="running",
        )
    )
    del_queued = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=projects[1].project_id,
            objective="Orphan queued",
            status="dispatched",
        )
    )
    del_pending = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=projects[2].project_id,
            objective="Orphan pending",
            status="dispatched",
        )
    )
    del_completed = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=projects[0].project_id,
            objective="Already done",
            status="completed",
        )
    )
    # Seed raw queued/pending delegation states in global.db.
    with sqlite3.connect(gstore.db_path) as conn:
        conn.execute(
            "UPDATE delegations SET status = 'queued' WHERE delegation_id = ?",
            (del_queued.delegation_id,),
        )
        conn.execute(
            "UPDATE delegations SET status = 'pending' WHERE delegation_id = ?",
            (del_pending.delegation_id,),
        )
        conn.commit()

    # Project 1: running run + queued run + pending worker.
    p1_store = RunStore(Path(projects[0].state_dir) / "olympus.db")
    p1_running = p1_store.create_run(title="P1 running")
    p1_store.set_run_status(p1_running, RunStatus.RUNNING, actor="supervisor", stage="graph")
    p1_queued = p1_store.create_run(title="P1 queued")
    with sqlite3.connect(p1_store.db_path) as conn:
        conn.execute("UPDATE runs SET status = 'queued' WHERE run_id = ?", (p1_queued,))
        conn.commit()
    p1_thread = p1_store.get_or_create_hermes_thread(workspace_root=Path(projects[0].root_path))
    p1_store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-p1-pending",
            thread_id=p1_thread.thread_id,
            run_id=p1_running,
            title="Pending worker",
            status="queued",
            driver_name="pi",
        )
    )
    with sqlite3.connect(p1_store.db_path) as conn:
        conn.execute(
            "UPDATE hermes_workers SET status = 'pending' WHERE worker_id = ?",
            ("wrk-p1-pending",),
        )
        conn.commit()

    # Project 2: already-started created orphan vs fresh unstarted created shell.
    p2_store = RunStore(Path(projects[1].state_dir) / "olympus.db")
    p2_created_started = p2_store.create_run(title="P2 started created orphan")
    p2_store.append_event(
        run_id=p2_created_started,
        stage="graph",
        event_type="graph.node_started",
        actor="supervisor",
        payload={"node": "align"},
    )
    p2_created_shell = p2_store.create_run(title="P2 fresh unstarted shell")

    # Project 3: aligning run + queued thread + running worker.
    p3_store = RunStore(Path(projects[2].state_dir) / "olympus.db")
    p3_aligning = p3_store.create_run(title="P3 aligning")
    p3_store.set_run_status(p3_aligning, RunStatus.ALIGNING, actor="supervisor", stage="graph")
    p3_thread = p3_store.get_or_create_hermes_thread(workspace_root=Path(projects[2].root_path))
    with sqlite3.connect(p3_store.db_path) as conn:
        conn.execute(
            "UPDATE hermes_threads SET status = 'queued' WHERE thread_id = ?",
            (p3_thread.thread_id,),
        )
        conn.commit()
    p3_store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-p3-run",
            thread_id=p3_thread.thread_id,
            run_id=p3_aligning,
            title="Running worker",
            status="running",
            driver_name="pi",
        )
    )

    # Project 4: corrupt olympus.db file (must not abort reconciliation of projects 1-3).
    corrupt_db = Path(projects[3].state_dir) / "olympus.db"
    corrupt_db.parent.mkdir(parents=True, exist_ok=True)
    corrupt_db.write_bytes(b"THIS IS NOT A VALID SQLITE DATABASE FILE!!!")

    # Default store: supervised orphan run (must converge to PAUSED, not FAILED).
    default_store = RunStore(tmp_path / "default.db")
    default_orphan = default_store.create_run(title="Default supervised orphan")
    default_store.append_event(
        run_id=default_orphan,
        stage="graph",
        event_type="graph.node_started",
        actor="supervisor",
        payload={"node": "align"},
    )
    default_store.set_run_status(default_orphan, RunStatus.ALIGNING, actor="align", stage="align")

    supervisor = RunSupervisor(
        store=default_store,
        workspace_root=tmp_path,
        olympus_home=olympus_home,
    )
    try:
        with caplog.at_level(logging.WARNING):
            summary = supervisor.reconcile_startup_state(reason="cold_boot_multi")

        # All orphaned delegations converged cleanly.
        reconciled_del_ids = {d["delegation_id"] for d in summary["reconciled_delegations"]}
        assert reconciled_del_ids == {
            del_running.delegation_id,
            del_queued.delegation_id,
            del_pending.delegation_id,
        }
        assert gstore.get_delegation(del_running.delegation_id).status == "paused"
        assert gstore.get_delegation(del_queued.delegation_id).status == "paused"
        assert gstore.get_delegation(del_pending.delegation_id).status == "paused"
        assert gstore.get_delegation(del_completed.delegation_id).status == "completed"
        # Zero fake clarify ruling cards created.
        assert gstore.list_escalations() == []

        # All orphaned runs converged to PAUSED; fresh shell stays CREATED.
        reconciled_run_ids = {r["run_id"] for r in summary["reconciled_runs"]}
        assert reconciled_run_ids == {
            default_orphan,
            p1_running,
            p1_queued,
            p2_created_started,
            p3_aligning,
        }
        assert default_store.get_run(default_orphan)["status"] == RunStatus.PAUSED
        assert p1_store.get_run(p1_running)["status"] == RunStatus.PAUSED
        assert p1_store.get_run(p1_queued)["status"] == RunStatus.PAUSED
        assert p2_store.get_run(p2_created_started)["status"] == RunStatus.PAUSED
        assert p2_store.get_run(p2_created_shell)["status"] == RunStatus.CREATED
        assert p3_store.get_run(p3_aligning)["status"] == RunStatus.PAUSED

        # Workers & threads converged cleanly.
        reconciled_worker_ids = {w["worker_id"] for w in summary["reconciled_workers"]}
        assert reconciled_worker_ids == {"wrk-p1-pending", "wrk-p3-run"}
        assert p3_store.get_hermes_thread_runtime_state(p3_thread.thread_id)["status"] == "paused"  # type: ignore[index]

        # Corrupted DB explicitly reported and logged (never silently swallowed).
        failed_dbs = summary["failed_dbs"]
        assert len(failed_dbs) == 1
        assert failed_dbs[0]["scope"] == "project_store"
        assert failed_dbs[0]["project_slug"] == "proj-corrupt"
        assert failed_dbs[0]["db_path"] == str(corrupt_db)
        assert (
            "DatabaseError" in failed_dbs[0]["error"]
            or "not a database" in failed_dbs[0]["error"]
        )
        assert any("Cold-start reconciliation failed" in rec.message for rec in caplog.records)

        # Idempotent on repeated execution.
        second = supervisor.reconcile_startup_state(reason="cold_boot_multi")
        assert second["reconciled_delegations"] == []
        assert second["reconciled_runs"] == []
        assert second["reconciled_workers"] == []
        assert second["reconciled_threads"] == []
        assert len(second["failed_dbs"]) == 1
    finally:
        supervisor.shutdown()


def test_serve_ariadne_uses_single_unified_startup_reconcile_entrypoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """serve_ariadne delegates reconciliation solely to FastAPI lifespan."""
    store = RunStore(tmp_path / "server.db")
    orphan_id = store.create_run(title="Startup Unified Orphan")
    store.append_event(
        run_id=orphan_id,
        stage="graph",
        event_type="graph.node_started",
        actor="supervisor",
        payload={"node": "align"},
    )
    store.set_run_status(orphan_id, RunStatus.ALIGNING, actor="align", stage="align")

    recover_calls = 0
    reconcile_calls = 0
    orig_recover = RunSupervisor.recover_orphaned_runs
    orig_reconcile = RunSupervisor.reconcile_startup_state

    def _spy_recover(self: RunSupervisor) -> list[str]:
        nonlocal recover_calls
        recover_calls += 1
        return orig_recover(self)

    def _spy_reconcile(self: RunSupervisor, *args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal reconcile_calls
        reconcile_calls += 1
        return orig_reconcile(self, *args, **kwargs)

    captured_app: dict[str, Any] = {}

    def _fake_uvicorn_run(asgi_app: Any, **kwargs: Any) -> None:
        captured_app["app"] = asgi_app
        captured_app["kwargs"] = kwargs
        # Entering TestClient triggers the FastAPI lifespan once.
        with TestClient(asgi_app):
            pass

    monkeypatch.setattr(RunSupervisor, "recover_orphaned_runs", _spy_recover)
    monkeypatch.setattr(RunSupervisor, "reconcile_startup_state", _spy_reconcile)
    monkeypatch.setattr("olympus.web.server.uvicorn.run", _fake_uvicorn_run)

    serve_ariadne(
        store=store,
        workspace_root=tmp_path,
        olympus_home=tmp_path / "home",
    )

    assert recover_calls == 0
    assert reconcile_calls == 1
    assert store.get_run(orphan_id)["status"] == RunStatus.PAUSED
    # Also ensure direct create_fastapi_app(reconcile_on_startup=False) does not reconcile.
    app_no_reconcile = AriadneApp(
        store=store,
        workspace_root=tmp_path,
        olympus_home=tmp_path / "home",
    )
    try:
        with TestClient(create_fastapi_app(app_no_reconcile, reconcile_on_startup=False)):
            pass
        assert reconcile_calls == 1
    finally:
        app_no_reconcile.supervisor.shutdown()

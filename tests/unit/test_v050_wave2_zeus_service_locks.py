"""Backend concurrency and multi-project observation tests for v0.5.0 Wave 2."""

from __future__ import annotations

import gc
import threading
from pathlib import Path
from typing import Any

import pytest

from olympus.core.contracts import (
    BudgetPolicy,
    DelegationRecord,
    ProjectRecord,
    RunMode,
    RunStatus,
)
from olympus.core.global_contracts import (
    EscalationPacket,
    FourAgentProgressSnapshot,
    FourAgentSpecPreview,
    SymmetricOption,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import ConcurrencyConflictError, RunStore
from olympus.web.server import AriadneApp
from olympus.web.zeus_schemas import ResolveEscalationRequest


def _make_project_with_run(
    *,
    tmp_path: Path,
    gstore: GlobalStore,
    slug: str,
    name: str,
    run_id: str,
) -> tuple[ProjectRecord, RunStore]:
    root = tmp_path / "projects" / slug
    root.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state" / slug
    state_dir.mkdir(parents=True, exist_ok=True)
    pstore = RunStore(state_dir / "olympus.db")
    pstore.create_run(
        run_id=run_id,
        title=f"Build {slug}",
        workflow_name="hermes_orchestrator",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        workspace_root=root,
    )
    pstore.set_run_status(run_id, RunStatus.RUNNING, actor="hermes", stage="execute")
    proj = gstore.create_project(
        ProjectRecord(
            slug=slug,
            name=name,
            root_path=str(root),
            state_dir=str(state_dir),
            context_path=str(state_dir / "context.md"),
        )
    )
    return proj, pstore


def test_sync_active_delegations_fine_grained_locks_do_not_block_across_projects(
    tmp_path: Path,
) -> None:
    olympus_home = tmp_path / "olympus-home"
    gstore = GlobalStore(olympus_home / "global.db")
    thread = gstore.get_or_create_zeus_thread(title="Multi-Project Concurrent Dialog")

    proj_a, _ = _make_project_with_run(
        tmp_path=tmp_path,
        gstore=gstore,
        slug="blacknote-v2",
        name="BlackNote v2",
        run_id="run-proj-a",
    )
    proj_b, _ = _make_project_with_run(
        tmp_path=tmp_path,
        gstore=gstore,
        slug="api-service",
        name="API Service",
        run_id="run-proj-b",
    )

    del_a = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=proj_a.project_id,
            kind="project_hermes",
            objective="Align BlackNote v2",
            status="running",
            dispatched_run_ids=["run-proj-a"],
        )
    )
    del_b = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=proj_b.project_id,
            kind="project_hermes",
            objective="Verify API Service",
            status="running",
            dispatched_run_ids=["run-proj-b"],
        )
    )

    proj_a_entered = threading.Event()
    release_proj_a = threading.Event()
    proj_b_finished_while_a_blocked = False
    refreshed_ids: list[str] = []
    refreshed_lock = threading.Lock()

    class _FakeZeusService:
        def refresh_delegation(
            self,
            delegation_id: str,
            *,
            allow_llm_summary: bool = False,
        ) -> dict[str, Any]:
            nonlocal proj_b_finished_while_a_blocked
            del allow_llm_summary
            if delegation_id == del_a.delegation_id:
                proj_a_entered.set()
                assert release_proj_a.wait(timeout=5.0)
            elif delegation_id == del_b.delegation_id:
                proj_b_finished_while_a_blocked = not release_proj_a.is_set()
            with refreshed_lock:
                refreshed_ids.append(delegation_id)
            store = GlobalStore(olympus_home / "global.db")
            store.update_delegation(
                delegation_id,
                summary=f"synced:{delegation_id}",
            )
            return {"status": "running", "delegation_id": delegation_id}

    ariadne = AriadneApp(
        store=RunStore(tmp_path / "ariadne.db"),
        workspace_root=tmp_path,
        olympus_home=olympus_home,
        zeus_service_factory=lambda **_kw: _FakeZeusService(),
    )
    bridge = ariadne.zeus_bridge

    results: dict[str, int] = {}
    errors: list[BaseException] = []

    def _sync_a() -> None:
        try:
            results["a"] = bridge.sync_active_delegations(
                project_id=proj_a.project_id,
                force=True,
            )
        except BaseException as exc:  # pragma: no cover - test assertion
            errors.append(exc)

    def _sync_b() -> None:
        try:
            results["b"] = bridge.sync_active_delegations(
                project_id=proj_b.project_id,
                force=True,
            )
        except BaseException as exc:  # pragma: no cover - test assertion
            errors.append(exc)

    t_a = threading.Thread(target=_sync_a)
    t_a.start()
    assert proj_a_entered.wait(timeout=3.0), "Project A sync did not enter refresh_delegation"

    # Syncing Project B while Project A is blocked inside refresh_delegation must NOT block.
    t_b = threading.Thread(target=_sync_b)
    t_b.start()
    t_b.join(timeout=2.0)
    assert not t_b.is_alive(), "Project B sync was blocked by Project A's lock"
    assert proj_b_finished_while_a_blocked is True
    assert results.get("b") == 1

    # Non-blocking thread-wide poll while Project A is locked skips A without blocking.
    assert (
        bridge.sync_active_delegations(
            thread_id=thread.thread_id,
            force=False,
            min_interval_seconds=0.0,
        )
        == 0
    )

    release_proj_a.set()
    t_a.join(timeout=3.0)
    assert not t_a.is_alive()
    assert errors == []
    assert results.get("a") == 1
    assert set(refreshed_ids) == {del_a.delegation_id, del_b.delegation_id}

    # WeakValueDictionary lock pool must release unused locks with zero memory leak.
    gc.collect()
    assert len(bridge._delegation_sync_locks) == 0


def test_multiproject_stage_labels_and_cross_project_ruling_guard(
    tmp_path: Path,
) -> None:
    olympus_home = tmp_path / "olympus-home"
    gstore = GlobalStore(olympus_home / "global.db")
    thread = gstore.get_or_create_zeus_thread(title="Dual Project Rulings")

    proj_a, _ = _make_project_with_run(
        tmp_path=tmp_path,
        gstore=gstore,
        slug="blacknote-v2",
        name="BlackNote v2",
        run_id="run-align-a",
    )
    proj_b, _ = _make_project_with_run(
        tmp_path=tmp_path,
        gstore=gstore,
        slug="api-service",
        name="API Service",
        run_id="run-verify-b",
    )

    del_a = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=proj_a.project_id,
            kind="project_hermes",
            objective="Align BlackNote v2 spec",
            status="awaiting_human",
            dispatched_run_ids=["run-align-a"],
        )
    )
    del_b = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=proj_b.project_id,
            kind="project_hermes",
            objective="Verify API Service delivery",
            status="awaiting_human",
            dispatched_run_ids=["run-verify-b"],
        )
    )

    esc_a = gstore.create_escalation(
        EscalationPacket(
            delegation_id=del_a.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=proj_a.project_id,
            run_id="run-align-a",
            gate="spec",
            pause_kind="four_agent_spec_ruling",
            category="approval",
            risk_tier="medium",
            scope="user_inbox",
            status="awaiting_user",
            round_index=1,
            question_summary="确认 BlackNote v2 离线存储规格",
            spec_preview=FourAgentSpecPreview(
                run_id="run-align-a",
                goal_summary="Offline-first markdown notes",
            ),
            options=[
                SymmetricOption(
                    option_id="approve_spec",
                    label="批准规格",
                    summary="进入执行阶段",
                    failure_cost="需后续变更走新需求",
                )
            ],
        )
    )
    esc_b = gstore.create_escalation(
        EscalationPacket(
            delegation_id=del_b.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=proj_b.project_id,
            run_id="run-verify-b",
            gate="verify",
            pause_kind="verification_stop_loss",
            category="blocked",
            risk_tier="high",
            scope="user_inbox",
            status="awaiting_user",
            round_index=2,
            question_summary=(
                "Verification 2-round stop-loss reached (consumed 2/2): OAuth callback fails"
            ),
            options=[
                SymmetricOption(
                    option_id="unlock_extra_round",
                    label="解锁再修 1 轮",
                    summary="再修一轮 OAuth 回调",
                    failure_cost="消耗额外预算",
                )
            ],
        )
    )
    esc_c = gstore.create_escalation(
        EscalationPacket(
            delegation_id=del_b.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=proj_b.project_id,
            run_id="run-verify-b",
            gate=None,
            pause_kind="clarify",
            category="clarification",
            risk_tier="low",
            scope="user_inbox",
            status="awaiting_user",
            round_index=1,
            question_summary="确认 API 限流阈值",
        )
    )

    resolved_calls: list[str] = []

    class _FakeResolveZeus:
        def resolve_user_escalation(
            self,
            escalation_id: str,
            **_kwargs: Any,
        ) -> dict[str, Any]:
            resolved_calls.append(escalation_id)
            store = GlobalStore(olympus_home / "global.db")
            updated, _ = store.record_escalation_ruling(
                escalation_id,
                status="applied",
                scope="user_inbox",
                resolution_source="user",
                ruling_request_id=_kwargs.get("ruling_request_id"),
            )
            return {
                "ok": True,
                "escalation": updated.model_dump(mode="json"),
                "idempotent_replay": False,
            }

    ariadne = AriadneApp(
        store=RunStore(tmp_path / "ariadne.db"),
        workspace_root=tmp_path,
        olympus_home=olympus_home,
        zeus_service_factory=lambda **_kw: _FakeResolveZeus(),
    )
    bridge = ariadne.zeus_bridge

    detail = bridge.get_thread_detail(thread.thread_id)
    by_esc = {e.escalation_id: e for e in detail.escalations}
    assert by_esc[esc_a.escalation_id].project_id == proj_a.project_id
    assert by_esc[esc_a.escalation_id].project_slug == "blacknote-v2"
    assert by_esc[esc_a.escalation_id].stage_label == "Align"

    assert by_esc[esc_b.escalation_id].project_id == proj_b.project_id
    assert by_esc[esc_b.escalation_id].project_slug == "api-service"
    assert by_esc[esc_b.escalation_id].stage_label == "Stop-Loss"

    assert by_esc[esc_c.escalation_id].project_id == proj_b.project_id
    assert by_esc[esc_c.escalation_id].project_slug == "api-service"
    assert by_esc[esc_c.escalation_id].stage_label == "Clarify"

    by_del = {d.delegation_id: d for d in detail.delegations}
    assert by_del[del_a.delegation_id].project_slug == "blacknote-v2"
    assert by_del[del_a.delegation_id].stage_label == "Awaiting Human"
    assert by_del[del_b.delegation_id].project_slug == "api-service"
    assert by_del[del_b.delegation_id].stage_label == "Awaiting Human"

    # Cross-project guard: submitting esc_a with Project B's expected_project_id must fail closed.
    with pytest.raises(ConcurrencyConflictError, match=proj_a.project_id):
        bridge.resolve_escalation(
            esc_a.escalation_id,
            ResolveEscalationRequest(
                ruling_request_id="req-cross-project-mismatch",
                expected_project_id=proj_b.project_id,
                selected_option_id="approve_spec",
                ruling_message="approve",
            ),
        )
    assert resolved_calls == []

    # Unscoped (project_id=None) escalation must also reject a non-None expected_project_id.
    del_scratch = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=None,
            kind="general_scratch",
            objective="General scratch check",
            status="awaiting_human",
        )
    )
    esc_unscoped = gstore.create_escalation(
        EscalationPacket(
            delegation_id=del_scratch.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=None,
            pause_kind="clarify",
            category="clarification",
            risk_tier="low",
            scope="user_inbox",
            status="awaiting_user",
            round_index=1,
            question_summary="Confirm scratch option",
        )
    )
    with pytest.raises(ConcurrencyConflictError, match="unscoped"):
        bridge.resolve_escalation(
            esc_unscoped.escalation_id,
            ResolveEscalationRequest(
                ruling_request_id="req-unscoped-mismatch",
                expected_project_id=proj_a.project_id,
                ruling_message="approve",
            ),
        )
    assert resolved_calls == []

    # Holding Project A's sync lock must NOT block resolving Project B's escalation.
    del_a_lock = bridge._delegation_sync_lock_for(del_a.delegation_id)
    assert del_a_lock.acquire(blocking=False)
    try:
        res_b = bridge.resolve_escalation(
            esc_b.escalation_id,
            ResolveEscalationRequest(
                ruling_request_id="req-proj-b-ok",
                expected_project_id=proj_b.project_id,
                selected_option_id="unlock_extra_round",
                ruling_message="Unlock 1 more round",
            ),
        )
    finally:
        del_a_lock.release()

    assert res_b.escalation.escalation_id == esc_b.escalation_id
    assert res_b.escalation.project_id == proj_b.project_id
    assert res_b.escalation.project_slug == "api-service"
    assert res_b.downstream_applied is True
    assert resolved_calls == [esc_b.escalation_id]
    # Project A's escalation remains untouched awaiting_user.
    still_a = gstore.find_escalation(esc_a.escalation_id)
    assert still_a is not None and still_a.status == "awaiting_user"

    # Weak lock cleanup for escalation locks too.
    gc.collect()
    assert len(bridge._escalation_locks) == 0


def test_delegation_stage_label_helper_maps_four_agent_progress() -> None:
    from olympus.web.zeus_service import _derive_delegation_stage_label

    rec = DelegationRecord(
        zeus_thread_id="zt-1",
        project_id="proj-1",
        kind="project_hermes",
        objective="Design",
        status="running",
    )
    snap = FourAgentProgressSnapshot(
        run_id="run-1",
        round_index=1,
        active_phase="debate",
    )
    assert _derive_delegation_stage_label(rec, snap) == "Align"
    assert _derive_delegation_stage_label(rec, None) == "Execute"

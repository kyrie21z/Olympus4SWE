"""Contract tests for Issue #422 (Issue B): control-plane guardrails, ops fast lane, and hygiene."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from olympus.core.contracts import BudgetPolicy, WorkerSpec
from olympus.core.global_contracts import (
    EscalationPacket,
    check_bounce_allowed,
    classify_escalation_risk_and_category,
)
from olympus.core.store import RunStore
from olympus.harness.driver import DriverRegistry, DriverTurnRequest, TurnOutcome
from olympus.providers.base import LLMResponse, MockLLMProvider, UsageStats
from olympus.session.hermes import (
    HermesConfig,
    HermesService,
    _detect_unverified_action_claims,
)
from olympus.session.worker_orchestrator import (
    WorkerGuardrailError,
    WorkerOrchestrator,
    WorkerOrchestratorConfig,
)
from olympus.session.zeus import (
    ZeusConfig,
    ZeusProjectDelegationResult,
    ZeusService,
    _sanitize_user_facing_ids,
)


class _RecordingOpsDriver:
    name = "pi"

    def __init__(self, reply: str = "committed abc1234") -> None:
        self.reply = reply
        self.requests: list[DriverTurnRequest] = []

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: Any = None,
        on_handle: Any = None,
    ) -> TurnOutcome:
        del on_event, on_handle
        self.requests.append(request)
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content=self.reply,
            steps_taken=1,
            total_input_tokens=50,
            total_output_tokens=20,
        )


def test_hermes_blocks_zero_tool_fabricated_commit_and_server_claims(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.db")

    # Both initial response and retry fabricate commit/PID with zero tool calls -> fail closed.
    provider = MockLLMProvider(
        responses=[
            LLMResponse(
                content=(
                    "已提交完成。commit d5c9b7f（分支 pilot-healthchecks），"
                    "服务已启动 PID 4167141。"
                ),
                usage=UsageStats(input_tokens=100, output_tokens=30),
            ),
            LLMResponse(
                content="确认已提交 commit d5c9b7f，http://localhost:8000 200 OK。",
                usage=UsageStats(input_tokens=120, output_tokens=25),
            ),
        ]
    )
    hermes = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(workspace_root=repo),
    )
    turn, _ = hermes.send_message("可以，帮我提交并启动服务")
    assert turn.stop_reason == "unverified_claim_blocked"
    assert turn.assistant_message.content.startswith("[UNVERIFIED — NOT EXECUTED]")
    assert len(provider.recorded_requests) == 2

    # When an action tool actually executed, reporting commit/PID is permitted.
    assert (
        _detect_unverified_action_claims(
            "已提交 commit d5c9b7f，服务已启动 PID 4167141",
            tool_trace=[{"tool": "spawn_worker", "ok": True}],
            dispatched_runs=[],
        )
        == []
    )


def test_hermes_claim_guard_allows_honest_self_correction(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.db")
    provider = MockLLMProvider(
        responses=[
            LLMResponse(
                content="已启动 pstack_craft 特性开发运行。",
                usage=UsageStats(input_tokens=80, output_tokens=20),
            ),
            LLMResponse(
                content="尚未执行实际提交或启动工作流，目前工作区未改动。",
                usage=UsageStats(input_tokens=90, output_tokens=20),
            ),
        ]
    )
    hermes = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(workspace_root=repo),
    )
    turn, _ = hermes.send_message("帮我启动开发")
    assert turn.stop_reason != "unverified_claim_blocked"
    assert "尚未执行" in turn.assistant_message.content


def test_ops_worker_fast_lane_allows_shared_workspace_while_builder_stays_isolated(
    tmp_path: Path,
) -> None:
    # Writable builder still cannot use shared isolation.
    with pytest.raises(ValidationError, match="worker_role='ops'"):
        WorkerSpec(
            title="Code change",
            prompt="edit file",
            worker_role="builder",
            workspace_isolation="shared",
            read_only=False,
        )

    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.db")
    driver = _RecordingOpsDriver(reply="git commit done: abc1234")
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        driver_registry=DriverRegistry({"pi": driver}),
        config=WorkerOrchestratorConfig(),
    )
    try:
        rec = orch.spawn_worker(
            WorkerSpec(
                title="Commit and start dev server",
                prompt="Run git status and start local dev server.",
                worker_role="ops",
                workspace_isolation="shared",
                read_only=False,
                driver="pi",
            ),
            thread_id="hermes-ops",
        )
        results = orch.check_workers(
            thread_id="hermes-ops",
            worker_ids=[rec.worker_id],
            wait=True,
            wait_for="all",
            wait_timeout_s=5.0,
        )
        assert results[0].status == "completed"
        assert len(driver.requests) == 1
        req = driver.requests[0]
        assert req.workspace_path == repo.resolve()
        assert req.strict_scope is False
        assert req.max_steps == 12
    finally:
        orch.shutdown()


def test_exhausted_historical_backing_run_rotates_on_new_orchestrator_instance(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.db")
    tight_policy = BudgetPolicy(max_llm_calls=1, max_total_tokens=10_000)

    driver1 = _RecordingOpsDriver(reply="done 1")
    orch1 = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        driver_registry=DriverRegistry({"pi": driver1}),
        config=WorkerOrchestratorConfig(budget_policy=tight_policy),
    )
    try:
        w1 = orch1.spawn_worker(
            WorkerSpec(
                title="First ops",
                prompt="check status",
                worker_role="ops",
                workspace_isolation="shared",
                read_only=False,
                driver="pi",
            ),
            thread_id="hermes-rot",
        )
        orch1.check_workers(thread_id="hermes-rot", wait=True, wait_for="all", wait_timeout_s=5.0)
        # Within the same orchestrator instance, monotonic budget cap still blocks.
        with pytest.raises(WorkerGuardrailError, match="budget exhausted"):
            orch1.spawn_worker(
                WorkerSpec(
                    title="Second same instance",
                    prompt="check status",
                    worker_role="ops",
                    workspace_isolation="shared",
                    read_only=False,
                    driver="pi",
                ),
                thread_id="hermes-rot",
            )
        first_run_id = w1.run_id
    finally:
        orch1.shutdown()

    # Across a new orchestrator instance (next delegation), rotate cleanly off the exhausted run.
    driver2 = _RecordingOpsDriver(reply="done 2")
    orch2 = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        driver_registry=DriverRegistry({"pi": driver2}),
        config=WorkerOrchestratorConfig(budget_policy=tight_policy),
    )
    try:
        w2 = orch2.spawn_worker(
            WorkerSpec(
                title="Next delegation ops",
                prompt="check status again",
                worker_role="ops",
                workspace_isolation="shared",
                read_only=False,
                driver="pi",
            ),
            thread_id="hermes-rot",
        )
        orch2.check_workers(thread_id="hermes-rot", wait=True, wait_for="all", wait_timeout_s=5.0)
        assert w2.run_id != first_run_id
    finally:
        orch2.shutdown()


def test_infra_error_classification_bounce_and_zeus_prose_id_hygiene(tmp_path: Path) -> None:
    category, risk = classify_escalation_risk_and_category(
        pause_kind="blocked",
        gate=None,
        question_summary="404: model_not_found and budget_exhausted on worker run",
    )
    assert category == "infra_error"
    assert risk == "low"

    pkt = EscalationPacket(
        delegation_id="del-111111111111",
        zeus_thread_id="zeus-111111111111",
        category="infra_error",
        risk_tier="low",
        round_index=3,
        question_summary="provider_error: 404 model_not_found",
    )
    allowed, reason = check_bounce_allowed(pkt)
    assert allowed is True
    assert reason is None

    # Sanitizer strips leaked internal tracking IDs cleanly.
    raw = "已完成处理 (del-8db4918552db)，请查看 `rreq-0496c83f325e` 和 esc-3c7089ba77e0。"
    cleaned = _sanitize_user_facing_ids(raw)
    assert "del-8db4918552db" not in cleaned
    assert "rreq-0496c83f325e" not in cleaned
    assert "esc-3c7089ba77e0" not in cleaned
    assert "已完成处理" in cleaned

    # ZeusService send_message sanitizes assistant prose while keeping DB records intact.
    home = tmp_path / "olympus-home"
    proj_root = tmp_path / "demo-proj"
    proj_root.mkdir()
    zeus = ZeusService(
        provider=MockLLMProvider(
            responses=[
                LLMResponse(
                    content="已向项目同步进展 (del-8db4918552db)，追踪号 `rreq-0496c83f325e`。",
                    usage=UsageStats(input_tokens=40, output_tokens=15),
                )
            ]
        ),
        config=ZeusConfig(olympus_home=home),
        project_bridge=lambda **_: ZeusProjectDelegationResult(
            status="completed",
            summary="ok",
        ),
    )
    turn = zeus.send_message("hi")
    assert "del-8db4918552db" not in turn.assistant_message.content
    assert "rreq-0496c83f325e" not in turn.assistant_message.content


def test_r1_review_regressions_claim_negation_infra_card_and_hydration_rotation(
    tmp_path: Path,
) -> None:
    """Regressions for Issue #422 R1 findings P1-1..P1-4."""
    # P1-2: honest negation / read-only commit reference / check_workers status report allowed.
    assert (
        _detect_unverified_action_claims(
            "Correction: commit d5c9b7f was NOT executed and PID 4167141 was NOT started.",
            tool_trace=[],
            dispatched_runs=[],
        )
        == []
    )
    assert (
        _detect_unverified_action_claims(
            "尚未提交 commit d5c9b7f，也未启动服务 PID 4167141。",
            tool_trace=[],
            dispatched_runs=[],
        )
        == []
    )
    assert (
        _detect_unverified_action_claims(
            "In commit 5d21e47, zeus.py added the sanitizer.",
            tool_trace=[{"tool": "read_file", "ok": True}],
            dispatched_runs=[],
        )
        == []
    )
    assert (
        _detect_unverified_action_claims(
            "已提交 commit d5c9b7f，服务已启动 PID 4167141。",
            tool_trace=[{"tool": "check_workers", "ok": True}],
            dispatched_runs=[],
        )
        == []
    )

    # P1-4: _sanitize_user_facing_ids preserves [Escalation esc-...] card header verbatim.
    card = (
        "[Escalation esc-3c7089ba77e0] category=decision risk=high\n"
        "请确认方案 (del-8db4918552db) / `rreq-0496c83f325e`。"
    )
    sanitized_card = _sanitize_user_facing_ids(card)
    assert "[Escalation esc-3c7089ba77e0]" in sanitized_card
    assert "del-8db4918552db" not in sanitized_card
    assert "rreq-0496c83f325e" not in sanitized_card

    # P1-3: explicit infra_error in valid_cats and round_index >= 2 stays open (never user_inbox).
    from olympus.core.contracts import DelegationRecord

    home = tmp_path / "olympus-home-r1"
    zeus = ZeusService(
        provider=MockLLMProvider(responses=[]),
        config=ZeusConfig(olympus_home=home),
    )
    thread = zeus.store.get_or_create_zeus_thread(title="infra test")
    delegation = zeus.store.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            zeus_message_id="zmsg-test",
            kind="project_hermes",
            objective="retry",
            status="dispatched",
        )
    )
    pkt = zeus._materialize_escalation_packet(
        delegation=delegation,
        zeus_thread_id=thread.thread_id,
        draft={
            "category": "infra_error",
            "pause_kind": "blocked",
            "question_summary": "Custom driver exited with code 127 (billing quota)",
        },
        round_index=2,
    )
    assert pkt.category == "infra_error"
    assert pkt.risk_tier == "low"
    assert pkt.scope == "zeus_internal"
    assert pkt.status == "open"

    # P1-3: explicit awaiting_user lock still overrides check_bounce_allowed even on infra_error.
    locked_pkt = pkt.model_copy(update={"status": "awaiting_user", "scope": "user_inbox"})
    ok_bounce, bounce_reason = check_bounce_allowed(locked_pkt)
    assert ok_bounce is False
    assert bounce_reason == "awaiting_user_locked"

    # P1-1: hydrating before spawn never pins exhausted run AND rotation preserves round count.
    from olympus.core.verification_contracts import VERIFICATION_EVENT_ROUND_COMPLETED

    repo = tmp_path / "repo-rot"
    repo.mkdir()
    store = RunStore(tmp_path / "rot.db")
    tight = BudgetPolicy(max_llm_calls=1, max_total_tokens=10_000)

    orch1 = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state-rot",
        driver_registry=DriverRegistry({"pi": _RecordingOpsDriver("ok")}),
        config=WorkerOrchestratorConfig(budget_policy=tight),
    )
    try:
        w1 = orch1.spawn_worker(
            WorkerSpec(
                title="Exhaust run",
                prompt="do ops",
                worker_role="ops",
                workspace_isolation="shared",
                read_only=False,
                driver="pi",
            ),
            thread_id="hermes-p11",
        )
        orch1.check_workers(thread_id="hermes-p11", wait=True, wait_for="all", wait_timeout_s=5.0)
        store.append_event(
            run_id=w1.run_id,
            stage="hermes_orchestrator",
            event_type=VERIFICATION_EVENT_ROUND_COMPLETED,
            actor="hermes",
            payload={"round": 2},
        )
        old_run_id = w1.run_id
    finally:
        orch1.shutdown()

    # Direction A: hydrate BEFORE spawn must NOT pin old exhausted run.
    orch2 = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state-rot",
        driver_registry=DriverRegistry({"pi": _RecordingOpsDriver("ok2")}),
        config=WorkerOrchestratorConfig(budget_policy=tight),
    )
    try:
        orch2._hydrate_verification_state("hermes-p11")
        assert orch2._thread_verification_rounds["hermes-p11"] == 2
        w2 = orch2.spawn_worker(
            WorkerSpec(
                title="After hydrate",
                prompt="do ops 2",
                worker_role="ops",
                workspace_isolation="shared",
                read_only=False,
                driver="pi",
            ),
            thread_id="hermes-p11",
        )
        orch2.check_workers(thread_id="hermes-p11", wait=True, wait_for="all", wait_timeout_s=5.0)
        assert w2.run_id != old_run_id
        assert orch2._thread_verification_rounds["hermes-p11"] == 2
    finally:
        orch2.shutdown()

    # Direction B: spawn FIRST (rotates to orch-3), then hydrate STILL restores round=2 from orch-1.
    orch3 = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state-rot",
        driver_registry=DriverRegistry({"pi": _RecordingOpsDriver("ok3")}),
        config=WorkerOrchestratorConfig(budget_policy=tight),
    )
    try:
        w3 = orch3.spawn_worker(
            WorkerSpec(
                title="Spawn first",
                prompt="do ops 3",
                worker_role="ops",
                workspace_isolation="shared",
                read_only=False,
                driver="pi",
            ),
            thread_id="hermes-p11",
        )
        orch3.check_workers(thread_id="hermes-p11", wait=True, wait_for="all", wait_timeout_s=5.0)
        assert w3.run_id not in {old_run_id, w2.run_id}
        assert orch3._thread_verification_rounds["hermes-p11"] == 2
    finally:
        orch3.shutdown()

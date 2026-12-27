"""End-to-end unit tests for PR 2 (#483): Zeus <-> Stage 1 Four-Agent <-> Hermes handoff."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from olympus.core.contracts import (
    AgentMandate,
    ApprovalTarget,
    CaptainPlan,
    DelegationRecord,
    DeliberationSummary,
    FourAgentDeliberation,
    FourAgentRound,
    GoalSpec,
    HumanDecisionFork,
    HumanDecisionOption,
    ProjectRecord,
    RequirementItem,
    ResolvedConflict,
    RunMode,
    RunStatus,
    SpecialistFinding,
    SpecialistReport,
)
from olympus.core.control import RunControl
from olympus.core.four_agent_bridge import build_handoff_idempotency_key
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    EscalationPacket,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.graph.loader import load_workflow
from olympus.graph.progress import resolve_resume_node
from olympus.harness.holdout_vault import HoldoutVault
from olympus.providers.base import LLMProvider, ToolSpec
from olympus.providers.types import ChatMessage, LLMResponse, UsageStats
from olympus.session.contracts import PauseKind, SessionEnvelope
from olympus.session.hermes import (
    _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM,
    HermesService,
)
from olympus.session.provisioning import ProjectProvisioner
from olympus.session.runner import (
    SessionConfig,
    SessionRunner,
    extract_run_four_agent_progress_readonly,
    extract_run_pause_snapshot,
    extract_run_pause_snapshot_readonly,
)
from olympus.session.zeus import (
    ZEUS_TOOL_NAMES,
    ZeusConfig,
    ZeusProjectDelegationResult,
    ZeusService,
    ZeusToolkit,
    _handoff_approved_spec_to_hermes,
    build_default_escalation_resume_bridge,
)
from olympus.stages.align import AlignStage


class _ScriptedProvider(LLMProvider):
    """Deterministic scripted provider for Zeus/Hermes tests."""

    def __init__(self, responses: Sequence[LLMResponse] = ()) -> None:
        self._responses = list(responses)
        self.calls: list[list[ChatMessage]] = []

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        tools: Sequence[ToolSpec] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        del tools, temperature, max_tokens
        self.calls.append(list(messages))
        if not self._responses:
            return LLMResponse(
                content="Acknowledged.",
                tool_calls=(),
                usage=UsageStats(input_tokens=10, output_tokens=5),
            )
        return self._responses.pop(0)


def _init_project(
    tmp_path: Path, slug: str = "relay-app"
) -> tuple[Path, Path, ProjectRecord, GlobalStore]:
    olympus_home = tmp_path / "olympus_home"
    repo_root = tmp_path / "repos" / slug
    repo_root.mkdir(parents=True)
    (repo_root / "README.md").write_text("# Relay App\n", encoding="utf-8")
    provisioner = ProjectProvisioner(
        olympus_home=olympus_home,
        allowed_roots=(tmp_path / "repos",),
    )
    result = provisioner.register_project(root_path=repo_root, name="Relay App", slug=slug)
    store = GlobalStore(olympus_home / "global.db")
    return olympus_home, repo_root, result.project, store


def _make_goal_spec(*, version: int = 1, goal_suffix: str = "") -> GoalSpec:
    return GoalSpec(
        spec_id="spec-relay-01",
        version=version,
        goal=f"Build a multi-tenant webhook relay with replay support{goal_suffix}",
        requirements=[
            RequirementItem(
                id="REQ-1",
                actor="operator",
                description="Register tenant webhook endpoints over HTTPS",
                acceptance_criteria=[
                    "WHEN an operator submits a valid HTTPS URL THE SYSTEM SHALL store it",
                    "IF the URL scheme is not HTTPS THEN THE SYSTEM SHALL reject with 400",
                ],
            ),
            RequirementItem(
                id="REQ-2",
                actor="system",
                description="Replay failed webhook deliveries on demand",
                acceptance_criteria=[
                    "WHEN replay is requested THE SYSTEM SHALL re-enqueue failed events",
                ],
            ),
        ],
        out_of_scope=["Billing dashboard"],
        constraints=["Use local SQLite store for MVP"],
        observable_surfaces=["POST /api/webhooks", "POST /api/deliveries/{id}/replay"],
        actors=["operator", "system"],
        test_seams=["relay_app.api:create_app"],
    )


def _make_deliberation_summary(
    *,
    spec_version: int = 1,
    include_fork: bool = True,
    chosen_option_id: str | None = None,
    chosen_answer: str | None = None,
) -> DeliberationSummary:
    forks: list[HumanDecisionFork] = []
    if include_fork:
        forks.append(
            HumanDecisionFork(
                decision_id="HD-1",
                topic="Storage backend for delivery queue",
                why_human_must_decide="Tradeoff between zero-ops deployment and multi-node scale",
                blocking=True,
                options=[
                    HumanDecisionOption(
                        option_id="opt_sqlite",
                        label="SQLite WAL queue",
                        summary="Single-node durable queue with zero external broker",
                        recommended=True,
                    ),
                    HumanDecisionOption(
                        option_id="opt_redis",
                        label="Redis Streams",
                        summary="Distributed queue requiring external Redis server",
                        recommended=False,
                    ),
                ],
                chosen_option_id=chosen_option_id,
                chosen_answer=chosen_answer,
            )
        )
    round0 = FourAgentRound(
        round_index=0,
        trigger="initial",
        plan=CaptainPlan(
            problem_framing="Align webhook relay MVP scope and queue semantics",
            key_tensions=["Deployment simplicity vs distributed queue"],
            mandates=[
                AgentMandate(role="researcher", mission="Check repo layout"),
                AgentMandate(role="logician", mission="Verify delivery state transitions"),
                AgentMandate(role="contrarian", mission="Challenge retry failure modes"),
            ],
        ),
        reports=[
            SpecialistReport(
                role="researcher",
                headline="Repo is greenfield",
                findings=[
                    SpecialistFinding(
                        finding_id="F-1",
                        title="Clean repo",
                        detail="Only README.md exists",
                    )
                ],
            )
        ],
        resolved_conflicts=[
            ResolvedConflict(
                conflict_id="RC-1",
                topic="HTTPS enforcement",
                resolution="Enforce HTTPS-only target URLs in MVP",
                rationale="Prevents plaintext credential leakage",
            )
        ],
        pending_decisions=forks,
        executive_summary="Four-agent team aligned webhook registration and replay checklist.",
        spec_version=spec_version,
    )
    return DeliberationSummary(
        stage="align_deliberation",
        four_agent=FourAgentDeliberation(rounds=[round0]),
    )


def _seed_paused_spec_deliberate_run(
    *,
    state_dir: Path,
    workspace_root: Path | None,
    workspace_mode: str = "greenfield",
    workflow_name: str = "spec_deliberate",
    spec: GoalSpec | None = None,
    delib_summary: DeliberationSummary | None = None,
) -> tuple[RunStore, str, GoalSpec]:
    run_store = RunStore(state_dir / "olympus.db")
    goal_spec = spec or _make_goal_spec()
    run_id = run_store.create_run(
        title="Webhook Relay MVP",
        mode=RunMode.EXECUTION,
        workflow_name=workflow_name,
        workspace_root=workspace_root,
        workspace_mode=workspace_mode,
    )
    run_store.append_event(
        run_id=run_id,
        stage="session",
        event_type="session.started",
        actor="session",
        payload={"raw_input": goal_spec.goal, "constraints": list(goal_spec.constraints)},
    )
    run_store.save_spec(run_id, goal_spec)
    snap = run_store.get_run(run_id)
    run_store.set_run_status(
        run_id,
        RunStatus.AWAITING_HUMAN,
        expected_revision=int(snap["state_revision"]),
        actor="graph",
        stage="graph",
        detail={"paused_node": "gate_spec"},
    )
    run_store.append_event(
        run_id=run_id,
        stage="session",
        event_type="session.paused",
        actor="session",
        payload={
            "pause_kind": PauseKind.APPROVAL.value,
            "node": "gate_spec",
            "gate": "spec",
            "reason": "GoalSpec ready for user review at gate_spec.",
            "message": "GoalSpec ready for user review at gate_spec.",
        },
    )
    summary = delib_summary if delib_summary is not None else _make_deliberation_summary()
    delib_path = state_dir / "runs" / run_id / "deliberation-align.json"
    delib_path.parent.mkdir(parents=True, exist_ok=True)
    delib_path.write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    return run_store, run_id, goal_spec


def _seed_zeus_delegation(
    *,
    zeus: ZeusService,
    project: ProjectRecord,
    run_id: str,
    hermes_thread_id: str | None = None,
) -> tuple[str, DelegationRecord]:
    thread = zeus.store.get_or_create_zeus_thread(title="Zeus Stage1 Handoff")
    delegation = zeus.store.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Build webhook relay MVP",
            status="awaiting_human",
            target_hermes_thread_id=hermes_thread_id,
            dispatched_run_ids=[run_id],
        )
    )
    return thread.thread_id, delegation


def test_extract_run_pause_snapshot_and_readonly_produce_four_agent_spec_ruling_preview(
    tmp_path: Path,
) -> None:
    """Paused gate_spec with four-agent deliberation projects FourAgentSpecPreview & 3 options."""
    _home, repo_root, project, _gstore = _init_project(tmp_path)
    state_dir = Path(project.state_dir)
    run_store, run_id, spec = _seed_paused_spec_deliberate_run(
        state_dir=state_dir,
        workspace_root=repo_root,
    )

    rw_snap = extract_run_pause_snapshot(run_store, run_id)
    ro_snap = extract_run_pause_snapshot_readonly(state_dir / "olympus.db", run_id)

    for snap in (rw_snap, ro_snap):
        assert snap is not None
        assert snap["pause_kind"] == FOUR_AGENT_SPEC_RULING_PAUSE_KIND
        assert snap["gate"] == "spec"
        assert snap["artifact_hash"] == spec.content_hash
        assert snap["recommended_option_id"] == "handoff_hermes"
        option_ids = [opt["option_id"] for opt in snap["options"]]
        assert option_ids == ["handoff_hermes", "promote_design", "revise_only"]
        preview = snap["spec_preview"]
        assert preview["run_id"] == run_id
        assert preview["goal_spec_hash"] == spec.content_hash
        assert preview["can_handoff_to_hermes"] is True
        assert preview["resolved_conflict_count"] == 1
        assert len(preview["acceptance_items"]) == 2
        assert len(preview["decision_forks"]) == 1
        assert preview["decision_forks"][0]["decision_id"] == "HD-1"


def test_zeus_materialize_escalation_forces_user_inbox_and_persists_spec_preview(
    tmp_path: Path,
) -> None:
    """four_agent_spec_ruling must always materialize into user_inbox with persisted preview."""
    olympus_home, repo_root, project, _gstore = _init_project(tmp_path)
    state_dir = Path(project.state_dir)
    run_store, run_id, spec = _seed_paused_spec_deliberate_run(
        state_dir=state_dir,
        workspace_root=repo_root,
    )
    provider = _ScriptedProvider()
    zeus = ZeusService(
        provider=provider,
        config=ZeusConfig(olympus_home=olympus_home, allowed_roots=(tmp_path / "repos",)),
    )
    thread_id, delegation = _seed_zeus_delegation(zeus=zeus, project=project, run_id=run_id)
    draft = extract_run_pause_snapshot(run_store, run_id)
    assert draft is not None

    packet = zeus._materialize_escalation_packet(
        delegation=delegation,
        zeus_thread_id=thread_id,
        draft=draft,
        round_index=0,
    )
    assert packet.pause_kind == FOUR_AGENT_SPEC_RULING_PAUSE_KIND
    assert packet.scope == "user_inbox"
    assert packet.status == "awaiting_user"
    assert [opt.option_id for opt in packet.options] == [
        "handoff_hermes",
        "promote_design",
        "revise_only",
    ]
    assert packet.spec_preview is not None
    assert packet.spec_preview.goal_spec_hash == spec.content_hash

    reloaded = zeus.store.get_escalation(packet.escalation_id)
    assert reloaded.scope == "user_inbox"
    assert reloaded.status == "awaiting_user"
    assert reloaded.spec_preview is not None
    assert reloaded.spec_preview.run_id == run_id
    assert reloaded.spec_preview.decision_forks[0].decision_id == "HD-1"


def test_one_card_signoff_with_fork_rulings_freezes_acceptance_spec_and_wakes_hermes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One-card sign-off: Captain ruling -> approve -> freeze AcceptanceSpec -> wake Hermes."""
    olympus_home, repo_root, project, _gstore = _init_project(tmp_path)
    state_dir = Path(project.state_dir)
    run_store, run_id, _spec_v1 = _seed_paused_spec_deliberate_run(
        state_dir=state_dir,
        workspace_root=repo_root,
    )
    hermes_thread = run_store.get_or_create_hermes_thread(workspace_root=repo_root)

    repair_calls: list[dict[str, Any]] = []
    updated_spec = _make_goal_spec(version=2, goal_suffix=" using SQLite WAL queue")

    def _fake_handle_ask_and_repair(
        self: AlignStage,
        *,
        run_id: str,
        raw_goal: str = "",
        constraints: Sequence[str] | None = None,
        workspace_mode: str | None = None,
        target_id: str | None = None,
        message: str = "",
        strict_canonical: bool = True,
    ) -> GoalSpec:
        del raw_goal, constraints, workspace_mode, strict_canonical
        repair_calls.append({"run_id": run_id, "target_id": target_id, "message": message})
        self.store.save_spec(run_id, updated_spec)
        updated_delib = _make_deliberation_summary(
            spec_version=2,
            include_fork=True,
            chosen_option_id="opt_sqlite",
            chosen_answer="SQLite WAL queue",
        )
        delib_path = state_dir / "runs" / run_id / "deliberation-align.json"
        delib_path.write_text(updated_delib.model_dump_json(indent=2), encoding="utf-8")
        return updated_spec

    monkeypatch.setattr(AlignStage, "handle_four_agent_ask_and_repair", _fake_handle_ask_and_repair)

    hermes_messages: list[str] = []

    def _spy_send_message(
        self: HermesService,
        message: str,
        *,
        thread_id: str | None = None,
        constraints: Sequence[str] | None = None,
    ) -> tuple[Any, Any]:
        del constraints
        hermes_messages.append(message)
        return orig_send_message(self, message, thread_id=thread_id)

    orig_send_message = HermesService.send_message
    monkeypatch.setattr(HermesService, "send_message", _spy_send_message)

    provider = _ScriptedProvider(
        [
            LLMResponse(
                content="Received frozen AcceptanceSpec; starting isolated worker implementation.",
                tool_calls=(),
                usage=UsageStats(input_tokens=20, output_tokens=15),
            )
        ]
    )
    config = ZeusConfig(
        olympus_home=olympus_home,
        allowed_roots=(tmp_path / "repos",),
        wait=True,
        record_only=True,
    )
    zeus = ZeusService(
        provider=provider,
        config=config,
        escalation_resume_bridge=build_default_escalation_resume_bridge(
            provider=provider,
            config=config,
        ),
    )
    thread_id, delegation = _seed_zeus_delegation(
        zeus=zeus,
        project=project,
        run_id=run_id,
        hermes_thread_id=hermes_thread.thread_id,
    )
    draft = extract_run_pause_snapshot(run_store, run_id)
    assert draft is not None
    packet = zeus._materialize_escalation_packet(
        delegation=delegation,
        zeus_thread_id=thread_id,
        draft=draft,
    )

    res = zeus.resolve_user_escalation(
        packet.escalation_id,
        ruling_message="Keep webhook timeout under 5s",
        fork_rulings={"HD-1": "opt_sqlite"},
        post_approve_action="handoff_hermes",
    )
    assert res["ok"] is True
    assert res["fenced"] is False

    # 1. Verify 1-turn Captain fast ruling was invoked with structured fork ruling
    assert len(repair_calls) == 1
    assert repair_calls[0]["target_id"] == "human_rulings"
    parsed_ruling = json.loads(repair_calls[0]["message"])
    assert parsed_ruling["rulings"]["HD-1"] == {
        "option_id": "opt_sqlite",
        "answer": "SQLite WAL queue",
    }
    assert parsed_ruling["note"] == "Keep webhook timeout under 5s"

    # 2. Verify spec_deliberate run completed and GoalSpec v2 is approved
    final_snap = run_store.get_run(run_id)
    assert final_snap["status"] == RunStatus.COMPLETED
    assert final_snap["spec"].content_hash == updated_spec.content_hash
    assert run_store.is_approved(
        run_id=run_id,
        target=ApprovalTarget.GOAL_SPEC,
        target_id=updated_spec.spec_id,
        target_hash=updated_spec.content_hash,
    )

    # 3. Verify AcceptanceSpec persisted in HoldoutVault with traceability
    events = run_store.list_events(run_id)
    frozen_events = [e for e in events if e.event_type == "handoff.acceptance_spec_frozen"]
    dispatched_events = [e for e in events if e.event_type == "handoff.hermes_dispatched"]
    assert len(frozen_events) == 1
    assert len(dispatched_events) == 1
    expected_key = build_handoff_idempotency_key(
        run_id=run_id,
        goal_spec_hash=updated_spec.content_hash,
    )
    assert dispatched_events[0].payload["handoff_key"] == expected_key
    acc_hash = dispatched_events[0].payload["acceptance_spec_hash"]

    vault = HoldoutVault(project_slug=project.slug, olympus_home=olympus_home)
    loaded_spec = vault.load_acceptance_spec(acc_hash)
    assert loaded_spec is not None
    assert loaded_spec.source_goal_spec_hash == updated_spec.content_hash
    assert loaded_spec.frozen_by == "user"

    # 4. Verify Hermes was woken exactly once with structured [ACCEPTED_SPEC_HANDOFF]
    assert len(hermes_messages) == 1
    msg = hermes_messages[0]
    assert "[ACCEPTED_SPEC_HANDOFF]" in msg
    assert acc_hash in msg
    assert updated_spec.content_hash in msg
    assert "REQ-1" in msg


def test_handoff_idempotency_prevents_double_waking_hermes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeating handoff for the same (run_id, goal_spec_hash) never double-wakes Hermes."""
    olympus_home, repo_root, project, _gstore = _init_project(tmp_path)
    state_dir = Path(project.state_dir)
    run_store, run_id, spec = _seed_paused_spec_deliberate_run(
        state_dir=state_dir,
        workspace_root=repo_root,
    )
    hermes_thread = run_store.get_or_create_hermes_thread(workspace_root=repo_root)

    wake_count = 0
    orig_send_message = HermesService.send_message

    def _counting_send_message(
        self: HermesService,
        message: str,
        *,
        thread_id: str | None = None,
        **kwargs: Any,
    ) -> tuple[Any, Any]:
        nonlocal wake_count
        wake_count += 1
        return orig_send_message(self, message, thread_id=thread_id, **kwargs)

    monkeypatch.setattr(HermesService, "send_message", _counting_send_message)

    provider = _ScriptedProvider(
        [
            LLMResponse(
                content="Dispatched workers.",
                tool_calls=(),
                usage=UsageStats(input_tokens=10, output_tokens=5),
            )
        ]
    )
    config = ZeusConfig(
        olympus_home=olympus_home,
        allowed_roots=(tmp_path / "repos",),
        wait=True,
        record_only=True,
    )
    packet = EscalationPacket(
        delegation_id="del-idem",
        zeus_thread_id="zt-idem",
        project_id=project.project_id,
        hermes_thread_id=hermes_thread.thread_id,
        run_id=run_id,
        gate="spec",
        artifact_hash=spec.content_hash,
        pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
        question_summary="Review spec",
    )

    first = _handoff_approved_spec_to_hermes(
        project=project,
        packet=packet,
        run_store=run_store,
        project_root=repo_root,
        project_state_dir=state_dir,
        provider=provider,
        config=config,
    )
    second = _handoff_approved_spec_to_hermes(
        project=project,
        packet=packet,
        run_store=run_store,
        project_root=repo_root,
        project_state_dir=state_dir,
        provider=provider,
        config=config,
    )

    assert first.outcome == "applied"
    assert second.outcome == "applied"
    assert "Idempotent handoff replay" in second.summary
    assert wake_count == 1
    dispatched = [
        e for e in run_store.list_events(run_id) if e.event_type == "handoff.hermes_dispatched"
    ]
    assert len(dispatched) == 1


def test_handoff_failure_preserves_frozen_spec_records_failed_and_allows_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If Hermes wake-up fails, frozen AcceptanceSpec stays persisted and retry succeeds."""
    olympus_home, repo_root, project, _gstore = _init_project(tmp_path)
    state_dir = Path(project.state_dir)
    run_store, run_id, spec = _seed_paused_spec_deliberate_run(
        state_dir=state_dir,
        workspace_root=repo_root,
    )
    hermes_thread = run_store.get_or_create_hermes_thread(workspace_root=repo_root)

    attempts = 0
    orig_send_message = HermesService.send_message

    def _flaky_send_message(
        self: HermesService,
        message: str,
        *,
        thread_id: str | None = None,
        **kwargs: Any,
    ) -> tuple[Any, Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient Hermes provider outage")
        return orig_send_message(self, message, thread_id=thread_id, **kwargs)

    monkeypatch.setattr(HermesService, "send_message", _flaky_send_message)

    provider = _ScriptedProvider(
        [
            LLMResponse(
                content="Retry succeeded; proceeding with implementation.",
                tool_calls=(),
                usage=UsageStats(input_tokens=10, output_tokens=5),
            )
        ]
    )
    config = ZeusConfig(
        olympus_home=olympus_home,
        allowed_roots=(tmp_path / "repos",),
        wait=True,
        record_only=True,
    )
    packet = EscalationPacket(
        delegation_id="del-retry",
        zeus_thread_id="zt-retry",
        project_id=project.project_id,
        hermes_thread_id=hermes_thread.thread_id,
        run_id=run_id,
        gate="spec",
        artifact_hash=spec.content_hash,
        pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
        question_summary="Review spec",
    )

    first = _handoff_approved_spec_to_hermes(
        project=project,
        packet=packet,
        run_store=run_store,
        project_root=repo_root,
        project_state_dir=state_dir,
        provider=provider,
        config=config,
    )
    assert first.outcome == "applied"
    assert first.status == "failed"
    assert "retryable" in first.summary.lower()
    assert "transient Hermes provider outage" in first.summary

    events_after_fail = run_store.list_events(run_id)
    failed_events = [e for e in events_after_fail if e.event_type == "handoff.hermes_failed"]
    dispatched_events = [
        e for e in events_after_fail if e.event_type == "handoff.hermes_dispatched"
    ]
    assert len(failed_events) == 1
    assert len(dispatched_events) == 0

    acc_hash = failed_events[0].payload["acceptance_spec_hash"]
    vault = HoldoutVault(project_slug=project.slug, olympus_home=olympus_home)
    assert vault.load_acceptance_spec(acc_hash) is not None

    # Retry succeeds and records handoff.hermes_dispatched
    second = _handoff_approved_spec_to_hermes(
        project=project,
        packet=packet,
        run_store=run_store,
        project_root=repo_root,
        project_state_dir=state_dir,
        provider=provider,
        config=config,
    )
    assert second.outcome == "applied"
    assert second.status == "completed"
    assert attempts == 2
    dispatched_after_retry = [
        e for e in run_store.list_events(run_id) if e.event_type == "handoff.hermes_dispatched"
    ]
    assert len(dispatched_after_retry) == 1


def test_revise_only_updates_spec_stays_paused_and_emits_refreshed_escalation_card(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """revise_only runs 1-turn Captain revision, stays at gate_spec, and emits refreshed card."""
    olympus_home, repo_root, project, _gstore = _init_project(tmp_path)
    state_dir = Path(project.state_dir)
    run_store, run_id, spec_v1 = _seed_paused_spec_deliberate_run(
        state_dir=state_dir,
        workspace_root=repo_root,
    )
    spec_v2 = _make_goal_spec(version=2, goal_suffix=" with per-tenant rate limiting")

    def _fake_repair(self: AlignStage, *, run_id: str, **kwargs: Any) -> GoalSpec:
        del kwargs
        self.store.save_spec(run_id, spec_v2)
        updated_delib = _make_deliberation_summary(spec_version=2, include_fork=False)
        delib_path = state_dir / "runs" / run_id / "deliberation-align.json"
        delib_path.write_text(updated_delib.model_dump_json(indent=2), encoding="utf-8")
        return spec_v2

    monkeypatch.setattr(AlignStage, "handle_four_agent_ask_and_repair", _fake_repair)

    provider = _ScriptedProvider()
    config = ZeusConfig(
        olympus_home=olympus_home,
        allowed_roots=(tmp_path / "repos",),
        wait=True,
        record_only=True,
    )
    zeus = ZeusService(
        provider=provider,
        config=config,
        escalation_resume_bridge=build_default_escalation_resume_bridge(
            provider=provider,
            config=config,
        ),
    )
    thread_id, delegation = _seed_zeus_delegation(zeus=zeus, project=project, run_id=run_id)
    draft = extract_run_pause_snapshot(run_store, run_id)
    assert draft is not None
    packet = zeus._materialize_escalation_packet(
        delegation=delegation,
        zeus_thread_id=thread_id,
        draft=draft,
    )
    assert packet.artifact_hash == spec_v1.content_hash

    res = zeus.resolve_user_escalation(
        packet.escalation_id,
        ruling_message="Please add per-tenant rate limiting to acceptance criteria.",
        post_approve_action="revise_only",
    )
    assert res["ok"] is True
    assert res["fenced"] is False
    assert "next_escalation" in res
    assert "user_card" in res

    # Run stays awaiting_human at gate_spec with spec_v2 (not approved yet)
    snap_after = run_store.get_run(run_id)
    assert snap_after["status"] == RunStatus.AWAITING_HUMAN
    assert snap_after["spec"].content_hash == spec_v2.content_hash
    assert not run_store.is_approved(
        run_id=run_id,
        target=ApprovalTarget.GOAL_SPEC,
        target_id=spec_v2.spec_id,
        target_hash=spec_v2.content_hash,
    )

    # New awaiting_user escalation materialized with updated artifact_hash & spec_preview
    inbox = zeus.list_user_inbox(thread_id=thread_id)
    assert len(inbox) == 1
    refreshed = inbox[0]
    assert refreshed.escalation_id != packet.escalation_id
    assert refreshed.artifact_hash == spec_v2.content_hash
    assert refreshed.spec_preview is not None
    assert refreshed.spec_preview.goal_spec_hash == spec_v2.content_hash
    assert refreshed.spec_preview.spec_version == 2


def test_promote_design_approves_spec_promotes_to_full_sdlc_tdd_and_advances_to_design(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """promote_design approves GoalSpec, promotes to full_sdlc_tdd, and resumes at design."""
    olympus_home, repo_root, project, _gstore = _init_project(tmp_path)
    state_dir = Path(project.state_dir)
    run_store, run_id, spec = _seed_paused_spec_deliberate_run(
        state_dir=state_dir,
        workspace_root=repo_root,
    )

    # Direct unit verification of RunControl.promote_to_design + idempotency + resolve_resume_node
    control_run_store, rid_ctrl, spec_ctrl = _seed_paused_spec_deliberate_run(
        state_dir=tmp_path / "ctrl_state",
        workspace_root=repo_root,
    )
    control = RunControl(control_run_store)
    snap_before = control_run_store.get_run(rid_ctrl)
    # Cannot promote before GoalSpec approval
    with pytest.raises(ValueError, match="must be approved"):
        control.promote_to_design(
            rid_ctrl,
            operation_id="op-early",
            expected_state_revision=int(snap_before["state_revision"]),
        )
    control.confirm_spec(
        rid_ctrl,
        approver="human",
        expected_revision=int(snap_before["state_revision"]),
    )
    snap_approved = control_run_store.get_run(rid_ctrl)
    promo1 = control.promote_to_design(
        rid_ctrl,
        target_workflow="full_sdlc_tdd",
        operation_id="op-promote-1",
        expected_state_revision=int(snap_approved["state_revision"]),
        auto_advance=False,
        actor="zeus",
    )
    promo2 = control.promote_to_design(
        rid_ctrl,
        target_workflow="full_sdlc_tdd",
        operation_id="op-promote-1",
        expected_state_revision=int(snap_approved["state_revision"]),
        auto_advance=False,
        actor="zeus",
    )
    assert promo1["deduplicated"] is False
    assert promo2["deduplicated"] is True
    assert {k: v for k, v in promo1.items() if k != "deduplicated"} == {
        k: v for k, v in promo2.items() if k != "deduplicated"
    }
    assert promo1["workflow"] == "full_sdlc_tdd"
    assert promo1["promotion_kind"] == "spec_to_design"
    promoted_snap = control_run_store.get_run(rid_ctrl)
    assert promoted_snap["workflow_name"] == "full_sdlc_tdd"
    assert resolve_resume_node(
        load_workflow("full_sdlc_tdd"),
        promoted_snap,
        store=control_run_store,
    ) == "design"
    promo_events = [
        e
        for e in control_run_store.list_events(rid_ctrl)
        if e.event_type == "run.workflow_promoted"
    ]
    assert len(promo_events) == 1
    assert promo_events[0].payload["promotion_kind"] == "spec_to_design"
    assert promo_events[0].payload["from_workflow"] == "spec_deliberate"
    assert promo_events[0].payload["to_workflow"] == "full_sdlc_tdd"
    assert spec_ctrl.spec_id == promoted_snap["spec"].spec_id

    # End-to-end via ZeusService.resolve_user_escalation(post_approve_action="promote_design")
    continued_entries: list[tuple[str, str, str | None]] = []

    def _fake_continue(self: SessionRunner, rid: str, definition: Any) -> SessionEnvelope:
        cur_snap = self.store.get_run(rid)
        entry = resolve_resume_node(definition, cur_snap, store=self.store)
        continued_entries.append((rid, definition.name, entry))
        return self._emit_pause(
            rid,
            PauseKind.APPROVAL,
            node="gate_design",
            gate="design",
            reason="DesignSpec ready at gate_design.",
        )

    monkeypatch.setattr(SessionRunner, "_continue", _fake_continue)

    provider = _ScriptedProvider()
    config = ZeusConfig(
        olympus_home=olympus_home,
        allowed_roots=(tmp_path / "repos",),
        wait=True,
        record_only=True,
    )
    zeus = ZeusService(
        provider=provider,
        config=config,
        escalation_resume_bridge=build_default_escalation_resume_bridge(
            provider=provider,
            config=config,
        ),
    )
    thread_id, delegation = _seed_zeus_delegation(zeus=zeus, project=project, run_id=run_id)
    draft = extract_run_pause_snapshot(run_store, run_id)
    assert draft is not None
    packet = zeus._materialize_escalation_packet(
        delegation=delegation,
        zeus_thread_id=thread_id,
        draft=draft,
    )

    res = zeus.resolve_user_escalation(
        packet.escalation_id,
        post_approve_action="promote_design",
    )
    assert res["ok"] is True
    assert res["fenced"] is False
    assert continued_entries == [(run_id, "full_sdlc_tdd", "design")]

    snap_after = run_store.get_run(run_id)
    assert snap_after["workflow_name"] == "full_sdlc_tdd"
    assert run_store.is_approved(
        run_id=run_id,
        target=ApprovalTarget.GOAL_SPEC,
        target_id=spec.spec_id,
        target_hash=spec.content_hash,
    )


def test_spec_only_without_workspace_root_fails_closed_on_handoff_and_promote(
    tmp_path: Path,
) -> None:
    """spec_only runs without workspace_root fail closed before approving or mutating state."""
    _home, repo_root, project, _gstore = _init_project(tmp_path)
    state_dir = Path(project.state_dir)
    run_store, run_id, spec = _seed_paused_spec_deliberate_run(
        state_dir=state_dir,
        workspace_root=None,
        workspace_mode="spec_only",
    )

    snapshot = extract_run_pause_snapshot(run_store, run_id)
    assert snapshot is not None
    assert snapshot["pause_kind"] == FOUR_AGENT_SPEC_RULING_PAUSE_KIND
    assert snapshot["recommended_option_id"] == "revise_only"
    assert snapshot["spec_preview"]["can_handoff_to_hermes"] is False
    assert snapshot["spec_preview"]["handoff_blocked_reason"]

    runner = SessionRunner(
        SessionConfig(
            workspace_root=repo_root,
            state_dir=state_dir,
            workspace_mode="spec_only",
            provider_builder=lambda **_kwargs: _ScriptedProvider(),
        )
    )
    for blocked_action in ("handoff_hermes", "promote_design"):
        outcome, envelope = runner.apply_escalation_ruling(
            run_id=run_id,
            expected_artifact_hash=spec.content_hash,
            post_approve_action=blocked_action,  # type: ignore[arg-type]
        )
        assert outcome == "fenced"
        assert envelope is None
        assert not run_store.is_approved(
            run_id=run_id,
            target=ApprovalTarget.GOAL_SPEC,
            target_id=spec.spec_id,
            target_hash=spec.content_hash,
        )
        assert run_store.get_run(run_id)["workflow_name"] == "spec_deliberate"

    # RunControl.promote_to_design also fails closed even if spec were manually approved
    control = RunControl(run_store)
    snap = run_store.get_run(run_id)
    control.confirm_spec(run_id, approver="human", expected_revision=int(snap["state_revision"]))
    snap2 = run_store.get_run(run_id)
    with pytest.raises(ValueError, match="spec_only"):
        control.promote_to_design(
            run_id,
            operation_id="op-blocked-spec-only",
            expected_state_revision=int(snap2["state_revision"]),
        )


def test_refresh_delegation_attaches_readonly_four_agent_progress_for_active_runs(
    tmp_path: Path,
) -> None:
    """refresh_delegation exposes read-only four_agent_progress for active runs."""
    olympus_home, repo_root, project, _gstore = _init_project(tmp_path)
    state_dir = Path(project.state_dir)
    run_store = RunStore(state_dir / "olympus.db")
    run_id = run_store.create_run(
        title="Active Four-Agent Run",
        mode=RunMode.EXECUTION,
        workflow_name="spec_deliberate",
        workspace_root=repo_root,
        workspace_mode="greenfield",
    )
    run_store.append_event(
        run_id=run_id,
        stage="align_deliberation",
        event_type="deliberation.round_started",
        actor="align",
        payload={"mode": "four_agent", "round_index": 0},
    )
    run_store.append_event(
        run_id=run_id,
        stage="align_deliberation",
        event_type="deliberation.agent_started",
        actor="align",
        payload={
            "mode": "four_agent",
            "round_index": 0,
            "turn_id": "t-res-1",
            "phase": "investigate",
            "role": "researcher",
        },
    )
    run_store.append_event(
        run_id=run_id,
        stage="align_deliberation",
        event_type="deliberation.agent_completed",
        actor="align",
        payload={
            "mode": "four_agent",
            "round_index": 0,
            "turn_id": "t-res-1",
            "phase": "investigate",
            "role": "researcher",
            "status": "completed",
        },
    )
    run_store.append_event(
        run_id=run_id,
        stage="align_deliberation",
        event_type="deliberation.agent_started",
        actor="align",
        payload={
            "mode": "four_agent",
            "round_index": 0,
            "turn_id": "t-con-1",
            "phase": "investigate",
            "role": "contrarian",
        },
    )

    direct_progress = extract_run_four_agent_progress_readonly(state_dir / "olympus.db", run_id)
    assert direct_progress is not None
    assert direct_progress["run_id"] == run_id
    assert "researcher" in direct_progress["roles_completed"]
    assert "contrarian" in direct_progress["roles_running"]

    zeus = ZeusService(
        provider=_ScriptedProvider(),
        config=ZeusConfig(olympus_home=olympus_home, allowed_roots=(tmp_path / "repos",)),
    )
    _thread_id, delegation = _seed_zeus_delegation(zeus=zeus, project=project, run_id=run_id)
    receipt = zeus.refresh_delegation(delegation.delegation_id)
    assert receipt["ok"] is True
    assert len(receipt["runs"]) == 1
    progress = receipt["runs"][0].get("four_agent_progress")
    assert progress is not None
    assert progress["run_id"] == run_id
    assert "researcher" in progress["roles_completed"]
    assert "contrarian" in progress["roles_running"]
    assert progress["ariadne_deep_link"]


def test_delegate_to_project_forwards_alignment_mode_and_preserves_11_tool_invariant(
    tmp_path: Path,
) -> None:
    """delegate_to_project supports alignment_mode while keeping 11-tool Zeus surface."""
    olympus_home, _repo_root, project, _gstore = _init_project(tmp_path)
    seen_objectives: list[str] = []

    def _capture_bridge(
        proj: ProjectRecord,
        objective: str,
        constraints: list[str],
        mode: str,
    ) -> ZeusProjectDelegationResult:
        del proj, constraints, mode
        seen_objectives.append(objective)
        return ZeusProjectDelegationResult(
            hermes_thread_id="ht-demo",
            status="completed",
            assistant_reply="Dispatched.",
            summary="Dispatched.",
        )

    zeus = ZeusService(
        provider=_ScriptedProvider(),
        config=ZeusConfig(olympus_home=olympus_home, allowed_roots=(tmp_path / "repos",)),
        project_bridge=_capture_bridge,
    )
    thread = zeus.store.get_or_create_zeus_thread(title="Alignment Mode Test")
    toolkit = ZeusToolkit(
        service=zeus,
        thread_id=thread.thread_id,
        user_message_id="msg-1",
    )

    specs = toolkit.tool_specs()
    assert len(ZEUS_TOOL_NAMES) == 11
    assert {s.name for s in specs} == ZEUS_TOOL_NAMES
    delegate_spec = next(s for s in specs if s.name == "delegate_to_project")
    assert delegate_spec.parameters["properties"]["alignment_mode"]["enum"] == [
        "auto",
        "four_agent",
        "light",
    ]

    r_four = json.loads(
        toolkit.execute(
            "delegate_to_project",
            {
                "project_ref": project.slug,
                "objective": "Build a new real-time collaboration workbench",
                "alignment_mode": "four_agent",
            },
        )
    )
    r_light = json.loads(
        toolkit.execute(
            "delegate_to_project",
            {
                "project_ref": project.slug,
                "objective": "Fix typo in README",
                "alignment_mode": "light",
            },
        )
    )
    r_auto = json.loads(
        toolkit.execute(
            "delegate_to_project",
            {
                "project_ref": project.slug,
                "objective": "Add health endpoint",
            },
        )
    )

    assert r_four["ok"] is True
    assert r_light["ok"] is True
    assert r_auto["ok"] is True
    assert seen_objectives[0].endswith("[Alignment Mode: four_agent]")
    assert seen_objectives[1].endswith("[Alignment Mode: light]")
    assert "[Alignment Mode:" not in seen_objectives[2]

    # Verify Hermes orchestrator prompt encodes tiered Route A+ / 2A and [ACCEPTED_SPEC_HANDOFF]
    assert 'dispatch_run("spec_deliberate")' in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM
    assert "[Alignment Mode: four_agent]" in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM
    assert "[Alignment Mode: light]" in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM
    assert "[ACCEPTED_SPEC_HANDOFF]" in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM
    assert 'dispatch_run("deliberative_blueprint")' in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM
    assert "prepare_acceptance_spec" in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM

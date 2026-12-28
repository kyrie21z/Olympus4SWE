"""Tests for spec_deliberate workflow, four-agent bridge, previews, and SQLite persistence."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from olympus.core.contracts import (
    AgentMandate,
    AgentTurnMetric,
    ApprovalDecision,
    ApprovalRecord,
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
    RunEvent,
    RunStatus,
    SpecialistFinding,
    SpecialistReport,
)
from olympus.core.fingerprint import content_hash
from olympus.core.four_agent_bridge import (
    build_four_agent_spec_preview,
    build_handoff_idempotency_key,
    goal_spec_to_acceptance_spec,
    project_four_agent_progress,
)
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    EscalationPacket,
    EscalationRuling,
    classify_escalation_risk_and_category,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.core.verification_contracts import AcceptanceCriterion, AcceptanceSpec
from olympus.graph.loader import (
    build_graph,
    describe_workflow,
    list_builtin_workflows,
    load_workflow,
)
from olympus.graph.progress import resolve_resume_node


def _sample_goal_spec(*, version: int = 1) -> GoalSpec:
    return GoalSpec(
        spec_id="spec-demo-01",
        version=version,
        goal="Build a multi-tenant webhook relay service with replay support",
        requirements=[
            RequirementItem(
                id="REQ-1",
                actor="operator",
                description="Register webhook endpoints per tenant",
                acceptance_criteria=[
                    "WHEN an operator submits a valid URL THE SYSTEM SHALL store the endpoint",
                    "IF the URL scheme is not HTTPS THEN THE SYSTEM SHALL reject with 400",
                ],
            ),
            RequirementItem(
                id="REQ-2",
                actor="system",
                description="Replay failed deliveries on demand",
                acceptance_criteria=[
                    "WHEN replay is triggered THE SYSTEM SHALL re-enqueue failed deliveries",
                ],
            ),
        ],
        out_of_scope=["Custom billing portals"],
        constraints=["Keep local SQLite store for MVP"],
        observable_surfaces=["POST /api/webhooks", "POST /api/deliveries/{id}/replay"],
        actors=["operator", "system"],
        test_seams=["olympus_relay.api:create_app"],
    )


def _sample_four_agent_deliberation() -> FourAgentDeliberation:
    plan_r0 = CaptainPlan(
        problem_framing="Align initial webhook relay scope",
        key_tensions=["Retry policy vs operator control"],
        mandates=[
            AgentMandate(role="researcher", mission="Check existing relay conventions"),
            AgentMandate(role="logician", mission="Verify state transitions"),
            AgentMandate(role="contrarian", mission="Challenge retry edge cases"),
        ],
    )
    round0 = FourAgentRound(
        round_index=0,
        trigger="initial",
        plan=plan_r0,
        reports=[
            SpecialistReport(
                role="researcher",
                headline="Found HTTP webhook pattern",
                findings=[
                    SpecialistFinding(
                        finding_id="F-1",
                        title="HTTPS required",
                        detail="Only HTTPS targets are permitted",
                    )
                ],
            )
        ],
        executive_summary="Round 0 initial draft summary.",
        resolved_conflicts=[
            ResolvedConflict(
                conflict_id="RC-0",
                topic="Protocol restriction",
                parties=["researcher", "contrarian"],
                resolution="Enforce HTTPS-only endpoints",
            )
        ],
        pending_decisions=[],
        spec_version=1,
    )
    round1 = FourAgentRound(
        round_index=1,
        trigger="human_followup",
        user_followup="Clarify replay backoff and retention",
        plan=plan_r0,
        reports=[
            SpecialistReport(role="researcher", headline="Checked retention defaults"),
            SpecialistReport(role="logician", headline="Verified idempotency states"),
            SpecialistReport(role="contrarian", headline="Flagged replay storm risk"),
        ],
        executive_summary="Round 1 converged on bounded replay with one open retention fork.",
        resolved_conflicts=[
            ResolvedConflict(
                conflict_id="RC-1",
                topic="Retry cap",
                parties=["logician", "contrarian"],
                resolution="Cap automated retries at 5 attempts",
            ),
            ResolvedConflict(
                conflict_id="RC-2",
                topic="Idempotency header",
                parties=["researcher", "logician"],
                resolution="Include X-Delivery-ID on every attempt",
            ),
        ],
        pending_decisions=[
            HumanDecisionFork(
                decision_id="HD-1",
                topic="Delivery log retention window",
                why_human_must_decide="Trades storage footprint against auditability",
                parties=["researcher", "contrarian"],
                blocking=True,
                options=[
                    HumanDecisionOption(
                        option_id="opt-7d",
                        label="7 days",
                        summary="Compact SQLite footprint",
                        supported_by=["contrarian"],
                        recommended=False,
                    ),
                    HumanDecisionOption(
                        option_id="opt-30d",
                        label="30 days",
                        summary="Balanced audit window",
                        supported_by=["researcher", "logician"],
                        recommended=True,
                    ),
                ],
            ),
            HumanDecisionFork(
                decision_id="HD-2",
                topic="Default payload timeout",
                why_human_must_decide="Already answered by operator",
                blocking=False,
                options=[
                    HumanDecisionOption(
                        option_id="opt-10s",
                        label="10 seconds",
                        summary="Standard timeout",
                        recommended=True,
                    )
                ],
                chosen_option_id="opt-10s",
            ),
        ],
        spec_version=2,
    )
    return FourAgentDeliberation(
        active_phase="ready",
        rounds=[round0, round1],
        agent_runs=[
            AgentTurnMetric(turn_id="t1", phase="decompose", role="captain", status="completed"),
            AgentTurnMetric(
                turn_id="t2", phase="investigate", role="researcher", status="completed"
            ),
            AgentTurnMetric(turn_id="t3", phase="investigate", role="logician", status="completed"),
            AgentTurnMetric(
                turn_id="t4", phase="investigate", role="contrarian", status="completed"
            ),
            AgentTurnMetric(turn_id="t5", phase="synthesize", role="captain", status="completed"),
        ],
    )


def test_spec_deliberate_manifest_and_graph() -> None:
    assert "spec_deliberate" in list_builtin_workflows()
    definition = load_workflow("spec_deliberate")
    assert definition.name == "spec_deliberate"
    assert definition.family == "sdlc"
    assert definition.autonomy == "gated"
    assert definition.cost_tier == "medium"
    assert definition.stop_after == "goal"
    assert definition.topology == "modular_product"
    assert definition.gate_policy is not None
    assert definition.gate_policy.gate_spec == "require_human"
    assert definition.description.strip()
    assert definition.routing_cue.strip()
    assert definition.applicable_scenarios
    assert definition.anti_patterns

    node_by_name = {node.name: node for node in definition.nodes}
    assert list(node_by_name) == ["intake", "align", "critic", "gate_spec"]
    assert node_by_name["intake"].type == "intake_triage"
    assert node_by_name["align"].type == "align_goal"
    assert node_by_name["align"].params == {
        "strict_canonical": True,
        "critique": False,
        "pause_on_blockers": False,
    }
    assert node_by_name["critic"].type == "critic_parallel"
    assert node_by_name["critic"].params == {
        "deliberation": True,
        "four_agent": True,
        "strict_canonical": True,
    }
    assert node_by_name["gate_spec"].type == "human_gate"
    assert node_by_name["gate_spec"].params == {"gate": "spec"}

    graph = build_graph(definition)
    graph_desc = graph.describe()
    assert {node["name"] for node in graph_desc["nodes"]} == {
        "intake",
        "align",
        "critic",
        "gate_spec",
    }
    assert set(graph_desc["routers"]) == {"intake", "align", "critic"}
    intake_router = next(r for r in definition.routers if r.at == "intake")
    assert intake_router.rules["goal_ready"] == "critic"
    assert intake_router.rules["raw"] == "align"

    wf_desc = describe_workflow(definition)
    assert wf_desc["stop_after"] == "goal"


def test_spec_deliberate_resolve_resume_node_returns_none_after_gate_spec_approval(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "runs.db")
    definition = load_workflow("spec_deliberate")
    run_id = store.create_run(
        title="Spec deliberate resume check",
        workflow_name="spec_deliberate",
    )
    spec = _sample_goal_spec()
    store.save_spec(run_id, spec)
    store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.paused",
        actor="supervisor",
        payload={"node": "gate_spec", "reason": "awaiting spec approval"},
    )
    store.set_run_status(
        run_id,
        RunStatus.AWAITING_HUMAN,
        actor="supervisor",
        stage="graph",
        detail={"paused_node": "gate_spec"},
    )

    assert resolve_resume_node(definition, store.get_run(run_id), store=store) == "gate_spec"

    store.record_approval(
        ApprovalRecord(
            run_id=run_id,
            target=ApprovalTarget.GOAL_SPEC,
            target_id=spec.spec_id,
            target_hash=spec.content_hash,
            approver="user",
            decision=ApprovalDecision.APPROVED,
        )
    )
    assert resolve_resume_node(definition, store.get_run(run_id), store=store) is None


def test_goal_spec_to_acceptance_spec_determinism_and_traceability() -> None:
    goal_spec = _sample_goal_spec()
    deliberation = DeliberationSummary(
        stage="align_deliberation",
        four_agent=_sample_four_agent_deliberation(),
    )

    spec_a = goal_spec_to_acceptance_spec(
        goal_spec,
        project_slug="webhook-relay",
        deliberation_summary=deliberation,
        source_run_id="run-abc",
    )
    spec_b = goal_spec_to_acceptance_spec(
        goal_spec,
        project_slug="webhook-relay",
        deliberation_summary=deliberation,
        source_run_id="run-abc",
    )

    assert spec_a.content_hash == spec_b.content_hash
    assert spec_a.source_goal_spec_hash == goal_spec.content_hash
    assert spec_a.source_run_id == "run-abc"
    assert spec_a.frozen_by == "user"
    assert spec_a.risk_tier in ("standard", "full")
    assert spec_a.pilot_checklist_ids == []
    assert all(c.pilot_item_id is None for c in spec_a.criteria)

    ids = [c.criterion_id for c in spec_a.criteria]
    assert "req-REQ-1" in ids
    assert "req-REQ-2" in ids
    req1 = next(c for c in spec_a.criteria if c.criterion_id == "req-REQ-1")
    assert "Register webhook endpoints per tenant" in req1.description
    assert "HTTPS" in req1.description
    assert any("POST /api/webhooks" in c.title for c in spec_a.criteria)
    assert any("olympus_relay.api:create_app" in c.title for c in spec_a.criteria)

    # Multi-requirement greenfield spec with light wording upgrades to at least "standard".
    light_worded_multi_req = GoalSpec(
        spec_id="spec-light-multi",
        goal="Update README and tweak typo across two modules",
        requirements=[
            RequirementItem(
                id="R1",
                description="Update README typo",
                acceptance_criteria=["README spelling fixed"],
            ),
            RequirementItem(
                id="R2",
                description="Update docstring comment",
                acceptance_criteria=["Docstring updated"],
            ),
        ],
    )
    upgraded = goal_spec_to_acceptance_spec(light_worded_multi_req, project_slug="docs-app")
    assert upgraded.risk_tier == "standard"


def test_legacy_acceptance_spec_hash_preserved_when_source_fields_none() -> None:
    criterion = AcceptanceCriterion(
        criterion_id="crit-fixed-1",
        title="Health check passes",
        description="GET /health returns 200 OK",
    )
    legacy_spec = AcceptanceSpec(
        spec_id="aspec-legacy-1",
        project_slug="demo-app",
        task_summary="Verify health endpoint",
        risk_tier="standard",
        criteria=[criterion],
        pilot_checklist_ids=["pilot-smoke", "pilot-auth"],
        frozen_by="user",
    )

    expected_legacy_payload = {
        "project_slug": "demo-app",
        "task_summary": "Verify health endpoint",
        "risk_tier": "standard",
        "criteria": [criterion.model_dump(mode="python")],
        "pilot_checklist_ids": ["pilot-auth", "pilot-smoke"],
    }
    assert legacy_spec._hash_payload() == expected_legacy_payload
    assert legacy_spec.content_hash == content_hash(expected_legacy_payload)

    traced_spec = AcceptanceSpec(
        spec_id="aspec-traced-1",
        project_slug="demo-app",
        task_summary="Verify health endpoint",
        risk_tier="standard",
        criteria=[criterion],
        pilot_checklist_ids=["pilot-smoke", "pilot-auth"],
        frozen_by="user",
        source_goal_spec_hash="sha256:deadbeef",
        source_run_id="run-99",
    )
    assert traced_spec.content_hash != legacy_spec.content_hash
    assert traced_spec._hash_payload()["source_goal_spec_hash"] == "sha256:deadbeef"
    assert traced_spec._hash_payload()["source_run_id"] == "run-99"


def test_goal_spec_to_acceptance_spec_empty_requirements_fallback() -> None:
    empty_req_spec = GoalSpec.model_construct(
        spec_id="spec-empty-req",
        version=1,
        goal="Expose a deterministic CLI status command",
        requirements=[],
        out_of_scope=[],
        constraints=[],
        assumptions=[],
        agent_high_impact_assumptions=[],
        open_ambiguities=[],
        minority_notes=[],
        deliverable_kind=None,
        observable_surfaces=[],
        actors=[],
        test_seams=[],
        content_hash="",
    )

    spec = goal_spec_to_acceptance_spec(
        empty_req_spec,
        project_slug="cli-tool",
        source_run_id="run-empty",
    )
    assert len(spec.criteria) == 1
    assert spec.criteria[0].criterion_id == "goal-fallback"
    assert "Expose a deterministic CLI status command" in spec.criteria[0].description
    assert spec.source_goal_spec_hash is not None
    assert spec.source_goal_spec_hash.startswith("sha256:")
    assert spec.source_run_id == "run-empty"


def test_build_handoff_idempotency_key() -> None:
    key = build_handoff_idempotency_key(run_id="run-123", goal_spec_hash="sha256:abc123")
    assert key == "handoff:run-123:sha256:abc123"
    with pytest.raises(ValueError):
        build_handoff_idempotency_key(run_id="   ", goal_spec_hash="sha256:abc123")
    with pytest.raises(ValueError):
        build_handoff_idempotency_key(run_id="run-123", goal_spec_hash="")


def test_build_four_agent_spec_preview_multi_round_and_blocked_handoff() -> None:
    goal_spec = _sample_goal_spec(version=2)
    deliberation = DeliberationSummary(
        stage="align_deliberation",
        four_agent=_sample_four_agent_deliberation(),
    )

    preview = build_four_agent_spec_preview(
        run_id="run-42",
        goal_spec=goal_spec,
        deliberation_summary=deliberation,
        can_handoff_to_hermes=False,
        handoff_blocked_reason="Blocking fork HD-1 awaits human decision",
    )

    assert preview.run_id == "run-42"
    assert preview.round_index == 1
    assert preview.spec_version == 2
    assert preview.goal_spec_hash == goal_spec.content_hash
    assert preview.goal_summary == goal_spec.goal
    assert "Round 1 converged" in preview.executive_summary
    assert len(preview.acceptance_items) == 2
    assert preview.acceptance_items[0].id == "REQ-1"
    assert preview.acceptance_items[0].actor == "operator"
    assert preview.out_of_scope == ["Custom billing portals"]
    assert preview.observable_surfaces == ["POST /api/webhooks", "POST /api/deliveries/{id}/replay"]
    assert preview.resolved_conflict_count == 2
    assert len(preview.resolved_conflict_summaries) == 2
    assert "Retry cap" in preview.resolved_conflict_summaries[0]
    assert len(preview.decision_forks) == 1
    assert [f.decision_id for f in preview.decision_forks] == ["HD-1"]

    fork1 = preview.decision_forks[0]
    assert fork1.decision_id == "HD-1"
    assert fork1.blocking is True
    assert len(fork1.options) == 2
    assert fork1.options[0].is_recommended is False
    assert fork1.options[1].option_id == "opt-30d"
    assert fork1.options[1].is_recommended is True

    assert preview.can_handoff_to_hermes is False
    assert preview.handoff_blocked_reason == "Blocking fork HD-1 awaits human decision"
    assert preview.ariadne_deep_link == "/runs/run-42?tab=spec&panel=four_agent"


def test_project_four_agent_progress_from_live_events_only() -> None:
    events = [
        RunEvent(
            event_seq=1,
            run_id="run-live",
            stage="align",
            event_type="deliberation.round_started",
            actor="align:captain",
            payload={"stage": "align_deliberation", "mode": "four_agent", "round_index": 0},
            state_revision=1,
        ),
        RunEvent(
            event_seq=2,
            run_id="run-live",
            stage="align",
            event_type="deliberation.agent_started",
            actor="align:captain",
            payload={
                "stage": "align_deliberation",
                "turn_id": "turn-cap",
                "phase": "decompose",
                "role": "captain",
            },
            state_revision=1,
        ),
        RunEvent(
            event_seq=3,
            run_id="run-live",
            stage="align",
            event_type="deliberation.agent_completed",
            actor="align:captain",
            payload={
                "stage": "align_deliberation",
                "turn_id": "turn-cap",
                "phase": "decompose",
                "role": "captain",
                "status": "completed",
            },
            state_revision=1,
        ),
        RunEvent(
            event_seq=4,
            run_id="run-live",
            stage="align",
            event_type="deliberation.agent_started",
            actor="align:researcher",
            payload={
                "stage": "align_deliberation",
                "turn_id": "turn-res",
                "phase": "investigate",
                "role": "researcher",
            },
            state_revision=1,
        ),
        RunEvent(
            event_seq=5,
            run_id="run-live",
            stage="align",
            event_type="deliberation.agent_completed",
            actor="align:researcher",
            payload={
                "stage": "align_deliberation",
                "turn_id": "turn-res",
                "phase": "investigate",
                "role": "researcher",
                "status": "completed",
            },
            state_revision=1,
        ),
        RunEvent(
            event_seq=6,
            run_id="run-live",
            stage="align",
            event_type="deliberation.agent_started",
            actor="align:logician",
            payload={
                "stage": "align_deliberation",
                "turn_id": "turn-log",
                "phase": "investigate",
                "role": "logician",
            },
            state_revision=1,
        ),
    ]

    snapshot = project_four_agent_progress(run_id="run-live", events=events, persisted=None)
    assert snapshot is not None
    assert snapshot.run_id == "run-live"
    assert snapshot.active_phase == "investigate"
    assert snapshot.round_index == 0
    assert snapshot.roles_completed == ["captain", "researcher"]
    assert snapshot.roles_running == ["logician"]
    assert snapshot.pending_decision_count == 0
    assert snapshot.resolved_conflict_count == 0
    assert snapshot.ariadne_deep_link == "/runs/run-live?tab=spec&panel=four_agent"


def test_project_four_agent_progress_from_persisted_state() -> None:
    persisted = _sample_four_agent_deliberation()
    snapshot = project_four_agent_progress(run_id="run-persisted", events=[], persisted=persisted)
    assert snapshot is not None
    assert snapshot.active_phase == "ready"
    assert snapshot.round_index == 1
    assert snapshot.roles_completed == ["captain", "researcher", "logician", "contrarian"]
    assert snapshot.roles_running == []
    # HD-1 is unresolved, HD-2 has chosen_option_id="opt-10s"
    assert snapshot.pending_decision_count == 1
    assert snapshot.resolved_conflict_count == 2
    assert snapshot.ariadne_deep_link == "/runs/run-persisted?tab=spec&panel=four_agent"


def test_project_four_agent_progress_returns_none_for_non_four_agent_run() -> None:
    non_four_agent_events = [
        RunEvent(
            event_seq=1,
            run_id="run-regular",
            stage="graph",
            event_type="graph.node_started",
            actor="supervisor",
            payload={"node": "align"},
            state_revision=1,
        ),
        RunEvent(
            event_seq=2,
            run_id="run-regular",
            stage="design_deliberation",
            event_type="deliberation.round_started",
            actor="design",
            payload={"stage": "design_deliberation", "round_index": 0},
            state_revision=2,
        ),
    ]
    assert (
        project_four_agent_progress(
            run_id="run-regular",
            events=non_four_agent_events,
            persisted=None,
        )
        is None
    )


def _seed_global_store_parents(store: GlobalStore, tmp_path: Path) -> tuple[str, str, str]:
    project = ProjectRecord(
        project_id="proj-1",
        slug="webhook-relay",
        name="Webhook Relay",
        root_path=str(tmp_path),
        state_dir=str(tmp_path / ".olympus"),
        context_path=str(tmp_path / "context.md"),
    )
    store.create_project(project)
    thread = store.get_or_create_zeus_thread(thread_id="zth-1", title="Zeus Main")
    delegation = DelegationRecord(
        delegation_id="del-1",
        zeus_thread_id=thread.thread_id,
        project_id=project.project_id,
        target_hermes_thread_id="hth-1",
        dispatched_run_ids=["run-42"],
        objective="Align webhook relay GoalSpec",
    )
    store.create_delegation(delegation)
    return project.project_id, thread.thread_id, delegation.delegation_id


def test_global_store_escalation_spec_preview_round_trip(tmp_path: Path) -> None:
    store = GlobalStore(tmp_path / "global.db")
    project_id, thread_id, delegation_id = _seed_global_store_parents(store, tmp_path)

    goal_spec = _sample_goal_spec(version=2)
    preview = build_four_agent_spec_preview(
        run_id="run-42",
        goal_spec=goal_spec,
        deliberation_summary=DeliberationSummary(
            stage="align_deliberation",
            four_agent=_sample_four_agent_deliberation(),
        ),
    )

    packet_with_preview = EscalationPacket(
        escalation_id="esc-preview-1",
        delegation_id=delegation_id,
        zeus_thread_id=thread_id,
        project_id=project_id,
        hermes_thread_id="hth-1",
        run_id="run-42",
        gate="spec",
        artifact_hash=goal_spec.content_hash,
        pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
        category="decision",
        risk_tier="medium",
        question_summary="Review four-agent GoalSpec and decide retention window",
        spec_preview=preview,
    )
    store.create_escalation(packet_with_preview)

    loaded = store.find_escalation("esc-preview-1")
    assert loaded is not None
    assert loaded.spec_preview == preview

    packet_without_preview = EscalationPacket(
        escalation_id="esc-plain-2",
        delegation_id=delegation_id,
        zeus_thread_id=thread_id,
        project_id=project_id,
        question_summary="Clarify CLI flag naming",
        spec_preview=None,
    )
    store.create_escalation(packet_without_preview)
    loaded_plain = store.find_escalation("esc-plain-2")
    assert loaded_plain is not None
    assert loaded_plain.spec_preview is None


def test_global_store_legacy_migration_adds_spec_preview_json(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_global.db"
    # Bootstrap a valid GlobalStore, then recreate `escalations` without `spec_preview_json`
    # to simulate a pre-PR1 SQLite database containing an existing escalation row.
    bootstrap = GlobalStore(db_path)
    project_id, thread_id, delegation_id = _seed_global_store_parents(bootstrap, tmp_path)

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DROP TABLE escalations")
        conn.execute(
            """
            CREATE TABLE escalations (
                escalation_id TEXT PRIMARY KEY,
                delegation_id TEXT NOT NULL,
                zeus_thread_id TEXT NOT NULL,
                project_id TEXT,
                hermes_thread_id TEXT,
                run_id TEXT,
                gate TEXT,
                artifact_hash TEXT NOT NULL DEFAULT '',
                pause_kind TEXT NOT NULL DEFAULT 'clarify',
                category TEXT NOT NULL DEFAULT 'clarification',
                risk_tier TEXT NOT NULL DEFAULT 'medium',
                scope TEXT NOT NULL DEFAULT 'zeus_internal',
                status TEXT NOT NULL DEFAULT 'open',
                round_index INTEGER NOT NULL DEFAULT 0,
                question_summary TEXT NOT NULL,
                raw_error TEXT NOT NULL DEFAULT '',
                recommended_option_id TEXT,
                options_json TEXT NOT NULL DEFAULT '[]',
                hermes_evidence_json TEXT NOT NULL DEFAULT '[]',
                known_limitations_json TEXT NOT NULL DEFAULT '[]',
                residual_risk TEXT NOT NULL DEFAULT '',
                ruling_request_id TEXT,
                resolution_source TEXT,
                grounding_refs_json TEXT NOT NULL DEFAULT '[]',
                ruling_payload_json TEXT NOT NULL DEFAULT '{}',
                profile_rule_suggestion TEXT,
                ack_at TEXT,
                stale_after_seconds INTEGER NOT NULL DEFAULT 14400,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                applied_at TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO escalations (
                escalation_id, delegation_id, zeus_thread_id, project_id,
                question_summary, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "esc-legacy-row",
                delegation_id,
                thread_id,
                project_id,
                "Legacy open escalation",
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    # Re-opening GlobalStore must idempotently migrate `spec_preview_json`.
    migrated = GlobalStore(db_path)
    conn = sqlite3.connect(db_path)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(escalations)").fetchall()}
    finally:
        conn.close()
    assert "spec_preview_json" in cols

    legacy_loaded = migrated.find_escalation("esc-legacy-row")
    assert legacy_loaded is not None
    assert legacy_loaded.spec_preview is None

    # Idempotent second init and writing a new escalation with spec_preview.
    migrated_again = GlobalStore(db_path)
    preview = build_four_agent_spec_preview(run_id="run-migrated", goal_spec=_sample_goal_spec())
    migrated_again.create_escalation(
        EscalationPacket(
            escalation_id="esc-after-migration",
            delegation_id=delegation_id,
            zeus_thread_id=thread_id,
            project_id=project_id,
            run_id="run-migrated",
            pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
            question_summary="Post-migration preview escalation",
            spec_preview=preview,
        )
    )
    loaded_new = migrated_again.find_escalation("esc-after-migration")
    assert loaded_new is not None
    assert loaded_new.spec_preview == preview


def test_classify_four_agent_spec_ruling_defaults_and_overrides() -> None:
    category, risk = classify_escalation_risk_and_category(
        pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
        gate="spec",
        question_summary="Select retention window for webhook delivery logs",
    )
    assert (category, risk) == ("decision", "medium")

    category_hi, risk_hi = classify_escalation_risk_and_category(
        pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
        gate="spec",
        question_summary="Confirm billing webhook retry behavior",
    )
    assert (category_hi, risk_hi) == ("decision", "high")

    category_em, risk_em = classify_escalation_risk_and_category(
        pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
        gate="spec",
        question_summary="Need api key rotation before approving spec",
    )
    assert (category_em, risk_em) == ("emergency", "high")


def test_escalation_ruling_fork_rulings_and_post_approve_action() -> None:
    default_ruling = EscalationRuling(
        escalation_id="esc-1",
        action="auto_resolve",
    )
    assert default_ruling.fork_rulings == {}
    assert default_ruling.post_approve_action is None

    ruling = EscalationRuling(
        escalation_id="esc-2",
        action="auto_resolve",
        approve_gate=True,
        fork_rulings={"HD-1": "opt-30d"},
        post_approve_action="handoff_hermes",
    )
    assert ruling.fork_rulings == {"HD-1": "opt-30d"}
    assert ruling.post_approve_action == "handoff_hermes"

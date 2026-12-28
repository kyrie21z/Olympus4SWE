"""Pure deterministic bridges between Stage 1 four-agent GoalSpec and Hermes AcceptanceSpec."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal

from olympus.core.contracts import (
    AmbiguityItem,
    DeliberationSummary,
    FourAgentDeliberation,
    FourAgentRound,
    GoalSpec,
    HumanDecisionFork,
    ResolvedConflict,
    RunEvent,
    SpecStatus,
)
from olympus.core.fingerprint import content_hash
from olympus.core.global_contracts import (
    FourAgentAcceptanceItemPreview,
    FourAgentForkOptionPreview,
    FourAgentForkPreview,
    FourAgentProgressSnapshot,
    FourAgentSpecPreview,
)
from olympus.core.verification_contracts import (
    AcceptanceCriterion,
    AcceptanceSpec,
    VerificationRiskTier,
    infer_verification_risk_tier,
    select_pilot_checklist,
)

_VALID_PHASES: frozenset[str] = frozenset({"decompose", "investigate", "debate", "synthesize"})
_VALID_ROLES: frozenset[str] = frozenset({"captain", "researcher", "logician", "contrarian"})
_RC_NUM_RE = re.compile(r"^(?:RC|CF)-(\d+)$", re.IGNORECASE)
_NEXT_PHASE_MAP: dict[str, Literal["decompose", "investigate", "debate", "synthesize"]] = {
    "decompose": "investigate",
    "investigate": "debate",
    "debate": "synthesize",
    "synthesize": "synthesize",
}


def is_decision_fork_resolved(fork: HumanDecisionFork) -> bool:
    """Return True when a human decision fork has either an option_id or non-empty answer."""
    return bool((fork.chosen_answer or "").strip()) or bool((fork.chosen_option_id or "").strip())


def resolve_decision_fork_answer(fork: HumanDecisionFork) -> str | None:
    """Derive canonical answer text so ledgers never drift on option-only rulings."""
    explicit = (fork.chosen_answer or "").strip()
    if explicit:
        return explicit
    chosen_oid = (fork.chosen_option_id or "").strip()
    if not chosen_oid:
        return None
    for opt in fork.options:
        if opt.option_id.strip() == chosen_oid and opt.label.strip():
            return opt.label.strip()
    return chosen_oid


def project_open_ambiguities_from_decisions(
    decisions: Sequence[HumanDecisionFork],
    *,
    existing_ambiguities: Sequence[AmbiguityItem] = (),
    preserve_unanswered_non_hd: bool = False,
) -> list[AmbiguityItem]:
    """Derive GoalSpec.open_ambiguities strictly from reconciled pending_decisions.

    Eliminates dual-ledger drift between ``FourAgentRound.pending_decisions`` and
    ``GoalSpec.open_ambiguities``:
    - Any historical ``HD-*`` items in ``existing_ambiguities`` are discarded and replaced
      solely by the deterministic projection of ``decisions``.
    - Non-``HD-*`` upstream align items are preserved when answered (or also when unanswered
      if ``preserve_unanswered_non_hd=True``).
    """
    preserved_non_hd: list[AmbiguityItem] = []
    seen_ids: set[str] = set()
    for item in existing_ambiguities:
        uid = item.id.strip().upper()
        if not uid or uid.startswith("HD-") or uid in seen_ids:
            continue
        if (item.answer or "").strip() or preserve_unanswered_non_hd:
            preserved_non_hd.append(item)
            seen_ids.add(uid)

    projected: list[AmbiguityItem] = []
    for fork in decisions:
        uid = fork.decision_id.strip().upper()
        if uid in seen_ids:
            continue
        seen_ids.add(uid)
        rec = next(
            (opt.label for opt in fork.options if opt.recommended),
            fork.options[0].label if fork.options else None,
        )
        projected.append(
            AmbiguityItem(
                id=fork.decision_id,
                question=fork.topic,
                impact=fork.why_human_must_decide or "影响首版产品边界与验收口径",
                options=[opt.label for opt in fork.options],
                default_assumption=rec,
                blocking=fork.blocking,
                answer=resolve_decision_fork_answer(fork),
            )
        )
    return [*preserved_non_hd, *projected]


def apply_accept_risk_to_four_agent(
    *,
    goal_spec: GoalSpec,
    deliberation_summary: DeliberationSummary,
    reason: str,
    approver: str = "human",
) -> tuple[GoalSpec, DeliberationSummary]:
    """Atomically reconcile pending_decisions and GoalSpec.open_ambiguities on accept_risk.

    Marks every unresolved decision fork in the latest round as accepted with risk, appends
    audited ``ResolvedConflict`` entries, and re-projects ``GoalSpec.open_ambiguities`` from
    that single source of truth so both ledgers have zero remaining blockers.
    """
    clean_reason = reason.strip() or "人工带风险放行（accept_risk）"
    clean_approver = approver.strip() or "human"
    risk_answer = f"[accept_risk:{clean_approver}] {clean_reason}"

    session = deliberation_summary.four_agent
    if session is None or not session.rounds:
        updated_ambs = [
            (
                amb.model_copy(update={"answer": risk_answer})
                if amb.blocking and not (amb.answer or "").strip()
                else amb
            )
            for amb in goal_spec.open_ambiguities
        ]
        return goal_spec.model_copy(update={"open_ambiguities": updated_ambs}), deliberation_summary

    latest_idx = max(range(len(session.rounds)), key=lambda i: session.rounds[i].round_index)
    latest = session.rounds[latest_idx]

    used_rc_ids: set[str] = {
        cf.conflict_id.strip().upper()
        for rnd in session.rounds
        for cf in rnd.resolved_conflicts
    }
    next_rc_num = 1
    for cid in used_rc_ids:
        if m := _RC_NUM_RE.match(cid):
            next_rc_num = max(next_rc_num, int(m.group(1)) + 1)

    updated_decisions: list[HumanDecisionFork] = []
    added_conflicts: list[ResolvedConflict] = []
    for fork in latest.pending_decisions:
        if is_decision_fork_resolved(fork):
            updated_decisions.append(fork)
            continue
        updated_decisions.append(
            fork.model_copy(
                update={
                    "chosen_option_id": "accept_risk",
                    "chosen_answer": risk_answer,
                }
            )
        )
        while f"RC-{next_rc_num}" in used_rc_ids:
            next_rc_num += 1
        rc_id = f"RC-{next_rc_num}"
        used_rc_ids.add(rc_id)
        next_rc_num += 1
        added_conflicts.append(
            ResolvedConflict(
                conflict_id=rc_id,
                topic=fork.topic,
                parties=list(fork.parties),
                resolution=risk_answer,
                rationale=f"人工带风险放行（accept_risk，原分歧 {fork.decision_id}）",
                overridden_by_human=True,
            )
        )

    reconciled_non_hd = [
        (
            amb.model_copy(update={"answer": risk_answer})
            if (
                amb.blocking
                and not (amb.answer or "").strip()
                and not amb.id.upper().startswith("HD-")
            )
            else amb
        )
        for amb in goal_spec.open_ambiguities
    ]
    projected_ambiguities = project_open_ambiguities_from_decisions(
        updated_decisions,
        existing_ambiguities=reconciled_non_hd,
        preserve_unanswered_non_hd=True,
    )
    updated_round = latest.model_copy(
        update={
            "pending_decisions": updated_decisions,
            "resolved_conflicts": [*latest.resolved_conflicts, *added_conflicts],
        }
    )
    updated_rounds = list(session.rounds)
    updated_rounds[latest_idx] = updated_round
    updated_session = session.model_copy(update={"rounds": updated_rounds})
    updated_summary = deliberation_summary.model_copy(update={"four_agent": updated_session})
    updated_spec = goal_spec.model_copy(update={"open_ambiguities": projected_ambiguities})
    return updated_spec, updated_summary


def _ariadne_four_agent_deep_link(run_id: str) -> str:
    return f"/runs/{run_id}?tab=spec&panel=four_agent"


def _latest_four_agent_round(
    deliberation_summary: DeliberationSummary | None,
) -> FourAgentRound | None:
    if (
        deliberation_summary is None
        or deliberation_summary.four_agent is None
        or not deliberation_summary.four_agent.rounds
    ):
        return None
    rounds = deliberation_summary.four_agent.rounds
    latest = rounds[0]
    for candidate in rounds[1:]:
        if candidate.round_index >= latest.round_index:
            latest = candidate
    return latest


def _goal_spec_hash(goal_spec: GoalSpec) -> str:
    if goal_spec.content_hash:
        return goal_spec.content_hash
    return content_hash(goal_spec._hash_payload())


def _is_stage1_deliberation_event(ev: RunEvent) -> bool:
    return ev.stage == "align_deliberation" or ev.payload.get("stage") == "align_deliberation"


def _unique_non_empty(items: Sequence[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in items:
        cleaned = raw.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def build_handoff_idempotency_key(*, run_id: str, goal_spec_hash: str) -> str:
    """Return the deterministic canonical idempotency key for a GoalSpec -> Hermes handoff."""
    cleaned_run_id = run_id.strip()
    cleaned_hash = goal_spec_hash.strip()
    if not cleaned_run_id:
        raise ValueError("run_id must be a non-empty string")
    if not cleaned_hash:
        raise ValueError("goal_spec_hash must be a non-empty string")
    return f"handoff:{cleaned_run_id}:{cleaned_hash}"


def goal_spec_to_acceptance_spec(
    goal_spec: GoalSpec,
    *,
    project_slug: str,
    deliberation_summary: DeliberationSummary | None = None,
    source_run_id: str | None = None,
    risk_tier: VerificationRiskTier | None = None,
    frozen_by: Literal["user", "hermes_low_risk_auto"] = "user",
) -> AcceptanceSpec:
    """Deterministically convert an approved GoalSpec into a traceable Hermes AcceptanceSpec."""
    seen_ids: set[str] = set()

    def _next_criterion_id(base: str) -> str:
        normalized = base.strip() or "crit"
        if normalized not in seen_ids:
            seen_ids.add(normalized)
            return normalized
        suffix = 2
        while f"{normalized}-{suffix}" in seen_ids:
            suffix += 1
        candidate = f"{normalized}-{suffix}"
        seen_ids.add(candidate)
        return candidate

    criteria: list[AcceptanceCriterion] = []
    requirements = list(goal_spec.requirements or ())

    for idx, req in enumerate(requirements, start=1):
        req_id = (req.id or f"REQ-{idx}").strip() or f"REQ-{idx}"
        req_desc = (req.description or "").strip()
        actor_prefix = f"[{req.actor.strip()}] " if req.actor and req.actor.strip() else ""
        title = f"{req_id}: {actor_prefix}{req_desc}" if req_desc else req_id
        ac_lines = [line.strip() for line in req.acceptance_criteria if line and line.strip()]
        if req_desc and ac_lines:
            description = (
                f"{req_desc}\nAcceptance criteria:\n"
                + "\n".join(f"- {line}" for line in ac_lines)
            )
        elif ac_lines:
            description = "Acceptance criteria:\n" + "\n".join(f"- {line}" for line in ac_lines)
        else:
            description = req_desc or req_id

        criteria.append(
            AcceptanceCriterion(
                criterion_id=_next_criterion_id(f"req-{req_id}"),
                title=title,
                description=description,
                category="custom",
                must_verify=True,
            )
        )

    if not requirements:
        goal_text = (goal_spec.goal or "").strip() or "Deliver approved GoalSpec"
        criteria.append(
            AcceptanceCriterion(
                criterion_id=_next_criterion_id("goal-fallback"),
                title=f"Goal: {goal_text}",
                description=goal_text,
                category="custom",
                must_verify=True,
            )
        )

    for idx, surface in enumerate(_unique_non_empty(goal_spec.observable_surfaces), start=1):
        criteria.append(
            AcceptanceCriterion(
                criterion_id=_next_criterion_id(f"surface-{idx}"),
                title=f"Observable surface: {surface}",
                description=(
                    f"Verify observable surface is reachable and matches specification: {surface}"
                ),
                category="custom",
                must_verify=True,
            )
        )

    for idx, seam in enumerate(_unique_non_empty(goal_spec.test_seams), start=1):
        criteria.append(
            AcceptanceCriterion(
                criterion_id=_next_criterion_id(f"seam-{idx}"),
                title=f"Test seam: {seam}",
                description=f"Exercise public verification seam end-to-end: {seam}",
                category="custom",
                must_verify=True,
            )
        )

    latest_round = _latest_four_agent_round(deliberation_summary)
    text_parts: list[str] = [goal_spec.goal.strip()]
    for req in requirements:
        if req.description:
            text_parts.append(req.description.strip())
        text_parts.extend(c.strip() for c in req.acceptance_criteria if c and c.strip())
    text_parts.extend(_unique_non_empty(goal_spec.constraints))
    text_parts.extend(_unique_non_empty(goal_spec.observable_surfaces))
    text_parts.extend(_unique_non_empty(goal_spec.test_seams))
    if latest_round is not None and latest_round.executive_summary.strip():
        text_parts.append(latest_round.executive_summary.strip())
    risk_text = "\n".join(part for part in text_parts if part)

    if risk_tier is not None:
        resolved_tier: VerificationRiskTier = risk_tier
    else:
        inferred = infer_verification_risk_tier(risk_text)
        if inferred == "light" and len(requirements) >= 2:
            inferred = "standard"
        resolved_tier = inferred

    pilot_items = select_pilot_checklist(risk_text, risk_tier=resolved_tier)
    pilot_checklist_ids = list(dict.fromkeys(item.item_id for item in pilot_items))

    task_summary = goal_spec.goal.strip() or f"GoalSpec {goal_spec.spec_id}"
    return AcceptanceSpec(
        project_slug=project_slug,
        task_summary=task_summary,
        risk_tier=resolved_tier,
        criteria=criteria,
        pilot_checklist_ids=pilot_checklist_ids,
        frozen_by=frozen_by,
        source_goal_spec_hash=_goal_spec_hash(goal_spec),
        source_run_id=source_run_id,
    )


def build_four_agent_spec_preview(
    *,
    run_id: str,
    goal_spec: GoalSpec,
    deliberation_summary: DeliberationSummary | None = None,
    can_handoff_to_hermes: bool = True,
    handoff_blocked_reason: str = "",
) -> FourAgentSpecPreview:
    """Build a compact read-only FourAgentSpecPreview for Zeus/User escalation rulings."""
    latest_round = _latest_four_agent_round(deliberation_summary)

    acceptance_items = [
        FourAgentAcceptanceItemPreview(
            id=req.id,
            title=req.description,
            criteria=list(req.acceptance_criteria),
            actor=req.actor or "",
        )
        for req in (goal_spec.requirements or ())
    ]

    resolved_conflict_summaries: list[str] = []
    decision_forks: list[FourAgentForkPreview] = []
    round_index = 0
    spec_version = goal_spec.version
    executive_summary = ""

    if latest_round is not None:
        round_index = latest_round.round_index
        spec_version = max(goal_spec.version, latest_round.spec_version)
        executive_summary = latest_round.executive_summary
        for conflict in latest_round.resolved_conflicts:
            topic = conflict.topic.strip()
            resolution = conflict.resolution.strip()
            summary = f"{topic}: {resolution}" if topic and resolution else (topic or resolution)
            if summary:
                resolved_conflict_summaries.append(summary)
        for fork in latest_round.pending_decisions:
            if is_decision_fork_resolved(fork):
                continue
            decision_forks.append(
                FourAgentForkPreview(
                    decision_id=fork.decision_id,
                    topic=fork.topic,
                    why_human_must_decide=fork.why_human_must_decide,
                    blocking=fork.blocking,
                    options=[
                        FourAgentForkOptionPreview(
                            option_id=opt.option_id,
                            label=opt.label,
                            summary=opt.summary,
                            tradeoff="",
                            is_recommended=opt.recommended,
                        )
                        for opt in fork.options
                    ],
                    chosen_option_id=fork.chosen_option_id,
                    chosen_answer=fork.chosen_answer,
                )
            )

    if goal_spec.status == SpecStatus.CONFIRMED:
        decision_forks = []
        unresolved_blockers = []
    elif latest_round is not None:
        reconciled_ambiguities = project_open_ambiguities_from_decisions(
            latest_round.pending_decisions,
            existing_ambiguities=goal_spec.open_ambiguities,
            preserve_unanswered_non_hd=True,
        )
        unresolved_blockers = goal_spec.model_copy(
            update={"open_ambiguities": reconciled_ambiguities}
        ).unresolved_blocker_items()
    else:
        unresolved_blockers = goal_spec.unresolved_blocker_items()

    return FourAgentSpecPreview(
        run_id=run_id,
        round_index=round_index,
        spec_version=spec_version,
        goal_spec_hash=_goal_spec_hash(goal_spec),
        goal_summary=goal_spec.goal,
        executive_summary=executive_summary,
        acceptance_items=acceptance_items,
        out_of_scope=list(goal_spec.out_of_scope),
        observable_surfaces=list(goal_spec.observable_surfaces),
        resolved_conflict_count=len(resolved_conflict_summaries),
        resolved_conflict_summaries=resolved_conflict_summaries,
        decision_forks=decision_forks,
        unresolved_blockers=unresolved_blockers,
        can_handoff_to_hermes=can_handoff_to_hermes,
        handoff_blocked_reason=handoff_blocked_reason,
        ariadne_deep_link=_ariadne_four_agent_deep_link(run_id),
    )


def project_four_agent_progress(
    *,
    run_id: str,
    events: Sequence[RunEvent],
    persisted: FourAgentDeliberation | None = None,
) -> FourAgentProgressSnapshot | None:
    """Project a compact read-only FourAgentProgressSnapshot from live events and/or persistence."""
    sorted_events = sorted(events, key=lambda ev: ev.event_seq)

    s1_agent_events = [
        ev
        for ev in sorted_events
        if _is_stage1_deliberation_event(ev)
        and ev.event_type in ("deliberation.agent_started", "deliberation.agent_completed")
    ]
    round_started_events = [
        ev
        for ev in sorted_events
        if _is_stage1_deliberation_event(ev)
        and ev.event_type == "deliberation.round_started"
        and ev.payload.get("mode") == "four_agent"
    ]
    round_completed_events = [
        ev
        for ev in sorted_events
        if _is_stage1_deliberation_event(ev)
        and ev.event_type == "deliberation.round_completed"
        and ev.payload.get("mode") == "four_agent"
    ]
    round_failed_events = [
        ev
        for ev in sorted_events
        if _is_stage1_deliberation_event(ev)
        and ev.event_type == "deliberation.round_failed"
        and ev.payload.get("mode") == "four_agent"
    ]

    if (
        persisted is None
        and not s1_agent_events
        and not round_started_events
        and not round_completed_events
        and not round_failed_events
    ):
        return None

    last_started_ev = round_started_events[-1] if round_started_events else None
    last_completed_ev = round_completed_events[-1] if round_completed_events else None
    last_started_seq = last_started_ev.event_seq if last_started_ev is not None else 0
    last_completed_seq = last_completed_ev.event_seq if last_completed_ev is not None else 0
    last_failed_seq = round_failed_events[-1].event_seq if round_failed_events else 0
    last_terminal_seq = max(last_completed_seq, last_failed_seq)
    last_risk_accepted_seq = max(
        (ev.event_seq for ev in events if ev.event_type == "spec.risk_accepted"),
        default=0,
    )
    risk_accepted_after_round = (
        last_risk_accepted_seq > 0
        and last_risk_accepted_seq >= max(last_started_seq, last_terminal_seq)
    )
    round_in_flight = last_started_seq > last_terminal_seq
    legacy_running = last_started_seq == 0 and last_terminal_seq == 0

    turns_by_id: dict[str, dict[str, Any]] = {}
    turn_order: list[str] = []
    if persisted is not None and not round_in_flight:
        for item in persisted.agent_runs:
            turns_by_id[item.turn_id] = {
                "turn_id": item.turn_id,
                "phase": item.phase,
                "role": item.role,
                "status": item.status,
                "seq": 0,
            }
            turn_order.append(item.turn_id)

    relevant_agent_events = (
        [ev for ev in s1_agent_events if ev.event_seq > last_started_seq]
        if round_in_flight and last_started_seq > 0
        else s1_agent_events
    )
    for ev in relevant_agent_events:
        payload = ev.payload
        tid = str(payload.get("turn_id") or "")
        phase = str(payload.get("phase") or "decompose")
        role = str(payload.get("role") or "captain")
        if not tid or phase not in _VALID_PHASES or role not in _VALID_ROLES:
            continue
        if tid not in turns_by_id:
            turn_order.append(tid)
            turns_by_id[tid] = {
                "turn_id": tid,
                "phase": phase,
                "role": role,
                "status": "running",
                "seq": ev.event_seq,
            }
        if ev.event_type == "deliberation.agent_completed":
            turns_by_id[tid]["status"] = str(payload.get("status") or "completed")
            turns_by_id[tid]["seq"] = ev.event_seq

    ordered_turns = [turns_by_id[tid] for tid in turn_order if tid in turns_by_id]
    if not round_in_flight and last_failed_seq >= last_started_seq and last_failed_seq > 0:
        for turn in ordered_turns:
            if turn["status"] == "running":
                turn["status"] = "failed"

    running_turns = (
        [turn for turn in ordered_turns if turn["status"] == "running"]
        if (round_in_flight or legacy_running)
        else []
    )

    active_phase: Literal["decompose", "investigate", "debate", "synthesize", "ready"]
    if running_turns:
        raw_phase = str(running_turns[-1]["phase"])
        active_phase = raw_phase if raw_phase in _VALID_PHASES else "decompose"  # type: ignore[assignment]
    elif round_in_flight:
        if ordered_turns:
            active_phase = _NEXT_PHASE_MAP.get(str(ordered_turns[-1]["phase"]), "decompose")
        else:
            active_phase = "decompose"
    elif persisted is not None and last_terminal_seq == 0:
        active_phase = persisted.active_phase
    else:
        active_phase = "ready"

    roles_running: list[str] = []
    for turn in running_turns:
        role = str(turn["role"])
        if role not in roles_running:
            roles_running.append(role)

    roles_completed: list[str] = []
    for turn in ordered_turns:
        role = str(turn["role"])
        if (
            turn["status"] == "completed"
            and role not in roles_running
            and role not in roles_completed
        ):
            roles_completed.append(role)

    latest_round: FourAgentRound | None = None
    if persisted is not None and persisted.rounds:
        latest_round = persisted.rounds[0]
        for candidate in persisted.rounds[1:]:
            if candidate.round_index >= latest_round.round_index:
                latest_round = candidate

    if (
        not roles_completed
        and not roles_running
        and latest_round is not None
        and not round_in_flight
    ):
        roles_completed.append("captain")
        for report in latest_round.reports:
            if report.role not in roles_completed:
                roles_completed.append(report.role)

    if (
        round_in_flight
        and last_started_ev is not None
        and last_started_ev.payload.get("round_index") is not None
    ):
        round_index = int(last_started_ev.payload["round_index"])
    elif last_completed_ev is not None and last_completed_ev.payload.get("round_index") is not None:
        ev_round = int(last_completed_ev.payload["round_index"])
        round_index = (
            max(ev_round, latest_round.round_index) if latest_round is not None else ev_round
        )
    elif latest_round is not None:
        round_index = latest_round.round_index
    elif last_started_ev is not None and last_started_ev.payload.get("round_index") is not None:
        round_index = int(last_started_ev.payload["round_index"])
    else:
        round_index = 0

    if latest_round is not None:
        pending_decision_count = (
            0
            if risk_accepted_after_round
            else sum(
                1
                for fork in latest_round.pending_decisions
                if not is_decision_fork_resolved(fork)
            )
        )
        resolved_conflict_count = len(latest_round.resolved_conflicts)
    else:
        pending_decision_count = 0
        resolved_conflict_count = 0
        if last_completed_ev is not None:
            raw_pending = last_completed_ev.payload.get("pending_decision_count")
            if (
                not risk_accepted_after_round
                and isinstance(raw_pending, int)
                and not isinstance(raw_pending, bool)
                and raw_pending >= 0
            ):
                pending_decision_count = raw_pending
            raw_resolved = last_completed_ev.payload.get("resolved_conflict_count")
            if (
                isinstance(raw_resolved, int)
                and not isinstance(raw_resolved, bool)
                and raw_resolved >= 0
            ):
                resolved_conflict_count = raw_resolved

    return FourAgentProgressSnapshot(
        run_id=run_id,
        active_phase=active_phase,
        round_index=max(0, round_index),
        roles_completed=roles_completed,
        roles_running=roles_running,
        pending_decision_count=pending_decision_count,
        resolved_conflict_count=resolved_conflict_count,
        ariadne_deep_link=_ariadne_four_agent_deep_link(run_id),
    )

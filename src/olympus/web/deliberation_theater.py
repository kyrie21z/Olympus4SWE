"""Deterministic read-only projection for the Orca-style Deliberation Theater.

Assembles a strict FIFO utterance timeline and directed cross-critique edges
from ``deliberation.*`` event streams, sorted by real completion timestamps,
with automatic historical backfill from persisted ``FourAgentDeliberation``
artifacts for runs that predate enriched event payloads.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from olympus.core.contracts import (
    AgentTurnMetric,
    FourAgentDeliberation,
    FourAgentPhase,
    FourAgentRole,
    FourAgentRound,
    PeerDebateMessage,
    ResolvedConflict,
    RunEvent,
)

TheaterAgentRole = FourAgentRole
TheaterTargetRole = Literal["captain", "researcher", "logician", "contrarian", "all"]
TheaterPhase = Literal[
    "idle",
    "assigning",
    "investigating",
    "cross_critiquing",
    "synthesizing",
    "completed",
    "failed",
]
TheaterAgentStatus = Literal["idle", "thinking", "ready", "speaking", "done", "failed"]
TheaterCritiqueSeverity = Literal["high", "medium", "low", "info"]

_ROLE_ORDER: tuple[TheaterAgentRole, ...] = (
    "captain",
    "researcher",
    "logician",
    "contrarian",
)
_ROLE_RANK: dict[str, int] = {role: idx for idx, role in enumerate(_ROLE_ORDER)}
_PHASE_RANK: dict[str, int] = {
    "decompose": 0,
    "investigate": 1,
    "debate": 2,
    "synthesize": 3,
}
_THEATER_ROLE_LABELS: dict[TheaterAgentRole, str] = {
    "captain": "总控队长",
    "researcher": "事实调研",
    "logician": "逻辑推演",
    "contrarian": "反共识审视",
}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class _TheaterStrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TheaterAgentMandate(_TheaterStrictModel):
    role: TheaterAgentRole
    label: str
    mission: str
    focus_questions: list[str] = Field(default_factory=list)


class TheaterCaptainAssignment(_TheaterStrictModel):
    round_index: int
    problem_framing: str
    key_tensions: list[str] = Field(default_factory=list)
    mandates: list[TheaterAgentMandate] = Field(default_factory=list)
    assigned_at: str | None = None


class TheaterCritiqueEdge(_TheaterStrictModel):
    edge_id: str
    round_index: int
    from_agent: TheaterAgentRole
    to_agent: TheaterTargetRole
    topic: str
    summary: str
    severity: TheaterCritiqueSeverity = "medium"
    stance: str | None = None
    suggested_resolution: str | None = None
    completed_at: str | None = None
    event_seq: int | None = None
    resolved: bool = False
    resolution_summary: str | None = None


class TheaterUtterance(_TheaterStrictModel):
    utterance_id: str
    round_index: int
    phase: FourAgentPhase
    agent_role: TheaterAgentRole
    agent_label: str
    speech_summary: str
    key_points: list[str] = Field(default_factory=list)
    critiques: list[TheaterCritiqueEdge] = Field(default_factory=list)
    completed_at: str | None = None
    duration_ms: int | None = None
    event_seq: int | None = None
    order_index: int
    status: Literal["completed", "failed"] = "completed"


class TheaterAgentSeat(_TheaterStrictModel):
    role: TheaterAgentRole
    label: str
    status: TheaterAgentStatus
    current_phase: FourAgentPhase | None = None
    started_at: str | None = None
    completed_at: str | None = None
    duration_ms: int | None = None
    utterance_count: int = 0


class DeliberationTheaterProjection(_TheaterStrictModel):
    run_id: str
    round_index: int
    total_rounds: int
    phase: TheaterPhase
    is_live: bool
    is_completed: bool
    source: Literal["events", "artifact_backfill", "merged"]
    captain_assignment: TheaterCaptainAssignment | None = None
    seats: list[TheaterAgentSeat] = Field(default_factory=list)
    utterances: list[TheaterUtterance] = Field(default_factory=list)
    cross_critique_edges: list[TheaterCritiqueEdge] = Field(default_factory=list)
    resolved_conflict_count: int = 0
    pending_decision_count: int = 0
    executive_summary: str | None = None


def _clean_text(value: Any, max_chars: int = 240) -> str:
    text = " ".join(str(value or "").split()).strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def _clean_points(items: Sequence[Any], limit: int = 3, max_chars: int = 120) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = _clean_text(raw, max_chars=max_chars)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _as_role(value: Any) -> TheaterAgentRole | None:
    if isinstance(value, str) and value in _ROLE_RANK:
        return value  # type: ignore[return-value]
    return None


def _as_target_role(value: Any) -> TheaterTargetRole:
    if isinstance(value, str) and (value in _ROLE_RANK or value == "all"):
        return value  # type: ignore[return-value]
    return "all"


def _as_phase(value: Any) -> FourAgentPhase | None:
    if isinstance(value, str) and value in _PHASE_RANK:
        return value  # type: ignore[return-value]
    return None


def _stance_to_severity(stance: Any) -> TheaterCritiqueSeverity:
    s = str(stance or "").strip().lower()
    if s == "challenge":
        return "high"
    if s == "verify":
        return "medium"
    if s == "refine":
        return "low"
    if s == "agree":
        return "info"
    return "medium"


def _normalize_severity(raw: Any, stance: Any = None) -> TheaterCritiqueSeverity:
    s = str(raw or "").strip().lower()
    if s in ("high", "medium", "low", "info"):
        return s  # type: ignore[return-value]
    return _stance_to_severity(stance)


def _is_stage1_deliberation_event(ev: RunEvent) -> bool:
    if not ev.event_type.startswith("deliberation."):
        return False
    stage_name = ev.payload.get("stage")
    if stage_name is not None:
        return str(stage_name) == "align_deliberation"
    return ev.stage == "align"


def _extract_critiques_from_payload(
    payload: Mapping[str, Any],
    *,
    round_index: int,
    default_from: TheaterAgentRole,
    completed_at: str | None,
    event_seq: int | None,
    prefix: str,
) -> list[TheaterCritiqueEdge]:
    edges: list[TheaterCritiqueEdge] = []
    raw_critiques = payload.get("critiques")
    if isinstance(raw_critiques, list) and raw_critiques:
        for idx, item in enumerate(raw_critiques):
            if not isinstance(item, Mapping):
                continue
            from_agent = _as_role(item.get("from_agent") or item.get("from_role")) or default_from
            to_agent = _as_target_role(item.get("to_agent") or item.get("to_role"))
            topic = _clean_text(item.get("topic") or item.get("claim") or "同伴交叉意见", 90)
            summary = _clean_text(
                item.get("summary") or item.get("reasoning") or item.get("claim") or topic,
                220,
            )
            stance = str(item.get("stance") or "").strip() or None
            severity = _normalize_severity(item.get("severity"), stance=stance)
            resolution = _clean_text(item.get("suggested_resolution"), 160) or None
            edges.append(
                TheaterCritiqueEdge(
                    edge_id=f"{prefix}-c{idx}",
                    round_index=round_index,
                    from_agent=from_agent,
                    to_agent=to_agent,
                    topic=topic,
                    summary=summary,
                    severity=severity,
                    stance=stance,
                    suggested_resolution=resolution,
                    completed_at=completed_at,
                    event_seq=event_seq,
                )
            )
        return edges

    raw_messages = payload.get("debate_messages")
    if isinstance(raw_messages, list):
        for idx, msg in enumerate(raw_messages):
            if not isinstance(msg, Mapping):
                continue
            from_agent = _as_role(msg.get("from_role")) or default_from
            to_agent = _as_target_role(msg.get("to_role"))
            claim = _clean_text(msg.get("claim"), 90) or "同伴互审意见"
            reasoning = _clean_text(msg.get("reasoning"), 150)
            summary = _clean_text(f"{claim}：{reasoning}" if reasoning else claim, 220)
            stance = str(msg.get("stance") or "").strip() or None
            resolution = _clean_text(msg.get("suggested_resolution"), 160) or None
            edges.append(
                TheaterCritiqueEdge(
                    edge_id=str(msg.get("message_id") or f"{prefix}-m{idx}"),
                    round_index=round_index,
                    from_agent=from_agent,
                    to_agent=to_agent,
                    topic=claim,
                    summary=summary,
                    severity=_stance_to_severity(stance),
                    stance=stance,
                    suggested_resolution=resolution,
                    completed_at=completed_at,
                    event_seq=event_seq,
                )
            )
    return edges


def _extract_speech_and_points_from_payload(
    payload: Mapping[str, Any],
    *,
    phase: FourAgentPhase,
    role: TheaterAgentRole,
) -> tuple[str, list[str]]:
    summary = _clean_text(payload.get("speech_summary"), 240)
    raw_points = payload.get("key_points")
    points = _clean_points(raw_points, limit=3) if isinstance(raw_points, list) else []

    if phase == "decompose":
        plan = payload.get("plan")
        if isinstance(plan, Mapping):
            if not summary:
                summary = _clean_text(plan.get("problem_framing"), 240)
            if not points:
                tensions = plan.get("key_tensions")
                if isinstance(tensions, list) and tensions:
                    points = _clean_points(tensions, limit=3)
                else:
                    mandates = plan.get("mandates")
                    if isinstance(mandates, list):
                        points = _clean_points(
                            [m.get("mission") for m in mandates if isinstance(m, Mapping)],
                            limit=3,
                        )
    elif phase == "investigate":
        report = payload.get("report")
        if isinstance(report, Mapping):
            if not summary:
                headline = _clean_text(report.get("headline"), 180)
                findings = report.get("findings")
                top_title = (
                    _clean_text(findings[0].get("title"), 80)
                    if isinstance(findings, list)
                    and findings
                    and isinstance(findings[0], Mapping)
                    else ""
                )
                summary = (
                    _clean_text(f"{headline}（重点：{top_title}）", 240)
                    if headline and top_title and top_title not in headline
                    else headline or top_title
                )
            if not points:
                candidates: list[Any] = []
                findings = report.get("findings")
                if isinstance(findings, list):
                    candidates.extend(
                        f.get("title") for f in findings if isinstance(f, Mapping)
                    )
                proposed = report.get("proposed_requirements")
                if isinstance(proposed, list):
                    candidates.extend(proposed)
                blind_spots = report.get("blind_spots_flagged")
                if isinstance(blind_spots, list):
                    candidates.extend(blind_spots)
                points = _clean_points(candidates, limit=3)
    elif phase == "debate":
        msgs = payload.get("debate_messages")
        if isinstance(msgs, list) and msgs:
            claims = [
                _clean_text(m.get("claim"), 120)
                for m in msgs
                if isinstance(m, Mapping) and m.get("claim")
            ]
            if not summary and claims:
                summary = _clean_text("；".join(claims[:2]), 240)
            if not points and claims:
                points = _clean_points(claims, limit=3)

    if not summary:
        summary = _clean_text(payload.get("summary"), 240)
    if not summary:
        summary = f"{_THEATER_ROLE_LABELS[role]} 完成本阶段发言。"
    return summary, points


def _extract_assignment_from_plan_dict(
    plan: Mapping[str, Any],
    *,
    round_index: int,
    assigned_at: str | None,
) -> TheaterCaptainAssignment | None:
    framing = _clean_text(plan.get("problem_framing"), 280)
    if not framing:
        return None
    raw_tensions = plan.get("key_tensions")
    tensions = _clean_points(
        raw_tensions if isinstance(raw_tensions, list) else [],
        limit=4,
        max_chars=140,
    )
    mandates: list[TheaterAgentMandate] = []
    raw_mandates = plan.get("mandates")
    if isinstance(raw_mandates, list):
        for item in raw_mandates:
            if not isinstance(item, Mapping):
                continue
            role = _as_role(item.get("role"))
            if role is None:
                continue
            mission = _clean_text(item.get("mission"), 180)
            if not mission:
                continue
            raw_focus = item.get("focus_questions")
            focus = _clean_points(
                raw_focus if isinstance(raw_focus, list) else [],
                limit=3,
                max_chars=120,
            )
            mandates.append(
                TheaterAgentMandate(
                    role=role,
                    label=_THEATER_ROLE_LABELS[role],
                    mission=mission,
                    focus_questions=focus,
                )
            )
    return TheaterCaptainAssignment(
        round_index=round_index,
        problem_framing=framing,
        key_tensions=tensions,
        mandates=mandates,
        assigned_at=assigned_at,
    )


def _match_conflict_resolution(
    edge: TheaterCritiqueEdge,
    conflicts: Sequence[ResolvedConflict],
) -> ResolvedConflict | None:
    edge_topic = edge.topic.casefold()
    for conflict in conflicts:
        c_topic = conflict.topic.casefold()
        if edge_topic and (edge_topic in c_topic or c_topic in edge_topic):
            return conflict
        if (
            edge.from_agent in conflict.parties
            and (edge.to_agent == "all" or edge.to_agent in conflict.parties)
        ):
            return conflict
    return None


def _apply_conflict_resolutions(
    edges: list[TheaterCritiqueEdge],
    conflicts: Sequence[ResolvedConflict],
) -> list[TheaterCritiqueEdge]:
    if not conflicts or not edges:
        return edges
    updated: list[TheaterCritiqueEdge] = []
    for edge in edges:
        matched = _match_conflict_resolution(edge, conflicts)
        if matched is None:
            updated.append(edge)
        else:
            updated.append(
                edge.model_copy(
                    update={
                        "resolved": True,
                        "resolution_summary": _clean_text(matched.resolution, 160),
                    }
                )
            )
    return updated


def _lookup_metric(
    metrics: Sequence[AgentTurnMetric],
    *,
    phase: FourAgentPhase,
    role: TheaterAgentRole,
) -> AgentTurnMetric | None:
    matched = [m for m in metrics if m.phase == phase and m.role == role]
    if not matched:
        return None
    return matched[-1]


def _backfill_round_from_artifact(
    rnd: FourAgentRound,
    metrics: Sequence[AgentTurnMetric],
) -> tuple[
    TheaterCaptainAssignment | None,
    list[TheaterUtterance],
    list[TheaterCritiqueEdge],
]:
    round_index = rnd.round_index
    decompose_metric = _lookup_metric(metrics, phase="decompose", role="captain")
    assignment = _extract_assignment_from_plan_dict(
        rnd.plan.model_dump(mode="json"),
        round_index=round_index,
        assigned_at=decompose_metric.completed_at if decompose_metric else None,
    )

    utterances: list[TheaterUtterance] = []
    all_edges: list[TheaterCritiqueEdge] = []

    if assignment is not None:
        utterances.append(
            TheaterUtterance(
                utterance_id=f"r{round_index}-decompose-captain",
                round_index=round_index,
                phase="decompose",
                agent_role="captain",
                agent_label=_THEATER_ROLE_LABELS["captain"],
                speech_summary=_clean_text(rnd.plan.problem_framing, 240),
                key_points=_clean_points(
                    rnd.plan.key_tensions
                    or [m.mission for m in rnd.plan.mandates],
                    limit=3,
                ),
                critiques=[],
                completed_at=decompose_metric.completed_at if decompose_metric else None,
                duration_ms=decompose_metric.duration_ms if decompose_metric else None,
                event_seq=None,
                order_index=0,
            )
        )

    for report in rnd.reports:
        m = _lookup_metric(metrics, phase="investigate", role=report.role)
        candidates: list[str] = [f.title for f in report.findings]
        candidates.extend(report.proposed_requirements)
        candidates.extend(report.blind_spots_flagged)
        top_finding = report.findings[0].title if report.findings else ""
        summary = _clean_text(
            f"{report.headline}（重点：{top_finding}）"
            if top_finding and top_finding not in report.headline
            else report.headline,
            240,
        )
        utterances.append(
            TheaterUtterance(
                utterance_id=f"r{round_index}-investigate-{report.role}",
                round_index=round_index,
                phase="investigate",
                agent_role=report.role,
                agent_label=_THEATER_ROLE_LABELS[report.role],
                speech_summary=summary,
                key_points=_clean_points(candidates, limit=3),
                critiques=[],
                completed_at=m.completed_at if m else None,
                duration_ms=m.duration_ms if m else None,
                event_seq=None,
                order_index=0,
            )
        )

    debate_by_role: dict[TheaterAgentRole, list[PeerDebateMessage]] = {}
    for msg in rnd.debate_messages:
        debate_by_role.setdefault(msg.from_role, []).append(msg)

    for role, msgs in debate_by_role.items():
        m = _lookup_metric(metrics, phase="debate", role=role)
        edges: list[TheaterCritiqueEdge] = []
        for idx, msg in enumerate(msgs):
            summary_txt = _clean_text(
                f"{msg.claim}：{msg.reasoning}" if msg.reasoning else msg.claim,
                220,
            )
            edges.append(
                TheaterCritiqueEdge(
                    edge_id=msg.message_id or f"r{round_index}-debate-{role}-{idx}",
                    round_index=round_index,
                    from_agent=role,
                    to_agent=msg.to_role,
                    topic=_clean_text(msg.claim, 90),
                    summary=summary_txt,
                    severity=_stance_to_severity(msg.stance),
                    stance=msg.stance,
                    suggested_resolution=_clean_text(msg.suggested_resolution, 160) or None,
                    completed_at=m.completed_at if m else None,
                    event_seq=None,
                )
            )
        edges = _apply_conflict_resolutions(edges, rnd.resolved_conflicts)
        all_edges.extend(edges)
        claims = [_clean_text(msg.claim, 120) for msg in msgs if msg.claim.strip()]
        utterances.append(
            TheaterUtterance(
                utterance_id=f"r{round_index}-debate-{role}",
                round_index=round_index,
                phase="debate",
                agent_role=role,
                agent_label=_THEATER_ROLE_LABELS[role],
                speech_summary=_clean_text("；".join(claims[:2]), 240)
                or f"{_THEATER_ROLE_LABELS[role]} 完成同伴交叉挑刺。",
                key_points=_clean_points(claims, limit=3),
                critiques=edges,
                completed_at=m.completed_at if m else None,
                duration_ms=m.duration_ms if m else None,
                event_seq=None,
                order_index=0,
            )
        )

    if rnd.executive_summary.strip() and not rnd.executive_summary.strip().endswith("…"):
        synth_metric = _lookup_metric(metrics, phase="synthesize", role="captain")
        synth_points: list[str] = list(rnd.adopted_insights)
        synth_points.extend(f"已收敛：{c.topic}" for c in rnd.resolved_conflicts)
        synth_points.extend(f"待裁决：{d.topic}" for d in rnd.pending_decisions)
        utterances.append(
            TheaterUtterance(
                utterance_id=f"r{round_index}-synthesize-captain",
                round_index=round_index,
                phase="synthesize",
                agent_role="captain",
                agent_label=_THEATER_ROLE_LABELS["captain"],
                speech_summary=_clean_text(rnd.executive_summary, 240),
                key_points=_clean_points(synth_points, limit=3),
                critiques=[],
                completed_at=synth_metric.completed_at if synth_metric else None,
                duration_ms=synth_metric.duration_ms if synth_metric else None,
                event_seq=None,
                order_index=0,
            )
        )

    return assignment, utterances, all_edges


def _sort_utterances(utterances: list[TheaterUtterance]) -> list[TheaterUtterance]:
    def _key(item: TheaterUtterance) -> tuple[int, datetime, int, int, int]:
        parsed = _parse_iso_utc(item.completed_at)
        return (
            _PHASE_RANK.get(item.phase, 99),
            parsed if parsed is not None else datetime.max.replace(tzinfo=UTC),
            item.event_seq if item.event_seq is not None else 10**9,
            _ROLE_RANK.get(item.agent_role, 99),
            item.order_index,
        )

    ordered = sorted(utterances, key=_key)
    return [
        item.model_copy(update={"order_index": idx})
        for idx, item in enumerate(ordered)
    ]


def _coerce_four_agent(
    raw: FourAgentDeliberation | Mapping[str, Any] | None,
) -> FourAgentDeliberation | None:
    if raw is None:
        return None
    if isinstance(raw, FourAgentDeliberation):
        return raw
    if isinstance(raw, Mapping):
        try:
            return FourAgentDeliberation.model_validate(raw)
        except Exception:
            return None
    return None


def build_deliberation_theater(
    *,
    run_id: str,
    events: Sequence[RunEvent],
    four_agent: FourAgentDeliberation | Mapping[str, Any] | None = None,
) -> DeliberationTheaterProjection | None:
    """Build a pure deterministic read-only Deliberation Theater projection."""
    artifact = _coerce_four_agent(four_agent)
    s1_events = [ev for ev in events if _is_stage1_deliberation_event(ev)]
    four_agent_events = [
        ev
        for ev in s1_events
        if ev.event_type in ("deliberation.agent_started", "deliberation.agent_completed")
        or (
            ev.event_type
            in (
                "deliberation.round_started",
                "deliberation.round_completed",
                "deliberation.round_failed",
            )
            and ev.payload.get("mode") == "four_agent"
        )
    ]

    if artifact is None and not four_agent_events:
        return None

    round_indices: set[int] = set()
    for ev in four_agent_events:
        raw_idx = ev.payload.get("round_index")
        if isinstance(raw_idx, int) and raw_idx >= 0:
            round_indices.add(raw_idx)
    if artifact is not None:
        for rnd in artifact.rounds:
            round_indices.add(rnd.round_index)

    target_round_index = max(round_indices) if round_indices else 0
    total_rounds = max(len(round_indices), target_round_index + 1)

    target_artifact_round: FourAgentRound | None = None
    if artifact is not None:
        for rnd in artifact.rounds:
            if rnd.round_index == target_round_index:
                target_artifact_round = rnd
                break

    round_events = [
        ev
        for ev in four_agent_events
        if int(ev.payload.get("round_index", target_round_index)) == target_round_index
    ]

    last_started_seq = -1
    last_completed_seq = -1
    last_failed_seq = -1
    for ev in round_events:
        if ev.event_type == "deliberation.round_started":
            last_started_seq = max(last_started_seq, ev.event_seq)
        elif ev.event_type == "deliberation.round_completed":
            last_completed_seq = max(last_completed_seq, ev.event_seq)
        elif ev.event_type == "deliberation.round_failed":
            last_failed_seq = max(last_failed_seq, ev.event_seq)

    round_in_flight = last_started_seq > max(last_completed_seq, last_failed_seq)
    round_failed = last_failed_seq > max(last_started_seq, last_completed_seq)

    is_ruling_only_round = target_round_index > 0 and (
        any(ev.payload.get("trigger") == "human_ruling" for ev in round_events)
        or (
            not any(
                _as_phase(ev.payload.get("phase")) in ("investigate", "debate")
                for ev in round_events
            )
            and target_artifact_round is not None
            and not target_artifact_round.reports
            and not target_artifact_round.debate_messages
        )
    )

    base_round_index: int | None = None
    base_artifact_round: FourAgentRound | None = None
    if is_ruling_only_round:
        candidate_indices = sorted(
            (idx for idx in round_indices if idx < target_round_index),
            reverse=True,
        )
        artifact_by_idx = (
            {r.round_index: r for r in artifact.rounds} if artifact is not None else {}
        )
        for cand_idx in candidate_indices:
            cand_art = artifact_by_idx.get(cand_idx)
            has_art_specialists = bool(
                cand_art is not None and (cand_art.reports or cand_art.debate_messages)
            )
            has_ev_specialists = any(
                int(ev.payload.get("round_index", -1)) == cand_idx
                and _as_phase(ev.payload.get("phase")) in ("investigate", "debate")
                for ev in four_agent_events
            )
            if has_art_specialists or has_ev_specialists:
                base_round_index = cand_idx
                base_artifact_round = cand_art
                break

    event_utterances: dict[tuple[FourAgentPhase, TheaterAgentRole], TheaterUtterance] = {}
    assignment_from_events: TheaterCaptainAssignment | None = None

    seat_started: dict[TheaterAgentRole, tuple[FourAgentPhase, str | None]] = {}
    seat_completed: dict[TheaterAgentRole, tuple[FourAgentPhase, str | None, int | None, str]] = {}
    active_turns: dict[str, tuple[TheaterAgentRole, FourAgentPhase, str | None]] = {}

    if base_round_index is not None:
        base_events = [
            ev
            for ev in four_agent_events
            if int(ev.payload.get("round_index", -1)) == base_round_index
        ]
        for ev in base_events:
            if ev.event_type != "deliberation.agent_completed":
                continue
            role = _as_role(ev.payload.get("role"))
            phase = _as_phase(ev.payload.get("phase"))
            if role is None or phase is None or phase == "synthesize":
                continue
            turn_id = str(ev.payload.get("turn_id") or f"{phase}:{role}:{ev.event_seq}")
            completed_at = str(ev.payload.get("completed_at") or ev.created_at.isoformat())
            raw_duration = ev.payload.get("duration_ms")
            duration_ms = int(raw_duration) if isinstance(raw_duration, (int, float)) else None
            status_raw = str(ev.payload.get("status") or "completed")
            base_status_lit: Literal["completed", "failed"] = (
                "failed" if status_raw == "failed" else "completed"
            )
            seat_completed[role] = (phase, completed_at, duration_ms, base_status_lit)
            if phase == "decompose" and isinstance(ev.payload.get("plan"), Mapping):
                parsed_assign = _extract_assignment_from_plan_dict(
                    ev.payload["plan"],
                    round_index=base_round_index,
                    assigned_at=completed_at,
                )
                if parsed_assign is not None:
                    assignment_from_events = parsed_assign
            speech_summary, key_points = _extract_speech_and_points_from_payload(
                ev.payload,
                phase=phase,
                role=role,
            )
            prefix = f"r{base_round_index}-{phase}-{role}-{ev.event_seq}"
            critiques = (
                _extract_critiques_from_payload(
                    ev.payload,
                    round_index=base_round_index,
                    default_from=role,
                    completed_at=completed_at,
                    event_seq=ev.event_seq,
                    prefix=prefix,
                )
                if phase == "debate"
                else []
            )
            event_utterances[(phase, role)] = TheaterUtterance(
                utterance_id=turn_id,
                round_index=base_round_index,
                phase=phase,
                agent_role=role,
                agent_label=_THEATER_ROLE_LABELS[role],
                speech_summary=speech_summary,
                key_points=key_points,
                critiques=critiques,
                completed_at=completed_at,
                duration_ms=duration_ms,
                event_seq=ev.event_seq,
                order_index=len(event_utterances),
                status=base_status_lit,
            )

    for ev in round_events:
        if ev.event_type == "deliberation.agent_started":
            role = _as_role(ev.payload.get("role"))
            phase = _as_phase(ev.payload.get("phase"))
            if role is None or phase is None:
                continue
            turn_id = str(ev.payload.get("turn_id") or f"{phase}:{role}:{ev.event_seq}")
            started_at = str(ev.payload.get("started_at") or ev.created_at.isoformat())
            active_turns[turn_id] = (role, phase, started_at)
            seat_started[role] = (phase, started_at)
        elif ev.event_type == "deliberation.agent_completed":
            role = _as_role(ev.payload.get("role"))
            phase = _as_phase(ev.payload.get("phase"))
            if role is None or phase is None:
                continue
            turn_id = str(ev.payload.get("turn_id") or f"{phase}:{role}:{ev.event_seq}")
            active_turns.pop(turn_id, None)
            completed_at = str(ev.payload.get("completed_at") or ev.created_at.isoformat())
            raw_duration = ev.payload.get("duration_ms")
            duration_ms = int(raw_duration) if isinstance(raw_duration, (int, float)) else None
            status_raw = str(ev.payload.get("status") or "completed")
            status_lit: Literal["completed", "failed"] = (
                "failed" if status_raw == "failed" else "completed"
            )
            seat_completed[role] = (phase, completed_at, duration_ms, status_lit)

            if phase == "decompose" and isinstance(ev.payload.get("plan"), Mapping):
                parsed_assign = _extract_assignment_from_plan_dict(
                    ev.payload["plan"],
                    round_index=target_round_index,
                    assigned_at=completed_at,
                )
                if parsed_assign is not None:
                    assignment_from_events = parsed_assign

            speech_summary, key_points = _extract_speech_and_points_from_payload(
                ev.payload,
                phase=phase,
                role=role,
            )
            prefix = f"r{target_round_index}-{phase}-{role}-{ev.event_seq}"
            critiques = (
                _extract_critiques_from_payload(
                    ev.payload,
                    round_index=target_round_index,
                    default_from=role,
                    completed_at=completed_at,
                    event_seq=ev.event_seq,
                    prefix=prefix,
                )
                if phase == "debate"
                else []
            )
            key = (phase, role)
            event_utterances[key] = TheaterUtterance(
                utterance_id=turn_id,
                round_index=target_round_index,
                phase=phase,
                agent_role=role,
                agent_label=_THEATER_ROLE_LABELS[role],
                speech_summary=speech_summary,
                key_points=key_points,
                critiques=critiques,
                completed_at=completed_at,
                duration_ms=duration_ms,
                event_seq=ev.event_seq,
                order_index=len(event_utterances),
                status=status_lit,
            )

    if not round_in_flight and (last_completed_seq >= 0 or last_failed_seq >= 0):
        if round_failed:
            for failed_role, failed_phase, _ in active_turns.values():
                seat_completed[failed_role] = (failed_phase, None, None, "failed")
        active_turns.clear()

    backfill_assignment: TheaterCaptainAssignment | None = None
    backfill_utterances: list[TheaterUtterance] = []
    if base_artifact_round is not None:
        base_assign, base_utts, _ = _backfill_round_from_artifact(
            base_artifact_round,
            artifact.agent_runs if artifact is not None else (),
        )
        backfill_assignment = base_assign
        backfill_utterances.extend(u for u in base_utts if u.phase != "synthesize")
    if target_artifact_round is not None:
        target_assign, target_utts, _ = _backfill_round_from_artifact(
            target_artifact_round,
            artifact.agent_runs if artifact is not None else (),
        )
        if target_assign is not None and backfill_assignment is None:
            backfill_assignment = target_assign
        if base_artifact_round is not None:
            backfill_utterances.extend(u for u in target_utts if u.phase == "synthesize")
        else:
            backfill_utterances.extend(target_utts)

    has_event_utterances = bool(event_utterances)
    used_backfill = False

    merged_utterances: dict[tuple[FourAgentPhase, TheaterAgentRole], TheaterUtterance] = dict(
        event_utterances
    )
    for bf in backfill_utterances:
        key = (bf.phase, bf.agent_role)
        existing = merged_utterances.get(key)
        if existing is None:
            merged_utterances[key] = bf
            used_backfill = True
        else:
            needs_points = not existing.key_points and bool(bf.key_points)
            needs_critiques = not existing.critiques and bool(bf.critiques)
            needs_summary = (
                len(existing.speech_summary) < len(bf.speech_summary)
                and existing.phase == "synthesize"
                and not existing.key_points
            )
            if needs_points or needs_critiques or needs_summary:
                next_summary = (
                    bf.speech_summary if needs_summary else existing.speech_summary
                )
                merged_utterances[key] = existing.model_copy(
                    update={
                        "speech_summary": next_summary,
                        "key_points": bf.key_points if needs_points else existing.key_points,
                        "critiques": bf.critiques if needs_critiques else existing.critiques,
                    }
                )
                used_backfill = True

    conflicts = target_artifact_round.resolved_conflicts if target_artifact_round else ()
    final_utterances_list: list[TheaterUtterance] = []
    for utt in merged_utterances.values():
        if utt.critiques and conflicts:
            resolved_critiques = _apply_conflict_resolutions(utt.critiques, conflicts)
            final_utterances_list.append(utt.model_copy(update={"critiques": resolved_critiques}))
        else:
            final_utterances_list.append(utt)

    ordered_utterances = _sort_utterances(final_utterances_list)

    all_cross_critique_edges: list[TheaterCritiqueEdge] = []
    for utt in ordered_utterances:
        if utt.critiques:
            all_cross_critique_edges.extend(utt.critiques)

    captain_assignment = assignment_from_events or backfill_assignment
    if assignment_from_events is None and backfill_assignment is not None:
        used_backfill = True

    if has_event_utterances and used_backfill:
        source: Literal["events", "artifact_backfill", "merged"] = "merged"
    elif has_event_utterances:
        source = "events"
    else:
        source = "artifact_backfill"

    thinking_roles: dict[TheaterAgentRole, tuple[FourAgentPhase, str | None]] = {}
    for active_role, active_phase, active_started_at in active_turns.values():
        thinking_roles[active_role] = (active_phase, active_started_at)

    utterance_counts: dict[TheaterAgentRole, int] = {r: 0 for r in _ROLE_ORDER}
    last_utt_by_role: dict[TheaterAgentRole, TheaterUtterance] = {}
    for utt in ordered_utterances:
        utterance_counts[utt.agent_role] = utterance_counts.get(utt.agent_role, 0) + 1
        last_utt_by_role[utt.agent_role] = utt

    is_live = round_in_flight or bool(thinking_roles)
    has_synth_done = any(
        u.phase == "synthesize" and u.status == "completed" for u in ordered_utterances
    )
    is_completed = (not is_live) and (
        last_completed_seq > max(last_started_seq, last_failed_seq)
        or (
            not round_failed
            and (
                has_synth_done
                or (
                    artifact is not None
                    and artifact.active_phase == "ready"
                    and target_artifact_round is not None
                )
            )
        )
    )

    seats: list[TheaterAgentSeat] = []
    for role in _ROLE_ORDER:
        last_utt = last_utt_by_role.get(role)
        comp_info = seat_completed.get(role)
        start_info = seat_started.get(role)
        if role in thinking_roles:
            t_phase, t_started = thinking_roles[role]
            seats.append(
                TheaterAgentSeat(
                    role=role,
                    label=_THEATER_ROLE_LABELS[role],
                    status="thinking",
                    current_phase=t_phase,
                    started_at=t_started,
                    completed_at=last_utt.completed_at if last_utt else None,
                    duration_ms=last_utt.duration_ms if last_utt else None,
                    utterance_count=utterance_counts[role],
                )
            )
        elif comp_info is not None and comp_info[3] == "failed":
            seats.append(
                TheaterAgentSeat(
                    role=role,
                    label=_THEATER_ROLE_LABELS[role],
                    status="failed",
                    current_phase=comp_info[0],
                    started_at=start_info[1] if start_info else None,
                    completed_at=comp_info[1],
                    duration_ms=comp_info[2],
                    utterance_count=utterance_counts[role],
                )
            )
        elif last_utt is not None:
            seats.append(
                TheaterAgentSeat(
                    role=role,
                    label=_THEATER_ROLE_LABELS[role],
                    status="done",
                    current_phase=last_utt.phase,
                    started_at=start_info[1] if start_info else None,
                    completed_at=last_utt.completed_at,
                    duration_ms=last_utt.duration_ms,
                    utterance_count=utterance_counts[role],
                )
            )
        else:
            seats.append(
                TheaterAgentSeat(
                    role=role,
                    label=_THEATER_ROLE_LABELS[role],
                    status="idle",
                    current_phase=None,
                    started_at=start_info[1] if start_info else None,
                    completed_at=None,
                    duration_ms=None,
                    utterance_count=0,
                )
            )

    active_phases = {phase for phase, _ in thinking_roles.values()}
    seen_phases = {u.phase for u in ordered_utterances}
    if round_failed and not is_live:
        theater_phase: TheaterPhase = "failed"
    elif is_completed:
        theater_phase = "completed"
    elif "synthesize" in active_phases or "synthesize" in seen_phases:
        theater_phase = "synthesizing"
    elif "debate" in active_phases or "debate" in seen_phases:
        theater_phase = "cross_critiquing"
    elif (
        "investigate" in active_phases
        or "investigate" in seen_phases
        or "decompose" in seen_phases
    ):
        theater_phase = "investigating"
    elif "decompose" in active_phases or round_in_flight:
        theater_phase = "assigning"
    else:
        theater_phase = "idle"

    executive_summary: str | None = None
    if target_artifact_round is not None and target_artifact_round.executive_summary.strip():
        executive_summary = _clean_text(target_artifact_round.executive_summary, 280)
    else:
        for utt in reversed(ordered_utterances):
            if utt.phase == "synthesize" and utt.status == "completed":
                executive_summary = utt.speech_summary
                break

    return DeliberationTheaterProjection(
        run_id=run_id,
        round_index=target_round_index,
        total_rounds=total_rounds,
        phase=theater_phase,
        is_live=is_live,
        is_completed=is_completed,
        source=source,
        captain_assignment=captain_assignment,
        seats=seats,
        utterances=ordered_utterances,
        cross_critique_edges=all_cross_critique_edges,
        resolved_conflict_count=len(target_artifact_round.resolved_conflicts)
        if target_artifact_round is not None
        else sum(1 for e in all_cross_critique_edges if e.resolved),
        pending_decision_count=len(target_artifact_round.pending_decisions)
        if target_artifact_round is not None
        else 0,
        executive_summary=executive_summary,
    )

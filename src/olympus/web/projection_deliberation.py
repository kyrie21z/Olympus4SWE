"""Stage 1 and Stage 2 multi-agent deliberation projection helpers."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from olympus.core.contracts import (
    ChallengeItem,
    CritiqueNote,
    CritiqueSeverity,
    DeliberationSummary,
    DirectionDecision,
    FourAgentDeliberation,
    GoalSpec,
    OptionRevision,
    RouteOption,
    RunEvent,
    canonical_critique_note_id,
    critique_note_content_tag,
    normalize_critique_note_ids,
    pending_blocking_challenge_ids,
)
from olympus.stages.deliberation import DesignDeliberationState

_LOGGER = logging.getLogger("olympus.web.projection")


def _read_deliberation_json(
    primary_dir: Path, fallback_dir: Path, filename: str
) -> str | None:
    for base in (primary_dir, fallback_dir):
        candidate = base / filename
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    return None


def _is_stage1_deliberation_event(ev: RunEvent) -> bool:
    return ev.stage == "align_deliberation" or ev.payload.get("stage") == "align_deliberation"


def _interjection_payload(ev: RunEvent) -> dict[str, Any]:
    p = ev.payload
    return {
        "stage": str(p.get("stage") or ev.stage or "design_deliberation"),
        "target_id": str(p["target_id"]) if p.get("target_id") else None,
        "message": str(p.get("message") or ""),
        "repair_round_id": str(p["repair_round_id"]) if p.get("repair_round_id") else None,
        "actor": ev.actor,
        "created_at": ev.created_at.isoformat(),
    }


def _project_live_four_agent(
    events: Sequence[RunEvent],
    persisted: FourAgentDeliberation | None,
) -> dict[str, Any] | None:
    """Merge live agent_started/agent_completed SSE events with persisted four-agent rounds."""
    s1_agent_events = [
        ev
        for ev in events
        if _is_stage1_deliberation_event(ev)
        and ev.event_type in ("deliberation.agent_started", "deliberation.agent_completed")
    ]
    is_four_agent_started = any(
        _is_stage1_deliberation_event(ev)
        and ev.event_type == "deliberation.round_started"
        and ev.payload.get("mode") == "four_agent"
        for ev in events
    )
    if persisted is None and not s1_agent_events and not is_four_agent_started:
        return None

    runs_by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    if persisted is not None:
        for item in persisted.agent_runs:
            runs_by_id[item.turn_id] = item.model_dump(mode="json")
            order.append(item.turn_id)

    for ev in s1_agent_events:
        p = ev.payload
        tid = str(p.get("turn_id") or "")
        phase = str(p.get("phase") or "decompose")
        role = str(p.get("role") or "captain")
        if not tid or phase not in ("decompose", "investigate", "debate", "synthesize"):
            continue
        if role not in ("captain", "researcher", "logician", "contrarian"):
            continue
        if tid not in runs_by_id:
            order.append(tid)
            runs_by_id[tid] = {
                "turn_id": tid,
                "phase": phase,
                "role": role,
                "status": "running",
                "model": str(p["model"]) if p.get("model") else None,
                "summary": "",
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_tokens": 0,
                "duration_ms": 0,
                "started_at": str(p.get("started_at") or ev.created_at.isoformat()),
                "completed_at": None,
            }
        if ev.event_type == "deliberation.agent_completed":
            rec = runs_by_id[tid]
            rec["status"] = str(p.get("status") or "completed")
            if p.get("model"):
                rec["model"] = str(p["model"])
            rec["summary"] = str(p.get("summary") or rec.get("summary") or "")
            rec["input_tokens"] = int(p.get("input_tokens") or 0)
            rec["output_tokens"] = int(p.get("output_tokens") or 0)
            rec["cached_tokens"] = int(p.get("cached_tokens") or 0)
            rec["duration_ms"] = int(p.get("duration_ms") or 0)
            rec["completed_at"] = str(p.get("completed_at") or ev.created_at.isoformat())

    agent_runs = [runs_by_id[tid] for tid in order if tid in runs_by_id]
    round_started_events = [
        ev
        for ev in events
        if ev.event_type == "deliberation.round_started"
        and _is_stage1_deliberation_event(ev)
        and ev.payload.get("mode") == "four_agent"
    ]
    last_started_ev = (
        max(round_started_events, key=lambda e: e.event_seq) if round_started_events else None
    )
    last_started_seq = last_started_ev.event_seq if last_started_ev is not None else 0
    last_completed_seq = max(
        (
            ev.event_seq
            for ev in events
            if ev.event_type == "deliberation.round_completed"
            and _is_stage1_deliberation_event(ev)
            and ev.payload.get("mode") == "four_agent"
        ),
        default=0,
    )
    last_failed_seq = max(
        (
            ev.event_seq
            for ev in events
            if ev.event_type == "deliberation.round_failed"
            and _is_stage1_deliberation_event(ev)
            and ev.payload.get("mode") == "four_agent"
        ),
        default=0,
    )
    last_terminal_seq = max(last_completed_seq, last_failed_seq)
    round_in_flight = last_started_seq > last_terminal_seq
    if not round_in_flight and last_failed_seq >= last_started_seq and last_failed_seq > 0:
        for turn in agent_runs:
            if turn.get("status") == "running":
                turn["status"] = "failed"
    active_phase = "ready"
    legacy_running = last_started_seq == 0 and last_terminal_seq == 0
    running = (
        [item for item in agent_runs if item.get("status") == "running"]
        if (round_in_flight or legacy_running)
        else []
    )
    if running:
        active_phase = str(running[-1]["phase"])
    elif round_in_flight:
        if agent_runs:
            last_phase = str(agent_runs[-1]["phase"])
            next_map = {
                "decompose": "investigate",
                "investigate": "debate",
                "debate": "synthesize",
                "synthesize": "synthesize",
            }
            active_phase = next_map.get(last_phase, "decompose")
        else:
            active_phase = "decompose"

    projected_rounds: list[dict[str, Any]] = [
        r.model_dump(mode="json") for r in (persisted.rounds if persisted else ())
    ]
    if (
        round_in_flight
        and last_started_ev is not None
        and str(last_started_ev.payload.get("trigger") or "") != "human_ruling"
    ):
        in_flight_idx = int(last_started_ev.payload.get("round_index", len(projected_rounds)))
        if not any(int(r.get("round_index", -1)) == in_flight_idx for r in projected_rounds):
            live_plan: dict[str, Any] | None = None
            live_reports: dict[str, dict[str, Any]] = {}
            live_debate: list[dict[str, Any]] = []
            seen_msg_ids: set[str] = set()
            for ev in s1_agent_events:
                if ev.event_seq <= last_started_seq:
                    continue
                if ev.event_type != "deliberation.agent_completed":
                    continue
                p = ev.payload
                if str(p.get("status") or "completed") != "completed":
                    continue
                if isinstance(p.get("plan"), dict):
                    live_plan = dict(p["plan"])
                if isinstance(p.get("report"), dict):
                    rep = dict(p["report"])
                    rep_role = str(rep.get("role") or p.get("role") or "")
                    if rep_role in ("researcher", "logician", "contrarian"):
                        rep["role"] = rep_role
                        live_reports[rep_role] = rep
                if isinstance(p.get("debate_messages"), list):
                    for raw_msg in p["debate_messages"]:
                        if not isinstance(raw_msg, dict):
                            continue
                        mid = str(raw_msg.get("message_id") or "")
                        if mid and mid in seen_msg_ids:
                            continue
                        if mid:
                            seen_msg_ids.add(mid)
                        live_debate.append(dict(raw_msg))
            if live_plan is not None or live_reports or live_debate:
                ordered_reports = [
                    live_reports[r]
                    for r in ("researcher", "logician", "contrarian")
                    if r in live_reports
                ]
                prev_ver = int(projected_rounds[-1]["spec_version"]) if projected_rounds else 1
                projected_rounds.append(
                    {
                        "round_index": in_flight_idx,
                        "trigger": str(last_started_ev.payload.get("trigger") or "initial"),
                        "user_followup": str(last_started_ev.payload.get("user_followup") or ""),
                        "shared_prefix_chars": int(
                            last_started_ev.payload.get("shared_prefix_chars") or 0
                        ),
                        "plan": live_plan
                        or {
                            "problem_framing": "总控队长正在拆解问题与分工…",
                            "key_tensions": [],
                            "mandates": [],
                        },
                        "reports": ordered_reports,
                        "debate_messages": live_debate,
                        "executive_summary": (
                            "多体讨论进行中，总控队长将在互审结束后汇总结论与拍板卡…"
                        ),
                        "resolved_conflicts": [],
                        "pending_decisions": [],
                        "adopted_insights": [],
                        "spec_version": prev_ver,
                    }
                )

    return {
        "active_phase": active_phase,
        "rounds": projected_rounds,
        "agent_runs": agent_runs,
    }


def _build_stage1_deliberation(
    events: Sequence[RunEvent],
    spec: GoalSpec | None,
    *,
    run_dir: Path,
    fallback_dir: Path,
) -> dict[str, Any] | None:
    raw = _read_deliberation_json(run_dir, fallback_dir, "deliberation-align.json")
    has_s1_events = any(
        ev.event_type.startswith("deliberation.") and _is_stage1_deliberation_event(ev)
        for ev in events
    )
    if raw is None and not has_s1_events:
        return None
    s1_interjections = [
        _interjection_payload(ev)
        for ev in events
        if ev.event_type == "deliberation.human_interjected" and _is_stage1_deliberation_event(ev)
    ]
    if raw is not None:
        corruption_error: str | None = None
        try:
            summary = DeliberationSummary.model_validate_json(raw)
        except ValidationError as primary_exc:
            parse_error: Exception = primary_exc
            try:
                raw_obj = json.loads(raw)
            except json.JSONDecodeError as json_exc:
                raw_obj = None
                parse_error = json_exc
            if isinstance(raw_obj, dict):
                known = {
                    k: raw_obj[k]
                    for k in (
                        "stage",
                        "choices",
                        "code_conflicts",
                        "blocking_notes",
                        "merged_notes",
                        "suppressed_duplicates",
                        "four_agent",
                    )
                    if k in raw_obj
                }
                known.setdefault("stage", "align_deliberation")
                try:
                    summary = DeliberationSummary.model_validate(known)
                except ValidationError as fallback_exc:
                    parse_error = fallback_exc
                    summary = DeliberationSummary(stage="align_deliberation")
                    detail = " ".join(str(parse_error).split())[:200]
                    corruption_error = f"deliberation-align.json 摘要已损坏，无法解析：{detail}"
                    _LOGGER.warning(
                        "Corrupted deliberation-align.json for run %s: %s",
                        run_dir.name,
                        detail,
                    )
            else:
                summary = DeliberationSummary(stage="align_deliberation")
                detail = " ".join(str(parse_error).split())[:200]
                corruption_error = f"deliberation-align.json 摘要已损坏，无法解析：{detail}"
                _LOGGER.warning(
                    "Corrupted deliberation-align.json for run %s: %s",
                    run_dir.name,
                    detail,
                )
        spec_notes = list(spec.minority_notes) if spec else []
        summary_has_id_collision = len({n.id for n in summary.merged_notes}) < len(
            summary.merged_notes
        )
        source_notes = (
            normalize_critique_note_ids(summary.merged_notes)
            if summary_has_id_collision
            else list(summary.merged_notes)
        )

        exact_counts: dict[str, int] = {}
        canonical_counts: dict[str, int] = {}
        for note in spec_notes:
            exact_counts[note.id] = exact_counts.get(note.id, 0) + 1
            cid = canonical_critique_note_id(note)
            canonical_counts[cid] = canonical_counts.get(cid, 0) + 1
        spec_by_unique_id = {
            note.id: note for note in spec_notes if exact_counts[note.id] == 1
        }
        spec_by_canonical_id = {
            canonical_critique_note_id(note): note
            for note in spec_notes
            if canonical_counts[canonical_critique_note_id(note)] == 1
        }
        spec_by_identity = {
            (canonical_critique_note_id(note), critique_note_content_tag(note)): note
            for note in spec_notes
        }

        def _match_spec_note(note: CritiqueNote) -> CritiqueNote:
            identity = (canonical_critique_note_id(note), critique_note_content_tag(note))
            if (matched := spec_by_identity.get(identity)) is not None:
                return matched
            if (matched := spec_by_unique_id.get(note.id)) is not None and (
                matched.perspective == note.perspective
            ):
                return matched
            if (matched := spec_by_canonical_id.get(canonical_critique_note_id(note))) is not None:
                return matched
            return note

        merged_notes = [_match_spec_note(n) for n in source_notes]
        blocking_notes = [n for n in merged_notes if n.severity == CritiqueSeverity.BLOCKING]
        synced = summary.model_copy(
            update={"merged_notes": merged_notes, "blocking_notes": blocking_notes}
        )
        # Blocking CodeConflictItems are mirrored into spec.minority_notes under their
        # conflict_id; filter out conflict_ids whose mirrored blocking note is resolved.
        unresolved_note_ids = [note.id for note in synced.blocking_notes if not note.resolved]
        resolved_conflict_ids = {
            note.id
            for note in spec_notes
            if note.resolved and note.severity == CritiqueSeverity.BLOCKING
        }
        unresolved_conflict_ids = [
            conflict.conflict_id
            for conflict in synced.code_conflicts
            if conflict.blocking
            and conflict.conflict_id not in unresolved_note_ids
            and conflict.conflict_id not in resolved_conflict_ids
        ]
        unresolved_blocking_ids = [*unresolved_note_ids, *unresolved_conflict_ids]
        return {
            "choices": [c.model_dump(mode="json") for c in synced.choices],
            "code_conflicts": [c.model_dump(mode="json") for c in synced.code_conflicts],
            "blocking_notes": [n.model_dump(mode="json") for n in synced.blocking_notes],
            "merged_notes": [n.model_dump(mode="json") for n in synced.merged_notes],
            "interjections": s1_interjections,
            "suppressed_duplicates": synced.suppressed_duplicates,
            "unresolved_blocking_ids": unresolved_blocking_ids,
            "four_agent": _project_live_four_agent(events, synced.four_agent),
            "corruption_error": corruption_error,
        }
    notes = list(spec.minority_notes) if spec is not None else []
    blocking = [n for n in notes if n.severity == CritiqueSeverity.BLOCKING]
    return {
        "choices": [],
        "code_conflicts": [],
        "blocking_notes": [n.model_dump(mode="json") for n in blocking],
        "merged_notes": [n.model_dump(mode="json") for n in notes],
        "interjections": s1_interjections,
        "suppressed_duplicates": 0,
        "unresolved_blocking_ids": [n.id for n in blocking if not n.resolved],
        "four_agent": _project_live_four_agent(events, None),
        "corruption_error": None,
    }


def _build_stage2_deliberation(
    events: Sequence[RunEvent],
    *,
    run_dir: Path,
    fallback_dir: Path,
) -> dict[str, Any] | None:
    raw = _read_deliberation_json(run_dir, fallback_dir, "deliberation-design.json")
    s2_events = [
        ev for ev in events
        if not _is_stage1_deliberation_event(ev)
        and ev.event_type in (
            "deliberation.round_started", "deliberation.round_completed",
            "deliberation.option_submitted", "deliberation.option_revised",
            "deliberation.challenge_filed", "deliberation.human_interjected",
            "deliberation.dissent_disposed", "deliberation.direction_selected",
        )
    ]
    if raw is None and not s2_events:
        return None

    state: DesignDeliberationState | None = (
        DesignDeliberationState.model_validate_json(raw) if raw is not None else None
    )
    rounds: list[dict[str, Any]] = []
    round_lookup: dict[tuple[str, int, str, str | None], list[int]] = {}
    models_by_opt: dict[str, str] = {}
    ev_options: dict[str, RouteOption] = {}
    ev_revs: dict[str, list[OptionRevision]] = {}
    ev_challenges: dict[str, ChallengeItem] = {}
    interjections: list[dict[str, Any]] = []
    ev_decision: DirectionDecision | None = None

    def _close_open_rounds(lookup_key: tuple[str, int, str, str | None], completed_ts: str) -> bool:
        closed = False
        for idx in round_lookup.get(lookup_key, ()):
            if rounds[idx]["status"] == "started":
                rounds[idx]["status"] = "completed"
                rounds[idx]["completed_at"] = completed_ts
            closed = True
        return closed

    for ev in s2_events:
        p = ev.payload
        ts = ev.created_at.isoformat()
        if ev.event_type in ("deliberation.round_started", "deliberation.round_completed"):
            st = str(p.get("stage") or "design_deliberation")
            if st == "align_deliberation":
                continue
            ridx = int(p.get("round_index") or 0)
            trig = str(p.get("trigger") or "initial")
            tid = str(p["target_id"]) if p.get("target_id") else None
            key = (st, ridx, trig, tid)
            if ev.event_type == "deliberation.round_started":
                round_lookup.setdefault(key, []).append(len(rounds))
                rounds.append({
                    "stage": st, "round_index": ridx, "trigger": trig,
                    "status": "started", "target_id": tid,
                    "started_at": ts, "completed_at": None,
                })
            else:
                if not _close_open_rounds(key, ts):
                    rounds.append({
                        "stage": st, "round_index": ridx, "trigger": trig,
                        "status": "completed", "target_id": tid,
                        "started_at": None, "completed_at": ts,
                    })
                # DeliberationStage.run_deliberation starts round 0 ("initial") and,
                # when R3 runs, emits one closing round_completed for ("rebuttal", round 1).
                if st == "design_deliberation" and trig == "rebuttal" and tid is None:
                    _close_open_rounds((st, 0, "initial", None), ts)
        elif ev.event_type == "deliberation.option_submitted":
            oid = str(p.get("option_id") or "")
            if oid and p.get("model"):
                models_by_opt[oid] = str(p["model"])
            if isinstance(p.get("option"), dict):
                opt = RouteOption.model_validate(p["option"])
                ev_options[opt.option_id] = opt
        elif ev.event_type == "deliberation.option_revised":
            oid = str(p.get("option_id") or "")
            if oid and p.get("model"):
                models_by_opt[oid] = str(p["model"])
            if isinstance(p.get("option"), dict):
                opt = RouteOption.model_validate(p["option"])
                ev_options[opt.option_id] = opt
            if isinstance(p.get("revision"), dict):
                rev = OptionRevision.model_validate(p["revision"])
                ev_revs.setdefault(rev.option_id, []).append(rev)
        elif ev.event_type == "deliberation.challenge_filed":
            if isinstance(p.get("challenge"), dict):
                ch = ChallengeItem.model_validate(p["challenge"])
                ev_challenges[ch.challenge_id] = ch
        elif ev.event_type == "deliberation.human_interjected":
            interjections.append(_interjection_payload(ev))
        elif ev.event_type == "deliberation.direction_selected" and isinstance(
            p.get("decision"), dict
        ):
            ev_decision = DirectionDecision.model_validate(p["decision"])

    options_src = list(state.options) if state is not None else list(ev_options.values())
    revs_src = state.revisions if state is not None else ev_revs
    challenges_src = (
        list(state.review.challenges) if state is not None else list(ev_challenges.values())
    )
    divergences_src = list(state.review.divergences) if state is not None else []
    decision_src = state.decision if state is not None else ev_decision
    if not (rounds or options_src or challenges_src or interjections or state is not None):
        return None
    return {
        "spec_id": state.spec_id if state is not None else None,
        "spec_hash": state.spec_hash if state is not None else None,
        "repo_facts": state.repo_brief.model_dump(mode="json") if state is not None else None,
        "rounds": rounds,
        "options": [
            {
                **opt.model_dump(mode="json"),
                "model": models_by_opt.get(opt.option_id),
                "revisions": [r.model_dump(mode="json") for r in revs_src.get(opt.option_id, [])],
            }
            for opt in options_src
        ],
        "challenges": [
            {**ch.model_dump(mode="json"), "fact_verified": ch.fact_verified}
            for ch in challenges_src
        ],
        "divergences": [div.model_dump(mode="json") for div in divergences_src],
        "interjections": interjections,
        "decision": decision_src.model_dump(mode="json") if decision_src is not None else None,
        "unresolved_blocking_ids": pending_blocking_challenge_ids(challenges_src),
    }


def _build_deliberation_view(
    events: Sequence[RunEvent],
    spec: GoalSpec | None,
    *,
    run_dir: Path,
    fallback_dir: Path,
) -> dict[str, Any] | None:
    stage1 = _build_stage1_deliberation(events, spec, run_dir=run_dir, fallback_dir=fallback_dir)
    stage2 = _build_stage2_deliberation(events, run_dir=run_dir, fallback_dir=fallback_dir)
    if stage1 is None and stage2 is None:
        return None
    return {"stage1": stage1, "stage2": stage2}

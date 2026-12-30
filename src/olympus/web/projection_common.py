"""Shared pause/failure classification, status, Hermes progress, and text/time helpers."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import (
    Mapping,
    Sequence,
)
from datetime import (
    UTC,
    datetime,
)
from pathlib import Path
from typing import Any

from olympus.core.contracts import (
    GoalSpec,
    RunEvent,
    RunStatus,
)
from olympus.core.host_exec_policy import redact_secrets
from olympus.core.store import RunStore
from olympus.graph.progress import GATE_SPECS

_NON_ERROR_PAUSE_KINDS = frozenset(
    {
        "clarify",
        "approval",
        "direction",
        "manual_pause",
        "awaiting_human",
        "requirement_selection",
        "plan_handoff",
        "four_agent_spec_ruling",
    }
)

_ROUTINE_PAUSE_REASONS = frozenset(
    {
        "human_gate",
        "awaiting",
        "awaiting_human",
        "human_paused",
        "manual_pause",
        "paused_by_human",
        "clarify",
        "direction",
        "approval",
    }
)

_GATE_PAUSE_NODES = frozenset(
    {
        "gate_spec",
        "gate_design",
        "gate_plan",
        "gate_direction",
        "align",
        "deliberate_design",
    }
)

_PAUSE_BOUNDARY_EVENTS = frozenset(
    {
        "graph.node_started",
        "graph.finished",
        "run.resumed",
        "session.continued",
        "craft.recovery_reset",
        "deliberation.round_started",
    }
)

_EXPLICIT_PAUSE_EVENTS = frozenset(
    {
        "graph.paused",
        "graph.node_paused",
        "run.paused",
        "session.paused",
        "session.awaiting_human",
        "run.awaiting_human",
    }
)


def _is_explicit_pause_event(event: RunEvent) -> bool:
    return event.event_type in _EXPLICIT_PAUSE_EVENTS or event.event_type.endswith(".paused")


def _extract_pause_reason(payload: Mapping[str, Any]) -> str | None:
    for key in ("reason", "pause_reason", "error", "failure", "message", "detail"):
        raw = payload.get(key)
        if isinstance(raw, str) and raw.strip():
            return redact_secrets(raw.strip())
    return None


def _extract_pause_node(payload: Mapping[str, Any]) -> str | None:
    for key in ("node", "paused_node"):
        raw = payload.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    raw_gate = payload.get("gate")
    if isinstance(raw_gate, str) and raw_gate in GATE_SPECS:
        return GATE_SPECS[raw_gate]["node"]
    return None


def _node_phase_from_workflow(workflow_view: Mapping[str, Any], node: str | None) -> str | None:
    if not node:
        return None
    graph_desc = workflow_view.get("graph")
    raw_nodes = graph_desc.get("nodes") if isinstance(graph_desc, Mapping) else None
    if not isinstance(raw_nodes, list):
        return None
    for entry in raw_nodes:
        if isinstance(entry, Mapping) and entry.get("name") == node:
            phase = entry.get("phase")
            if isinstance(phase, str) and phase.strip():
                return phase.strip()
    return None


def _has_craft_unresolved_questions_before(events: Sequence[RunEvent], pause_index: int) -> bool:
    for idx in range(pause_index - 1, -1, -1):
        ev = events[idx]
        if ev.event_type in (
            "graph.node_started",
            "craft.recovery_reset",
            "craft.clarification_recorded",
        ):
            break
        if ev.event_type == "craft.evidence_recorded":
            raw_questions = ev.payload.get("unresolved_questions")
            if isinstance(raw_questions, list) and any(
                isinstance(item, str) and item.strip() for item in raw_questions
            ):
                return True
    return False


def _classify_pause_kind(
    *,
    explicit_kind: str | None,
    event_type: str | None,
    node: str | None,
    reason: str | None,
    run_status: RunStatus,
    spec: GoalSpec | None,
    spec_approved: bool,
    has_craft_questions: bool,
    status_to: str | None = None,
) -> str:
    if explicit_kind:
        return explicit_kind
    if node == "explore" and has_craft_questions:
        return "clarify"
    if (
        spec is not None
        and not spec_approved
        and spec.unresolved_blockers()
        and node in (None, "align", "gate_spec")
    ):
        return "clarify"
    if node in ("gate_spec", "gate_design", "gate_plan"):
        return "approval"
    if node in ("gate_direction", "deliberate_design"):
        return "direction"
    lowered_reason = (reason or "").strip().lower()
    if (
        event_type == "run.paused"
        or (event_type == "run.status_changed" and status_to == RunStatus.PAUSED.value)
    ) and (not lowered_reason or lowered_reason in _ROUTINE_PAUSE_REASONS):
        return "manual_pause"
    if lowered_reason and lowered_reason not in _ROUTINE_PAUSE_REASONS:
        return "blocked"
    if node and node not in _GATE_PAUSE_NODES:
        return "blocked"
    if run_status == RunStatus.PAUSED:
        return "manual_pause"
    return "awaiting_human"


def _is_error_pause(active_pause: Mapping[str, Any] | None) -> bool:
    if not active_pause:
        return False
    kind = str(active_pause.get("pause_kind") or "").strip().lower()
    if kind in _NON_ERROR_PAUSE_KINDS:
        return False
    if kind:
        return True
    reason = str(active_pause.get("reason") or "").strip().lower()
    return bool(reason and reason not in _ROUTINE_PAUSE_REASONS)


def _extract_active_pause(
    snap: Mapping[str, Any],
    events: Sequence[RunEvent],
    workflow_view: Mapping[str, Any],
    *,
    spec: GoalSpec | None,
    spec_approved: bool,
) -> dict[str, Any] | None:
    run_status: RunStatus = snap["status"]
    if run_status not in (RunStatus.AWAITING_HUMAN, RunStatus.PAUSED):
        return None

    explicit_matches: list[tuple[int, RunEvent]] = []
    status_matches: list[tuple[int, RunEvent]] = []
    hit_boundary = False
    for idx in range(len(events) - 1, -1, -1):
        ev = events[idx]
        if ev.event_type in _PAUSE_BOUNDARY_EVENTS:
            hit_boundary = True
            break
        if ev.event_type == "graph.started" and (explicit_matches or status_matches):
            break
        if _is_explicit_pause_event(ev):
            explicit_matches.append((idx, ev))
        elif (
            ev.event_type == "run.status_changed"
            and ev.payload.get("to")
            in (
                RunStatus.AWAITING_HUMAN.value,
                RunStatus.PAUSED.value,
            )
            and (
                ev.payload.get("to") == RunStatus.PAUSED.value
                or _extract_pause_node(ev.payload) is not None
                or _extract_pause_reason(ev.payload) is not None
                or bool(str(ev.payload.get("pause_kind") or "").strip())
            )
        ):
            status_matches.append((idx, ev))

    ordered_matches = explicit_matches + status_matches
    saw_graph_pause = any(
        ev.event_type in ("graph.paused", "graph.node_paused") for _, ev in explicit_matches
    )
    wf_paused = workflow_view.get("paused")
    wf_paused_map = (
        wf_paused
        if isinstance(wf_paused, Mapping) and not (hit_boundary and not saw_graph_pause)
        else None
    )

    if not ordered_matches and wf_paused_map is None:
        return None

    primary_idx, primary_event = ordered_matches[0] if ordered_matches else (-1, None)

    node: str | None = None
    stage: str | None = None
    explicit_kind: str | None = None
    reason: str | None = None
    status_to: str | None = None

    for _, ev in ordered_matches:
        payload = ev.payload
        if node is None:
            node = _extract_pause_node(payload)
        if reason is None:
            reason = _extract_pause_reason(payload)
        if explicit_kind is None:
            raw_kind = payload.get("pause_kind")
            if isinstance(raw_kind, str) and raw_kind.strip():
                explicit_kind = raw_kind.strip()
        if stage is None:
            for key in ("paused_stage", "stage"):
                raw_stage = payload.get(key)
                if isinstance(raw_stage, str) and raw_stage.strip():
                    stage = raw_stage.strip()
                    break
        if status_to is None and ev.event_type == "run.status_changed":
            raw_to = payload.get("to")
            if isinstance(raw_to, str) and raw_to.strip():
                status_to = raw_to.strip()

    if wf_paused_map is not None:
        if node is None and isinstance(wf_paused_map.get("node"), str):
            node = wf_paused_map["node"].strip() or None
        if reason is None and isinstance(wf_paused_map.get("reason"), str):
            raw_wf_reason = wf_paused_map["reason"].strip()
            reason = redact_secrets(raw_wf_reason) if raw_wf_reason else None

    if stage is None:
        if primary_event is not None and primary_event.stage and primary_event.stage != "graph":
            stage = primary_event.stage
        else:
            stage = _node_phase_from_workflow(workflow_view, node) or node
            if stage is None and primary_event is not None and primary_event.stage:
                stage = primary_event.stage

    has_craft_questions = (
        _has_craft_unresolved_questions_before(events, primary_idx)
        if primary_idx >= 0
        else False
    )
    pause_kind = _classify_pause_kind(
        explicit_kind=explicit_kind,
        event_type=primary_event.event_type if primary_event is not None else None,
        node=node,
        reason=reason,
        run_status=run_status,
        spec=spec,
        spec_approved=spec_approved,
        has_craft_questions=has_craft_questions,
        status_to=status_to,
    )

    pause_entry: dict[str, Any] = {
        "node": node,
        "reason": reason,
        "pause_kind": pause_kind,
    }
    if stage:
        pause_entry["stage"] = stage
    if primary_event is not None:
        pause_entry["event_seq"] = primary_event.event_seq
        pause_entry["event_type"] = primary_event.event_type
    return pause_entry


def _clear_stale_paused_nodes(
    workflow_view: dict[str, Any],
    *,
    keep_node: str | None = None,
    replacement_status: str = "pending",
) -> None:
    node_statuses = workflow_view.get("node_statuses")
    if isinstance(node_statuses, dict):
        for name, status in list(node_statuses.items()):
            if status == "paused" and name != keep_node:
                node_statuses[name] = replacement_status
    nodes = workflow_view.get("nodes")
    if isinstance(nodes, list):
        for entry in nodes:
            if (
                isinstance(entry, dict)
                and entry.get("status") == "paused"
                and entry.get("name") != keep_node
            ):
                entry["status"] = replacement_status


def _build_failure_summary(
    events: Sequence[RunEvent],
    active_pause: Mapping[str, Any] | None,
) -> dict[str, Any]:
    failure_count = 0
    human_intervention_count = 0
    last_blocked_node_pause: tuple[str | None, str | None] | None = None
    last_intervention_node_pause: tuple[str, str | None, str | None] | None = None

    for idx, ev in enumerate(events):
        et = ev.event_type
        p = ev.payload
        if et in (
            "task.diff_gate_rejected",
            "task.escape_hatch_rejected",
            "task.failed",
            "task.blocked",
            "post_dag.repair_rejected",
            "hermes.worker_failed",
            "hermes.worker_timed_out",
            "hermes.worker_promotion_rejected",
            "graph.failed",
            "graph.node_error",
            "spec.resynthesis_failed",
            "craft.diff_gate_rejected",
            "craft.failing_test_still_red",
        ):
            failure_count += 1
            last_blocked_node_pause = None
            last_intervention_node_pause = None
            continue
        if et == "agent.swimlane" and p.get("status") in ("blocked", "failed"):
            failure_count += 1
            continue
        if et in ("review.verdict_recorded", "check.command_completed", "product.verified"):
            if p.get("passed") is False:
                failure_count += 1
            continue
        if et == "post_dag.repro_rechecked":
            checked = p.get("checked_count")
            still_failing = p.get("still_failing_count")
            if (
                isinstance(checked, int)
                and checked > 0
                and isinstance(still_failing, int)
                and 0 < still_failing <= checked
            ):
                failure_count += 1
            continue
        if et in (
            "task.retried_by_human",
            "task.reassigned_human",
            "task.accepted_with_risk",
            "run.revision_requested",
            "run.reopened",
            "hermes.worker_cancelled",
            "craft.clarification_recorded",
            "deliberation.human_interjected",
        ):
            human_intervention_count += 1
            last_blocked_node_pause = None
            last_intervention_node_pause = None
            continue
        if _is_explicit_pause_event(ev):
            node = _extract_pause_node(p)
            reason = _extract_pause_reason(p)
            raw_kind = p.get("pause_kind")
            explicit_kind = (
                raw_kind.strip()
                if isinstance(raw_kind, str) and raw_kind.strip()
                else None
            )
            has_q = node == "explore" and _has_craft_unresolved_questions_before(events, idx)
            kind = _classify_pause_kind(
                explicit_kind=explicit_kind,
                event_type=et,
                node=node,
                reason=reason,
                run_status=RunStatus.PAUSED if et == "run.paused" else RunStatus.AWAITING_HUMAN,
                spec=None,
                spec_approved=False,
                has_craft_questions=has_q,
            )
            if kind in _NON_ERROR_PAUSE_KINDS:
                if kind in ("clarify", "manual_pause"):
                    intervention_pair = (kind, node, reason)
                    if et == "graph.paused" and last_intervention_node_pause == intervention_pair:
                        last_intervention_node_pause = None
                    else:
                        human_intervention_count += 1
                        last_intervention_node_pause = (
                            intervention_pair if et == "graph.node_paused" else None
                        )
                else:
                    last_intervention_node_pause = None
                last_blocked_node_pause = None
            else:
                pair = (node, reason)
                if et == "graph.paused" and last_blocked_node_pause == pair:
                    human_intervention_count += 1
                    last_blocked_node_pause = None
                else:
                    failure_count += 1
                    last_blocked_node_pause = pair if et == "graph.node_paused" else None
                last_intervention_node_pause = None
            continue
        if et in _PAUSE_BOUNDARY_EVENTS:
            last_blocked_node_pause = None
            last_intervention_node_pause = None

    active_blocked = _is_error_pause(active_pause)
    if active_blocked:
        if failure_count == 0:
            failure_count = 1
        if human_intervention_count == 0:
            human_intervention_count = 1

    return {
        "failure_count": failure_count,
        "human_intervention_count": human_intervention_count,
        "active_pause_blocked": active_blocked,
    }


_ACTIVE_NODE_STATUSES: frozenset[str] = frozenset({"running", "active", "in_progress"})

_ACTIVE_WORKER_STATUSES: frozenset[str] = frozenset({"running", "spawning", "queued", "pending"})

_ACTIVE_POST_DAG_STATUSES: frozenset[str] = frozenset({"running", "verifying", "repairing"})


def _derive_effective_run_status(
    raw_status: RunStatus | str,
    *,
    workflow_view: Mapping[str, Any] | None = None,
    stage_pipeline: Sequence[Mapping[str, Any]] = (),
    hermes_workers: Sequence[Mapping[str, Any]] = (),
    post_dag: Mapping[str, Any] | None = None,
) -> RunStatus:
    """Promote stale ``created`` status when live workflow/worker execution is active.

    Ensures Run Detail top badges, Runs List summaries, and Stage 04 indicators share
    one deterministic status contract even if a workflow engine started a node before
    persisting a ``runs.status`` transition.
    """
    status = raw_status if isinstance(raw_status, RunStatus) else RunStatus(str(raw_status))
    if status != RunStatus.CREATED:
        return status

    for stage in stage_pipeline:
        if str(stage.get("status") or "").strip().lower() == "active":
            stage_id = str(stage.get("id") or "").strip().lower()
            if stage_id == "align":
                return RunStatus.ALIGNING
            if stage_id == "design":
                return RunStatus.DESIGNING
            if stage_id == "plan":
                return RunStatus.PLANNING
            return RunStatus.RUNNING

    node_statuses = (workflow_view or {}).get("node_statuses")
    if isinstance(node_statuses, Mapping):
        for node_id, node_status in node_statuses.items():
            if str(node_status or "").strip().lower() in _ACTIVE_NODE_STATUSES:
                nid = str(node_id).strip().lower()
                if nid in {"intake", "align", "critic", "deliberate"}:
                    return RunStatus.ALIGNING
                if nid in {"design", "validate_design", "deliberate_design"}:
                    return RunStatus.DESIGNING
                if nid in {"plan", "validate_plan"}:
                    return RunStatus.PLANNING
                return RunStatus.RUNNING

    if any(
        str(worker.get("status") or "").strip().lower() in _ACTIVE_WORKER_STATUSES
        for worker in hermes_workers
    ):
        return RunStatus.RUNNING

    if (
        isinstance(post_dag, Mapping)
        and str(post_dag.get("status") or "").strip().lower() in _ACTIVE_POST_DAG_STATUSES
    ):
        return RunStatus.RUNNING

    return status


def _iso_sort_timestamp(value: Any) -> float:
    if not isinstance(value, str) or not value.strip():
        return 0.0
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _parse_iso_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _duration_ms_between(start: Any, end: Any) -> int | None:
    start_dt = _parse_iso_dt(start)
    end_dt = _parse_iso_dt(end)
    if start_dt is None or end_dt is None or end_dt < start_dt:
        return None
    return max(0, int((end_dt - start_dt).total_seconds() * 1000))


_HERMES_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")


def _scrub_worker_text(text: str, *, max_chars: int = 240) -> str:
    cleaned = _HERMES_BEARER_RE.sub("Bearer [REDACTED]", redact_secrets(text or ""))
    cleaned = " ".join(cleaned.replace("\r", " ").replace("\n", " ").split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(1, max_chars - 1)].rstrip() + "…"


def _build_hermes_workers(
    store: RunStore, run_id: str, *, workflow_name: str = ""
) -> list[dict[str, Any]]:
    list_fn = getattr(store, "list_hermes_workers", None)
    if not callable(list_fn):
        return []
    try:
        records = list_fn(run_id=run_id, limit=200)
    except sqlite3.OperationalError:
        return []
    views: list[dict[str, Any]] = []
    for record in records:
        worktree_path = (
            record.worktree_path.strip()
            if isinstance(record.worktree_path, str) and record.worktree_path.strip()
            else None
        )
        worktree_label = Path(worktree_path).name if worktree_path else None
        stop_reason = _scrub_worker_text(record.error_message, max_chars=240) or None
        last_activity = record.last_activity_at or record.updated_at or record.created_at
        views.append(
            {
                "worker_id": record.worker_id,
                "thread_id": record.thread_id,
                "delegation_id": record.delegation_id,
                "title": _scrub_worker_text(record.title, max_chars=160) or record.worker_id,
                "role": str(record.worker_role),
                "status": str(record.status),
                "workflow_name": workflow_name,
                "driver_name": str(record.driver_name or ""),
                "model": record.model,
                "workspace_isolation": str(record.workspace_isolation),
                "read_only": bool(record.read_only),
                "step_count": max(0, int(record.steps_taken)),
                "input_tokens": max(0, int(record.input_tokens)),
                "output_tokens": max(0, int(record.output_tokens)),
                "worktree_label": worktree_label,
                "worktree_path": worktree_path,
                "write_scope": [str(p) for p in record.write_scope[:32]],
                "skill_refs": [str(s) for s in record.skill_refs[:16]],
                "task_prompt": _scrub_worker_text(record.task_prompt, max_chars=1200),
                "stop_reason": stop_reason,
                "summary": _scrub_worker_text(record.final_summary, max_chars=400),
                "last_action": _scrub_worker_text(record.last_action, max_chars=160),
                "last_activity_at": last_activity.isoformat(),
                "changed_files_count": len(record.changed_files),
                "changed_files": [str(p) for p in record.changed_files[:40]],
                "diff_stat": _scrub_worker_text(record.diff_stat, max_chars=160),
                "promoted": bool(record.promoted),
                "plan_step_id": record.plan_step_id,
                "started_at": record.created_at.isoformat(),
                "updated_at": record.updated_at.isoformat(),
                "finished_at": record.finished_at.isoformat() if record.finished_at else None,
            }
        )
    # Pin running/queued workers at the top, then newest first.
    views.sort(
        key=lambda item: (
            0 if item["status"] in ("running", "queued") else 1,
            -_iso_sort_timestamp(item["started_at"]),
            item["worker_id"],
        )
    )
    return views


def _hermes_progress_summary(
    kind: str,
    payload: Mapping[str, Any],
    *,
    actor: str,
    worker_roles: Mapping[str, str],
) -> str | None:
    worker_id = payload.get("worker_id")
    role = str(payload.get("worker_role") or "").strip()
    if not role and isinstance(worker_id, str):
        role = worker_roles.get(worker_id, "")
    if not role and actor.startswith("hermes_worker:"):
        parts = actor.split(":")
        if len(parts) >= 2 and parts[1].strip():
            role = parts[1].strip()
    label = role or "worker"
    raw_steps = payload.get("steps_taken")
    steps = int(raw_steps) if isinstance(raw_steps, int) and raw_steps > 0 else 0
    step_suffix = f"（{steps} 步）" if steps > 0 else ""
    raw_err = payload.get("error_message")
    err_reason = _scrub_worker_text(str(raw_err), max_chars=80) if isinstance(raw_err, str) else ""
    if kind == "hermes.plan_updated":
        step_count = payload.get("step_count")
        if not isinstance(step_count, int):
            raw_steps = payload.get("steps")
            step_count = len(raw_steps) if isinstance(raw_steps, list) else 0
        return f"Hermes 更新执行计划（{step_count} 步）"
    if kind == "hermes.tool_called":
        tool_name = str(payload.get("tool_name") or "tool").strip() or "tool"
        ok = payload.get("ok")
        status_note = "" if ok is not False else "（受阻/失败）"
        return f"Hermes 调用 {tool_name}{status_note}"
    if kind == "hermes.worker_spawned":
        return f"{label} 运行中"
    if kind == "hermes.worker_completed":
        return f"{label} 已完成{step_suffix}"
    if kind == "hermes.worker_failed":
        return f"{label} 失败{step_suffix}" + (f" · {err_reason}" if err_reason else "")
    if kind == "hermes.worker_timed_out":
        return f"{label} 超时{step_suffix}" + (f" · {err_reason}" if err_reason else "")
    if kind == "hermes.worker_cancelled":
        return f"{label} 已取消（{err_reason}）" if err_reason else f"{label} 已取消"
    if kind == "hermes.worker_promoted":
        return f"{label} 变更已合入"
    if kind == "hermes.worker_promotion_rejected":
        return f"{label} 合入被拦截"
    if (
        kind == "run.status_changed"
        and payload.get("to") == "paused"
        and isinstance(payload.get("reason"), str)
        and payload["reason"].strip()
    ):
        pause_reason = _scrub_worker_text(payload["reason"], max_chars=80)
        return f"编排已中断（{pause_reason}）"
    return None


def _build_run_progress(
    snap: dict[str, Any],
    events: list[RunEvent],
    dag_nodes: list[dict[str, Any]],
    run_dir: Path,
    hermes_workers: Sequence[Mapping[str, Any]] = (),
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    publications = {
        "spec.saved": ("spec", "GoalSpec", "spec_id"),
        "design.saved": ("design", "DesignSpec", "design_id"),
        "plan.saved": ("plan", "任务计划", "plan_id"),
    }
    milestones = {
        "run.created", "intake.triaged", "spec.clarified", "approval.recorded",
        "graph.node_started", "graph.node_finished", "graph.paused", "graph.failed",
        "graph.finished", "run.status_changed", "run.workflow_promoted", "task.requeued",
        "task.blocked", "task.accepted", "task.accepted_with_risk",
        "spec.clarification_note", "spec.resynthesized", "spec.resynthesis_failed",
        "run.revision_requested",
        "run.reopened", "task.ephemeral_artifacts_cleaned", "task.diff_gate_rejected",
        "task.escape_hatch_rejected", "task.review_deferred",
        "task.deferred_review_passed", "review.verdict_verified",
        "review.repro_rechecked", "review.repro_commands_cleared",
        "product.verified",
        "post_dag.repro_rechecked", "post_dag.repair_turn_completed",
        "post_dag.repair_applied", "post_dag.repair_rejected",
        "hermes.plan_updated",
        "hermes.tool_called",
        "hermes.worker_spawned", "hermes.worker_completed",
        "hermes.worker_failed", "hermes.worker_timed_out",
        "hermes.worker_cancelled", "hermes.worker_promoted",
        "hermes.worker_promotion_rejected",
    }
    worker_roles = {
        str(w["worker_id"]): str(w["role"])
        for w in hermes_workers
        if isinstance(w.get("worker_id"), str) and isinstance(w.get("role"), str)
    }
    tasks = {node["task_id"]: node for node in dag_nodes}
    attempts: dict[str, tuple[int, int]] = {}
    last_publication: dict[str, str] = {}
    outputs: dict[str, dict[str, Any]] = {}
    recent = None
    for event in events:
        kind = event.event_type
        payload = event.payload
        raw_node = payload.get("node")
        raw_task_id = payload.get("task_id")
        raw_to = payload.get("to")
        entry = {
            "event_seq": event.event_seq,
            "created_at": event.created_at.isoformat(),
            "event_type": kind,
            "node": raw_node if isinstance(raw_node, str) else None,
            "task_id": raw_task_id if isinstance(raw_task_id, str) else None,
            "to": raw_to if isinstance(raw_to, str) else None,
        }
        output = None
        if kind in publications:
            category, label, id_field = publications[kind]
            version = payload.get("version")
            fingerprint = payload.get("content_hash")
            artifact_id = payload.get(id_field)
            if not fingerprint or not artifact_id or version is None:
                continue
            key = f"{category}:{artifact_id}:{version}:{fingerprint}"
            if last_publication.get(category) == key:
                continue
            last_publication[category] = key
            outputs.pop(key, None)
            artifact = snap[category]
            current = artifact is not None and artifact.content_hash == fingerprint
            summary = f"{label} v{version} 已就绪"
            if category == "spec" and current:
                summary += f"，{artifact.goal}"
            elif category == "plan" and isinstance(payload.get("task_count"), int):
                summary += f"，包含 {payload['task_count']} 个任务"
            elif category == "design" and isinstance(payload.get("module_count"), int):
                summary += f"，包含 {payload['module_count']} 个模块"
            output = {
                "key": key, "kind": category, "artifact_id": artifact_id,
                "version": version, "content_hash": fingerprint, "current": current,
                "summary": summary,
            }
        elif kind == "product.verified":
            passed = bool(payload.get("passed", False))
            failures = payload.get("failures")
            failure_count = len(failures) if isinstance(failures, list) else 0
            summary = (
                "产品端到端验证通过"
                if passed
                else f"产品端到端验证未通过（{failure_count} 项失败）"
            )
            output = {
                "key": f"verification:product:{event.event_seq}",
                "kind": "verification",
                "artifact_id": "product",
                "version": None,
                "current": False,
                "detail_available": False,
                "summary": summary,
            }
        elif kind == "task.leased":
            task_id, lease, attempt = (
                payload.get("task_id"), payload.get("lease_generation"), payload.get("attempt")
            )
            if isinstance(task_id, str) and isinstance(lease, int) and isinstance(attempt, int):
                attempts[task_id] = (lease, attempt)
        elif kind in {"task.verifying", "review.verdict_recorded", "check.command_completed"}:
            task_id = payload.get("task_id")
            if not isinstance(task_id, str) or task_id not in tasks:
                continue
            task = tasks[task_id]
            category = "execution" if kind == "task.verifying" else "verification"
            lease, leased_attempt = attempts.get(task_id, (None, None))
            attempt = payload.get("attempt")
            if attempt is None and lease == payload.get("lease_generation"):
                attempt = leased_attempt
            folder = run_dir / "artifacts" / task_id / f"attempt-{attempt}"
            detail_available = False
            if kind == "task.verifying":
                diff = folder / "diff.patch"
                if not attempt or not diff.is_file() or not diff.stat().st_size:
                    continue
                key = f"execution:{task_id}:{attempt}"
                summary = f"{task_id} 第 {attempt} 次执行的代码变更已就绪"
                detail_available = True
            else:
                key = f"verification:{event.event_seq}"
                name = "独立复核" if kind == "review.verdict_recorded" else payload.get("check_id")
                if not name or not isinstance(payload.get("passed"), bool):
                    continue
                result = "通过" if payload.get("passed") is True else "未通过"
                summary = f"{task_id} · {name} · {result}"
                if attempt and folder.is_dir():
                    detail_available = (
                        any(folder.glob("verdict-cycle-*.json"))
                        if kind == "review.verdict_recorded"
                        else (folder / f"check-{name}.log").is_file()
                    )
            output = {
                "key": key, "kind": category, "artifact_id": task_id,
                "version": attempt, "current": detail_available and attempt == task["attempt"],
                "detail_available": detail_available, "summary": summary,
            }
        if output and output["key"] not in outputs:
            outputs[output["key"]] = entry | output
            recent = entry | {"summary": output["summary"]}
        elif not output and kind in milestones:
            if kind == "run.status_changed" and payload.get("from") == payload.get("to"):
                continue
            hermes_summary = _hermes_progress_summary(
                kind, payload, actor=event.actor, worker_roles=worker_roles
            )
            recent = entry | {"summary": hermes_summary} if hermes_summary else entry
    return recent, list(reversed(outputs.values()))

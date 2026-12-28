"""Deterministic event-sourced projection and demo seeding for the Ariadne Web Console."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import stat
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Any, TypedDict

from pydantic import ValidationError

from olympus.core.contracts import (
    ApprovalTarget,
    BudgetLedger,
    BudgetPolicy,
    ChallengeItem,
    CritiqueNote,
    CritiqueSeverity,
    DeliberationSummary,
    DesignSpec,
    DirectionDecision,
    FourAgentDeliberation,
    GoalSpec,
    OptionRevision,
    ProviderTimeoutRetry,
    ReviewVerdict,
    RouteOption,
    RunEvent,
    RunStatus,
    TaskNode,
    TaskPlan,
    TaskStatus,
    canonical_critique_note_id,
    critique_note_content_tag,
    normalize_critique_note_ids,
    pending_blocking_challenge_ids,
)
from olympus.core.dag import compute_dispatchable_tasks
from olympus.core.host_exec_policy import redact_secrets
from olympus.core.store import NotFoundError, RunStore
from olympus.core.verification_contracts import (
    VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED,
    VERIFICATION_EVENT_FAST_CHECK_COMPLETED,
    VERIFICATION_EVENT_ROUND_COMPLETED,
    VERIFICATION_EVENT_ROUND_STARTED,
    VERIFICATION_EVENT_SPEC_FROZEN,
    VERIFICATION_EVENT_STOP_LOSS_ESCALATED,
)
from olympus.graph import load_workflow
from olympus.graph.progress import (
    GATE_SPECS,
    PANTHEON_SEATS,
    build_workflow_view,
    classify_run_board,
    is_blueprint_completed,
)
from olympus.harness.activity import tool_output_status
from olympus.harness.receipt import build_turn_receipt
from olympus.stages.align import clarification_note_states, has_pending_resynthesis
from olympus.stages.common import default_artifacts_root
from olympus.stages.deliberation import DesignDeliberationState
from olympus.web.approval_review import (
    APPROVAL_ARTIFACTS,
    ApprovalReview,
    ReviewSection,
    compare_approval_review,
    design_review_sections,
    expand_candidate_review,
    goal_review_sections,
    plan_review_sections,
)
from olympus.web.deliberation_theater import build_deliberation_theater
from olympus.web.schemas import TurnReceipt

_LOGGER = logging.getLogger(__name__)

# Log rules such as "===== test session starts =====" or "____ test_x ____" carry no signal.
_NOISE_LINE = re.compile(r"[=\-_*·~]{4,}(?:.*[=\-_*·~]{4,})?")

_TOOL_STATUSES = ("ok", "error", "denied")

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


class TaskBlocker(TypedDict):
    task_id: str
    headline: str
    detail: str
    affected_task_ids: list[str]
    actions: list[str]


def _compute_dag_layers_and_critical_path(
    tasks: list[TaskNode],
) -> tuple[dict[str, int], set[str], set[tuple[str, str]]]:
    """Assign topological layers and highlight critical/blocking path edges."""
    by_id = {t.task_id: t for t in tasks}
    layers: dict[str, int] = {}

    def get_layer(tid: str, visiting: set[str]) -> int:
        if tid in layers:
            return layers[tid]
        if tid in visiting or tid not in by_id:
            return 0
        visiting.add(tid)
        node = by_id[tid]
        dep_layers = [get_layer(dep, visiting) for dep in node.depends_on if dep in by_id]
        visiting.remove(tid)
        layer = (max(dep_layers) + 1) if dep_layers else 0
        layers[tid] = layer
        return layer

    for t in tasks:
        get_layer(t.task_id, set())

    # Compute longest path weights favoring blocked/running/unaccepted chains
    dist: dict[str, int] = {}
    parent: dict[str, str | None] = {}
    ordered = sorted(tasks, key=lambda item: (layers.get(item.task_id, 0), item.task_id))
    for t in ordered:
        weight = 2 if t.status in (TaskStatus.BLOCKED, TaskStatus.FAILED, TaskStatus.RUNNING) else 1
        best_prev: str | None = None
        best_score = -1
        for dep in t.depends_on:
            if dep in dist and dist[dep] > best_score:
                best_score = dist[dep]
                best_prev = dep
        dist[t.task_id] = (best_score if best_score >= 0 else 0) + weight
        parent[t.task_id] = best_prev

    crit_nodes: set[str] = set()
    crit_edges: set[tuple[str, str]] = set()
    if ordered:
        end_node = max(ordered, key=lambda item: (dist.get(item.task_id, 0), layers[item.task_id]))
        cur: str | None = end_node.task_id
        while cur is not None:
            crit_nodes.add(cur)
            prv = parent.get(cur)
            if prv is not None:
                crit_edges.add((prv, cur))
            cur = prv

    return layers, crit_nodes, crit_edges


def _parse_tool_trace_line(raw_line: str) -> dict[str, Any] | None:
    """Normalize one worker trace line into a tool step, or None for non-tool lines."""
    try:
        entry = json.loads(raw_line)
    except (TypeError, ValueError):
        return None
    if not isinstance(entry, dict) or entry.get("event") not in ("tool_call", "tool_end"):
        return None
    return _tool_trace_step(entry)


def _tool_trace_step(entry: dict[str, Any]) -> dict[str, Any]:
    status = str(entry.get("status") or "")
    if status not in _TOOL_STATUSES:
        if entry.get("denied"):
            status = "denied"
        elif entry.get("is_error"):
            status = "error"
        else:
            status = "ok"
    arguments = entry.get("arguments")
    if not isinstance(arguments, dict):
        arguments = {}
    target = (
        entry.get("target") or entry.get("path") or entry.get("command")
        or arguments.get("path") or arguments.get("command") or arguments.get("pattern") or ""
    )
    step = entry.get("step")
    duration = entry.get("duration_ms")
    return {
        "step": step if type(step) is int else 0,
        "tool": str(entry.get("tool") or "unknown"),
        "target": str(target)[:160],
        "status": status,
        "is_error": status != "ok",
        "duration_ms": duration if type(duration) is int else 0,
        "output_preview": str(entry.get("output") or "")[:240],
    }


def _legacy_tool_trace_steps(raw_line: str) -> list[dict[str, Any]]:
    try:
        entry = json.loads(raw_line)
    except ValueError:
        return []
    if not isinstance(entry, dict):
        return []
    calls, outputs = entry.get("tool_calls"), entry.get("tool_outputs")
    if not isinstance(calls, list) or not isinstance(outputs, list):
        return []
    calls_by_id = {
        call["id"]: call for call in calls
        if isinstance(call, dict) and isinstance(call.get("id"), str)
    }
    steps = []
    for result in outputs:
        if not isinstance(result, dict) or not isinstance(result.get("id"), str):
            continue
        call = calls_by_id.get(result["id"], {})
        tool = str(call.get("name") or result.get("name") or "unknown")
        output = str(result.get("output") or "")
        steps.append(_tool_trace_step({
            "step": entry.get("step"),
            "tool": tool,
            "arguments": call.get("arguments"),
            "status": tool_output_status(tool, output),
            "output": output,
        }))
    return steps


def _read_task_artifacts(
    run_dir: Path,
    task: TaskNode,
    *,
    attempt: int | None = None,
) -> dict[str, Any]:
    """Load recorded diff, command check logs, review verdicts, manifest and worker trace."""
    task_art_root = run_dir / "artifacts" / task.task_id
    attempt_idx = attempt if attempt is not None else max(1, task.attempt)
    art_dir = task_art_root / f"attempt-{attempt_idx}"
    if attempt is None and not art_dir.exists() and task_art_root.exists():
        candidates = sorted(task_art_root.glob("attempt-*"))
        if candidates:
            art_dir = candidates[-1]

    def readable(path: Path) -> bool:
        return path.is_file() and (attempt is None or not path.is_symlink())

    diff_text = ""
    diff_path = art_dir / "diff.patch"
    if readable(diff_path):
        diff_text = diff_path.read_text(encoding="utf-8", errors="replace")[:8000]

    manifest_md = ""
    manifest_path = art_dir / "MANIFEST.md"
    if readable(manifest_path):
        manifest_md = manifest_path.read_text(encoding="utf-8", errors="replace")[:12000]

    check_logs: dict[str, str] = {}
    if art_dir.exists():
        for log_file in sorted(art_dir.glob("check-*.log")):
            if not readable(log_file):
                continue
            check_logs[log_file.stem.removeprefix("check-")] = log_file.read_text(
                encoding="utf-8", errors="replace"
            )[:4000]

    verdicts: list[dict[str, Any]] = []
    if art_dir.exists():
        for v_file in sorted(art_dir.glob("verdict-cycle-*.json")):
            if not readable(v_file):
                continue
            try:
                verdicts.append(json.loads(v_file.read_text(encoding="utf-8")))
            except Exception:
                continue

    tool_calls: list[dict[str, Any]] = []
    trace_file = art_dir / "worker.jsonl"
    if attempt is None and readable(trace_file):
        with trace_file.open(encoding="utf-8", errors="replace") as trace:
            for raw_line in trace:
                step = _parse_tool_trace_line(raw_line)
                if step is not None:
                    tool_calls.append(step)
                elif '"tool_outputs"' in raw_line:
                    tool_calls.extend(_legacy_tool_trace_steps(raw_line))
                if len(tool_calls) >= 40:
                    break

    return {
        "attempt_dir": str(art_dir) if art_dir.exists() else None,
        "diff_patch": diff_text,
        "check_logs": check_logs,
        "verdicts": verdicts,
        "tool_calls": tool_calls[:40],
        "manifest_md": manifest_md,
    }


def _diff_line_stats(diff_text: str) -> tuple[int, int]:
    """Count added/removed patch lines; the +++/--- file headers are not content."""
    added = 0
    removed = 0
    for line in diff_text.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def _tail_lines(text: str, *, limit: int = 4) -> list[str]:
    """Return the clean tail of a check log: the command line plus the last lines."""
    meaningful = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not _NOISE_LINE.fullmatch(line.strip())
    ]
    if not meaningful:
        return []
    command = next((line for line in meaningful if line.startswith("$ ")), None)
    tail = meaningful[-3:]
    if command is not None and command not in tail:
        tail = [command, *tail]
    return tail[-limit:]


def _synthesize_tool_stream(task: TaskNode) -> list[dict[str, Any]]:
    """Build contextual tool steps for tasks that carry no recorded worker trace."""
    if task.status in (TaskStatus.WAITING, TaskStatus.CANCELLED):
        return []
    read_target = task.write_scope[0] if task.write_scope else "README.md"
    write_target = task.write_scope[0] if task.write_scope else f"src/{task.task_id.lower()}.py"
    command = next((c.command for c in task.acceptance_checks if c.command), "pytest -q")
    failed = task.status in (TaskStatus.BLOCKED, TaskStatus.FAILED)
    attempt = max(1, task.attempt)
    return [
        {
            "tool": "read_file",
            "target": read_target,
            "status": "ok",
            "duration_ms": 320 + 40 * attempt,
        },
        {
            "tool": "edit_file",
            "target": write_target,
            "status": "ok",
            "duration_ms": 1180 + 120 * attempt,
        },
        {
            "tool": "run_bash",
            "target": command,
            "status": "error" if failed else "ok",
            "duration_ms": 2140 + 90 * attempt,
        },
    ]


def _build_subagent_stream(task: TaskNode, art: dict[str, Any]) -> list[dict[str, Any]]:
    """Compact tool events for the dock, strictly from the recorded worker trace."""
    recorded = art.get("tool_calls") or []
    return [
        {
            "tool": str(call.get("tool") or "unknown"),
            "target": str(call.get("target") or ""),
            "status": str(call.get("status") or "ok"),
            "duration_ms": int(call.get("duration_ms") or 0),
        }
        for call in recorded[:8]
    ]


def _build_terminal_lines(
    task: TaskNode,
    art: dict[str, Any],
    *,
    blueprint_completed: bool = False,
    unmet_deps: list[str] | None = None,
) -> list[str]:
    """Up to four clean lines for the dock's mini terminal."""
    for log_text in (art.get("check_logs") or {}).values():
        lines = _tail_lines(str(log_text))
        if lines:
            return lines
    if task.last_error:
        error_lines = [line.strip() for line in task.last_error.splitlines() if line.strip()]
        if error_lines:
            return error_lines[-4:]
    if task.status == TaskStatus.ACCEPTED:
        command = next((c.command for c in task.acceptance_checks if c.command), "pytest -q")
        return [f"$ {command}", "全部检查通过", "Argus 冷启动独立复核通过"]
    if task.status in (TaskStatus.RUNNING, TaskStatus.VERIFYING):
        command = next((c.command for c in task.acceptance_checks if c.command), "pytest -q")
        return [f"$ {command}", "执行中，等待命令门禁输出…"]
    if task.accepted_risk_reason:
        return ["⚠ 未验证 · 人工接受风险放行", task.accepted_risk_reason]
    if task.status == TaskStatus.READY:
        return ["◷ 任务已就绪，等待调度器认领"]
    if task.status == TaskStatus.WAITING:
        if blueprint_completed:
            return ["✓ 已冻结于 TaskPlan", "当前工作流止步于计划阶段，未启动代码执行"]
        if unmet_deps:
            return [f"◷ 等待前置产物解锁：{', '.join(unmet_deps)}"]
        return ["◷ 无前置依赖阻塞，等待调度器认领"]
    return ["◷ 等待执行"]


def _receipt_events(
    stream: list[dict[str, Any]],
    *,
    input_tokens: int,
    output_tokens: int,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [
        {
            "kind": "llm",
            "calls": 1,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
    ]
    for step in stream:
        events.append(
            {
                "kind": "tool_end",
                "tool": step["tool"],
                "is_error": step["status"] == "error",
                "duration_ms": step["duration_ms"],
            }
        )
    return events


def _build_receipt(
    task: TaskNode,
    stream: list[dict[str, Any]],
    art: dict[str, Any],
    *,
    order: int,
) -> dict[str, Any]:
    """Deterministic receipt for a task whose turn.receipt event was never recorded."""
    added, removed = _diff_line_stats(str(art.get("diff_patch") or ""))
    checks_total = len(task.acceptance_checks)
    checks_passed = sum(1 for check in task.acceptance_checks if check.passed)
    return build_turn_receipt(
        turn_id=f"turn-{task.task_id.lower()}-a{max(1, task.attempt)}",
        actor=f"hephaestus:{task.task_id}",
        task_id=task.task_id,
        events=_receipt_events(
            stream,
            input_tokens=2480 + 140 * order,
            output_tokens=560 + 40 * order,
        ),
        diff_lines=(added, removed),
        checks_passed=checks_passed,
        checks_total=checks_total,
    )


def _synthesize_manifest_md(
    task: TaskNode,
    art: dict[str, Any],
    receipt: dict[str, Any],
) -> str:
    """Clean Markdown summary used when an attempt has no recorded MANIFEST.md."""
    added, removed = _diff_line_stats(str(art.get("diff_patch") or ""))
    checks_total = len(task.acceptance_checks)
    checks_passed = sum(1 for check in task.acceptance_checks if check.passed)
    if task.status == TaskStatus.ACCEPTED:
        outcome = "accepted"
    elif task.status in (TaskStatus.BLOCKED, TaskStatus.FAILED):
        outcome = "checks_failed"
    else:
        outcome = "in_progress"
    lines = [
        f"# MANIFEST — {task.task_id} (attempt {max(1, task.attempt)})",
        "",
        f"- Task: {task.task_id} — {task.title}",
        f"- Outcome: {outcome}",
        f"- Task status: {task.status.value}",
        f"- Review cycle: {task.review_cycle}",
        f"- Checks: {checks_passed}/{checks_total} passed",
        f"- Diff: +{added}/-{removed} lines",
        f"- Turn: {receipt.get('turn_id', '(none)')}",
        f"- Receipt: {receipt.get('one_line', '(none)')}",
        "",
        "## Objective",
        "",
        task.objective,
        "",
        "## Write scope",
        "",
    ]
    lines.extend(f"- {path}" for path in task.write_scope)
    lines.extend(["", "## Acceptance checks", ""])
    for check in task.acceptance_checks:
        state = "passed" if check.passed else "not passed"
        lines.append(f"- {check.id} ({check.kind.value}): {state} — {check.description}")
    lines.append("")
    return "\n".join(lines)


_PIPELINE_STAGES: tuple[tuple[str, str], ...] = (
    ("align", "要求"),
    ("design", "设计"),
    ("plan", "分解"),
    ("execute", "执行"),
    ("verify", "验收"),
)

_GRAPH_PHASE_TO_PIPELINE_STAGE: dict[str, str] = {
    "align": "align",
    "explore": "align",
    "reproduce": "align",
    "design": "design",
    "architect": "design",
    "plan": "plan",
    "execute": "execute",
    "build": "execute",
    "hygiene": "execute",
    "review": "execute",
    "interrogate": "execute",
    "verify": "verify",
}


def _stage_pipeline_from_workflow_view(
    workflow_view: dict[str, Any],
) -> list[dict[str, str]] | None:
    """Derive 5-pill stage pipeline from declared graph node phases and statuses."""
    graph_desc = workflow_view.get("graph")
    raw_nodes = graph_desc.get("nodes") if isinstance(graph_desc, dict) else None
    node_statuses = workflow_view.get("node_statuses")
    if not isinstance(raw_nodes, list) or not isinstance(node_statuses, dict):
        return None

    stage_nodes: dict[str, list[str]] = {}
    for node in raw_nodes:
        if not isinstance(node, dict):
            continue
        raw_phase = node.get("phase")
        node_name = node.get("name")
        if not isinstance(raw_phase, str) or not isinstance(node_name, str):
            continue
        mapped_stage = _GRAPH_PHASE_TO_PIPELINE_STAGE.get(raw_phase.strip().lower())
        if mapped_stage is not None:
            stage_nodes.setdefault(mapped_stage, []).append(node_name)

    if not stage_nodes:
        return None

    pipeline: list[dict[str, str]] = []
    for stage_id, label in _PIPELINE_STAGES:
        nodes_in_stage = stage_nodes.get(stage_id)
        if not nodes_in_stage:
            stage_status = "skipped"
        else:
            phase_statuses = [str(node_statuses.get(name, "pending")) for name in nodes_in_stage]
            if any(st == "running" for st in phase_statuses):
                stage_status = "active"
            elif any(st in ("paused", "failed", "error") for st in phase_statuses):
                stage_status = "blocked"
            elif all(st == "skipped" for st in phase_statuses):
                stage_status = "skipped"
            elif all(st in ("completed", "skipped") for st in phase_statuses):
                stage_status = "done"
            elif any(st == "completed" for st in phase_statuses):
                stage_status = "active"
            else:
                stage_status = "pending"
        pipeline.append({"id": stage_id, "label": label, "status": stage_status})
    return pipeline


def _build_stage_pipeline(
    snap: dict[str, Any],
    spec_approved: bool,
    plan_approved: bool,
    design_approved: bool = False,
    *,
    stop_after: str | None = None,
    workflow_view: dict[str, Any] | None = None,
    post_dag: Mapping[str, Any] | None = None,
    verification_passed: bool = False,
) -> list[dict[str, str]]:
    spec: GoalSpec | None = snap["spec"]
    design: DesignSpec | None = snap.get("design")
    plan: TaskPlan | None = snap["plan"]
    status: RunStatus = snap["status"]
    if spec is None and design is None and plan is None and isinstance(workflow_view, dict):
        graph_pipeline = _stage_pipeline_from_workflow_view(workflow_view)
        if graph_pipeline is not None:
            return graph_pipeline
    tasks = plan.tasks if plan else []
    workflow_stop = stop_after
    if workflow_stop is None:
        try:
            workflow_stop = load_workflow(
                str(snap.get("workflow_name") or "product_blueprint")
            ).stop_after
        except Exception:  # noqa: BLE001 - fallback for legacy/unknown workflows
            workflow_stop = "execute"

    align_state = (
        "done"
        if spec_approved or (spec is None and design is not None)
        else ("active" if spec is not None else "pending")
    )
    design_state = (
        "done"
        if design_approved or plan_approved
        else ("active" if design is not None or spec_approved else "pending")
    )
    plan_state = (
        "done"
        if plan_approved
        else (
            "active"
            if plan is not None and (spec_approved or design_approved)
            else "pending"
        )
    )

    all_accepted = bool(tasks) and all(
        t.status in (TaskStatus.ACCEPTED, TaskStatus.CANCELLED) for t in tasks
    )
    any_blocked = any(t.status in (TaskStatus.BLOCKED, TaskStatus.FAILED) for t in tasks)

    if all_accepted and status == RunStatus.COMPLETED:
        exec_state = "done"
        verify_state = "done"
    elif status == RunStatus.COMPLETED and workflow_stop == "plan" and plan_approved:
        exec_state = "skipped"
        verify_state = "skipped"
    elif status == RunStatus.COMPLETED and workflow_stop == "design" and design_approved:
        plan_state = "skipped"
        exec_state = "skipped"
        verify_state = "skipped"
    elif status == RunStatus.COMPLETED and workflow_stop == "goal" and spec_approved:
        design_state = "skipped"
        plan_state = "skipped"
        exec_state = "skipped"
        verify_state = "skipped"
    elif plan_approved:
        executing = status == RunStatus.RUNNING or (
            status == RunStatus.PAUSED
            and any(t.status in (TaskStatus.RUNNING, TaskStatus.VERIFYING) for t in tasks)
        )
        exec_state = "blocked" if any_blocked and not executing else "active"
        verify_state = (
            "active" if any(t.status == TaskStatus.ACCEPTED for t in tasks) else "pending"
        )
    else:
        exec_state = "pending"
        verify_state = "pending"

    raw_node_statuses = (
        workflow_view.get("node_statuses") if isinstance(workflow_view, dict) else None
    )
    node_statuses: dict[str, Any] = (
        raw_node_statuses if isinstance(raw_node_statuses, dict) else {}
    )
    if (
        exec_state == "pending"
        and str(node_statuses.get("execute") or "").strip().lower() in _ACTIVE_NODE_STATUSES
    ):
        exec_state = "active"
    if (
        verify_state == "pending"
        and str(node_statuses.get("verify") or "").strip().lower() in _ACTIVE_NODE_STATUSES
    ):
        verify_state = "active"

    post_dag_status_str = (
        str(post_dag.get("status") or "").strip().lower()
        if isinstance(post_dag, Mapping)
        else ""
    )
    if verification_passed or post_dag_status_str == "passed":
        verify_state = "done"
        if exec_state in ("pending", "active") and (all_accepted or not tasks):
            exec_state = "done"
    elif post_dag_status_str == "verifying" and verify_state == "pending":
        verify_state = "active"
    elif post_dag_status_str in ("repairing", "failed") and verify_state in ("pending", "active"):
        verify_state = "blocked"

    return [
        {"id": "align", "label": "要求", "status": align_state},
        {"id": "design", "label": "设计", "status": design_state},
        {"id": "plan", "label": "分解", "status": plan_state},
        {"id": "execute", "label": "执行", "status": exec_state},
        {"id": "verify", "label": "验收", "status": verify_state},
    ]


def _build_swimlanes(
    tasks: list[TaskNode],
    events: list[RunEvent],
) -> list[dict[str, Any]]:
    """Build chronological agent execution lanes from tasks and append-only events."""
    lanes_by_actor: dict[str, list[dict[str, Any]]] = {}

    # Check if events carry explicit lane assignments (e.g., Hephaestus-1, Hephaestus-2, Momus)
    explicit_items = [e for e in events if e.event_type == "agent.swimlane" and "lane" in e.payload]
    if explicit_items:
        for ev in explicit_items:
            lane_name = str(ev.payload["lane"])
            lanes_by_actor.setdefault(lane_name, []).append(
                {
                    "id": str(ev.payload.get("item_id", ev.event_id)),
                    "task_id": ev.payload.get("task_id"),
                    "label": str(ev.payload.get("label", ev.payload.get("task_id", ""))),
                    "status": str(ev.payload.get("status", "accepted")),
                    "attempts": int(ev.payload.get("attempts", 1)),
                    "summary": str(ev.payload.get("summary", "")),
                    "actor": lane_name,
                }
            )
    else:
        for idx, t in enumerate(tasks):
            if t.status == TaskStatus.WAITING and t.attempt == 0:
                continue
            worker_lane = f"Hephaestus-{(idx % 2) + 1}"
            suffix = f" ×{t.attempt}" if t.attempt > 1 else ""
            status_text = "运行中" if t.status == TaskStatus.RUNNING else ""
            label = f"{t.task_id}{suffix}" + (f" {status_text}" if status_text else "")
            lanes_by_actor.setdefault(worker_lane, []).append(
                {
                    "id": f"lane-{t.task_id}",
                    "task_id": t.task_id,
                    "label": label.strip(),
                    "status": t.status.value,
                    "attempts": max(1, t.attempt),
                    "summary": t.objective,
                    "actor": worker_lane,
                }
            )
        # Add Argus / Momus review lane if any task reached verification/review/rework
        reviewed = [t for t in tasks if t.attempt > 0 or t.review_cycle > 0]
        if reviewed:
            lanes_by_actor["Argus / Momus"] = [
                {
                    "id": f"review-{t.task_id}",
                    "task_id": t.task_id,
                    "label": f"审查 {t.task_id}",
                    "status": (
                        "accepted"
                        if t.status == TaskStatus.ACCEPTED
                        else ("blocked" if t.status == TaskStatus.BLOCKED else "running")
                    ),
                    "attempts": max(1, t.review_cycle),
                    "summary": t.last_error or "冷启动独立审查通过",
                    "actor": "Argus / Momus",
                }
                for t in reviewed[:4]
            ]

    return [{"actor": actor, "items": items} for actor, items in lanes_by_actor.items()]


def _build_traceability_matrix(
    spec: GoalSpec | None,
    tasks: list[TaskNode],
    design: DesignSpec | None = None,
    *,
    delivery_acceptance: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build Requirement x DesignModule x Task x Verification Status rows."""
    if spec is None and design is None:
        return []

    if spec is not None:
        req_entries = [
            (
                req.id,
                req.description,
                req.source_ref or "REQ-Baseline",
                req.acceptance_criteria,
            )
            for req in spec.requirements
        ]
    else:
        assert design is not None
        seen_reqs: list[str] = []
        for module in design.modules:
            for ref in module.requirement_refs:
                if ref not in seen_reqs:
                    seen_reqs.append(ref)
        req_entries = [
            (
                req_id,
                "直接输入 DesignSpec 关联模块："
                + ", ".join(m.name for m in design.modules if req_id in m.requirement_refs),
                "DesignSpec-Direct",
                [],
            )
            for req_id in seen_reqs
        ]

    rows: list[dict[str, Any]] = []
    for req_id, req_desc, req_source_ref, req_criteria in req_entries:
        covering = [t for t in tasks if req_id in t.requirement_refs]
        design_modules = [
            {"id": module.id, "name": module.name}
            for module in (design.modules if design is not None else [])
            if req_id in module.requirement_refs
        ]
        if spec is not None:
            criteria = [
                row for row in (delivery_acceptance or {}).get("criteria", [])
                if row["requirement_id"] == req_id
            ]
            if any(row["status"] == "failed" for row in criteria):
                v_status, v_label, evidence_note = "failed", "失败", "有验收条件失败"
            elif any(row["risk_accepted"] for row in criteria):
                v_status, v_label = "unverified_risk_accepted", "未验证 · 人工接受"
                evidence_note = next(row["reason"] for row in criteria if row["risk_accepted"])
            elif criteria and all(row["status"] == "passed" for row in criteria):
                v_status, v_label, evidence_note = "verified", "通过", "所有验收条件均已通过"
            else:
                v_status, v_label, evidence_note = "pending", "未验证", "缺少可核验的逐条验收结果"
        elif not covering:
            v_status = "pending"
            v_label = "待验证"
            evidence_note = "尚未分配执行任务"
        elif any(t.status in (TaskStatus.BLOCKED, TaskStatus.FAILED) for t in covering):
            v_status = "failed"
            v_label = "失败"
            failed_t = next(
                t for t in covering if t.status in (TaskStatus.BLOCKED, TaskStatus.FAILED)
            )
            evidence_note = failed_t.last_error or f"{failed_t.task_id} 验证未通过"
        elif all(t.status == TaskStatus.ACCEPTED for t in covering):
            risk_tasks = [t for t in covering if t.accepted_risk_reason]
            if risk_tasks:
                v_status = "unverified_risk_accepted"
                v_label = "未验证 · 人工接受"
                evidence_note = f"人工接受风险：{risk_tasks[0].accepted_risk_reason}"
            else:
                v_status = "verified"
                v_label = "已验证"
                evidence_note = "命令门禁 + Argus 独立复核通过"
        elif any(t.status in (TaskStatus.RUNNING, TaskStatus.VERIFYING) for t in covering):
            v_status = "running"
            v_label = "验证中"
            evidence_note = "正在隔离沙盒中执行或待复核"
        else:
            v_status = "pending"
            v_label = "待验证"
            evidence_note = "前置任务待完成：" + ", ".join(t.task_id for t in covering)

        rows.append(
            {
                "requirement_id": req_id,
                "description": req_desc,
                "source_ref": req_source_ref,
                "acceptance_criteria": req_criteria,
                "design_module_ids": [module["id"] for module in design_modules],
                "design_modules": design_modules,
                "task_ids": [t.task_id for t in covering],
                "verification_status": v_status,
                "verification_label": v_label,
                "evidence_note": evidence_note,
            }
        )
    return rows


def _safe_turn_receipt(payload: Any) -> dict[str, Any] | None:
    """Validate one recorded ``turn.receipt`` payload; drop malformed legacy rows."""
    if not isinstance(payload, Mapping):
        return None
    try:
        return TurnReceipt.model_validate(payload).model_dump(mode="json")
    except ValidationError:
        return None


def _receipt_tool_duration_ms(receipt: dict[str, Any] | None) -> int:
    """Sum real recorded tool durations from one turn receipt."""
    if not receipt:
        return 0
    tools = receipt.get("tools")
    if not isinstance(tools, list):
        return 0
    total = 0
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        duration = tool.get("duration_ms")
        if isinstance(duration, int) and not isinstance(duration, bool):
            total += max(0, duration)
    return total


def _receipt_tool_count(receipt: dict[str, Any] | None) -> int:
    if not receipt:
        return 0
    tools = receipt.get("tools")
    return len(tools) if isinstance(tools, list) else 0


def _stage_spans_ms(events: list[RunEvent]) -> dict[str, int]:
    """Real elapsed milliseconds per workflow node, from ISO event timestamps."""
    started: dict[str, datetime] = {}
    spans: dict[str, int] = {}
    for event in events:
        node = event.payload.get("node")
        if not isinstance(node, str):
            continue
        if event.event_type == "graph.node_started":
            started[node] = event.created_at
        elif event.event_type == "graph.node_finished":
            began = started.pop(node, None)
            if began is not None:
                elapsed = (event.created_at - began).total_seconds() * 1000
                spans[node] = max(0, int(elapsed))
    return spans


def _build_waterfall_turns(
    spec: GoalSpec | None,
    tasks: list[TaskNode],
    nodes_by_id: dict[str, dict[str, Any]],
    receipt_by_task: dict[str, dict[str, Any]],
    events: list[RunEvent],
    *,
    spec_approved: bool,
    post_dag: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Flatten real recorded turns into one chronological list.

    Every duration comes from a recorded ``turn.receipt`` tool trace or from
    ``graph.node_started`` -> ``graph.node_finished`` timestamps; nothing is
    synthesized. Offsets and widths scale by each turn's share of the real
    total duration, or fall back to even slots when no duration is recorded.
    """
    turns: list[dict[str, Any]] = []
    ordered = sorted(tasks, key=lambda item: (nodes_by_id[item.task_id]["layer"], item.task_id))
    executed = [task for task in ordered if task.attempt > 0]
    spans = _stage_spans_ms(events)

    receipts_by_actor: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.event_type == "turn.receipt":
            validated = _safe_turn_receipt(event.payload)
            if validated is not None:
                receipts_by_actor[event.actor] = validated

    def _actor_receipt(*prefixes: str) -> dict[str, Any] | None:
        found: dict[str, Any] | None = None
        for actor, payload in receipts_by_actor.items():
            if actor.split(":", 1)[0].strip().lower() in prefixes:
                found = payload
        return found

    def _add(
        *,
        turn_id: str,
        actor: str,
        task_id: str | None,
        title: str,
        status: str,
        summary: str,
        duration_ms: int,
        steps: int,
        receipt: dict[str, Any] | None,
        manifest_md: str,
    ) -> None:
        turns.append(
            {
                "turn_id": turn_id,
                "actor": actor,
                "task_id": task_id,
                "title": title,
                "status": status,
                "summary": summary,
                "duration_ms": max(0, duration_ms),
                "steps": max(0, steps),
                "offset_pct": 0.0,
                "width_pct": 0.0,
                "receipt": receipt,
                "manifest_md": manifest_md,
            }
        )

    align_receipt = _actor_receipt("align")
    if spec is not None or align_receipt is not None:
        align_duration = (
            _receipt_tool_duration_ms(align_receipt)
            if align_receipt is not None
            else spans.get("align", 0)
        )
        align_manifest = (
            "\n".join(
                [
                    f"# MANIFEST — Align ({spec.spec_id})",
                    "",
                    f"- Requirements: {len(spec.requirements)}",
                    f"- Open ambiguities: {len(spec.open_ambiguities)}",
                    f"- Blocking ambiguities: {len(spec.unresolved_blockers())}",
                    f"- Status: {spec.status.value}",
                    "",
                    "## Goal",
                    "",
                    spec.goal,
                    "",
                ]
            )
            if spec is not None
            else "# MANIFEST — Align"
        )
        _add(
            turn_id=str((align_receipt or {}).get("turn_id") or "turn-align-1"),
            actor="Align",
            task_id=None,
            title=f"需求对齐 · {spec.spec_id}" if spec is not None else "需求对齐",
            status=("accepted" if spec_approved else "running") if spec is not None else "accepted",
            summary=spec.goal
            if spec is not None
            else str((align_receipt or {}).get("one_line") or ""),
            duration_ms=align_duration,
            steps=_receipt_tool_count(align_receipt) or (len(spec.requirements) if spec else 1),
            receipt=align_receipt,
            manifest_md=align_manifest,
        )

    for prefix, actor, title, node_name in (
        ("design", "Athena", "白盒架构设计", "design"),
        ("orchestrate", "Orchestrate", "任务分解与计划", "plan"),
    ):
        receipt = _actor_receipt(prefix)
        if receipt is None and node_name not in spans:
            continue
        duration = _receipt_tool_duration_ms(receipt) or spans.get(node_name, 0)
        _add(
            turn_id=str((receipt or {}).get("turn_id") or f"turn-{prefix}"),
            actor=actor,
            task_id=None,
            title=title,
            status="accepted",
            summary=str((receipt or {}).get("one_line") or ""),
            duration_ms=duration,
            steps=_receipt_tool_count(receipt),
            receipt=receipt,
            manifest_md=f"# MANIFEST — {actor}",
        )

    for task in executed:
        node = nodes_by_id[task.task_id]
        receipt = receipt_by_task.get(task.task_id)
        stream = node["subagent_stream"]
        trace_duration = sum(int(step["duration_ms"]) for step in stream)
        duration = _receipt_tool_duration_ms(receipt) if receipt is not None else trace_duration
        error_lines = [
            line.strip() for line in (task.last_error or "").splitlines() if line.strip()
        ]
        _add(
            turn_id=str((receipt or {}).get("turn_id") or f"turn-{task.task_id.lower()}"),
            actor=str(node["executor"]),
            task_id=task.task_id,
            title=f"{task.task_id} · {task.title}",
            status=task.status.value,
            summary=(
                str(receipt.get("one_line"))
                if receipt is not None and receipt.get("one_line")
                else (error_lines[0] if error_lines else task.objective)
            ),
            duration_ms=duration,
            steps=_receipt_tool_count(receipt) if receipt is not None else len(stream),
            receipt=receipt,
            manifest_md=str(node["manifest_md"]),
        )

    momus_receipt = _actor_receipt("momus")
    if momus_receipt is not None:
        reviewed = next((task for task in ordered if task.review_cycle > 0), None)
        reviewed_id = reviewed.task_id if reviewed is not None else None
        _add(
            turn_id=str(momus_receipt.get("turn_id") or "turn-momus-1"),
            actor="Momus",
            task_id=reviewed_id,
            title=f"对抗式审查 · {reviewed_id}" if reviewed_id else "对抗式审查",
            status="accepted",
            summary=str(momus_receipt.get("one_line") or ""),
            duration_ms=_receipt_tool_duration_ms(momus_receipt) or spans.get("critic", 0),
            steps=_receipt_tool_count(momus_receipt),
            receipt=momus_receipt,
            manifest_md="\n".join(
                [
                    f"# MANIFEST — Momus ({reviewed_id or 'delivery'})",
                    "",
                    "- Perspective: QA / adversarial review",
                    "",
                    (reviewed.last_error or "") if reviewed is not None else "",
                    "",
                ]
            ),
        )

    post_dag_events = [
        event
        for event in events
        if event.event_type.startswith("post_dag.")
        or event.event_type == "product.verified"
        or (
            event.event_type == "review.verdict_recorded"
            and event.payload.get("task_id") == "post-dag"
        )
    ]
    argus_receipt = _actor_receipt("argus")
    if argus_receipt is not None or post_dag_events:
        if post_dag_events:
            elapsed = (
                post_dag_events[-1].created_at - post_dag_events[0].created_at
            ).total_seconds() * 1000
            duration = _receipt_tool_duration_ms(argus_receipt) or max(0, int(elapsed))
            steps = _receipt_tool_count(argus_receipt) or len(post_dag_events)
            title = "交付级独立复核 · Post-DAG"
            pd_status = post_dag["status"] if post_dag is not None else "verifying"
            latest_round_outcome = (
                post_dag["rounds"][-1]["outcome"]
                if post_dag is not None and post_dag["rounds"]
                else None
            )
            if pd_status == "passed":
                status = "accepted"
            elif pd_status == "paused":
                status = "paused"
            elif pd_status in ("failed", "awaiting_human") or latest_round_outcome in (
                "failed",
                "rejected",
            ):
                status = "blocked"
            else:
                status = "running"
        else:
            duration = _receipt_tool_duration_ms(argus_receipt)
            steps = _receipt_tool_count(argus_receipt)
            title = "冷启动独立复核 · 全量验收"
            status = "accepted"
        _add(
            turn_id=str((argus_receipt or {}).get("turn_id") or "turn-argus-1"),
            actor="Argus",
            task_id="post-dag" if post_dag_events else None,
            title=title,
            status=status,
            summary=(
                str(argus_receipt.get("one_line"))
                if argus_receipt is not None and argus_receipt.get("one_line")
                else "交付级产品验证与独立复核"
            ),
            duration_ms=duration,
            steps=steps,
            receipt=argus_receipt,
            manifest_md="# MANIFEST — Argus\n",
        )

    total_ms = sum(int(turn["duration_ms"]) for turn in turns)
    if turns and total_ms > 0:
        cursor = 0.0
        for turn in turns:
            offset = min(92.0, round(cursor / total_ms * 100.0, 1))
            width = max(
                6.0, min(100.0 - offset, round(turn["duration_ms"] / total_ms * 100.0, 1))
            )
            turn["offset_pct"] = offset
            turn["width_pct"] = width
            cursor += int(turn["duration_ms"])
    elif turns:
        slot = round(100.0 / len(turns), 1)
        for index, turn in enumerate(turns):
            offset = min(92.0, round(index * slot, 1))
            turn["offset_pct"] = offset
            turn["width_pct"] = max(6.0, min(100.0 - offset, slot))

    return turns


def read_recorded_attempt(
    run_dir: Path, plan: TaskPlan | None, task_id: str, attempt: int
) -> dict[str, Any] | None:
    task = next((task for task in plan.tasks if task.task_id == task_id), None) if plan else None
    root = (run_dir / "artifacts").resolve()
    target = (root / task_id / f"attempt-{attempt}").resolve()
    if task is None or attempt < 1 or not target.is_relative_to(root) or not target.is_dir():
        return None
    art = _read_task_artifacts(run_dir, task, attempt=attempt)
    return {name: art[name] for name in ("diff_patch", "manifest_md", "check_logs", "verdicts")}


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


_DYNAMIC_HERMES_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "hermes.plan_updated",
        "hermes.tool_called",
        "hermes.worker_spawned",
        "hermes.worker_completed",
        "hermes.worker_failed",
        "hermes.worker_timed_out",
        "hermes.worker_cancelled",
        "hermes.worker_promoted",
        "hermes.worker_promotion_rejected",
    }
)

_PLAN_PHASE_LABELS: dict[str, str] = {
    "discover": "探索",
    "implement": "实现",
    "verify": "验证",
    "other": "步骤",
}
_PLAN_PHASE_TO_ROLE: dict[str, str] = {
    "discover": "explorer",
    "implement": "builder",
    "verify": "verifier",
    "other": "builder",
}


def _parse_plan_steps_payload(raw_steps: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_steps, list):
        return []
    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_steps[:20]:
        if not isinstance(item, Mapping):
            continue
        raw_id = str(item.get("id") or "").strip()
        raw_label = _scrub_worker_text(str(item.get("label") or "").strip(), max_chars=160)
        if not raw_id or not raw_label or raw_id in seen_ids:
            continue
        seen_ids.add(raw_id)
        raw_phase = str(item.get("phase") or "implement").strip().lower()
        phase = raw_phase if raw_phase in _PLAN_PHASE_LABELS else "implement"
        raw_status = str(item.get("status") or "pending").strip().lower()
        status = (
            raw_status
            if raw_status in ("pending", "in_progress", "done", "skipped")
            else "pending"
        )
        raw_deps = item.get("depends_on")
        deps: list[str] = []
        if isinstance(raw_deps, list):
            for d in raw_deps[:10]:
                dep = str(d or "").strip()
                if dep and dep != raw_id and dep not in deps:
                    deps.append(dep)
        parsed.append(
            {
                "id": raw_id,
                "label": raw_label,
                "phase": phase,
                "status": status,
                "depends_on": deps,
            }
        )
    return parsed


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


def _settled_event_tokens(payload: Mapping[str, Any]) -> tuple[int, int, int]:
    if payload.get("unknown") is True:
        return (0, 0, 0)
    inp = max(0, int(payload.get("input_tokens") or 0))
    out = max(0, int(payload.get("output_tokens") or 0))
    cache_read = max(0, int(payload.get("cache_read_tokens") or 0))
    cache_write = max(0, int(payload.get("cache_write_tokens") or 0))
    return (inp, out, inp + out + cache_read + cache_write)


_HERMES_VERIFIER_ROUND_RE = re.compile(r"^hermes_verifier:round_(\d+)$", re.IGNORECASE)


def _classify_dynamic_actor_role(
    actor: str,
    payload: Mapping[str, Any],
    worker_roles: Mapping[str, str],
) -> str:
    raw = (actor or "").strip().lower()
    worker_id = payload.get("worker_id")
    if isinstance(worker_id, str) and worker_id in worker_roles:
        return "argus" if worker_roles[worker_id].lower() == "verifier" else "hephaestus"
    if raw.startswith("zeus"):
        return "zeus"
    if raw.startswith("hermes_verifier"):
        return "argus"
    if raw.startswith("hermes_worker:"):
        parts = raw.split(":")
        subrole = parts[1] if len(parts) >= 2 else ""
        return "argus" if subrole == "verifier" else "hephaestus"
    if raw == "hermes" or raw.startswith("hermes:"):
        return "hermes"
    if raw.startswith(("argus", "momus", "verifier")):
        return "argus"
    if raw.startswith(("hephaestus", "builder", "ops", "researcher", "worker")):
        return "hephaestus"
    return "hermes"


def _normalize_worker_graph_status(raw_status: str) -> str:
    norm = raw_status.strip().lower()
    if norm in ("running", "spawning", "queued", "pending", "created"):
        return "running"
    if norm == "completed":
        return "completed"
    if norm == "cancelled":
        return "cancelled"
    if norm in ("failed", "timed_out", "blocked"):
        return "failed"
    return "pending"


def _build_dynamic_execution_graph(
    *,
    run_id: str,
    title: str,
    raw_input: str,
    workflow_name: str,
    run_status: RunStatus,
    events: Sequence[RunEvent],
    hermes_workers: Sequence[Mapping[str, Any]],
    post_dag: Mapping[str, Any] | None,
    active_pause: Mapping[str, Any] | None,
    ledger: BudgetLedger,
    created_at: str,
) -> dict[str, Any] | None:
    is_dynamic = (
        run_id.startswith("orch-")
        or workflow_name == "hermes_orchestrator"
        or bool(hermes_workers)
        or any(ev.event_type in _DYNAMIC_HERMES_EVENT_TYPES for ev in events)
    )
    if not is_dynamic:
        return None

    worker_roles: dict[str, str] = {
        str(w["worker_id"]): str(w.get("role") or "builder")
        for w in hermes_workers
        if w.get("worker_id")
    }
    chronological_workers = sorted(
        hermes_workers,
        key=lambda item: (
            _iso_sort_timestamp(item.get("started_at")),
            str(item.get("worker_id") or ""),
        ),
    )
    impl_workers = [
        w for w in chronological_workers if str(w.get("role") or "").lower() != "verifier"
    ]
    verifier_workers = [
        w for w in chronological_workers if str(w.get("role") or "").lower() == "verifier"
    ]

    zeus_actions: list[dict[str, Any]] = []
    hermes_actions: list[dict[str, Any]] = []
    worker_actions: dict[str, list[dict[str, Any]]] = {}
    worker_event_tokens: dict[str, tuple[int, int, int, int]] = {}
    hermes_tool_calls = 0
    hermes_tool_duration_ms = 0

    role_stats: dict[str, dict[str, int]] = {
        "zeus": {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_ms": 0,
            "node_count": 1,
        },
        "hermes": {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_ms": 0,
            "node_count": 1,
        },
        "hephaestus": {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_ms": 0,
            "node_count": len(impl_workers),
        },
        "argus": {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_ms": 0,
            "node_count": 0,
        },
    }

    argus_rounds: dict[int, dict[str, Any]] = {}
    argus_round_tokens: dict[int, tuple[int, int, int, int]] = {}
    active_stop_loss_pause = bool(
        isinstance(active_pause, Mapping)
        and str(active_pause.get("pause_kind") or "").strip().lower() == "verification_stop_loss"
    )
    stop_loss_triggered = active_stop_loss_pause
    stop_loss_round: int | None = None
    latest_verdict: str | None = None
    latest_round = 0
    latest_argus_seq = 0
    latest_worker_spawn_seq = 0
    latest_plan_steps: list[dict[str, Any]] = []
    worker_spawn_plan_steps: dict[str, str] = {}
    benchmark_guard_state: dict[str, Any] | None = None
    hermes_first_ts: str | None = None
    hermes_last_ts: str | None = None
    zeus_first_ts: str | None = created_at
    zeus_last_ts: str | None = created_at

    def _add_action(target: list[dict[str, Any]], item: dict[str, Any]) -> None:
        if len(target) < 40:
            target.append(item)

    def _ensure_argus_round(round_num: int, ev_ts: str) -> dict[str, Any]:
        nonlocal latest_round
        r = max(1, round_num)
        latest_round = max(latest_round, r)
        entry = argus_rounds.get(r)
        if entry is None:
            entry = {
                "round_index": r,
                "max_rounds": 2,
                "status": "running",
                "verdict": None,
                "driver_name": None,
                "model": None,
                "blocking_count": 0,
                "advisory_count": 0,
                "unverified_count": 0,
                "duration_ms": None,
                "summary": "",
                "started_at": ev_ts,
                "finished_at": None,
                "actions": [],
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "step_count": 0,
                "tool_calls_count": 0,
            }
            argus_rounds[r] = entry
        return entry

    for ev in events:
        ev_ts = ev.created_at.isoformat()
        payload = ev.payload if isinstance(ev.payload, Mapping) else {}
        etype = ev.event_type

        if etype == "budget.settled":
            inp, out, tot = _settled_event_tokens(payload)
            bucket = _classify_dynamic_actor_role(ev.actor, payload, worker_roles)
            role_stats[bucket]["calls"] += 1
            role_stats[bucket]["input_tokens"] += inp
            role_stats[bucket]["output_tokens"] += out
            role_stats[bucket]["total_tokens"] += tot
            w_id = payload.get("worker_id")
            if not isinstance(w_id, str) and ev.actor.startswith("hermes_worker:"):
                parts = ev.actor.split(":")
                if len(parts) >= 3 and parts[2].strip():
                    w_id = parts[2].strip()
            if isinstance(w_id, str) and w_id:
                prev_calls, prev_in, prev_out, prev_tot = worker_event_tokens.get(
                    w_id, (0, 0, 0, 0)
                )
                worker_event_tokens[w_id] = (
                    prev_calls + 1,
                    prev_in + inp,
                    prev_out + out,
                    prev_tot + tot,
                )
            else:
                ver_match = _HERMES_VERIFIER_ROUND_RE.match((ev.actor or "").strip())
                if ver_match is not None:
                    vr_num = max(1, int(ver_match.group(1)))
                    prev_calls, prev_in, prev_out, prev_tot = argus_round_tokens.get(
                        vr_num, (0, 0, 0, 0)
                    )
                    argus_round_tokens[vr_num] = (
                        prev_calls + 1,
                        prev_in + inp,
                        prev_out + out,
                        prev_tot + tot,
                    )
            continue

        if etype in (
            "graph.input_recorded",
            "run.started",
            VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED,
        ):
            zeus_last_ts = ev_ts
            if etype == VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED and not active_stop_loss_pause:
                stop_loss_triggered = False
            detail = _scrub_worker_text(
                str(payload.get("raw_input") or payload.get("reason") or title),
                max_chars=180,
            )
            label = (
                "解锁额外验货轮次"
                if etype == VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED
                else "Zeus 派发任务给 Hermes"
            )
            _add_action(
                zeus_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": label,
                    "detail": detail,
                    "tool_name": None,
                    "status": "ok",
                    "duration_ms": None,
                    "created_at": ev_ts,
                },
            )
        elif etype == VERIFICATION_EVENT_STOP_LOSS_ESCALATED:
            stop_loss_triggered = True
            zeus_last_ts = ev_ts
            r_num = int(payload.get("round") or latest_round or 2)
            stop_loss_round = max(1, r_num)
            r_entry = _ensure_argus_round(r_num, ev_ts)
            r_entry["status"] = "failed"
            r_entry["verdict"] = "stop_loss"
            r_entry["finished_at"] = ev_ts
            latest_verdict = "stop_loss"
            summary = _scrub_worker_text(
                str(payload.get("summary") or f"第 {r_num} 轮独立验货触发止损，自动升级 Zeus 裁决"),
                max_chars=220,
            )
            if not r_entry["summary"]:
                r_entry["summary"] = summary
            action_item = {
                "event_seq": ev.event_seq,
                "event_type": etype,
                "label": "触发 2 轮止损升级 Zeus",
                "detail": summary,
                "tool_name": None,
                "status": "error",
                "duration_ms": None,
                "created_at": ev_ts,
            }
            _add_action(r_entry["actions"], action_item)
            _add_action(zeus_actions, action_item)
        elif etype == "hermes.tool_called":
            hermes_tool_calls += 1
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            tool_name = str(payload.get("tool_name") or "tool").strip() or "tool"
            ok = payload.get("ok") is not False
            dur = (
                int(payload["duration_ms"])
                if isinstance(payload.get("duration_ms"), (int, float))
                and payload["duration_ms"] >= 0
                else None
            )
            if dur is not None:
                hermes_tool_duration_ms += dur
            detail_raw = str(
                payload.get("summary")
                or payload.get("target")
                or payload.get("error")
                or payload.get("worker_id")
                or ""
            )
            _add_action(
                hermes_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"调用 {tool_name}",
                    "detail": _scrub_worker_text(detail_raw, max_chars=180),
                    "tool_name": tool_name,
                    "status": "ok" if ok else "error",
                    "duration_ms": dur,
                    "created_at": ev_ts,
                },
            )
        elif etype in (VERIFICATION_EVENT_SPEC_FROZEN, VERIFICATION_EVENT_FAST_CHECK_COMPLETED):
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            passed = payload.get("passed")
            dur = (
                int(payload["duration_ms"])
                if isinstance(payload.get("duration_ms"), (int, float))
                and payload["duration_ms"] >= 0
                else None
            )
            _add_action(
                hermes_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": "冻结验货单"
                    if etype == VERIFICATION_EVENT_SPEC_FROZEN
                    else "快速自检",
                    "detail": _scrub_worker_text(str(payload.get("summary") or ""), max_chars=180),
                    "tool_name": None,
                    "status": "ok" if passed is not False else "warn",
                    "duration_ms": dur,
                    "created_at": ev_ts,
                },
            )
        elif etype in ("benchmark_guard.frozen", "benchmark_guard.evaluated"):
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            if benchmark_guard_state is None:
                benchmark_guard_state = {
                    "guard_id": "",
                    "direction": "lower_is_better",
                    "baseline": None,
                    "best": None,
                    "current": None,
                    "delta_pct": None,
                    "rounds": 0,
                    "kept_count": 0,
                    "reverted_count": 0,
                    "latest_decision": "",
                    "latest_hypothesis": "",
                }
            if etype == "benchmark_guard.frozen":
                base_val = payload.get("baseline_metric", payload.get("baseline"))
                base_num = float(base_val) if isinstance(base_val, (int, float)) else None
                benchmark_guard_state = {
                    "guard_id": str(payload.get("guard_id") or ""),
                    "direction": str(payload.get("direction") or "lower_is_better"),
                    "baseline": base_num,
                    "best": base_num,
                    "current": base_num,
                    "delta_pct": None,
                    "rounds": 0,
                    "kept_count": 0,
                    "reverted_count": 0,
                    "latest_decision": "frozen",
                    "latest_hypothesis": "",
                }
                _add_action(
                    hermes_actions,
                    {
                        "event_seq": ev.event_seq,
                        "event_type": etype,
                        "label": f"冻结基准 {base_val}" if base_val is not None else "冻结基准",
                        "detail": _scrub_worker_text(
                            str(payload.get("direction") or ""), max_chars=120
                        ),
                        "tool_name": "benchmark_guard_freeze",
                        "status": "ok",
                        "duration_ms": None,
                        "created_at": ev_ts,
                    },
                )
            else:
                if payload.get("guard_id"):
                    benchmark_guard_state["guard_id"] = str(payload["guard_id"])
                if payload.get("direction"):
                    benchmark_guard_state["direction"] = str(payload["direction"])
                benchmark_guard_state["rounds"] = int(benchmark_guard_state["rounds"]) + 1
                for src_k, dst_k in (
                    ("baseline", "baseline"),
                    ("best", "best"),
                    ("current", "current"),
                    ("delta_pct", "delta_pct"),
                ):
                    val = payload.get(src_k)
                    if isinstance(val, (int, float)):
                        benchmark_guard_state[dst_k] = float(val)
                decision = str(payload.get("decision") or "").strip().lower()
                benchmark_guard_state["latest_decision"] = decision
                if decision == "keep":
                    benchmark_guard_state["kept_count"] = (
                        int(benchmark_guard_state["kept_count"]) + 1
                    )
                elif decision == "revert":
                    benchmark_guard_state["reverted_count"] = (
                        int(benchmark_guard_state["reverted_count"]) + 1
                    )
                hyp = str(payload.get("hypothesis") or "").strip()
                if hyp:
                    benchmark_guard_state["latest_hypothesis"] = _scrub_worker_text(
                        hyp, max_chars=140
                    )
                delta = benchmark_guard_state.get("delta_pct")
                cur = benchmark_guard_state.get("current")
                delta_str = f" ({delta:+.2f}%)" if isinstance(delta, (int, float)) else ""
                _add_action(
                    hermes_actions,
                    {
                        "event_seq": ev.event_seq,
                        "event_type": etype,
                        "label": (
                            f"基准评估 #{benchmark_guard_state['rounds']} · "
                            f"{decision or 'eval'} · {cur}{delta_str}"
                        ),
                        "detail": benchmark_guard_state["latest_hypothesis"],
                        "tool_name": "benchmark_guard_evaluate",
                        "status": "ok" if decision == "keep" else "warn",
                        "duration_ms": None,
                        "created_at": ev_ts,
                    },
                )
        elif etype == "hermes.plan_updated":
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            parsed_steps = _parse_plan_steps_payload(payload.get("steps"))
            latest_plan_steps = parsed_steps
            plan_summary = _scrub_worker_text(
                str(payload.get("summary") or ""), max_chars=180
            )
            step_preview = " → ".join(s["label"] for s in parsed_steps[:3])
            if len(parsed_steps) > 3:
                step_preview += f" 等 {len(parsed_steps)} 步"
            _add_action(
                hermes_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"刷新执行计划（{len(parsed_steps)} 步）",
                    "detail": plan_summary or step_preview,
                    "tool_name": "update_plan",
                    "status": "ok",
                    "duration_ms": None,
                    "created_at": ev_ts,
                },
            )
        elif etype.startswith("hermes.worker_"):
            if etype == "hermes.worker_spawned":
                latest_worker_spawn_seq = max(latest_worker_spawn_seq, ev.event_seq)
                spawn_w_id = str(payload.get("worker_id") or "").strip()
                spawn_step_id = str(payload.get("plan_step_id") or "").strip()
                if spawn_w_id and spawn_step_id:
                    worker_spawn_plan_steps[spawn_w_id] = spawn_step_id
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            w_id = str(payload.get("worker_id") or "").strip()
            summary_text = (
                _hermes_progress_summary(etype, payload, actor=ev.actor, worker_roles=worker_roles)
                or etype
            )
            st = (
                "error"
                if etype
                in (
                    "hermes.worker_failed",
                    "hermes.worker_timed_out",
                    "hermes.worker_promotion_rejected",
                )
                else (
                    "warn"
                    if etype == "hermes.worker_cancelled"
                    else ("running" if etype == "hermes.worker_spawned" else "ok")
                )
            )
            item = {
                "event_seq": ev.event_seq,
                "event_type": etype,
                "label": summary_text,
                "detail": _scrub_worker_text(
                    str(
                        payload.get("final_summary")
                        or payload.get("error_message")
                        or payload.get("reason")
                        or ""
                    ),
                    max_chars=180,
                ),
                "tool_name": None,
                "status": st,
                "duration_ms": None,
                "created_at": ev_ts,
            }
            if w_id:
                _add_action(worker_actions.setdefault(w_id, []), item)
            if etype == "hermes.worker_spawned":
                _add_action(hermes_actions, item)
        elif etype == VERIFICATION_EVENT_ROUND_STARTED:
            latest_argus_seq = max(latest_argus_seq, ev.event_seq)
            r_num = int(payload.get("round") or (latest_round + 1))
            if not active_stop_loss_pause:
                stop_loss_triggered = False
            r_entry = _ensure_argus_round(r_num, ev_ts)
            r_entry["started_at"] = ev_ts
            r_entry["max_rounds"] = int(payload.get("max_rounds") or r_entry["max_rounds"] or 2)
            r_entry["status"] = "running"
            raw_driver = payload.get("verifier_driver")
            if isinstance(raw_driver, str) and raw_driver.strip():
                r_entry["driver_name"] = raw_driver.strip()
            raw_model = payload.get("verifier_model")
            if isinstance(raw_model, str) and raw_model.strip():
                r_entry["model"] = raw_model.strip()
            _add_action(
                r_entry["actions"],
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"第 {r_num} 轮独立验货开始",
                    "detail": _scrub_worker_text(
                        str(payload.get("isolation_level") or payload.get("risk_tier") or ""),
                        max_chars=140,
                    ),
                    "tool_name": "independent_verify",
                    "status": "running",
                    "duration_ms": None,
                    "created_at": ev_ts,
                },
            )
        elif etype == VERIFICATION_EVENT_ROUND_COMPLETED:
            r_num = int(payload.get("round") or latest_round or 1)
            latest_argus_seq = max(latest_argus_seq, ev.event_seq)
            if not active_stop_loss_pause:
                stop_loss_triggered = False
            r_entry = _ensure_argus_round(r_num, ev_ts)
            r_entry["max_rounds"] = int(payload.get("max_rounds") or r_entry["max_rounds"] or 2)
            r_entry["finished_at"] = ev_ts
            verdict_raw = str(payload.get("verdict") or "").strip().lower()
            if verdict_raw in ("pass", "fail", "partial", "unverified_only"):
                r_entry["verdict"] = verdict_raw
                latest_verdict = verdict_raw
            r_entry["blocking_count"] = max(0, int(payload.get("blocking_count") or 0))
            r_entry["advisory_count"] = max(0, int(payload.get("advisory_count") or 0))
            r_entry["unverified_count"] = max(0, int(payload.get("unverified_count") or 0))
            dur = (
                int(payload["duration_ms"])
                if isinstance(payload.get("duration_ms"), (int, float))
                and payload["duration_ms"] >= 0
                else _duration_ms_between(r_entry.get("started_at"), ev_ts)
            )
            r_entry["duration_ms"] = dur
            if verdict_raw == "pass":
                r_entry["status"] = "passed"
                act_status = "ok"
            elif verdict_raw == "fail":
                r_entry["status"] = "failed"
                act_status = "error"
            else:
                r_entry["status"] = "warning"
                act_status = "warn"
            acc_passed = payload.get("acceptance_passed")
            acc_total = payload.get("acceptance_total")
            summary_bits: list[str] = []
            if isinstance(acc_passed, int) and isinstance(acc_total, int) and acc_total > 0:
                summary_bits.append(f"验货项 {acc_passed}/{acc_total} 通过")
            if r_entry["blocking_count"]:
                summary_bits.append(f"{r_entry['blocking_count']} 项红牌阻断")
            if r_entry["advisory_count"]:
                summary_bits.append(f"{r_entry['advisory_count']} 项黄牌建议")
            if r_entry["unverified_count"]:
                summary_bits.append(f"{r_entry['unverified_count']} 项未核实")
            r_summary = _scrub_worker_text(
                str(
                    payload.get("summary")
                    or " · ".join(summary_bits)
                    or f"第 {r_num} 轮裁决：{verdict_raw or 'completed'}"
                ),
                max_chars=240,
            )
            r_entry["summary"] = r_summary
            _add_action(
                r_entry["actions"],
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"第 {r_num} 轮验货结论：{verdict_raw.upper() or 'DONE'}",
                    "detail": r_summary,
                    "tool_name": "independent_verify",
                    "status": act_status,
                    "duration_ms": dur,
                    "created_at": ev_ts,
                },
            )
        elif etype == "run.status_changed" and str(payload.get("to") or "") in (
            "paused",
            "completed",
            "failed",
            "cancelled",
        ):
            zeus_last_ts = ev_ts
            to_st = str(payload.get("to") or "")
            reason = _scrub_worker_text(str(payload.get("reason") or ""), max_chars=180)
            _add_action(
                zeus_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"运行状态切换为 {to_st}",
                    "detail": reason,
                    "tool_name": None,
                    "status": "ok"
                    if to_st == "completed"
                    else ("error" if to_st == "failed" else "warn"),
                    "duration_ms": None,
                    "created_at": ev_ts,
                },
            )

    # Fallback Argus rounds from post_dag when no verification.round_* events were emitted.
    if not argus_rounds and isinstance(post_dag, Mapping):
        post_rounds = post_dag.get("rounds")
        if isinstance(post_rounds, list):
            for idx, pr in enumerate(post_rounds, start=1):
                if not isinstance(pr, Mapping):
                    continue
                outcome = str(pr.get("outcome") or "").strip().lower()
                r_entry = _ensure_argus_round(idx, str(pr.get("created_at") or created_at))
                r_entry["max_rounds"] = max(2, len(post_rounds))
                r_entry["finished_at"] = str(pr.get("created_at") or created_at)
                if outcome == "passed":
                    r_entry["status"] = "passed"
                    r_entry["verdict"] = "pass"
                    latest_verdict = "pass"
                elif outcome in ("failed", "rejected"):
                    r_entry["status"] = "failed"
                    r_entry["verdict"] = "fail"
                    latest_verdict = "fail"
                else:
                    r_entry["status"] = "warning"
                    r_entry["verdict"] = "partial"
                    latest_verdict = "partial"
                r_entry["summary"] = _scrub_worker_text(
                    str(pr.get("summary") or pr.get("label") or ""), max_chars=240
                )
                _add_action(
                    r_entry["actions"],
                    {
                        "event_seq": int(pr.get("event_seq") or 0),
                        "event_type": str(pr.get("event_type") or "post_dag.round"),
                        "label": str(pr.get("label") or f"第 {idx} 轮验收"),
                        "detail": r_entry["summary"],
                        "tool_name": "argus_verify",
                        "status": "ok"
                        if outcome == "passed"
                        else ("error" if outcome in ("failed", "rejected") else "warn"),
                        "duration_ms": None,
                        "created_at": str(pr.get("created_at") or created_at),
                    },
                )

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    # Build Hephaestus worker nodes
    latest_plan_by_id: dict[str, dict[str, Any]] = {
        step["id"]: step for step in latest_plan_steps
    }
    hephaestus_nodes: list[dict[str, Any]] = []
    for w in impl_workers:
        w_id = str(w["worker_id"])
        w_role = str(w.get("role") or "builder")
        w_status = _normalize_worker_graph_status(str(w.get("status") or "pending"))
        raw_plan_step = w.get("plan_step_id")
        w_plan_step_id = (
            str(raw_plan_step).strip()
            if isinstance(raw_plan_step, str) and raw_plan_step.strip()
            else worker_spawn_plan_steps.get(w_id)
        )
        matched_plan_step = latest_plan_by_id.get(w_plan_step_id) if w_plan_step_id else None
        w_dur = _duration_ms_between(
            w.get("started_at"), w.get("finished_at") or w.get("updated_at")
        )
        w_in = max(0, int(w.get("input_tokens") or 0))
        w_out = max(0, int(w.get("output_tokens") or 0))
        w_tot = w_in + w_out
        ev_calls, ev_in, ev_out, ev_tot = worker_event_tokens.get(w_id, (0, 0, 0, 0))
        eff_in = max(w_in, ev_in)
        eff_out = max(w_out, ev_out)
        eff_tot = max(w_tot, ev_tot)
        if w_dur is not None:
            role_stats["hephaestus"]["duration_ms"] += w_dur
        node_actions = list(worker_actions.get(w_id, []))
        last_action_text = str(w.get("last_action") or "").strip()
        if last_action_text and (
            not node_actions or node_actions[-1].get("label") != last_action_text
        ):
            node_actions.append(
                {
                    "event_seq": 0,
                    "event_type": "hermes.worker_activity",
                    "label": last_action_text,
                    "detail": str(w.get("summary") or w.get("stop_reason") or ""),
                    "tool_name": None,
                    "status": "error"
                    if w_status == "failed"
                    else ("running" if w_status == "running" else "ok"),
                    "duration_ms": w_dur,
                    "created_at": str(
                        w.get("last_activity_at") or w.get("updated_at") or created_at
                    ),
                }
            )
        hephaestus_nodes.append(
            {
                "node_id": f"worker:{w_id}",
                "kind": "worker",
                "role": w_role,
                "god": "Hephaestus",
                "title": str(w.get("title") or w_id),
                "subtitle": f"{w_role} · {w.get('model') or w.get('driver_name') or 'worker'}",
                "status": w_status,
                "is_planned": False,
                "node_state": "actual",
                "plan_step_id": w_plan_step_id,
                "plan_phase": matched_plan_step["phase"] if matched_plan_step else None,
                "plan_depends_on": (
                    list(matched_plan_step["depends_on"]) if matched_plan_step else []
                ),
                "trigger_condition": "",
                "verdict": None,
                "round_index": None,
                "max_rounds": None,
                "worker_id": w_id,
                "delegation_id": w.get("delegation_id"),
                "driver_name": w.get("driver_name") or None,
                "model": w.get("model") or None,
                "step_count": max(0, int(w.get("step_count") or 0)),
                "tool_calls_count": max(0, int(w.get("step_count") or 0)),
                "duration_ms": w_dur,
                "input_tokens": eff_in,
                "output_tokens": eff_out,
                "total_tokens": eff_tot,
                "summary": str(
                    w.get("summary") or w.get("stop_reason") or w.get("last_action") or ""
                ),
                "changed_files_count": max(0, int(w.get("changed_files_count") or 0)),
                "blocking_count": 0,
                "advisory_count": 0,
                "unverified_count": 0,
                "started_at": w.get("started_at"),
                "finished_at": w.get("finished_at"),
                "actions": node_actions,
            }
        )

    # Build Argus verification nodes without double-counting round events and verifier workers.
    argus_nodes: list[dict[str, Any]] = []
    sorted_round_keys = sorted(argus_rounds.keys())
    if sorted_round_keys:
        for idx, r_key in enumerate(sorted_round_keys):
            r_entry = argus_rounds[r_key]
            matched_vw = verifier_workers[idx] if idx < len(verifier_workers) else None
            w_id = str(matched_vw["worker_id"]) if matched_vw is not None else None
            w_in = max(0, int(matched_vw.get("input_tokens") or 0)) if matched_vw else 0
            w_out = max(0, int(matched_vw.get("output_tokens") or 0)) if matched_vw else 0
            w_tot = w_in + w_out
            ev_calls, ev_in, ev_out, ev_tot = (
                worker_event_tokens.get(w_id, (0, 0, 0, 0)) if w_id else (0, 0, 0, 0)
            )
            _, r_in, r_out, r_tot = argus_round_tokens.get(r_key, (0, 0, 0, 0))
            eff_in = max(w_in, ev_in, r_in)
            eff_out = max(w_out, ev_out, r_out)
            eff_tot = max(w_tot, ev_tot, r_tot)
            dur = r_entry["duration_ms"]
            if dur is None and matched_vw is not None:
                dur = _duration_ms_between(
                    matched_vw.get("started_at"),
                    matched_vw.get("finished_at") or matched_vw.get("updated_at"),
                )
            if dur is not None:
                role_stats["argus"]["duration_ms"] += dur
            combined_actions = list(r_entry["actions"])
            if w_id and w_id in worker_actions:
                for act in worker_actions[w_id]:
                    if len(combined_actions) < 40:
                        combined_actions.append(act)
            verdict_val = r_entry["verdict"]
            round_label = f"Argus 独立验货 · 第 {r_key} 轮"
            raw_v_plan_step = matched_vw.get("plan_step_id") if matched_vw else None
            v_plan_step_id = (
                str(raw_v_plan_step).strip()
                if isinstance(raw_v_plan_step, str) and raw_v_plan_step.strip()
                else (worker_spawn_plan_steps.get(w_id) if w_id else None)
            )
            matched_v_plan = (
                latest_plan_by_id.get(v_plan_step_id) if v_plan_step_id else None
            )
            argus_nodes.append(
                {
                    "node_id": f"argus:round-{r_key}",
                    "kind": "argus",
                    "role": "verifier",
                    "god": "Argus",
                    "title": round_label,
                    "subtitle": f"Round {r_key}/{r_entry['max_rounds']}",
                    "status": r_entry["status"],
                    "is_planned": False,
                    "node_state": "actual",
                    "plan_step_id": v_plan_step_id,
                    "plan_phase": matched_v_plan["phase"] if matched_v_plan else None,
                    "plan_depends_on": (
                        list(matched_v_plan["depends_on"]) if matched_v_plan else []
                    ),
                    "trigger_condition": "",
                    "verdict": verdict_val,
                    "round_index": r_key,
                    "max_rounds": r_entry["max_rounds"],
                    "worker_id": w_id,
                    "delegation_id": matched_vw.get("delegation_id") if matched_vw else None,
                    "driver_name": (
                        (matched_vw.get("driver_name") if matched_vw else None)
                        or r_entry.get("driver_name")
                    ),
                    "model": (
                        (matched_vw.get("model") if matched_vw else None)
                        or r_entry.get("model")
                    ),
                    "step_count": max(0, int(matched_vw.get("step_count") or 0))
                    if matched_vw
                    else len(combined_actions),
                    "tool_calls_count": (
                        max(0, int(matched_vw.get("step_count") or 0))
                        if matched_vw
                        else len(combined_actions)
                    ),
                    "duration_ms": dur,
                    "input_tokens": eff_in,
                    "output_tokens": eff_out,
                    "total_tokens": eff_tot,
                    "summary": r_entry["summary"]
                    or (str(matched_vw.get("summary") or "") if matched_vw else ""),
                    "changed_files_count": 0,
                    "blocking_count": r_entry["blocking_count"],
                    "advisory_count": r_entry["advisory_count"],
                    "unverified_count": r_entry["unverified_count"],
                    "started_at": r_entry["started_at"],
                    "finished_at": r_entry["finished_at"],
                    "actions": combined_actions,
                }
            )
    else:
        for idx, vw in enumerate(verifier_workers, start=1):
            w_id = str(vw["worker_id"])
            w_status = _normalize_worker_graph_status(str(vw.get("status") or "pending"))
            w_dur = _duration_ms_between(
                vw.get("started_at"), vw.get("finished_at") or vw.get("updated_at")
            )
            w_in = max(0, int(vw.get("input_tokens") or 0))
            w_out = max(0, int(vw.get("output_tokens") or 0))
            w_tot = w_in + w_out
            ev_calls, ev_in, ev_out, ev_tot = worker_event_tokens.get(w_id, (0, 0, 0, 0))
            eff_in = max(w_in, ev_in)
            eff_out = max(w_out, ev_out)
            eff_tot = max(w_tot, ev_tot)
            if w_dur is not None:
                role_stats["argus"]["duration_ms"] += w_dur
            verdict_val = (
                "stop_loss"
                if stop_loss_triggered and idx == len(verifier_workers)
                else (
                    "pass"
                    if w_status == "completed"
                    else ("fail" if w_status == "failed" else None)
                )
            )
            if verdict_val is not None:
                latest_verdict = verdict_val
            latest_round = max(latest_round, idx)
            node_actions = list(worker_actions.get(w_id, []))
            if not node_actions and vw.get("last_action"):
                node_actions.append(
                    {
                        "event_seq": 0,
                        "event_type": "hermes.worker_activity",
                        "label": str(vw["last_action"]),
                        "detail": str(vw.get("summary") or vw.get("stop_reason") or ""),
                        "tool_name": "independent_verify",
                        "status": "error"
                        if w_status == "failed"
                        else ("running" if w_status == "running" else "ok"),
                        "duration_ms": w_dur,
                        "created_at": str(
                            vw.get("last_activity_at") or vw.get("updated_at") or created_at
                        ),
                    }
                )
            raw_v_plan_step = vw.get("plan_step_id")
            v_plan_step_id = (
                str(raw_v_plan_step).strip()
                if isinstance(raw_v_plan_step, str) and raw_v_plan_step.strip()
                else worker_spawn_plan_steps.get(w_id)
            )
            matched_v_plan = (
                latest_plan_by_id.get(v_plan_step_id) if v_plan_step_id else None
            )
            argus_nodes.append(
                {
                    "node_id": f"argus:worker-{w_id}",
                    "kind": "argus",
                    "role": "verifier",
                    "god": "Argus",
                    "title": str(vw.get("title") or f"Argus 独立验货 · 第 {idx} 轮"),
                    "subtitle": (
                        f"Round {idx} · {vw.get('model') or vw.get('driver_name') or 'verifier'}"
                    ),
                    "status": "passed" if verdict_val == "pass" else w_status,
                    "is_planned": False,
                    "node_state": "actual",
                    "plan_step_id": v_plan_step_id,
                    "plan_phase": matched_v_plan["phase"] if matched_v_plan else None,
                    "plan_depends_on": (
                        list(matched_v_plan["depends_on"]) if matched_v_plan else []
                    ),
                    "trigger_condition": "",
                    "verdict": verdict_val,
                    "round_index": idx,
                    "max_rounds": max(2, len(verifier_workers)),
                    "worker_id": w_id,
                    "delegation_id": vw.get("delegation_id"),
                    "driver_name": vw.get("driver_name") or None,
                    "model": vw.get("model") or None,
                    "step_count": max(0, int(vw.get("step_count") or 0)),
                    "tool_calls_count": max(0, int(vw.get("step_count") or 0)),
                    "duration_ms": w_dur,
                    "input_tokens": eff_in,
                    "output_tokens": eff_out,
                    "total_tokens": eff_tot,
                    "summary": str(
                        vw.get("summary") or vw.get("stop_reason") or vw.get("last_action") or ""
                    ),
                    "changed_files_count": 0,
                    "blocking_count": 0,
                    "advisory_count": 0,
                    "unverified_count": 0,
                    "started_at": vw.get("started_at"),
                    "finished_at": vw.get("finished_at"),
                    "actions": node_actions,
                }
            )

    role_stats["argus"]["node_count"] = len(argus_nodes)

    # Fold worker-level tokens into role totals without double-counting budget.settled events.
    for role_key, worker_list in (("hephaestus", impl_workers), ("argus", verifier_workers)):
        w_in_sum = sum(max(0, int(w.get("input_tokens") or 0)) for w in worker_list)
        w_out_sum = sum(max(0, int(w.get("output_tokens") or 0)) for w in worker_list)
        w_tot_sum = w_in_sum + w_out_sum
        if w_tot_sum > role_stats[role_key]["total_tokens"]:
            role_stats[role_key]["input_tokens"] = max(
                role_stats[role_key]["input_tokens"], w_in_sum
            )
            role_stats[role_key]["output_tokens"] = max(
                role_stats[role_key]["output_tokens"], w_out_sum
            )
            role_stats[role_key]["total_tokens"] = w_tot_sum
            if role_stats[role_key]["calls"] == 0 and worker_list:
                role_stats[role_key]["calls"] = len(worker_list)

    # Reconcile residual ledger tokens into Hermes so zero tokens fall into Unclassified.
    attributed_total = sum(b["total_tokens"] for b in role_stats.values())
    if ledger.total_tokens > attributed_total:
        delta = ledger.total_tokens - attributed_total
        role_stats["hermes"]["total_tokens"] += delta
        in_delta = max(0, ledger.input_tokens - sum(b["input_tokens"] for b in role_stats.values()))
        out_delta = max(
            0, ledger.output_tokens - sum(b["output_tokens"] for b in role_stats.values())
        )
        role_stats["hermes"]["input_tokens"] += in_delta
        role_stats["hermes"]["output_tokens"] += out_delta
        if role_stats["hermes"]["calls"] == 0 and ledger.llm_calls_used > 0:
            role_stats["hermes"]["calls"] = max(
                1,
                ledger.llm_calls_used - sum(b["calls"] for b in role_stats.values()),
            )

    hermes_dur = (
        hermes_tool_duration_ms
        if hermes_tool_duration_ms > 0
        else _duration_ms_between(hermes_first_ts, hermes_last_ts)
    )
    if hermes_dur is not None:
        role_stats["hermes"]["duration_ms"] = hermes_dur
    zeus_dur = _duration_ms_between(zeus_first_ts, zeus_last_ts)
    if zeus_dur is not None:
        role_stats["zeus"]["duration_ms"] = zeus_dur

    any_active_worker = any(n["status"] == "running" for n in hephaestus_nodes)
    any_active_argus = any(n["status"] == "running" for n in argus_nodes)
    newer_wave_after_argus = (
        not any_active_argus
        and latest_argus_seq > 0
        and latest_worker_spawn_seq > latest_argus_seq
        and (any_active_worker or run_status != RunStatus.COMPLETED)
    )
    effective_latest_verdict = None if newer_wave_after_argus else latest_verdict

    if stop_loss_triggered or run_status == RunStatus.AWAITING_HUMAN:
        zeus_status = "paused"
    elif run_status == RunStatus.COMPLETED:
        zeus_status = "completed"
    elif run_status == RunStatus.FAILED:
        zeus_status = "failed"
    elif run_status == RunStatus.CANCELLED:
        zeus_status = "cancelled"
    elif hephaestus_nodes or argus_nodes or hermes_actions:
        zeus_status = "completed"
    else:
        zeus_status = "running"

    if any_active_worker or any_active_argus:
        hermes_status = "running"
    elif run_status == RunStatus.COMPLETED:
        hermes_status = "completed"
    elif stop_loss_triggered or run_status in (RunStatus.PAUSED, RunStatus.AWAITING_HUMAN):
        hermes_status = "paused"
    elif run_status == RunStatus.FAILED:
        hermes_status = "failed"
    elif run_status == RunStatus.CANCELLED:
        hermes_status = "cancelled"
    elif run_status == RunStatus.RUNNING:
        hermes_status = "running"
    elif effective_latest_verdict == "pass":
        hermes_status = "completed"
    else:
        hermes_status = "completed" if (hephaestus_nodes or hermes_actions) else "pending"

    zeus_node = {
        "node_id": "zeus",
        "kind": "zeus",
        "role": "zeus",
        "god": "Zeus",
        "title": "Zeus 派单与裁决",
        "subtitle": "止损裁决等待中" if stop_loss_triggered else "总控派单",
        "status": zeus_status,
        "is_planned": False,
        "node_state": "actual",
        "plan_step_id": None,
        "plan_phase": None,
        "plan_depends_on": [],
        "trigger_condition": "",
        "verdict": "stop_loss" if stop_loss_triggered else None,
        "round_index": None,
        "max_rounds": None,
        "worker_id": None,
        "delegation_id": None,
        "driver_name": None,
        "model": None,
        "step_count": len(zeus_actions),
        "tool_calls_count": len(zeus_actions),
        "duration_ms": zeus_dur,
        "input_tokens": role_stats["zeus"]["input_tokens"],
        "output_tokens": role_stats["zeus"]["output_tokens"],
        "total_tokens": role_stats["zeus"]["total_tokens"],
        "summary": _scrub_worker_text(raw_input or title, max_chars=220),
        "changed_files_count": 0,
        "blocking_count": 0,
        "advisory_count": 0,
        "unverified_count": 0,
        "started_at": zeus_first_ts,
        "finished_at": zeus_last_ts
        if zeus_status in ("completed", "failed", "cancelled")
        else None,
        "actions": zeus_actions,
    }

    hermes_summary = (
        f"协调 {len(hephaestus_nodes)} 个 Hephaestus 工兵 · "
        f"{len(argus_nodes)} 轮 Argus 验货 · {hermes_tool_calls} 次工具调用"
        if (hephaestus_nodes or argus_nodes or hermes_tool_calls)
        else "Hermes 编排器已接管，等待拆解与派工"
    )
    hermes_node = {
        "node_id": "hermes",
        "kind": "hermes",
        "role": "hermes",
        "god": "Hermes",
        "title": "Hermes 编排总管",
        "subtitle": f"{hermes_tool_calls} 次工具调用" if hermes_tool_calls else workflow_name,
        "status": hermes_status,
        "is_planned": False,
        "node_state": "actual",
        "plan_step_id": None,
        "plan_phase": None,
        "plan_depends_on": [],
        "trigger_condition": "",
        "verdict": None,
        "round_index": None,
        "max_rounds": None,
        "worker_id": None,
        "delegation_id": None,
        "driver_name": None,
        "model": None,
        "step_count": max(hermes_tool_calls, len(hermes_actions)),
        "tool_calls_count": hermes_tool_calls,
        "duration_ms": hermes_dur,
        "input_tokens": role_stats["hermes"]["input_tokens"],
        "output_tokens": role_stats["hermes"]["output_tokens"],
        "total_tokens": role_stats["hermes"]["total_tokens"],
        "summary": hermes_summary,
        "changed_files_count": sum(int(n["changed_files_count"]) for n in hephaestus_nodes),
        "blocking_count": 0,
        "advisory_count": 0,
        "unverified_count": 0,
        "started_at": hermes_first_ts or created_at,
        "finished_at": hermes_last_ts
        if hermes_status in ("completed", "failed", "cancelled")
        else None,
        "actions": hermes_actions,
    }

    # Dual-layer projection: materialize soft plan steps in place & append tail fences.
    is_terminal_run = run_status in (
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    )
    current_wave_passed = effective_latest_verdict == "pass"

    materialized_step_to_node: dict[str, str] = {}
    for actual_node in (*hephaestus_nodes, *argus_nodes):
        step_id = actual_node.get("plan_step_id")
        if isinstance(step_id, str) and step_id:
            materialized_step_to_node[step_id] = actual_node["node_id"]
    if argus_nodes:
        fallback_argus_node_id = argus_nodes[-1]["node_id"]
        for vw in verifier_workers:
            vw_id = str(vw.get("worker_id") or "").strip()
            raw_vw_step = vw.get("plan_step_id")
            vw_step = (
                str(raw_vw_step).strip()
                if isinstance(raw_vw_step, str) and raw_vw_step.strip()
                else worker_spawn_plan_steps.get(vw_id)
            )
            if vw_step and vw_step not in materialized_step_to_node:
                materialized_step_to_node[vw_step] = fallback_argus_node_id

    planned_nodes: list[dict[str, Any]] = []
    step_id_to_node_id: dict[str, str] = dict(materialized_step_to_node)
    if not is_terminal_run and not current_wave_passed:
        for step in latest_plan_steps:
            sid = step["id"]
            if sid in materialized_step_to_node:
                continue
            if step["status"] in ("done", "skipped"):
                continue
            phase = step["phase"]
            phase_label = _PLAN_PHASE_LABELS.get(phase, "步骤")
            deps = list(step["depends_on"])
            dep_labels = [
                latest_plan_by_id[d]["label"] if d in latest_plan_by_id else d
                for d in deps
            ]
            trigger_cond = (
                f"等待前置步骤完成后由 Hermes 派工：{'、'.join(dep_labels)}"
                if dep_labels
                else "待 Hermes 按需拆解并派发执行单元（声明式软计划，可中途动态调整）"
            )
            p_node_id = f"plan:{sid}"
            step_id_to_node_id[sid] = p_node_id
            planned_nodes.append(
                {
                    "node_id": p_node_id,
                    "kind": "worker",
                    "role": _PLAN_PHASE_TO_ROLE.get(phase, "builder"),
                    "god": "Hephaestus",
                    "title": step["label"],
                    "subtitle": f"计划步骤 · {phase_label}",
                    "status": "pending",
                    "is_planned": True,
                    "node_state": "planned",
                    "plan_step_id": sid,
                    "plan_phase": phase,
                    "plan_depends_on": deps,
                    "trigger_condition": trigger_cond,
                    "verdict": None,
                    "round_index": None,
                    "max_rounds": None,
                    "worker_id": None,
                    "delegation_id": None,
                    "driver_name": None,
                    "model": None,
                    "step_count": 0,
                    "tool_calls_count": 0,
                    "duration_ms": None,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "summary": f"软计划步骤（{phase_label}）：{step['label']}。{trigger_cond}",
                    "changed_files_count": 0,
                    "blocking_count": 0,
                    "advisory_count": 0,
                    "unverified_count": 0,
                    "started_at": None,
                    "finished_at": None,
                    "actions": [],
                }
            )

    fence_nodes: list[dict[str, Any]] = []
    if not is_terminal_run and not current_wave_passed and not stop_loss_triggered:
        if not any_active_argus:
            fence_nodes.append(
                {
                    "node_id": "fence:argus-verify",
                    "kind": "argus",
                    "role": "verifier",
                    "god": "Argus",
                    "title": "Test-Diff 审计 & Argus 独立验货",
                    "subtitle": "必过护栏 · 独立验货",
                    "status": "pending",
                    "is_planned": True,
                    "node_state": "fence_pending",
                    "plan_step_id": None,
                    "plan_phase": "verify",
                    "plan_depends_on": [],
                    "trigger_condition": (
                        "实现单元收敛并完成变更合入后，"
                        "自动触发 Test-Diff 审计与冷启动 Argus 独立验货。"
                    ),
                    "verdict": None,
                    "round_index": None,
                    "max_rounds": None,
                    "worker_id": None,
                    "delegation_id": None,
                    "driver_name": None,
                    "model": None,
                    "step_count": 0,
                    "tool_calls_count": 0,
                    "duration_ms": None,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "summary": (
                        "确定性尾端物理护栏：独立核查 Test-Diff 与冻结验货单，未通过前不放行绿灯。"
                    ),
                    "changed_files_count": 0,
                    "blocking_count": 0,
                    "advisory_count": 0,
                    "unverified_count": 0,
                    "started_at": None,
                    "finished_at": None,
                    "actions": [],
                }
            )
        fence_nodes.append(
            {
                "node_id": "fence:l0-delivery",
                "kind": "delivery",
                "role": "delivery",
                "god": "Zeus",
                "title": "L0 验货交付",
                "subtitle": "必过护栏 · 交付收敛",
                "status": "pending",
                "is_planned": True,
                "node_state": "fence_pending",
                "plan_step_id": None,
                "plan_phase": "verify",
                "plan_depends_on": ["fence:argus-verify"] if not any_active_argus else [],
                "trigger_condition": (
                    "Argus 独立验货通过后，汇总带图证据包与验货回执并向 Zeus 完成 L0 交付。"
                ),
                "verdict": None,
                "round_index": None,
                "max_rounds": None,
                "worker_id": None,
                "delegation_id": None,
                "driver_name": None,
                "model": None,
                "step_count": 0,
                "tool_calls_count": 0,
                "duration_ms": None,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "summary": "确定性尾端物理护栏：本轮交付在验货通过并进入完成态后自动收敛。",
                "changed_files_count": 0,
                "blocking_count": 0,
                "advisory_count": 0,
                "unverified_count": 0,
                "started_at": None,
                "finished_at": None,
                "actions": [],
            }
        )

    nodes.append(zeus_node)
    nodes.append(hermes_node)
    nodes.extend(hephaestus_nodes)
    nodes.extend(planned_nodes)
    nodes.extend(argus_nodes)
    nodes.extend(fence_nodes)

    seen_edge_ids: set[str] = set()

    def _add_edge(
        source: str,
        target: str,
        kind: str,
        label: str,
        *,
        is_planned: bool = False,
    ) -> None:
        eid = f"{source}->{target}"
        if eid in seen_edge_ids:
            return
        seen_edge_ids.add(eid)
        edges.append(
            {
                "edge_id": eid,
                "source": source,
                "target": target,
                "kind": kind,
                "label": label,
                "is_planned": is_planned,
            }
        )

    _add_edge("zeus", "hermes", "dispatch", "派单", is_planned=False)
    for hn in hephaestus_nodes:
        _add_edge("hermes", hn["node_id"], "spawn", str(hn["role"]), is_planned=False)

    # Dashed edges for soft-plan steps (`depends_on` or sequential fallback)
    planned_sources_used: set[str] = set()
    prev_resolved_step_node: str | None = None
    for step in latest_plan_steps:
        sid = step["id"]
        cur_node_id = step_id_to_node_id.get(sid)
        if not cur_node_id:
            continue
        if cur_node_id.startswith("plan:"):
            dep_targets = [
                step_id_to_node_id[d]
                for d in step["depends_on"]
                if d in step_id_to_node_id and step_id_to_node_id[d] != cur_node_id
            ]
            if dep_targets:
                for dep_src in dep_targets:
                    _add_edge(dep_src, cur_node_id, "plan_flow", "计划依赖", is_planned=True)
                    planned_sources_used.add(dep_src)
            elif prev_resolved_step_node and prev_resolved_step_node != cur_node_id:
                _add_edge(
                    prev_resolved_step_node,
                    cur_node_id,
                    "plan_flow",
                    "顺序计划",
                    is_planned=True,
                )
                planned_sources_used.add(prev_resolved_step_node)
            else:
                _add_edge("hermes", cur_node_id, "plan_flow", "计划路线", is_planned=True)
        prev_resolved_step_node = cur_node_id

    if argus_nodes:
        verify_sources = [n["node_id"] for n in hephaestus_nodes] or ["hermes"]
        for an in argus_nodes:
            for src in verify_sources:
                _add_edge(src, an["node_id"], "verify", "独立验货", is_planned=False)
        if stop_loss_round is not None:
            escalate_source = f"argus:round-{stop_loss_round}"
            if not any(n["node_id"] == escalate_source for n in argus_nodes):
                escalate_source = argus_nodes[-1]["node_id"]
            _add_edge(escalate_source, "zeus", "escalate", "2 轮止损升级", is_planned=False)
        elif stop_loss_triggered:
            last_argus = argus_nodes[-1]["node_id"]
            _add_edge(last_argus, "zeus", "escalate", "2 轮止损升级", is_planned=False)

    # Dashed edges into deterministic tail fences
    has_verify_fence = any(n["node_id"] == "fence:argus-verify" for n in fence_nodes)
    has_delivery_fence = any(n["node_id"] == "fence:l0-delivery" for n in fence_nodes)
    if has_verify_fence:
        leaf_planned = [
            pn["node_id"]
            for pn in planned_nodes
            if pn["node_id"] not in planned_sources_used
        ]
        fence_sources = (
            leaf_planned
            or [n["node_id"] for n in hephaestus_nodes]
            or ["hermes"]
        )
        for src in fence_sources:
            _add_edge(
                src,
                "fence:argus-verify",
                "fence_flow",
                "必过验货护栏",
                is_planned=True,
            )
    if has_delivery_fence:
        if has_verify_fence:
            delivery_sources = ["fence:argus-verify"]
        elif argus_nodes:
            delivery_sources = [argus_nodes[-1]["node_id"]]
        else:
            delivery_sources = ["hermes"]
        for src in delivery_sources:
            _add_edge(
                src,
                "fence:l0-delivery",
                "fence_flow",
                "L0 交付收敛",
                is_planned=True,
            )

    completed_facts = sum(
        1 for n in hephaestus_nodes if n["status"] in ("completed", "passed")
    ) + sum(
        1
        for n in argus_nodes
        if n["status"] in ("completed", "passed") or n.get("verdict") == "pass"
    )
    running_facts = sum(
        1 for n in hephaestus_nodes if n["status"] in ("running", "pending")
    ) + sum(1 for n in argus_nodes if n["status"] == "running")
    planned_remaining = len(planned_nodes) + len(fence_nodes)
    next_step_label: str | None = (
        planned_nodes[0]["title"]
        if planned_nodes
        else (fence_nodes[0]["title"] if fence_nodes else None)
    )
    plan_progress = {
        "completed_facts": completed_facts,
        "running_facts": running_facts,
        "planned_remaining": planned_remaining,
        "includes_verify_fence": has_verify_fence,
        "has_soft_plan": bool(latest_plan_steps),
        "next_step_label": next_step_label,
    }

    role_labels = {
        "zeus": "Zeus 派单/裁决",
        "hermes": "Hermes 编排总管",
        "hephaestus": "Hephaestus 编码工兵",
        "argus": "Argus 独立验货",
    }
    role_breakdown = [
        {
            "role_id": role_id,
            "label": role_labels[role_id],
            "calls": role_stats[role_id]["calls"],
            "input_tokens": role_stats[role_id]["input_tokens"],
            "output_tokens": role_stats[role_id]["output_tokens"],
            "total_tokens": role_stats[role_id]["total_tokens"],
            "duration_ms": role_stats[role_id]["duration_ms"],
            "node_count": role_stats[role_id]["node_count"],
        }
        for role_id in ("zeus", "hermes", "hephaestus", "argus")
        if role_stats[role_id]["node_count"] > 0
        or role_stats[role_id]["total_tokens"] > 0
        or role_stats[role_id]["calls"] > 0
    ]

    total_tool_calls = (
        hermes_tool_calls
        + sum(int(n["tool_calls_count"]) for n in hephaestus_nodes)
        + sum(int(n["tool_calls_count"]) for n in argus_nodes)
    )
    total_tokens = sum(int(b["total_tokens"]) for b in role_breakdown)
    total_duration_ms = sum(int(b["duration_ms"]) for b in role_breakdown)

    return {
        "mode": "dynamic_hermes",
        "nodes": nodes,
        "edges": edges,
        "role_breakdown": role_breakdown,
        "total_tool_calls": total_tool_calls,
        "total_tokens": total_tokens,
        "total_duration_ms": total_duration_ms,
        "latest_verdict": effective_latest_verdict,
        "latest_round": latest_round,
        "stop_loss_triggered": stop_loss_triggered,
        "benchmark_guard": benchmark_guard_state,
        "plan_progress": plan_progress,
    }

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


def _live_task_progress(
    tasks: list[TaskNode], events: list[RunEvent]
) -> dict[str, dict[str, Any]]:
    attempts = {task.task_id: task.attempt for task in tasks}
    progress: dict[str, dict[str, Any]] = {
        task.task_id: {
            "driver_name": None,
            "current_tool": None,
            "last_event_at": None,
            "recent_tools": [],
            "steer_count": 0,
        }
        for task in tasks
    }
    configured_driver = None
    for event in events:
        payload = event.payload
        if event.event_type == "run.status_changed" and "execution_drivers" in payload:
            configured_driver = payload["execution_drivers"]["worker_driver"].split("@", 1)[0]
        task_id = payload.get("task_id")
        if not isinstance(task_id, str) or task_id not in progress:
            continue
        if payload.get("attempt") != attempts[task_id]:
            continue
        entry = progress[task_id]
        kind = event.event_type
        if kind in ("agent.tool_started", "agent.tool_finished"):
            entry["driver_name"] = payload["driver"]
            tool = {"step": payload["step"], "tool": payload["tool"]}
            if kind == "agent.tool_started":
                entry["current_tool"] = {**tool, "target_hint": payload["target_hint"]}
            else:
                current = entry["current_tool"]
                if current and all(current[key] == value for key, value in tool.items()):
                    entry["current_tool"] = None
                entry["recent_tools"] = [
                    *entry["recent_tools"][-4:],
                    {**tool, "status": payload["status"], "duration_ms": payload["duration_ms"]},
                ]
        elif kind == "agent.steered":
            entry["steer_count"] += 1
        else:
            continue
        entry["last_event_at"] = event.created_at.isoformat()

    for task in tasks:
        entry = progress[task.task_id]
        if task.status == TaskStatus.RUNNING:
            entry["driver_name"] = entry["driver_name"] or configured_driver
        else:
            entry["current_tool"] = None
    return progress


def _task_review_flags(
    tasks: list[TaskNode], events: list[RunEvent]
) -> tuple[dict[str, bool], dict[str, int], dict[str, list[str]]]:
    """Track per-task deferred-review state and bounded escape-hatch rejections."""
    by_id = {task.task_id: task for task in tasks}
    deferred: dict[str, bool] = {}
    deferred_seq: dict[str, int] = {}
    rejections: dict[str, int] = {}
    findings: dict[str, list[str]] = {}
    for event in events:
        task_id = event.payload.get("task_id")
        if not isinstance(task_id, str) or task_id not in by_id:
            continue
        kind = event.event_type
        if kind == "task.review_deferred":
            attempt = event.payload.get("attempt")
            if (
                isinstance(attempt, int)
                and not isinstance(attempt, bool)
                and attempt != by_id[task_id].attempt
            ):
                continue
            deferred[task_id] = True
            deferred_seq[task_id] = event.event_seq
        elif kind in ("task.deferred_review_passed", "task.leased"):
            if event.event_seq > deferred_seq.get(task_id, 0):
                deferred[task_id] = False
        elif kind == "task.escape_hatch_rejected":
            rejections[task_id] = rejections.get(task_id, 0) + 1
            raw = event.payload.get("violations")
            if not isinstance(raw, list):
                continue
            latest_findings: list[str] = []
            for item in raw:
                if len(latest_findings) >= 10:
                    break
                if not isinstance(item, dict):
                    continue
                rule = item.get("rule") if isinstance(item.get("rule"), str) else ""
                message = item.get("message") if isinstance(item.get("message"), str) else ""
                path = item.get("file_path") if isinstance(item.get("file_path"), str) else ""
                line = item.get("line")
                position = (
                    line if isinstance(line, int) and not isinstance(line, bool) else None
                )
                location = f"{path}:{position}" if path and position is not None else path
                prefix = f"{location} {rule}".strip()
                text = f"{prefix}: {message}".strip(": ").strip()
                if text:
                    latest_findings.append(text[:240])
            if latest_findings:
                findings[task_id] = latest_findings
    for task in tasks:
        if task.status not in (TaskStatus.ACCEPTED, TaskStatus.VERIFYING):
            deferred[task.task_id] = False
    return deferred, rejections, findings


def _post_dag_round_entry(event: RunEvent, sequence: int) -> dict[str, Any] | None:
    """Whitelist one post-DAG event into a round row (never pass raw payloads on)."""
    kind = event.event_type
    payload = event.payload
    raw_round = payload.get("repair_round")
    if raw_round is None and kind == "review.verdict_recorded":
        raw_round = payload.get("review_cycle")
    reported_round = (
        raw_round if isinstance(raw_round, int) and not isinstance(raw_round, bool) else 0
    )
    entry: dict[str, Any] = {
        "sequence": sequence,
        "reported_round": reported_round,
        "event_seq": event.event_seq,
        "created_at": event.created_at.isoformat(),
        "phase": "verify",
        "outcome": "completed",
        "summary": "",
        "changed_paths": [],
        "repro_checked": None,
        "repro_failed": None,
    }
    if kind == "product.verified":
        passed = payload.get("passed")
        if not isinstance(passed, bool):
            return None
        raw_summary = payload.get("summary")
        entry["phase"] = "verify"
        entry["outcome"] = "passed" if passed else "failed"
        entry["summary"] = (
            raw_summary
            if isinstance(raw_summary, str) and raw_summary
            else ("产品端到端验证通过" if passed else "产品端到端验证未通过")
        )
    elif kind == "post_dag.repro_rechecked":
        checked = payload.get("checked_count")
        failing = payload.get("still_failing_count")
        checked_val = (
            checked
            if isinstance(checked, int) and not isinstance(checked, bool) and checked >= 0
            else None
        )
        failing_val = (
            failing
            if isinstance(failing, int) and not isinstance(failing, bool) and failing >= 0
            else None
        )
        entry["phase"] = "recheck"
        entry["repro_checked"] = checked_val
        entry["repro_failed"] = failing_val
        entry["outcome"] = (
            "passed" if checked_val is not None and failing_val == 0 else "failed"
        )
        entry["summary"] = f"复检 {checked_val or 0} 条复现命令"
    elif kind == "post_dag.repair_turn_completed":
        completed = payload.get("completed")
        stop_reason = payload.get("stop_reason")
        entry["phase"] = "repair"
        entry["outcome"] = "completed" if completed is True else "failed"
        entry["summary"] = (
            f"修复轮次完成（{stop_reason}）"
            if isinstance(stop_reason, str) and stop_reason
            else ("修复轮次完成" if completed is True else "修复轮次未完成")
        )
    elif kind == "post_dag.repair_applied":
        raw_paths = payload.get("changed_paths")
        changed = (
            [item for item in raw_paths if isinstance(item, str)]
            if isinstance(raw_paths, list)
            else []
        )
        entry["phase"] = "repair"
        entry["outcome"] = "applied"
        entry["changed_paths"] = changed
        entry["summary"] = f"修复已应用（{len(changed)} 个路径变更）"
    elif kind == "post_dag.repair_rejected":
        reason = payload.get("reason")
        entry["phase"] = "repair"
        entry["outcome"] = "rejected"
        entry["summary"] = (
            str(reason) if isinstance(reason, str) and reason else "修复被确定性门禁拒绝"
        )
    elif kind == "review.verdict_recorded":
        if payload.get("task_id") != "post-dag":
            return None
        passed = payload.get("passed")
        entry["phase"] = "review"
        entry["outcome"] = "passed" if passed is True else "failed"
        entry["summary"] = f"交付级 Argus 复核{'通过' if passed is True else '未通过'}"
    else:
        return None
    return entry


def _latest_post_dag_verdict(
    events: list[RunEvent], run_dir: Path, *, artifacts_root: Path
) -> ReviewVerdict | None:
    latest: RunEvent | None = None
    for event in events:
        if (
            event.event_type == "review.verdict_recorded"
            and event.payload.get("task_id") == "post-dag"
        ):
            latest = event
    if latest is None:
        return None
    cycle = latest.payload.get("review_cycle")
    if not isinstance(cycle, int) or isinstance(cycle, bool) or cycle < 1:
        return None
    raw = _open_safe_artifact_bytes(
        artifacts_root, run_dir.name, "artifacts", "post_dag", f"round-{cycle}", "verdict.json"
    )
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        return ReviewVerdict.model_validate(data)
    except (UnicodeDecodeError, ValueError):
        return None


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


def _build_post_dag_summary(
    events: list[RunEvent], run_status: RunStatus, run_dir: Path, *, artifacts_root: Path
) -> dict[str, Any] | None:
    round_events = [
        event
        for event in events
        if event.event_type.startswith("post_dag.")
        or event.event_type == "product.verified"
        or (
            event.event_type == "review.verdict_recorded"
            and event.payload.get("task_id") == "post-dag"
        )
    ]
    has_deferred = any(
        event.event_type in ("task.review_deferred", "task.deferred_review_passed")
        for event in events
    )
    if not round_events and not has_deferred:
        return None
    rounds: list[dict[str, Any]] = []
    for event in round_events:
        entry = _post_dag_round_entry(event, len(rounds) + 1)
        if entry is not None:
            rounds.append(entry)
    latest = round_events[-1] if round_events else None
    latest_round = rounds[-1] if rounds else None
    latest_product = next(
        (event for event in reversed(round_events) if event.event_type == "product.verified"),
        None,
    )
    latest_repro = next(
        (
            row
            for row in reversed(rounds)
            if row["phase"] == "recheck"
        ),
        None,
    )
    latest_verdict = next(
        (
            event
            for event in reversed(round_events)
            if event.event_type == "review.verdict_recorded"
            and event.payload.get("task_id") == "post-dag"
        ),
        None,
    )
    product_passed = (
        latest_product.payload.get("passed") is True if latest_product is not None else None
    )
    repro_failed = bool(
        latest_repro is not None
        and latest_repro["outcome"] == "failed"
        and (
            latest_product is None
            or latest_repro["event_seq"] >= latest_product.event_seq
        )
    )
    verdict_passed = (
        latest_verdict.payload.get("passed") is True if latest_verdict is not None else None
    )
    if run_status == RunStatus.AWAITING_HUMAN:
        status = "awaiting_human"
    elif run_status == RunStatus.PAUSED:
        status = "paused"
    elif run_status == RunStatus.FAILED:
        status = "failed"
    elif latest is None:
        status = "idle"
    elif run_status == RunStatus.COMPLETED:
        status = (
            "passed"
            if (
                product_passed is not False
                and not repro_failed
                and verdict_passed is not False
            )
            else "failed"
        )
    elif (
        latest.event_type == "review.verdict_recorded"
        and verdict_passed is True
        and product_passed is not False
        and not repro_failed
    ):
        status = "passed"
    elif latest.event_type in (
        "post_dag.repair_turn_completed",
        "post_dag.repair_rejected",
        "post_dag.repair_applied",
    ):
        status = "repairing"
    elif latest_round is not None:
        status = "verifying"
    else:
        status = "idle"
    return {
        "status": status,
        "total_rounds": len(rounds),
        "rounds": rounds,
        "latest_argus_verdict": _latest_post_dag_verdict(
            events, run_dir, artifacts_root=artifacts_root
        ),
    }


def build_run_projection(
    store: RunStore,
    workspace_root: Path,
    run_id: str,
    *,
    artifacts_root: Path | None = None,
    supervised: bool | None = None,
) -> dict[str, Any]:
    """Derive a complete read-only Ariadne console view from SQLite events and run artifacts."""
    snap = store.get_run(run_id, include_approval_baselines=True)
    spec: GoalSpec | None = snap["spec"]
    plan: TaskPlan | None = snap["plan"]
    design: DesignSpec | None = snap.get("design")
    events = [
        event for event in store.list_events(run_id, after_seq=0)
        if event.state_revision <= snap["state_revision"]
    ]
    resolved_artifacts_root = (
        artifacts_root
        if artifacts_root is not None
        else Path(workspace_root).resolve() / ".olympus" / "runs"
    )
    run_dir = resolved_artifacts_root / run_id

    approved = snap["artifact_approved"]
    spec_approved = approved[ApprovalTarget.GOAL_SPEC]
    design_approved = approved[ApprovalTarget.DESIGN_SPEC]
    plan_approved = approved[ApprovalTarget.TASK_PLAN]

    approval_reviews: dict[str, ApprovalReview] = {}
    targets = {
        "spec": ApprovalTarget.GOAL_SPEC, "design": ApprovalTarget.DESIGN_SPEC,
        "plan": ApprovalTarget.TASK_PLAN,
    }
    baselines = snap["approval_baselines"]
    tasks = plan.tasks if plan else []
    layers, crit_nodes, crit_edges = _compute_dag_layers_and_critical_path(tasks)
    for action, key in APPROVAL_ARTIFACTS.items():
        artifact = snap[key]
        target = targets[key]
        if artifact and not approved[target]:
            sections: list[ReviewSection]
            if key == "spec":
                sections = goal_review_sections(artifact)
            elif key == "design":
                sections = design_review_sections(artifact)
            else:
                sections = plan_review_sections(artifact, layers)
            review: ApprovalReview = {
                "artifact": key,
                "target_hash": artifact.content_hash,
                "sections": sections,
            }
            baseline = baselines.get(target)
            if baseline is not None:
                compare_approval_review(
                    review, artifact, baseline,
                    plan_layers=lambda tasks: _compute_dag_layers_and_critical_path(tasks)[0],
                    goals=[item for item in (spec, baselines.get(ApprovalTarget.GOAL_SPEC))
                           if item is not None],
                    designs=[item for item in (design, baselines.get(ApprovalTarget.DESIGN_SPEC))
                             if item is not None],
                )
            elif target in baselines:
                review["comparison_gap"] = (
                    "缺少上次批准版本的可靠原文。以下展示本次候选的全部关键承诺。"
                )
                expand_candidate_review(review, artifact)
            else:
                review["comparison_gap"] = "暂无已批准版本可供对照。"
            approval_reviews[action] = review

    task_by_id = {t.task_id: t for t in tasks}
    blocked_by: dict[str, list[str]] = {}
    for task in sorted(tasks, key=lambda task: layers[task.task_id]):
        if task.status in (TaskStatus.BLOCKED, TaskStatus.FAILED):
            blocked_by[task.task_id] = [task.task_id]
        elif task.status in (TaskStatus.WAITING, TaskStatus.READY):
            blocked_by[task.task_id] = sorted(
                {blocker for dep in task.depends_on for blocker in blocked_by.get(dep, [])}
            )
    task_blockers: dict[str, TaskBlocker] = {
        task.task_id: {
            "task_id": task.task_id,
            "headline": f"阻塞：{task.task_id} 需要人工处理",
            "detail": (task.last_error or "").strip() or "任务当前无法继续，等待人工处理",
            "affected_task_ids": [
                affected.task_id
                for affected in tasks
                if task.task_id in blocked_by.get(affected.task_id, [])
            ],
            "actions": ["inspect", "retry", "hint", "reassign", "accept_risk"],
        }
        for task in tasks
        if task.status in (TaskStatus.BLOCKED, TaskStatus.FAILED)
    }

    fallback_run_dir = default_artifacts_root(store, Path(workspace_root).resolve()) / run_id
    delivery_acceptance = _build_delivery_acceptance(
        spec if spec_approved else None,
        plan if plan_approved else None,
        [event for event in events if event.state_revision <= snap["state_revision"]],
        run_dir,
        artifacts_root=resolved_artifacts_root,
        workspace_root=workspace_root,
        fallback_run_dir=fallback_run_dir,
    )
    post_dag = _build_post_dag_summary(
        events, snap["status"], run_dir, artifacts_root=resolved_artifacts_root
    )
    deliberation = _build_deliberation_view(
        events, spec, run_dir=run_dir, fallback_dir=fallback_run_dir
    )
    stage1_four_agent = (
        deliberation["stage1"].get("four_agent")
        if deliberation is not None and deliberation.get("stage1") is not None
        else None
    )
    deliberation_theater_model = build_deliberation_theater(
        run_id=run_id,
        events=events,
        four_agent=stage1_four_agent,
    )
    deliberation_theater = (
        deliberation_theater_model.model_dump(mode="json")
        if deliberation_theater_model is not None
        else None
    )
    stage2_view = deliberation["stage2"] if deliberation is not None else None
    stage2_persisted = (
        _read_deliberation_json(run_dir, fallback_run_dir, "deliberation-design.json") is not None
    )
    stage2_running = bool(
        stage2_view is not None
        and any(r.get("status") == "started" for r in stage2_view["rounds"])
    )

    receipt_by_task: dict[str, dict[str, Any]] = {}
    retries_by_task: dict[str, list[dict[str, Any]]] = {}
    for ev in events:
        if ev.event_type == ProviderTimeoutRetry.event_type:
            retry = ProviderTimeoutRetry.model_validate(ev.payload)
            retries_by_task.setdefault(retry.task_id, []).append(
                {**retry.model_dump(mode="json"), "event_seq": ev.event_seq, "actor": ev.actor}
            )
        if ev.event_type != "turn.receipt":
            continue
        validated_receipt = _safe_turn_receipt(ev.payload)
        if validated_receipt is None:
            continue
        recorded_task = validated_receipt.get("task_id")
        actor_prefix = ev.actor.split(":", 1)[0].strip().lower()
        if (
            isinstance(recorded_task, str)
            and recorded_task
            and actor_prefix not in ("momus", "argus")
        ):
            receipt_by_task[recorded_task] = validated_receipt

    workflow_name = str(snap.get("workflow_name") or "product_blueprint")
    workflow_view = build_workflow_view(
        workflow_name,
        events,
        snap["status"],
        spec_approved=spec_approved,
        design_approved=design_approved,
        plan_approved=plan_approved,
    )
    raw_last_error = workflow_view.get("last_error")
    if isinstance(raw_last_error, str) and raw_last_error.strip():
        workflow_view["last_error"] = redact_secrets(raw_last_error.strip())
    active_pause = _extract_active_pause(
        snap,
        events,
        workflow_view,
        spec=spec,
        spec_approved=spec_approved,
    )
    if active_pause is None or (
        active_pause.get("node") is None and active_pause.get("reason") is None
    ):
        preserve_legacy_paused = False
        if (
            active_pause is None
            and snap["status"]
            not in (
                RunStatus.RUNNING,
                RunStatus.COMPLETED,
                RunStatus.FAILED,
                RunStatus.CANCELLED,
                RunStatus.AWAITING_HUMAN,
                RunStatus.PAUSED,
            )
            and isinstance(workflow_view.get("paused"), Mapping)
        ):
            for ev in reversed(events):
                if ev.event_type in _PAUSE_BOUNDARY_EVENTS:
                    break
                if ev.event_type in ("graph.paused", "graph.node_paused"):
                    preserve_legacy_paused = True
                    break
        if preserve_legacy_paused:
            wf_paused_copy = dict(workflow_view["paused"])
            raw_wf_reason = wf_paused_copy.get("reason")
            if isinstance(raw_wf_reason, str) and raw_wf_reason.strip():
                wf_paused_copy["reason"] = redact_secrets(raw_wf_reason.strip())
            workflow_view["paused"] = wf_paused_copy
        else:
            workflow_view["paused"] = None
            fallback_status = {
                RunStatus.RUNNING: "running",
                RunStatus.COMPLETED: "completed",
                RunStatus.FAILED: "failed",
            }.get(snap["status"], "pending")
            _clear_stale_paused_nodes(workflow_view, replacement_status=fallback_status)
    else:
        paused_node_name = active_pause.get("node")
        keep_node = (
            paused_node_name
            if isinstance(paused_node_name, str) and paused_node_name
            else None
        )
        _clear_stale_paused_nodes(
            workflow_view,
            keep_node=keep_node,
            replacement_status="pending",
        )
        workflow_view["paused"] = dict(active_pause)
        if (
            keep_node is not None
            and keep_node in workflow_view.get("node_statuses", {})
            and workflow_view["node_statuses"][keep_node] != "paused"
        ):
            workflow_view["node_statuses"][keep_node] = "paused"
            for entry in workflow_view.get("nodes", []):
                if isinstance(entry, dict) and entry.get("name") == keep_node:
                    entry["status"] = "paused"
    failure_summary = _build_failure_summary(events, active_pause)
    blueprint_completed = is_blueprint_completed(
        plan=plan,
        plan_approved=plan_approved,
        run_status=snap["status"],
        stop_after=workflow_view.get("stop_after"),
    )

    is_supervised = (
        any(ev.stage == "graph" and ev.actor != "session" for ev in events)
        if supervised is None
        else supervised
    )
    try:
        strict_canonical = load_workflow(workflow_name).align_strict_canonical()
    except Exception:  # noqa: BLE001 - fallback for legacy/unknown workflows
        strict_canonical = True
    pending_resynthesis = is_supervised and has_pending_resynthesis(
        events,
        spec,
        spec_approved=spec_approved,
        strict_canonical=strict_canonical,
    )
    clarification_notes: list[dict[str, Any]] = []
    resynthesis_error: str | None = None
    if spec is not None:
        clarification_notes = [
            {
                "event_seq": event.event_seq,
                "created_at": event.created_at.isoformat(),
                "feedback": str(event.payload.get("feedback") or "").strip(),
                "consumed": consumed,
            }
            for event, consumed in clarification_note_states(events, spec_id=spec.spec_id)
        ]
        for event in reversed(events):
            if event.event_type == "spec.resynthesis_failed":
                if event.payload.get("spec_id") in (None, "", spec.spec_id):
                    raw_resynth_err = str(event.payload.get("error") or "").strip()
                    resynthesis_error = redact_secrets(raw_resynth_err) if raw_resynth_err else None
                    break
                continue
            if event.event_type in ("spec.resynthesized", "spec.saved") and (
                event.payload.get("spec_id") in (None, "", spec.spec_id)
            ):
                break
    else:
        last_craft_progress_seq = max(
            (
                event.event_seq
                for event in events
                if event.event_type
                in (
                    "craft.evidence_recorded",
                    "craft.architect_recorded",
                    "craft.build_completed",
                )
            ),
            default=0,
        )
        clarification_notes = [
            {
                "event_seq": event.event_seq,
                "created_at": event.created_at.isoformat(),
                "feedback": str(event.payload.get("note") or "").strip(),
                "consumed": event.event_seq < last_craft_progress_seq,
            }
            for event in events
            if event.event_type == "craft.clarification_recorded"
            and str(event.payload.get("note") or "").strip()
        ]

    live_progress = _live_task_progress(tasks, events)
    review_deferred, escape_rejections, escape_findings = _task_review_flags(tasks, events)
    dag_nodes: list[dict[str, Any]] = []
    dag_edges: list[dict[str, Any]] = []
    for order, t in enumerate(tasks):
        blocker = task_blockers.get(t.task_id)
        dependency_blockers = [] if blocker else blocked_by.get(t.task_id, [])
        retry_history = retries_by_task.get(t.task_id, [])
        provider_retry = retry_history[-1] if retry_history else None
        if provider_retry is not None and (
            provider_retry["phase"] != "started"
            or provider_retry["lease_generation"] != t.lease_generation
            or t.status not in (TaskStatus.RUNNING, TaskStatus.VERIFYING)
            or snap["status"] not in (RunStatus.RUNNING, RunStatus.PAUSED)
        ):
            provider_retry = None
        art = _read_task_artifacts(run_dir, t)
        stream = _build_subagent_stream(t, art)
        receipt = receipt_by_task.get(t.task_id) or _build_receipt(t, stream, art, order=order)
        manifest_md = str(art.get("manifest_md") or "") or _synthesize_manifest_md(t, art, receipt)
        unmet_deps = [
            dep
            for dep in t.depends_on
            if not (task_by_id.get(dep) and task_by_id[dep].status == TaskStatus.ACCEPTED)
        ]
        diag_tool = ""
        diag_output = ""
        diag_attribution = ""
        for c in t.acceptance_checks:
            if c.command and not diag_tool:
                diag_tool = f"{c.command} → {'通过' if c.passed else '失败'}"
        if blocker:
            parts = blocker["detail"].splitlines()
            diag_output = parts[0]
            diag_attribution = "；".join(parts[1:]) or "等待人工处理"
        if not diag_attribution and t.accepted_risk_reason:
            diag_attribution = f"未验证 · 人工接受：{t.accepted_risk_reason}"

        if not diag_output:
            if t.status == TaskStatus.ACCEPTED:
                diag_output = "全部检查通过"
            elif blueprint_completed and t.status == TaskStatus.WAITING:
                diag_output = "已冻结（未启动代码执行）"
            elif t.status == TaskStatus.READY or (
                t.status == TaskStatus.WAITING and not unmet_deps
            ):
                diag_output = "就绪待调度"
            elif t.status == TaskStatus.RUNNING:
                diag_output = "正在执行"
            elif t.status == TaskStatus.VERIFYING:
                diag_output = "正在验收"
            else:
                diag_output = "等待执行"

        if not diag_attribution:
            if t.status == TaskStatus.ACCEPTED:
                diag_attribution = "Argus 冷启动独立复核通过"
            elif blueprint_completed and t.status == TaskStatus.WAITING:
                diag_attribution = (
                    f"{workflow_name} 止步于计划阶段，可点击上方「转入沙盒执行」开始写代码"
                )
            elif t.status == TaskStatus.READY or (
                t.status == TaskStatus.WAITING and not unmet_deps
            ):
                diag_attribution = "无阻塞前置依赖，等待调度器认领执行"
            elif t.status in (TaskStatus.RUNNING, TaskStatus.VERIFYING):
                diag_attribution = "调度器已认领任务"
            elif unmet_deps:
                diag_attribution = f"等待前置产物解锁（{', '.join(unmet_deps)}）"
            else:
                diag_attribution = "等待前置产物解锁"

        dag_nodes.append(
            {
                "task_id": t.task_id,
                "title": t.title,
                "objective": t.objective,
                "status": t.status.value,
                "layer": layers.get(t.task_id, 0),
                "critical": t.task_id in crit_nodes,
                "attempt": t.attempt,
                "review_cycle": t.review_cycle,
                "max_cycles": t.max_cycles,
                "requirement_refs": t.requirement_refs,
                "design_refs": t.design_refs,
                "role": t.role,
                "kind": t.kind.value,
                "deliverables": t.deliverables,
                "depends_on": t.depends_on,
                "write_scope": t.write_scope,
                "read_scope": t.read_scope,
                "last_error": t.last_error,
                "provider_retry": provider_retry,
                "provider_retry_history": retry_history,
                "live_progress": live_progress[t.task_id],
                "blocked_by": dependency_blockers,
                "blocker": blocker,
                "accepted_risk_reason": t.accepted_risk_reason,
                "executor": "Hephaestus-1"
                if t.task_id.endswith(("1", "2", "3"))
                else "Hephaestus-2",
                "diagnostic_tool": diag_tool or "pytest -q",
                "diagnostic_output": diag_output,
                "diagnostic_attribution": diag_attribution,
                "acceptance_checks": [c.model_dump(mode="json") for c in t.acceptance_checks],
                "subagent_stream": stream,
                "terminal_lines": _build_terminal_lines(
                    t,
                    art,
                    blueprint_completed=blueprint_completed,
                    unmet_deps=unmet_deps,
                ),
                "receipt": receipt,
                "manifest_md": manifest_md,
                "artifacts": art,
                "review_deferred": review_deferred.get(t.task_id, False),
                "escape_hatch_rejections": escape_rejections.get(t.task_id, 0),
                "escape_hatch_findings": escape_findings.get(t.task_id, []),
            }
        )
        for dep in t.depends_on:
            dag_edges.append(
                {
                    "from": dep,
                    "to": t.task_id,
                    "critical": (dep, t.task_id) in crit_edges,
                    "blocked_edge": bool(dependency_blockers and blocked_by.get(dep)),
                }
            )

    ledger: BudgetLedger = snap["budget_ledger"]
    policy: BudgetPolicy = snap["budget_policy"]
    hitl_banner: dict[str, Any] | None = None
    if task_blockers:
        first_blocker = next(iter(task_blockers.values()))
        hitl_banner = {
            **first_blocker,
            "kind": "task_blocked",
            "tone": "danger",
        }
    elif snap["status"] == RunStatus.FAILED:
        f_node = workflow_view.get("failed_node") or "workflow"
        err_msg = workflow_view.get("last_error") or "模型调用超时或执行异常中断"
        hitl_banner = {
            "kind": "run_failed",
            "tone": "danger",
            "task_id": None,
            "failed_node": f_node,
            "headline": f"节点 {f_node} 执行中断，可从当前断点直接重试",
            "detail": err_msg,
            "actions": ["retry_workflow"],
        }
    elif snap["status"] == RunStatus.PAUSED:
        if _is_error_pause(active_pause) and active_pause and active_pause.get("reason"):
            p_node = active_pause.get("node") or active_pause.get("stage") or "workflow"
            hitl_banner = {
                "kind": "run_paused",
                "tone": "warn",
                "task_id": None,
                "failed_node": active_pause.get("node"),
                "headline": f"节点 {p_node} 执行受阻已暂停，等待人工处理",
                "detail": str(active_pause["reason"]),
                "actions": ["resume"],
            }
        else:
            hitl_banner = {
                "kind": "run_paused",
                "tone": "info",
                "task_id": None,
                "headline": "运行已暂停：当前停止派发新任务，等待人工恢复",
                "detail": "点击右上角「恢复运行」继续调度就绪任务",
                "actions": ["resume"],
            }
    elif pending_resynthesis and resynthesis_error:
        hitl_banner = {
            "kind": "resynthesis_failed",
            "tone": "danger",
            "task_id": None,
            "headline": "需求融合（Resynthesize）失败，可原地重试或补充说明",
            "detail": resynthesis_error,
            "actions": ["retry_workflow"],
        }
    elif pending_resynthesis:
        hitl_banner = {
            "kind": "resynthesizing",
            "tone": "info",
            "task_id": None,
            "headline": "正在将澄清与补充约束融合进 GoalSpec…",
            "detail": "融合完成后将生成新版本供您确认，期间暂不可批准旧版规格。",
            "actions": [],
        }
    elif spec is not None and not spec_approved and not (
        snap["status"] in (RunStatus.ALIGNING, RunStatus.RUNNING)
        and (
            workflow_view.get("current_node") == "critic"
            or (
                deliberation is not None
                and isinstance(deliberation.get("stage1"), dict)
                and isinstance(deliberation["stage1"].get("four_agent"), dict)
                and deliberation["stage1"]["four_agent"].get("active_phase")
                in ("decompose", "investigate", "debate", "synthesize")
            )
        )
    ):
        blockers = spec.unresolved_blockers()
        hitl_banner = {
            "kind": "spec_gate",
            "tone": "warn",
            "task_id": None,
            "headline": (
                f"待澄清与确认：GoalSpec ({spec.spec_id}) 含 {len(blockers)} 项未决阻断项"
                if blockers
                else f"关口 1 待批准：需求规格 {spec.spec_id} 已就绪，等待真人确认冻结"
            ),
            "detail": spec.goal,
            "actions": ["approve_spec"],
        }
    elif (
        stage2_view is not None
        and snap["status"] != RunStatus.CANCELLED
        and bool(stage2_view["options"])
        and stage2_view["decision"] is None
        and design is None
        and stage2_persisted
        and not stage2_running
    ):
        blocking_ids = stage2_view["unresolved_blocking_ids"]
        hitl_banner = {
            "kind": "direction_gate",
            "tone": "warn",
            "task_id": None,
            "headline": (
                f"关口 2a 待拍板：Stage 2 路线对比含 {len(blocking_ids)} 项未处置高危异议"
                if blocking_ids
                else "关口 2a 待拍板：请选择技术路线方向以展开 DesignSpec"
            ),
            "detail": f"共 {len(stage2_view['options'])} 条候选路线等待选型或局部修复。",
            "actions": ["dispose_dissent", "select_direction", "ask_and_repair", "add_option"],
        }
    elif design is not None and not design_approved:
        hitl_banner = {
            "kind": "design_gate",
            "tone": "warn",
            "task_id": None,
            "headline": (
                f"关口 2 待批准：DesignSpec {design.design_id} "
                f"（{len(design.modules)} 个模块）等待确认后再分解任务"
            ),
            "detail": design.architecture_summary,
            "actions": ["approve_design"],
        }
    elif plan is not None and not plan_approved:
        hitl_banner = {
            "kind": "plan_gate",
            "tone": "warn",
            "task_id": None,
            "headline": (
                f"关口 3 待批准：任务计划 {plan.plan_id}（共 {len(tasks)} 个任务）等待批准开工"
            ),
            "detail": (
                f"绑定需求指纹：{(plan.spec_hash or plan.design_hash or '')[:16]}…"
            ),
            "actions": ["approve_plan"],
        }
    elif blueprint_completed:
        hitl_banner = {
            "kind": "blueprint_completed",
            "tone": "ok",
            "task_id": None,
            "headline": f"产品蓝图已冻结完成：共 {len(tasks)} 个模块任务（止步于计划阶段）",
            "detail": (
                f"工作流 {workflow_name} 不含代码执行阶段；"
                "如需按此蓝图在隔离 git worktree 沙盒中编写代码并独立验收，"
                "可一键转入 full_sdlc_tdd。"
            ),
            "actions": ["promote_to_execute"],
        }
    elif (
        snap["status"] == RunStatus.AWAITING_HUMAN
        and plan is not None
        and plan_approved
        and not blueprint_completed
    ):
        if not ledger.can_reserve(policy):
            hitl_banner = {
                "kind": "budget_exhausted",
                "tone": "warn",
                "task_id": None,
                "headline": "已达到本轮显式预算上限，任务派发已暂停",
                "detail": "当前运行已耗尽显式配置的调用次数上限，未继续消耗任务重试次数。",
                "actions": [],
            }
        elif tasks and all(
            task.status in (TaskStatus.ACCEPTED, TaskStatus.CANCELLED) for task in tasks
        ):
            delivery_failed = bool(
                delivery_acceptance is not None
                and delivery_acceptance["counts"]["failed"] > 0
            )
            post_dag_failed = bool(
                post_dag is not None
                and post_dag["rounds"]
                and post_dag["rounds"][-1]["outcome"] in ("failed", "rejected")
            )
            latest_status = next(
                (
                    event
                    for event in reversed(events)
                    if event.event_type == "run.status_changed"
                    and event.payload.get("to") == RunStatus.AWAITING_HUMAN.value
                ),
                None,
            )
            status_failure = ""
            status_reason = ""
            if latest_status is not None:
                raw_failure = latest_status.payload.get("failure")
                if isinstance(raw_failure, str) and raw_failure.strip():
                    status_failure = raw_failure.strip()
                raw_reason = latest_status.payload.get("reason") or latest_status.payload.get(
                    "detail"
                )
                if isinstance(raw_reason, str) and raw_reason.strip():
                    status_reason = raw_reason.strip()
            blocking_status = bool(status_failure) or status_reason in (
                "post_dag_verification_failed",
                "review_output_invalid",
                "turn_cancelled",
            )
            failed = delivery_failed or post_dag_failed or blocking_status
            pieces: list[str] = []
            if status_failure:
                pieces.append(status_failure)
            elif blocking_status and status_reason:
                pieces.append(status_reason)
            if delivery_failed and delivery_acceptance is not None:
                failed_cnt = delivery_acceptance["counts"]["failed"]
                pieces.append(f"交付验收检查存在 {failed_cnt} 项失败")
            if post_dag is not None and post_dag["rounds"]:
                latest_round = post_dag["rounds"][-1]
                if not blocking_status or latest_round["outcome"] in ("failed", "rejected"):
                    pieces.append(latest_round["summary"])
            if not pieces:
                pieces.append(status_reason or "全部任务已验收，等待人工确认交付验收结果")
            deduped_pieces = list(dict.fromkeys(piece for piece in pieces if piece))
            hitl_banner = {
                "kind": "review_delivery",
                "tone": "danger" if failed else "warn",
                "task_id": None,
                "headline": (
                    "交付验收未通过：产品端到端验证或交付级复核仍需人工决策"
                    if failed
                    else "交付验收待人工确认：全部任务已验收，等待放行交付"
                ),
                "detail": "；".join(deduped_pieces),
                "actions": ["retry_workflow"],
            }
        elif compute_dispatchable_tasks(plan, max_concurrent=1) and not _is_error_pause(
            active_pause
        ):
            hitl_banner = {
                "kind": "ready_to_resume",
                "tone": "info",
                "task_id": None,
                "headline": "存在就绪任务待继续执行",
                "detail": "点击「从断点重试」即可继续调度剩余就绪任务。",
                "actions": ["retry_workflow"],
            }
    if (
        hitl_banner is None
        and snap["status"] == RunStatus.AWAITING_HUMAN
        and not stage2_running
        and _is_error_pause(active_pause)
        and active_pause is not None
        and (active_pause.get("reason") or active_pause.get("node"))
    ):
        p_node = active_pause.get("node") or active_pause.get("stage") or "workflow"
        hitl_banner = {
            "kind": "stage_paused",
            "tone": "warn",
            "task_id": None,
            "failed_node": active_pause.get("node"),
            "headline": f"节点 {p_node} 执行受阻已暂停，等待人工处理",
            "detail": str(active_pause.get("reason") or "工作流节点暂停，等待人工确认或重试"),
            "actions": ["retry_workflow"],
        }

    accepted_count = sum(1 for t in tasks if t.status == TaskStatus.ACCEPTED)
    verified_count = sum(
        1 for t in tasks if t.status == TaskStatus.ACCEPTED and not t.accepted_risk_reason
    )
    raw_input = spec.goal if spec is not None else str(snap["title"])
    triage_payload: dict[str, Any] | None = None
    for event in events:
        if event.event_type == "graph.input_recorded":
            recorded = str(event.payload.get("raw_input") or "").strip()
            if recorded:
                raw_input = recorded
        elif event.event_type == "intake.triaged":
            triage_payload = dict(event.payload)

    hermes_workers = _build_hermes_workers(store, run_id, workflow_name=workflow_name)
    latest_verification_verdict: str | None = None
    for ev in events:
        if ev.event_type == VERIFICATION_EVENT_ROUND_COMPLETED:
            v = str(ev.payload.get("verdict") or "").strip().lower()
            if v:
                latest_verification_verdict = v
    verification_passed = latest_verification_verdict == "pass"
    stage_pipeline = _build_stage_pipeline(
        snap,
        spec_approved,
        plan_approved,
        design_approved,
        stop_after=workflow_view.get("stop_after"),
        workflow_view=workflow_view,
        post_dag=post_dag,
        verification_passed=verification_passed,
    )
    effective_status = _derive_effective_run_status(
        snap["status"],
        workflow_view=workflow_view,
        stage_pipeline=stage_pipeline,
        hermes_workers=hermes_workers,
        post_dag=post_dag,
    )
    dynamic_execution_graph = _build_dynamic_execution_graph(
        run_id=run_id,
        title=str(snap["title"]),
        raw_input=raw_input,
        workflow_name=workflow_name,
        run_status=effective_status,
        events=events,
        hermes_workers=hermes_workers,
        post_dag=post_dag,
        active_pause=active_pause,
        ledger=ledger,
        created_at=str(snap["created_at"]),
    )
    effective_snap = (
        snap if effective_status == snap["status"] else {**snap, "status": effective_status}
    )
    board_state = classify_run_board(
        effective_snap,
        events,
        workflow_view=workflow_view,
    )
    recent_progress, key_outputs = _build_run_progress(
        effective_snap, events, dag_nodes, run_dir, hermes_workers=hermes_workers
    )
    return {
        "run_id": snap["run_id"],
        "title": snap["title"],
        "raw_input": raw_input,
        "workspace_root": snap.get("workspace_root") or str(Path(workspace_root).resolve()),
        "mode": snap["mode"].value,
        "status": effective_status.value,
        "status_badge": board_state.status_badge,
        "state_revision": snap["state_revision"],
        "created_at": snap["created_at"],
        "updated_at": snap["updated_at"],
        "workflow_name": workflow_name,
        "workflow": workflow_view,
        "blueprint_completed": blueprint_completed,
        "triage": triage_payload,
        "recent_progress": recent_progress,
        "key_outputs": key_outputs,
        "spec_approved": spec_approved,
        "design_approved": design_approved,
        "plan_approved": plan_approved,
        "stage_pipeline": stage_pipeline,
        "budget": {
            "calls_used": ledger.llm_calls_used,
            "calls_reserved": ledger.llm_calls_reserved,
            "max_calls": policy.max_llm_calls,
            "input_tokens": ledger.input_tokens,
            "output_tokens": ledger.output_tokens,
            "reasoning_tokens": ledger.reasoning_tokens,
            "cache_read_tokens": ledger.cache_read_tokens,
            "cache_write_tokens": ledger.cache_write_tokens,
            "cache_hit_rate": ledger.cache_hit_rate,
            "total_tokens": ledger.total_tokens,
            "unknown_outcome_calls": ledger.unknown_outcome_calls,
        },
        "progress": {
            "accepted_tasks": accepted_count,
            "verified_tasks": verified_count,
            "total_tasks": len(tasks),
            "ratio_text": f"{accepted_count} / {len(tasks)}",
        },
        "hitl_banner": hitl_banner,
        "active_pause": active_pause,
        "failure_summary": failure_summary,
        "approval_reviews": approval_reviews,
        "pending_resynthesis": pending_resynthesis,
        "resynthesis_error": resynthesis_error,
        "unresolved_blockers": (
            [item.model_dump(mode="json") for item in spec.unresolved_blocker_items()]
            if spec is not None and not spec_approved
            else []
        ),
        "clarification_notes": clarification_notes,
        "deliberation": deliberation,
        "deliberation_theater": deliberation_theater,
        "spec": spec.model_dump(mode="json") if spec else None,
        "design": design.model_dump(mode="json") if design else None,
        "plan": plan.model_dump(mode="json") if plan else None,
        "dag": {
            "nodes": dag_nodes,
            "edges": dag_edges,
        },
        "swimlanes": _build_swimlanes(tasks, events),
        "waterfall_turns": _build_waterfall_turns(
            spec,
            tasks,
            {node["task_id"]: node for node in dag_nodes},
            receipt_by_task,
            events,
            spec_approved=spec_approved,
            post_dag=post_dag,
        ),
        "traceability_matrix": _build_traceability_matrix(
            spec, tasks, design, delivery_acceptance=delivery_acceptance
        ),
        "delivery_acceptance": delivery_acceptance,
        "post_dag": post_dag,
        "hermes_workers": hermes_workers,
        "dynamic_execution_graph": dynamic_execution_graph,
        "events": [e.model_dump(mode="json") for e in events[-80:]],
        "latest_event_seq": events[-1].event_seq if events else 0,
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


def _resolve_workspace_meta(
    store: RunStore,
    snap: Mapping[str, Any],
    workspaces: Mapping[str, Mapping[str, Any]] | None,
    workspaces_by_root: Mapping[str, Mapping[str, Any]] | None,
) -> tuple[str | None, str]:
    workspace_id = snap.get("workspace_id")
    if isinstance(workspace_id, str) and workspace_id:
        workspace = workspaces.get(workspace_id) if workspaces is not None else None
        if workspace is None:
            workspace = store.get_workspace(workspace_id)
        if workspace is not None:
            return str(workspace["workspace_id"]), str(workspace["name"])
    root = snap.get("workspace_root")
    if isinstance(root, str) and root.strip():
        canonical = store.canonical_root(root)
        matched = (
            workspaces_by_root.get(canonical)
            if workspaces_by_root is not None
            else store.get_workspace_by_root(canonical)
        )
        if matched is not None:
            return str(matched["workspace_id"]), str(matched["name"])
        return None, Path(root).name or "Workspace"
    return None, "Unassigned"


def build_run_summary(
    store: RunStore,
    run_id: str,
    *,
    workspaces: Mapping[str, Mapping[str, Any]] | None = None,
    workspaces_by_root: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Derive one Oracle Board card from the canonical deterministic classifier."""
    snap = store.get_run(run_id, include_approval_baselines=True)
    events = store.list_events(run_id, after_seq=0)
    approved = snap["artifact_approved"]
    workflow_name = str(snap.get("workflow_name") or "product_blueprint")
    workflow_view = build_workflow_view(
        workflow_name,
        events,
        snap["status"],
        spec_approved=approved[ApprovalTarget.GOAL_SPEC],
        design_approved=approved[ApprovalTarget.DESIGN_SPEC],
        plan_approved=approved[ApprovalTarget.TASK_PLAN],
    )
    stage_pipeline = _build_stage_pipeline(
        snap,
        approved[ApprovalTarget.GOAL_SPEC],
        approved[ApprovalTarget.TASK_PLAN],
        approved[ApprovalTarget.DESIGN_SPEC],
        stop_after=workflow_view.get("stop_after"),
        workflow_view=workflow_view,
    )
    hermes_workers = _build_hermes_workers(store, run_id, workflow_name=workflow_name)
    effective_status = _derive_effective_run_status(
        snap["status"],
        workflow_view=workflow_view,
        stage_pipeline=stage_pipeline,
        hermes_workers=hermes_workers,
    )
    effective_snap = (
        snap if effective_status == snap["status"] else {**snap, "status": effective_status}
    )
    state = classify_run_board(effective_snap, events, workflow_view=workflow_view)
    resolved_ws_id, resolved_ws_name = _resolve_workspace_meta(
        store, snap, workspaces, workspaces_by_root
    )
    return {
        "run_id": str(snap["run_id"]),
        "title": str(snap["title"]),
        "mode": snap["mode"].value,
        "status": effective_status.value,
        "state_revision": int(snap["state_revision"]),
        "workflow_name": str(snap.get("workflow_name") or "product_blueprint"),
        "created_at": str(snap["created_at"]),
        "updated_at": str(snap["updated_at"]),
        "workspace_id": resolved_ws_id,
        "workspace_name": resolved_ws_name,
        "workspace_mode": str(snap.get("workspace_mode") or "brownfield"),
        "task_type": str(snap.get("task_type") or "feature"),
        "ball_holder": state.ball_holder,
        "active_god": state.active_god,
        "pending_action": state.pending_action,
        "worktree_branch": state.worktree_branch,
        "status_badge": state.status_badge,
        "is_archived": state.is_archived,
    }


def aggregate_pantheon(runs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    seats: list[dict[str, Any]] = []
    for god, role_label in PANTHEON_SEATS:
        held = [
            run
            for run in runs
            if run["active_god"] == god and run["ball_holder"] in ("agent", "human")
        ]
        active_count = sum(1 for run in held if run["ball_holder"] == "agent")
        waiting_count = sum(1 for run in held if run["ball_holder"] == "human")
        seats.append(
            {
                "god": god,
                "role_label": role_label,
                "state": (
                    "waiting_on_human"
                    if waiting_count > 0
                    else ("working" if active_count > 0 else "idle")
                ),
                "active_count": active_count,
                "waiting_count": waiting_count,
                "oracle_ids": [str(run["run_id"]) for run in held],
            }
        )
    return seats


@dataclass(frozen=True)
class FederatedWorkspaceIndex:
    """Canonical workspace directory merged across root and federated project stores."""

    workspaces: tuple[dict[str, Any], ...]
    by_id: dict[str, dict[str, Any]]
    by_root: dict[str, dict[str, Any]]
    aliases_by_canonical_id: dict[str, frozenset[str]]


def build_federated_workspace_index(
    stores: Sequence[RunStore],
    *,
    fallback_workspaces: Sequence[Mapping[str, Any]] = (),
) -> FederatedWorkspaceIndex:
    """Merge workspaces across stores by canonical ``root_path`` (earlier store wins)."""
    canonical_list: list[dict[str, Any]] = []
    by_root: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    aliases: dict[str, set[str]] = {}

    def _ingest(item: Mapping[str, Any]) -> None:
        ws_id = str(item.get("workspace_id") or "").strip()
        raw_root = str(item.get("root_path") or "").strip()
        if not ws_id or not raw_root:
            return
        canonical_root = RunStore.canonical_root(raw_root)
        existing = by_root.get(canonical_root)
        if existing is None:
            if ws_id in by_id:
                return
            entry: dict[str, Any] = {
                "workspace_id": ws_id,
                "name": str(item.get("name") or Path(canonical_root).name or "workspace"),
                "root_path": canonical_root,
                "is_git_repo": bool(item.get("is_git_repo", False)),
                "default_branch": item.get("default_branch"),
                "created_at": str(item.get("created_at") or ""),
                "updated_at": str(item.get("updated_at") or ""),
            }
            canonical_list.append(entry)
            by_root[canonical_root] = entry
            by_id[ws_id] = entry
            aliases[ws_id] = {ws_id}
            return
        canonical_id = str(existing["workspace_id"])
        by_id.setdefault(ws_id, existing)
        aliases[canonical_id].add(ws_id)

    for idx, current_store in enumerate(stores):
        try:
            workspace_rows = current_store.list_workspaces()
        except sqlite3.Error:
            if idx == 0:
                raise
            continue
        for item in workspace_rows:
            _ingest(item)

    for fallback_item in fallback_workspaces:
        _ingest(fallback_item)

    return FederatedWorkspaceIndex(
        workspaces=tuple(canonical_list),
        by_id=by_id,
        by_root=by_root,
        aliases_by_canonical_id={k: frozenset(v) for k, v in aliases.items()},
    )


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


def _row_matches_workspace_filter(
    row: Mapping[str, Any],
    *,
    requested_workspace_id: str,
    target_workspace: Mapping[str, Any] | None,
    accepted_ids: frozenset[str],
) -> bool:
    row_ws_id = row.get("workspace_id")
    if isinstance(row_ws_id, str) and row_ws_id:
        if target_workspace is None:
            return row_ws_id == requested_workspace_id
        return row_ws_id in accepted_ids
    if target_workspace is None:
        return False
    row_root = row.get("workspace_root")
    if not isinstance(row_root, str) or not row_root.strip():
        return False
    return RunStore.canonical_root(row_root) == str(target_workspace["root_path"])


def build_board_payload(
    store: RunStore,
    *,
    limit: int | None = 50,
    workspace_id: str | None = None,
    workspace_mode: str | None = None,
    task_type: str | None = None,
    ball_holder: str | None = None,
    include_archived: bool = False,
    extra_stores: Sequence[RunStore] = (),
    fallback_workspaces: Sequence[Mapping[str, Any]] = (),
    workspace_index: FederatedWorkspaceIndex | None = None,
) -> dict[str, Any]:
    all_stores: tuple[RunStore, ...] = (store, *extra_stores)
    ws_index = (
        workspace_index
        if workspace_index is not None
        else build_federated_workspace_index(
            all_stores, fallback_workspaces=fallback_workspaces
        )
    )
    target_ws = ws_index.by_id.get(workspace_id) if workspace_id is not None else None
    accepted_ids: frozenset[str] = (
        ws_index.aliases_by_canonical_id.get(str(target_ws["workspace_id"]), frozenset())
        if target_ws is not None
        else frozenset()
    )
    active_workspace_id = (
        str(target_ws["workspace_id"]) if target_ws is not None else workspace_id
    )

    seen_run_ids: set[str] = set()
    ordered_entries: list[tuple[int, int, dict[str, Any]]] = []
    for store_idx, current_store in enumerate(all_stores):
        try:
            rows = current_store.list_runs(
                limit=None,
                workspace_id=workspace_id if len(all_stores) == 1 and target_ws is None else None,
                workspace_mode=workspace_mode,
                task_type=task_type,
                include_archived=include_archived,
            )
        except sqlite3.Error:
            if store_idx == 0:
                raise
            continue
        for row_idx, row in enumerate(rows):
            run_id = str(row["run_id"])
            if run_id in seen_run_ids:
                continue
            seen_run_ids.add(run_id)
            if workspace_id is not None and not _row_matches_workspace_filter(
                row,
                requested_workspace_id=workspace_id,
                target_workspace=target_ws,
                accepted_ids=accepted_ids,
            ):
                continue
            try:
                summary = build_run_summary(
                    current_store,
                    run_id,
                    workspaces=ws_index.by_id,
                    workspaces_by_root=ws_index.by_root,
                )
            except NotFoundError:
                continue
            except sqlite3.Error:
                if store_idx == 0:
                    raise
                continue
            ordered_entries.append((store_idx, row_idx, summary))

    if len(all_stores) > 1:
        ordered_entries.sort(
            key=lambda item: (
                _iso_sort_timestamp(item[2].get("updated_at")),
                _iso_sort_timestamp(item[2].get("created_at")),
                -item[0],
                -item[1],
            ),
            reverse=True,
        )

    summaries = [item[2] for item in ordered_entries]
    pending_ruling_total = sum(
        1 for summary in summaries if summary["ball_holder"] == "human"
    )
    runs = [
        summary
        for summary in summaries
        if ball_holder is None or summary["ball_holder"] == ball_holder
    ]
    if limit is not None:
        cap = max(limit, 0)
        if ball_holder is None and cap > 0:
            active_runs = [
                item for item in runs if item["ball_holder"] in ("human", "agent")
            ]
            done_runs = [
                item for item in runs if item["ball_holder"] not in ("human", "agent")
            ]
            remaining = max(cap - len(active_runs), 0)
            runs = [*active_runs, *done_runs[:remaining]]
        else:
            runs = runs[:cap]
    return {
        "ok": True,
        "runs": runs,
        "default_run_id": runs[0]["run_id"] if runs else None,
        "pantheon": aggregate_pantheon(summaries),
        "pending_ruling_total": pending_ruling_total,
        "active_workspace_id": active_workspace_id,
    }


def build_workspace_counts(
    store: RunStore,
    *,
    extra_stores: Sequence[RunStore] = (),
    fallback_workspaces: Sequence[Mapping[str, Any]] = (),
    workspace_index: FederatedWorkspaceIndex | None = None,
) -> dict[str, dict[str, int]]:
    """Count active/waiting Oracles per canonical workspace via the same classifier."""
    all_stores: tuple[RunStore, ...] = (store, *extra_stores)
    ws_index = (
        workspace_index
        if workspace_index is not None
        else build_federated_workspace_index(
            all_stores, fallback_workspaces=fallback_workspaces
        )
    )
    counts = {
        str(workspace["workspace_id"]): {
            "active_oracle_count": 0,
            "pending_ruling_count": 0,
        }
        for workspace in ws_index.workspaces
    }
    board = build_board_payload(
        store,
        limit=None,
        include_archived=False,
        extra_stores=extra_stores,
        fallback_workspaces=fallback_workspaces,
        workspace_index=ws_index,
    )
    for run in board["runs"]:
        workspace_id = run["workspace_id"]
        if not isinstance(workspace_id, str) or workspace_id not in counts:
            continue
        if run["ball_holder"] == "agent":
            counts[workspace_id]["active_oracle_count"] += 1
        elif run["ball_holder"] == "human":
            counts[workspace_id]["pending_ruling_count"] += 1
    return counts


_DELIVERY_VERSION_RE = re.compile(r"sha256:[a-f0-9]{64}")
_DELIVERY_RECEIPT_ID_RE = re.compile(r"delivery-[a-f0-9]{12}")
_DELIVERY_SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules"})


def _valid_artifact_segment(part: str) -> bool:
    return bool(part) and part not in (".", "..") and "/" not in part and "\\" not in part


def _open_safe_artifact_bytes(trusted_root: Path, *parts: str) -> bytes | None:
    """Read one regular file strictly under ``trusted_root`` without following symlinks."""
    if not parts or not all(_valid_artifact_segment(part) for part in parts):
        return None
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    if os.open not in os.supports_dir_fd or not o_directory or not o_nofollow:
        return None
    dir_flags = os.O_RDONLY | o_directory | o_nofollow
    file_flags = os.O_RDONLY | o_nofollow | getattr(os, "O_NONBLOCK", 0)
    try:
        root_resolved = trusted_root.resolve()
        if not root_resolved.is_dir():
            return None
        cur_fd = os.open(str(root_resolved), os.O_RDONLY | o_directory)
        try:
            for directory in parts[:-1]:
                nxt_fd = os.open(directory, dir_flags, dir_fd=cur_fd)
                os.close(cur_fd)
                cur_fd = nxt_fd
            fd = os.open(parts[-1], file_flags, dir_fd=cur_fd)
        finally:
            os.close(cur_fd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _evidence_log_path(run_dir: Path, receipt_id: str, position: int) -> Path:
    path = run_dir.resolve() / "artifacts" / receipt_id / f"check-{position}.log"
    if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Delivery evidence log must be a regular file")
    return path


def read_delivery_log(run_dir: Path, evidence: dict[str, Any]) -> bytes | None:
    """Read the complete log for a delivery-check evidence reference."""
    try:
        receipt_id = evidence.get("receipt_id")
        position = evidence.get("check_position")
        if (
            not isinstance(receipt_id, str)
            or not _DELIVERY_RECEIPT_ID_RE.fullmatch(receipt_id)
            or type(position) is not int
            or position < 1
        ):
            return None
        path = _evidence_log_path(run_dir, receipt_id, position)
        log = path.read_bytes()
        return log if sha256(log).hexdigest() == evidence["log_hash"] else None
    except (OSError, ValueError, RuntimeError):
        return None


def _current_delivery_receipt(events: list[RunEvent], plan: TaskPlan) -> RunEvent | None:
    for event in reversed(events):
        if event.event_type in {"plan.saved", "task.leased", "task.retried_by_human"}:
            return None
        if event.event_type == "delivery.checks_completed" and event.actor == "chronos":
            receipt = event.payload
            if (
                receipt.get("plan_hash") == plan.content_hash
                and receipt.get("spec_hash") == plan.spec_hash
            ):
                return event
            return None
    return None


def _delivery_check_evidence(
    run_dir: Path, event: RunEvent, position: int, key: tuple[str, int]
) -> tuple[dict[str, Any] | None, str]:
    receipt = event.payload
    version = receipt.get("delivery_version")
    receipt_id = receipt.get("receipt_id")
    results = receipt.get("results")
    if not isinstance(results, list) or len(results) < position:
        return None, "缺少此条件的实际执行记录"
    result = results[position - 1]
    if (
        not isinstance(result, dict)
        or type(result.get("criterion_index")) is not int
        or (result.get("requirement_id"), result.get("criterion_index")) != key
    ):
        return None, "执行记录无法定位到此条件"
    raw_reason = result.get("reason")
    if isinstance(raw_reason, str) and raw_reason:
        return None, raw_reason
    if (
        not isinstance(version, str)
        or not _DELIVERY_VERSION_RE.fullmatch(version)
        or result.get("delivery_version") != version
    ):
        return None, "无法确认执行记录对应当前交付版本"
    exit_code = result.get("exit_code")
    if (
        not isinstance(receipt_id, str)
        or not _DELIVERY_RECEIPT_ID_RE.fullmatch(receipt_id)
        or type(exit_code) is not int
        or not 0 <= exit_code < 126
    ):
        return None, "缺少可核验的验收日志或退出码"
    try:
        log_path = _evidence_log_path(run_dir, receipt_id, position)
        with log_path.open("rb") as log_file:
            if file_digest(log_file, "sha256").hexdigest() != result.get("log_hash"):
                return None, "验收日志与记录的指纹不一致"
            log_file.seek(0)
            log = log_file.read(8001)
    except (OSError, ValueError, RuntimeError):
        return None, "验收日志缺失或不可读"
    return {
        "delivery_version": version,
        "event_seq": event.event_seq,
        "receipt_id": receipt_id,
        "check_position": position,
        "log_hash": result["log_hash"],
        "exit_code": exit_code,
        "log": log[:8000].decode("utf-8", errors="replace") + ("\n…" if len(log) > 8000 else ""),
    }, "" if exit_code == 0 else f"验收命令退出码 {exit_code}，详见执行日志"


def _open_safe_dir_fd(trusted_root: Path, *parts: str) -> int | None:
    """Walk ``trusted_root / *parts`` as directories via dirfd + ``O_NOFOLLOW``."""
    if not parts or not all(_valid_artifact_segment(part) for part in parts):
        return None
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    if os.open not in os.supports_dir_fd or not o_directory or not o_nofollow:
        return None
    dir_flags = os.O_RDONLY | o_directory | o_nofollow
    try:
        root_resolved = trusted_root.resolve()
        if not root_resolved.is_dir():
            return None
        cur_fd = os.open(str(root_resolved), os.O_RDONLY | o_directory)
        try:
            for directory in parts:
                nxt_fd = os.open(directory, dir_flags, dir_fd=cur_fd)
                os.close(cur_fd)
                cur_fd = nxt_fd
        except OSError:
            os.close(cur_fd)
            return None
    except OSError:
        return None
    try:
        if not stat.S_ISDIR(os.fstat(cur_fd).st_mode):
            os.close(cur_fd)
            return None
        return cur_fd
    except OSError:
        os.close(cur_fd)
        return None


def _inspect_safe_overlay_dir(
    trusted_root: Path, run_name: str
) -> tuple[Path, int, list[str]] | None:
    """Inspect ``trusted_root / run_name / 'accepted_overlay'`` via open dirfds only."""
    if os.scandir not in os.supports_fd:
        return None
    fd = _open_safe_dir_fd(trusted_root, run_name, "accepted_overlay")
    if fd is None:
        return None
    overlay_path = trusted_root.resolve() / run_name / "accepted_overlay"
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    top_entries: list[str] = []
    file_count = 0
    visited = 0
    stack: list[tuple[int, bool]] = [(fd, True)]
    try:
        while stack and visited < 5000:
            cur_fd, is_top = stack.pop()
            try:
                with os.scandir(cur_fd) as entries:
                    batch = sorted(entries, key=lambda item: item.name)
                for entry in batch:
                    visited += 1
                    if visited > 5000:
                        break
                    try:
                        if entry.is_symlink():
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                        is_file = entry.is_file(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_dir:
                        if entry.name in _DELIVERY_SKIP_DIRS:
                            continue
                        if is_top and len(top_entries) < 12:
                            top_entries.append(f"{entry.name}/")
                        try:
                            child_fd = os.open(entry.name, dir_flags, dir_fd=cur_fd)
                        except OSError:
                            continue
                        stack.append((child_fd, False))
                    elif is_file:
                        file_count += 1
                        if is_top and len(top_entries) < 12:
                            top_entries.append(entry.name)
            finally:
                os.close(cur_fd)
    except OSError:
        return None
    finally:
        for leftover_fd, _ in stack:
            with suppress(OSError):
                os.close(leftover_fd)
    if file_count == 0:
        return None
    return overlay_path, file_count, top_entries


def _build_lightweight_delivery_output(
    spec: GoalSpec,
    run_dir: Path,
    *,
    artifacts_root: Path | None = None,
    workspace_root: Path | str | None = None,
    fallback_run_dir: Path | None = None,
) -> dict[str, Any] | None:
    primary_root = artifacts_root if artifacts_root is not None else run_dir.parent
    inspected = _inspect_safe_overlay_dir(primary_root, run_dir.name)
    if inspected is None and fallback_run_dir is not None:
        inspected = _inspect_safe_overlay_dir(fallback_run_dir.parent, fallback_run_dir.name)
    if inspected is None:
        return None
    resolved_overlay, file_count, top_entries = inspected
    resolved_ws = Path(workspace_root).resolve() if workspace_root else resolved_overlay
    return {
        "output_dir": str(resolved_overlay),
        "windows_output_dir": None,
        "workspace_root": str(resolved_ws),
        "same_as_workspace": resolved_overlay == resolved_ws,
        "file_count": file_count,
        "top_level_entries": top_entries,
        "deliverable_kind": spec.deliverable_kind.value if spec.deliverable_kind else None,
        "entrypoint": None,
        "launch_command": None,
        "windows_launch_command": None,
    }


def _build_delivery_acceptance(
    spec: GoalSpec | None,
    plan: TaskPlan | None,
    events: list[RunEvent],
    run_dir: Path,
    *,
    artifacts_root: Path | None = None,
    workspace_root: Path | str | None = None,
    fallback_run_dir: Path | None = None,
) -> dict[str, Any] | None:
    if spec is None:
        return None
    counts = {"passed": 0, "failed": 0, "unverified": 0}
    rows = []
    mappings: dict[tuple[str, int], list[int]] = defaultdict(list)
    risks: dict[str, list[str]] = defaultdict(list)
    receipt = None
    if plan is not None and (plan.spec_id, plan.spec_hash) == (spec.spec_id, spec.content_hash):
        receipt = _current_delivery_receipt(events, plan)
        for position, check in enumerate(plan.delivery_checks, start=1):
            mappings[check.requirement_id, check.criterion_index].append(position)
        for task in plan.tasks:
            if task.accepted_risk_reason:
                for requirement_id in task.requirement_refs:
                    risks[requirement_id].append(f"{task.task_id}：{task.accepted_risk_reason}")

    requirement_counts = Counter(req.id for req in spec.requirements)
    for req in spec.requirements:
        for index, text in enumerate(req.acceptance_criteria, start=1):
            key = (req.id, index)
            status = "unverified"
            evidence = None
            positions = mappings.get(key, [])
            risk_reasons = list(dict.fromkeys(risks[req.id]))
            if risk_reasons:
                reason = "人工接受风险：" + "；".join(risk_reasons)
            elif requirement_counts[req.id] != 1 or len(positions) != 1:
                reason = "缺少此条件与交付验收检查的可靠映射"
            elif receipt is None:
                reason = "缺少与当前交付版本对应的实际执行记录"
            else:
                evidence, reason = _delivery_check_evidence(run_dir, receipt, positions[0], key)
                if evidence:
                    status = "passed" if evidence["exit_code"] == 0 else "failed"

            counts[status] += 1
            rows.append(
                {
                    "requirement_id": req.id,
                    "criterion_index": index,
                    "text": text,
                    "status": status,
                    "reason": reason,
                    "risk_accepted": bool(risk_reasons),
                    "evidence": evidence,
                }
            )
    output = _build_lightweight_delivery_output(
        spec,
        run_dir,
        artifacts_root=artifacts_root,
        workspace_root=workspace_root,
        fallback_run_dir=fallback_run_dir,
    )
    return {
        "spec_id": spec.spec_id,
        "spec_version": spec.version,
        "spec_hash": spec.content_hash,
        "counts": counts,
        "criteria": rows,
        "output": output,
    }


# Backward-compatible re-export: demo seeding historically lived in this module.
from olympus.web.demos import seed_demo_runs  # noqa: E402, F401 - lazy bottom re-export avoids circular import with demos.py

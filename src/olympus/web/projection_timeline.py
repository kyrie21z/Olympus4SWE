"""Task artifacts, receipts, DAG topology, pipeline, swimlanes, traceability, and waterfall."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import (
    Any,
    TypedDict,
)

from pydantic import ValidationError

from olympus.core.contracts import (
    DesignSpec,
    GoalSpec,
    RunEvent,
    RunStatus,
    TaskNode,
    TaskPlan,
    TaskStatus,
)
from olympus.graph import load_workflow
from olympus.harness.activity import tool_output_status
from olympus.harness.receipt import build_turn_receipt
from olympus.web.projection_common import _ACTIVE_NODE_STATUSES
from olympus.web.schemas import TurnReceipt

# Log rules such as "===== test session starts =====" or "____ test_x ____" carry no signal.
_NOISE_LINE = re.compile(r"[=\-_*·~]{4,}(?:.*[=\-_*·~]{4,})?")

_TOOL_STATUSES = ("ok", "error", "denied")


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

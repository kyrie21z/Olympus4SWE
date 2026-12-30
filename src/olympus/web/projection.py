"""Deterministic event-sourced projection facade for the Ariadne Web Console."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from olympus.core.contracts import (
    ApprovalTarget,
    BudgetLedger,
    BudgetPolicy,
    DesignSpec,
    GoalSpec,
    ProviderTimeoutRetry,
    RunStatus,
    TaskPlan,
    TaskStatus,
)
from olympus.core.dag import compute_dispatchable_tasks
from olympus.core.host_exec_policy import redact_secrets
from olympus.core.store import RunStore
from olympus.core.verification_contracts import VERIFICATION_EVENT_ROUND_COMPLETED
from olympus.graph import load_workflow
from olympus.graph.progress import (
    build_workflow_view,
    classify_run_board,
    is_blueprint_completed,
)
from olympus.stages.align import (
    clarification_note_states,
    has_pending_resynthesis,
)
from olympus.stages.common import default_artifacts_root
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
from olympus.web.projection_board import (
    FederatedWorkspaceIndex,
    _resolve_workspace_meta,
    _row_matches_workspace_filter,
    aggregate_pantheon,
    build_board_payload,
    build_federated_workspace_index,
    build_run_summary,
    build_workspace_counts,
)
from olympus.web.projection_common import (
    _ACTIVE_NODE_STATUSES,
    _ACTIVE_POST_DAG_STATUSES,
    _ACTIVE_WORKER_STATUSES,
    _EXPLICIT_PAUSE_EVENTS,
    _GATE_PAUSE_NODES,
    _HERMES_BEARER_RE,
    _NON_ERROR_PAUSE_KINDS,
    _PAUSE_BOUNDARY_EVENTS,
    _ROUTINE_PAUSE_REASONS,
    _build_failure_summary,
    _build_hermes_workers,
    _build_run_progress,
    _classify_pause_kind,
    _clear_stale_paused_nodes,
    _derive_effective_run_status,
    _duration_ms_between,
    _extract_active_pause,
    _extract_pause_node,
    _extract_pause_reason,
    _has_craft_unresolved_questions_before,
    _hermes_progress_summary,
    _is_error_pause,
    _is_explicit_pause_event,
    _iso_sort_timestamp,
    _node_phase_from_workflow,
    _parse_iso_dt,
    _scrub_worker_text,
)
from olympus.web.projection_deliberation import (
    _LOGGER,
    _build_deliberation_view,
    _build_stage1_deliberation,
    _build_stage2_deliberation,
    _interjection_payload,
    _is_stage1_deliberation_event,
    _project_live_four_agent,
    _read_deliberation_json,
)
from olympus.web.projection_delivery import (
    _DELIVERY_RECEIPT_ID_RE,
    _DELIVERY_SKIP_DIRS,
    _DELIVERY_VERSION_RE,
    _build_delivery_acceptance,
    _build_lightweight_delivery_output,
    _build_post_dag_summary,
    _current_delivery_receipt,
    _delivery_check_evidence,
    _evidence_log_path,
    _inspect_safe_overlay_dir,
    _latest_post_dag_verdict,
    _open_safe_artifact_bytes,
    _open_safe_dir_fd,
    _post_dag_round_entry,
    _valid_artifact_segment,
    read_delivery_log,
)
from olympus.web.projection_dynamic_graph import (
    _DYNAMIC_HERMES_EVENT_TYPES,
    _HERMES_VERIFIER_ROUND_RE,
    _PLAN_PHASE_LABELS,
    _PLAN_PHASE_TO_ROLE,
    _build_dynamic_execution_graph,
    _classify_dynamic_actor_role,
    _normalize_worker_graph_status,
    _parse_plan_steps_payload,
    _settled_event_tokens,
)
from olympus.web.projection_timeline import (
    _GRAPH_PHASE_TO_PIPELINE_STAGE,
    _NOISE_LINE,
    _PIPELINE_STAGES,
    _TOOL_STATUSES,
    TaskBlocker,
    _build_receipt,
    _build_stage_pipeline,
    _build_subagent_stream,
    _build_swimlanes,
    _build_terminal_lines,
    _build_traceability_matrix,
    _build_waterfall_turns,
    _compute_dag_layers_and_critical_path,
    _diff_line_stats,
    _legacy_tool_trace_steps,
    _live_task_progress,
    _parse_tool_trace_line,
    _read_task_artifacts,
    _receipt_events,
    _receipt_tool_count,
    _receipt_tool_duration_ms,
    _safe_turn_receipt,
    _stage_pipeline_from_workflow_view,
    _stage_spans_ms,
    _synthesize_manifest_md,
    _synthesize_tool_stream,
    _tail_lines,
    _task_review_flags,
    _tool_trace_step,
    read_recorded_attempt,
)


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


# Backward-compatible re-export: demo seeding historically lived in this module.
from olympus.web.demos import seed_demo_runs  # noqa: E402 - lazy bottom re-export avoids circular import with demos.py

__all__ = [
    "FederatedWorkspaceIndex",
    "TaskBlocker",
    "_ACTIVE_NODE_STATUSES",
    "_ACTIVE_POST_DAG_STATUSES",
    "_ACTIVE_WORKER_STATUSES",
    "_DELIVERY_RECEIPT_ID_RE",
    "_DELIVERY_SKIP_DIRS",
    "_DELIVERY_VERSION_RE",
    "_DYNAMIC_HERMES_EVENT_TYPES",
    "_EXPLICIT_PAUSE_EVENTS",
    "_GATE_PAUSE_NODES",
    "_GRAPH_PHASE_TO_PIPELINE_STAGE",
    "_HERMES_BEARER_RE",
    "_HERMES_VERIFIER_ROUND_RE",
    "_LOGGER",
    "_NOISE_LINE",
    "_NON_ERROR_PAUSE_KINDS",
    "_PAUSE_BOUNDARY_EVENTS",
    "_PIPELINE_STAGES",
    "_PLAN_PHASE_LABELS",
    "_PLAN_PHASE_TO_ROLE",
    "_ROUTINE_PAUSE_REASONS",
    "_TOOL_STATUSES",
    "_build_deliberation_view",
    "_build_delivery_acceptance",
    "_build_dynamic_execution_graph",
    "_build_failure_summary",
    "_build_hermes_workers",
    "_build_lightweight_delivery_output",
    "_build_post_dag_summary",
    "_build_receipt",
    "_build_run_progress",
    "_build_stage1_deliberation",
    "_build_stage2_deliberation",
    "_build_stage_pipeline",
    "_build_subagent_stream",
    "_build_swimlanes",
    "_build_terminal_lines",
    "_build_traceability_matrix",
    "_build_waterfall_turns",
    "_classify_dynamic_actor_role",
    "_classify_pause_kind",
    "_clear_stale_paused_nodes",
    "_compute_dag_layers_and_critical_path",
    "_current_delivery_receipt",
    "_delivery_check_evidence",
    "_derive_effective_run_status",
    "_diff_line_stats",
    "_duration_ms_between",
    "_evidence_log_path",
    "_extract_active_pause",
    "_extract_pause_node",
    "_extract_pause_reason",
    "_has_craft_unresolved_questions_before",
    "_hermes_progress_summary",
    "_inspect_safe_overlay_dir",
    "_interjection_payload",
    "_is_error_pause",
    "_is_explicit_pause_event",
    "_is_stage1_deliberation_event",
    "_iso_sort_timestamp",
    "_latest_post_dag_verdict",
    "_legacy_tool_trace_steps",
    "_live_task_progress",
    "_node_phase_from_workflow",
    "_normalize_worker_graph_status",
    "_open_safe_artifact_bytes",
    "_open_safe_dir_fd",
    "_parse_iso_dt",
    "_parse_plan_steps_payload",
    "_parse_tool_trace_line",
    "_post_dag_round_entry",
    "_project_live_four_agent",
    "_read_deliberation_json",
    "_read_task_artifacts",
    "_receipt_events",
    "_receipt_tool_count",
    "_receipt_tool_duration_ms",
    "_resolve_workspace_meta",
    "_row_matches_workspace_filter",
    "_safe_turn_receipt",
    "_scrub_worker_text",
    "_settled_event_tokens",
    "_stage_pipeline_from_workflow_view",
    "_stage_spans_ms",
    "_synthesize_manifest_md",
    "_synthesize_tool_stream",
    "_tail_lines",
    "_task_review_flags",
    "_tool_trace_step",
    "_valid_artifact_segment",
    "aggregate_pantheon",
    "build_board_payload",
    "build_federated_workspace_index",
    "build_run_projection",
    "build_run_summary",
    "build_workspace_counts",
    "read_delivery_log",
    "read_recorded_attempt",
    "seed_demo_runs",
]

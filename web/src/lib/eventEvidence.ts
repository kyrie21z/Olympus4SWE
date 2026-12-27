import type { RunEvent } from "../api/types";
import { publicActor, publicEvidenceSummary, publicId } from "./evidenceId";
import {
  extractPauseEventDetail,
  isClarifyPauseEvent,
  isPauseOrErrorEvent,
  nextCraftQuestionsState,
  publicPauseDetail,
  type PauseClassificationContext,
} from "./pauseDetails";
import { classifyMilestone } from "./replayMilestones";
import { positiveAttempt } from "./taskIncidents";
import { toolCompletion } from "./toolUsage";

const phases = new Map([
  ["run.created", "运行已创建"], ["spec.saved", "需求规格已保存"],
  ["design.saved", "设计规格已保存"], ["plan.saved", "任务计划已保存"],
  ["hermes.worker_spawned", "Worker 已启动"],
]);

function hermesEventSummary(type: string | undefined, p: Record<string, unknown>): string | undefined {
  if (!type || !type.startsWith("hermes.worker_")) return undefined;
  const parts: string[] = [];
  if (publicId(p.worker_role)) parts.push(p.worker_role);
  if (typeof p.steps_taken === "number" && Number.isSafeInteger(p.steps_taken) && p.steps_taken > 0) {
    parts.push(`${p.steps_taken} steps`);
  }
  if (publicId(p.driver_name)) parts.push(p.driver_name);
  const title = publicEvidenceSummary(p.title);
  if (title) parts.push(title);
  const diffStat = publicEvidenceSummary(p.diff_stat);
  if (diffStat) parts.push(diffStat);
  if (
    type === "hermes.worker_cancelled" ||
    type === "hermes.worker_failed" ||
    type === "hermes.worker_timed_out"
  ) {
    const err = publicPauseDetail(p.error_message, 180);
    if (err) parts.push(err);
  }
  return parts.length ? parts.join(" · ") : undefined;
}

function pauseOrErrorSummary(detail: ReturnType<typeof extractPauseEventDetail>): string | undefined {
  const parts: string[] = [];
  if (detail.node) parts.push(detail.node);
  if (detail.pauseKind) parts.push(detail.pauseKind);
  if (detail.reason) parts.push(detail.reason);
  return parts.length ? parts.join(" · ") : undefined;
}

const routine = new Map([
  ["agent.swimlane", "Agent 泳道记录"], ["budget.reserved", "预留模型调用"],
  ["budget.settled", "模型调用已结算"], ["task.leased", "任务执行已开始"],
  ["agent.tool_finished", "工具调用已结束"],
  ["graph.node_paused", "工作流节点暂停"],
  ["graph.paused", "工作流已暂停"],
  ["run.paused", "运行已暂停"],
  ["run.resumed", "运行已恢复"],
]);

/** Project a public record once. Search, display and copy all use this same allowlist. */
export function eventEvidence(event: RunEvent, context?: PauseClassificationContext) {
  const p = event.payload ?? {};
  const type = publicId(event.event_type) ? event.event_type : undefined;
  const milestone = classifyMilestone(event, context);
  const phase = type ? phases.get(type) : undefined;
  const date = event.created_at ? Date.parse(event.created_at) : NaN;
  const tool = toolCompletion(event);
  const pauseDetail = isPauseOrErrorEvent(event) ? extractPauseEventDetail(event) : undefined;
  const effectivePauseDetail = pauseDetail
    ? {
        ...pauseDetail,
        pauseKind:
          pauseDetail.pauseKind ?? (isClarifyPauseEvent(event, context) ? "clarify" : undefined),
      }
    : undefined;
  const summary = type === "agent.swimlane"
    ? publicEvidenceSummary(p.summary)
    : hermesEventSummary(type, p) ?? (effectivePauseDetail ? pauseOrErrorSummary(effectivePauseDetail) : undefined);
  const record = {
    event_seq: event.event_seq,
    event_type: type,
    stage: publicId(event.stage) ? event.stage : undefined,
    actor: publicActor(event.actor),
    task_id: publicId(p.task_id) ? p.task_id : (publicId(p.worker_id) ? p.worker_id : undefined),
    node: effectivePauseDetail?.node,
    pause_kind: effectivePauseDetail?.pauseKind,
    reason: effectivePauseDetail?.reason,
    created_at: Number.isFinite(date) ? new Date(date).toISOString() : undefined,
    attempt: positiveAttempt(type === "agent.swimlane" ? p.attempts : p.attempt),
    lease_generation: positiveAttempt(p.lease_generation),
    tool: tool?.tool,
    tool_outcome: tool?.outcome,
    tool_duration_ms: tool?.timedMs,
    target_id: type === "approval.recorded" && publicId(p.target_id) ? p.target_id : undefined,
    decision: type === "approval.recorded" &&
      (p.decision === "approved" || p.decision === "rejected" || p.decision === "accept_risk") ? p.decision : undefined,
    passed: (type === "review.verdict_recorded" || type === "check.command_completed" || type === "product.verified") &&
      typeof p.passed === "boolean" ? p.passed : undefined,
    summary,
  };
  return { record, keyEvent: Boolean(milestone || phase), category: milestone?.[0],
    label: milestone?.[1] ?? phase ?? (type ? routine.get(type) : undefined) };
}

/** Stateful chronological projector preserving legacy craft clarification context. */
export function createEventEvidenceProjector() {
  let pendingCraftQuestions = false;
  return (event: RunEvent) => {
    pendingCraftQuestions = nextCraftQuestionsState(pendingCraftQuestions, event);
    return eventEvidence(event, { hasCraftQuestions: pendingCraftQuestions });
  };
}

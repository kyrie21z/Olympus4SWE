import type { RunEvent } from "../api/types";
import { publicId } from "./evidenceId";
import {
  extractPauseEventDetail,
  isBlockedPauseEvent,
  isClarifyPauseEvent,
  isManualPauseEvent,
  nextCraftQuestionsState,
  type PauseClassificationContext,
} from "./pauseDetails";
import { positiveAttempt, taskFailureLabel } from "./taskIncidents";

type Milestone = { seq: number; label: string; target?: string; actor?: string };
export const milestoneCategories = ["审批", "故障", "人工干预", "重试", "审查与验收"] as const;
export type MilestoneCategory = typeof milestoneCategories[number];

const approvalLabels = new Map([
  ["goal_spec", "需求规格已批准"], ["design_spec", "设计规格已批准"],
  ["task_plan", "任务计划已批准"], ["final_acceptance", "最终验收已批准"],
]);

const PAUSE_RESET_EVENTS = new Set([
  "graph.node_started",
  "graph.finished",
  "run.resumed",
  "session.continued",
  "craft.recovery_reset",
]);

export function classifyMilestone(
  event: RunEvent,
  context?: PauseClassificationContext,
): [MilestoneCategory, string] | undefined {
  const p = event.payload ?? {};
  const failure = taskFailureLabel(event);
  if (failure) return ["故障", failure];
  if (isBlockedPauseEvent(event, context)) {
    if (event.event_type === "graph.node_paused") return ["故障", "节点执行受阻暂停"];
    if (event.event_type === "run.paused") return ["故障", "运行异常暂停"];
    return ["故障", "工作流受阻暂停"];
  }
  if (isClarifyPauseEvent(event, context)) {
    return ["人工干预", "等待人工澄清"];
  }
  if (isManualPauseEvent(event, context)) {
    return ["人工干预", "运行已暂停"];
  }
  switch (event.event_type) {
    case "approval.recorded":
      if (p.decision === "approved") return ["审批", approvalLabels.get(String(p.target)) ?? "审批通过"];
      if (p.decision === "rejected") return ["审批", "审批被退回"];
      if (p.decision === "accept_risk") return ["审批", "审批接受风险"];
      return;
    case "agent.swimlane":
      return p.status === "accepted" && publicId(p.task_id) ? ["审查与验收", "泳道报告通过"] : undefined;
    case "check.command_completed": return p.passed === false ? ["故障", "验收检查未通过"] : undefined;
    case "review.verdict_recorded": return p.passed === true ? ["审查与验收", "独立审查通过"] : undefined;
    case "task.retried_by_human": return ["人工干预", "人工已请求重试"];
    case "task.reassigned_human": return ["人工干预", "已改派人工"];
    case "task.accepted_with_risk": return ["人工干预", "人工接受风险放行"];
    case "task.leased": return (positiveAttempt(p.attempt) ?? 0) > 1 ? ["重试", "重试已开始"] : undefined;
    case "task.accepted": return ["审查与验收", "任务已验收"];
    case "run.revision_requested": return ["人工干预", "人工要求修订"];
    case "run.reopened": return ["人工干预", "运行已重新打开"];
    case "run.paused": return ["人工干预", "运行已暂停"];
    case "run.resumed": return ["人工干预", "运行已恢复"];
    case "craft.clarification_recorded": return ["人工干预", "已提交澄清说明"];
    case "graph.failed": return ["故障", "工作流执行中断"];
    case "graph.node_error": return ["故障", "节点执行出错"];
    case "spec.resynthesis_failed": return ["故障", "需求融合失败"];
    case "craft.diff_gate_rejected": return ["故障", "文件变更未通过范围检查"];
    case "craft.failing_test_still_red": return ["故障", "验收测试仍未通过"];
    case "post_dag.repair_rejected": return ["故障", "交付修复被退回"];
    case "delivery.checks_completed": return ["审查与验收", "交付检查已结束"];
    case "product.verified":
      if (p.passed === true) return ["审查与验收", "产品实机验证通过"];
      if (p.passed === false) return ["故障", "产品实机验证未通过"];
      return;
    case "post_dag.repro_rechecked": {
      const checked = positiveAttempt(p.checked_count);
      const failed = p.still_failing_count;
      if (!checked || typeof failed !== "number" || !Number.isInteger(failed) || failed < 0 || failed > checked) return;
      return failed === 0 ? ["审查与验收", "交付复验通过"] : ["故障", "交付复验未通过"];
    }
    case "hermes.worker_completed": return ["审查与验收", "Worker 已完成"];
    case "hermes.worker_promoted": return ["审查与验收", "Worker 变更已合入"];
    case "hermes.worker_failed": return ["故障", "Worker 执行失败"];
    case "hermes.worker_timed_out": return ["故障", "Worker 执行超时"];
    case "hermes.worker_promotion_rejected": return ["故障", "Worker 合入被拦截"];
    case "hermes.worker_cancelled": return ["人工干预", "Worker 已取消"];
  }
}

function firstAtOrAfter(stops: Milestone[], cursor: number) {
  let lo = 0;
  let hi = stops.length;
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (stops[mid].seq < cursor) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

export function indexMilestones(events: RunEvent[]) {
  const stops: Milestone[] = [];
  const groups = new Map(milestoneCategories.map(category => [category, [] as Milestone[]]));
  let lastBlockedNodePause: { node?: string; reason?: string } | null = null;
  let lastInterventionNodePause: { kind: string; node?: string; reason?: string } | null = null;
  let pendingCraftQuestions = false;
  for (const event of events) {
    if (PAUSE_RESET_EVENTS.has(event.event_type)) {
      lastBlockedNodePause = null;
      lastInterventionNodePause = null;
    }
    pendingCraftQuestions = nextCraftQuestionsState(pendingCraftQuestions, event);
    const context: PauseClassificationContext = { hasCraftQuestions: pendingCraftQuestions };
    const classified = classifyMilestone(event, context);
    if (!classified) continue;
    let [category, label] = classified;
    const p = event.payload ?? {};
    if (isBlockedPauseEvent(event, context)) {
      const detail = extractPauseEventDetail(event);
      lastInterventionNodePause = null;
      if (
        event.event_type === "graph.paused" &&
        lastBlockedNodePause &&
        lastBlockedNodePause.node === detail.node &&
        lastBlockedNodePause.reason === detail.reason
      ) {
        category = "人工干预";
        label = "等待人工介入";
        lastBlockedNodePause = null;
      } else if (event.event_type === "graph.node_paused") {
        lastBlockedNodePause = { node: detail.node, reason: detail.reason };
      } else {
        lastBlockedNodePause = null;
      }
    } else if (isClarifyPauseEvent(event, context) || isManualPauseEvent(event, context)) {
      const detail = extractPauseEventDetail(event);
      const kind = isClarifyPauseEvent(event, context) ? "clarify" : "manual_pause";
      lastBlockedNodePause = null;
      if (
        event.event_type === "graph.paused" &&
        lastInterventionNodePause &&
        lastInterventionNodePause.kind === kind &&
        lastInterventionNodePause.node === detail.node &&
        lastInterventionNodePause.reason === detail.reason
      ) {
        lastInterventionNodePause = null;
        continue;
      }
      lastInterventionNodePause =
        event.event_type === "graph.node_paused"
          ? { kind, node: detail.node, reason: detail.reason }
          : null;
    } else {
      lastBlockedNodePause = null;
      lastInterventionNodePause = null;
    }
    const target = event.event_type === "approval.recorded"
      ? (publicId(p.target_id) ? p.target_id : p.target)
      : (publicId(p.task_id) ? p.task_id : (publicId(p.worker_id) ? p.worker_id : (p.node ?? p.paused_node)));
    const stop = { seq: event.event_seq, label, target: publicId(target) ? target : undefined,
      actor: publicId(event.actor) ? event.actor : undefined };
    stops.push(stop);
    groups.get(category)!.push(stop);
  }
  return {
    milestonesAt(cursor: number) {
      const at = firstAtOrAfter(stops, cursor);
      const current = stops[at]?.seq === cursor ? stops[at] : undefined;
      return { previous: stops[at - 1]?.seq, current, next: stops[at + (current ? 1 : 0)]?.seq };
    },
    categoriesAt(cursor: number) {
      return milestoneCategories.map(category => {
        const list = groups.get(category)!;
        const count = firstAtOrAfter(list, cursor + 1);
        return { category, count, recent(offset: number, limit: number) {
          const end = Math.max(0, count - offset);
          return list.slice(Math.max(0, end - limit), end).reverse();
        } };
      });
    },
  };
}

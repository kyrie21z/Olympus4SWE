import type { RunEvent } from "../api/types";
import { publicEvidenceSummary, publicId } from "./evidenceId";
import {
  extractPauseEventDetail,
  isBlockedPauseEvent,
  nextCraftQuestionsState,
  type PauseClassificationContext,
} from "./pauseDetails";

type Note = { seq: number; actor: string; label: string };
export type AttemptRef = { number: number; seq: number };
export interface TaskIncident {
  id: string;
  failure: Note;
  reason?: string;
  attempt?: number;
  previousFailure?: AttemptRef;
  nextAttempt?: AttemptRef;
  intervention?: Note;
  restart?: Note;
  result?: Note;
}

export function positiveAttempt(value: unknown): number | undefined {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : undefined;
}

export function taskFailureLabel(event: RunEvent) {
  const p = event.payload ?? {};
  if (event.event_type === "task.diff_gate_rejected") return "文件变更未通过范围检查";
  if (event.event_type === "task.escape_hatch_rejected") return "代码变更未通过门禁检查";
  if (event.event_type === "review.verdict_recorded" && p.passed === false) return "独立审查未通过";
  if (event.event_type === "task.failed" || event.event_type === "task.blocked" ||
      (event.event_type === "agent.swimlane" && (p.status === "blocked" || p.status === "failed"))) {
    return "任务执行受阻";
  }
}

function stageIncidentLabel(
  event: RunEvent,
  context?: PauseClassificationContext,
): string | undefined {
  if (isBlockedPauseEvent(event, context)) {
    if (event.event_type === "graph.node_paused") return "节点执行受阻暂停";
    if (event.event_type === "run.paused") return "运行异常暂停";
    return "工作流受阻暂停";
  }
  if (event.event_type === "graph.failed") return "工作流执行中断";
  if (event.event_type === "graph.node_error") return "节点执行出错";
  if (event.event_type === "spec.resynthesis_failed") return "需求融合失败";
  return undefined;
}

/** Store a version only when a task or stage incident changes; scrubbing looks up that prefix. */
export function indexIncidents(events: RunEvent[]) {
  const byTask = new Map<string, { seq: number; card: TaskIncident }[]>();
  function record(seq: number, card: TaskIncident) {
    const versions = byTask.get(card.id);
    if (versions) versions.push({ seq, card });
    else byTask.set(card.id, [{ seq, card }]);
  }
  const attempts = new Map<string, number>();
  const activeStageIds = new Set<string>();
  let pendingCraftQuestions = false;
  for (const event of events) {
    pendingCraftQuestions = nextCraftQuestionsState(pendingCraftQuestions, event);
    const p = event.payload ?? {};
    const kind = event.event_type;
    const seq = event.event_seq;
    const actor = event.actor;
    const id = p.task_id;
    if (typeof id !== "string" || !id) {
      const stageFailure = stageIncidentLabel(event, {
        hasCraftQuestions: pendingCraftQuestions,
      });
      if (stageFailure) {
        const detail = extractPauseEventDetail(event);
        const stageId = detail.node ?? detail.stage ?? "workflow";
        const existing = byTask.get(stageId)?.at(-1)?.card;
        // Pair graph.paused immediately after graph.node_paused as one incident with human-intervention follow-up.
        if (
          kind === "graph.paused" &&
          existing &&
          !existing.result &&
          !existing.restart &&
          existing.reason === detail.reason
        ) {
          record(seq, { ...existing, intervention: { seq, actor, label: "等待人工介入" } });
          continue;
        }
        activeStageIds.add(stageId);
        record(seq, {
          id: stageId,
          failure: { seq, actor, label: stageFailure },
          reason: detail.reason,
        });
        continue;
      }
      if (activeStageIds.size > 0) {
        const nodeId = publicId(p.node) ? p.node : undefined;
        if (kind === "graph.node_started" && nodeId && activeStageIds.has(nodeId)) {
          const existing = byTask.get(nodeId)?.at(-1)?.card;
          if (existing && !existing.result) {
            record(seq, { ...existing, restart: { seq, actor, label: "节点已重新开始" } });
          }
        } else if (kind === "graph.node_finished" && nodeId && activeStageIds.has(nodeId)) {
          const existing = byTask.get(nodeId)?.at(-1)?.card;
          if (existing && !existing.result) {
            record(seq, { ...existing, result: { seq, actor, label: "节点已恢复完成" } });
            activeStageIds.delete(nodeId);
          }
        } else if (kind === "run.resumed") {
          for (const stageId of activeStageIds) {
            const existing = byTask.get(stageId)?.at(-1)?.card;
            if (existing && !existing.result) {
              record(seq, { ...existing, intervention: { seq, actor, label: "运行已恢复" } });
            }
          }
        } else if (kind === "graph.finished") {
          for (const stageId of [...activeStageIds]) {
            const existing = byTask.get(stageId)?.at(-1)?.card;
            if (existing && !existing.result) {
              record(seq, { ...existing, result: { seq, actor, label: "工作流已完成" } });
            }
            activeStageIds.delete(stageId);
          }
        }
      }
      continue;
    }
    const raw = kind === "agent.swimlane" ? p.attempts : p.attempt;
    const count = positiveAttempt(raw);
    if (kind === "task.leased") {
      if (count === undefined) attempts.delete(id);
      else attempts.set(id, count);
    }
    const attempt = raw == null ? attempts.get(id) : count;
    const incident = byTask.get(id)?.at(-1)?.card;
    const failure = taskFailureLabel(event);
    if (failure) {
      if (attempt && incident?.attempt && attempt < incident.attempt) continue;
      // A terminal blocked event can follow the specific rejection in the same attempt.
      if (kind === "task.blocked" && incident && attempt !== undefined && attempt === incident.attempt &&
          !incident.result && !incident.restart && !incident.intervention) continue;
      const previousFailure = attempt && incident?.attempt && incident.attempt < attempt
        ? { number: incident.attempt, seq: incident.failure.seq } : incident?.previousFailure;
      record(seq, { id, attempt, previousFailure, failure: { seq, actor, label: failure },
        reason: kind === "agent.swimlane" ? publicEvidenceSummary(p.summary) : undefined });
      continue;
    }
    if (!incident || incident.result || (incident.attempt !== undefined && attempt !== undefined && attempt < incident.attempt)) continue;
    const update: Partial<TaskIncident> = {};
    if (!incident.nextAttempt && incident.attempt && count && count > incident.attempt &&
        (kind === "task.leased" || kind === "review.verdict_recorded" || kind === "task.accepted")) {
      update.nextAttempt = { number: count, seq };
    }
    const note = (label: string): Note => ({ label, seq, actor });
    if (kind === "task.retried_by_human") update.intervention = note("人工已请求重试");
    if (kind === "task.requeued") update.intervention = note("已重新排队");
    if (kind === "task.reassigned_human") update.intervention = note("已改派人工");
    if (kind === "task.leased") update.restart = note("已获得新的执行租约");
    if (kind === "task.accepted") update.result = note("任务已验收");
    if (kind === "task.accepted_with_risk") update.result = note("人工接受风险放行");
    if (Object.keys(update).length) record(seq, { ...incident, ...update });
  }
  return (cursor: number) => {
    const cards: TaskIncident[] = [];
    for (const versions of byTask.values()) {
      let lo = 0;
      let hi = versions.length;
      while (lo < hi) {
        const mid = Math.floor((lo + hi) / 2);
        if (versions[mid].seq <= cursor) lo = mid + 1;
        else hi = mid;
      }
      if (lo) cards.push(versions[lo - 1].card);
    }
    return cards.sort((a, b) =>
      Number(Boolean(a.result)) - Number(Boolean(b.result)) || b.failure.seq - a.failure.seq);
  };
}

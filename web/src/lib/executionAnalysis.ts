import type { RunEvent, RunProjection } from "../api/types";
import { settledTokens } from "./collaboration";
import { publicActor, publicId } from "./evidenceId";
import { buildExecutionTimeline, timelineEvent, type TimelineRow } from "./executionTimeline";
import { positiveAttempt } from "./taskIncidents";
import { summarizeTools, toolCompletion, type ToolCompletion } from "./toolUsage";

const roles = new Map([
  ["align", "需求"], ["prometheus", "需求"], ["design", "设计"], ["orchestrate", "编排"],
  ["hephaestus", "执行"], ["argus", "审查与验收"], ["momus", "审查与验收"],
  ["zeus", "Zeus 派单/裁决"], ["hermes", "Hermes 编排总管"], ["hermes_worker", "Hephaestus 编码工兵"],
  ["verifier", "Argus 独立验货"], ["nyx", "Nyx 上下文"],
]);
const decisions = new Map([
  ["task.accepted", "任务已验收"], ["task.blocked", "任务受阻"], ["task.failed", "任务失败"],
  ["task.accepted_with_risk", "人工接受风险放行"], ["task.requeued", "已重新排队"],
  ["task.cancelled", "任务取消"], ["task.reassigned_human", "已改派人工"],
]);

export function analysisEvent(event: RunEvent) {
  const p = event.payload ?? {};
  const type = event.event_type;
  const time = timelineEvent(event);
  const tool = toolCompletion(event);
  const decision = decisions.get(type);
  const human = type === "task.retried_by_human";
  const settled = type === "budget.settled";
  if (!time && !tool && !decision && !human && !settled) return;
  const [role, suffix, extra] = publicActor(event.actor)?.split(":") ?? [];
  const actorTask = settled && role === "hephaestus" && !extra ? suffix : undefined;
  const repair = actorTask?.startsWith("repair-");
  const task = publicId(p.task_id) ? p.task_id : p.task_id == null && !repair ? actorTask : undefined;
  const stage = repair
    ? "交付修复"
    : role === "hermes_worker" && suffix === "verifier"
      ? "Argus 独立验货"
      : roles.get(role) ?? "未归类";
  const intervention = type === "task.reassigned_human" || type === "task.accepted_with_risk";
  return { seq: event.event_seq, time, tool, task, human, intervention, decision, stage, settled,
    tokens: settledTokens(event), attempt: positiveAttempt(p.attempt), generation: positiveAttempt(p.lease_generation) };
}

type Entry = NonNullable<ReturnType<typeof analysisEvent>>;
type Usage = { tokens: number; calls: number; missing: number; seq?: number };
type Attempt = Usage & {
  row: TimelineRow; duration?: number; human?: number; result?: { label: string; seq: number };
  tools: ToolCompletion[]; generation: number;
};
type Task = Usage & {
  id: string; version: number; duration: number; completed: number; attempts: Attempt[]; tools: ToolCompletion[];
};

function usage(): Usage { return { tokens: 0, calls: 0, missing: 0 }; }
function settle(group: Usage, e: Entry) {
  if (e.tokens === undefined) group.missing++;
  else {
    group.tokens += e.tokens;
    group.calls++;
    group.seq = e.seq;
  }
}

// Half-open intervals. Count wall time once, including when three or more tasks overlap.
function parallelWindows(rows: TimelineRow[]) {
  const points = rows.flatMap(row => row.end && row.end.us > row.start.us
    ? [{ at: row.start.us, delta: 1 }, { at: row.end.us, delta: -1 }] : []);
  points.sort((a, b) => a.at - b.at || a.delta - b.delta);
  let first: number | undefined;
  let active = 0, previous = 0, parallel = 0, busy = 0;
  for (const { at, delta } of points) {
    if (active > 0) busy += at - previous;
    if (active > 1) parallel += at - previous;
    active += delta;
    if (active > 1) first ??= at;
    previous = at;
  }
  return { first, parallel, busy };
}

export function executionAnalysis(run: RunProjection, newest: Entry[]) {
  const timeline = buildExecutionTimeline(newest.flatMap(e => e.time ? [e.time] : []));
  const intervals = new Map(timeline.rows.filter(r => r.task).map(r => [r.start.seq, r]));
  const tasks: Task[] = [];
  const current = new Map<string, Task>();
  const stages = new Map<string, Usage>();
  const humanRequests: { id: string; seq: number; attempt?: Attempt }[] = [];
  const interventions: { id: string; seq: number; label: string }[] = [];
  const actions = new Map<string, typeof humanRequests[number]>();
  const tools: ToolCompletion[] = [];
  let version = 0;
  for (let i = newest.length - 1; i >= 0; i--) {
    const e = newest[i];
    if (e.time?.kind === "plan") {
      current.clear();
      actions.clear();
      version = e.seq;
      continue;
    }
    if (e.tool) tools.push(e.tool);
    if (e.settled) {
      const group = stages.get(e.stage) ?? usage();
      settle(group, e);
      stages.set(e.stage, group);
    }
    const id = e.task;
    if (!id) continue;
    if (e.intervention && e.decision) {
      actions.delete(id);
      interventions.push({ id, seq: e.seq, label: e.decision });
    }
    if (e.human) {
      const action = { id, seq: e.seq };
      actions.set(id, action);
      humanRequests.push(action);
      continue;
    }
    const row = intervals.get(e.seq);
    let task = current.get(id);
    if (!task) {
      if (!row && !e.tool && !e.settled) continue;
      task = { id, version, attempts: [], tools: [], completed: 0, duration: 0, ...usage() };
      tasks.push(task);
      current.set(id, task);
    }
    if (row && e.time?.kind === "lease") {
      const action = actions.get(id);
      const next: Attempt = { row, human: action?.seq, generation: e.time.generation, tools: [], ...usage() };
      if (action) {
        action.attempt = next;
        actions.delete(id);
      }
      if (row.end && row.end.us > row.start.us) {
        next.duration = row.end.us - row.start.us;
        task.duration += next.duration;
        task.completed++;
      }
      task.attempts.push(next);
      continue;
    }
    if (e.settled) settle(task, e);
    if (e.tool) task.tools.push(e.tool);
    const attempt = task.attempts.at(-1);
    if (!attempt || (e.attempt && e.attempt !== attempt.row.attempt) ||
      (e.generation && e.generation !== attempt.generation)) continue;
    if (e.decision) attempt.result = { label: e.decision, seq: e.seq };
    // Untagged settlements belong to an attempt only within its execution boundaries.
    if (attempt.row.end && e.seq > attempt.row.end.seq) continue;
    if (e.settled) settle(attempt, e);
    if (e.tool) attempt.tools.push(e.tool);
  }
  const waves = new Map<number, string[]>();
  for (const node of run.dag.nodes) {
    if (!publicId(node.task_id)) continue;
    const ids = waves.get(node.layer) ?? [];
    ids.push(node.task_id);
    waves.set(node.layer, ids);
  }
  const anomalies = new Map<string | undefined, ToolCompletion[]>();
  for (const tool of tools) {
    if (tool.outcome !== "error" && tool.outcome !== "denied") continue;
    const calls = anomalies.get(tool.tool) ?? [];
    calls.push(tool);
    anomalies.set(tool.tool, calls);
  }
  const measured = tasks.filter(t => t.completed && t.completed === t.attempts.length)
    .map(t => t.duration).sort((a, b) => a - b);
  const middle = Math.floor(measured.length / 2);
  const median = measured.length < 2 ? undefined
    : (measured[middle] + measured[Math.floor((measured.length - 1) / 2)]) / 2;
  return {
    tasks, version, median, interventions, humanRequests, timeline, overlap: parallelWindows(timeline.rows),
    waves: [...waves].filter(([, ids]) => ids.length > 1).sort(([a], [b]) => a - b),
    stages: [...stages].sort(([, a], [, b]) => b.tokens - a.tokens),
    totals: summarizeTools(tools).totals,
    anomalies: [...anomalies].sort(([, a], [, b]) => b.length - a.length),
  };
}

import type {
  DynamicExecutionGraph,
  DynamicGraphActionItem,
  DynamicGraphNode,
} from "../api/types";

export type PulseTone = "ok" | "live" | "warn" | "bad" | "muted";

export type PulseStageKey = "zeus" | "hermes" | "hephaestus" | "argus";

export interface VerticalPulseStage {
  key: PulseStageKey;
  godLabel: string;
  roleLabel: string;
  tone: PulseTone;
  statusText: string;
  detailText: string | null;
  pulse: boolean;
}

export interface VerticalPulseAction {
  id: string;
  eventSeq: number;
  actor: string;
  summary: string;
  tone: PulseTone;
  timeText: string;
}

export interface VerticalPulseMetrics {
  completedCount: number;
  runningCount: number;
  toolCalls: number;
  totalTokens: number;
  tokensText: string;
}

export interface VerticalPulseModel {
  runLabel: string;
  overallTone: PulseTone;
  overallPulse: boolean;
  stages: readonly VerticalPulseStage[];
  metrics: VerticalPulseMetrics;
  recentActions: readonly VerticalPulseAction[];
}

const MAX_RECENT_ACTIONS = 3;

function isPlannedNode(node: DynamicGraphNode): boolean {
  return (
    Boolean(node.is_planned) ||
    node.node_state === "planned" ||
    node.node_state === "fence_pending"
  );
}

function isNodeDone(node: DynamicGraphNode): boolean {
  return (
    node.status === "completed" ||
    node.status === "passed" ||
    node.verdict === "pass"
  );
}

function isNodeFailed(node: DynamicGraphNode): boolean {
  return (
    node.status === "failed" ||
    node.verdict === "fail" ||
    node.verdict === "stop_loss"
  );
}

function isNodeWarn(node: DynamicGraphNode): boolean {
  return (
    node.status === "paused" ||
    node.status === "warning" ||
    node.status === "cancelled" ||
    node.verdict === "partial" ||
    node.verdict === "unverified_only"
  );
}

function nodeToTone(node: DynamicGraphNode): PulseTone {
  if (isPlannedNode(node)) return "muted";
  if (node.status === "running") return "live";
  if (isNodeFailed(node)) return "bad";
  if (isNodeWarn(node)) return "warn";
  if (isNodeDone(node)) return "ok";
  return "muted";
}

function actionToTone(status: DynamicGraphActionItem["status"]): PulseTone {
  switch (status) {
    case "ok":
      return "ok";
    case "running":
      return "live";
    case "warn":
      return "warn";
    case "error":
      return "bad";
    default:
      return "muted";
  }
}

export function formatCompactTokens(tokens: number | null | undefined): string {
  const n = Math.max(0, Number(tokens ?? 0));
  if (!Number.isFinite(n) || n === 0) return "0 tok";
  if (n >= 1_000_000) {
    const val = n / 1_000_000;
    return `${val >= 100 ? val.toFixed(0) : val.toFixed(1)}M tok`;
  }
  if (n >= 1_000) {
    const val = n / 1_000;
    return `${val >= 100 ? val.toFixed(0) : val.toFixed(1)}K tok`;
  }
  return `${Math.round(n)} tok`;
}

export function formatCompactActionTime(
  iso: string | null | undefined,
  nowMs: number,
  t: (key: string, params?: Record<string, string | number>) => string,
): string {
  if (!iso) return "";
  const parsed = Date.parse(iso);
  if (!Number.isFinite(parsed)) return "";
  const deltaSec = Math.max(0, Math.floor((nowMs - parsed) / 1000));
  if (deltaSec < 60) return t("刚刚");
  if (deltaSec < 3600) {
    return t("{m}分前", { m: Math.floor(deltaSec / 60) });
  }
  const date = new Date(parsed);
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

function shortActorLabel(node: DynamicGraphNode): string {
  if (node.kind === "zeus") return "Zeus";
  if (node.kind === "hermes") return "Hermes";
  if (node.kind === "argus" || node.kind === "delivery") return "Argus";
  const role = (node.role || "").trim();
  if (role && role.toLowerCase() !== "worker") {
    return role.length > 12 ? role.slice(0, 12) : role;
  }
  return "Hephaestus";
}

function pickLatestNode(nodes: readonly DynamicGraphNode[]): DynamicGraphNode | null {
  if (nodes.length === 0) return null;
  const actual = nodes.filter((n) => !isPlannedNode(n));
  const pool = actual.length > 0 ? actual : nodes;
  return pool.reduce((best, cur) => {
    const bestRound = best.round_index ?? -1;
    const curRound = cur.round_index ?? -1;
    if (curRound !== bestRound) return curRound > bestRound ? cur : best;
    const bestTs = Date.parse(best.finished_at ?? best.started_at ?? "") || 0;
    const curTs = Date.parse(cur.finished_at ?? cur.started_at ?? "") || 0;
    return curTs >= bestTs ? cur : best;
  });
}

function deriveZeusStage(
  nodes: readonly DynamicGraphNode[],
  t: (key: string, params?: Record<string, string | number>) => string,
): VerticalPulseStage {
  const latest = pickLatestNode(nodes);
  if (!latest) {
    return {
      key: "zeus",
      godLabel: "Zeus",
      roleLabel: t("派单/裁决"),
      tone: "muted",
      statusText: t("待命"),
      detailText: null,
      pulse: false,
    };
  }
  const tone = nodeToTone(latest);
  const statusText =
    tone === "live"
      ? t("裁决中")
      : tone === "ok"
        ? t("已完成")
        : tone === "warn"
          ? t("待裁决")
          : tone === "bad"
            ? t("异常")
            : t("等待中");
  const detailText =
    latest.step_count > 0 ? t("{n} 步", { n: latest.step_count }) : null;
  return {
    key: "zeus",
    godLabel: "Zeus",
    roleLabel: t("派单/裁决"),
    tone,
    statusText,
    detailText,
    pulse: tone === "live",
  };
}

function deriveHermesStage(
  nodes: readonly DynamicGraphNode[],
  t: (key: string, params?: Record<string, string | number>) => string,
): VerticalPulseStage {
  const latest = pickLatestNode(nodes);
  if (!latest) {
    return {
      key: "hermes",
      godLabel: "Hermes",
      roleLabel: t("编排"),
      tone: "muted",
      statusText: t("待编排"),
      detailText: null,
      pulse: false,
    };
  }
  const tone = nodeToTone(latest);
  const statusText =
    tone === "live"
      ? t("编排中")
      : tone === "ok"
        ? t("已完成")
        : latest.status === "paused"
          ? t("待裁决")
          : tone === "warn"
            ? t("已暂停")
            : tone === "bad"
              ? t("异常")
              : t("等待中");
  const detailParts: string[] = [];
  if (latest.step_count > 0) {
    detailParts.push(t("{n} 步", { n: latest.step_count }));
  }
  if (latest.changed_files_count > 0) {
    detailParts.push(t("{n} 文件", { n: latest.changed_files_count }));
  }
  return {
    key: "hermes",
    godLabel: "Hermes",
    roleLabel: t("编排"),
    tone,
    statusText,
    detailText: detailParts.length > 0 ? detailParts.join(" · ") : null,
    pulse: tone === "live",
  };
}

function deriveHephaestusStage(
  nodes: readonly DynamicGraphNode[],
  t: (key: string, params?: Record<string, string | number>) => string,
): VerticalPulseStage {
  const actual = nodes.filter((n) => !isPlannedNode(n));
  const planned = nodes.filter((n) => isPlannedNode(n));
  if (actual.length === 0) {
    return {
      key: "hephaestus",
      godLabel: "Hephaestus",
      roleLabel: t("执行"),
      tone: "muted",
      statusText:
        planned.length > 0
          ? t("计划 {n} 项", { n: planned.length })
          : t("待派工"),
      detailText: null,
      pulse: false,
    };
  }

  const doneCount = actual.filter(isNodeDone).length;
  const runningCount = actual.filter((n) => n.status === "running").length;
  const failedCount = actual.filter(isNodeFailed).length;
  const warnCount = actual.filter(isNodeWarn).length;
  const totalCount = actual.length;

  let tone: PulseTone = "muted";
  if (runningCount > 0) {
    tone = "live";
  } else if (failedCount > 0) {
    tone = "bad";
  } else if (warnCount > 0 && doneCount < totalCount) {
    tone = "warn";
  } else if (doneCount === totalCount) {
    tone = "ok";
  }

  const ratioText = `${doneCount}/${totalCount}`;
  let detailText: string | null = null;
  if (runningCount > 0) {
    detailText = t("{n} 运行中", { n: runningCount });
  } else if (failedCount > 0) {
    detailText = t("{n} 失败", { n: failedCount });
  } else if (warnCount > 0) {
    detailText = t("{n} 取消/暂停", { n: warnCount });
  }

  return {
    key: "hephaestus",
    godLabel: "Hephaestus",
    roleLabel: t("执行"),
    tone,
    statusText: ratioText,
    detailText,
    pulse: runningCount > 0,
  };
}

function deriveArgusStage(
  nodes: readonly DynamicGraphNode[],
  graph: DynamicExecutionGraph,
  t: (key: string, params?: Record<string, string | number>) => string,
): VerticalPulseStage {
  const latest = pickLatestNode(nodes);
  const verdict = latest?.verdict ?? graph.latest_verdict ?? null;
  const advisory = latest?.advisory_count ?? 0;
  const blocking = latest?.blocking_count ?? 0;
  const round = latest?.round_index ?? (graph.latest_round > 0 ? graph.latest_round : null);

  if (!latest && !verdict && !graph.stop_loss_triggered) {
    return {
      key: "argus",
      godLabel: "Argus",
      roleLabel: t("独立验货"),
      tone: "muted",
      statusText: t("待验货"),
      detailText: null,
      pulse: false,
    };
  }

  if (latest?.status === "running") {
    return {
      key: "argus",
      godLabel: "Argus",
      roleLabel: t("独立验货"),
      tone: "live",
      statusText: round ? t("第 {n} 轮", { n: round }) : t("验货中"),
      detailText: null,
      pulse: true,
    };
  }

  if (verdict === "pass" || latest?.status === "passed") {
    return {
      key: "argus",
      godLabel: "Argus",
      roleLabel: t("独立验货"),
      tone: "ok",
      statusText: advisory > 0 ? t("PASS · 黄牌 {n}", { n: advisory }) : "PASS",
      detailText: round ? t("第 {n} 轮", { n: round }) : null,
      pulse: false,
    };
  }

  if (graph.stop_loss_triggered || verdict === "stop_loss") {
    return {
      key: "argus",
      godLabel: "Argus",
      roleLabel: t("独立验货"),
      tone: "bad",
      statusText: t("2 轮止损"),
      detailText: blocking > 0 ? t("红牌 {n}", { n: blocking }) : null,
      pulse: false,
    };
  }

  if (verdict === "fail" || latest?.status === "failed") {
    return {
      key: "argus",
      godLabel: "Argus",
      roleLabel: t("独立验货"),
      tone: "bad",
      statusText: blocking > 0 ? t("FAIL · 红牌 {n}", { n: blocking }) : "FAIL",
      detailText: round ? t("第 {n} 轮", { n: round }) : null,
      pulse: false,
    };
  }

  if (verdict === "partial" || verdict === "unverified_only") {
    return {
      key: "argus",
      godLabel: "Argus",
      roleLabel: t("独立验货"),
      tone: "warn",
      statusText: verdict === "partial" ? t("部分通过") : t("未核实"),
      detailText: advisory > 0 ? t("黄牌 {n}", { n: advisory }) : null,
      pulse: false,
    };
  }

  if (latest?.node_state === "fence_pending") {
    return {
      key: "argus",
      godLabel: "Argus",
      roleLabel: t("独立验货"),
      tone: "muted",
      statusText: t("必过护栏"),
      detailText: null,
      pulse: false,
    };
  }

  const tone = latest ? nodeToTone(latest) : "muted";
  return {
    key: "argus",
    godLabel: "Argus",
    roleLabel: t("独立验货"),
    tone,
    statusText: tone === "ok" ? t("已完成") : t("待验货"),
    detailText: null,
    pulse: false,
  };
}

function deriveRecentActions(
  nodes: readonly DynamicGraphNode[],
  nowMs: number,
  t: (key: string, params?: Record<string, string | number>) => string,
): VerticalPulseAction[] {
  const actualNodes = nodes.filter((n) => !isPlannedNode(n));
  const collected: {
    id: string;
    eventSeq: number;
    ts: number;
    actor: string;
    summary: string;
    tone: PulseTone;
    createdAt: string;
  }[] = [];

  for (const node of actualNodes) {
    const actor = shortActorLabel(node);
    for (const action of node.actions ?? []) {
      const label = (action.label || action.detail || action.tool_name || "").trim();
      if (!label) continue;
      collected.push({
        id: `${node.node_id}:${action.event_seq}`,
        eventSeq: action.event_seq,
        ts: Date.parse(action.created_at) || 0,
        actor,
        summary: label,
        tone: actionToTone(action.status),
        createdAt: action.created_at,
      });
    }
  }

  if (collected.length > 0) {
    collected.sort((a, b) => {
      if (b.eventSeq !== a.eventSeq) return b.eventSeq - a.eventSeq;
      return b.ts - a.ts;
    });
    const seen = new Set<string>();
    const top: VerticalPulseAction[] = [];
    for (const item of collected) {
      const dedupeKey = `${item.actor}:${item.summary}`;
      if (seen.has(dedupeKey)) continue;
      seen.add(dedupeKey);
      top.push({
        id: item.id,
        eventSeq: item.eventSeq,
        actor: item.actor,
        summary: item.summary,
        tone: item.tone,
        timeText: formatCompactActionTime(item.createdAt, nowMs, t),
      });
      if (top.length >= MAX_RECENT_ACTIONS) break;
    }
    return top;
  }

  // Fallback when nodes carry summaries/titles without fine-grained action items.
  const fallback = [...actualNodes]
    .sort((a, b) => {
      const tsA = Date.parse(a.finished_at ?? a.started_at ?? "") || 0;
      const tsB = Date.parse(b.finished_at ?? b.started_at ?? "") || 0;
      return tsB - tsA;
    })
    .map((node, index) => ({
      id: `node:${node.node_id}:${index}`,
      eventSeq: 0,
      actor: shortActorLabel(node),
      summary: (node.summary || node.title || node.role || "").trim(),
      tone: nodeToTone(node),
      timeText: formatCompactActionTime(node.finished_at ?? node.started_at, nowMs, t),
    }))
    .filter((item) => item.summary.length > 0)
    .slice(0, MAX_RECENT_ACTIONS);

  return fallback;
}

export function deriveVerticalPulseModel(args: {
  graph: DynamicExecutionGraph;
  runId: string;
  nowMs?: number;
  t?: (key: string, params?: Record<string, string | number>) => string;
}): VerticalPulseModel {
  const { graph, runId } = args;
  const nowMs = args.nowMs ?? Date.now();
  const t =
    args.t ??
    ((key: string, params?: Record<string, string | number>) => {
      if (!params) return key;
      let out = key;
      for (const [k, v] of Object.entries(params)) {
        out = out.replaceAll(`{${k}}`, String(v));
      }
      return out;
    });

  const nodes = graph.nodes ?? [];
  const zeusNodes = nodes.filter((n) => n.kind === "zeus");
  const hermesNodes = nodes.filter((n) => n.kind === "hermes");
  const workerNodes = nodes.filter((n) => n.kind === "worker");
  const argusNodes = nodes.filter((n) => n.kind === "argus" || n.kind === "delivery");

  const stages: VerticalPulseStage[] = [
    deriveZeusStage(zeusNodes, t),
    deriveHermesStage(hermesNodes, t),
    deriveHephaestusStage(workerNodes, t),
    deriveArgusStage(argusNodes, graph, t),
  ];

  const actualNodes = nodes.filter((n) => !isPlannedNode(n));
  const completedCount =
    graph.plan_progress?.completed_facts ??
    actualNodes.filter(isNodeDone).length;
  const runningCount =
    graph.plan_progress?.running_facts ??
    actualNodes.filter((n) => n.status === "running").length;

  const overallPulse = stages.some((s) => s.pulse) || runningCount > 0;
  let overallTone: PulseTone = "ok";
  if (overallPulse) {
    overallTone = "live";
  } else if (stages.some((s) => s.tone === "bad")) {
    overallTone = "bad";
  } else if (stages.some((s) => s.tone === "warn")) {
    overallTone = "warn";
  } else if (stages.every((s) => s.tone === "muted")) {
    overallTone = "muted";
  }

  const totalTokens = Math.max(0, graph.total_tokens ?? 0);

  return {
    runLabel: runId,
    overallTone,
    overallPulse,
    stages,
    metrics: {
      completedCount,
      runningCount,
      toolCalls: Math.max(0, graph.total_tool_calls ?? 0),
      totalTokens,
      tokensText: formatCompactTokens(totalTokens),
    },
    recentActions: deriveRecentActions(nodes, nowMs, t),
  };
}

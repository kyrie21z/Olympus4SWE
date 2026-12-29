import type { RunEvent, RunProjection } from "../api/types";

export type Translator = (key: string, vars?: Record<string, string | number>) => string;
export type InspectorTone = "ok" | "live" | "warn" | "bad" | "muted";

const identityTranslate: Translator = (key, vars) =>
  vars ? key.replace(/\{(\w+)\}/g, (_, k: string) => String(vars[k] ?? `{${k}}`)) : key;

const DEFAULT_NODE_LABELS: Record<string, string> = {
  intake: "输入分流",
  align: "需求对齐",
  critic: "多维评审",
  deliberate_design: "架构方案论证",
  gate_direction: "架构方向确认",
  design: "架构设计",
  gate_spec: "需求确认",
  gate_design: "架构确认",
  plan: "任务拆解",
  decompose: "任务拆解",
  gate_plan: "计划确认",
  execute: "编排执行",
  verify: "交付验收",
};

const DEFAULT_MATURITY_LABELS: Record<string, string> = {
  raw_intent: "原始意图",
  goal_spec_ready: "GoalSpec 就绪",
  design_spec_ready: "DesignSpec 就绪",
};

const RUN_STATUS_LABELS: Record<string, string> = {
  created: "已创建",
  aligning: "需求对齐中",
  designing: "架构设计中",
  planning: "任务拆解中",
  running: "执行中",
  executing: "执行中",
  verifying: "验收中",
  awaiting_human: "待人工确认",
  paused: "已暂停",
  completed: "已完成",
  failed: "执行失败",
  cancelled: "已取消",
};

const ROLE_LABELS: Record<string, string> = {
  captain: "队长",
  logician: "逻辑师",
  contrarian: "反方审查",
  researcher: "调研员",
  product: "产品评审",
  engineering: "工程评审",
  qa: "QA 验收",
  architect: "架构师",
  council: "Council",
  prometheus: "Council",
  athena: "Council",
  metis: "Council",
  hermes: "Hermes",
  chronos: "Hermes",
  hephaestus: "Hephaestus",
  builder: "Hephaestus",
  argus: "Argus",
  momus: "Argus",
  verifier: "Argus",
  zeus: "Zeus",
  human: "人工",
  system: "编排引擎",
  graph: "编排引擎",
};

const PHASE_LABELS: Record<string, string> = {
  decompose: "拆解",
  investigate: "调查",
  debate: "同伴互审",
  synthesize: "综合定稿",
  critique: "交叉评审",
  review: "评审",
  align: "对齐",
  design: "架构设计",
  plan: "任务规划",
  clarify: "澄清",
};

export interface ParsedActor {
  stage?: string;
  role?: string;
  phase?: string;
}

export function parseActorParts(actor?: string | null): ParsedActor {
  const raw = String(actor || "").trim();
  if (!raw) return {};
  const parts = raw.split(":").map((part) => part.trim()).filter(Boolean);
  if (parts.length >= 3) {
    return { stage: parts[0], role: parts[1], phase: parts[2] };
  }
  if (parts.length === 2) {
    if (ROLE_LABELS[parts[1]]) return { stage: parts[0], role: parts[1] };
    if (ROLE_LABELS[parts[0]]) return { role: parts[0], phase: parts[1] };
    return { stage: parts[0], role: parts[1] };
  }
  return { role: parts[0] };
}

export function translateRole(role?: string, t: Translator = identityTranslate): string {
  if (!role) return "";
  const key = role.toLowerCase();
  return ROLE_LABELS[key] ? t(ROLE_LABELS[key]) : role;
}

export function translatePhase(phase?: string, t: Translator = identityTranslate): string {
  if (!phase) return "";
  const key = phase.toLowerCase();
  return PHASE_LABELS[key] ? t(PHASE_LABELS[key]) : phase;
}

export interface FormattedInspectorEvent {
  seq: number;
  headline: string;
  tone: InspectorTone;
  raw: Record<string, unknown>;
}

function extractRound(event: RunEvent): number | null {
  const payload = event.payload || {};
  const roundIndex = payload.round_index;
  if (typeof roundIndex === "number" && Number.isFinite(roundIndex) && roundIndex >= 0) {
    return roundIndex + 1;
  }
  const round = payload.round;
  if (typeof round === "number" && Number.isFinite(round) && round > 0) {
    return round;
  }
  return null;
}

function formatDurationShort(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const totalSec = Math.round(ms / 1000);
  if (totalSec < 60) return `${totalSec}s`;
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return secs ? `${mins}m ${secs}s` : `${mins}m`;
}

export function formatInspectorEvent(
  event: RunEvent,
  t: Translator = identityTranslate,
  nodeLabels: Record<string, string> = DEFAULT_NODE_LABELS,
): FormattedInspectorEvent {
  const payload = (event.payload || {}) as Record<string, unknown>;
  const type = event.event_type || "";
  const parsed = parseActorParts(event.actor);
  const roleKey =
    (typeof payload.role === "string" && payload.role) ||
    parsed.role ||
    "";
  const phaseKey =
    (typeof payload.phase === "string" && payload.phase) ||
    parsed.phase ||
    "";
  const roleLabel = translateRole(roleKey, t);
  const phaseLabel = translatePhase(phaseKey, t);
  const round = extractRound(event);

  let headline = "";
  let tone: InspectorTone = "muted";

  if (type === "deliberation.agent_completed" || type === "deliberation.agent_started") {
    const started = type === "deliberation.agent_started";
    tone = started ? "live" : "ok";
    const who = roleLabel || t("协作成员");
    const action = phaseLabel || (started ? t("开始分析") : t("完成分析"));
    if (round !== null) {
      headline = started
        ? t("{who} · 第 {round} 轮开始{action}", { who, round, action })
        : t("{who} · 第 {round} 轮{action}", { who, round, action });
    } else {
      headline = started
        ? t("{who} · 开始{action}", { who, action })
        : t("{who} · {action}", { who, action });
    }
  } else if (type === "deliberation.round_started") {
    tone = "live";
    headline = round !== null
      ? t("多体讨论 · 第 {round} 轮开始", { round })
      : t("多体讨论开始");
  } else if (type === "deliberation.round_completed") {
    tone = "ok";
    headline = round !== null
      ? t("多体讨论 · 第 {round} 轮完成", { round })
      : t("多体讨论完成");
  } else if (type === "deliberation.round_failed") {
    tone = "bad";
    headline = round !== null
      ? t("多体讨论 · 第 {round} 轮异常", { round })
      : t("多体讨论异常");
  } else if (type === "deliberation.human_interjected") {
    tone = "warn";
    headline = t("人工 · 补充评审意见");
  } else if (type === "spec.saved") {
    tone = "ok";
    const ver = payload.version;
    headline = typeof ver === "number"
      ? t("需求规格已更新（GoalSpec v{ver}）", { ver })
      : t("需求规格已更新（GoalSpec）");
  } else if (type === "spec.aligned") {
    tone = "ok";
    headline = t("需求对齐已收敛");
  } else if (type === "spec.clarified") {
    tone = "ok";
    headline = t("人工 · 提交澄清回答");
  } else if (type === "spec.clarification_note") {
    tone = "muted";
    headline = t("人工 · 补充规格约束");
  } else if (type === "spec.resynthesized") {
    tone = "ok";
    headline = t("按澄清重新合成 GoalSpec");
  } else if (type === "design.saved") {
    tone = "ok";
    headline = t("架构规格已更新（DesignSpec）");
  } else if (type === "plan.saved") {
    tone = "ok";
    headline = t("任务计划已更新（TaskPlan）");
  } else if (type === "approval.recorded") {
    tone = "ok";
    headline = t("人工 · 已记录审批结论");
  } else if (type === "intake.triaged") {
    tone = "ok";
    headline = t("完成需求输入分级");
  } else if (type === "graph.node_started") {
    tone = "live";
    const node = typeof payload.node === "string" ? nodeLabels[payload.node] || payload.node : "";
    headline = node ? t("进入节点 · {node}", { node }) : t("节点开始执行");
  } else if (type === "graph.node_finished") {
    tone = "ok";
    const node = typeof payload.node === "string" ? nodeLabels[payload.node] || payload.node : "";
    headline = node ? t("节点完成 · {node}", { node }) : t("节点执行完成");
  } else if (type === "graph.node_paused" || type === "graph.paused") {
    tone = "warn";
    headline = t("节点暂停，等待人工确认");
  } else if (type === "graph.routed") {
    tone = "muted";
    const target = typeof payload.to === "string" ? nodeLabels[payload.to] || payload.to : "";
    headline = target ? t("流转至 {target}", { target }) : t("工作流路由推进");
  } else if (type === "graph.failed" || type === "graph.node_error") {
    tone = "bad";
    headline = t("节点执行中断");
  } else if (type === "graph.started") {
    tone = "live";
    headline = t("工作流开始执行");
  } else if (type === "graph.finished") {
    tone = "ok";
    headline = t("工作流执行完成");
  } else if (type === "run.status_changed") {
    const to = typeof payload.to === "string" ? payload.to : "";
    const statusLabel = RUN_STATUS_LABELS[to] ? t(RUN_STATUS_LABELS[to]) : to;
    tone = to === "failed" ? "bad" : to === "awaiting_human" || to === "paused" ? "warn" : to === "completed" ? "ok" : "live";
    headline = statusLabel ? t("运行状态更新 · {status}", { status: statusLabel }) : t("运行状态已更新");
  } else if (type === "run.created") {
    tone = "muted";
    headline = t("创建编排运行");
  } else if (type === "run.paused") {
    tone = "warn";
    headline = t("运行已暂停");
  } else if (type === "run.resumed") {
    tone = "live";
    headline = t("运行已恢复");
  } else {
    const cleanType = type.replace(/[._]+/g, " ").trim() || t("运行事件");
    headline = roleLabel
      ? round !== null
        ? `${roleLabel} · ${cleanType} (r${round})`
        : `${roleLabel} · ${cleanType}`
      : cleanType;
  }

  return {
    seq: event.event_seq,
    headline,
    tone,
    raw: {
      event_seq: event.event_seq,
      event_type: event.event_type,
      actor: event.actor,
      stage: event.stage,
      state_revision: event.state_revision,
      ...(event.created_at ? { created_at: event.created_at } : {}),
      ...(Object.keys(payload).length ? { payload } : {}),
    },
  };
}

export interface WorkflowNodeSummary {
  headline: string;
  metaChips: string[];
  artifactAction?: {
    label: string;
    view: "design" | "topology";
    targetId?: string;
  };
}

function computeEventsSpanMs(events: RunEvent[]): number | null {
  const times = events
    .map((event) => (event.created_at ? Date.parse(event.created_at) : Number.NaN))
    .filter((ms) => Number.isFinite(ms));
  if (times.length < 2) return null;
  const span = Math.max(...times) - Math.min(...times);
  return span > 0 ? span : null;
}

export function summarizeWorkflowNode(
  projection: RunProjection,
  name: string,
  events: RunEvent[],
  t: Translator = identityTranslate,
  nodeLabels: Record<string, string> = DEFAULT_NODE_LABELS,
): WorkflowNodeSummary {
  const status = (projection.workflow.node_statuses || {})[name] || "pending";
  const label = nodeLabels[name] || name;
  const spec = projection.spec;
  const design = projection.design;
  const plan = projection.plan;

  const metaChips: string[] = [];
  const rounds = events
    .map((event) => extractRound(event))
    .filter((value): value is number => value !== null);
  if (rounds.length) {
    metaChips.push(t("第 {round} 轮", { round: Math.max(...rounds) }));
  }
  const spanMs = computeEventsSpanMs(events);
  if (spanMs !== null) {
    metaChips.push(t("耗时 {duration}", { duration: formatDurationShort(spanMs) }));
  }
  if (events.length) {
    metaChips.push(t("{count} 条动态", { count: events.length }));
  }

  let headline = "";
  let artifactAction: WorkflowNodeSummary["artifactAction"];

  if (["align", "critic", "gate_spec"].includes(name)) {
    if (spec) {
      const reqCount = (spec.requirements || []).length;
      const blockers = (spec.open_ambiguities || []).filter((amb) => amb && amb.blocking && !amb.answer).length;
      if (status === "completed") {
        headline = blockers > 0
          ? t("已完成{label}，GoalSpec v{ver} 已就绪（{reqs} 条需求，{blockers} 项待拍板）", {
              label,
              ver: spec.version || 1,
              reqs: reqCount,
              blockers,
            })
          : t("已完成{label}，GoalSpec v{ver} 已就绪（{reqs} 条需求）", {
              label,
              ver: spec.version || 1,
              reqs: reqCount,
            });
      } else if (status === "running") {
        headline = t("正在执行{label}，多角色并行梳理需求与边界…", { label });
      } else {
        headline = blockers > 0
          ? t("GoalSpec v{ver} 等待审阅，尚有 {blockers} 项待拍板", {
              ver: spec.version || 1,
              blockers,
            })
          : t("GoalSpec v{ver} 已生成，等待人工确认", { ver: spec.version || 1 });
      }
      artifactAction = {
        label: t("查看 GoalSpec"),
        view: "design",
        targetId: projection.approval_reviews?.approve_spec ? "hitl-approval-reviews" : "run-spec-detail",
      };
    }
  } else if (["design", "deliberate_design", "gate_design", "gate_direction"].includes(name)) {
    if (design) {
      const modules = (design.modules || []).length;
      if (status === "completed") {
        headline = t("已完成{label}，DesignSpec v{ver} 已就绪（{modules} 个模块）", {
          label,
          ver: design.version || 1,
          modules,
        });
      } else if (status === "running") {
        headline = t("正在执行{label}，持续完善架构与模块契约…", { label });
      } else {
        headline = t("DesignSpec v{ver} 已生成（{modules} 个模块），等待人工确认", {
          ver: design.version || 1,
          modules,
        });
      }
      artifactAction = {
        label: t("查看 DesignSpec"),
        view: "design",
      };
    }
  } else if (["plan", "decompose", "gate_plan", "execute"].includes(name)) {
    if (plan) {
      headline = t("任务计划已生成（共 {count} 项任务）", {
        count: (plan.tasks || []).length,
      });
      artifactAction = {
        label: t("查看任务计划"),
        view: "topology",
      };
    }
  } else if (name === "intake" && projection.triage) {
    const rawMaturity = projection.triage.maturity;
    const maturity = DEFAULT_MATURITY_LABELS[rawMaturity] ? t(DEFAULT_MATURITY_LABELS[rawMaturity]) : rawMaturity;
    headline = t("已完成需求输入分级：{maturity}", { maturity });
  }

  if (!headline) {
    if (status === "completed") {
      headline = t("已完成「{label}」阶段", { label });
    } else if (status === "running") {
      headline = t("正在执行「{label}」阶段…", { label });
    } else if (status === "failed") {
      headline = t("「{label}」执行中断，请查看下方错误详情", { label });
    } else if (status === "waiting" || status === "paused") {
      headline = t("「{label}」等待人工确认后继续推进", { label });
    } else {
      headline = t("「{label}」尚未开始，等待前置步骤完成", { label });
    }
  }

  return { headline, metaChips, artifactAction };
}

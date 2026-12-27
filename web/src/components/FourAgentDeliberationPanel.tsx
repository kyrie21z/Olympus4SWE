import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  Compass,
  Cpu,
  Flame,
  Gavel,
  Loader2,
  MessageSquare,
  RotateCcw,
  Scale,
  Search,
  Send,
  Sparkles,
  UserCheck,
} from "lucide-react";

import type {
  AgentTurnMetric,
  FourAgentDeliberation,
  FourAgentRound,
  GoalSpec,
  HumanDecisionFork,
  PeerDebateMessage,
  ResolvedConflict,
  SpecialistReport,
} from "../api/types";
import { useI18n } from "../i18n";
import { waitingForFullReview } from "../lib/workflowCatalog";
import type { Workbench } from "../state/workbench";
import { Badge, Button } from "./ui";

type AgentRole = "captain" | "researcher" | "logician" | "contrarian";
type SpecialistRole = "researcher" | "logician" | "contrarian";
type PanelTab = "synthesis" | "debate" | "reports";

interface RoleMetaEntry {
  label: string;
  enLabel: string;
  desc: string;
  enDesc: string;
  borderCls: string;
}

const ROLE_META: Record<AgentRole, RoleMetaEntry> = {
  captain: {
    label: "总控队长",
    enLabel: "Captain",
    desc: "开会分活 · 总结定稿 · 出选择题问你",
    enDesc: "Assign tasks · Summarize · Ask you to decide",
    borderCls: "delib-role-product",
  },
  researcher: {
    label: "事实调研",
    enLabel: "Researcher",
    desc: "理清要做哪些功能、用户怎么一步步用",
    enDesc: "List core features & how users use them",
    borderCls: "delib-role-qa",
  },
  logician: {
    label: "逻辑推演",
    enLabel: "Logician",
    desc: "专找需求漏掉的细节和各种特殊情况",
    enDesc: "Spot missing details & edge-case scenarios",
    borderCls: "delib-role-product",
  },
  contrarian: {
    label: "创意反共识",
    enLabel: "Contrarian",
    desc: "专问值不值得做、有没有更省事的玩法",
    enDesc: "Ask if it's worth it & pitch simpler ways",
    borderCls: "delib-role-engineering",
  },
};

const PHASE_STEPS: {
  id: "decompose" | "investigate" | "debate" | "synthesize" | "human";
  num: string;
  label: string;
  enLabel: string;
}[] = [
  { id: "decompose", num: "1", label: "队长拆解", enLabel: "Decompose" },
  { id: "investigate", num: "2", label: "三专长并行", enLabel: "Investigate" },
  { id: "debate", num: "3", label: "同伴互审辩论", enLabel: "Peer Debate" },
  { id: "synthesize", num: "4", label: "队长提炼分歧", enLabel: "Synthesize" },
  { id: "human", num: "5", label: "人类拍板定稿", enLabel: "Human Ruling" },
];

const PHASE_LABELS: Record<string, { zh: string; en: string }> = {
  decompose: { zh: "第 1 步 · 队长拆解", en: "Step 1 · Decompose" },
  investigate: { zh: "第 2 步 · 专长调研", en: "Step 2 · Investigate" },
  debate: { zh: "第 3 步 · 同伴互审", en: "Step 3 · Peer Debate" },
  synthesize: { zh: "第 4 步 · 队长综合", en: "Step 4 · Synthesize" },
};

const STANCE_META: Record<
  string,
  {
    label: string;
    enLabel: string;
    actionVerb: string;
    enActionVerb: string;
    claimTag: string;
    enClaimTag: string;
    variant: "warn" | "ok" | "live" | "muted";
  }
> = {
  challenge: {
    label: "质疑",
    enLabel: "Challenge",
    actionVerb: "向对方提出质疑",
    enActionVerb: "challenges",
    claimTag: "反驳 / 指出问题",
    enClaimTag: "Counter / Issue",
    variant: "warn",
  },
  verify: {
    label: "核验",
    enLabel: "Verify",
    actionVerb: "核验并确认对方观点",
    enActionVerb: "verifies",
    claimTag: "核验 / 确认成立",
    enClaimTag: "Verified",
    variant: "ok",
  },
  refine: {
    label: "精炼",
    enLabel: "Refine",
    actionVerb: "向对方提出细化建议",
    enActionVerb: "refines",
    claimTag: "补充 / 细化问题",
    enClaimTag: "Refinement",
    variant: "live",
  },
  agree: {
    label: "认同",
    enLabel: "Agree",
    actionVerb: "认同并采纳对方观点",
    enActionVerb: "agrees with",
    claimTag: "认同 / 采纳观点",
    enClaimTag: "Agreed",
    variant: "ok",
  },
};

function fmtTokens(n: number | undefined): string {
  const v = Number(n || 0);
  if (!v) return "0";
  return v >= 1000 ? `${(v / 1000).toFixed(1)}kt` : `${v}`;
}

function RoleIcon({ role }: { role: AgentRole }) {
  if (role === "captain") return <Compass size={16} aria-hidden="true" />;
  if (role === "researcher") return <Search size={16} aria-hidden="true" />;
  if (role === "logician") return <Cpu size={16} aria-hidden="true" />;
  return <Flame size={16} aria-hidden="true" />;
}

function phaseRank(phase: string): number {
  if (phase === "decompose") return 0;
  if (phase === "investigate") return 1;
  if (phase === "debate") return 2;
  if (phase === "synthesize") return 3;
  return 4;
}

const _STOP_TOKENS = new Set([
  "用户",
  "系统",
  "功能",
  "应该",
  "需要",
  "不能",
  "可以",
  "要求",
  "方案",
  "建议",
  "问题",
  "进行",
  "以及",
  "如果",
  "或者",
  "这个",
  "那个",
  "一个",
  "首版",
  "当前",
  "必须",
  "明确",
  "支持",
  "提供",
  "实现",
  "避免",
  "保留",
  "the",
  "and",
  "for",
  "with",
  "that",
  "this",
  "from",
  "into",
  "must",
  "only",
  "should",
]);

function extractMatchTokens(text: string): Set<string> {
  const tokens = new Set<string>();
  const lower = (text || "").toLowerCase();
  for (const m of lower.matchAll(/[a-z0-9_]{3,}/g)) {
    if (!_STOP_TOKENS.has(m[0])) tokens.add(m[0]);
  }
  for (const seg of lower.matchAll(/[\u4e00-\u9fff]{2,}/g)) {
    const s = seg[0];
    for (let i = 0; i < s.length - 1; i += 1) {
      const bg = s.slice(i, i + 2);
      if (!_STOP_TOKENS.has(bg)) tokens.add(bg);
    }
  }
  return tokens;
}

function findMatchedTargetPoint(
  msg: PeerDebateMessage,
  report: SpecialistReport | undefined,
): string | null {
  if (!report) return null;
  const queryText = `${msg.claim || ""} ${msg.reasoning || ""}`;
  const queryTokens = extractMatchTokens(queryText);
  const candidates: { display: string; corpus: string; id?: string }[] = [];
  for (const f of report.findings || []) {
    const title = (f.title || "").trim();
    const detail = (f.detail || "").trim();
    if (!title && !detail) continue;
    const shortDetail = detail.length > 56 ? `${detail.slice(0, 56)}…` : detail;
    candidates.push({
      id: (f.finding_id || "").trim(),
      display: title && shortDetail ? `${title}（${shortDetail}）` : title || shortDetail,
      corpus: `${title} ${detail}`,
    });
  }
  for (const req of report.proposed_requirements || []) {
    const t = (req || "").trim();
    if (t) candidates.push({ display: t.length > 72 ? `${t.slice(0, 72)}…` : t, corpus: t });
  }
  for (const bs of report.blind_spots_flagged || []) {
    const t = (bs || "").trim();
    if (t) candidates.push({ display: t.length > 72 ? `${t.slice(0, 72)}…` : t, corpus: t });
  }

  let bestDisplay: string | null = null;
  let bestScore = 0;
  for (const cand of candidates) {
    let score = 0;
    if (cand.id && cand.id.length >= 2 && queryText.includes(cand.id)) {
      score += 6;
    }
    const candTokens = extractMatchTokens(cand.corpus);
    for (const tok of candTokens) {
      if (queryTokens.has(tok)) score += 1;
    }
    if (score > bestScore) {
      bestScore = score;
      bestDisplay = cand.display;
    }
  }
  // Only show the quote box when a specific finding/point actually matches the debate topic.
  // Never fall back to an unrelated generic report headline (which looks off-topic).
  return bestScore >= 2 ? bestDisplay : null;
}

export function FourAgentDeliberationPanel({
  runId,
  fourAgent,
  spec,
  specApproved,
  hasStage2,
  busy,
  runAction,
  workbench,
}: {
  runId: string;
  fourAgent: FourAgentDeliberation;
  spec: GoalSpec | null | undefined;
  specApproved: boolean;
  hasStage2: boolean;
  busy: boolean;
  runAction: (fn: () => Promise<unknown>) => Promise<void>;
  workbench: Workbench;
}) {
  const { isEnglish } = useI18n();
  const L = (zh: string, en: string) => (isEnglish ? en : zh);
  const roleLabel = (role: string) => {
    const meta = ROLE_META[role as AgentRole];
    return meta ? (isEnglish ? meta.enLabel : meta.label) : role;
  };
  const roleDesc = (role: AgentRole) =>
    isEnglish ? ROLE_META[role].enDesc : ROLE_META[role].desc;
  const phaseLabel = (phase: string) => {
    const entry = PHASE_LABELS[phase];
    return entry ? (isEnglish ? entry.en : entry.zh) : phase;
  };

  const rounds: FourAgentRound[] = fourAgent.rounds || [];
  const agentRuns: AgentTurnMetric[] = fourAgent.agent_runs || [];
  const activePhase = fourAgent.active_phase || "ready";
  const isRunning = activePhase !== "ready";

  const [selectedRoundIdx, setSelectedRoundIdx] = useState<number | null>(null);
  const [tab, setTab] = useState<PanelTab>("synthesis");
  const manualTabInRunRef = useRef(false);
  const prevRunningRef = useRef(isRunning);
  const [debateFilter, setDebateFilter] = useState<"all" | SpecialistRole>("all");
  const [activeReportRole, setActiveReportRole] = useState<SpecialistRole>("researcher");
  const [followup, setFollowup] = useState("");
  const [submittingFollowup, setSubmittingFollowup] = useState<string | null>(null);
  const followupRef = useRef<HTMLTextAreaElement>(null);
  const rulingZoneRef = useRef<HTMLDivElement>(null);
  const synthesisCardRef = useRef<HTMLDivElement>(null);
  const debateRoomRef = useRef<HTMLDivElement>(null);
  const captainPlanRef = useRef<HTMLDivElement>(null);
  const specialistReportsRef = useRef<HTMLDivElement>(null);
  const liveBoxRef = useRef<HTMLDivElement>(null);

  const liveRuns = useMemo(() => {
    if (!agentRuns.length) return [];
    let lastDecomposeIdx = -1;
    for (let i = agentRuns.length - 1; i >= 0; i -= 1) {
      if (agentRuns[i].phase === "decompose") {
        lastDecomposeIdx = i;
        break;
      }
    }
    if (lastDecomposeIdx >= 0) {
      const slice = agentRuns.slice(lastDecomposeIdx);
      const anyRunningOutside = agentRuns.some(
        (r, idx) => idx < lastDecomposeIdx && r.status === "running",
      );
      if (!anyRunningOutside) return slice;
    }
    return agentRuns.slice(-8);
  }, [agentRuns]);

  // Interactive human decision drafts (decision_id -> { optionId, answer })
  const [decisionDrafts, setDecisionDrafts] = useState<
    Record<string, { optionId: string | null; answer: string }>
  >({});
  const [editingDecisionId, setEditingDecisionId] = useState<string | null>(null);

  // One-click veto / override state for AI auto-resolved conflicts
  const [overrideTargetId, setOverrideTargetId] = useState<string | null>(null);
  const [overrideText, setOverrideText] = useState("");

  useEffect(() => {
    setDecisionDrafts({});
    setEditingDecisionId(null);
    setOverrideTargetId(null);
    setOverrideText("");
    setSelectedRoundIdx(null);
  }, [runId, rounds.length]);

  useEffect(() => {
    setFollowup("");
    setSubmittingFollowup(null);
    manualTabInRunRef.current = false;
  }, [runId]);

  const currentRoundIndex =
    selectedRoundIdx !== null && selectedRoundIdx < rounds.length
      ? selectedRoundIdx
      : Math.max(0, rounds.length - 1);
  const latestRound: FourAgentRound | null = rounds.length ? rounds[rounds.length - 1] : null;
  const round: FourAgentRound | null = rounds[currentRoundIndex] ?? null;
  const isViewingLatestRound = rounds.length === 0 || currentRoundIndex === rounds.length - 1;
  const isStreamingLiveRound = Boolean(
    isRunning &&
      isViewingLatestRound &&
      round &&
      !(round.pending_decisions || []).length &&
      !(round.resolved_conflicts || []).length &&
      !(round.adopted_insights || []).length,
  );

  // Auto-surface live reports & debate cards as each step lands during an in-flight round,
  // then return to Tab 1 (Human Rulings & Synthesis) as soon as the round finishes.
  useEffect(() => {
    const wasRunning = prevRunningRef.current;
    prevRunningRef.current = isRunning;
    if (isRunning && !wasRunning) {
      manualTabInRunRef.current = false;
    }
    if (!isRunning && wasRunning) {
      manualTabInRunRef.current = false;
      setTab("synthesis");
      return;
    }
    if (!isStreamingLiveRound || !round || manualTabInRunRef.current) return;
    if ((round.debate_messages || []).length > 0) {
      setTab("debate");
    } else if ((round.reports || []).length > 0 || round.plan?.problem_framing) {
      setTab("reports");
      const readyReports = round.reports || [];
      const firstReadyRole = readyReports[0]?.role as SpecialistRole | undefined;
      if (firstReadyRole && !readyReports.some((r) => r.role === activeReportRole)) {
        setActiveReportRole(firstReadyRole);
      }
    }
  }, [
    isRunning,
    isStreamingLiveRound,
    round?.debate_messages?.length,
    round?.reports?.length,
    round?.plan?.problem_framing,
  ]);

  const pendingDecisions: HumanDecisionFork[] = round?.pending_decisions || [];
  const unansweredForks = pendingDecisions.filter((d) => !(d.chosen_answer || "").trim());
  const unresolvedForks = unansweredForks.filter((d) => d.blocking !== false);
  const latestUnresolvedForks = (latestRound?.pending_decisions || []).filter(
    (d) => d.blocking !== false && !(d.chosen_answer || "").trim(),
  );
  const decidedForks = pendingDecisions.filter((d) => Boolean((d.chosen_answer || "").trim()));
  const overriddenConflicts = (round?.resolved_conflicts || []).filter(
    (c) => c.overridden_by_human,
  );
  const interactiveEditable = !specApproved && !hasStage2 && !isRunning && isViewingLatestRound;

  const reportByRole = useMemo(() => {
    const map: Partial<Record<SpecialistRole, SpecialistReport>> = {};
    for (const rep of round?.reports || []) {
      map[rep.role as SpecialistRole] = rep;
    }
    return map;
  }, [round?.reports]);

  const getDraftFor = (fork: HumanDecisionFork): { optionId: string | null; answer: string } => {
    const existing = decisionDrafts[fork.decision_id];
    if (existing) return existing;
    if ((fork.chosen_answer || "").trim()) {
      return { optionId: fork.chosen_option_id ?? null, answer: fork.chosen_answer || "" };
    }
    const rec = (fork.options || []).find((o) => o.recommended) || (fork.options || [])[0];
    return rec ? { optionId: rec.option_id, answer: rec.label } : { optionId: null, answer: "" };
  };

  const setForkChoice = (decisionId: string, optionId: string | null, answer: string) => {
    setDecisionDrafts((prev) => ({ ...prev, [decisionId]: { optionId, answer } }));
  };

  const scrollToRulings = () => {
    if (!isViewingLatestRound) setSelectedRoundIdx(null);
    setTab("synthesis");
    setTimeout(() => {
      (rulingZoneRef.current || synthesisCardRef.current)?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    }, 40);
  };

  const handlePhaseStepClick = (
    stepId: "decompose" | "investigate" | "debate" | "synthesize" | "human",
  ) => {
    if (!round) {
      liveBoxRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    manualTabInRunRef.current = true;
    if (stepId === "decompose") {
      setTab("reports");
      setTimeout(() => {
        captainPlanRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 40);
      return;
    }
    if (stepId === "investigate") {
      setTab("reports");
      setTimeout(() => {
        specialistReportsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 40);
      return;
    }
    if (stepId === "debate") {
      setTab("debate");
      setTimeout(() => {
        debateRoomRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 40);
      return;
    }
    if (stepId === "synthesize") {
      setTab("synthesis");
      setTimeout(() => {
        synthesisCardRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 40);
      return;
    }
    scrollToRulings();
  };

  const submitHumanRulings = (forksToSubmit: HumanDecisionFork[]) => {
    if (!interactiveEditable || !round) return;
    const rulings: Record<string, { option_id: string | null; answer: string }> = {};
    for (const fork of forksToSubmit) {
      const draft = getDraftFor(fork);
      const ans = draft.answer.trim();
      if (ans) {
        rulings[fork.decision_id] = { option_id: draft.optionId, answer: ans };
      }
    }
    if (!Object.keys(rulings).length) return;
    void runAction(async () => {
      const ok = await workbench.askAndRepair(
        "align_deliberation",
        "human_rulings",
        JSON.stringify({
          round_index: round.round_index,
          spec_hash: spec?.content_hash || undefined,
          rulings,
        }),
      );
      if (ok) {
        setEditingDecisionId(null);
        setSelectedRoundIdx(null);
      }
    });
  };

  const submitConflictOverride = (conflict: ResolvedConflict) => {
    if (!interactiveEditable || !round) return;
    const text = overrideText.trim();
    if (!text) return;
    void runAction(async () => {
      const ok = await workbench.askAndRepair(
        "align_deliberation",
        conflict.conflict_id,
        JSON.stringify({
          round_index: round.round_index,
          spec_hash: spec?.content_hash || undefined,
          conflict_id: conflict.conflict_id,
          override: text,
        }),
      );
      if (ok) {
        setOverrideTargetId(null);
        setOverrideText("");
      }
    });
  };

  const jumpIntoDebate = (msg: PeerDebateMessage) => {
    const fromLabel = roleLabel(msg.from_role);
    const toLabel =
      msg.to_role === "all" ? L("全体专长", "All Specialists") : roleLabel(msg.to_role);
    const snippet = isEnglish
      ? `Regarding "${fromLabel} -> ${toLabel}" on "${msg.claim}", my requirement is: `
      : `针对「${fromLabel} → ${toLabel}」关于「${msg.claim}」的辩论，我的要求是：`;
    setFollowup((prev) => {
      const trimmed = prev.trimEnd();
      if (!trimmed) return snippet;
      if (trimmed.includes(snippet.trim())) return prev;
      return `${trimmed}\n${snippet}`;
    });
    setTimeout(() => {
      const el = followupRef.current;
      if (!el) return;
      el.scrollIntoView({ behavior: "smooth", block: "nearest" });
      el.focus();
      const end = el.value.length;
      el.setSelectionRange(end, end);
    }, 20);
  };

  const roleStats = useMemo(() => {
    const map: Record<
      AgentRole,
      { running: boolean; completedCount: number; tokens: number; cached: number; lastSummary: string }
    > = {
      captain: { running: false, completedCount: 0, tokens: 0, cached: 0, lastSummary: "" },
      researcher: { running: false, completedCount: 0, tokens: 0, cached: 0, lastSummary: "" },
      logician: { running: false, completedCount: 0, tokens: 0, cached: 0, lastSummary: "" },
      contrarian: { running: false, completedCount: 0, tokens: 0, cached: 0, lastSummary: "" },
    };
    for (const run of agentRuns) {
      const slot = map[run.role as AgentRole];
      if (!slot) continue;
      if (run.status === "running") slot.running = true;
      if (run.status === "completed") slot.completedCount += 1;
      slot.tokens += (run.input_tokens || 0) + (run.output_tokens || 0);
      slot.cached += run.cached_tokens || 0;
      if (run.summary) slot.lastSummary = run.summary;
    }
    return map;
  }, [agentRuns]);

  const handleRoleChipClick = (role: AgentRole) => {
    manualTabInRunRef.current = true;
    if (role === "captain") {
      setTab(isStreamingLiveRound ? "reports" : "synthesis");
      return;
    }
    setActiveReportRole(role);
    setDebateFilter(role);
    if (tab === "synthesis") setTab("reports");
  };

  const debateMessages: PeerDebateMessage[] = round?.debate_messages || [];
  const filteredDebate =
    debateFilter === "all"
      ? debateMessages
      : debateMessages.filter(
          (m) => m.from_role === debateFilter || m.to_role === debateFilter,
        );
  const activeReport: SpecialistReport | undefined = reportByRole[activeReportRole];

  const curRank = phaseRank(activePhase);
  const hasSpecBlockers = Boolean(
    (spec?.open_ambiguities || []).some((amb) => amb && amb.blocking && !(amb.answer || "").trim()),
  );
  const hasUnresolvedDecisions = latestUnresolvedForks.length > 0;
  const hasRoundUnresolved = unresolvedForks.length > 0;
  const canApprove = Boolean(
    spec &&
      !waitingForFullReview(workbench.state.projection) &&
      !specApproved &&
      !hasStage2 &&
      !isRunning &&
      latestRound &&
      !hasUnresolvedDecisions &&
      !hasSpecBlockers,
  );
  const readyDraftCount = unansweredForks.filter((f) => Boolean(getDraftFor(f).answer.trim())).length;

  return (
    <section
      className="delib-stage delib-grok-stage"
      aria-label={L("Stage 1 四角色多体协同", "Stage 1 Four-Agent Deliberation")}
    >
      {/* Header + Status Badge */}
      <div className="delib-row-between">
        <div className="delib-row">
          <Sparkles size={18} aria-hidden="true" />
          <h3 className="delib-grok-title">
            {L("Stage 1 · 四角色多体协同讨论", "Stage 1 · Four-Agent Deliberation")}
          </h3>
          <Badge variant={isRunning ? "live" : hasUnresolvedDecisions ? "warn" : "ok"}>
            {isRunning
              ? L("多 Agent 实时讨论中…", "4 Agents deliberating live…")
              : hasUnresolvedDecisions
                ? L(
                    `待你拍板（${latestUnresolvedForks.length} 项取舍）`,
                    `Awaiting your ruling (${latestUnresolvedForks.length})`,
                  )
                : specApproved
                  ? L("已批准进入 Stage 2", "Approved for Stage 2")
                  : L(
                      `待你批准冻结 · ${rounds.length} 轮收敛`,
                      `Ready to approve · ${rounds.length} round(s)`,
                    )}
          </Badge>
          {round?.shared_prefix_chars ? (
            <Badge variant="muted">
              {L(
                `共享前缀 ${round.shared_prefix_chars} 字符`,
                `Shared prefix ${round.shared_prefix_chars} chars`,
              )}
            </Badge>
          ) : null}
          {!isViewingLatestRound && rounds.length > 1 ? (
            <Badge variant="muted">{L("历史轮次只读", "Past round (read-only)")}</Badge>
          ) : null}
        </div>
        {rounds.length > 1 ? (
          <div className="delib-row">
            {rounds.map((r, idx) => (
              <button
                key={r.round_index}
                type="button"
                className="lane-chip delib-chip-sm"
                aria-pressed={idx === currentRoundIndex ? "true" : "false"}
                onClick={() => {
                  setSelectedRoundIdx(idx);
                  setEditingDecisionId(null);
                  setOverrideTargetId(null);
                }}
              >
                {L(
                  `第 ${idx + 1} 轮 · ${r.trigger === "human_followup" ? "人工追问" : "初始讨论"}`,
                  `Round ${idx + 1} · ${r.trigger === "human_followup" ? "Follow-up" : "Initial"}`,
                )}
              </button>
            ))}
          </div>
        ) : null}
      </div>

      {/* ALWAYS-VISIBLE NEXT-STEP ACTION BANNER (impossible to miss on ANY tab) */}
      <div
        className="delib-grok-next-banner"
        data-tone={
          isRunning
            ? "live"
            : hasUnresolvedDecisions
              ? "warn"
              : canApprove
                ? "accent"
                : "ok"
        }
        role="region"
        aria-label={L("当前下一步操作指引", "Next-step action guide")}
      >
        <div className="delib-col-xs delib-grow">
          <div className="delib-row">
            <Badge
              variant={
                isRunning
                  ? "live"
                  : hasUnresolvedDecisions
                    ? "warn"
                    : canApprove
                      ? "live"
                      : "ok"
              }
            >
              {L("下一步", "Next Step")}
            </Badge>
            <strong className="delib-grok-subhead">
              {isRunning
                ? L(
                    "等待 4 个 Agent 完成推演与互审，稍后将提炼核心产品取舍交由你拍板",
                    "Waiting for the 4 agents to finish analysis and peer debate; key product trade-offs will appear for your ruling",
                  )
                : hasUnresolvedDecisions && !specApproved
                  ? L(
                      `还有 ${latestUnresolvedForks.length} 项产品取舍等你拍板，可先补答或直接按默认假设开跑`,
                      `${latestUnresolvedForks.length} product trade-off(s) open — answer them or proceed with defaults`,
                    )
                  : canApprove
                    ? L(
                        `拍板已全部落定（GoalSpec v${latestRound?.spec_version ?? spec?.version ?? 1}），点击右侧按钮批准并进入 Stage 2 架构设计`,
                        `All rulings applied (GoalSpec v${latestRound?.spec_version ?? spec?.version ?? 1}). Approve on the right to enter Stage 2 design`,
                      )
                    : L(
                        "Stage 1 需求规格已由你批准冻结，流程已推进至下一阶段",
                        "Stage 1 GoalSpec is frozen and approved; workflow has advanced to the next stage",
                      )}
            </strong>
          </div>
          <span className="delib-grok-next-sub">
            {isEnglish
              ? `Your 3 controls: (1) Direction locked -> (2) Rule trade-offs${decidedForks.length ? ` (${decidedForks.length} ruled)` : ""}${overriddenConflicts.length ? ` / ${overriddenConflicts.length} overridden` : ""} -> (3) ${specApproved ? "Approved & frozen" : "Approve for Stage 2"}`
              : `你的 3 项主导权：① 前置对齐锁定方向（已完成） → ② 拍板关键取舍${decidedForks.length ? `（已拍板 ${decidedForks.length} 项）` : ""}${overriddenConflicts.length ? ` / 改判 ${overriddenConflicts.length} 项` : ""} → ③ ${specApproved ? "已冻结放行" : "确认批准进入 Stage 2"}`}
          </span>
        </div>

        <div className="delib-row">
          {hasUnresolvedDecisions && !isRunning && !specApproved ? (
            <>
              <Button
                variant="default"
                data-testid="delib-accept-risk-run-btn"
                disabled={
                  busy ||
                  Boolean(workbench.state.projection?.pending_resynthesis) ||
                  waitingForFullReview(workbench.state.projection) ||
                  hasStage2
                }
                onClick={() => void runAction(() => workbench.approveSpecAcceptRisk())}
              >
                <CheckCircle2 size={15} aria-hidden="true" />
                <span>
                  {L(
                    "按当前规格与默认假设直接开跑",
                    "Run with Current Spec & Defaults",
                  )}
                </span>
              </Button>
              <Button variant="outline" disabled={busy} onClick={scrollToRulings}>
                <Gavel size={15} aria-hidden="true" />
                <span>
                  {L(
                    `先补答这 ${latestUnresolvedForks.length} 项`,
                    `Answer ${latestUnresolvedForks.length} Item(s) First`,
                  )}
                </span>
                <ArrowRight size={14} aria-hidden="true" />
              </Button>
            </>
          ) : null}
          {canApprove ? (
            <Button
              variant="default"
              disabled={busy}
              onClick={() => void runAction(() => workbench.approve("approve_spec"))}
            >
              <CheckCircle2 size={15} aria-hidden="true" />
              <span>{L("批准 GoalSpec 并进入 Stage 2", "Approve GoalSpec & Enter Stage 2")}</span>
              <ArrowRight size={14} aria-hidden="true" />
            </Button>
          ) : null}
        </div>
      </div>

      {/* 5-Step Clickable Pipeline Rail (including Step 5: Human Final Ruling) */}
      <div
        className="delib-grok-steps delib-grok-steps-5"
        role="group"
        aria-label={L("五步人机协同流程", "Five-step human-agent deliberation flow")}
      >
        {PHASE_STEPS.map((step, idx) => {
          let state: "done" | "active" | "pending" = "pending";
          if (step.id === "human") {
            if (specApproved) {
              state = "done";
            } else if (!isRunning && round) {
              state = "active";
            }
          } else {
            const done = curRank > idx;
            const active = curRank === idx && isRunning;
            state = done ? "done" : active ? "active" : "pending";
          }
          const stepTitle = isEnglish ? step.enLabel : step.label;
          return (
            <button
              key={step.id}
              type="button"
              className="delib-grok-step"
              data-state={state}
              title={L(`点击跳转到「${stepTitle}」`, `Jump to "${stepTitle}"`)}
              onClick={() => handlePhaseStepClick(step.id)}
            >
              <span className="delib-grok-step-num">
                {state === "done" ? (
                  <CheckCircle2 size={14} aria-hidden="true" />
                ) : state === "active" && step.id !== "human" ? (
                  <Loader2 size={14} aria-hidden="true" />
                ) : step.id === "human" ? (
                  <Gavel size={14} aria-hidden="true" />
                ) : (
                  step.num
                )}
              </span>
              <span>{stepTitle}</span>
            </button>
          );
        })}
      </div>

      {/* 4 Clickable Live Agent Chips */}
      <div className="delib-grok-agents">
        {(["captain", "researcher", "logician", "contrarian"] as AgentRole[]).map((role) => {
          const meta = ROLE_META[role];
          const stat = roleStats[role];
          const activeChip =
            (tab === "synthesis" && role === "captain") ||
            (tab === "reports" && activeReportRole === role) ||
            (tab === "debate" && debateFilter === role);
          return (
            <button
              key={role}
              type="button"
              className={`delib-grok-agent-chip ${meta.borderCls}`}
              data-selected={activeChip ? "true" : "false"}
              data-running={stat.running ? "true" : "false"}
              onClick={() => handleRoleChipClick(role)}
            >
              <div className="delib-row-between">
                <span className="delib-grok-agent-name">
                  <RoleIcon role={role} />
                  <span>{roleLabel(role)}</span>
                </span>
                <Badge variant={stat.running ? "live" : stat.completedCount > 0 ? "ok" : "muted"}>
                  {stat.running
                    ? L("思考中…", "Thinking…")
                    : stat.completedCount > 0
                      ? L(`发言 ${stat.completedCount} 次`, `${stat.completedCount} turns`)
                      : L("待命", "Idle")}
                </Badge>
              </div>
              <span className="delib-grok-agent-desc">{roleDesc(role)}</span>
              {stat.tokens > 0 ? (
                <span className="delib-mono">
                  {fmtTokens(stat.tokens)}
                  {stat.cached > 0
                    ? L(` · 缓存 ${fmtTokens(stat.cached)}`, ` · cache ${fmtTokens(stat.cached)}`)
                    : ""}
                </span>
              ) : null}
            </button>
          );
        })}
      </div>

      {/* Live Running Stream (shown for BOTH Round 1 AND follow-up Round 2+!) */}
      {!round || isRunning || Boolean(submittingFollowup) ? (
        <div ref={liveBoxRef} className="delib-card delib-grok-live-box">
          <div className="delib-row-between">
            <div className="delib-row">
              <Loader2 size={18} aria-hidden="true" />
              <strong className="delib-grok-subhead">
                {rounds.length > 0
                  ? L(
                      `第 ${rounds.length + 1} 轮多体讨论实时直播（4 个 Agent 正在协作推演…）`,
                      `Round ${rounds.length + 1} live deliberation stream (4 agents collaborating…)`,
                    )
                  : L(
                      "第 1 轮多体讨论实时直播（4 个 Agent 正在分工推演与互审…）",
                      "Round 1 live deliberation stream (4 agents investigating and debating…)",
                    )}
              </strong>
            </div>
            <Badge variant="live">
              {PHASE_LABELS[activePhase]
                ? phaseLabel(activePhase)
                : L("正在启动讨论…", "Starting deliberation…")}
            </Badge>
          </div>
          {submittingFollowup ? (
            <div className="delib-grok-quote-ref">
              <span>{L("本轮人类新指令：", "New human instruction: ")}</span>
              <span>{isEnglish ? `"${submittingFollowup}"` : `「${submittingFollowup}」`}</span>
            </div>
          ) : null}
          {liveRuns.length ? (
            <ul className="delib-grok-feed">
              {liveRuns.map((run) => (
                <li key={run.turn_id}>
                  <Badge variant={run.status === "running" ? "live" : "ok"}>
                    {roleLabel(run.role)}
                  </Badge>
                  <Badge variant="muted">{phaseLabel(run.phase)}</Badge>
                  <span>
                    {run.summary ||
                      (run.status === "running"
                        ? L("正在思考并生成结构化观点…", "Analyzing and drafting structured output…")
                        : L("已完成本阶段输出", "Completed this phase"))}
                  </span>
                  {(run.input_tokens || 0) + (run.output_tokens || 0) > 0 ? (
                    <span className="delib-mono">
                      {fmtTokens((run.input_tokens || 0) + (run.output_tokens || 0))}
                    </span>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : (
            <p className="card-note">
              {L(
                "正在连接总控队长拆解任务，约几秒后开始逐条播报…",
                "Connecting to Captain to split tasks; live updates will stream shortly…",
              )}
            </p>
          )}
          {round ? (
            <div className="delib-row-between">
              <p className="card-note">
                {isStreamingLiveRound
                  ? L(
                      "下方正在实时呈现本轮已完成的队长拆解、专长报告与同伴辩论卡片，可边跑边点开查看；全部完成后自动切到拍板卡。",
                      "Completed plan, specialist reports, and peer debate cards for this round are streaming live below.",
                    )
                  : L(
                      `下方暂保留上一轮（第 ${currentRoundIndex + 1} 轮）记录供对照；本轮全部完成后会自动切换展示最新拍板与结论。`,
                      `Round ${currentRoundIndex + 1} remains visible below for reference and will auto-switch once this round finishes.`,
                    )}
              </p>
              {isStreamingLiveRound ? (
                <div className="delib-row">
                  {(round.reports || []).length > 0 ? (
                    <button
                      type="button"
                      className="lane-chip delib-chip-sm"
                      onClick={() => {
                        manualTabInRunRef.current = true;
                        setTab("reports");
                      }}
                    >
                      {L(
                        `实时看专长报告 (${(round.reports || []).length})`,
                        `Live Reports (${(round.reports || []).length})`,
                      )}
                    </button>
                  ) : null}
                  {(round.debate_messages || []).length > 0 ? (
                    <button
                      type="button"
                      className="lane-chip delib-chip-sm"
                      onClick={() => {
                        manualTabInRunRef.current = true;
                        setTab("debate");
                      }}
                    >
                      {L(
                        `实时看辩论室 (${(round.debate_messages || []).length})`,
                        `Live Debate (${(round.debate_messages || []).length})`,
                      )}
                    </button>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}

      {round ? (
        <>
          {/* Clean View Switcher (chronological left-to-right: 1. Plan & Reports -> 2. Debate -> 3. Rulings & Synthesis) */}
          <div className="delib-row-between delib-grok-tabs">
            <div
              className="delib-row"
              role="tablist"
              aria-label={L("四角色多体讨论视图切换", "Four-agent deliberation views")}
            >
              <button
                type="button"
                role="tab"
                className="lane-chip"
                aria-selected={tab === "reports"}
                aria-pressed={tab === "reports" ? "true" : "false"}
                onClick={() => {
                  manualTabInRunRef.current = true;
                  setTab("reports");
                }}
              >
                <Compass size={14} aria-hidden="true" />
                <span>
                  {L(
                    `① 队长拆解与专长报告 (${(round.reports || []).length})`,
                    `1. Plan & Specialist Reports (${(round.reports || []).length})`,
                  )}
                </span>
              </button>
              <button
                type="button"
                role="tab"
                className="lane-chip"
                aria-selected={tab === "debate"}
                aria-pressed={tab === "debate" ? "true" : "false"}
                onClick={() => {
                  manualTabInRunRef.current = true;
                  setTab("debate");
                }}
              >
                <MessageSquare size={14} aria-hidden="true" />
                <span>
                  {L(
                    `② 同伴互审辩论室 (${debateMessages.length})`,
                    `2. Peer Debate Room (${debateMessages.length})`,
                  )}
                </span>
              </button>
              <button
                type="button"
                role="tab"
                className="lane-chip"
                aria-selected={tab === "synthesis"}
                aria-pressed={tab === "synthesis" ? "true" : "false"}
                onClick={() => {
                  manualTabInRunRef.current = true;
                  setTab("synthesis");
                }}
              >
                <Gavel size={14} aria-hidden="true" />
                <span>
                  {hasRoundUnresolved
                    ? L(
                        `③ 待你拍板与结论 (${unresolvedForks.length})`,
                        `3. Rulings & Synthesis (${unresolvedForks.length})`,
                      )
                    : L("③ 拍板与综合结论", "3. Rulings & Synthesis")}
                </span>
              </button>
            </div>
            {!isViewingLatestRound && rounds.length > 1 ? (
              <div className="delib-row">
                <span className="card-note">
                  {L(
                    `正在查看第 ${currentRoundIndex + 1} 轮历史记录（只读）`,
                    `Viewing Round ${currentRoundIndex + 1} history (read-only)`,
                  )}
                </span>
                <button
                  type="button"
                  className="lane-chip delib-chip-sm"
                  onClick={() => setSelectedRoundIdx(null)}
                >
                  {L(
                    `切回最新第 ${rounds.length} 轮操作`,
                    `Switch to latest Round ${rounds.length}`,
                  )}
                </button>
              </div>
            ) : null}
          </div>

          {/* Tab 1: Human Decision Bench + Captain Synthesis */}
          {tab === "synthesis" ? (
            <div className="delib-col">
              {/* SECTION A: Interactive Human Decision Bench (TOP PRIORITY) */}
              {pendingDecisions.length ? (
                <div ref={rulingZoneRef} className="delib-grok-ruling-zone">
                  <div className="delib-row-between">
                    <div className="delib-row">
                      <UserCheck size={17} aria-hidden="true" />
                      <strong className="delib-grok-subhead">
                        {hasRoundUnresolved
                          ? L(
                              `轮到你拍板：${unresolvedForks.length} 项产品取舍（AI 不替你做主）`,
                              `Your turn to decide: ${unresolvedForks.length} product trade-off(s)`,
                            )
                          : L(
                              `你的 ${decidedForks.length} 项拍板已写入 GoalSpec v${round.spec_version}`,
                              `Your ${decidedForks.length} ruling(s) are saved in GoalSpec v${round.spec_version}`,
                            )}
                      </strong>
                    </div>
                    <Badge variant={hasRoundUnresolved ? "warn" : "ok"}>
                      {hasRoundUnresolved
                        ? L("需人类裁决后方可批准", "Human ruling required before approval")
                        : L("✓ 人类裁决已完成", "✓ Human rulings complete")}
                    </Badge>
                  </div>
                  {hasRoundUnresolved ? (
                    <p className="card-note">
                      {L(
                        "四个 Agent 已把利弊吵透；点选你认同的方案（或填写自定义方案）后提交，队长将按你的裁决单轮快速更新 GoalSpec。",
                        "The 4 agents have debated the trade-offs. Pick your preferred option (or type a custom ruling) and submit to update GoalSpec in one fast Captain turn.",
                      )}
                    </p>
                  ) : null}

                  <div className="delib-col">
                    {pendingDecisions.map((fork) => {
                      const isDecided = Boolean((fork.chosen_answer || "").trim());
                      const isEditing = editingDecisionId === fork.decision_id;
                      const showPicker = (!isDecided || isEditing) && interactiveEditable;
                      const draft = getDraftFor(fork);
                      return (
                        <article
                          key={fork.decision_id}
                          className="delib-card delib-grok-fork-card"
                          data-decided={isDecided && !isEditing ? "true" : "false"}
                        >
                          <div className="delib-row-between">
                            <div className="delib-row">
                              <Badge variant={isDecided && !isEditing ? "ok" : "warn"}>
                                {fork.decision_id}
                              </Badge>
                              <strong className="delib-grok-subhead">{fork.topic}</strong>
                            </div>
                            <div className="delib-row">
                              {(fork.parties || []).map((p) => (
                                <Badge key={p} variant="muted">
                                  {roleLabel(p)}
                                </Badge>
                              ))}
                              {isDecided && !isEditing && interactiveEditable ? (
                                <button
                                  type="button"
                                  className="lane-chip delib-chip-sm"
                                  disabled={busy}
                                  onClick={() => setEditingDecisionId(fork.decision_id)}
                                >
                                  {L("修改拍板", "Edit ruling")}
                                </button>
                              ) : null}
                            </div>
                          </div>

                          {fork.why_human_must_decide ? (
                            <p className="card-note">{fork.why_human_must_decide}</p>
                          ) : null}

                          {isDecided && !isEditing ? (
                            <div className="delib-grok-decided-pill">
                              <CheckCircle2 size={15} aria-hidden="true" />
                              <span>
                                <strong>{L("你的拍板：", "Your ruling: ")}</strong>
                                {fork.chosen_answer}
                              </span>
                            </div>
                          ) : null}

                          {showPicker ? (
                            <div className="delib-col">
                              <div className="delib-grok-opt-grid">
                                {(fork.options || []).map((opt) => {
                                  const selected =
                                    draft.optionId === opt.option_id ||
                                    (!draft.optionId && draft.answer.trim() === opt.label);
                                  return (
                                    <button
                                      key={opt.option_id}
                                      type="button"
                                      className="delib-grok-opt-btn"
                                      data-selected={selected ? "true" : "false"}
                                      disabled={busy}
                                      onClick={() =>
                                        setForkChoice(fork.decision_id, opt.option_id, opt.label)
                                      }
                                    >
                                      <div className="delib-row-between">
                                        <span className="delib-grok-opt-label">{opt.label}</span>
                                        <div className="delib-row">
                                          {opt.recommended ? (
                                            <Badge variant="live">
                                              {L("队长推荐", "Recommended")}
                                            </Badge>
                                          ) : null}
                                          {(opt.supported_by || []).map((sup) => (
                                            <Badge key={sup} variant="muted">
                                              {L(
                                                `${roleLabel(sup)} 支持`,
                                                `Backed by ${roleLabel(sup)}`,
                                              )}
                                            </Badge>
                                          ))}
                                        </div>
                                      </div>
                                      {opt.summary ? (
                                        <span className="delib-grok-opt-summary">{opt.summary}</span>
                                      ) : null}
                                    </button>
                                  );
                                })}
                              </div>
                              <div className="delib-row">
                                <input
                                  type="text"
                                  className="field delib-grow"
                                  aria-label={L(
                                    `自定义拍板：${fork.topic}`,
                                    `Custom ruling: ${fork.topic}`,
                                  )}
                                  disabled={busy}
                                  value={draft.answer}
                                  placeholder={L(
                                    "点选上方方案，或直接输入你的自定义拍板…",
                                    "Pick an option above or type your custom decision…",
                                  )}
                                  onChange={(e) =>
                                    setForkChoice(fork.decision_id, null, e.target.value)
                                  }
                                />
                                {isEditing ? (
                                  <>
                                    <Button
                                      variant="default"
                                      disabled={busy || !draft.answer.trim()}
                                      onClick={() => submitHumanRulings([fork])}
                                    >
                                      {L("保存改判", "Save ruling")}
                                    </Button>
                                    <Button
                                      variant="outline"
                                      disabled={busy}
                                      onClick={() => setEditingDecisionId(null)}
                                    >
                                      {L("取消", "Cancel")}
                                    </Button>
                                  </>
                                ) : null}
                              </div>
                            </div>
                          ) : null}
                        </article>
                      );
                    })}
                  </div>

                  {unansweredForks.length > 0 && interactiveEditable ? (
                    <div className="delib-row-between delib-grok-ruling-footer">
                      <span className="card-note">
                        {L(
                          `已就绪 ${readyDraftCount} / ${unansweredForks.length} 项（默认预选队长推荐，可自由切换或改写）`,
                          `${readyDraftCount} / ${unansweredForks.length} ready (Captain's recommendation pre-selected; freely switch or edit)`,
                        )}
                      </span>
                      <Button
                        variant="default"
                        disabled={busy || readyDraftCount === 0}
                        onClick={() => submitHumanRulings(unansweredForks)}
                      >
                        <Gavel size={15} aria-hidden="true" />
                        <span>
                          {busy
                            ? L("正在按你的拍板更新 GoalSpec…", "Updating GoalSpec with your rulings…")
                            : L(
                                `提交我的拍板（${readyDraftCount}/${unansweredForks.length}），更新 GoalSpec`,
                                `Submit My Rulings (${readyDraftCount}/${unansweredForks.length})`,
                              )}
                        </span>
                      </Button>
                    </div>
                  ) : null}
                </div>
              ) : null}

              {round.user_followup ? (
                <div className="delib-card delib-grok-followup-banner">
                  <strong className="delib-grok-subhead">
                    {L("本轮人工追问指令", "Human follow-up instruction")}
                  </strong>
                  <p className="delib-grok-prose">{round.user_followup}</p>
                </div>
              ) : null}

              {/* SECTION B: Captain Unified Synthesis */}
              <div ref={synthesisCardRef} className="delib-card delib-attributed delib-role-product">
                <div className="delib-row-between">
                  <strong className="delib-grok-subhead">
                    <Scale size={15} aria-hidden="true" />{" "}
                    {L(
                      `总控队长综合结论（GoalSpec v${round.spec_version}）`,
                      `Captain Synthesis (GoalSpec v${round.spec_version})`,
                    )}
                  </strong>
                  {spec ? (
                    <span className="delib-mono">
                      {L(
                        `${(spec.requirements || []).length} 条需求 · ${(spec.constraints || []).length} 条约束 · ${(spec.out_of_scope || []).length} 项范围外`,
                        `${(spec.requirements || []).length} reqs · ${(spec.constraints || []).length} constraints · ${(spec.out_of_scope || []).length} out-of-scope`,
                      )}
                    </span>
                  ) : null}
                </div>
                <p className="delib-grok-prose">{round.executive_summary}</p>
                {(round.adopted_insights || []).length ? (
                  <div className="delib-col-xs">
                    <span className="delib-grok-kicker">
                      {L("三专长关键采纳", "Key Specialist Takeaways Adopted")}
                    </span>
                    <ul className="delib-grok-list">
                      {(round.adopted_insights || []).map((item, idx) => (
                        <li key={idx}>{item}</li>
                      ))}
                    </ul>
                  </div>
                ) : null}
              </div>

              {/* SECTION C: AI Auto-Converged Invariants with 1-Click Human Veto */}
              {(round.resolved_conflicts || []).length ? (
                <div className="delib-col">
                  <span className="delib-grok-kicker">
                    {L(
                      `已确认的通用业务规则（${(round.resolved_conflicts || []).length} 项 · 如不认同可随时一键改判）`,
                      `Confirmed Baseline Business Rules (${(round.resolved_conflicts || []).length} · 1-click override anytime)`,
                    )}
                  </span>
                  <div className="delib-grid">
                    {(round.resolved_conflicts || []).map((cf) => {
                      const isOverriding = overrideTargetId === cf.conflict_id;
                      return (
                        <article key={cf.conflict_id} className="delib-card">
                          <div className="delib-row-between">
                            <div className="delib-row">
                              <strong className="delib-grok-subhead">{cf.topic}</strong>
                              {cf.overridden_by_human ? (
                                <Badge variant="ok">
                                  {L("✓ 人工改判", "✓ Human Overridden")}
                                </Badge>
                              ) : null}
                            </div>
                            <div className="delib-row">
                              {(cf.parties || []).map((p) => (
                                <Badge key={p} variant="muted">
                                  {roleLabel(p)}
                                </Badge>
                              ))}
                              {interactiveEditable && !isOverriding ? (
                                <button
                                  type="button"
                                  className="lane-chip delib-chip-sm"
                                  disabled={busy}
                                  onClick={() => {
                                    setOverrideTargetId(cf.conflict_id);
                                    setOverrideText("");
                                  }}
                                >
                                  <RotateCcw size={12} aria-hidden="true" />
                                  <span>{L("改判", "Override")}</span>
                                </button>
                              ) : null}
                            </div>
                          </div>
                          <p className="delib-grok-prose">
                            <strong>{L("裁决：", "Resolution: ")}</strong>
                            {cf.resolution}
                          </p>
                          {cf.rationale ? (
                            <p className="card-note">
                              {L("依据：", "Rationale: ")}
                              {cf.rationale}
                            </p>
                          ) : null}
                          {isOverriding ? (
                            <div className="delib-row">
                              <input
                                type="text"
                                className="field delib-grow"
                                aria-label={L(
                                  `改判意见：${cf.topic}`,
                                  `Override ruling: ${cf.topic}`,
                                )}
                                disabled={busy}
                                value={overrideText}
                                placeholder={L(
                                  `输入对「${cf.topic}」的修改意见（将自动融入原条款）…`,
                                  `Enter your adjustment for "${cf.topic}" (merged into existing clauses)…`,
                                )}
                                onChange={(e) => setOverrideText(e.target.value)}
                              />
                              <Button
                                variant="default"
                                disabled={busy || !overrideText.trim()}
                                onClick={() => submitConflictOverride(cf)}
                              >
                                {L("确认改判", "Apply Override")}
                              </Button>
                              <Button
                                variant="outline"
                                disabled={busy}
                                onClick={() => {
                                  setOverrideTargetId(null);
                                  setOverrideText("");
                                }}
                              >
                                {L("取消", "Cancel")}
                              </Button>
                            </div>
                          ) : null}
                        </article>
                      );
                    })}
                  </div>
                </div>
              ) : null}
            </div>
          ) : null}

          {/* Tab 2: Peer-Review Debate Room (Crystal-Clear Who -> Whom Attribution) */}
          {tab === "debate" ? (
            <div ref={debateRoomRef} className="delib-col">
              <div className="delib-row-between">
                <div className="delib-row">
                  {(["all", "researcher", "logician", "contrarian"] as const).map((key) => (
                    <button
                      key={key}
                      type="button"
                      className="lane-chip delib-chip-sm"
                      aria-pressed={debateFilter === key ? "true" : "false"}
                      onClick={() => setDebateFilter(key)}
                    >
                      {key === "all"
                        ? L(`全部交锋 (${debateMessages.length})`, `All Exchanges (${debateMessages.length})`)
                        : roleLabel(key)}
                    </button>
                  ))}
                </div>
                <span className="card-note">
                  {L(
                    "格式说明：发言方 ──▶ 被回应方（查看谁在质疑/细化谁的报告）",
                    "Format: Speaker -> Target (see who challenges or refines whom)",
                  )}
                </span>
              </div>
              {filteredDebate.length ? (
                <div className="delib-col">
                  {filteredDebate.map((msg) => {
                    const fromRole = msg.from_role as AgentRole;
                    const fromMeta = ROLE_META[fromRole];
                    const toRole = msg.to_role === "all" ? null : (msg.to_role as SpecialistRole);
                    const toLabel = toRole ? roleLabel(toRole) : L("全体专长", "All Specialists");
                    const matchedTargetPoint = toRole
                      ? findMatchedTargetPoint(msg, reportByRole[toRole])
                      : null;
                    const stanceEntry = STANCE_META[msg.stance];
                    const stanceLabel = stanceEntry
                      ? isEnglish
                        ? stanceEntry.enLabel
                        : stanceEntry.label
                      : msg.stance;
                    const stanceVerb = stanceEntry
                      ? isEnglish
                        ? stanceEntry.enActionVerb
                        : stanceEntry.actionVerb
                      : L("回应对方观点", "responds to");
                    const claimTag = stanceEntry
                      ? isEnglish
                        ? stanceEntry.enClaimTag
                        : stanceEntry.claimTag
                      : L("核心观点", "Point");
                    const stanceVariant = stanceEntry?.variant || ("muted" as const);
                    return (
                      <article
                        key={msg.message_id}
                        className={`delib-card delib-attributed ${fromMeta?.borderCls || ""}`}
                      >
                        {/* Crystal-Clear Directional Debate Header */}
                        <div className="delib-row-between">
                          <div className="delib-grok-debate-route">
                            <span className="delib-grok-actor-pill">
                              <RoleIcon role={fromRole} />
                              <span>{roleLabel(msg.from_role)} Agent</span>
                            </span>
                            <span className="delib-grok-route-arrow">
                              <ArrowRight size={14} aria-hidden="true" />
                              <span>{stanceVerb}</span>
                              <ArrowRight size={14} aria-hidden="true" />
                            </span>
                            <span className="delib-grok-target-pill">
                              {toRole ? <RoleIcon role={toRole} /> : null}
                              <span>
                                {toLabel}
                                {toRole ? " Agent" : ""}
                              </span>
                            </span>
                            <Badge variant={stanceVariant}>{stanceLabel}</Badge>
                          </div>
                          {interactiveEditable ? (
                            <button
                              type="button"
                              className="lane-chip delib-chip-sm"
                              disabled={busy}
                              onClick={() => jumpIntoDebate(msg)}
                            >
                              {L("人类介入此辩论", "Interject as Human")}
                            </button>
                          ) : null}
                        </div>

                        {/* Context Quote: The specific peer finding/point being responded to */}
                        {matchedTargetPoint ? (
                          <div className="delib-grok-quote-ref">
                            <strong>{L("回应具体观点：", "On specific point: ")}</strong>
                            <span>
                              {L(
                                `${toLabel} 提到的「${matchedTargetPoint}」`,
                                `${toLabel}'s point: "${matchedTargetPoint}"`,
                              )}
                            </span>
                          </div>
                        ) : null}

                        <div className="delib-row">
                          <Badge variant={stanceVariant}>{claimTag}</Badge>
                          <strong className="delib-grok-claim">{msg.claim}</strong>
                        </div>
                        <p className="delib-grok-prose">
                          <strong>{L("原因：", "Why: ")}</strong>
                          {msg.reasoning}
                        </p>
                        {msg.suggested_resolution ? (
                          <div className="delib-grok-resolution">
                            <strong>
                              {L(
                                `怎么解决（${roleLabel(msg.from_role)} 建议）：`,
                                `Proposed fix (by ${roleLabel(msg.from_role)}): `,
                              )}
                            </strong>
                            <span>{msg.suggested_resolution}</span>
                          </div>
                        ) : null}
                      </article>
                    );
                  })}
                </div>
              ) : (
                <p className="card-note">
                  {L("该筛选条件下暂无互审消息。", "No peer debate messages for this filter.")}
                </p>
              )}
            </div>
          ) : null}

          {/* Tab 1: Captain Decomposition + Paginated Single-Specialist Report */}
          {tab === "reports" ? (
            <div className="delib-col">
              <div ref={captainPlanRef} className="delib-card">
                <strong className="delib-grok-subhead">
                  {L("第 1 步 · 总控队长问题拆解", "Step 1 · Captain Problem Decomposition")}
                </strong>
                <p className="delib-grok-prose">{round.plan.problem_framing}</p>
                {(round.plan.key_tensions || []).length ? (
                  <div className="delib-row">
                    {(round.plan.key_tensions || []).map((tension, idx) => (
                      <Badge key={idx} variant="warn">
                        {L(`关键张力：${tension}`, `Key tension: ${tension}`)}
                      </Badge>
                    ))}
                  </div>
                ) : null}
              </div>

              <div ref={specialistReportsRef} className="delib-row">
                {(["researcher", "logician", "contrarian"] as SpecialistRole[]).map((role) => (
                  <button
                    key={role}
                    type="button"
                    className="lane-chip"
                    aria-pressed={activeReportRole === role ? "true" : "false"}
                    onClick={() => setActiveReportRole(role)}
                  >
                    <RoleIcon role={role} />
                    <span>{roleLabel(role)}</span>
                  </button>
                ))}
              </div>

              {activeReport ? (
                <article
                  className={`delib-card delib-attributed ${ROLE_META[activeReportRole].borderCls}`}
                >
                  <strong className="delib-grok-subhead">
                    {roleLabel(activeReportRole)} · {activeReport.headline}
                  </strong>
                  {(activeReport.findings || []).length ? (
                    <div className="delib-col">
                      {(activeReport.findings || []).map((f) => (
                        <div key={f.finding_id} className="delib-grok-finding">
                          <strong>{f.title}</strong>
                          <p className="delib-grok-prose">{f.detail}</p>
                          {(f.evidence_refs || []).length ? (
                            <span className="delib-mono">
                              {L("证据：", "Evidence: ")}
                              {(f.evidence_refs || []).join(" · ")}
                            </span>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  ) : null}
                  {(activeReport.proposed_requirements || []).length ? (
                    <div className="delib-col-xs">
                      <span className="delib-grok-kicker">
                        {L("核心需求建议", "Proposed Requirements")}
                      </span>
                      <ul className="delib-grok-list">
                        {(activeReport.proposed_requirements || []).map((req, idx) => (
                          <li key={idx}>{req}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                  {(activeReport.blind_spots_flagged || []).length ? (
                    <div className="delib-col-xs">
                      <span className="delib-grok-kicker">
                        {L("提醒注意的盲区与风险", "Blind Spots & Risks Flagged")}
                      </span>
                      <ul className="delib-grok-list">
                        {(activeReport.blind_spots_flagged || []).map((bs, idx) => (
                          <li key={idx}>{bs}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </article>
              ) : (
                <p className="card-note">
                  {L(
                    "该专长角色本轮暂无独立报告。",
                    "No specialist report recorded for this role in this round.",
                  )}
                </p>
              )}
            </div>
          ) : null}

          {/* Bottom Open-Ended Follow-Up Bar + Mirrored Next-Step CTA */}
          {!specApproved && !hasStage2 ? (
            <div className="delib-grok-followup-bar">
              <textarea
                ref={followupRef}
                className="field delib-grow"
                aria-label={L(
                  "发起新一轮四角色讨论追问",
                  "Start a new 4-agent follow-up round",
                )}
                rows={Math.min(6, Math.max(2, followup.split("\n").length + 1))}
                value={followup}
                disabled={busy || isRunning}
                placeholder={L(
                  "想提出全新想法、追问新场景或介入上方某条辩论？输入后发起新一轮 4-Agent 深度重议…",
                  "Want to add a new idea, ask about an edge case, or interject in a debate? Enter here to trigger a new 4-agent round…",
                )}
                onChange={(e) => setFollowup(e.target.value)}
              />
              <Button
                variant="outline"
                disabled={busy || isRunning || !followup.trim()}
                onClick={() => {
                  const text = followup.trim();
                  if (!text) return;
                  setSubmittingFollowup(text);
                  setTab("synthesis");
                  setTimeout(() => {
                    liveBoxRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
                  }, 50);
                  void runAction(async () => {
                    try {
                      const ok = await workbench.askAndRepair("align_deliberation", null, text);
                      if (ok) {
                        setFollowup("");
                        setSelectedRoundIdx(null);
                        setTab("synthesis");
                      }
                    } finally {
                      setSubmittingFollowup(null);
                    }
                  });
                }}
              >
                {submittingFollowup ? (
                  <Loader2 size={14} aria-hidden="true" />
                ) : (
                  <Send size={14} aria-hidden="true" />
                )}
                <span>
                  {submittingFollowup
                    ? L(
                        `第 ${rounds.length + 1} 轮讨论进行中…`,
                        `Round ${rounds.length + 1} in progress…`,
                      )
                    : L("发起新一轮 4-Agent 重议", "Start New 4-Agent Round")}
                </span>
              </Button>
              {canApprove ? (
                <Button
                  variant="default"
                  disabled={busy}
                  onClick={() => void runAction(() => workbench.approve("approve_spec"))}
                >
                  <CheckCircle2 size={15} aria-hidden="true" />
                  <span>{L("批准 GoalSpec 进入 Stage 2", "Approve GoalSpec for Stage 2")}</span>
                </Button>
              ) : null}
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

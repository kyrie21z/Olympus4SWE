/*
 * Pure presentation, status-unification, and chapter-placement helpers for the
 * Zeus Verification Trust Flow. Server-side aggregation (`latest_by_run`,
 * `criterion_summary`, `delegation_id`) lives in `src/olympus/web/verification_api.py`.
 */
import type { DynamicPlanProgress, HermesWorkerView, RunProjection, RunSummary } from "../api/types";
import type {
  EscalationView,
  VerificationArtifactItem,
  VerificationCriterionSummary,
  VerificationFindingSummary,
  VerificationReceiptItemSummary,
  VerificationReceiptView,
  ZeusDelegationView,
  ZeusStreamSnapshot,
  ZeusThreadDetailResponse,
} from "../api/zeusClient";

export type TrustTranslateFn = (key: string, params?: Record<string, string | number>) => string;
const defaultTranslate: TrustTranslateFn = (key, params) =>
  params
    ? key.replace(/\{(\w+)\}/g, (_, k: string) => (params[k] === undefined ? `{${k}}` : String(params[k])))
    : key;

export type VerdictTrafficLight = "pass" | "pass_with_advisories" | "partial" | "fail" | "unverified_only";
export type VerdictSemanticTone = "success" | "warning" | "error";
export type HandoffPhaseKind = "handoff_preparing" | "executing" | "verifying" | "repairing" | "completed" | "failed";

export interface VerdictPresentation {
  kind: VerdictTrafficLight;
  tone: VerdictSemanticTone;
  badgeText: string;
  headline: string;
  isGreenAllowed: boolean;
}

export interface ReceiptMetricSummary {
  acceptancePassed: number;
  acceptanceTotal: number;
  acceptanceFailed: number;
  acceptanceUnverified: number;
  holdoutPassed: number;
  holdoutTotal: number;
  holdoutFailed: number;
  blockingCount: number;
  advisoryCount: number;
  unverifiedCount: number;
  roundIndex: number;
  maxRounds: number;
  itemCount: number;
  screenshotCount: number;
  logArtifactCount: number;
}

export interface FirstScreenFindingHighlight {
  id: string;
  kind: "blocking" | "unverified" | "advisory";
  title: string;
  reason: string;
  externalDepName?: string | null;
}

export interface VerificationItemGroup {
  source: VerificationReceiptItemSummary["source"];
  label: string;
  items: VerificationReceiptItemSummary[];
  passedCount: number;
  failedCount: number;
  unverifiedCount: number;
}

export interface PartitionedArtifacts {
  screenshots: VerificationArtifactItem[];
  textArtifacts: VerificationArtifactItem[];
}

export interface HandoffWorkerRow {
  workerId: string;
  title: string;
  role: string;
  status: string;
  statusLabel: string;
  tone: "live" | "ok" | "warn" | "bad" | "muted";
  currentTask: string;
  elapsedLabel: string | null;
  stepCount: number;
}

export interface HandoffExecutionViewModel {
  isHermesFlow: boolean;
  isSpecHandoff: boolean;
  phase: HandoffPhaseKind;
  phaseBadge: string;
  headline: string;
  subcopy: string;
  activeStepIndex: 0 | 1 | 2;
  roundIndex: number;
  maxRounds: number;
  totalWorkers: number;
  runningWorkers: number;
  completedWorkers: number;
  failedWorkers: number;
  cancelledWorkers: number;
  queuedWorkers: number;
  hiddenHistoricalWorkerCount: number;
  workers: HandoffWorkerRow[];
  planProgress: DynamicPlanProgress | null;
  planProgressSummary: string | null;
}

export function formatDualLayerPlanProgress(
  progress: DynamicPlanProgress | null | undefined,
  t: TrustTranslateFn = defaultTranslate,
): string | null {
  if (!progress) return null;
  const completed = Math.max(0, progress.completed_facts ?? 0);
  const running = Math.max(0, progress.running_facts ?? 0);
  const remaining = Math.max(0, progress.planned_remaining ?? 0);
  if (completed === 0 && running === 0 && remaining === 0) return null;
  const parts = [
    t("已完成 {count}", { count: completed }),
    t("进行中 {count}", { count: running }),
  ];
  if (remaining > 0) {
    const suffix = progress.includes_verify_fence ? t("（含独立验货）") : "";
    parts.push(`${t("计划剩余 {count}", { count: remaining })}${suffix}`);
  } else {
    parts.push(t("计划已收敛"));
  }
  return parts.join(" · ");
}

export interface ScopedHermesWorkersResult {
  workers: HermesWorkerView[];
  hiddenHistoricalCount: number;
}

export type DelegationRunMatchInput = Pick<
  ZeusDelegationView,
  "hermes_thread_id" | "project_slug" | "status" | "created_at" | "dispatched_run_ids"
>;

export type HandoffDetailTarget =
  | { kind: "run"; runId: string }
  | { kind: "runs"; projectSlug: string };

export interface ChapterTrustFlowInput {
  thread?: {
    thread_id?: string | null;
    created_at?: string | null;
  } | null;
  session_id?: string | null;
  zeus_session_id?: string | null;
  delegations?: readonly ZeusDelegationView[];
  escalations?: readonly EscalationView[];
  messages?: readonly { role?: string; created_at?: string; project_slug?: string | null }[];
}

export interface ChapterReceiptOwnershipOptions {
  currentSessionId?: string | null;
  matchedRunIdsByDelegation?: Readonly<Record<string, readonly string[]>>;
}

export interface ChapterReceiptOwnershipPlan {
  receiptByDelegationId: Map<string, VerificationReceiptView>;
  receiptByEscalationId: Map<string, VerificationReceiptView>;
  deliveryReceiptsByChapterIdx: Map<number, VerificationReceiptView[]>;
  unattachedReceiptsByChapterIdx: Map<number, VerificationReceiptView[]>;
  assignedReceiptIds: Set<string>;
}

const MAX_REPAIR_ROUNDS_FALLBACK = 2;
const WORKER_CLOCK_SKEW_MS = 5_000;
const SOURCE_ORDER: readonly VerificationReceiptItemSummary["source"][] = [
  "acceptance_spec",
  "holdout",
  "exploratory",
];
const ACTIVE_DELEGATION_STATUSES = new Set(["running", "dispatched", "queued", "pending"]);
const TERMINAL_DELEGATION_STATUSES = new Set(["completed", "failed", "cancelled"]);
const ACTIVE_PROJECTION_STATUSES = new Set([
  "queued", "aligning", "designing", "planning", "running", "executing", "verifying", "repairing",
]);
const ACTIVE_WORKER_STATUSES = new Set(["running", "queued", "pending", "spawning"]);
const ACTIVE_POST_DAG_STATUSES = new Set(["running", "verifying", "repairing"]);
const ACTIVE_NODE_STATUSES = new Set(["running", "active", "in_progress"]);
const TERMINAL_RUN_STATUSES = new Set(["completed", "failed", "cancelled"]);
const ORCH_TITLE_RE = /^Hermes orchestration \(([^)]+)\)$/i;
const ORCH_FALLBACK_RE = /\((hermes-[^)]+)\)/i;

const WORKER_STYLE: Record<string, { tone: HandoffWorkerRow["tone"]; label: string }> = {
  running: { tone: "live", label: "执行中" },
  completed: { tone: "ok", label: "已完成" },
  failed: { tone: "bad", label: "失败" },
  timed_out: { tone: "bad", label: "超时" },
  cancelled: { tone: "warn", label: "已取消" },
  queued: { tone: "warn", label: "排队中" },
};

const VERDICT_META: Record<
  VerdictTrafficLight,
  { tone: VerdictSemanticTone; badge: string; headline: string; green: boolean }
> = {
  fail: { tone: "error", badge: "红灯未通过", headline: "发现红牌阻塞问题，暂不可直接交付", green: false },
  unverified_only: { tone: "error", badge: "未完成验证 · 需人工介入", headline: "缺少外部依赖或未执行真机核验，严禁视作通过", green: false },
  partial: { tone: "warning", badge: "部分已验证 · 需复核", headline: "部分验收项尚未完成真跑验证，请结合证据复核", green: false },
  pass_with_advisories: { tone: "warning", badge: "黄灯 · 带建议通过", headline: "核心验收已实跑通过，附带可跟进建议", green: false },
  pass: { tone: "success", badge: "绿灯通过", headline: "独立验货已实跑通过，证据包完整", green: true },
};

const parseIsoMs = (raw: string | null | undefined): number | null => {
  const s = (raw ?? "").trim();
  if (!s) return null;
  const ms = Date.parse(s);
  return Number.isFinite(ms) ? ms : null;
};

const isTimestampAtOrAfter = (candIso: string | null | undefined, threshIso: string | null | undefined): boolean => {
  const cand = (candIso ?? "").trim();
  const thresh = (threshIso ?? "").trim();
  if (!cand || !thresh) return true;
  const cMs = parseIsoMs(cand);
  const tMs = parseIsoMs(thresh);
  return cMs !== null && tMs !== null ? cMs >= tMs : cand >= thresh;
};

const truncateReason = (raw: string, maxLen = 140): string => {
  const cleaned = raw.replace(/\s+/g, " ").trim();
  return cleaned.length <= maxLen ? cleaned : `${cleaned.slice(0, maxLen - 1).trimEnd()}…`;
};

const formatSecs = (seconds: number): string => {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return mins === 0 ? `${secs}s` : `${mins}m ${String(secs).padStart(2, "0")}s`;
};

const extractOrchThreadId = (title: string | null | undefined): string | null => {
  const raw = (title ?? "").trim();
  if (!raw) return null;
  return (ORCH_TITLE_RE.exec(raw) ?? ORCH_FALLBACK_RE.exec(raw))?.[1]?.trim() || null;
};

const isOrchProjection = (proj: RunProjection | null | undefined, idHint?: string | null): boolean =>
  Boolean(proj && (proj.workflow_name === "hermes_orchestrator" || (proj.run_id || idHint || "").trim().startsWith("orch-")));

const isProjectionActivelyExecuting = (proj: RunProjection | null | undefined, idHint?: string | null): boolean => {
  if (!proj) return false;
  if (ACTIVE_PROJECTION_STATUSES.has(resolveEffectiveRunStatus(proj)) && !isOrchProjection(proj, idHint)) return true;
  if ((proj.hermes_workers ?? []).some((w) => ACTIVE_WORKER_STATUSES.has((w.status ?? "").trim().toLowerCase()))) return true;
  if (ACTIVE_POST_DAG_STATUSES.has((proj.post_dag?.status ?? "").trim().toLowerCase())) return true;
  return (proj.stage_pipeline ?? []).some((s) => (s.status ?? "").trim().toLowerCase() === "active");
};

// ── 1. Three-Surface Status Unification ───────────────────────────────

export function resolveEffectiveRunStatus(projection: RunProjection | null | undefined): string {
  const raw = (projection?.status ?? "").trim().toLowerCase();
  if (!projection || raw !== "created") return raw;

  const activeStage = (projection.stage_pipeline ?? []).find((s) => (s.status ?? "").trim().toLowerCase() === "active");
  if (activeStage) {
    const id = (activeStage.id ?? "").trim().toLowerCase();
    return id === "align" ? "aligning" : id === "design" ? "designing" : id === "plan" ? "planning" : "running";
  }
  for (const [nodeId, nodeStatus] of Object.entries(projection.workflow?.node_statuses ?? {})) {
    if (!ACTIVE_NODE_STATUSES.has((nodeStatus ?? "").trim().toLowerCase())) continue;
    const nid = nodeId.trim().toLowerCase();
    if (nid === "intake" || nid === "align" || nid === "critic" || nid === "deliberate") return "aligning";
    if (nid === "design" || nid === "validate_design" || nid === "deliberate_design") return "designing";
    if (nid === "plan" || nid === "validate_plan") return "planning";
    return "running";
  }
  if ((projection.hermes_workers ?? []).some((w) => ACTIVE_WORKER_STATUSES.has((w.status ?? "").trim().toLowerCase()))) {
    return "running";
  }
  return ACTIVE_POST_DAG_STATUSES.has((projection.post_dag?.status ?? "").trim().toLowerCase()) ? "running" : raw;
}

export function computeUnifiedActiveCount(args: {
  snapshot?: ZeusStreamSnapshot | null;
  chaptersById?: Readonly<Record<string, ZeusThreadDetailResponse>>;
  projectionsByRunId?: Readonly<Record<string, RunProjection>>;
}): number {
  const { snapshot, chaptersById, projectionsByRunId } = args;
  const serverRunning = Math.max(0, snapshot?.running_delegation_count ?? 0);

  let liveActiveDelegations = 0;
  let settledTotal = 0;
  const settledBySlug = new Map<string, number>();
  const seen = new Set<string>();

  for (const detail of Object.values(chaptersById ?? {})) {
    for (const del of detail.delegations ?? []) {
      if (seen.has(del.delegation_id)) continue;
      seen.add(del.delegation_id);
      if (
        !ACTIVE_DELEGATION_STATUSES.has(del.status) &&
        del.status !== "awaiting_human" &&
        del.status !== "paused"
      ) {
        continue;
      }
      const projs = (del.dispatched_run_ids ?? [])
        .map((id) => projectionsByRunId?.[id])
        .filter((p): p is RunProjection => Boolean(p));
      const allTerminal =
        projs.length > 0 &&
        projs.every(
          (p) =>
            TERMINAL_RUN_STATUSES.has(resolveEffectiveRunStatus(p)) &&
            !isProjectionActivelyExecuting(p),
        );
      if (allTerminal) {
        settledTotal += 1;
        if (del.project_slug) {
          settledBySlug.set(
            del.project_slug,
            (settledBySlug.get(del.project_slug) ?? 0) + 1,
          );
        }
      } else {
        liveActiveDelegations += 1;
      }
    }
  }

  const reconciledServerRunning = Math.max(0, serverRunning - settledTotal);
  const projectActiveTotal = (snapshot?.projects ?? []).reduce((sum, p) => {
    const settledForProj = settledBySlug.get(p.slug) ?? 0;
    const reconciledDel = Math.max(0, (p.active_delegation_count ?? 0) - settledForProj);
    return sum + Math.max(0, reconciledDel, p.active_run_count ?? 0);
  }, 0);

  return Math.max(reconciledServerRunning, liveActiveDelegations, projectActiveTotal);
}

// ── 2. Receipt Verdict, Criteria, Metrics & Artifacts ─────────────────

export function resolveEscalationAction(escalation: EscalationView | null | undefined, actionHint?: string | null): string {
  const hint = (actionHint ?? "").trim();
  if (hint) return hint;
  const ruling = escalation?.ruling_payload as Record<string, unknown> | undefined;
  if (!ruling || typeof ruling !== "object") return "";
  for (const key of ["post_approve_action", "selected_option_id"] as const) {
    if (typeof ruling[key] === "string" && (ruling[key] as string).trim()) return (ruling[key] as string).trim();
  }
  return "";
}

export function resolveVerdictPresentation(
  receipt: VerificationReceiptView,
  t: TrustTranslateFn = defaultTranslate,
): VerdictPresentation {
  const blocking = Math.max(receipt.blocking_count ?? 0, receipt.blocking_findings?.length ?? 0);
  const advisory = Math.max(receipt.advisory_count ?? 0, receipt.advisory_findings?.length ?? 0);
  const unverified = Math.max(
    receipt.unverified_count ?? 0,
    receipt.acceptance_unverified ?? 0,
    (receipt.items ?? []).filter((i) => i.status === "unverified").length,
  );
  const kind: VerdictTrafficLight =
    receipt.verdict === "fail" || blocking > 0
      ? "fail"
      : receipt.verdict === "unverified_only"
        ? "unverified_only"
        : receipt.verdict === "partial"
          ? "partial"
          : advisory > 0 || unverified > 0
            ? "pass_with_advisories"
            : "pass";
  const m = VERDICT_META[kind];
  return { kind, tone: m.tone, badgeText: t(m.badge), headline: t(m.headline), isGreenAllowed: m.green };
}

export function extractReceiptCriteria(receipt: VerificationReceiptView): VerificationCriterionSummary[] {
  if (receipt.criterion_summary && receipt.criterion_summary.length > 0) return receipt.criterion_summary;
  const rank: Record<VerificationReceiptItemSummary["source"], number> = {
    acceptance_spec: 0,
    holdout: 1,
    exploratory: 2,
  };
  return [...(receipt.items ?? [])]
    .sort((a, b) => (rank[a.source] ?? 99) - (rank[b.source] ?? 99))
    .map((item) => ({
      id: item.item_id,
      title: item.title,
      status: item.status,
      evidence_count: item.evidence_url ? 1 : 0,
      source: item.source,
      observed: item.evidence_summary || item.unverified_reason || "",
      external_dep_name: item.external_dep_name ?? null,
    }));
}

export function partitionVerificationArtifacts(receipt: VerificationReceiptView): PartitionedArtifacts {
  const seen = new Set<string>();
  const screenshots: VerificationArtifactItem[] = [];
  const textArtifacts: VerificationArtifactItem[] = [];
  const explicitShots = new Set(receipt.screenshots ?? []);
  for (const art of [...(receipt.screenshots ?? []), ...(receipt.artifacts ?? [])]) {
    if (!art.relpath || seen.has(art.relpath)) continue;
    seen.add(art.relpath);
    (art.is_image || explicitShots.has(art) ? screenshots : textArtifacts).push(art);
  }
  return { screenshots, textArtifacts };
}

export function computeReceiptMetrics(receipt: VerificationReceiptView): ReceiptMetricSummary {
  const { screenshots, textArtifacts } = partitionVerificationArtifacts(receipt);
  return {
    acceptancePassed: receipt.acceptance_passed ?? 0,
    acceptanceTotal: receipt.acceptance_total ?? 0,
    acceptanceFailed: receipt.acceptance_failed ?? 0,
    acceptanceUnverified: receipt.acceptance_unverified ?? 0,
    holdoutPassed: receipt.holdout_passed ?? 0,
    holdoutTotal: receipt.holdout_total ?? 0,
    holdoutFailed: receipt.holdout_failed ?? 0,
    blockingCount: receipt.blocking_count ?? receipt.blocking_findings?.length ?? 0,
    advisoryCount: receipt.advisory_count ?? receipt.advisory_findings?.length ?? 0,
    unverifiedCount: receipt.unverified_count ?? receipt.acceptance_unverified ?? 0,
    roundIndex: receipt.round_index ?? 1,
    maxRounds: receipt.max_rounds ?? MAX_REPAIR_ROUNDS_FALLBACK,
    itemCount: receipt.criterion_summary?.length || receipt.items?.length || 0,
    screenshotCount: screenshots.length,
    logArtifactCount: textArtifacts.length,
  };
}

export function extractFirstScreenHighlights(
  receipt: VerificationReceiptView,
  t: TrustTranslateFn = defaultTranslate,
): FirstScreenFindingHighlight[] {
  const out: FirstScreenFindingHighlight[] = (receipt.blocking_findings ?? []).map((f) => ({
    id: `blocking:${f.finding_id}`,
    kind: "blocking",
    title: f.title,
    reason: truncateReason(f.description || f.remediation_hint || t("独立验货命中红牌阻塞项")),
  }));

  const seenDeps = new Set<string>();
  for (const item of receipt.items ?? []) {
    if (item.status !== "unverified") continue;
    const dep = item.external_dep_name?.trim() || null;
    if (dep) seenDeps.add(dep);
    out.push({
      id: `unverified:${item.item_id}`,
      kind: "unverified",
      title: item.title,
      externalDepName: dep,
      reason: truncateReason(
        item.unverified_reason ||
          (dep ? t("缺少外部依赖 {dep}，未执行真机验证", { dep }) : t("该验收项未完成实跑核验，需要人工介入确认")),
      ),
    });
  }
  for (const dep of receipt.unverified_dependencies ?? []) {
    const trimmed = dep.trim();
    if (!trimmed || seenDeps.has(trimmed)) continue;
    seenDeps.add(trimmed);
    out.push({
      id: `dep:${trimmed}`,
      kind: "unverified",
      title: t("缺少外部依赖：{dep}", { dep: trimmed }),
      externalDepName: trimmed,
      reason: t("未提供可实跑的外部依赖环境，独立验货无法放行，需人工介入。"),
    });
  }
  if (out.length === 0) {
    for (const adv of (receipt.advisory_findings ?? []).slice(0, 2)) {
      out.push({
        id: `advisory:${adv.finding_id}`,
        kind: "advisory",
        title: adv.title,
        reason: truncateReason(adv.description || adv.remediation_hint || ""),
      });
    }
  }
  return out;
}

export function formatEvidenceBundleButtonLabel(
  receipt: VerificationReceiptView,
  t: TrustTranslateFn = defaultTranslate,
): string {
  const m = computeReceiptMetrics(receipt);
  if (m.screenshotCount > 0) {
    return t("查看完整验货证据包（含 {items} 条验货项 · {shots} 张截图）", { items: m.itemCount, shots: m.screenshotCount });
  }
  if (m.logArtifactCount > 0) {
    return t("查看完整验货证据包（含 {items} 条验货项 · {logs} 份日志）", { items: m.itemCount, logs: m.logArtifactCount });
  }
  return t("查看完整验货证据包（含 {items} 条验货项）", { items: m.itemCount });
}

export function groupVerificationItemsBySource(
  items: readonly VerificationReceiptItemSummary[],
  t: TrustTranslateFn = defaultTranslate,
): VerificationItemGroup[] {
  const labels: Record<VerificationReceiptItemSummary["source"], string> = {
    acceptance_spec: t("需求验收项"),
    holdout: t("隐蔽保底项"),
    exploratory: t("探索性巡检"),
  };
  return SOURCE_ORDER.flatMap((source) => {
    const list = items.filter((i) => i.source === source);
    if (list.length === 0) return [];
    return [{
      source,
      label: labels[source],
      items: list,
      passedCount: list.filter((i) => i.status === "passed").length,
      failedCount: list.filter((i) => i.status === "failed").length,
      unverifiedCount: list.filter((i) => i.status === "unverified" || i.status === "skipped").length,
    }];
  });
}

export function formatArtifactBytes(sizeBytes: number): string {
  if (!Number.isFinite(sizeBytes) || sizeBytes < 0) return "0 B";
  if (sizeBytes < 1024) return `${sizeBytes} B`;
  if (sizeBytes < 1024 * 1024) return `${(sizeBytes / 1024).toFixed(1)} KB`;
  return `${(sizeBytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatDurationMs(durationMs: number | null | undefined): string {
  if (!durationMs || !Number.isFinite(durationMs) || durationMs <= 0) return "—";
  return durationMs < 1000 ? `${Math.round(durationMs)}ms` : formatSecs(Math.round(durationMs / 1000));
}

export function findMatchingArtifactByUrl(
  receipt: VerificationReceiptView,
  url: string | null | undefined,
): VerificationArtifactItem | null {
  if (!url) return null;
  const { screenshots, textArtifacts } = partitionVerificationArtifacts(receipt);
  return [...screenshots, ...textArtifacts].find((art) => art.url === url) ?? null;
}

export function collectAllFindings(receipt: VerificationReceiptView): VerificationFindingSummary[] {
  return [...(receipt.blocking_findings ?? []), ...(receipt.advisory_findings ?? [])];
}

// ── 3. Handoff Execution & Worker Scoping ─────────────────────────────

function summarizeWorkerRow(worker: HermesWorkerView, nowMs: number, t: TrustTranslateFn): HandoffWorkerRow {
  const status = (worker.status ?? "").trim().toLowerCase() || "queued";
  const style = WORKER_STYLE[status] ?? { tone: "muted" as const, label: "排队中" };
  const startMs = parseIsoMs(worker.started_at);
  const endMs = status === "running" ? nowMs : parseIsoMs(worker.finished_at) ?? parseIsoMs(worker.updated_at) ?? nowMs;
  const taskText =
    status === "running"
      ? worker.last_action || worker.summary || worker.title || t("正在执行实现任务…")
      : status === "failed" || status === "timed_out"
        ? worker.stop_reason || worker.last_action || t("执行异常终止")
        : worker.summary || worker.diff_stat || worker.last_action || t("执行完成");
  return {
    workerId: worker.worker_id,
    title: worker.title || worker.role || worker.worker_id,
    role: worker.role || "worker",
    status,
    statusLabel: t(style.label),
    tone: style.tone,
    currentTask: truncateReason(taskText, 120),
    elapsedLabel: startMs === null ? null : formatSecs((endMs - startMs) / 1000),
    stepCount: worker.step_count ?? 0,
  };
}

export function findMatchingHermesOrchestratorRunIds(
  delegation: DelegationRunMatchInput,
  serverRuns: readonly RunSummary[],
): string[] {
  if (!ACTIVE_DELEGATION_STATUSES.has(delegation.status)) return [];
  const orchRuns = serverRuns.filter((r) => r.workflow_name === "hermes_orchestrator" && Boolean(r.run_id?.trim()));
  if (orchRuns.length === 0) return [];

  const threadId = (delegation.hermes_thread_id ?? "").trim();
  const slug = (delegation.project_slug ?? "").trim().toLowerCase();
  const createdAt = (delegation.created_at ?? "").trim();
  const dispatched = new Set((delegation.dispatched_run_ids ?? []).map((id) => id.trim()).filter(Boolean));
  const isFresh = (r: RunSummary) =>
    dispatched.has(r.run_id) || !createdAt || isTimestampAtOrAfter(r.updated_at || r.created_at, createdAt);
  const rank = (runs: RunSummary[]) =>
    [...new Set(
      [...runs]
        .sort((a, b) => {
          const d =
            (ACTIVE_PROJECTION_STATUSES.has((b.status ?? "").toLowerCase()) ? 1 : 0) -
            (ACTIVE_PROJECTION_STATUSES.has((a.status ?? "").toLowerCase()) ? 1 : 0);
          return d !== 0 ? d : (parseIsoMs(b.updated_at || b.created_at) ?? 0) - (parseIsoMs(a.updated_at || a.created_at) ?? 0);
        })
        .map((r) => r.run_id.trim())
        .filter(Boolean),
    )];

  if (threadId) {
    const exact = orchRuns.filter((r) => {
      const tid = extractOrchThreadId(r.title);
      return (tid === threadId || (r.title ?? "").includes(threadId)) && isFresh(r);
    });
    if (exact.length > 0) return rank(exact);
  }
  if (slug) {
    const bySlug = orchRuns.filter((r) => {
      if (!ACTIVE_PROJECTION_STATUSES.has((r.status ?? "").toLowerCase())) return false;
      if ((r.workspace_name ?? "").trim().toLowerCase() !== slug) return false;
      const tid = extractOrchThreadId(r.title);
      return (!threadId || !tid || tid === threadId) && isFresh(r);
    });
    if (bySlug.length > 0) return rank(bySlug);
  }
  return [];
}

export function mergeDelegationRunIds(
  dispatchedRunIds: readonly string[] | null | undefined,
  matchedOrchRunIdsNewestFirst: readonly string[] | null | undefined,
): string[] {
  const matched = [...(matchedOrchRunIdsNewestFirst ?? [])].map((id) => id.trim()).filter(Boolean).reverse();
  const matchedSet = new Set(matched);
  const base = (dispatchedRunIds ?? []).map((id) => id.trim()).filter((id) => Boolean(id) && !matchedSet.has(id));
  return [...new Set([...base, ...matched])];
}

export function resolveHandoffDetailTarget(args: {
  delegation?: ZeusDelegationView | null;
  escalation?: EscalationView | null;
  projection?: RunProjection | null;
  resolvedRunIds?: readonly string[];
}): HandoffDetailTarget | null {
  const { delegation, escalation, projection, resolvedRunIds } = args;
  const projId = projection?.run_id?.trim() || "";
  if (projId && isProjectionActivelyExecuting(projection, projId)) return { kind: "run", runId: projId };
  const ordered = [
    ...new Set(
      [...(resolvedRunIds ?? []).slice().reverse(), ...(delegation?.dispatched_run_ids ?? []).slice().reverse()]
        .map((id) => id?.trim())
        .filter((id): id is string => Boolean(id)),
    ),
  ];
  const chosen = ordered.find((id) => id.startsWith("orch-")) || projId || ordered[0] || escalation?.run_id?.trim() || "";
  if (chosen) return { kind: "run", runId: chosen };
  const slug = delegation?.project_slug?.trim() || escalation?.project_slug?.trim() || "";
  return slug ? { kind: "runs", projectSlug: slug } : null;
}

export function selectActiveProjectionForDelegation(
  dispatchedRunIds: readonly string[],
  fallbackRunId: string | null | undefined,
  projectionsByRunId: Readonly<Record<string, RunProjection>>,
): RunProjection | null {
  const ordered = [...new Set([...dispatchedRunIds.slice().reverse(), fallbackRunId ?? ""].map((s) => s.trim()).filter(Boolean))];
  let activeOrch: RunProjection | null = null;
  let activeAny: RunProjection | null = null;
  let anyOrch: RunProjection | null = null;
  let fallback: RunProjection | null = null;
  for (const id of ordered) {
    const p = projectionsByRunId[id];
    if (!p) continue;
    fallback ??= p;
    const orch = isOrchProjection(p, id);
    const active = isProjectionActivelyExecuting(p, id);
    if (orch && active) activeOrch ??= p;
    else if (active) activeAny ??= p;
    else if (orch) anyOrch ??= p;
  }
  return activeOrch ?? activeAny ?? anyOrch ?? fallback;
}

function detectProjectionPhase(
  projection: RunProjection | null | undefined,
  delegation: ZeusDelegationView | null | undefined,
): HandoffPhaseKind | null {
  const status = resolveEffectiveRunStatus(projection);
  const postDag = (projection?.post_dag?.status ?? "").toLowerCase();
  const busy = Boolean(delegation && ACTIVE_DELEGATION_STATUSES.has(delegation.status)) || isProjectionActivelyExecuting(projection);

  if (postDag === "repairing" || status === "repairing") return "repairing";
  if (postDag === "verifying" || status === "verifying") return "verifying";
  if ((projection?.stage_pipeline ?? []).some((s) => s.id === "verify" && s.status === "active")) return "verifying";
  if ((projection?.stage_pipeline ?? []).some((s) => s.id === "execute" && s.status === "active")) return "executing";
  if (status === "completed" || delegation?.status === "completed") return busy ? null : "completed";
  if (status === "failed" || delegation?.status === "failed") return busy ? null : "failed";
  return status === "executing" || status === "running" ? "executing" : null;
}

export function filterHermesWorkersForDelegation(
  rawWorkers: readonly HermesWorkerView[],
  delegation?: ZeusDelegationView | null,
  escalation?: EscalationView | null,
): ScopedHermesWorkersResult {
  if (rawWorkers.length === 0 || (!delegation && !escalation)) {
    return { workers: [...rawWorkers], hiddenHistoricalCount: 0 };
  }
  const delId = delegation?.delegation_id?.trim() || escalation?.delegation_id?.trim() || "";
  let startMs =
    parseIsoMs(delegation?.created_at) ??
    parseIsoMs(escalation?.created_at) ??
    parseIsoMs(escalation?.updated_at) ??
    parseIsoMs(delegation?.updated_at);

  if (startMs !== null) {
    for (const w of rawWorkers) {
      if ((w.status ?? "").trim().toLowerCase() !== "running") continue;
      const wDelId = (w.delegation_id ?? "").trim();
      if (wDelId && delId && wDelId !== delId) continue;
      const wMs = parseIsoMs(w.started_at) ?? parseIsoMs(w.updated_at);
      if (wMs !== null && wMs < startMs) startMs = wMs;
    }
  }
  const scoped = rawWorkers.filter((w) => {
    if ((w.status ?? "").trim().toLowerCase() === "running") return true;
    const wDelId = (w.delegation_id ?? "").trim();
    if (wDelId && delId) return wDelId === delId;
    if (startMs === null) return true;
    const wMs = parseIsoMs(w.started_at) ?? parseIsoMs(w.updated_at);
    return wMs === null || wMs >= startMs - WORKER_CLOCK_SKEW_MS;
  });
  return { workers: scoped, hiddenHistoricalCount: Math.max(0, rawWorkers.length - scoped.length) };
}

export function resolveHandoffExecutionViewModel(args: {
  delegation?: ZeusDelegationView | null;
  escalation?: EscalationView | null;
  projection?: RunProjection | null;
  latestReceipt?: VerificationReceiptView | null;
  actionHint?: string | null;
  nowMs?: number;
  t?: TrustTranslateFn;
}): HandoffExecutionViewModel {
  const t = args.t ?? defaultTranslate;
  const nowMs = args.nowMs ?? Date.now();
  const action = resolveEscalationAction(args.escalation, args.actionHint);
  const rawWorkers = args.projection?.hermes_workers ?? [];
  const { workers: scopedRaw, hiddenHistoricalCount } = filterHermesWorkersForDelegation(
    rawWorkers,
    args.delegation,
    args.escalation,
  );
  const workers = scopedRaw.map((w) => summarizeWorkerRow(w, nowMs, t));

  const runningWorkers = workers.filter((w) => w.status === "running").length;
  const completedWorkers = workers.filter((w) => w.status === "completed").length;
  const failedWorkers = workers.filter((w) => w.status === "failed" || w.status === "timed_out").length;
  const cancelledWorkers = workers.filter((w) => w.status === "cancelled").length;
  const queuedWorkers = workers.length - runningWorkers - completedWorkers - failedWorkers - cancelledWorkers;

  const hasActiveWorker = scopedRaw.some((w) => ACTIVE_WORKER_STATUSES.has((w.status ?? "").toLowerCase()));
  const hasRunningVerifier = workers.some((w) => w.role === "verifier" && w.status === "running");
  const hasVerifier = workers.some((w) => w.role === "verifier");
  const verdict = args.latestReceipt ? resolveVerdictPresentation(args.latestReceipt, t) : null;
  const receiptDeliveredPass = Boolean(verdict && (verdict.isGreenAllowed || verdict.kind === "pass_with_advisories"));
  const delegationTerminal = Boolean(args.delegation && TERMINAL_DELEGATION_STATUSES.has(args.delegation.status));
  const receiptExhausted = Boolean(
    args.latestReceipt && (args.latestReceipt.round_index ?? 1) >= (args.latestReceipt.max_rounds ?? MAX_REPAIR_ROUNDS_FALLBACK),
  );
  const receiptTerminalBlocked = Boolean(
    verdict && !receiptDeliveredPass && !hasActiveWorker && (delegationTerminal || receiptExhausted),
  );

  const detected = detectProjectionPhase(args.projection, args.delegation);
  const postDagActive = detected === "repairing" || detected === "verifying";
  const allowTextInfer =
    detected !== "completed" &&
    detected !== "failed" &&
    !(receiptDeliveredPass && !hasActiveWorker && !postDagActive) &&
    !(receiptTerminalBlocked && !postDagActive);
  const summaryText = (args.delegation?.summary ?? "").trim();
  const mentionsVerifying = allowTextInfer && /独立验货|实机验货|verifying/i.test(summaryText);
  const mentionsRepairing = allowTextInfer && /红牌|定向修复|repairing/i.test(summaryText);

  const isSpecHandoff =
    action === "handoff_hermes" ||
    args.escalation?.pause_kind === "four_agent_spec_ruling" ||
    Boolean(args.delegation?.four_agent_progress) ||
    Boolean(args.latestReceipt?.spec_sha256) ||
    /已冻结验货单|冻结验货单|frozen acceptance spec/i.test(summaryText);

  const isHermesFlow =
    action === "handoff_hermes" ||
    rawWorkers.length > 0 ||
    isOrchProjection(args.projection) ||
    detected === "executing" ||
    detected === "verifying" ||
    detected === "repairing" ||
    mentionsVerifying ||
    mentionsRepairing;

  const maxRounds = args.latestReceipt?.max_rounds ?? MAX_REPAIR_ROUNDS_FALLBACK;
  const rounds = args.projection?.post_dag?.rounds ?? [];
  const reportedRound = [...rounds].reverse().find((r) => typeof r.reported_round === "number" && r.reported_round > 0)?.reported_round;
  const roundIndex = Math.max(
    1,
    Math.min(reportedRound || rounds.filter((r) => r.phase === "repair").length || args.latestReceipt?.round_index || 1, maxRounds),
  );

  const phase: HandoffPhaseKind =
    detected === "repairing" || mentionsRepairing
      ? "repairing"
      : detected === "verifying" || mentionsVerifying || hasRunningVerifier
        ? "verifying"
        : detected === "completed" || (receiptDeliveredPass && !hasActiveWorker && detected !== "failed")
          ? "completed"
          : detected === "failed" || receiptTerminalBlocked
            ? "failed"
            : scopedRaw.length > 0 || detected === "executing"
              ? "executing"
              : "handoff_preparing";

  const hasReceipt = Boolean(args.latestReceipt);
  const useSpecDone = isSpecHandoff || hasReceipt;
  const activeStep: 0 | 1 | 2 = hasReceipt || hasVerifier ? 1 : 0;
  const liveHeadline = summaryText || t(isSpecHandoff ? "已冻结验货单，Hermes 正在编排实现" : "Hermes 正在编排执行");
  const liveSubcopy = t(
    isSpecHandoff
      ? "已确认验货单并交棒给 Hermes 开始实现，完成后将由独立验货员真跑验收并出具证据包。"
      : "正在按当前指令拆解并派发执行单元，过程与结果可随时查看详情。",
  );

  const copyByPhase: Record<HandoffPhaseKind, { phaseBadge: string; headline: string; subcopy: string; activeStepIndex: 0 | 1 | 2 }> = {
    verifying: {
      phaseBadge: t("独立验货中"),
      headline: t("独立验货员实机验货中"),
      subcopy: t("正在按冻结验货单与隐蔽保底用例真跑验收，并自动采集截图与脱敏日志证据包。"),
      activeStepIndex: 1,
    },
    repairing: {
      phaseBadge: t("第 {round}/{max} 轮定向修复", { round: roundIndex, max: maxRounds }),
      headline: t("发现红牌问题，正在第 {round}/{max} 轮定向修复", { round: roundIndex, max: maxRounds }),
      subcopy: t("Hermes 正在针对红牌发现项实施定点修复，修复后将由独立验货员再次实机复验。"),
      activeStepIndex: 1,
    },
    completed: {
      phaseBadge: t(useSpecDone ? "交货阶段完成" : "执行阶段完成"),
      headline: t(useSpecDone ? "Hermes 实现与独立验货流程已结束" : "Hermes 编排执行已结束"),
      subcopy: t(useSpecDone ? "请在下方 L0 交货验货卡核对裁决结果并查阅完整证据包。" : "本轮执行单元已收敛，可点击「查看编排详情 ↗」查阅完整过程与产出。"),
      activeStepIndex: 2,
    },
    failed: {
      phaseBadge: t(receiptTerminalBlocked ? "验货未通过" : "执行受阻"),
      headline: t(receiptTerminalBlocked ? "独立验货发现阻塞项或未验证项，需人工介入" : isSpecHandoff ? "Hermes 执行或验货流程异常中断" : "Hermes 编排执行异常中断"),
      subcopy: (receiptTerminalBlocked ? "" : summaryText) || t(useSpecDone ? "请查看下方验货回执或运行详情定位阻塞原因。" : "请点击「查看编排详情 ↗」定位阻塞原因。"),
      activeStepIndex: receiptTerminalBlocked ? 2 : 1,
    },
    executing: {
      phaseBadge: t(
        isSpecHandoff
          ? scopedRaw.length > 0
            ? "Hermes 实现中"
            : "已交棒 Hermes"
          : scopedRaw.length > 0
            ? "Hermes 执行中"
            : "已派发 Hermes",
      ),
      headline: liveHeadline,
      subcopy: liveSubcopy,
      activeStepIndex: activeStep,
    },
    handoff_preparing: {
      phaseBadge: t(isSpecHandoff ? "已交棒 Hermes" : "已派发 Hermes"),
      headline: liveHeadline,
      subcopy: liveSubcopy,
      activeStepIndex: activeStep,
    },
  };

  const planProgress = args.projection?.dynamic_execution_graph?.plan_progress ?? null;
  const planProgressSummary = formatDualLayerPlanProgress(planProgress, t);

  return {
    isHermesFlow,
    isSpecHandoff,
    phase,
    ...copyByPhase[phase],
    roundIndex,
    maxRounds,
    totalWorkers: workers.length,
    runningWorkers,
    completedWorkers,
    failedWorkers,
    cancelledWorkers,
    queuedWorkers,
    hiddenHistoricalWorkerCount: hiddenHistoricalCount,
    workers,
    planProgress,
    planProgressSummary,
  };
}

// ── 4. Receipt Matching & Latest-Delivery-Turn Placement ──────────────

export interface MatchReceiptOptions {
  heuristicRunIds?: readonly string[];
  minReceiptCreatedAt?: string | null;
  allowedSessionIds?: ReadonlySet<string>;
}

export function matchLatestReceiptForRunIds(
  receipts: readonly VerificationReceiptView[],
  runIds: readonly string[],
  delegationId?: string | null,
  options?: MatchReceiptOptions,
): VerificationReceiptView | null {
  const cleanDelId = (delegationId ?? "").trim();
  const idSet = new Set(runIds.map((id) => id.trim()).filter(Boolean));
  const heuristicSet = new Set(
    (options?.heuristicRunIds ?? [])
      .map((id) => id.trim())
      .filter((id) => Boolean(id) && !idSet.has(id)),
  );
  if (!cleanDelId && idSet.size === 0 && heuristicSet.size === 0) return null;
  if (cleanDelId) {
    const byDel = receipts.find((r) => (r.delegation_id ?? "").trim() === cleanDelId);
    if (byDel) return byDel;
  }
  const byExplicitRun =
    idSet.size > 0
      ? receipts.find((r) => {
          if (!idSet.has(r.run_id)) return false;
          const rDelId = (r.delegation_id ?? "").trim();
          return !cleanDelId || !rDelId || rDelId === cleanDelId;
        }) ?? null
      : null;
  if (byExplicitRun) return byExplicitRun;

  if (heuristicSet.size === 0) return null;
  const minMs = parseIsoMs(options?.minReceiptCreatedAt);
  const allowedSessions = options?.allowedSessionIds;
  return (
    receipts.find((r) => {
      if (!heuristicSet.has(r.run_id)) return false;
      const rDelId = (r.delegation_id ?? "").trim();
      if (rDelId && (!cleanDelId || rDelId !== cleanDelId)) return false;
      if (allowedSessions && allowedSessions.size > 0 && isReceiptSessionForeign(r, allowedSessions)) {
        return false;
      }
      if (minMs !== null) {
        const rMs = parseIsoMs(r.created_at);
        if (rMs === null || rMs < minMs) return false;
      }
      return true;
    }) ?? null
  );
}

export function pickUnattachedProjectReceipts(
  receipts: readonly VerificationReceiptView[],
  attachedReceiptIds: ReadonlySet<string>,
  maxCount = 2,
): VerificationReceiptView[] {
  const out: VerificationReceiptView[] = [];
  const seenGroups = new Set<string>();
  for (const r of receipts) {
    const key = r.delivery_group_key || r.run_id;
    if (seenGroups.has(key)) continue;
    seenGroups.add(key);
    if (attachedReceiptIds.has(r.receipt_id)) continue;
    out.push(r);
    if (out.length >= maxCount) break;
  }
  return out;
}

type ReceiptWithOptionalSessionMeta = VerificationReceiptView & {
  zeus_session_id?: string | null;
  session_id?: string | null;
  zeus_thread_id?: string | null;
};

interface SlugChapterWindow {
  chapterIdx: number;
  startMs: number | null;
  latestDelegationStartMs: number | null;
}

function collectEarliestMs(timestamps: readonly (string | null | undefined)[]): number | null {
  let earliest: number | null = null;
  for (const raw of timestamps) {
    const ms = parseIsoMs(raw);
    if (ms !== null && (earliest === null || ms < earliest)) {
      earliest = ms;
    }
  }
  return earliest;
}

function isReceiptSessionForeign(
  receipt: VerificationReceiptView,
  allowedSessionIds: ReadonlySet<string>,
): boolean {
  if (allowedSessionIds.size === 0) return false;
  const meta = receipt as ReceiptWithOptionalSessionMeta;
  const receiptSessionId = meta.zeus_session_id?.trim() || meta.session_id?.trim() || "";
  if (receiptSessionId && !allowedSessionIds.has(receiptSessionId)) {
    return true;
  }
  const receiptThreadId = meta.zeus_thread_id?.trim() || "";
  if (receiptThreadId && !allowedSessionIds.has(receiptThreadId)) {
    return true;
  }
  return false;
}

function isReceiptForeignToChapters(
  receipt: VerificationReceiptView,
  allowedSessionIds: ReadonlySet<string>,
  knownDelegationIds: ReadonlySet<string>,
): boolean {
  if (isReceiptSessionForeign(receipt, allowedSessionIds)) {
    return true;
  }
  const receiptDelegationId = (receipt.delegation_id ?? "").trim();
  if (receiptDelegationId && !knownDelegationIds.has(receiptDelegationId)) {
    return true;
  }
  return false;
}

function shouldPromoteReceiptToChapterBottom(
  chapter: ChapterTrustFlowInput,
  anchorIso: string | null | undefined,
  receiptIso: string | null | undefined,
  ownerDelegationId: string | null | undefined,
  ownerDelegationCreatedIso?: string | null,
): boolean {
  const anchorMs = parseIsoMs(anchorIso);
  if (anchorMs === null) return false;
  const messages = chapter.messages ?? [];
  let latestAssistantMs: number | null = null;
  let earliestAssistantMs: number | null = null;
  let hasUserAtOrBeforeAnchor = false;
  const userAfterAnchorMs: number[] = [];
  for (const m of messages) {
    const ms = parseIsoMs(m.created_at);
    if (ms === null) continue;
    if (m.role === "assistant") {
      if (latestAssistantMs === null || ms > latestAssistantMs) latestAssistantMs = ms;
      if (earliestAssistantMs === null || ms < earliestAssistantMs) earliestAssistantMs = ms;
    } else if (m.role === "user") {
      if (ms <= anchorMs) {
        hasUserAtOrBeforeAnchor = true;
      } else {
        userAfterAnchorMs.push(ms);
      }
    }
  }
  if (latestAssistantMs === null || latestAssistantMs <= anchorMs) return false;

  const ownerDelCreatedMs = parseIsoMs(ownerDelegationCreatedIso);
  const delegationCutoffMs =
    ownerDelCreatedMs !== null ? Math.min(anchorMs, ownerDelCreatedMs) : anchorMs;
  const cleanOwnerDelId = (ownerDelegationId ?? "").trim();
  for (const del of chapter.delegations ?? []) {
    if (cleanOwnerDelId && del.delegation_id === cleanOwnerDelId) continue;
    const delMs = parseIsoMs(del.created_at);
    if (delMs !== null && delMs > delegationCutoffMs) {
      return false;
    }
  }

  let latestSubsequentUserMs: number | null = null;
  for (const ms of userAfterAnchorMs) {
    const isSubsequentTurn =
      hasUserAtOrBeforeAnchor || (earliestAssistantMs !== null && earliestAssistantMs < ms);
    if (isSubsequentTurn && (latestSubsequentUserMs === null || ms > latestSubsequentUserMs)) {
      latestSubsequentUserMs = ms;
    }
  }

  const receiptMs = parseIsoMs(receiptIso);
  const cutoffMs = receiptMs !== null ? Math.max(anchorMs, receiptMs) : anchorMs;
  if (latestSubsequentUserMs !== null) {
    if (latestSubsequentUserMs > cutoffMs || latestAssistantMs <= cutoffMs) {
      return false;
    }
  }

  return true;
}

export function planChapterReceiptOwnership(
  chapters: readonly ChapterTrustFlowInput[],
  receiptsByProject: Readonly<Record<string, readonly VerificationReceiptView[]>>,
  maxUnattachedPerProject = 2,
  options?: ChapterReceiptOwnershipOptions,
): ChapterReceiptOwnershipPlan {
  const receiptByDelegationId = new Map<string, VerificationReceiptView>();
  const receiptByEscalationId = new Map<string, VerificationReceiptView>();
  const deliveryReceiptsByChapterIdx = new Map<number, VerificationReceiptView[]>();
  const unattachedReceiptsByChapterIdx = new Map<number, VerificationReceiptView[]>();
  const assignedReceiptIds = new Set<string>();
  const assignedGroupKeys = new Set<string>();
  const allowedSessionIds = new Set<string>();
  const knownDelegationIds = new Set<string>();
  const chaptersBySlug = new Map<string, SlugChapterWindow[]>();

  const currentSessionId = (options?.currentSessionId ?? "").trim();
  if (currentSessionId) allowedSessionIds.add(currentSessionId);

  for (const chapter of chapters) {
    const delegations = chapter.delegations ?? [];
    const escalations = chapter.escalations ?? [];
    for (const rawSession of [
      chapter.thread?.thread_id,
      chapter.zeus_session_id,
      chapter.session_id,
      ...delegations.map((d) => d.zeus_thread_id),
      ...escalations.map((e) => e.zeus_thread_id),
    ]) {
      const clean = (rawSession ?? "").trim();
      if (clean) allowedSessionIds.add(clean);
    }
    for (const d of delegations) {
      const clean = d.delegation_id.trim();
      if (clean) knownDelegationIds.add(clean);
    }
    for (const e of escalations) {
      const clean = (e.delegation_id ?? "").trim();
      if (clean) knownDelegationIds.add(clean);
    }
  }

  const assignMatched = (
    chapterIdx: number,
    chapter: ChapterTrustFlowInput,
    receipt: VerificationReceiptView,
    anchorTs: string | null | undefined,
    ownerDelegationId: string | null | undefined,
    ownerDelegationCreatedAt: string | null | undefined,
    inlineTarget: { kind: "escalation" | "delegation"; id: string },
  ) => {
    assignedReceiptIds.add(receipt.receipt_id);
    assignedGroupKeys.add(receipt.delivery_group_key || receipt.run_id);
    if (
      shouldPromoteReceiptToChapterBottom(
        chapter,
        anchorTs,
        receipt.created_at,
        ownerDelegationId,
        ownerDelegationCreatedAt,
      )
    ) {
      const list = deliveryReceiptsByChapterIdx.get(chapterIdx) ?? [];
      list.push(receipt);
      deliveryReceiptsByChapterIdx.set(chapterIdx, list);
    } else if (inlineTarget.kind === "escalation") {
      receiptByEscalationId.set(inlineTarget.id, receipt);
    } else {
      receiptByDelegationId.set(inlineTarget.id, receipt);
    }
  };

  chapters.forEach((chapter, chapterIdx) => {
    const messages = chapter.messages ?? [];
    const delegations = chapter.delegations ?? [];
    const escalations = chapter.escalations ?? [];
    const delById = new Map(delegations.map((d) => [d.delegation_id, d]));

    const chapterStartMs =
      collectEarliestMs([
        ...messages.map((m) => m.created_at),
        ...delegations.map((d) => d.created_at),
        ...escalations.map((e) => e.created_at),
      ]) ?? parseIsoMs(chapter.thread?.created_at);

    const slugTimestamps = new Map<string, (string | null | undefined)[]>();
    const slugLatestDelMs = new Map<string, number>();
    const recordSlug = (slug: string | null | undefined, ts: string | null | undefined) => {
      const clean = (slug ?? "").trim();
      if (!clean) return;
      const list = slugTimestamps.get(clean) ?? [];
      list.push(ts);
      slugTimestamps.set(clean, list);
    };
    for (const m of messages) recordSlug(m.project_slug, m.created_at);
    for (const d of delegations) {
      recordSlug(d.project_slug, d.created_at);
      const cleanSlug = (d.project_slug ?? "").trim();
      const dMs = parseIsoMs(d.created_at);
      if (cleanSlug && dMs !== null) {
        const prev = slugLatestDelMs.get(cleanSlug);
        if (prev === undefined || dMs > prev) slugLatestDelMs.set(cleanSlug, dMs);
      }
    }
    for (const e of escalations) recordSlug(e.project_slug, e.created_at);

    for (const [slug, timestamps] of slugTimestamps.entries()) {
      const startMs = collectEarliestMs(timestamps) ?? chapterStartMs;
      const list = chaptersBySlug.get(slug) ?? [];
      list.push({
        chapterIdx,
        startMs,
        latestDelegationStartMs: slugLatestDelMs.get(slug) ?? null,
      });
      chaptersBySlug.set(slug, list);
    }

    const latestResolvedByDel = new Map<string, EscalationView>();
    for (const esc of escalations) {
      if (esc.delegation_id && (esc.status === "user_resolved" || esc.status === "applied")) {
        latestResolvedByDel.set(esc.delegation_id, esc);
      }
    }

    for (const del of delegations) {
      const projectReceipts = del.project_slug ? receiptsByProject[del.project_slug] ?? [] : [];
      const ownerEsc = latestResolvedByDel.get(del.delegation_id) ?? null;
      const explicitRunIds = [
        ...(del.dispatched_run_ids ?? []),
        ...(ownerEsc?.run_id ? [ownerEsc.run_id] : []),
      ];
      const matchedRuns = options?.matchedRunIdsByDelegation?.[del.delegation_id] ?? [];
      const matched = matchLatestReceiptForRunIds(projectReceipts, explicitRunIds, del.delegation_id, {
        heuristicRunIds: matchedRuns,
        minReceiptCreatedAt: del.created_at,
        allowedSessionIds,
      });
      if (!matched || assignedReceiptIds.has(matched.receipt_id)) continue;
      assignMatched(
        chapterIdx,
        chapter,
        matched,
        ownerEsc ? ownerEsc.updated_at || ownerEsc.created_at : del.created_at,
        del.delegation_id,
        del.created_at,
        ownerEsc ? { kind: "escalation", id: ownerEsc.escalation_id } : { kind: "delegation", id: del.delegation_id },
      );
    }

    for (const esc of escalations) {
      if (esc.status !== "user_resolved" && esc.status !== "applied") continue;
      if (receiptByEscalationId.has(esc.escalation_id)) continue;
      if (esc.delegation_id && delById.has(esc.delegation_id)) continue;
      const projectReceipts = esc.project_slug ? receiptsByProject[esc.project_slug] ?? [] : [];
      const matched = matchLatestReceiptForRunIds(projectReceipts, esc.run_id ? [esc.run_id] : [], esc.delegation_id);
      if (!matched || assignedReceiptIds.has(matched.receipt_id)) continue;
      assignMatched(chapterIdx, chapter, matched, esc.updated_at || esc.created_at, esc.delegation_id, esc.created_at, {
        kind: "escalation",
        id: esc.escalation_id,
      });
    }
  });

  for (const [slug, slugChapters] of chaptersBySlug.entries()) {
    if (slugChapters.length === 0 || maxUnattachedPerProject <= 0) continue;
    const timedChapters = slugChapters.filter(
      (entry): entry is SlugChapterWindow & { startMs: number } => entry.startMs !== null,
    );
    const firstChapterStartMs =
      timedChapters.length > 0
        ? Math.min(...timedChapters.map((entry) => entry.startMs))
        : null;
    const seenGroups = new Set<string>();
    let pickedCount = 0;

    for (const r of receiptsByProject[slug] ?? []) {
      const groupKey = r.delivery_group_key || r.run_id;
      if (seenGroups.has(groupKey)) continue;
      if (assignedReceiptIds.has(r.receipt_id) || assignedGroupKeys.has(groupKey)) {
        seenGroups.add(groupKey);
        continue;
      }
      if (isReceiptForeignToChapters(r, allowedSessionIds, knownDelegationIds)) continue;
      seenGroups.add(groupKey);

      let targetChapter: SlugChapterWindow | null = null;
      if (firstChapterStartMs !== null) {
        const receiptMs = parseIsoMs(r.created_at);
        if (receiptMs === null || receiptMs < firstChapterStartMs) continue;
        let matchedChapter: (SlugChapterWindow & { startMs: number }) | null = null;
        for (const entry of timedChapters) {
          if (entry.startMs <= receiptMs) {
            if (
              matchedChapter === null ||
              entry.startMs > matchedChapter.startMs ||
              (entry.startMs === matchedChapter.startMs && entry.chapterIdx > matchedChapter.chapterIdx)
            ) {
              matchedChapter = entry;
            }
          }
        }
        if (matchedChapter === null) continue;
        if (
          matchedChapter.latestDelegationStartMs !== null &&
          matchedChapter.latestDelegationStartMs > receiptMs
        ) {
          continue;
        }
        targetChapter = matchedChapter;
      } else {
        targetChapter = slugChapters[slugChapters.length - 1] ?? null;
      }

      if (targetChapter === null) continue;
      assignedReceiptIds.add(r.receipt_id);
      assignedGroupKeys.add(groupKey);
      const existing = unattachedReceiptsByChapterIdx.get(targetChapter.chapterIdx) ?? [];
      existing.push(r);
      unattachedReceiptsByChapterIdx.set(targetChapter.chapterIdx, existing);
      pickedCount += 1;
      if (pickedCount >= maxUnattachedPerProject) break;
    }
  }

  return {
    receiptByDelegationId,
    receiptByEscalationId,
    deliveryReceiptsByChapterIdx,
    unattachedReceiptsByChapterIdx,
    assignedReceiptIds,
  };
}

import type {
  EscalationView,
  VerificationArtifactItem,
  VerificationFindingSummary,
  VerificationReceiptItemSummary,
  VerificationReceiptView,
  ZeusDelegationView,
} from "../api/zeusClient";
import type { HermesWorkerView, RunProjection, RunSummary } from "../api/types";

export type TrustTranslateFn = (
  key: string,
  params?: Record<string, string | number>,
) => string;

function defaultTranslate(
  key: string,
  params?: Record<string, string | number>,
): string {
  if (!params) return key;
  return key.replace(/\{(\w+)\}/g, (match, name: string) =>
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : match,
  );
}

export type VerdictTrafficLight =
  | "pass"
  | "pass_with_advisories"
  | "partial"
  | "fail"
  | "unverified_only";

export type VerdictSemanticTone = "success" | "warning" | "error";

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

export type HandoffPhaseKind =
  | "handoff_preparing"
  | "executing"
  | "verifying"
  | "repairing"
  | "completed"
  | "failed";

export interface HandoffWorkerRow {
  workerId: string;
  title: string;
  role: string;
  status: string;
  statusLabel: string;
  tone: "live" | "ok" | "bad" | "warn" | "muted";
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
}

export interface ScopedHermesWorkersResult {
  workers: HermesWorkerView[];
  hiddenHistoricalCount: number;
}

const MAX_REPAIR_ROUNDS_FALLBACK = 2;

export function resolveEscalationAction(
  escalation?: EscalationView | null,
  actionHint?: string | null,
): string {
  if (actionHint && actionHint.trim()) return actionHint.trim();
  const payload = escalation?.ruling_payload;
  if (payload && typeof payload === "object") {
    const postAction = payload.post_approve_action;
    if (typeof postAction === "string" && postAction.trim()) {
      return postAction.trim();
    }
    const selectedOpt = payload.selected_option_id;
    if (typeof selectedOpt === "string" && selectedOpt.trim()) {
      return selectedOpt.trim();
    }
  }
  return "";
}

/**
 * Strictly enforce the zero-false-green invariant for L0/L1 verdict display.
 * Only a clean `pass` with zero blocking, zero unverified, and zero advisory
 * issues may show the green light.
 */
export function resolveVerdictPresentation(
  receipt: VerificationReceiptView,
  t: TrustTranslateFn = defaultTranslate,
): VerdictPresentation {
  const blocking = Math.max(
    receipt.blocking_count ?? 0,
    receipt.blocking_findings?.length ?? 0,
  );
  const advisory = Math.max(
    receipt.advisory_count ?? 0,
    receipt.advisory_findings?.length ?? 0,
  );
  const unverifiedItemCount = (receipt.items ?? []).filter(
    (item) => item.status === "unverified",
  ).length;
  const unverified = Math.max(
    receipt.unverified_count ?? 0,
    receipt.acceptance_unverified ?? 0,
    unverifiedItemCount,
  );

  if (receipt.verdict === "fail" || blocking > 0) {
    return {
      kind: "fail",
      tone: "error",
      badgeText: t("红灯未通过"),
      headline: t("发现红牌阻塞问题，暂不可直接交付"),
      isGreenAllowed: false,
    };
  }
  if (receipt.verdict === "unverified_only") {
    return {
      kind: "unverified_only",
      tone: "error",
      badgeText: t("未完成验证 · 需人工介入"),
      headline: t("缺少外部依赖或未执行真机核验，严禁视作通过"),
      isGreenAllowed: false,
    };
  }
  if (receipt.verdict === "partial") {
    return {
      kind: "partial",
      tone: "warning",
      badgeText: t("部分已验证 · 需复核"),
      headline: t("部分验收项尚未完成真跑验证，请结合证据复核"),
      isGreenAllowed: false,
    };
  }
  if (advisory > 0 || unverified > 0) {
    return {
      kind: "pass_with_advisories",
      tone: "warning",
      badgeText: t("黄灯 · 带建议通过"),
      headline: t("核心验收已实跑通过，附带可跟进建议"),
      isGreenAllowed: false,
    };
  }
  return {
    kind: "pass",
    tone: "success",
    badgeText: t("绿灯通过"),
    headline: t("独立验货已实跑通过，证据包完整"),
    isGreenAllowed: true,
  };
}

export function partitionVerificationArtifacts(
  receipt: VerificationReceiptView,
): PartitionedArtifacts {
  const seen = new Set<string>();
  const screenshots: VerificationArtifactItem[] = [];
  const textArtifacts: VerificationArtifactItem[] = [];

  for (const shot of receipt.screenshots ?? []) {
    if (!shot.relpath || seen.has(shot.relpath)) continue;
    seen.add(shot.relpath);
    screenshots.push(shot);
  }
  for (const art of receipt.artifacts ?? []) {
    if (!art.relpath || seen.has(art.relpath)) continue;
    seen.add(art.relpath);
    if (art.is_image) {
      screenshots.push(art);
    } else {
      textArtifacts.push(art);
    }
  }
  return { screenshots, textArtifacts };
}

export function computeReceiptMetrics(
  receipt: VerificationReceiptView,
): ReceiptMetricSummary {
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
    itemCount: receipt.items?.length ?? 0,
    screenshotCount: screenshots.length,
    logArtifactCount: textArtifacts.length,
  };
}

function truncateHumanReason(raw: string, maxLen = 140): string {
  const cleaned = raw.replace(/\s+/g, " ").trim();
  if (cleaned.length <= maxLen) return cleaned;
  return `${cleaned.slice(0, maxLen - 1).trimEnd()}…`;
}

/**
 * Extract first-screen L0 highlights: blocking findings and unverified/missing
 * external dependency reasons surface immediately without opening L1.
 */
export function extractFirstScreenHighlights(
  receipt: VerificationReceiptView,
  t: TrustTranslateFn = defaultTranslate,
): FirstScreenFindingHighlight[] {
  const out: FirstScreenFindingHighlight[] = [];

  for (const finding of receipt.blocking_findings ?? []) {
    out.push({
      id: `blocking:${finding.finding_id}`,
      kind: "blocking",
      title: finding.title,
      reason: truncateHumanReason(
        finding.description || finding.remediation_hint || t("独立验货命中红牌阻塞项"),
      ),
    });
  }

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
      reason: truncateHumanReason(
        item.unverified_reason ||
          (dep
            ? t("缺少外部依赖 {dep}，未执行真机验证", { dep })
            : t("该验收项未完成实跑核验，需要人工介入确认")),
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

  if (out.length === 0 && (receipt.advisory_findings?.length ?? 0) > 0) {
    for (const adv of (receipt.advisory_findings ?? []).slice(0, 2)) {
      out.push({
        id: `advisory:${adv.finding_id}`,
        kind: "advisory",
        title: adv.title,
        reason: truncateHumanReason(adv.description || adv.remediation_hint || ""),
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
    return t("查看完整验货证据包（含 {items} 条验货项 · {shots} 张截图）", {
      items: m.itemCount,
      shots: m.screenshotCount,
    });
  }
  if (m.logArtifactCount > 0) {
    return t("查看完整验货证据包（含 {items} 条验货项 · {logs} 份日志）", {
      items: m.itemCount,
      logs: m.logArtifactCount,
    });
  }
  return t("查看完整验货证据包（含 {items} 条验货项）", {
    items: m.itemCount,
  });
}

const SOURCE_ORDER: readonly VerificationReceiptItemSummary["source"][] = [
  "acceptance_spec",
  "holdout",
  "exploratory",
];

export function groupVerificationItemsBySource(
  items: readonly VerificationReceiptItemSummary[],
  t: TrustTranslateFn = defaultTranslate,
): VerificationItemGroup[] {
  const labels: Record<VerificationReceiptItemSummary["source"], string> = {
    acceptance_spec: t("需求验收项"),
    holdout: t("隐蔽保底项"),
    exploratory: t("探索性巡检"),
  };

  const buckets = new Map<
    VerificationReceiptItemSummary["source"],
    VerificationReceiptItemSummary[]
  >();
  for (const source of SOURCE_ORDER) buckets.set(source, []);
  for (const item of items) {
    const list = buckets.get(item.source);
    if (list) list.push(item);
  }

  const groups: VerificationItemGroup[] = [];
  for (const source of SOURCE_ORDER) {
    const list = buckets.get(source) ?? [];
    if (list.length === 0) continue;
    groups.push({
      source,
      label: labels[source],
      items: list,
      passedCount: list.filter((i) => i.status === "passed").length,
      failedCount: list.filter((i) => i.status === "failed").length,
      unverifiedCount: list.filter((i) => i.status === "unverified").length,
    });
  }
  return groups;
}

export function formatArtifactBytes(sizeBytes: number): string {
  if (!Number.isFinite(sizeBytes) || sizeBytes <= 0) return "0 B";
  if (sizeBytes < 1024) return `${Math.round(sizeBytes)} B`;
  if (sizeBytes < 1024 * 1024) return `${(sizeBytes / 1024).toFixed(1)} KB`;
  return `${(sizeBytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatDurationMs(durationMs: number | null | undefined): string {
  if (durationMs == null || !Number.isFinite(durationMs) || durationMs <= 0) return "—";
  if (durationMs < 1000) return `${Math.round(durationMs)}ms`;
  const totalSec = Math.floor(durationMs / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  if (mins === 0) return `${secs}s`;
  return `${mins}m ${String(secs).padStart(2, "0")}s`;
}

function formatWorkerElapsed(worker: HermesWorkerView, nowMs: number): string | null {
  const startMs = worker.started_at ? Date.parse(worker.started_at) : Number.NaN;
  if (!Number.isFinite(startMs)) return null;
  const endMs =
    worker.status === "running"
      ? nowMs
      : worker.finished_at && Number.isFinite(Date.parse(worker.finished_at))
        ? Date.parse(worker.finished_at)
        : worker.updated_at && Number.isFinite(Date.parse(worker.updated_at))
          ? Date.parse(worker.updated_at)
          : nowMs;
  const seconds = Math.max(0, Math.floor((endMs - startMs) / 1000));
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  if (mins === 0) return `${secs}s`;
  return `${mins}m ${String(secs).padStart(2, "0")}s`;
}

function summarizeWorkerRow(
  worker: HermesWorkerView,
  nowMs: number,
  t: TrustTranslateFn,
): HandoffWorkerRow {
  const status = (worker.status ?? "").trim().toLowerCase() || "queued";
  const tone: HandoffWorkerRow["tone"] =
    status === "running"
      ? "live"
      : status === "completed"
        ? "ok"
        : status === "failed" || status === "timed_out"
          ? "bad"
          : status === "queued" || status === "cancelled"
            ? "warn"
            : "muted";

  const statusLabel =
    status === "running"
      ? t("执行中")
      : status === "completed"
        ? t("已完成")
        : status === "failed"
          ? t("失败")
          : status === "timed_out"
            ? t("超时")
            : status === "cancelled"
              ? t("已取消")
              : t("排队中");

  const currentTask =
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
    statusLabel,
    tone,
    currentTask: truncateHumanReason(currentTask, 120),
    elapsedLabel: formatWorkerElapsed(worker, nowMs),
    stepCount: worker.step_count ?? 0,
  };
}

const ACTIVE_DELEGATION_STATUSES = new Set([
  "running",
  "dispatched",
  "queued",
  "pending",
]);

const ACTIVE_PROJECTION_STATUSES = new Set([
  "queued",
  "aligning",
  "designing",
  "planning",
  "running",
  "executing",
  "verifying",
  "repairing",
]);

const ORCHESTRATOR_TITLE_RE = /^Hermes orchestration \(([^)]+)\)$/i;
const ORCHESTRATOR_THREAD_FALLBACK_RE = /\((hermes-[^)]+)\)/i;

function extractOrchestratorThreadId(title: string | null | undefined): string | null {
  const raw = (title ?? "").trim();
  if (!raw) return null;
  const exact = ORCHESTRATOR_TITLE_RE.exec(raw);
  if (exact?.[1]) return exact[1].trim();
  const fallback = ORCHESTRATOR_THREAD_FALLBACK_RE.exec(raw);
  if (fallback?.[1]) return fallback[1].trim();
  return null;
}

function isTimestampAtOrAfter(
  candidateIso: string | null | undefined,
  thresholdIso: string | null | undefined,
): boolean {
  const cand = (candidateIso ?? "").trim();
  const thresh = (thresholdIso ?? "").trim();
  if (!cand || !thresh) return true;
  const candMs = Date.parse(cand);
  const threshMs = Date.parse(thresh);
  if (Number.isFinite(candMs) && Number.isFinite(threshMs)) {
    return candMs >= threshMs;
  }
  return cand >= thresh;
}

export type DelegationRunMatchInput = Pick<
  ZeusDelegationView,
  "hermes_thread_id" | "project_slug" | "status" | "created_at" | "dispatched_run_ids"
>;

/**
 * Locate backing `hermes_orchestrator` (`orch-*`) runs from `/api/runs` that
 * belong to a delegation even if `dispatched_run_ids` has not persisted them yet.
 *
 * Returns matched `run_id`s ordered most-relevant first (active status before
 * terminal, then newest `updated_at`).
 */
export function findMatchingHermesOrchestratorRunIds(
  delegation: DelegationRunMatchInput,
  serverRuns: readonly RunSummary[],
): string[] {
  if (!ACTIVE_DELEGATION_STATUSES.has(delegation.status)) return [];

  const orchRuns = serverRuns.filter(
    (r) => r.workflow_name === "hermes_orchestrator" && Boolean(r.run_id?.trim()),
  );
  if (orchRuns.length === 0) return [];

  const threadId = (delegation.hermes_thread_id ?? "").trim();
  const projectSlug = (delegation.project_slug ?? "").trim().toLowerCase();
  const createdAt = (delegation.created_at ?? "").trim();
  const alreadyDispatched = new Set(
    (delegation.dispatched_run_ids ?? []).map((id) => id.trim()).filter(Boolean),
  );

  const sortMatches = (runs: RunSummary[]): string[] => {
    const sorted = [...runs].sort((a, b) => {
      const aActive = ACTIVE_PROJECTION_STATUSES.has((a.status ?? "").toLowerCase()) ? 1 : 0;
      const bActive = ACTIVE_PROJECTION_STATUSES.has((b.status ?? "").toLowerCase()) ? 1 : 0;
      if (aActive !== bActive) return bActive - aActive;
      const aTs = Date.parse(a.updated_at || a.created_at || "") || 0;
      const bTs = Date.parse(b.updated_at || b.created_at || "") || 0;
      return bTs - aTs;
    });
    const out: string[] = [];
    const seen = new Set<string>();
    for (const run of sorted) {
      const id = run.run_id.trim();
      if (id && !seen.has(id)) {
        seen.add(id);
        out.push(id);
      }
    }
    return out;
  };

  if (threadId) {
    const exactMatches = orchRuns.filter((run) => {
      const titleThreadId = extractOrchestratorThreadId(run.title);
      const matchesThread =
        titleThreadId === threadId || (run.title ?? "").includes(threadId);
      if (!matchesThread) return false;
      return (
        alreadyDispatched.has(run.run_id) ||
        !createdAt ||
        isTimestampAtOrAfter(run.updated_at || run.created_at, createdAt)
      );
    });
    if (exactMatches.length > 0) {
      return sortMatches(exactMatches);
    }
  }

  if (projectSlug) {
    const projectMatches = orchRuns.filter((run) => {
      if (!ACTIVE_PROJECTION_STATUSES.has((run.status ?? "").toLowerCase())) {
        return false;
      }
      const wsName = (run.workspace_name ?? "").trim().toLowerCase();
      if (wsName !== projectSlug) return false;
      const titleThreadId = extractOrchestratorThreadId(run.title);
      if (threadId && titleThreadId && titleThreadId !== threadId) {
        return false;
      }
      return (
        alreadyDispatched.has(run.run_id) ||
        !createdAt ||
        isTimestampAtOrAfter(run.updated_at || run.created_at, createdAt)
      );
    });
    if (projectMatches.length > 0) {
      return sortMatches(projectMatches);
    }
  }

  return [];
}

/**
 * Merge persisted `dispatched_run_ids` (oldest -> newest) with dynamically
 * matched `orch-*` run IDs (most-relevant first) into a single oldest -> newest
 * list so tail-to-head scanners always encounter the most relevant `orch-*` first.
 */
export function mergeDelegationRunIds(
  dispatchedRunIds: readonly string[] | null | undefined,
  matchedOrchRunIdsNewestFirst: readonly string[] | null | undefined,
): string[] {
  const matchedOldestFirst = [...(matchedOrchRunIdsNewestFirst ?? [])]
    .map((id) => id.trim())
    .filter(Boolean)
    .reverse();
  const matchedSet = new Set(matchedOldestFirst);
  const out: string[] = [];
  const seen = new Set<string>();

  for (const raw of dispatchedRunIds ?? []) {
    const id = raw.trim();
    if (!id || seen.has(id) || matchedSet.has(id)) continue;
    seen.add(id);
    out.push(id);
  }
  for (const id of matchedOldestFirst) {
    if (!seen.has(id)) {
      seen.add(id);
      out.push(id);
    }
  }
  return out;
}

export type HandoffDetailTarget =
  | { kind: "run"; runId: string }
  | { kind: "runs"; projectSlug?: string };

const ACTIVE_WORKER_STATUSES = new Set([
  "created",
  "queued",
  "pending",
  "spawning",
  "running",
]);

function hasActiveHermesWorker(proj: RunProjection | null | undefined): boolean {
  return (proj?.hermes_workers ?? []).some((w) =>
    ACTIVE_WORKER_STATUSES.has((w.status ?? "").toLowerCase()),
  );
}

function isOrchProjection(
  proj: RunProjection | null | undefined,
  runId?: string,
): boolean {
  const id = runId ?? proj?.run_id ?? "";
  return proj?.workflow_name === "hermes_orchestrator" || id.startsWith("orch-");
}

function isProjectionActivelyExecuting(
  proj: RunProjection | null | undefined,
  runId?: string,
): boolean {
  if (!proj) return false;
  const postDagStatus = (proj.post_dag?.status ?? "").toLowerCase();
  if (postDagStatus === "verifying" || postDagStatus === "repairing") {
    return true;
  }
  const rawStatus = (proj.status ?? "").toLowerCase();
  const hasActiveWorker = hasActiveHermesWorker(proj);
  if (isOrchProjection(proj, runId)) {
    const totalWorkers = proj.hermes_workers?.length ?? 0;
    if (totalWorkers > 0) {
      return hasActiveWorker;
    }
    return ACTIVE_PROJECTION_STATUSES.has(rawStatus);
  }
  return ACTIVE_PROJECTION_STATUSES.has(rawStatus) || hasActiveWorker;
}

/**
 * Resolve the primary drill-down navigation target for `ZeusHandoffExecutionCard`.
 * Prefers the currently active projection (whether `orch-*` or an active workflow
 * run), then falls back to an `orch-*` run ID, latest dispatched run, escalation
 * run, or project Runs index.
 */
export function resolveHandoffDetailTarget(args: {
  delegation?: ZeusDelegationView | null;
  escalation?: EscalationView | null;
  projection?: RunProjection | null;
  resolvedRunIds?: readonly string[];
}): HandoffDetailTarget | null {
  const { delegation, escalation, projection, resolvedRunIds } = args;
  const projRunId = projection?.run_id?.trim() || "";
  if (projRunId && isProjectionActivelyExecuting(projection, projRunId)) {
    return { kind: "run", runId: projRunId };
  }

  const orderedIds: string[] = [];
  const seen = new Set<string>();
  const pushNewestFirst = (list: readonly string[] | null | undefined) => {
    if (!list) return;
    for (let i = list.length - 1; i >= 0; i -= 1) {
      const id = list[i]?.trim();
      if (id && !seen.has(id)) {
        seen.add(id);
        orderedIds.push(id);
      }
    }
  };
  pushNewestFirst(resolvedRunIds);
  pushNewestFirst(delegation?.dispatched_run_ids);

  const orchId = orderedIds.find((id) => id.startsWith("orch-"));
  if (orchId) {
    return { kind: "run", runId: orchId };
  }
  if (projRunId) {
    return { kind: "run", runId: projRunId };
  }
  if (orderedIds.length > 0) {
    return { kind: "run", runId: orderedIds[0] };
  }
  const escRunId = escalation?.run_id?.trim();
  if (escRunId) {
    return { kind: "run", runId: escRunId };
  }
  const slug =
    delegation?.project_slug?.trim() || escalation?.project_slug?.trim() || "";
  if (slug) {
    return { kind: "runs", projectSlug: slug };
  }
  return null;
}

/**
 * Pick the most relevant RunProjection for a delegation/escalation across
 * multi-run handoffs (e.g. `[run_align (completed), run_impl (running)]`).
 * Scans `dispatched_run_ids` newest-first (tail to head), falling back to
 * `fallbackRunId` last, and prefers an actively running `hermes_orchestrator`
 * run or one carrying live active `hermes_workers` / active `post_dag` over an
 * older stage run or finished explorer `orch-*`.
 */
export function selectActiveProjectionForDelegation(
  dispatchedRunIds: readonly string[],
  fallbackRunId: string | null | undefined,
  projectionsByRunId: Readonly<Record<string, RunProjection>>,
): RunProjection | null {
  const orderedIds: string[] = [];
  const seen = new Set<string>();
  for (let i = dispatchedRunIds.length - 1; i >= 0; i -= 1) {
    const id = dispatchedRunIds[i]?.trim();
    if (id && !seen.has(id)) {
      seen.add(id);
      orderedIds.push(id);
    }
  }
  const fb = fallbackRunId?.trim();
  if (fb && !seen.has(fb)) {
    seen.add(fb);
    orderedIds.push(fb);
  }

  let activeOrch: RunProjection | null = null;
  let activeAny: RunProjection | null = null;
  let anyOrch: RunProjection | null = null;
  let bestFallback: RunProjection | null = null;

  for (const id of orderedIds) {
    const proj = projectionsByRunId[id];
    if (!proj) continue;
    if (!bestFallback) bestFallback = proj;
    const isOrch = isOrchProjection(proj, id);
    const isActive = isProjectionActivelyExecuting(proj, id);

    if (isOrch && isActive && !activeOrch) {
      activeOrch = proj;
    } else if (isActive && !activeAny) {
      activeAny = proj;
    } else if (isOrch && !anyOrch) {
      anyOrch = proj;
    }
  }
  return activeOrch ?? activeAny ?? anyOrch ?? bestFallback;
}

function detectProjectionPhase(
  projection: RunProjection | null | undefined,
  delegation: ZeusDelegationView | null | undefined,
): HandoffPhaseKind | null {
  const rawRunStatus = (projection?.status ?? "").toLowerCase();
  const postDagStatus = (projection?.post_dag?.status ?? "").toLowerCase();
  const delegationActive = Boolean(
    delegation && ACTIVE_DELEGATION_STATUSES.has(delegation.status),
  );
  const projectionActivelyExecuting = isProjectionActivelyExecuting(projection);

  if (postDagStatus === "repairing" || rawRunStatus === "repairing") {
    return "repairing";
  }
  if (postDagStatus === "verifying" || rawRunStatus === "verifying") {
    return "verifying";
  }
  const verifyStage = (projection?.stage_pipeline ?? []).find(
    (st) => st.id === "verify" || st.id === "verification",
  );
  if (verifyStage && verifyStage.status === "active") {
    return "verifying";
  }
  const orchIdleWithStatus =
    isOrchProjection(projection) && !projectionActivelyExecuting && !delegationActive;
  if ((rawRunStatus === "executing" || rawRunStatus === "running") && !orchIdleWithStatus) {
    return "executing";
  }
  if (rawRunStatus === "completed" || delegation?.status === "completed") {
    // Never let an older completed Stage-1 run mark an actively running handoff as completed.
    if (delegationActive || projectionActivelyExecuting) {
      return null;
    }
    return "completed";
  }
  if (rawRunStatus === "failed" || delegation?.status === "failed") {
    if (delegationActive || projectionActivelyExecuting) {
      return null;
    }
    return "failed";
  }
  if (rawRunStatus === "executing" || rawRunStatus === "running") {
    return "executing";
  }
  return null;
}

const DELEGATION_WORKER_CLOCK_SKEW_MS = 5_000;

function parseIsoTimestampMs(raw: string | null | undefined): number | null {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) return null;
  const ms = Date.parse(trimmed);
  return Number.isFinite(ms) ? ms : null;
}

/**
 * Scope `projection.hermes_workers` on a long-lived shared `orch-*` run to the
 * current delegation turn so earlier-round historical workers do not flood the
 * L0 execution card or inflate its counts.
 *
 * Matching precedence:
 * 1. Always keep any actively `running` worker.
 * 2. Prefer exact `worker.delegation_id === delegation.delegation_id` when both
 *    identifiers are present.
 * 3. Fall back to timestamp window (`workerStartMs >= delegationStartMs - 5000`)
 *    for legacy rows without `delegation_id`.
 * 4. Safely keep workers that lack parseable timestamps.
 */
export function filterHermesWorkersForDelegation(
  rawWorkers: readonly HermesWorkerView[],
  delegation?: ZeusDelegationView | null,
  escalation?: EscalationView | null,
): ScopedHermesWorkersResult {
  if (rawWorkers.length === 0 || (!delegation && !escalation)) {
    return { workers: [...rawWorkers], hiddenHistoricalCount: 0 };
  }

  const delegationId =
    delegation?.delegation_id?.trim() ||
    escalation?.delegation_id?.trim() ||
    "";
  let delegationStartMs =
    parseIsoTimestampMs(delegation?.created_at) ??
    parseIsoTimestampMs(escalation?.created_at) ??
    parseIsoTimestampMs(escalation?.updated_at) ??
    parseIsoTimestampMs(delegation?.updated_at);

  if (delegationStartMs !== null) {
    for (const worker of rawWorkers) {
      const status = (worker.status ?? "").trim().toLowerCase();
      if (status !== "running") continue;
      const workerDelegationId = (worker.delegation_id ?? "").trim();
      if (workerDelegationId && delegationId && workerDelegationId !== delegationId) {
        continue;
      }
      const workerStartMs =
        parseIsoTimestampMs(worker.started_at) ??
        parseIsoTimestampMs(worker.updated_at);
      if (workerStartMs !== null && workerStartMs < delegationStartMs) {
        delegationStartMs = workerStartMs;
      }
    }
  }

  const scoped: HermesWorkerView[] = [];
  for (const worker of rawWorkers) {
    const status = (worker.status ?? "").trim().toLowerCase();
    if (status === "running") {
      scoped.push(worker);
      continue;
    }

    const workerDelegationId = (worker.delegation_id ?? "").trim();
    if (workerDelegationId && delegationId) {
      if (workerDelegationId === delegationId) {
        scoped.push(worker);
      }
      continue;
    }

    if (delegationStartMs !== null) {
      const workerStartMs =
        parseIsoTimestampMs(worker.started_at) ??
        parseIsoTimestampMs(worker.updated_at);
      if (workerStartMs === null) {
        scoped.push(worker);
      } else if (
        workerStartMs >=
        delegationStartMs - DELEGATION_WORKER_CLOCK_SKEW_MS
      ) {
        scoped.push(worker);
      }
      continue;
    }

    scoped.push(worker);
  }

  return {
    workers: scoped,
    hiddenHistoricalCount: Math.max(0, rawWorkers.length - scoped.length),
  };
}

/**
 * Derive the continuous trust-flow execution handoff view model from
 * escalation ruling, delegation summary, live run projection (`hermes_workers`,
 * `post_dag`, `stage_pipeline`), and optional latest verification receipt.
 */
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
  const {
    workers: scopedRawWorkers,
    hiddenHistoricalCount: hiddenHistoricalWorkerCount,
  } = filterHermesWorkersForDelegation(rawWorkers, args.delegation, args.escalation);
  const workers = scopedRawWorkers.map((w) => summarizeWorkerRow(w, nowMs, t));

  const runningWorkers = workers.filter((w) => w.status === "running").length;
  const completedWorkers = workers.filter((w) => w.status === "completed").length;
  const failedWorkers = workers.filter(
    (w) => w.status === "failed" || w.status === "timed_out",
  ).length;
  const cancelledWorkers = workers.filter((w) => w.status === "cancelled").length;
  const queuedWorkers = workers.filter(
    (w) =>
      w.status !== "running" &&
      w.status !== "completed" &&
      w.status !== "failed" &&
      w.status !== "timed_out" &&
      w.status !== "cancelled",
  ).length;

  const hasRunningVerifierWorker = workers.some(
    (w) => w.role === "verifier" && w.status === "running",
  );
  const hasVerifierWorker = workers.some((w) => w.role === "verifier");
  const hasVerificationReceipt = Boolean(args.latestReceipt);
  const hasActiveWorker = scopedRawWorkers.some((w) =>
    ACTIVE_WORKER_STATUSES.has((w.status ?? "").toLowerCase()),
  );
  const receiptGreenPassed = Boolean(
    args.latestReceipt && resolveVerdictPresentation(args.latestReceipt, t).isGreenAllowed,
  );

  const detectedPhase = detectProjectionPhase(args.projection, args.delegation);
  const isTerminalDetected = detectedPhase === "completed" || detectedPhase === "failed";
  const isPostDagActive = detectedPhase === "repairing" || detectedPhase === "verifying";
  const allowTextPhaseInference =
    !isTerminalDetected && !(receiptGreenPassed && !hasActiveWorker && !isPostDagActive);
  const summaryText = (args.delegation?.summary ?? "").trim();
  const mentionsVerifying =
    allowTextPhaseInference && /独立验货|实机验货|verifying/i.test(summaryText);
  const mentionsRepairing =
    allowTextPhaseInference && /红牌|定向修复|repairing/i.test(summaryText);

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
    detectedPhase === "executing" ||
    detectedPhase === "verifying" ||
    detectedPhase === "repairing" ||
    mentionsVerifying ||
    mentionsRepairing;

  const maxRounds = args.latestReceipt?.max_rounds ?? MAX_REPAIR_ROUNDS_FALLBACK;
  const postDagRounds = args.projection?.post_dag?.rounds ?? [];
  const latestReportedRound = [...postDagRounds]
    .reverse()
    .find((row) => typeof row.reported_round === "number" && row.reported_round > 0)
    ?.reported_round;
  const repairEntryCount = postDagRounds.filter((row) => row.phase === "repair").length;
  const rawRound =
    latestReportedRound ||
    repairEntryCount ||
    args.latestReceipt?.round_index ||
    1;
  const roundIndex = Math.max(1, Math.min(rawRound, maxRounds));

  let phase: HandoffPhaseKind;
  if (detectedPhase === "repairing" || mentionsRepairing) {
    phase = "repairing";
  } else if (detectedPhase === "verifying" || mentionsVerifying || hasRunningVerifierWorker) {
    phase = "verifying";
  } else if (
    detectedPhase === "completed" ||
    (receiptGreenPassed && !hasActiveWorker && detectedPhase !== "failed")
  ) {
    phase = "completed";
  } else if (detectedPhase === "failed") {
    phase = "failed";
  } else if (scopedRawWorkers.length > 0 || detectedPhase === "executing") {
    phase = "executing";
  } else {
    phase = "handoff_preparing";
  }

  const workerCounts = {
    totalWorkers: workers.length,
    runningWorkers,
    completedWorkers,
    failedWorkers,
    cancelledWorkers,
    queuedWorkers,
    hiddenHistoricalWorkerCount,
    workers,
  };

  if (phase === "verifying") {
    return {
      isHermesFlow,
      isSpecHandoff,
      phase,
      phaseBadge: t("独立验货中"),
      headline: t("独立验货员实机验货中"),
      subcopy: t("正在按冻结验货单与隐蔽保底用例真跑验收，并自动采集截图与脱敏日志证据包。"),
      activeStepIndex: 1,
      roundIndex,
      maxRounds,
      ...workerCounts,
    };
  }

  if (phase === "repairing") {
    return {
      isHermesFlow,
      isSpecHandoff,
      phase,
      phaseBadge: t("第 {round}/{max} 轮定向修复", { round: roundIndex, max: maxRounds }),
      headline: t("发现红牌问题，正在第 {round}/{max} 轮定向修复", {
        round: roundIndex,
        max: maxRounds,
      }),
      subcopy: t("Hermes 正在针对红牌发现项实施定点修复，修复后将由独立验货员再次实机复验。"),
      activeStepIndex: 1,
      roundIndex,
      maxRounds,
      ...workerCounts,
    };
  }

  if (phase === "completed") {
    const useSpecCompletedCopy = isSpecHandoff || hasVerificationReceipt;
    return {
      isHermesFlow,
      isSpecHandoff,
      phase,
      phaseBadge: useSpecCompletedCopy ? t("交货阶段完成") : t("执行阶段完成"),
      headline: useSpecCompletedCopy
        ? t("Hermes 实现与独立验货流程已结束")
        : t("Hermes 编排执行已结束"),
      subcopy: useSpecCompletedCopy
        ? t("请在下方 L0 交货验货卡核对裁决结果并查阅完整证据包。")
        : t("本轮执行单元已收敛，可点击「查看编排详情 ↗」查阅完整过程与产出。"),
      activeStepIndex: 2,
      roundIndex,
      maxRounds,
      ...workerCounts,
    };
  }

  if (phase === "failed") {
    return {
      isHermesFlow,
      isSpecHandoff,
      phase,
      phaseBadge: t("执行受阻"),
      headline: isSpecHandoff
        ? t("Hermes 执行或验货流程异常中断")
        : t("Hermes 编排执行异常中断"),
      subcopy:
        summaryText ||
        (isSpecHandoff
          ? t("请查看下方验货回执或运行详情定位阻塞原因。")
          : t("请点击「查看编排详情 ↗」定位阻塞原因。")),
      activeStepIndex: 1,
      roundIndex,
      maxRounds,
      ...workerCounts,
    };
  }

  // `handoff_preparing` or `executing`: highlight verification step once a
  // round receipt or verifier worker exists (e.g. Round 2 rework after Round 1).
  const liveHeadline =
    summaryText ||
    (isSpecHandoff
      ? t("已冻结验货单，Hermes 正在编排实现")
      : t("Hermes 正在编排执行"));
  return {
    isHermesFlow,
    isSpecHandoff,
    phase,
    phaseBadge: isSpecHandoff
      ? scopedRawWorkers.length > 0
        ? t("Hermes 实现中")
        : t("已交棒 Hermes")
      : scopedRawWorkers.length > 0
        ? t("Hermes 执行中")
        : t("已派发 Hermes"),
    headline: liveHeadline,
    subcopy: isSpecHandoff
      ? t(
          "已确认验货单并交棒给 Hermes 开始实现，完成后将由独立验货员真跑验收并出具证据包。",
        )
      : t("正在按当前指令拆解并派发执行单元，过程与结果可随时查看详情。"),
    activeStepIndex: hasVerificationReceipt || hasVerifierWorker ? 1 : 0,
    roundIndex,
    maxRounds,
    ...workerCounts,
  };
}

/**
 * Find the latest verification receipt matching one of the delegation's
 * dispatched run IDs.
 */
export function matchLatestReceiptForRunIds(
  receipts: readonly VerificationReceiptView[],
  runIds: readonly string[],
): VerificationReceiptView | null {
  if (receipts.length === 0 || runIds.length === 0) return null;
  const runSet = new Set(runIds);
  for (const receipt of receipts) {
    if (runSet.has(receipt.run_id)) {
      return receipt;
    }
  }
  return null;
}

/**
 * Deduplicate project receipts to the newest receipt per `run_id` while
 * excluding any `receipt_id` already rendered inline on a delegation card.
 */
export function pickUnattachedProjectReceipts(
  receipts: readonly VerificationReceiptView[],
  renderedReceiptIds: ReadonlySet<string>,
  maxCount = 2,
): VerificationReceiptView[] {
  const seenRuns = new Set<string>();
  const picked: VerificationReceiptView[] = [];
  for (const receipt of receipts) {
    if (renderedReceiptIds.has(receipt.receipt_id)) {
      seenRuns.add(receipt.run_id);
      continue;
    }
    if (seenRuns.has(receipt.run_id)) continue;
    seenRuns.add(receipt.run_id);
    picked.push(receipt);
    if (picked.length >= maxCount) break;
  }
  return picked;
}

export function findMatchingArtifactByUrl(
  receipt: VerificationReceiptView,
  evidenceUrl: string | null | undefined,
): VerificationArtifactItem | null {
  if (!evidenceUrl) return null;
  const { screenshots, textArtifacts } = partitionVerificationArtifacts(receipt);
  for (const item of [...screenshots, ...textArtifacts]) {
    if (item.url === evidenceUrl) return item;
  }
  return null;
}

export function collectAllFindings(
  receipt: VerificationReceiptView,
): VerificationFindingSummary[] {
  return [
    ...(receipt.blocking_findings ?? []),
    ...(receipt.advisory_findings ?? []),
  ];
}

export interface ChapterTrustFlowInput {
  delegations?: readonly ZeusDelegationView[];
  escalations?: readonly EscalationView[];
  messages?: readonly { project_slug?: string | null }[];
}

export interface ChapterReceiptOwnershipPlan {
  /** Receipt assigned to render inline beneath a specific delegation capsule. */
  receiptByDelegationId: Map<string, VerificationReceiptView>;
  /** Receipt assigned to render inline beneath a specific resolved escalation card. */
  receiptByEscalationId: Map<string, VerificationReceiptView>;
  /** Unattached project receipts rendered once at the project's last visible chapter. */
  unattachedReceiptsByChapterIdx: Map<number, VerificationReceiptView[]>;
  /** All receipt IDs accounted for across visible chapters (guaranteed unique). */
  assignedReceiptIds: Set<string>;
}

/**
 * Deterministic cross-chapter planner guaranteeing:
 * 1. Every `VerificationReceiptView` renders at most ONCE across all visible chapters.
 * 2. When a delegation has a latest resolved escalation (`user_resolved` / `applied`)
 *    in the chapter, that escalation owns the continuous trust slot (both handoff card
 *    and subsequent L0 receipt card) so the receipt replaces the handoff card in place
 *    instead of jumping back to the top delegation capsule.
 * 3. Unattached project receipts render only at the bottom of the last visible chapter
 *    referencing that `project_slug`, after excluding all globally attached receipts.
 */
export function planChapterReceiptOwnership(
  chapters: readonly ChapterTrustFlowInput[],
  receiptsByProject: Readonly<Record<string, readonly VerificationReceiptView[]>>,
  maxUnattachedPerProject = 2,
): ChapterReceiptOwnershipPlan {
  const receiptByDelegationId = new Map<string, VerificationReceiptView>();
  const receiptByEscalationId = new Map<string, VerificationReceiptView>();
  const unattachedReceiptsByChapterIdx = new Map<number, VerificationReceiptView[]>();
  const assignedReceiptIds = new Set<string>();
  const lastChapterIdxByProjectSlug = new Map<string, number>();

  // Pass 1: assign attached receipts across all chapters before computing unattached ones.
  chapters.forEach((chapter, chapterIdx) => {
    const delegations = chapter.delegations ?? [];
    const escalations = chapter.escalations ?? [];
    const delegationById = new Map<string, ZeusDelegationView>();

    for (const del of delegations) {
      delegationById.set(del.delegation_id, del);
      if (del.project_slug) {
        lastChapterIdxByProjectSlug.set(del.project_slug, chapterIdx);
      }
    }
    for (const esc of escalations) {
      if (esc.project_slug) {
        lastChapterIdxByProjectSlug.set(esc.project_slug, chapterIdx);
      }
    }
    for (const msg of chapter.messages ?? []) {
      if (msg.project_slug) {
        lastChapterIdxByProjectSlug.set(msg.project_slug, chapterIdx);
      }
    }

    // Latest resolved escalation per delegation owns the inline receipt slot in this chapter.
    const latestResolvedEscByDelegation = new Map<string, EscalationView>();
    for (const esc of escalations) {
      if (
        esc.delegation_id &&
        (esc.status === "user_resolved" || esc.status === "applied")
      ) {
        latestResolvedEscByDelegation.set(esc.delegation_id, esc);
      }
    }

    for (const del of delegations) {
      const slug = del.project_slug ?? "";
      const projectReceipts = slug ? receiptsByProject[slug] ?? [] : [];
      const ownerEsc = latestResolvedEscByDelegation.get(del.delegation_id) ?? null;
      const runIds = [
        ...(del.dispatched_run_ids ?? []),
        ...(ownerEsc?.run_id ? [ownerEsc.run_id] : []),
      ];
      const matched = matchLatestReceiptForRunIds(projectReceipts, runIds);
      if (!matched || assignedReceiptIds.has(matched.receipt_id)) continue;

      assignedReceiptIds.add(matched.receipt_id);
      if (ownerEsc) {
        receiptByEscalationId.set(ownerEsc.escalation_id, matched);
      } else {
        receiptByDelegationId.set(del.delegation_id, matched);
      }
    }

    // Also handle standalone resolved escalations without a matching delegation in the chapter.
    for (const esc of escalations) {
      if (esc.status !== "user_resolved" && esc.status !== "applied") continue;
      if (receiptByEscalationId.has(esc.escalation_id)) continue;
      const linked = esc.delegation_id
        ? delegationById.get(esc.delegation_id) ?? null
        : null;
      if (linked) continue;
      const slug = esc.project_slug ?? "";
      const projectReceipts = slug ? receiptsByProject[slug] ?? [] : [];
      const runIds = esc.run_id ? [esc.run_id] : [];
      const matched = matchLatestReceiptForRunIds(projectReceipts, runIds);
      if (!matched || assignedReceiptIds.has(matched.receipt_id)) continue;

      assignedReceiptIds.add(matched.receipt_id);
      receiptByEscalationId.set(esc.escalation_id, matched);
    }
  });

  // Pass 2: place unattached project receipts strictly once at each project's last visible chapter.
  for (const [slug, lastIdx] of lastChapterIdxByProjectSlug.entries()) {
    const projectReceipts = receiptsByProject[slug] ?? [];
    const picked = pickUnattachedProjectReceipts(
      projectReceipts,
      assignedReceiptIds,
      maxUnattachedPerProject,
    );
    if (picked.length === 0) continue;
    const bucket = unattachedReceiptsByChapterIdx.get(lastIdx) ?? [];
    for (const receipt of picked) {
      assignedReceiptIds.add(receipt.receipt_id);
      bucket.push(receipt);
    }
    unattachedReceiptsByChapterIdx.set(lastIdx, bucket);
  }

  return {
    receiptByDelegationId,
    receiptByEscalationId,
    unattachedReceiptsByChapterIdx,
    assignedReceiptIds,
  };
}

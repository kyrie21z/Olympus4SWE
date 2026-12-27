import type {
  EscalationView,
  VerificationArtifactItem,
  VerificationFindingSummary,
  VerificationReceiptItemSummary,
  VerificationReceiptView,
  ZeusDelegationView,
} from "../api/zeusClient";
import type { HermesWorkerView, RunProjection } from "../api/types";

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
  workers: HandoffWorkerRow[];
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
  const blocking = receipt.blocking_count ?? receipt.blocking_findings?.length ?? 0;
  const advisory = receipt.advisory_count ?? receipt.advisory_findings?.length ?? 0;
  const unverified = receipt.unverified_count ?? receipt.acceptance_unverified ?? 0;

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
  const status = worker.status || "queued";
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

function detectProjectionPhase(
  projection: RunProjection | null | undefined,
  delegation: ZeusDelegationView | null | undefined,
): HandoffPhaseKind | null {
  const rawRunStatus = (projection?.status ?? "").toLowerCase();
  const postDagStatus = (projection?.post_dag?.status ?? "").toLowerCase();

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
  if (rawRunStatus === "executing" || rawRunStatus === "running") {
    return "executing";
  }
  if (rawRunStatus === "completed" || delegation?.status === "completed") {
    return "completed";
  }
  if (rawRunStatus === "failed" || delegation?.status === "failed") {
    return "failed";
  }
  return null;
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
  const workers = rawWorkers.map((w) => summarizeWorkerRow(w, nowMs, t));

  const runningWorkers = workers.filter((w) => w.status === "running").length;
  const completedWorkers = workers.filter((w) => w.status === "completed").length;
  const failedWorkers = workers.filter(
    (w) => w.status === "failed" || w.status === "timed_out",
  ).length;

  const detectedPhase = detectProjectionPhase(args.projection, args.delegation);
  const summaryText = (args.delegation?.summary ?? "").trim();
  const mentionsVerifying = /独立验货|实机验货|verifying/i.test(summaryText);
  const mentionsRepairing = /红牌|定向修复|repairing/i.test(summaryText);

  const isHermesFlow =
    action === "handoff_hermes" ||
    rawWorkers.length > 0 ||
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
  } else if (detectedPhase === "verifying" || mentionsVerifying) {
    phase = "verifying";
  } else if (detectedPhase === "completed") {
    phase = "completed";
  } else if (detectedPhase === "failed") {
    phase = "failed";
  } else if (rawWorkers.length > 0 || detectedPhase === "executing") {
    phase = "executing";
  } else {
    phase = "handoff_preparing";
  }

  if (phase === "verifying") {
    return {
      isHermesFlow,
      phase,
      phaseBadge: t("独立验货中"),
      headline: t("独立验货员实机验货中"),
      subcopy: t("正在按冻结验货单与隐蔽保底用例真跑验收，并自动采集截图与脱敏日志证据包。"),
      activeStepIndex: 1,
      roundIndex,
      maxRounds,
      totalWorkers: workers.length,
      runningWorkers,
      completedWorkers,
      failedWorkers,
      workers,
    };
  }

  if (phase === "repairing") {
    return {
      isHermesFlow,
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
      totalWorkers: workers.length,
      runningWorkers,
      completedWorkers,
      failedWorkers,
      workers,
    };
  }

  if (phase === "completed") {
    return {
      isHermesFlow,
      phase,
      phaseBadge: t("交货阶段完成"),
      headline: t("Hermes 实现与独立验货流程已结束"),
      subcopy: t("请在下方 L0 交货验货卡核对裁决结果并查阅完整证据包。"),
      activeStepIndex: 2,
      roundIndex,
      maxRounds,
      totalWorkers: workers.length,
      runningWorkers,
      completedWorkers,
      failedWorkers,
      workers,
    };
  }

  if (phase === "failed") {
    return {
      isHermesFlow,
      phase,
      phaseBadge: t("执行受阻"),
      headline: t("Hermes 执行或验货流程异常中断"),
      subcopy: summaryText || t("请查看下方验货回执或运行详情定位阻塞原因。"),
      activeStepIndex: 1,
      roundIndex,
      maxRounds,
      totalWorkers: workers.length,
      runningWorkers,
      completedWorkers,
      failedWorkers,
      workers,
    };
  }

  // `handoff_preparing` or `executing`
  const liveHeadline =
    summaryText || t("已冻结验货单，Hermes 正在编排实现");
  return {
    isHermesFlow,
    phase,
    phaseBadge: rawWorkers.length > 0 ? t("Hermes 实现中") : t("已交棒 Hermes"),
    headline: liveHeadline,
    subcopy: t(
      "已确认验货单并交棒给 Hermes 开始实现，完成后将由独立验货员真跑验收并出具证据包。",
    ),
    activeStepIndex: 0,
    roundIndex,
    maxRounds,
    totalWorkers: workers.length,
    runningWorkers,
    completedWorkers,
    failedWorkers,
    workers,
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

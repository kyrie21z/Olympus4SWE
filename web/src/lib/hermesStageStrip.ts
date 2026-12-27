/*
 * Pure presentation helpers for Hermes orchestration detail view:
 * 1. Derives a live Hermes-native 3-stage header strip (Dispatch -> Workers -> Verify)
 *    so `hermes_orchestrator` runs never display 5 unstarted SDLC stage clocks.
 * 2. Deduplicates repeated `worker_id` / `worktree_label` badges on worker cards.
 */
import type { HermesWorkerView, RunProjection } from "../api/types";

export interface HeaderStageItem {
  id: string;
  label: string;
  status: string;
}

export interface HeaderStagePipeline {
  mode: "hermes" | "sdlc";
  stages: HeaderStageItem[];
}

export function isHermesOrchestratorProjection(
  projection: RunProjection | null | undefined,
): boolean {
  if (!projection) return false;
  return projection.workflow_name === "hermes_orchestrator";
}

/**
 * Resolve the header stage strip for the current run projection.
 * For `hermes_orchestrator`, maps live workers, post-DAG verification, and
 * run status onto a 3-stage Hermes-native strip instead of 5 pending SDLC stages.
 */
export function resolveHeaderStagePipeline(
  projection: RunProjection | null | undefined,
): HeaderStagePipeline {
  if (!projection) {
    return { mode: "sdlc", stages: [] };
  }
  if (!isHermesOrchestratorProjection(projection)) {
    return {
      mode: "sdlc",
      stages: (projection.stage_pipeline ?? []).map((stage) => ({
        id: stage.id,
        label: stage.label,
        status: stage.status,
      })),
    };
  }

  const workers = projection.hermes_workers ?? [];
  const runStatus = (projection.status ?? "").toLowerCase();
  const postDagStatus = (projection.post_dag?.status ?? "").toLowerCase();

  const verifierWorkers = workers.filter((w) => w.role === "verifier");
  const implWorkers = workers.filter((w) => w.role !== "verifier");
  const effectiveImplWorkers = implWorkers.length > 0 ? implWorkers : workers;

  const isActiveWorker = (w: HermesWorkerView) =>
    w.status === "running" || w.status === "queued";
  const isBlockedWorker = (w: HermesWorkerView) =>
    w.status === "failed" || w.status === "timed_out" || w.status === "cancelled";

  // Stage 1: Hermes Dispatch
  let dispatchStatus: string;
  if (workers.length > 0 || runStatus === "completed") {
    dispatchStatus = "done";
  } else if (runStatus === "failed" || runStatus === "cancelled") {
    dispatchStatus = "blocked";
  } else if (runStatus === "running" || runStatus === "executing" || runStatus === "paused") {
    dispatchStatus = "active";
  } else {
    dispatchStatus = "pending";
  }

  // Stage 2: Worker Execution
  let implStatus: string;
  if (effectiveImplWorkers.some(isActiveWorker)) {
    implStatus = "active";
  } else if (
    runStatus === "completed" ||
    (effectiveImplWorkers.length > 0 &&
      effectiveImplWorkers.every((w) => w.status === "completed")) ||
    (effectiveImplWorkers.length > 0 &&
      effectiveImplWorkers.some((w) => w.status === "completed") &&
      verifierWorkers.length > 0)
  ) {
    implStatus = "done";
  } else if (
    effectiveImplWorkers.some(isBlockedWorker) ||
    runStatus === "failed" ||
    runStatus === "cancelled"
  ) {
    implStatus = "blocked";
  } else if (runStatus === "running" && workers.length > 0) {
    implStatus = "active";
  } else {
    implStatus = "pending";
  }

  // Stage 3: Independent Verification
  let verifyStatus: string;
  const deliveryFailed = (projection.delivery_acceptance?.counts.failed ?? 0) > 0;
  const deliveryPassed =
    projection.delivery_acceptance?.product_verification?.passed === true;

  if (verifierWorkers.some(isActiveWorker) || postDagStatus === "verifying") {
    verifyStatus = "active";
  } else if (
    verifierWorkers.some(isBlockedWorker) ||
    postDagStatus === "repairing" ||
    deliveryFailed
  ) {
    verifyStatus = "blocked";
  } else if (
    verifierWorkers.some((w) => w.status === "completed") ||
    runStatus === "completed" ||
    deliveryPassed
  ) {
    verifyStatus = "done";
  } else {
    verifyStatus = "pending";
  }

  return {
    mode: "hermes",
    stages: [
      { id: "hermes_dispatch", label: "Hermes 派工", status: dispatchStatus },
      { id: "hermes_execute", label: "Worker 实现", status: implStatus },
      { id: "hermes_verify", label: "独立验货", status: verifyStatus },
    ],
  };
}

export interface WorkerCardBadgeVisibility {
  showWorktreeChip: boolean;
  showDetailsWorkerId: boolean;
}

/**
 * Deduplicate repeated `worker_id` display on Hermes worker cards:
 * - Suppress the `worktree_label` chip when it duplicates `worker_id` or `title`
 *   (e.g. sandbox worktrees named after `worker_id`).
 * - Suppress the `<summary>` `worker_id` badge when `title` already equals `worker_id`.
 */
export function resolveWorkerCardBadgeVisibility(
  worker: Pick<HermesWorkerView, "worker_id" | "title" | "worktree_label">,
): WorkerCardBadgeVisibility {
  const workerId = (worker.worker_id ?? "").trim();
  const title = (worker.title ?? "").trim();
  const worktreeLabel = (worker.worktree_label ?? "").trim();

  const showWorktreeChip = Boolean(
    worktreeLabel &&
      worktreeLabel.toLowerCase() !== workerId.toLowerCase() &&
      worktreeLabel.toLowerCase() !== title.toLowerCase(),
  );
  const showDetailsWorkerId = Boolean(
    workerId && workerId.toLowerCase() !== title.toLowerCase(),
  );
  return { showWorktreeChip, showDetailsWorkerId };
}

export type HermesTranslateFn = (
  key: string,
  vars?: Record<string, string | number>,
) => string;

function fallbackTranslate(
  key: string,
  vars?: Record<string, string | number>,
): string {
  if (!vars) return key;
  return key.replace(/\{(\w+)\}/g, (match, k: string) =>
    Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : match,
  );
}

const HERMES_SUMMARY_RUNNING_RE = /^(.+?)\s+运行中$/;
const HERMES_SUMMARY_COMPLETED_RE = /^(.+?)\s+已完成(?:\s*[（(]\s*(\d+)\s*步[）)])?$/;
const HERMES_SUMMARY_FAILED_RE = /^(.+?)\s+失败(?:\s*[（(]\s*(\d+)\s*步[）)])?(?:\s*·\s*(.+))?$/;
const HERMES_SUMMARY_TIMED_OUT_RE = /^(.+?)\s+超时(?:\s*[（(]\s*(\d+)\s*步[）)])?(?:\s*·\s*(.+))?$/;
const HERMES_SUMMARY_CANCELLED_RE = /^(.+?)\s+已取消(?:\s*[（(](.+)[）)])?$/;
const HERMES_SUMMARY_PROMOTED_RE = /^(.+?)\s+变更已合入$/;
const HERMES_SUMMARY_PROMOTION_REJECTED_RE = /^(.+?)\s+合入被拦截$/;
const HERMES_SUMMARY_INTERRUPTED_RE = /^编排已中断\s*[（(](.+)[）)]$/;

/**
 * Localize backend-projected Hermes worker progress summaries (e.g.
 * `ops 已完成（11 步）` or `ops 已完成 (11 步)`) so EN mode renders
 * `ops completed (11 steps)` with zero Chinese mixing.
 */
export function localizeHermesProgressSummary(
  summary: string,
  t: HermesTranslateFn = fallbackTranslate,
): string {
  const trimmed = summary.trim();
  if (!trimmed) return summary;

  let m = HERMES_SUMMARY_RUNNING_RE.exec(trimmed);
  if (m) return t("{role} 运行中", { role: m[1] });

  m = HERMES_SUMMARY_COMPLETED_RE.exec(trimmed);
  if (m) {
    return m[2]
      ? t("{role} 已完成 ({steps} 步)", { role: m[1], steps: m[2] })
      : t("{role} 已完成", { role: m[1] });
  }

  m = HERMES_SUMMARY_FAILED_RE.exec(trimmed);
  if (m) {
    const [, role, steps, reason] = m;
    if (steps && reason) {
      return t("{role} 失败 ({steps} 步) · {reason}", { role, steps, reason });
    }
    if (steps) return t("{role} 失败 ({steps} 步)", { role, steps });
    if (reason) return t("{role} 失败 · {reason}", { role, reason });
    return t("{role} 失败", { role });
  }

  m = HERMES_SUMMARY_TIMED_OUT_RE.exec(trimmed);
  if (m) {
    const [, role, steps, reason] = m;
    if (steps && reason) {
      return t("{role} 超时 ({steps} 步) · {reason}", { role, steps, reason });
    }
    if (steps) return t("{role} 超时 ({steps} 步)", { role, steps });
    if (reason) return t("{role} 超时 · {reason}", { role, reason });
    return t("{role} 超时", { role });
  }

  m = HERMES_SUMMARY_CANCELLED_RE.exec(trimmed);
  if (m) {
    return m[2]
      ? t("{role} 已取消（{reason}）", { role: m[1], reason: m[2] })
      : t("{role} 已取消", { role: m[1] });
  }

  m = HERMES_SUMMARY_PROMOTED_RE.exec(trimmed);
  if (m) return t("{role} 变更已合入", { role: m[1] });

  m = HERMES_SUMMARY_PROMOTION_REJECTED_RE.exec(trimmed);
  if (m) return t("{role} 合入被拦截", { role: m[1] });

  m = HERMES_SUMMARY_INTERRUPTED_RE.exec(trimmed);
  if (m) return t("编排已中断（{reason}）", { reason: m[1] });

  return summary;
}

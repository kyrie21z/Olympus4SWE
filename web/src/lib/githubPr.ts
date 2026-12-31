/*
 * Pure domain logic for Git / PR status formatting, checks grouping,
 * default-branch guardrails, and inline two-step confirmation.
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.).
 */

import type {
  GitHubActionKind,
  ProjectGitHubStatus,
  PullRequestCheckItem,
  PullRequestChecksResponse,
  PullRequestChecksSummary,
  PullRequestSummary,
} from "../api/githubClient";

export type TriggerTone = "ok" | "live" | "warn" | "bad" | "muted";

export type FooterPrimaryAction =
  | "merge_pr"
  | "rerun_failed"
  | "create_pr"
  | "push"
  | "commit"
  | null;

export interface MergeGuardResult {
  readonly allowed: boolean;
  readonly hardBlocked: boolean;
  readonly needsOverride: boolean;
  readonly reason: string | null;
}

export interface TopbarGitSegments {
  readonly branch: string;
  readonly dirtyLabel: string | null;
  readonly syncLabel: string | null;
  readonly prNumberLabel: string | null;
  readonly checksLabel: string | null;
  readonly stateLabel: string | null;
}

export interface ChecksVisibilityPartition {
  readonly attention: readonly PullRequestCheckItem[];
  readonly running: readonly PullRequestCheckItem[];
  readonly completed: readonly PullRequestCheckItem[];
  readonly visibleCompleted: readonly PullRequestCheckItem[];
  readonly hiddenCompletedCount: number;
  readonly hasCompletedToggle: boolean;
}

export interface InlineConfirmState {
  readonly actionId: string | null;
  readonly armedAtMs: number;
}

export const INLINE_CONFIRM_TTL_MS = 5000;

export const EMPTY_INLINE_CONFIRM: InlineConfirmState = {
  actionId: null,
  armedAtMs: 0,
};

/**
 * Port of T3 Code's `requiresDefaultBranchConfirmation`:
 * commits, pushes, and PR creation directly from the default branch require
 * explicit operator confirmation.
 */
export function requiresDefaultBranchConfirmation(
  action: GitHubActionKind,
  isDefaultBranch: boolean,
): boolean {
  if (!isDefaultBranch) return false;
  return action === "commit" || action === "push" || action === "create_pr";
}

export function evaluateMergeGuard(pr: PullRequestSummary | null): MergeGuardResult {
  if (!pr) {
    return {
      allowed: false,
      hardBlocked: true,
      needsOverride: false,
      reason: "当前分支暂无可合并的 PR",
    };
  }
  if (pr.state === "draft" || pr.is_draft) {
    return {
      allowed: false,
      hardBlocked: true,
      needsOverride: false,
      reason: "Draft PR 不允许直接合并",
    };
  }
  if (pr.state !== "open") {
    return {
      allowed: false,
      hardBlocked: true,
      needsOverride: false,
      reason: pr.state === "merged" ? "该 PR 已合并" : "该 PR 已关闭",
    };
  }
  if (pr.mergeable === "CONFLICTING") {
    return {
      allowed: false,
      hardBlocked: true,
      needsOverride: false,
      reason: "存在合并冲突，请先解决冲突",
    };
  }

  const reasons: string[] = [];
  if ((pr.checks_summary?.failed ?? 0) > 0) {
    reasons.push(`${pr.checks_summary?.failed ?? 0} 项 CI 失败`);
  }
  if ((pr.checks_summary?.pending ?? 0) > 0) {
    reasons.push(`${pr.checks_summary?.pending ?? 0} 项 CI 运行中`);
  }
  if (pr.mergeable !== "MERGEABLE") {
    reasons.push("可合并状态计算中");
  }

  if (reasons.length > 0) {
    return {
      allowed: false,
      hardBlocked: false,
      needsOverride: true,
      reason: reasons.join(" · "),
    };
  }

  return {
    allowed: true,
    hardBlocked: false,
    needsOverride: false,
    reason: null,
  };
}

export function resolveTriggerTone(status: ProjectGitHubStatus): TriggerTone {
  const pr = status.current_pr;
  if (pr && status.available) {
    if (pr.state === "merged") return "ok";
    if (pr.state === "closed") return "muted";
    if (pr.mergeable === "CONFLICTING" || (pr.checks_summary?.failed ?? 0) > 0) {
      return "bad";
    }
    if ((pr.checks_summary?.pending ?? 0) > 0) {
      return "live";
    }
    if (pr.state === "draft" || pr.is_draft) {
      return "warn";
    }
    if (pr.mergeable === "MERGEABLE" && (pr.checks_summary?.failed ?? 0) === 0) {
      return "ok";
    }
    return "muted";
  }
  if ((status.dirty_files_count ?? 0) > 0) return "warn";
  if ((status.ahead ?? 0) > 0 || (status.behind ?? 0) > 0) return "live";
  return "muted";
}

export function formatChecksCompact(summary?: PullRequestChecksSummary | null): string {
  if (!summary || (summary.total ?? 0) === 0) {
    return "无 CI";
  }
  const total = summary.total ?? 0;
  const passed = summary.passed ?? 0;
  const failed = summary.failed ?? 0;
  const pending = summary.pending ?? 0;
  if (failed > 0) {
    return `CI ${failed} 失败`;
  }
  if (pending > 0) {
    return `CI ${passed}/${total} 运行中`;
  }
  return `CI ${passed}/${total}`;
}

export function formatMergeabilityLabel(pr: PullRequestSummary): string {
  if (pr.state === "merged") return "已合并";
  if (pr.state === "closed") return "已关闭";
  if (pr.state === "draft" || pr.is_draft) return "Draft";
  if (pr.mergeable === "CONFLICTING") return "有冲突";
  if (pr.mergeable === "MERGEABLE") {
    if ((pr.checks_summary?.failed ?? 0) > 0) return "需修复";
    if ((pr.checks_summary?.pending ?? 0) > 0) return "检查中";
    return "可合并";
  }
  return "检测中";
}

export function formatTopbarSegments(status: ProjectGitHubStatus): TopbarGitSegments {
  const branch = status.branch || "detached";
  const dirty = status.dirty_files_count ?? 0;
  const ahead = status.ahead ?? 0;
  const behind = status.behind ?? 0;

  const dirtyLabel = dirty > 0 ? `${dirty} 改动` : null;
  const syncParts: string[] = [];
  if (ahead > 0) syncParts.push(`↑${ahead}`);
  if (behind > 0) syncParts.push(`↓${behind}`);
  const syncLabel = syncParts.length > 0 ? syncParts.join(" ") : null;

  const pr = status.available ? status.current_pr : null;
  if (!pr) {
    return {
      branch,
      dirtyLabel,
      syncLabel,
      prNumberLabel: null,
      checksLabel: null,
      stateLabel: null,
    };
  }

  return {
    branch,
    dirtyLabel,
    syncLabel,
    prNumberLabel: `#${pr.number}`,
    checksLabel: formatChecksCompact(pr.checks_summary),
    stateLabel: formatMergeabilityLabel(pr),
  };
}

export function partitionChecksVisibility(
  checks: PullRequestChecksResponse,
  showCompleted: boolean,
): ChecksVisibilityPartition {
  const attention = checks.attention ?? [];
  const running = checks.running ?? [];
  const completed = checks.completed ?? [];
  const hasCompletedToggle = completed.length > 0;
  const visibleCompleted = showCompleted ? completed : [];
  return {
    attention,
    running,
    completed,
    visibleCompleted,
    hiddenCompletedCount: showCompleted ? 0 : completed.length,
    hasCompletedToggle,
  };
}

export function resolvePrimaryFooterAction(
  status: ProjectGitHubStatus,
  activePr?: PullRequestSummary | null,
): FooterPrimaryAction {
  const pr = status.available ? (activePr !== undefined ? activePr : status.current_pr) : null;
  if (pr && pr.state === "open") {
    const mergeGuard = evaluateMergeGuard(pr);
    if (mergeGuard.allowed) return "merge_pr";
    if ((pr.checks_summary?.failed ?? 0) > 0) return "rerun_failed";
  }
  if ((status.dirty_files_count ?? 0) > 0) {
    return "commit";
  }
  if (
    status.available &&
    !status.current_pr &&
    status.branch &&
    !status.is_default_branch &&
    ((status.ahead ?? 0) > 0 || !status.has_upstream)
  ) {
    return "create_pr";
  }
  if ((status.ahead ?? 0) > 0 && status.branch) {
    return "push";
  }
  return null;
}

export function formatDurationSeconds(durationMs: number): string {
  const safe = Math.max(0, durationMs);
  if (safe < 1000) {
    return `${(safe / 1000).toFixed(1)}s`;
  }
  return `${(safe / 1000).toFixed(1)}s`;
}

export function armInlineConfirm(actionId: string, nowMs: number): InlineConfirmState {
  return { actionId, armedAtMs: nowMs };
}

export function isInlineConfirmArmed(
  state: InlineConfirmState,
  actionId: string,
  nowMs: number,
  ttlMs: number = INLINE_CONFIRM_TTL_MS,
): boolean {
  if (state.actionId !== actionId) return false;
  return nowMs - state.armedAtMs <= ttlMs;
}

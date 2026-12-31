/*
 * Zero-Pill topbar Git / PR & lazy-loaded CI Checks popover control.
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.):
 * - PullRequestChecksPopover.tsx (lazy fetch on open, 3-group partition, default-collapsed completed)
 * - PullRequestDetailActions.tsx & useInlineActionConfirm (two-step inline confirmation)
 * - GitActionsControl.logic.ts (default-branch write guard)
 *
 * Strictly adheres to DESIGN.md:
 * - Zero-Pill flat borderless trigger (no rounded-full capsules, no pastel washes)
 * - <= 2 nested solid border levels, 95% neutral grayscale, single primary CTA
 * - Single inner scroll container inside popover, zero horizontal overflow on narrow screens
 */
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  ExternalLink,
  GitBranch,
  GitCommitHorizontal,
  GitMerge,
  GitPullRequest,
  Loader2,
  MinusCircle,
  RefreshCw,
  RotateCcw,
  Upload,
  XCircle,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  GitHubApiError,
  getProjectGitHubStatus,
  getProjectPullRequestChecks,
  runProjectGitHubAction,
  type GitHubActionKind,
  type MergeMethod,
  type ProjectGitHubStatus,
  type PullRequestCheckItem,
  type PullRequestChecksResponse,
  type PullRequestSummary,
} from "../api/githubClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import {
  EMPTY_INLINE_CONFIRM,
  INLINE_CONFIRM_TTL_MS,
  armInlineConfirm,
  evaluateMergeGuard,
  formatDurationSeconds,
  formatMergeabilityLabel,
  formatTopbarSegments,
  isInlineConfirmArmed,
  partitionChecksVisibility,
  requiresDefaultBranchConfirmation,
  resolvePrimaryFooterAction,
  resolveTriggerTone,
  type InlineConfirmState,
} from "../lib/githubPr";
import { Button } from "./ui/button";
import { Popover, PopoverPopup, PopoverTrigger } from "./ui/popover";
import { StatusDot } from "./ui/status-dot";

export interface GitPrStatusControlProps {
  projectSlug: string | null;
  onToast?: (message: string) => void;
  className?: string;
}

type InlineFormMode = "commit" | "create_pr" | null;

function useInlineActionConfirm(resetKey: string) {
  const [confirmState, setConfirmState] = useState<InlineConfirmState>(EMPTY_INLINE_CONFIRM);
  const timerRef = useRef<number | null>(null);

  const clear = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    setConfirmState(EMPTY_INLINE_CONFIRM);
  }, []);

  useEffect(() => {
    clear();
  }, [resetKey, clear]);

  useEffect(() => clear, [clear]);

  const isArmed = useCallback(
    (actionId: string) => isInlineConfirmArmed(confirmState, actionId, Date.now()),
    [confirmState],
  );

  const trigger = useCallback(
    (actionId: string, onConfirmed: () => void) => {
      const now = Date.now();
      if (isInlineConfirmArmed(confirmState, actionId, now)) {
        clear();
        onConfirmed();
        return;
      }
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
      setConfirmState(armInlineConfirm(actionId, now));
      timerRef.current = window.setTimeout(() => {
        setConfirmState(EMPTY_INLINE_CONFIRM);
        timerRef.current = null;
      }, INLINE_CONFIRM_TTL_MS);
    },
    [confirmState, clear],
  );

  return { isArmed, trigger, clear };
}

function CheckRowIcon({ item }: { item: PullRequestCheckItem }) {
  if (item.group === "attention") {
    return <XCircle className="size-3.5 shrink-0 text-error-foreground" aria-hidden="true" />;
  }
  if (item.group === "running") {
    return <Clock className="size-3.5 shrink-0 text-info-foreground" aria-hidden="true" />;
  }
  if (item.bucket === "skipping") {
    return <MinusCircle className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />;
  }
  return <CheckCircle2 className="size-3.5 shrink-0 text-success-foreground" aria-hidden="true" />;
}

function checkStatusLabel(item: PullRequestCheckItem, t: (s: string) => string): string {
  if (item.group === "running") {
    return item.status === "queued" ? t("排队中") : t("运行中");
  }
  if (item.bucket === "cancel") return t("已取消");
  if (item.bucket === "skipping") return t("已跳过");
  if (item.group === "attention") return item.conclusion === "TIMED_OUT" ? t("超时") : t("失败");
  return t("通过");
}

function CheckItemRow({ item }: { item: PullRequestCheckItem }) {
  const t = useT();
  const titleHint = [item.workflow, item.name, item.description].filter(Boolean).join(" · ");
  return (
    <li className="grid grid-cols-[14px_minmax(0,1fr)_auto_auto] items-center gap-x-2 rounded-md px-1.5 py-1 text-xs transition-colors hover:bg-accent/50">
      <CheckRowIcon item={item} />
      <span className="min-w-0 truncate text-foreground" title={titleHint}>
        {item.name}
      </span>
      <span className="whitespace-nowrap text-2xs text-muted-foreground tabular-nums">
        {checkStatusLabel(item, t)}
      </span>
      {item.url ? (
        <a
          href={item.url}
          target="_blank"
          rel="noopener noreferrer"
          className="whitespace-nowrap text-2xs text-muted-foreground transition-colors hover:text-foreground hover:underline"
        >
          {t("详情")}
        </a>
      ) : (
        <span aria-hidden="true" />
      )}
    </li>
  );
}

const SAFE_PROJECT_SLUG_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;

export function GitPrStatusControl({
  projectSlug,
  onToast,
  className,
}: GitPrStatusControlProps) {
  const safeSlug = projectSlug && SAFE_PROJECT_SLUG_RE.test(projectSlug) ? projectSlug : null;
  const t = useT();
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<ProjectGitHubStatus | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);

  const [selectedPrNumber, setSelectedPrNumber] = useState<number | null>(null);
  const [checks, setChecks] = useState<PullRequestChecksResponse | null>(null);
  const [checksLoading, setChecksLoading] = useState(false);
  const [checksError, setChecksError] = useState<string | null>(null);
  const [showCompleted, setShowCompleted] = useState(false);

  const [formMode, setFormMode] = useState<InlineFormMode>(null);
  const [commitMessage, setCommitMessage] = useState("");
  const [prTitle, setPrTitle] = useState("");
  const [prDraft, setPrDraft] = useState(false);
  const [confirmDefaultBranch, setConfirmDefaultBranch] = useState(false);
  const [mergeMethod, setMergeMethod] = useState<MergeMethod>("squash");
  const [runningAction, setRunningAction] = useState<GitHubActionKind | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const fetchStatus = useCallback(
    async (slug: string, options?: { refresh?: boolean; signal?: AbortSignal }) => {
      setStatusLoading(true);
      setStatusError(null);
      try {
        const next = await getProjectGitHubStatus(slug, options);
        setStatus(next);
        setSelectedPrNumber((prev) => {
          if (next.current_pr) return next.current_pr.number;
          if (prev && next.recent_open_prs?.some((item) => item.number === prev)) {
            return prev;
          }
          return next.recent_open_prs?.[0]?.number ?? null;
        });
      } catch (err) {
        if ((err as { name?: string })?.name === "AbortError") return;
        setStatusError(err instanceof Error ? err.message : t("获取 Git 状态失败"));
      } finally {
        setStatusLoading(false);
      }
    },
    [t],
  );

  // Fetch compact status when project changes
  useEffect(() => {
    setStatus(null);
    setStatusError(null);
    setSelectedPrNumber(null);
    setChecks(null);
    setChecksError(null);
    setShowCompleted(false);
    setFormMode(null);
    setActionError(null);
    setConfirmDefaultBranch(false);

    if (!safeSlug) return;
    const controller = new AbortController();
    void fetchStatus(safeSlug, { signal: controller.signal });
    return () => controller.abort();
  }, [safeSlug, fetchStatus]);

  const activePr: PullRequestSummary | null = useMemo(() => {
    if (!status?.available) return null;
    if (selectedPrNumber !== null) {
      if (status.current_pr?.number === selectedPrNumber) return status.current_pr;
      const fromRecent = status.recent_open_prs?.find((pr) => pr.number === selectedPrNumber);
      if (fromRecent) return fromRecent;
    }
    return status.current_pr ?? status.recent_open_prs?.[0] ?? null;
  }, [status, selectedPrNumber]);

  const fetchChecks = useCallback(
    async (slug: string, prNumber: number, options?: { refresh?: boolean; signal?: AbortSignal }) => {
      setChecksLoading(true);
      setChecksError(null);
      try {
        const data = await getProjectPullRequestChecks(slug, prNumber, options);
        setChecks(data);
      } catch (err) {
        if ((err as { name?: string })?.name === "AbortError") return;
        setChecksError(err instanceof Error ? err.message : t("加载 CI Checks 失败"));
      } finally {
        setChecksLoading(false);
      }
    },
    [t],
  );

  // Lazy-load detailed CI checks strictly when popover is open
  useEffect(() => {
    if (!open || !safeSlug || !status?.available || !activePr) {
      return;
    }
    setShowCompleted(false);
    const controller = new AbortController();
    void fetchChecks(safeSlug, activePr.number, { signal: controller.signal });
    return () => controller.abort();
  }, [open, safeSlug, status?.available, activePr?.number, fetchChecks]);

  const confirmResetKey = `${projectSlug ?? ""}:${activePr?.number ?? "none"}:${mergeMethod}:${open ? "open" : "closed"}`;
  const inlineConfirm = useInlineActionConfirm(confirmResetKey);

  const executeAction = useCallback(
    async (
      action: GitHubActionKind,
      extra?: {
        commit_message?: string;
        pr_title?: string;
        pr_base?: string;
        draft?: boolean;
        pr_number?: number;
        merge_method?: MergeMethod;
        confirm_default_branch?: boolean;
        confirm_merge_override?: boolean;
      },
    ) => {
      if (!projectSlug) return;
      setRunningAction(action);
      setActionError(null);
      try {
        const res = await runProjectGitHubAction(projectSlug, {
          action,
          ...extra,
        });
        if (res.status) {
          setStatus(res.status);
          if (res.pr_number) {
            setSelectedPrNumber(res.pr_number);
          }
        }
        const elapsed = formatDurationSeconds(res.duration_ms);
        onToast?.(`${res.message} (${elapsed})`);
        setFormMode(null);
        setCommitMessage("");
        setPrTitle("");
        setConfirmDefaultBranch(false);
        if (open && res.status?.available) {
          const targetPr = res.pr_number ?? activePr?.number ?? res.status.current_pr?.number ?? null;
          if (targetPr) {
            void fetchChecks(projectSlug, targetPr, { refresh: true });
          }
        }
      } catch (err) {
        const msg =
          err instanceof GitHubApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : t("操作失败");
        setActionError(msg);
        onToast?.(msg);
      } finally {
        setRunningAction(null);
      }
    },
    [projectSlug, onToast, open, activePr?.number, fetchChecks, t],
  );

  if (!safeSlug) return null;
  if (!status && !statusLoading) return null;
  if (status && !status.is_git_repo) return null;

  const segments = status ? formatTopbarSegments(status) : null;
  const triggerTone = status ? resolveTriggerTone(status) : "muted";
  const isDefaultBranch = Boolean(status?.is_default_branch);
  const mergeGuard = evaluateMergeGuard(activePr);
  const primaryAction = formMode === null && status ? resolvePrimaryFooterAction(status) : null;
  const checksPartition = checks ? partitionChecksVisibility(checks, showCompleted) : null;
  const allOpenPrs = status?.recent_open_prs ?? [];
  const hasFailedChecks = (activePr?.checks_summary?.failed ?? 0) > 0;
  const githubExternalUrl = activePr?.url ?? status?.repo?.url ?? null;
  const mergeMethodLabel =
    mergeMethod === "squash" ? "Squash" : mergeMethod === "rebase" ? "Rebase" : "Merge";

  return (
    <Popover
      open={open}
      onOpenChange={(nextOpen) => {
        setOpen(nextOpen);
        if (!nextOpen) {
          setFormMode(null);
          setActionError(null);
          inlineConfirm.clear();
        }
      }}
    >
      <PopoverTrigger
        id="git-pr-status-trigger"
        data-testid="git-pr-status-trigger"
        aria-label={t("打开 Git 与 PR/CI 状态浮窗")}
        title={
          segments
            ? [
                segments.branch,
                segments.dirtyLabel,
                segments.syncLabel,
                segments.prNumberLabel,
                segments.checksLabel,
                segments.stateLabel,
              ]
                .filter(Boolean)
                .join(" · ")
            : t("Git / PR 状态")
        }
        className={cn(
          "inline-flex h-7 max-w-[116px] sm:max-w-[360px] lg:max-w-[460px] cursor-pointer items-center gap-1.5 rounded-lg px-2 text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring tabular-nums",
          open && "bg-accent text-foreground",
          className,
        )}
      >
        <StatusDot
          tone={triggerTone}
          pulse={triggerTone === "live"}
          className="size-1.5 shrink-0"
        />
        {segments?.prNumberLabel ? (
          <GitPullRequest className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
        ) : (
          <GitBranch className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
        )}
        <span
          className={cn(
            "min-w-0 truncate font-mono text-2xs text-foreground/90",
            segments?.prNumberLabel
              ? "hidden sm:inline max-w-[168px]"
              : "max-w-[84px] sm:max-w-[180px]",
          )}
        >
          {segments ? segments.branch : t("加载分支…")}
        </span>
        {segments?.dirtyLabel && (
          <span className="hidden shrink-0 text-2xs text-warning-foreground sm:inline">
            · {segments.dirtyLabel}
          </span>
        )}
        {segments?.syncLabel && (
          <span className="hidden shrink-0 font-mono text-2xs text-muted-foreground md:inline">
            · {segments.syncLabel}
          </span>
        )}
        {segments?.prNumberLabel && (
          <>
            <span className="shrink-0 font-mono text-2xs font-medium text-foreground">
              <span className="hidden sm:inline">· </span>
              {segments.prNumberLabel}
            </span>
            {segments.checksLabel && (
              <span
                className={cn(
                  "hidden shrink-0 text-2xs md:inline",
                  triggerTone === "bad"
                    ? "text-error-foreground"
                    : triggerTone === "ok"
                      ? "text-success-foreground"
                      : "text-muted-foreground",
                )}
              >
                · {segments.checksLabel}
              </span>
            )}
            {segments.stateLabel && (
              <span className="hidden shrink-0 text-2xs text-muted-foreground lg:inline">
                · {segments.stateLabel}
              </span>
            )}
          </>
        )}
      </PopoverTrigger>

      <PopoverPopup
        align="end"
        sideOffset={8}
        id="git-pr-status-popover"
        data-testid="git-pr-status-popover"
        className="w-[min(368px,calc(100vw-24px))] overflow-hidden border-border/80 bg-popover p-0"
      >
        {/* Header: Repo & Branch summary */}
        <div className="flex items-start justify-between gap-2 border-b border-border/60 px-3.5 py-2.5">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
              <GitBranch className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
              <span className="truncate font-mono">{status?.branch || "detached"}</span>
              {isDefaultBranch && (
                <span className="shrink-0 text-2xs font-normal text-muted-foreground">
                  ({t("默认分支")})
                </span>
              )}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs text-muted-foreground tabular-nums">
              <span>{status?.repo?.full_name ?? t("本地 Git 仓库")}</span>
              <span>·</span>
              <span>
                {(status?.dirty_files_count ?? 0) > 0
                  ? t("{n} 处未提交改动", { n: status?.dirty_files_count ?? 0 })
                  : t("工作区干净")}
              </span>
              {((status?.ahead ?? 0) > 0 || (status?.behind ?? 0) > 0) && (
                <>
                  <span>·</span>
                  <span className="font-mono">
                    ↑{status?.ahead ?? 0} ↓{status?.behind ?? 0}
                  </span>
                </>
              )}
            </div>
          </div>
          <button
            type="button"
            aria-label={t("刷新 Git 与 PR 状态")}
            title={t("刷新状态")}
            disabled={statusLoading || checksLoading}
            onClick={() => {
              if (!projectSlug) return;
              void fetchStatus(projectSlug, { refresh: true });
              if (activePr) {
                void fetchChecks(projectSlug, activePr.number, { refresh: true });
              }
            }}
            className="inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:opacity-40"
          >
            <RefreshCw
              className={cn("size-3.5", (statusLoading || checksLoading) && "animate-spin")}
              aria-hidden="true"
            />
          </button>
        </div>

        {/* Status error or graceful degradation notice */}
        {statusError && (
          <div className="border-b border-border/60 px-3.5 py-2 text-2xs text-error-foreground">
            {statusError}
          </div>
        )}
        {status && !status.available && (
          <div
            data-testid="git-pr-unavailable-notice"
            className="border-b border-border/60 px-3.5 py-2.5 text-2xs leading-relaxed text-muted-foreground"
          >
            {status.unavailable_message || t("当前项目未连接 GitHub PR 状态，仅展示本地 Git 操作。")}
          </div>
        )}

        {/* Active PR summary & multi-PR selector */}
        {status?.available && activePr && (
          <div className="border-b border-border/60 px-3.5 py-2.5">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
                  <StatusDot
                    tone={triggerTone}
                    pulse={triggerTone === "live"}
                    className="size-1.5 shrink-0"
                  />
                  <span className="shrink-0 font-mono tabular-nums">#{activePr.number}</span>
                  <span className="min-w-0 truncate" title={activePr.title}>
                    {activePr.title}
                  </span>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-2xs text-muted-foreground tabular-nums">
                  <span className="max-w-[150px] truncate font-mono">{activePr.head_ref}</span>
                  <span>→</span>
                  <span className="font-mono">{activePr.base_ref}</span>
                  <span>·</span>
                  <span
                    className={cn(
                      activePr.mergeable === "CONFLICTING" && "text-error-foreground",
                      activePr.mergeable === "MERGEABLE" &&
                        (activePr.checks_summary?.failed ?? 0) === 0 &&
                        (activePr.checks_summary?.pending ?? 0) === 0 &&
                        activePr.state === "open" &&
                        "text-success-foreground",
                    )}
                  >
                    {formatMergeabilityLabel(activePr)}
                  </span>
                </div>
              </div>
              <a
                href={activePr.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex shrink-0 items-center gap-1 text-2xs text-muted-foreground transition-colors hover:text-foreground"
                title={t("在 GitHub 打开 PR")}
              >
                <span>GitHub</span>
                <ExternalLink className="size-3" aria-hidden="true" />
              </a>
            </div>

            {allOpenPrs.length > 1 && (
              <div className="mt-2 flex items-center gap-2 overflow-x-auto pt-1 text-2xs">
                <span className="shrink-0 text-muted-foreground/75">{t("切换 PR")}:</span>
                {allOpenPrs.slice(0, 5).map((pr) => (
                  <button
                    key={pr.number}
                    type="button"
                    onClick={() => setSelectedPrNumber(pr.number)}
                    className={cn(
                      "shrink-0 cursor-pointer rounded px-1.5 py-0.5 font-mono transition-colors tabular-nums",
                      pr.number === activePr.number
                        ? "bg-accent font-medium text-foreground"
                        : "text-muted-foreground hover:bg-accent/50 hover:text-foreground",
                    )}
                  >
                    #{pr.number}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Lazy-loaded CI Checks (single inner scroll pane) */}
        {status?.available && activePr && (
          <div
            data-testid="git-pr-checks-section"
            className="max-h-[240px] overflow-y-auto px-3.5 py-2.5"
          >
            {checksLoading && !checks && (
              <div className="flex items-center gap-2 py-2 text-xs text-muted-foreground">
                <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
                <span>{t("正在加载 CI Checks 明细…")}</span>
              </div>
            )}
            {checksError && (
              <p className="py-1 text-xs text-error-foreground">{checksError}</p>
            )}
            {!checksLoading && checks && !checks.available && (
              <p className="py-1 text-xs text-muted-foreground">
                {checks.unavailable_message || t("暂无法读取 Checks 明细")}
              </p>
            )}
            {checks && checks.available && checksPartition && (
              <>
                {(checks.summary?.total ?? 0) === 0 ? (
                  <p className="py-1 text-xs text-muted-foreground">
                    {t("该 PR 暂未上报 CI Checks")}
                  </p>
                ) : (
                  <div className="flex flex-col gap-2.5">
                    {checksPartition.attention.length > 0 && (
                      <section aria-label={t("需要关注")}>
                        <div className="mb-1 flex items-center justify-between text-2xs font-medium text-error-foreground tabular-nums">
                          <span>{t("需要关注")}</span>
                          <span>{checksPartition.attention.length}</span>
                        </div>
                        <ul className="flex flex-col gap-0.5">
                          {checksPartition.attention.map((item, idx) => (
                            <CheckItemRow key={`attn-${idx}-${item.name}`} item={item} />
                          ))}
                        </ul>
                      </section>
                    )}

                    {checksPartition.running.length > 0 && (
                      <section aria-label={t("运行中")}>
                        <div className="mb-1 flex items-center justify-between text-2xs font-medium text-info-foreground tabular-nums">
                          <span>{t("运行中")}</span>
                          <span>{checksPartition.running.length}</span>
                        </div>
                        <ul className="flex flex-col gap-0.5">
                          {checksPartition.running.map((item, idx) => (
                            <CheckItemRow key={`run-${idx}-${item.name}`} item={item} />
                          ))}
                        </ul>
                      </section>
                    )}

                    {checksPartition.hasCompletedToggle && (
                      <section aria-label={t("已通过")}>
                        <button
                          type="button"
                          data-testid="git-pr-completed-toggle"
                          aria-expanded={showCompleted}
                          onClick={() => setShowCompleted((prev) => !prev)}
                          className="flex w-full cursor-pointer items-center justify-between rounded-md px-1 py-1 text-2xs font-medium text-muted-foreground transition-colors hover:bg-accent/50 hover:text-foreground tabular-nums"
                        >
                          <span className="inline-flex items-center gap-1">
                            {showCompleted ? (
                              <ChevronDown className="size-3.5" aria-hidden="true" />
                            ) : (
                              <ChevronRight className="size-3.5" aria-hidden="true" />
                            )}
                            <span>{t("已通过")}</span>
                          </span>
                          <span>{checksPartition.completed.length}</span>
                        </button>
                        {showCompleted && (
                          <ul
                            data-testid="git-pr-completed-list"
                            className="mt-1 flex flex-col gap-0.5"
                          >
                            {checksPartition.visibleCompleted.map((item, idx) => (
                              <CheckItemRow key={`done-${idx}-${item.name}`} item={item} />
                            ))}
                          </ul>
                        )}
                      </section>
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {/* Inline Commit / Create PR Drawer */}
        {formMode === "commit" && (
          <div className="border-t border-border/60 px-3.5 py-2.5">
            <label
              htmlFor="git-commit-message-input"
              className="block text-2xs font-medium text-foreground"
            >
              {t("提交说明")}
            </label>
            <input
              id="git-commit-message-input"
              type="text"
              value={commitMessage}
              onChange={(event) => setCommitMessage(event.target.value)}
              placeholder={t("例如：feat: update topbar status")}
              className="mt-1.5 w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-xs text-foreground placeholder:text-muted-foreground/70 focus:outline-2 focus:outline-ring"
            />
            {requiresDefaultBranchConfirmation("commit", isDefaultBranch) && (
              <label className="mt-2 flex cursor-pointer items-center gap-2 text-2xs text-warning-foreground">
                <input
                  type="checkbox"
                  checked={confirmDefaultBranch}
                  onChange={(event) => setConfirmDefaultBranch(event.target.checked)}
                />
                <span>{t("确认直接提交到默认分支 ({branch})", { branch: status?.branch ?? "main" })}</span>
              </label>
            )}
            <div className="mt-2 flex items-center justify-end gap-1.5">
              <Button
                type="button"
                variant="ghost"
                size="xs"
                onClick={() => {
                  setFormMode(null);
                  setConfirmDefaultBranch(false);
                }}
              >
                {t("取消")}
              </Button>
              <Button
                type="button"
                variant="default"
                size="xs"
                disabled={
                  runningAction !== null ||
                  !commitMessage.trim() ||
                  (isDefaultBranch && !confirmDefaultBranch)
                }
                onClick={() =>
                  void executeAction("commit", {
                    commit_message: commitMessage.trim(),
                    confirm_default_branch: confirmDefaultBranch,
                  })
                }
              >
                {runningAction === "commit" ? t("提交中…") : t("确认提交")}
              </Button>
            </div>
          </div>
        )}

        {formMode === "create_pr" && (
          <div className="border-t border-border/60 px-3.5 py-2.5">
            <label
              htmlFor="git-pr-title-input"
              className="block text-2xs font-medium text-foreground"
            >
              {t("创建 PR 标题")}
            </label>
            <input
              id="git-pr-title-input"
              type="text"
              value={prTitle}
              onChange={(event) => setPrTitle(event.target.value)}
              placeholder={t("例如：feat: add GitHub PR status popover")}
              className="mt-1.5 w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-xs text-foreground placeholder:text-muted-foreground/70 focus:outline-2 focus:outline-ring"
            />
            <div className="mt-2 flex items-center justify-between gap-2 text-2xs text-muted-foreground">
              <label className="flex cursor-pointer items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={prDraft}
                  onChange={(event) => setPrDraft(event.target.checked)}
                />
                <span>{t("创建为 Draft PR")}</span>
              </label>
              <span className="font-mono">
                → {status?.default_branch || "main"}
              </span>
            </div>
            <div className="mt-2 flex items-center justify-end gap-1.5">
              <Button
                type="button"
                variant="ghost"
                size="xs"
                onClick={() => setFormMode(null)}
              >
                {t("取消")}
              </Button>
              <Button
                type="button"
                variant="default"
                size="xs"
                disabled={runningAction !== null || !prTitle.trim() || isDefaultBranch}
                onClick={() =>
                  void executeAction("create_pr", {
                    pr_title: prTitle.trim(),
                    draft: prDraft,
                    pr_base: status?.default_branch || undefined,
                  })
                }
              >
                {runningAction === "create_pr" ? t("创建中…") : t("确认创建 PR")}
              </Button>
            </div>
          </div>
        )}

        {/* Inline action error feedback */}
        {actionError && (
          <div className="flex items-start gap-1.5 border-t border-border/60 px-3.5 py-2 text-2xs text-error-foreground">
            <AlertCircle className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
            <span className="min-w-0 break-words">{actionError}</span>
          </div>
        )}

        {/* Footer Controlled Actions Bar (Single Primary CTA) */}
        <div className="border-t border-border/60 bg-secondary/30 px-3.5 py-2.5">
          {/* Row 1: Primary PR Merge / Rerun / Create PR or Commit CTA */}
          {status?.available && activePr && activePr.state === "open" && (
            <div className="mb-2 flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <label htmlFor="git-merge-method-select" className="sr-only">
                  {t("合并方式")}
                </label>
                <select
                  id="git-merge-method-select"
                  aria-label={t("合并方式")}
                  value={mergeMethod}
                  disabled={runningAction !== null || mergeGuard.hardBlocked}
                  onChange={(event) => setMergeMethod(event.target.value as MergeMethod)}
                  className="h-7 rounded-md border border-border/80 bg-background px-2 text-2xs text-foreground focus:outline-2 focus:outline-ring disabled:opacity-50"
                >
                  <option value="squash">Squash</option>
                  <option value="merge">Merge</option>
                  <option value="rebase">Rebase</option>
                </select>
                {mergeGuard.reason && (
                  <span
                    className="max-w-[140px] truncate text-2xs text-muted-foreground"
                    title={mergeGuard.reason}
                  >
                    {mergeGuard.reason}
                  </span>
                )}
              </div>

              <Button
                type="button"
                id="git-pr-merge-btn"
                data-testid="git-pr-merge-btn"
                size="xs"
                variant={primaryAction === "merge_pr" ? "default" : "outline"}
                disabled={runningAction !== null || mergeGuard.hardBlocked}
                onClick={() => {
                  const actionId = `merge:${activePr.number}:${mergeMethod}`;
                  inlineConfirm.trigger(actionId, () => {
                    void executeAction("merge_pr", {
                      pr_number: activePr.number,
                      merge_method: mergeMethod,
                      confirm_merge_override: mergeGuard.needsOverride,
                    });
                  });
                }}
              >
                <GitMerge className="size-3.5" aria-hidden="true" />
                <span>
                  {runningAction === "merge_pr"
                    ? t("合并中…")
                    : inlineConfirm.isArmed(`merge:${activePr.number}:${mergeMethod}`)
                      ? mergeGuard.needsOverride
                        ? t("确认强制合入？")
                        : t("确认 {method} 合并？", { method: mergeMethodLabel })
                      : t("{method} 合并", { method: mergeMethodLabel })}
                </span>
              </Button>
            </div>
          )}

          {/* Row 2: Secondary calm actions */}
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <div className="flex flex-wrap items-center gap-1">
              <Button
                type="button"
                size="xs"
                variant={primaryAction === "commit" ? "default" : "ghost"}
                disabled={runningAction !== null || (status?.dirty_files_count ?? 0) === 0}
                onClick={() => {
                  setActionError(null);
                  setFormMode((prev) => (prev === "commit" ? null : "commit"));
                }}
              >
                <GitCommitHorizontal className="size-3.5" aria-hidden="true" />
                <span>{t("提交")}</span>
              </Button>

              <Button
                type="button"
                size="xs"
                variant={primaryAction === "push" ? "default" : "ghost"}
                disabled={runningAction !== null || !status?.branch}
                onClick={() => {
                  const needsDefaultConfirm = requiresDefaultBranchConfirmation(
                    "push",
                    isDefaultBranch,
                  );
                  inlineConfirm.trigger("push", () => {
                    void executeAction("push", {
                      confirm_default_branch: needsDefaultConfirm,
                    });
                  });
                }}
              >
                <Upload className="size-3.5" aria-hidden="true" />
                <span>
                  {runningAction === "push"
                    ? t("推送中…")
                    : inlineConfirm.isArmed("push")
                      ? isDefaultBranch
                        ? t("确认推默认分支？")
                        : t("确认推送？")
                      : t("推送")}
                </span>
              </Button>

              {status?.available && !status.current_pr && !isDefaultBranch && (
                <Button
                  type="button"
                  size="xs"
                  variant={primaryAction === "create_pr" ? "default" : "ghost"}
                  disabled={runningAction !== null || !status.branch}
                  onClick={() => {
                    setActionError(null);
                    setFormMode((prev) => (prev === "create_pr" ? null : "create_pr"));
                  }}
                >
                  <GitPullRequest className="size-3.5" aria-hidden="true" />
                  <span>{t("创建 PR")}</span>
                </Button>
              )}

              {status?.available && activePr && hasFailedChecks && (
                <Button
                  type="button"
                  size="xs"
                  variant={primaryAction === "rerun_failed" ? "default" : "ghost"}
                  disabled={runningAction !== null}
                  onClick={() => {
                    inlineConfirm.trigger(`rerun:${activePr.number}`, () => {
                      void executeAction("rerun_failed_checks", {
                        pr_number: activePr.number,
                      });
                    });
                  }}
                >
                  <RotateCcw className="size-3.5" aria-hidden="true" />
                  <span>
                    {runningAction === "rerun_failed_checks"
                      ? t("重跑中…")
                      : inlineConfirm.isArmed(`rerun:${activePr.number}`)
                        ? t("确认重跑？")
                        : t("重跑失败")}
                  </span>
                </Button>
              )}
            </div>

            {githubExternalUrl && (
              <a
                href={githubExternalUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              >
                <span>{t("在 GitHub 打开")}</span>
                <ExternalLink className="size-3" aria-hidden="true" />
              </a>
            )}
          </div>
        </div>
      </PopoverPopup>
    </Popover>
  );
}

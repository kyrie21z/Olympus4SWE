/*
 * Secondary /runs Index & /projects/:slug Filter View
 * Built on T3 Code MIT Button/Badge/Separator/StatusDot primitives.
 */
import {
  Archive,
  ArrowLeft,
  ArrowUpRight,
  BookOpen,
  FolderKanban,
  GitBranch,
  GitCompare,
  Layers,
  Moon,
  Plus,
  RotateCcw,
  Search,
  Sun,
  Workflow,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { RunSummary } from "../api/types";
import { useBoardStream } from "../api/useBoardStream";
import { LocaleToggle, useI18n } from "../i18n";
import { cn } from "../lib/cn";
import { statusMeta } from "../lib/labels";
import type { RunEvidence } from "../lib/runComparison";
import { matchesRunQuery, tokenizeRunQuery } from "../lib/runsFilter";
import type { AppRoute } from "../state/routes";
import type { BoardModeFilter, Workbench, WorkbenchState } from "../state/workbench";
import { RunComparison } from "./RunComparison";
import type { NyxOpenRequest } from "./ZeusShell";
import { Button } from "./ui/button";
import { Separator } from "./ui/separator";
import { Skeleton } from "./ui/skeleton";
import { StatusDot } from "./ui/status-dot";

const MAX_COMPARE_RUNS = 4;

const MODE_FILTERS: { id: BoardModeFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "brownfield", label: "Brownfield" },
  { id: "greenfield", label: "Greenfield" },
  { id: "spec_only", label: "Spec-Only" },
];

export interface RunsIndexViewProps {
  projectSlug?: string;
  workbench: Workbench;
  state: WorkbenchState;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onOpenNyx: (req?: NyxOpenRequest) => void;
  onBrowseWorkflows: () => void;
}

const MODE_LABELS: Record<string, string> = {
  brownfield: "Brownfield",
  greenfield: "Greenfield",
  spec_only: "Spec-Only",
};

function matchesProjectSlug(run: RunSummary, slug: string): boolean {
  const needle = slug.toLowerCase();
  if (run.workspace_name && run.workspace_name.toLowerCase() === needle) return true;
  if (run.title.toLowerCase().includes(needle)) return true;
  return false;
}

function statusDotTone(variant: string): "ok" | "warn" | "bad" | "live" | "muted" {
  if (variant === "ok") return "ok";
  if (variant === "warn") return "warn";
  if (variant === "bad") return "bad";
  if (variant === "live" || variant === "accent") return "live";
  return "muted";
}

function statusTextTone(variant: string): string {
  if (variant === "bad") return "text-error-foreground";
  if (variant === "warn") return "text-warning-foreground";
  if (variant === "live" || variant === "accent") return "text-foreground";
  return "text-muted-foreground";
}

function formatCompactTime(raw?: string | null): string {
  if (!raw) return "";
  const ts = Date.parse(raw);
  if (Number.isNaN(ts)) return "";
  const deltaSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (deltaSec < 60) return "<1m";
  const deltaMin = Math.floor(deltaSec / 60);
  if (deltaMin < 60) return `${deltaMin}m`;
  const deltaHr = Math.floor(deltaMin / 60);
  if (deltaHr < 24) return `${deltaHr}h`;
  const deltaDay = Math.floor(deltaHr / 24);
  if (deltaDay < 30) return `${deltaDay}d`;
  return new Date(ts).toISOString().slice(0, 10);
}

const SKELETON_ROWS = [
  { titleWidth: "w-56 sm:w-72", metaWidth: "w-44" },
  { titleWidth: "w-48 sm:w-64", metaWidth: "w-52" },
  { titleWidth: "w-60 sm:w-80", metaWidth: "w-40" },
  { titleWidth: "w-44 sm:w-60", metaWidth: "w-48" },
] as const;

function RunsListSkeleton({ label }: { label: string }) {
  return (
    <div
      data-testid="runs-loading-skeleton"
      role="status"
      aria-busy="true"
      aria-label={label}
      className="flex flex-col divide-y divide-border/60 border-y border-border/60"
    >
      {SKELETON_ROWS.map((row, index) => (
        <div
          key={index}
          className="flex items-center justify-between gap-4 px-2 py-3.5"
        >
          <div className="flex min-w-0 flex-1 flex-col gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <Skeleton className="size-1.5 rounded-full" />
              <Skeleton className={cn("h-4", row.titleWidth)} />
            </div>
            <div className="flex items-center gap-2 pl-3.5">
              <Skeleton className={cn("h-3", row.metaWidth)} />
            </div>
          </div>
          <Skeleton className="h-3.5 w-14 shrink-0" />
        </div>
      ))}
    </div>
  );
}

export function RunsIndexView({
  projectSlug,
  workbench,
  state,
  onNavigate,
  onOpenNyx,
  onBrowseWorkflows,
}: RunsIndexViewProps) {
  const { locale, t } = useI18n();
  const [pickingRuns, setPickingRuns] = useState(false);
  const [chosenIds, setChosenIds] = useState<string[]>([]);
  const [comparedRuns, setComparedRuns] = useState<RunSummary[] | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const searchInputRef = useRef<HTMLInputElement>(null);

  const hasBoardData =
    state.allRuns.length > 0 || state.runs.length > 0 || state.pantheon.length > 0;
  const [loadingRuns, setLoadingRuns] = useState<boolean>(() => !hasBoardData);

  useBoardStream({ apply: workbench.applyBoardSnapshot }, { sse: workbench.sse });

  useEffect(() => {
    if (hasBoardData) {
      setLoadingRuns(false);
      return;
    }
    let active = true;
    setLoadingRuns(true);
    void workbench
      .ensureRunsLoaded()
      .catch(() => undefined)
      .finally(() => {
        if (active) setLoadingRuns(false);
      });
    return () => {
      active = false;
    };
  }, [hasBoardData, workbench]);

  const modeFiltered = useMemo(
    () =>
      state.runs.filter(
        (run) =>
          (state.boardModeFilter === "all" || run.workspace_mode === state.boardModeFilter) &&
          (!projectSlug || matchesProjectSlug(run, projectSlug)),
      ),
    [projectSlug, state.boardModeFilter, state.runs],
  );
  const baseRuns = useMemo(
    () =>
      state.showArchived
        ? modeFiltered.filter((run) => run.is_archived || run.ball_holder === "done")
        : modeFiltered.filter((run) => !run.is_archived),
    [modeFiltered, state.showArchived],
  );
  const searchTokens = useMemo(
    () => tokenizeRunQuery(searchQuery, locale),
    [locale, searchQuery],
  );
  const visibleRuns = useMemo(() => {
    if (searchTokens.length === 0) return baseRuns;
    return baseRuns.filter((run) =>
      matchesRunQuery(
        run,
        searchTokens,
        {
          statusLabel: statusMeta(run.status).label,
          modeLabel: t(MODE_LABELS[run.workspace_mode] ?? run.workspace_mode),
        },
        locale,
      ),
    );
  }, [baseRuns, locale, searchTokens, t]);

  const hasActiveFilters =
    searchTokens.length > 0 ||
    Boolean(state.selectedWorkspaceId) ||
    state.boardModeFilter !== "all" ||
    state.showArchived ||
    Boolean(projectSlug);

  function resetFilters() {
    setSearchQuery("");
    if (state.selectedWorkspaceId) workbench.selectWorkspace(null);
    if (state.boardModeFilter !== "all") workbench.setBoardModeFilter("all");
    if (state.showArchived) workbench.toggleArchive();
    if (projectSlug) onNavigate({ kind: "runs" });
  }

  const selectedRuns = chosenIds.flatMap((id) => {
    const found = visibleRuns.find((item) => item.run_id === id);
    return found ? [found] : [];
  });
  const selectedIds = selectedRuns.map((run) => run.run_id);
  const connection = workbench.connectionText();

  function openCompareEvidence(runId: string, evidence: RunEvidence) {
    setComparedRuns(null);
    if (evidence.view === "delivery") {
      workbench.openDeliveryEvidence(runId);
      return;
    }
    onNavigate({
      kind: "run",
      runId,
      view: evidence.view,
      eventSeq: evidence.view === "events" ? evidence.seq : undefined,
    });
  }

  return (
    <div
      className="flex h-dvh flex-col overflow-hidden bg-background text-foreground"
      id="runs-index-page"
    >
      <header className="flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between gap-2 border-b border-border/50 bg-background px-3 sm:px-4">
        <div className="flex min-w-0 items-center gap-2">
          <Button
            type="button"
            id="btn-back-zeus"
            variant="ghost"
            size="compact"
            className="gap-1.5 text-muted-foreground hover:text-foreground"
            onClick={() => onNavigate({ kind: "zeus" })}
          >
            <ArrowLeft className="size-3.5" />
            <span>{t("← 返回 Zeus").replace(/^←\s*/, "")}</span>
          </Button>

          <Separator orientation="vertical" className="mx-0.5 opacity-60" />

          <div className="flex min-w-0 items-center gap-2">
            <Layers className="size-3.5 shrink-0 text-muted-foreground" />
            <h1 className="truncate text-sm font-medium tracking-tight text-foreground">
              {t("全部运行列表")}
            </h1>
            {projectSlug && (
              <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                <span className="text-muted-foreground/50" aria-hidden="true">/</span>
                <span className="font-medium text-foreground">{t("筛选项目：{slug}", { slug: projectSlug })}</span>
                <button
                  type="button"
                  className="inline-flex size-4 cursor-pointer items-center justify-center rounded-sm text-muted-foreground hover:bg-secondary hover:text-foreground"
                  aria-label={t("清除项目筛选")}
                  onClick={() => onNavigate({ kind: "runs" })}
                >
                  <X className="size-3" />
                </button>
              </span>
            )}
            <span
              id="run-connection"
              className="inline-flex items-center gap-1.5 text-xs font-medium text-warning-foreground"
              role="status"
              aria-live="polite"
              hidden={!connection}
            >
              <StatusDot tone="warn" className="size-1.5" />
              <span>{connection}</span>
            </span>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          <Button
            type="button"
            variant="ghost"
            size="compact"
            className="gap-1.5 text-muted-foreground hover:text-foreground"
            onClick={() => onOpenNyx()}
          >
            <BookOpen className="size-3.5" />
            <span className="hidden sm:inline">{t("上下文 Nyx")}</span>
          </Button>

          <Separator orientation="vertical" className="mx-0.5 hidden sm:block" />

          <Button
            type="button"
            id="theme-toggle"
            variant="ghost"
            size="icon-sm"
            aria-label={state.theme === "dark" ? t("切换到浅色") : t("切换到深色")}
            title={state.theme === "dark" ? t("切换到浅色") : t("切换到深色")}
            onClick={() => workbench.toggleTheme()}
          >
            {state.theme === "dark" ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />}
          </Button>

          <LocaleToggle />
        </div>
      </header>

      <main
        id="oracle-board"
        className="flex-1 overflow-y-auto px-4 py-6 sm:px-6"
        aria-label={t("全部运行列表")}
      >
        <div className="mx-auto flex w-full max-w-5xl flex-col gap-5">
          {/* Toolbar */}
          <div className="flex flex-col gap-3 border-b border-border/60 pb-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <select
                  id="workspace-switcher"
                  className="h-7 rounded-md border border-border/80 bg-transparent px-2.5 text-xs font-medium text-foreground outline-none transition-colors hover:border-border focus:border-ring focus:ring-2 focus:ring-ring/20"
                  aria-label={t("按工作区筛选")}
                  value={state.selectedWorkspaceId ?? ""}
                  onChange={(e) => workbench.selectWorkspace(e.currentTarget.value || null)}
                >
                  <option value="">{t("All Projects")}</option>
                  {state.workspaces.map((ws) => (
                    <option key={ws.workspace_id} value={ws.workspace_id}>
                      {ws.name}
                    </option>
                  ))}
                </select>

                <div
                  className="inline-flex items-center gap-0.5"
                  role="group"
                  aria-label={t("按工作区模式筛选")}
                >
                  {MODE_FILTERS.map((filter) => {
                    const active = state.boardModeFilter === filter.id;
                    return (
                      <button
                        key={filter.id}
                        type="button"
                        data-mode-filter={filter.id}
                        aria-pressed={active}
                        onClick={() => workbench.setBoardModeFilter(filter.id)}
                        className={cn(
                          "h-7 cursor-pointer rounded-md px-2 text-xs transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                          active
                            ? "bg-secondary text-foreground font-medium"
                            : "text-muted-foreground hover:bg-secondary/50 hover:text-foreground",
                        )}
                      >
                        {t(filter.label)}
                      </button>
                    );
                  })}
                </div>

                <Button
                  type="button"
                  id="nav-archive"
                  variant={state.showArchived ? "secondary" : "ghost"}
                  size="compact"
                  aria-pressed={state.showArchived}
                  onClick={() => workbench.toggleArchive()}
                >
                  <Archive className="size-3.5" />
                  <span>{state.showArchived ? t("查看进行中") : t("查看已归档")}</span>
                </Button>
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                {pickingRuns ? (
                  <>
                    <Button
                      type="button"
                      variant="default"
                      size="sm"
                      disabled={selectedRuns.length < 2}
                      onClick={() => setComparedRuns(selectedRuns)}
                    >
                      {t("对比所选运行")}
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => {
                        setPickingRuns(false);
                        setChosenIds([]);
                      }}
                    >
                      {t("取消")}
                    </Button>
                  </>
                ) : (
                  <Button
                    type="button"
                    variant="ghost"
                    size="compact"
                    onClick={() => {
                      setPickingRuns(true);
                      setChosenIds([]);
                    }}
                  >
                    <GitCompare className="size-3.5" />
                    <span>{t("比较运行")}</span>
                  </Button>
                )}

                <Button
                  type="button"
                  id="nav-workspaces"
                  variant="ghost"
                  size="compact"
                  onClick={() => void workbench.openWorkspaceManager()}
                >
                  <FolderKanban className="size-3.5" />
                  <span>{t("工作区")}</span>
                </Button>

                <Button type="button" variant="ghost" size="compact" onClick={onBrowseWorkflows}>
                  <Workflow className="size-3.5" />
                  <span>{t("工作流库")}</span>
                </Button>

                <Button
                  type="button"
                  id="btn-issue-oracle"
                  variant="default"
                  size="sm"
                  onClick={() => void workbench.openNewRun()}
                >
                  <Plus className="size-3.5" />
                  <span>{t("新建高级运行")}</span>
                </Button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <div className="relative flex min-w-0 flex-1 items-center">
                <Search
                  className="pointer-events-none absolute left-2.5 size-3.5 text-muted-foreground"
                  aria-hidden="true"
                />
                <input
                  ref={searchInputRef}
                  id="runs-search-input"
                  type="search"
                  value={searchQuery}
                  maxLength={160}
                  aria-label={t("搜索运行记录")}
                  placeholder={t("搜索运行 ID、目标摘要、工作流、状态或分支…")}
                  onChange={(e) => setSearchQuery(e.currentTarget.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Escape" && searchQuery) {
                      e.preventDefault();
                      setSearchQuery("");
                    }
                  }}
                  className="h-8 w-full rounded-md border border-border/80 bg-transparent pr-8 pl-8 text-xs text-foreground placeholder:text-muted-foreground outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/20 [&::-webkit-search-cancel-button]:hidden"
                />
                {searchQuery && (
                  <button
                    type="button"
                    id="runs-search-clear"
                    aria-label={t("清除运行搜索")}
                    onClick={() => {
                      setSearchQuery("");
                      searchInputRef.current?.focus();
                    }}
                    className="absolute right-1.5 inline-flex size-5 cursor-pointer items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-accent hover:text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <X className="size-3" />
                  </button>
                )}
              </div>
              {!loadingRuns && (searchTokens.length > 0 || baseRuns.length > 0) && (
                <span
                  className="shrink-0 text-xs text-muted-foreground tabular-nums"
                  role="status"
                  aria-live="polite"
                >
                  {searchTokens.length > 0
                    ? t("匹配 {shown} / {total} 条", {
                        shown: visibleRuns.length,
                        total: baseRuns.length,
                      })
                    : t("共 {total} 条运行", { total: baseRuns.length })}
                </span>
              )}
            </div>
          </div>

          {/* Runs List */}
          {loadingRuns ? (
            <RunsListSkeleton label={t("正在加载运行列表…")} />
          ) : visibleRuns.length === 0 ? (
            <section
              data-testid={hasActiveFilters ? "runs-empty-filtered" : "runs-empty-default"}
              className="flex flex-col items-center justify-center gap-2.5 rounded-xl border border-dashed border-border bg-card/50 px-6 py-14 text-center"
            >
              <Layers className="size-6 text-muted-foreground/60" />
              <p className="text-sm font-medium text-balance text-foreground">
                {hasActiveFilters ? t("未找到匹配的运行记录") : t("当前筛选条件下暂无运行记录。")}
              </p>
              {hasActiveFilters && (
                <>
                  <p className="max-w-md text-xs text-pretty text-muted-foreground">
                    {searchQuery.trim()
                      ? t("没有运行匹配关键词「{query}」或当前筛选条件。", {
                          query: searchQuery.trim(),
                        })
                      : t("当前筛选条件下暂无运行记录。")}
                  </p>
                  <Button
                    type="button"
                    id="btn-reset-runs-filters"
                    variant="outline"
                    size="sm"
                    className="mt-1"
                    onClick={resetFilters}
                  >
                    <RotateCcw className="size-3.5" />
                    <span>{t("重置筛选")}</span>
                  </Button>
                </>
              )}
            </section>
          ) : (
            <ul
              className="m-0 flex list-none flex-col divide-y divide-border/60 border-b border-border/60 p-0"
              id="runs-list"
            >
              {visibleRuns.map((run) => {
                const meta = statusMeta(run.status);
                const modeLabel = t(MODE_LABELS[run.workspace_mode] ?? run.workspace_mode);
                const selected = selectedIds.includes(run.run_id);
                const compactTime = formatCompactTime(run.updated_at || run.created_at);
                return (
                  <li
                    key={run.run_id}
                    className="oracle-card flex items-center gap-3 transition-colors hover:bg-secondary/45"
                    data-run-id={run.run_id}
                    data-status={run.status}
                    data-mode={run.workspace_mode}
                    data-workspace-mode={run.workspace_mode}
                  >
                    {pickingRuns && (
                      <label className="compare-select inline-flex cursor-pointer items-center pl-2">
                        <input
                          type="checkbox"
                          className="size-4 rounded border-input accent-primary"
                          checked={selected}
                          disabled={!selected && selectedIds.length >= MAX_COMPARE_RUNS}
                          aria-label={t("选择 {title} 进行对比", { title: run.title })}
                          onChange={(event) =>
                            setChosenIds(
                              event.currentTarget.checked
                                ? [...selectedIds, run.run_id]
                                : selectedIds.filter((id) => id !== run.run_id),
                            )
                          }
                        />
                      </label>
                    )}

                    <button
                      type="button"
                      className={cn(
                        "oracle-card-trigger flex min-w-0 flex-1 cursor-pointer items-center justify-between gap-4 py-3 text-left outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
                        pickingRuns ? "pr-2 pl-1" : "px-2",
                      )}
                      onClick={() =>
                        onNavigate({
                          kind: "run",
                          runId: run.run_id,
                          view: "topology",
                        })
                      }
                    >
                      <div className="flex min-w-0 flex-col gap-1">
                        <div className="flex min-w-0 items-center gap-2">
                          <StatusDot
                            tone={statusDotTone(meta.variant)}
                            pulse={meta.variant === "live"}
                            className="size-1.5"
                          />
                          <strong className="truncate text-sm font-medium tracking-tight text-foreground">
                            {run.title}
                          </strong>
                        </div>
                        <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 pl-3.5 text-xs text-muted-foreground tabular-nums">
                          {run.workspace_name && (
                            <>
                              <span className="text-foreground/75">{run.workspace_name}</span>
                              <span className="text-muted-foreground/45" aria-hidden="true">·</span>
                            </>
                          )}
                          <span>{modeLabel}</span>
                          {run.workflow_name && (
                            <>
                              <span className="text-muted-foreground/45" aria-hidden="true">·</span>
                              <span>{run.workflow_name}</span>
                            </>
                          )}
                          {run.worktree_branch && (
                            <>
                              <span className="text-muted-foreground/45" aria-hidden="true">·</span>
                              <span className="inline-flex items-center gap-1 font-mono text-2xs">
                                <GitBranch className="size-3 shrink-0" aria-hidden="true" />
                                <span>{run.worktree_branch}</span>
                              </span>
                            </>
                          )}
                          <span className="text-muted-foreground/45" aria-hidden="true">·</span>
                          <span className="font-mono text-2xs">{run.run_id}</span>
                        </div>
                      </div>

                      <div className="flex shrink-0 items-center gap-3 text-xs tabular-nums">
                        <span className={cn("font-medium", statusTextTone(meta.variant))}>
                          {meta.label}
                        </span>
                        {compactTime && (
                          <span className="font-mono text-2xs text-muted-foreground">
                            {compactTime}
                          </span>
                        )}
                        <ArrowUpRight
                          className="size-3.5 text-muted-foreground/70"
                          aria-hidden="true"
                        />
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}

          {comparedRuns && (
            <RunComparison
              runs={comparedRuns}
              onClose={() => setComparedRuns(null)}
              onEvidence={openCompareEvidence}
            />
          )}
        </div>
      </main>
    </div>
  );
}

import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  FileDiff,
  FolderTree,
  GitBranch,
  RefreshCw,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  getProjectGitDiff,
  type ProjectGitDiffFileView,
  type ProjectGitDiffResponse,
  type ZeusProjectView,
} from "../../api/zeusClient";
import { useT } from "../../i18n";
import { copyTextToClipboard } from "../../lib/clipboard";
import { cn } from "../../lib/cn";
import {
  parseUnifiedDiffLines,
  shouldAutoCollapseDiff,
} from "../../lib/diffFileTree";
import { Button } from "../ui/button";
import { DiffFileTree } from "./DiffFileTree";

export interface DiffPanelProps {
  projectSlug: string | null;
  projects: readonly ZeusProjectView[];
  expandedWidth: boolean;
  refreshKey?: number;
}

function fileStatusTag(status: ProjectGitDiffFileView["status"]): string {
  switch (status) {
    case "added":
      return "A";
    case "deleted":
      return "D";
    case "renamed":
      return "R";
    case "untracked":
      return "U";
    case "copied":
      return "C";
    case "unmerged":
      return "!";
    default:
      return "M";
  }
}

function fileStatusClass(status: ProjectGitDiffFileView["status"]): string {
  switch (status) {
    case "added":
    case "untracked":
      return "text-[var(--ok)]";
    case "deleted":
    case "unmerged":
      return "text-[var(--bad)]";
    default:
      return "text-[var(--warn)]";
  }
}

export function DiffPanel({
  projectSlug,
  projects,
  expandedWidth,
  refreshKey = 0,
}: DiffPanelProps) {
  const t = useT();
  const [manualSlug, setManualSlug] = useState<string | null>(null);
  const [data, setData] = useState<ProjectGitDiffResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [treeOpen, setTreeOpen] = useState(true);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [collapsedFiles, setCollapsedFiles] = useState<Record<string, boolean>>({});
  const [copiedPath, setCopiedPath] = useState<string | null>(null);

  const fileSectionRefs = useRef<Map<string, HTMLElement>>(new Map());
  const abortRef = useRef<AbortController | null>(null);

  const selectableProjects = useMemo(
    () => projects.filter((p) => !p.is_archived),
    [projects],
  );

  const activeSlug = useMemo(() => {
    if (manualSlug && projects.some((p) => p.slug === manualSlug)) {
      return manualSlug;
    }
    if (projectSlug) return projectSlug;
    if (selectableProjects.length > 0) return selectableProjects[0].slug;
    return projects[0]?.slug ?? null;
  }, [manualSlug, projectSlug, projects, selectableProjects]);

  const loadDiff = useCallback(async () => {
    if (!activeSlug) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    setError(null);
    try {
      const res = await getProjectGitDiff(activeSlug, controller.signal);
      if (controller.signal.aborted) return;
      setData(res);
      const files = res.files ?? [];
      setSelectedPath((prev) =>
        prev && files.some((f) => f.path === prev) ? prev : (files[0]?.path ?? null),
      );
      const initialCollapse: Record<string, boolean> = {};
      for (const file of files) {
        initialCollapse[file.path] = shouldAutoCollapseDiff(file);
      }
      setCollapsedFiles(initialCollapse);
    } catch (err) {
      if (controller.signal.aborted) return;
      setError(err instanceof Error ? err.message : t("加载项目 Git 变更失败"));
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [activeSlug, t]);

  useEffect(() => {
    void loadDiff();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadDiff, refreshKey]);

  const files = useMemo(() => data?.files ?? [], [data?.files]);

  const handleSelectFile = useCallback((path: string) => {
    setSelectedPath(path);
    setCollapsedFiles((prev) => (prev[path] ? { ...prev, [path]: false } : prev));
    window.requestAnimationFrame(() => {
      const el = fileSectionRefs.current.get(path);
      el?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }, []);

  const handleToggleFileCollapse = useCallback((path: string) => {
    setCollapsedFiles((prev) => ({ ...prev, [path]: !prev[path] }));
  }, []);

  const handleCopyPath = useCallback(async (path: string) => {
    const ok = await copyTextToClipboard(path);
    if (ok) {
      setCopiedPath(path);
      window.setTimeout(() => {
        setCopiedPath((cur) => (cur === path ? null : cur));
      }, 1500);
    }
  }, []);

  if (!activeSlug) {
    return (
      <div
        data-testid="diff-panel"
        className="flex min-h-0 min-w-0 flex-1 flex-col items-center justify-center gap-2 px-4 py-10 text-center text-xs text-muted-foreground"
      >
        <FileDiff className="size-5 text-muted-foreground/60" aria-hidden="true" />
        <p className="m-0 font-medium text-balance text-foreground">{t("暂无可查看变更的项目")}</p>
        <p className="m-0 max-w-[240px] text-2xs leading-relaxed text-pretty text-muted-foreground">
          {t("在左侧注册或关联本地 Git 仓库后，可在此实时检视工作区文件树与 Diff。")}
        </p>
      </div>
    );
  }

  return (
    <div
      data-testid="diff-panel"
      data-project-slug={activeSlug}
      className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
    >
      {/* Summary & Project Switcher Bar */}
      <div className="flex shrink-0 flex-col gap-1.5 border-b border-border/70 bg-secondary/40 px-3 py-2">
        <div className="flex min-w-0 items-center justify-between gap-2">
          {projects.length > 1 ? (
            <select
              aria-label={t("切换查看 Diff 的项目")}
              data-testid="diff-project-select"
              value={activeSlug}
              onChange={(e) => setManualSlug(e.currentTarget.value)}
              className="h-7 min-w-0 flex-1 cursor-pointer truncate rounded-md border border-border/80 bg-background px-2 text-2xs font-medium text-foreground outline-none focus:border-ring"
            >
              {projects.map((proj) => (
                <option key={proj.slug} value={proj.slug}>
                  {proj.name} ({proj.slug})
                </option>
              ))}
            </select>
          ) : (
            <span className="min-w-0 flex-1 truncate text-xs font-medium text-foreground">
              {data?.project_name ?? activeSlug}
            </span>
          )}

          <div className="flex shrink-0 items-center gap-0.5">
            {files.length > 0 && (
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                data-testid="diff-tree-toggle"
                aria-pressed={treeOpen}
                aria-label={treeOpen ? t("隐藏文件树") : t("显示文件树")}
                title={treeOpen ? t("隐藏文件树") : t("显示文件树")}
                onClick={() => setTreeOpen((v) => !v)}
                className={cn(
                  "text-muted-foreground hover:text-foreground",
                  treeOpen && "bg-muted/70 text-foreground",
                )}
              >
                <FolderTree className="size-3.5" aria-hidden="true" />
              </Button>
            )}
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              data-testid="diff-refresh-btn"
              disabled={loading}
              aria-label={t("刷新 Git 变更")}
              title={t("刷新")}
              onClick={() => void loadDiff()}
              className="text-muted-foreground hover:text-foreground"
            >
              <RefreshCw
                className={cn("size-3.5", loading && "animate-spin")}
                aria-hidden="true"
              />
            </Button>
          </div>
        </div>

        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-3xs tabular-nums text-muted-foreground">
          <span className="inline-flex min-w-0 items-center gap-1">
            <GitBranch className="size-3 shrink-0" aria-hidden="true" />
            <span className="truncate">{data?.branch ?? "—"}</span>
          </span>
          <span aria-hidden="true">·</span>
          <span>{t("{count} 个文件", { count: data?.total_files ?? files.length })}</span>
          <span aria-hidden="true">·</span>
          <span className="text-[var(--ok)]">+{data?.total_additions ?? 0}</span>
          <span className="text-[var(--bad)]">-{data?.total_deletions ?? 0}</span>
        </div>
      </div>

      {/* Body states */}
      {loading && !data ? (
        <div className="px-4 py-8 text-center text-xs text-muted-foreground">
          {t("正在读取工作区 Git Diff…")}
        </div>
      ) : error ? (
        <div className="mx-3.5 my-3 border-l-2 border-l-error/75 py-1 pl-2.5 text-xs text-error-foreground">
          {error}
        </div>
      ) : data && !data.is_git_repo ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-1.5 px-4 py-10 text-center text-xs text-muted-foreground">
          <GitBranch className="size-4 opacity-60" aria-hidden="true" />
          <span>{t("该项目目录不是 Git 仓库")}</span>
        </div>
      ) : files.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-1.5 px-4 py-10 text-center text-xs text-muted-foreground">
          <Check className="size-4 text-[var(--ok)]" aria-hidden="true" />
          <span className="font-medium text-balance text-foreground">{t("工作区干净，暂无未提交变更")}</span>
        </div>
      ) : (
        <div
          className={cn(
            "flex min-h-0 min-w-0 flex-1 overflow-hidden",
            expandedWidth ? "flex-row" : "flex-col",
          )}
        >
          {treeOpen && (
            <div
              className={cn(
                "shrink-0 overflow-y-auto bg-muted/25",
                expandedWidth
                  ? "w-[210px] border-r border-border/70"
                  : "max-h-48 border-b border-border/70",
              )}
            >
              <DiffFileTree
                files={files}
                expansionKey={`${activeSlug}:${data?.branch ?? "default"}`}
                selectedPath={selectedPath}
                onSelectFile={handleSelectFile}
              />
            </div>
          )}

          {/* Unified Diff Viewer */}
          <div className="min-h-0 min-w-0 flex-1 overflow-y-auto divide-y divide-border/70">
            {files.map((file) => {
              const isCollapsed = Boolean(collapsedFiles[file.path]);
              const isSelected = selectedPath === file.path;
              const isCopied = copiedPath === file.path;
              const parsedLines = isCollapsed || file.is_binary ? [] : parseUnifiedDiffLines(file.diff);

              return (
                <section
                  key={file.path}
                  ref={(el) => {
                    if (el) {
                      fileSectionRefs.current.set(file.path, el);
                    } else {
                      fileSectionRefs.current.delete(file.path);
                    }
                  }}
                  data-diff-file-section={file.path}
                  className="min-w-0"
                >
                  <div
                    className={cn(
                      "sticky top-0 z-10 flex min-w-0 items-center gap-1.5 border-b border-border/60 px-2.5 py-1.5",
                      isSelected ? "bg-muted/75" : "bg-secondary/50",
                    )}
                  >
                    <button
                      type="button"
                      onClick={() => handleToggleFileCollapse(file.path)}
                      aria-expanded={!isCollapsed}
                      className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 text-left"
                    >
                      {isCollapsed ? (
                        <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                      ) : (
                        <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                      )}
                      <span
                        className={cn(
                          "shrink-0 font-mono text-3xs font-medium",
                          fileStatusClass(file.status),
                        )}
                      >
                        {fileStatusTag(file.status)}
                      </span>
                      <span
                        title={file.path}
                        className="min-w-0 flex-1 truncate font-mono text-2xs font-medium text-foreground"
                      >
                        {file.path}
                      </span>
                    </button>

                    <span className="flex shrink-0 items-center gap-1 font-mono text-3xs tabular-nums">
                      {file.additions > 0 && (
                        <span className="text-[var(--ok)]">+{file.additions}</span>
                      )}
                      {file.deletions > 0 && (
                        <span className="text-[var(--bad)]">-{file.deletions}</span>
                      )}
                    </span>

                    <button
                      type="button"
                      data-diff-copy-path={file.path}
                      onClick={() => void handleCopyPath(file.path)}
                      aria-label={t("复制路径 {path}", { path: file.path })}
                      title={isCopied ? t("已复制路径") : t("复制路径")}
                      className="inline-flex size-5 shrink-0 cursor-pointer items-center justify-center rounded text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                    >
                      {isCopied ? (
                        <Check className="size-3 text-[var(--ok)]" aria-hidden="true" />
                      ) : (
                        <Copy className="size-3" aria-hidden="true" />
                      )}
                    </button>
                  </div>

                  {!isCollapsed && (
                    <div className="min-w-0">
                      {file.is_binary ? (
                        <div className="px-3 py-2.5 text-2xs text-muted-foreground">
                          {t("二进制文件变更，已省略内容预览。")}
                        </div>
                      ) : parsedLines.length === 0 ? (
                        <div className="px-3 py-2.5 text-2xs text-muted-foreground">
                          {t("无文本内容差异。")}
                        </div>
                      ) : (
                        <div className="min-w-0 overflow-x-auto bg-background">
                          <div className="w-max min-w-full font-mono text-2xs leading-[1.55]">
                            {parsedLines.map((line, index) => (
                              <div
                                key={`${file.path}:${index}`}
                                className={cn(
                                  "flex min-w-0 items-stretch px-2",
                                  line.kind === "add" && "bg-[var(--ok-soft)] text-[var(--ok)]",
                                  line.kind === "del" && "bg-[var(--bad-soft)] text-[var(--bad)]",
                                  line.kind === "hunk" && "bg-muted/50 text-muted-foreground",
                                  line.kind === "header" && "text-muted-foreground/75",
                                  line.kind === "context" && "text-foreground/90",
                                )}
                              >
                                <span className="w-8 shrink-0 pr-1.5 text-right text-3xs tabular-nums text-muted-foreground/60 select-none">
                                  {line.oldLine ?? ""}
                                </span>
                                <span className="w-8 shrink-0 pr-2 text-right text-3xs tabular-nums text-muted-foreground/60 select-none">
                                  {line.newLine ?? ""}
                                </span>
                                <span className="whitespace-pre pr-2">{line.text}</span>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                      {file.truncated && (
                        <div className="border-t border-border/50 bg-muted/30 px-3 py-1.5 text-3xs text-muted-foreground">
                          {t("内容较长，后端已截断部分 Diff 输出。")}
                        </div>
                      )}
                    </div>
                  )}
                </section>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

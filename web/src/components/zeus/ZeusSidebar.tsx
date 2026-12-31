import {
  Check,
  ChevronDown,
  ChevronRight,
  History,
  Inbox,
  Layers,
  PanelLeft,
  Pencil,
  RefreshCw,
  Settings,
  StickyNote,
} from "lucide-react";

import type { ZeusProjectView, ZeusThreadSummary } from "../../api/zeusClient";
import { useT } from "../../i18n";
import { cn } from "../../lib/cn";
import type { AppRoute } from "../../state/routes";
import { OlympusMark } from "../OlympusMark";
import { ProjectSidebarSection } from "../ProjectSidebarSection";
import { Button } from "../ui/button";
import { ScrollArea } from "../ui/scroll-area";
import { StatusDot } from "../ui/status-dot";
import { formatChapterDate } from "./helpers";

export interface ZeusSidebarProps {
  activeMode: "zeus" | "context" | "settings";
  threadId?: string;
  isFocusedHistorical: boolean;
  isSidebarVisible: boolean;
  isSidebarPeek: boolean;
  sidebarPinned: boolean;
  runningCount: number;
  pendingCount: number;
  effectivePendingCount: number;
  hasDockPendingEscalations: boolean;
  projects: ZeusProjectView[];
  unreadRunIds?: ReadonlySet<string>;
  threads: ZeusThreadSummary[];
  chaptersOpen: boolean;
  canHandoff: boolean;
  handingOff: boolean;
  renamingId: string | null;
  renameDraft: string;
  onOpenHoverPeek: () => void;
  onScheduleCloseHoverPeek: () => void;
  onToggleSidebarPin: () => void;
  onDismissPeekOnSelect: () => void;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onFocusEscalationDock: () => void;
  onInsertProjectMention: (slug: string) => void;
  onOpenProjectRail: (slug: string) => void;
  onProjectUpdated: (project: ZeusProjectView) => void;
  onMarkRunVisited?: (runId: string, updatedAt?: string) => void;
  onProjectInteractionActiveChange: (active: boolean) => void;
  onToggleChaptersOpen: () => void;
  onHandoffChapter: () => void;
  onSelectChapter: (th: ZeusThreadSummary) => void;
  onStartRename: (threadId: string, title: string) => void;
  onRenameDraftChange: (value: string) => void;
  onCommitRename: (threadId: string) => void;
  onCancelRename: () => void;
}

export function ZeusSidebar({
  activeMode,
  threadId,
  isFocusedHistorical,
  isSidebarVisible,
  isSidebarPeek,
  sidebarPinned,
  runningCount,
  pendingCount,
  effectivePendingCount,
  hasDockPendingEscalations,
  projects,
  unreadRunIds,
  threads,
  chaptersOpen,
  canHandoff,
  handingOff,
  renamingId,
  renameDraft,
  onOpenHoverPeek,
  onScheduleCloseHoverPeek,
  onToggleSidebarPin,
  onDismissPeekOnSelect,
  onNavigate,
  onFocusEscalationDock,
  onInsertProjectMention,
  onOpenProjectRail,
  onProjectUpdated,
  onMarkRunVisited,
  onProjectInteractionActiveChange,
  onToggleChaptersOpen,
  onHandoffChapter,
  onSelectChapter,
  onStartRename,
  onRenameDraftChange,
  onCommitRename,
  onCancelRename,
}: ZeusSidebarProps) {
  const t = useT();

  return (
    <>
      {/* ── Always-Anchored Top-Left Sidebar Toggle (0px jump across collapsed / hover-peek / pinned) ── */}
      <Button
        type="button"
        id="zeus-sidebar-toggle"
        variant="ghost"
        size="icon-sm"
        aria-label={t("展开或收起侧边栏")}
        aria-expanded={isSidebarVisible}
        title={sidebarPinned ? t("收起侧边栏") : t("固定展开侧边栏")}
        className="absolute top-3 left-3 z-50 text-primary/85 hover:bg-accent hover:text-primary"
        onMouseEnter={onOpenHoverPeek}
        onMouseLeave={onScheduleCloseHoverPeek}
        onClick={onToggleSidebarPin}
      >
        <PanelLeft className="size-4" />
      </Button>

      {/* ── Unified Left Sidebar (Collapsed / Hover-Peek Overlay / Docked Pinned) ── */}
      <aside
        id="zeus-sidebar"
        aria-label={t("工作台导航")}
        data-state={sidebarPinned ? "pinned" : isSidebarPeek ? "peek" : "closed"}
        inert={!isSidebarVisible}
        onMouseEnter={onOpenHoverPeek}
        onMouseLeave={onScheduleCloseHoverPeek}
        className={cn(
          "h-full w-[clamp(248px,16.5rem,308px)] shrink-0 flex-col border-r border-sidebar-border bg-sidebar",
          sidebarPinned
            ? "relative z-30 flex"
            : isSidebarPeek
              ? "absolute inset-y-0 left-0 z-40 flex shadow-popover"
              : "hidden",
        )}
      >
        {/* Brand Header aligned right beside the anchored top-left toggle */}
        <div className="flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between gap-2 pr-3 pl-12">
          <button
            type="button"
            className="flex min-w-0 cursor-pointer items-center gap-2 rounded-lg px-1 py-1 text-left transition-colors hover:bg-sidebar-row-hover"
            onClick={() => {
              onDismissPeekOnSelect();
              onNavigate({ kind: "zeus" });
            }}
          >
            <OlympusMark size={20} className="shrink-0" />
            <span className="truncate font-display text-[0.9375rem] font-medium tracking-tight text-sidebar-foreground">
              Olympus4SWE
            </span>
          </button>
        </div>

        {/* Core Navigation Stack */}
        <ScrollArea className="flex-1 px-2.5 py-1.5">
          <div className="flex flex-col gap-5 pb-4">
            <nav className="flex flex-col gap-0.5" aria-label={t("主导航")}>
              {/* 1. Persistent Continuous Zeus Agent */}
              <button
                type="button"
                id="zeus-nav-agent"
                data-active={activeMode === "zeus" && !isFocusedHistorical ? "true" : "false"}
                className={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs font-medium transition-colors",
                  activeMode === "zeus" && !isFocusedHistorical
                    ? "bg-sidebar-row-selected text-sidebar-foreground shadow-2xs"
                    : "text-sidebar-foreground hover:bg-sidebar-row-hover",
                )}
                onClick={() => {
                  onDismissPeekOnSelect();
                  onNavigate({ kind: "zeus" });
                }}
              >
                <span className="inline-flex min-w-0 items-center gap-2">
                  <OlympusMark size={16} className="shrink-0" />
                  <span className="truncate font-display text-sm font-medium">Zeus</span>
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="text-3xs text-sidebar-muted-foreground">
                    {runningCount > 0 ? t("推进中") : t("常驻")}
                  </span>
                  <StatusDot
                    tone={pendingCount > 0 ? "warn" : runningCount > 0 ? "live" : "ok"}
                    pulse={runningCount > 0}
                    className="size-1.5"
                  />
                </span>
              </button>

              {/* 2. Pending Rulings (Attention Inbox) */}
              <button
                type="button"
                id="zeus-nav-inbox"
                data-pending={effectivePendingCount > 0 ? "true" : "false"}
                className={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                  effectivePendingCount > 0
                    ? "font-medium text-sidebar-foreground hover:bg-sidebar-row-hover"
                    : "text-sidebar-foreground hover:bg-sidebar-row-hover",
                )}
                onClick={() => {
                  onDismissPeekOnSelect();
                  if (hasDockPendingEscalations) {
                    onFocusEscalationDock();
                  } else if (activeMode !== "zeus") {
                    onNavigate({ kind: "zeus" });
                  }
                }}
              >
                <span className="inline-flex min-w-0 items-center gap-2">
                  <Inbox className="size-3.5 shrink-0 text-primary/85" />
                  <span className="truncate">{t("待我拍板")}</span>
                </span>
                {effectivePendingCount > 0 && (
                  <span className="inline-flex shrink-0 items-center gap-1.5 font-mono text-2xs font-medium tabular-nums text-warning-foreground">
                    <StatusDot tone="warn" className="size-1.5" />
                    <span>{effectivePendingCount}</span>
                  </span>
                )}
              </button>

              {/* 3. Nyx Sticky-Notes Memory (dedicated sidebar row, moved out of header) */}
              <button
                type="button"
                id="zeus-nyx-toggle"
                data-active={activeMode === "context" ? "true" : "false"}
                className={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                  activeMode === "context"
                    ? "bg-sidebar-row-selected font-medium text-sidebar-foreground shadow-2xs"
                    : "text-sidebar-foreground hover:bg-sidebar-row-hover",
                )}
                onClick={() => {
                  onDismissPeekOnSelect();
                  onNavigate({ kind: "context" });
                }}
              >
                <span className="inline-flex min-w-0 items-center gap-2">
                  <StickyNote className="size-3.5 shrink-0 text-primary" />
                  <span className="truncate">{t("记忆与上下文")}</span>
                </span>
              </button>

              {/* 4. All Runs / L2 Ariadne */}
              <button
                type="button"
                id="zeus-all-runs"
                className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-sidebar-foreground transition-colors hover:bg-sidebar-row-hover"
                onClick={() => {
                  onDismissPeekOnSelect();
                  onNavigate({ kind: "runs" });
                }}
              >
                <span className="inline-flex min-w-0 items-center gap-2">
                  <Layers className="size-3.5 shrink-0 text-primary/85" />
                  <span className="truncate">{t("全部运行")}</span>
                </span>
                {runningCount > 0 && (
                  <span className="inline-flex shrink-0 items-center gap-1.5 font-mono text-2xs font-medium tabular-nums text-info-foreground">
                    <StatusDot tone="live" pulse className="size-1.5" />
                    <span>{runningCount}</span>
                  </span>
                )}
              </button>
            </nav>

            {/* Projects */}
            <ProjectSidebarSection
              projects={projects}
              unreadRunIds={unreadRunIds}
              onMentionProject={(slug) => {
                onDismissPeekOnSelect();
                onInsertProjectMention(slug);
              }}
              onOpenProjectRail={(slug) => {
                onDismissPeekOnSelect();
                if (activeMode !== "zeus") onNavigate({ kind: "zeus" });
                onOpenProjectRail(slug);
              }}
              onOpenProjectRuns={(slug) => {
                onDismissPeekOnSelect();
                onNavigate({ kind: "runs", projectSlug: slug });
              }}
              onOpenRun={(runId) => {
                onDismissPeekOnSelect();
                onNavigate({ kind: "run", runId, view: "topology" });
              }}
              onMarkRunVisited={onMarkRunVisited}
              onProjectUpdated={onProjectUpdated}
              onInteractionActiveChange={onProjectInteractionActiveChange}
            />

            {/* Collapsible Auto-Titled Chapter Archive */}
            <section className="flex flex-col gap-1">
              <div className="flex items-center justify-between gap-1.5 px-2">
                <button
                  type="button"
                  id="zeus-chapters-toggle"
                  className="inline-flex min-w-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded px-0.5 py-0.5 text-3xs font-medium uppercase tracking-wide text-sidebar-muted-foreground hover:text-sidebar-foreground"
                  onClick={onToggleChaptersOpen}
                >
                  {chaptersOpen ? (
                    <ChevronDown className="size-3 shrink-0" />
                  ) : (
                    <ChevronRight className="size-3 shrink-0" />
                  )}
                  <span className="truncate">{t("过往章节")}</span>
                  {threads.length > 0 && (
                    <span className="shrink-0 font-mono text-3xs opacity-75">
                      ({threads.length})
                    </span>
                  )}
                </button>
                {canHandoff && (
                  <button
                    type="button"
                    className="inline-flex shrink-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 text-3xs font-medium text-primary hover:bg-sidebar-row-hover"
                    title={t("保存交接摘要并轻装进入下一阶段")}
                    onClick={onHandoffChapter}
                    disabled={handingOff}
                  >
                    <RefreshCw className={cn("size-2.5 shrink-0", handingOff && "animate-spin")} />
                    <span>{t("交接")}</span>
                  </button>
                )}
              </div>

              {chaptersOpen && (
                <>
                  {threads.length === 0 ? (
                    <p className="px-2.5 py-1 text-xs text-sidebar-muted-foreground">
                      {t("尚无历史章节")}
                    </p>
                  ) : (
                    <ul className="m-0 flex list-none flex-col gap-0.5 p-0" id="zeus-chapter-list">
                      {threads.map((th, idx) => {
                        const isSelected =
                          activeMode === "zeus" &&
                          (isFocusedHistorical ? th.thread_id === threadId : idx === 0);
                        const isEditing = renamingId === th.thread_id;
                        return (
                          <li key={th.thread_id} className="group flex items-center gap-1">
                            {isEditing ? (
                              <div className="flex w-full items-center gap-1 px-1.5 py-0.5">
                                <input
                                  type="text"
                                  autoFocus
                                  className="h-7 min-w-0 flex-1 rounded-md border border-ring bg-card px-2 text-xs text-foreground outline-none"
                                  value={renameDraft}
                                  onChange={(e) => onRenameDraftChange(e.currentTarget.value)}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") onCommitRename(th.thread_id);
                                    if (e.key === "Escape") onCancelRename();
                                  }}
                                />
                                <button
                                  type="button"
                                  className="inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md bg-primary text-primary-foreground"
                                  aria-label={t("保存")}
                                  onClick={() => onCommitRename(th.thread_id)}
                                >
                                  <Check className="size-3" />
                                </button>
                              </div>
                            ) : (
                              <>
                                <button
                                  type="button"
                                  data-thread-id={th.thread_id}
                                  data-active={isSelected ? "true" : "false"}
                                  className={cn(
                                    "flex min-w-0 flex-1 cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                                    isSelected
                                      ? "bg-sidebar-row-selected font-medium text-sidebar-foreground shadow-2xs"
                                      : "text-sidebar-muted-foreground hover:bg-sidebar-row-hover hover:text-sidebar-foreground",
                                  )}
                                  onClick={() => {
                                    onDismissPeekOnSelect();
                                    onSelectChapter(th);
                                  }}
                                >
                                  <span className="inline-flex min-w-0 items-center gap-1.5">
                                    <History className="size-3 shrink-0 text-primary/75" />
                                    <span className="truncate">{th.title}</span>
                                  </span>
                                  <span className="shrink-0 font-mono text-3xs opacity-70">
                                    {formatChapterDate(th.updated_at)}
                                  </span>
                                </button>
                                <button
                                  type="button"
                                  className="hover-reveal-opacity mr-1 inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md text-sidebar-muted-foreground transition-opacity hover:bg-sidebar-row-selected hover:text-sidebar-foreground"
                                  title={t("重命名章节")}
                                  aria-label={t("重命名章节")}
                                  onClick={() => onStartRename(th.thread_id, th.title)}
                                >
                                  <Pencil className="size-3" />
                                </button>
                              </>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </>
              )}
            </section>
          </div>
        </ScrollArea>

        {/* Bottom Pinned Settings Entry */}
        <div className="shrink-0 border-t border-sidebar-border p-2.5">
          <button
            type="button"
            id="zeus-nav-settings"
            data-active={activeMode === "settings" ? "true" : "false"}
            className={cn(
              "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors",
              activeMode === "settings"
                ? "bg-sidebar-row-selected font-medium text-sidebar-foreground shadow-2xs"
                : "text-sidebar-foreground hover:bg-sidebar-row-hover",
            )}
            onClick={() => {
              onDismissPeekOnSelect();
              onNavigate({ kind: "settings" });
            }}
          >
            <span className="inline-flex items-center gap-2">
              <Settings className="size-3.5 shrink-0 text-primary/85" />
              <span>{t("设置")}</span>
            </span>
            <span
              className="inline-block size-2 rounded-full bg-primary"
              aria-hidden="true"
            />
          </button>
        </div>
      </aside>
    </>
  );
}

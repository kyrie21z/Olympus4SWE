import {
  ArrowUpRight,
  Download,
  Keyboard,
  Languages,
  MessageSquareText,
  Moon,
  MoreHorizontal,
  PanelRight,
  Search,
  Settings,
  Sparkles,
  StickyNote,
  Sun,
} from "lucide-react";

import { LocaleToggle, useT } from "../../i18n";
import { cn } from "../../lib/cn";
import type { LiveStageSelection } from "../../lib/deliberationPlayback";
import type { AppRoute } from "../../state/routes";
import type { Theme } from "../../state/workbench";
import { OlympusMark } from "../OlympusMark";
import { GitPrStatusControl } from "../GitPrStatusControl";
import { Button } from "../ui/button";
import { Kbd } from "../ui/kbd";
import { Popover, PopoverPopup, PopoverTrigger } from "../ui/popover";
import { Separator } from "../ui/separator";
import { StatusDot } from "../ui/status-dot";

export interface ZeusTopbarProps {
  activeMode: "zeus" | "context" | "settings";
  sidebarPinned: boolean;
  showChapterSubtitle: boolean;
  activeChapterTitle: string;
  runningCount: number;
  effectivePendingCount: number;
  hasDockPendingEscalations: boolean;
  dockExpanded: boolean;
  liveStageSelection: LiveStageSelection;
  liveStageExpanded: boolean;
  isMac: boolean;
  modKeyLabel: string;
  moreMenuOpen: boolean;
  canHandoff: boolean;
  handingOff: boolean;
  isThreadBusyForHandoff: boolean;
  canExportMarkdown: boolean;
  theme: Theme;
  recallProjectSlug: string | null;
  recallProjectTitle: string | null;
  isProjectRailOpen: boolean;
  isSideChatOpen: boolean;
  projectRailEmptyOpen: boolean;
  onFocusEscalationDock: () => void;
  onToggleLiveStageExpanded: () => void;
  onOpenCommandPalette: () => void;
  onMoreMenuOpenChange: (open: boolean) => void;
  onHandoffChapter: () => void;
  onExportMarkdown: () => void;
  onSetTheme: (theme: Theme) => void;
  onOpenShortcuts: () => void;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onToggleSideChat: () => void;
  onToggleProjectRailFromTopbar: () => void;
  onProjectRailEmptyOpenChange: (open: boolean) => void;
  onToggleSidebarPin: () => void;
  onToast?: (message: string) => void;
}

export function ZeusTopbar({
  activeMode,
  sidebarPinned,
  showChapterSubtitle,
  activeChapterTitle,
  runningCount,
  effectivePendingCount,
  hasDockPendingEscalations,
  dockExpanded,
  liveStageSelection,
  liveStageExpanded,
  isMac,
  modKeyLabel,
  moreMenuOpen,
  canHandoff,
  handingOff,
  isThreadBusyForHandoff,
  canExportMarkdown,
  theme,
  recallProjectSlug,
  recallProjectTitle,
  isProjectRailOpen,
  isSideChatOpen,
  projectRailEmptyOpen,
  onFocusEscalationDock,
  onToggleLiveStageExpanded,
  onOpenCommandPalette,
  onMoreMenuOpenChange,
  onHandoffChapter,
  onExportMarkdown,
  onSetTheme,
  onOpenShortcuts,
  onNavigate,
  onToggleSideChat,
  onToggleProjectRailFromTopbar,
  onProjectRailEmptyOpenChange,
  onToggleSidebarPin,
  onToast,
}: ZeusTopbarProps) {
  const t = useT();

  return (
    <header
      id="zeus-topbar"
      data-testid="zeus-topbar"
      data-seamless="true"
      className={cn(
        "relative z-20 flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between gap-3 bg-background pr-4 sm:pr-5",
        sidebarPinned ? "pl-5" : "pl-12",
      )}
    >
      <div className="flex min-w-0 flex-1 items-center gap-2.5 overflow-hidden">
        {activeMode === "zeus" && (
          <>
            <div className="flex min-w-0 items-center gap-2">
              {!sidebarPinned && <OlympusMark size={18} className="shrink-0" />}
              <h1 className="zeus-title truncate font-display text-sm font-medium tracking-tight text-foreground">
                {t("Zeus · 主控对话")}
              </h1>
              {showChapterSubtitle && (
                <span className="hidden max-w-[200px] truncate text-xs text-muted-foreground/65 md:inline">
                  · {activeChapterTitle}
                </span>
              )}
            </div>

            {/* Live Attention Indicator — quiet metadata at rest; sole amber emphasis when decisions await */}
            <Button
              type="button"
              id="zeus-live-capsule"
              variant={effectivePendingCount > 0 ? "outline" : "ghost"}
              size="compact"
              data-pending={effectivePendingCount > 0 ? "true" : "false"}
              aria-expanded={hasDockPendingEscalations ? dockExpanded : undefined}
              aria-controls={hasDockPendingEscalations ? "zeus-escalation-dock" : undefined}
              title={hasDockPendingEscalations ? t("点击展开输入框上方的裁决台") : undefined}
              onClick={() => {
                if (hasDockPendingEscalations) {
                  onFocusEscalationDock();
                }
              }}
              className={cn(
                "tabular-nums",
                effectivePendingCount > 0
                  ? "gap-1.5 border-warning/40 bg-warning-surface text-xs font-medium text-warning-foreground hover:bg-warning-surface"
                  : cn(
                      "gap-1.5 px-1.5 text-2xs font-normal text-muted-foreground/70 hover:bg-transparent hover:text-muted-foreground",
                      runningCount === 0 && "hidden sm:inline-flex",
                    ),
              )}
            >
              {(effectivePendingCount > 0 || runningCount > 0) && (
                <StatusDot
                  tone={effectivePendingCount > 0 ? "warn" : "live"}
                  pulse={runningCount > 0}
                />
              )}
              <span className="truncate">
                {t("{running} 项推进中 · {pending} 项待裁决", {
                  running: runningCount,
                  pending: effectivePendingCount,
                })}
              </span>
            </Button>

            {liveStageSelection.recommendedTab !== null && (
              <Button
                type="button"
                id="zeus-live-stage-drawer-trigger"
                data-testid="live-stage-drawer-trigger"
                variant="ghost"
                size="compact"
                aria-expanded={liveStageExpanded}
                onClick={onToggleLiveStageExpanded}
                className="inline-flex gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground xl:hidden"
                title={t("展开实时执行舞台悬浮窗")}
              >
                <StatusDot
                  tone={liveStageSelection.isLiveActivity ? "live" : "ok"}
                  pulse={liveStageSelection.isLiveActivity}
                />
                <span>
                  {liveStageSelection.recommendedTab === "theater"
                    ? t("Olympus Council · 议事席")
                    : t("实时舞台 · 执行进度")}
                </span>
              </Button>
            )}
          </>
        )}

        {activeMode === "context" && (
          <div className="flex items-center gap-2">
            {!sidebarPinned && <OlympusMark size={18} className="shrink-0" />}
            <StickyNote className="size-3.5 text-muted-foreground" />
            <h1 className="font-display text-sm font-medium tracking-tight text-foreground">
              {t("Nyx 记忆便签")}
            </h1>
          </div>
        )}

        {activeMode === "settings" && (
          <div className="flex items-center gap-2">
            {!sidebarPinned && <OlympusMark size={18} className="shrink-0" />}
            <Settings className="size-3.5 text-muted-foreground" />
            <h1 className="font-display text-sm font-medium tracking-tight text-foreground">
              {t("工作台设置")}
            </h1>
          </div>
        )}
      </div>

      <div className="flex shrink-0 items-center gap-1">
        {activeMode === "zeus" && recallProjectSlug !== null && (
          <GitPrStatusControl projectSlug={recallProjectSlug} onToast={onToast} />
        )}
        <Button
          type="button"
          id="zeus-command-palette-trigger"
          variant="ghost"
          size="compact"
          aria-label={t("打开全局命令面板")}
          title={t("打开全局命令面板 ({mod}+K)", { mod: modKeyLabel })}
          onClick={onOpenCommandPalette}
          className="gap-1.5 text-xs text-muted-foreground/80 hover:text-foreground"
        >
          <Search className="size-3.5" aria-hidden="true" />
          <Kbd className="hidden sm:inline-flex">{isMac ? "⌘K" : "Ctrl+K"}</Kbd>
        </Button>

        <Popover open={moreMenuOpen} onOpenChange={onMoreMenuOpenChange}>
          <PopoverTrigger
            id="zeus-more-menu-trigger"
            data-testid="zeus-more-menu-trigger"
            aria-label={t("更多操作与偏好设置")}
            title={t("更多操作与偏好设置")}
            className={cn(
              "inline-flex size-7 cursor-pointer items-center justify-center rounded-lg text-muted-foreground/80 transition-[color,background-color,scale] duration-150 hover:bg-accent hover:text-foreground motion-safe:active:scale-[0.97] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
              moreMenuOpen && "bg-accent text-foreground",
            )}
          >
            <MoreHorizontal className="size-4" aria-hidden="true" />
          </PopoverTrigger>
          <PopoverPopup
            align="end"
            sideOffset={8}
            data-testid="zeus-more-menu-popover"
            className="w-[260px] border-border/80 p-2"
          >
            {(canHandoff || canExportMarkdown) && (
              <>
                <div className="px-2.5 pt-1 pb-1.5 text-3xs font-medium tracking-wider text-muted-foreground/75">
                  {t("当前会话")}
                </div>
                <div className="flex flex-col gap-0.5">
                  {canHandoff && (
                    <button
                      type="button"
                      id="zeus-handoff-btn"
                      disabled={handingOff || isThreadBusyForHandoff}
                      onClick={() => {
                        onMoreMenuOpenChange(false);
                        onHandoffChapter();
                      }}
                      title={t("整理当前阶段写入 handoff.md，并在连续流中轻装继续")}
                      className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-foreground transition-[color,background-color,scale] duration-150 hover:bg-accent motion-safe:active:scale-[0.99] disabled:pointer-events-none disabled:opacity-45"
                    >
                      <span className="inline-flex items-center gap-2.5">
                        <Sparkles className="size-3.5 text-primary/85" aria-hidden="true" />
                        <span>{handingOff ? t("交接中…") : t("阶段交接")}</span>
                      </span>
                    </button>
                  )}
                  {canExportMarkdown && (
                    <button
                      type="button"
                      id="zeus-export-markdown-btn"
                      onClick={() => {
                        onMoreMenuOpenChange(false);
                        onExportMarkdown();
                      }}
                      aria-label={t("导出 Markdown")}
                      title={t("导出当前章节为 Markdown 文件")}
                      className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-foreground transition-[color,background-color,scale] duration-150 hover:bg-accent motion-safe:active:scale-[0.99]"
                    >
                      <span className="inline-flex items-center gap-2.5">
                        <Download className="size-3.5 text-muted-foreground" aria-hidden="true" />
                        <span>{t("导出 Markdown")}</span>
                      </span>
                    </button>
                  )}
                </div>
                <Separator className="my-2 opacity-60" />
              </>
            )}

            <div className="px-2.5 pt-1 pb-1.5 text-3xs font-medium tracking-wider text-muted-foreground/75">
              {t("外观与语言")}
            </div>
            <div className="flex flex-col gap-1">
              <div className="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5">
                <span className="inline-flex items-center gap-2.5 text-xs text-foreground">
                  {theme === "dark" ? (
                    <Moon className="size-3.5 text-muted-foreground" aria-hidden="true" />
                  ) : (
                    <Sun className="size-3.5 text-muted-foreground" aria-hidden="true" />
                  )}
                  <span>{t("主题外观")}</span>
                </span>
                <div className="inline-flex items-center rounded-md border border-border/70 bg-secondary/70 p-0.5">
                  <button
                    type="button"
                    id={theme === "dark" ? "theme-toggle" : undefined}
                    aria-label={t("切换到浅色")}
                    aria-pressed={theme === "light"}
                    onClick={() => onSetTheme("light")}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 text-3xs font-medium transition-colors",
                      theme === "light"
                        ? "bg-card text-foreground shadow-2xs"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {t("浅色")}
                  </button>
                  <button
                    type="button"
                    id={theme === "light" ? "theme-toggle" : undefined}
                    aria-label={t("切换到深色")}
                    aria-pressed={theme === "dark"}
                    onClick={() => onSetTheme("dark")}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 text-3xs font-medium transition-colors",
                      theme === "dark"
                        ? "bg-card text-foreground shadow-2xs"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {t("深色")}
                  </button>
                </div>
              </div>

              <div className="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5">
                <span className="inline-flex items-center gap-2.5 text-xs text-foreground">
                  <Languages className="size-3.5 text-muted-foreground" aria-hidden="true" />
                  <span>{t("界面语言")}</span>
                </span>
                <LocaleToggle className="h-6 rounded-md border border-border/70 bg-secondary/70 px-2.5 text-3xs hover:bg-card" />
              </div>
            </div>

            <Separator className="my-2 opacity-60" />

            <div className="px-2.5 pt-1 pb-1.5 text-3xs font-medium tracking-wider text-muted-foreground/75">
              {t("工作台")}
            </div>
            <div className="flex flex-col gap-0.5">
              <button
                type="button"
                id="zeus-shortcuts-trigger"
                aria-label={t("打开快捷键速查表")}
                title={t("快捷键速查表 (?)")}
                onClick={onOpenShortcuts}
                className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-foreground transition-[color,background-color,scale] duration-150 hover:bg-accent motion-safe:active:scale-[0.99]"
              >
                <span className="inline-flex items-center gap-2.5">
                  <Keyboard className="size-3.5 text-muted-foreground" aria-hidden="true" />
                  <span>{t("快捷键速查表")}</span>
                </span>
                <Kbd>?</Kbd>
              </button>
              <button
                type="button"
                id="zeus-menu-settings-btn"
                onClick={() => {
                  onMoreMenuOpenChange(false);
                  onNavigate({ kind: "settings" });
                }}
                className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-foreground transition-[color,background-color,scale] duration-150 hover:bg-accent motion-safe:active:scale-[0.99]"
              >
                <span className="inline-flex items-center gap-2.5">
                  <Settings className="size-3.5 text-muted-foreground" aria-hidden="true" />
                  <span>{t("工作台设置")}</span>
                </span>
                <ArrowUpRight className="size-3 text-muted-foreground/70" aria-hidden="true" />
              </button>
            </div>
          </PopoverPopup>
        </Popover>

        {activeMode === "zeus" && (
          <button
            type="button"
            data-testid="zeus-sidechat-topbar-toggle"
            aria-expanded={isSideChatOpen}
            aria-pressed={isSideChatOpen}
            aria-controls={isSideChatOpen ? "zeus-project-context-rail" : undefined}
            aria-label={t("Side Chat (Alt+/)")}
            title={t("Side Chat (Alt+/)")}
            onClick={onToggleSideChat}
            className={cn(
              "inline-flex size-7 cursor-pointer items-center justify-center rounded-lg text-muted-foreground/80 transition-[color,background-color,scale] duration-150 hover:bg-accent hover:text-foreground motion-safe:active:scale-[0.97] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
              isSideChatOpen && "bg-accent text-foreground",
            )}
          >
            <MessageSquareText className="size-4" aria-hidden="true" />
          </button>
        )}

        {activeMode === "zeus" &&
          (recallProjectSlug !== null ? (
            <button
              type="button"
              id="zeus-project-rail-topbar-toggle"
              data-testid="zeus-project-rail-topbar-toggle"
              aria-expanded={isProjectRailOpen}
              aria-pressed={isProjectRailOpen}
              aria-controls={isProjectRailOpen ? "zeus-project-context-rail" : undefined}
              aria-label={
                isProjectRailOpen
                  ? t("收起项目侧边栏")
                  : recallProjectTitle
                    ? t("展开项目侧边栏 ({name})", { name: recallProjectTitle })
                    : t("展开项目侧边栏")
              }
              title={
                isProjectRailOpen
                  ? t("收起项目侧边栏")
                  : recallProjectTitle
                    ? t("展开项目侧边栏 ({name})", { name: recallProjectTitle })
                    : t("展开项目侧边栏")
              }
              onClick={onToggleProjectRailFromTopbar}
              className={cn(
                "inline-flex size-7 cursor-pointer items-center justify-center rounded-lg text-muted-foreground/80 transition-[color,background-color,scale] duration-150 hover:bg-accent hover:text-foreground motion-safe:active:scale-[0.97] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
                isProjectRailOpen && "bg-accent text-foreground",
              )}
            >
              <PanelRight className="size-4" aria-hidden="true" />
            </button>
          ) : (
            <Popover open={projectRailEmptyOpen} onOpenChange={onProjectRailEmptyOpenChange}>
              <PopoverTrigger
                id="zeus-project-rail-topbar-toggle"
                data-testid="zeus-project-rail-topbar-toggle"
                aria-expanded={projectRailEmptyOpen}
                aria-label={t("展开项目侧边栏")}
                title={t("展开项目侧边栏")}
                className={cn(
                  "inline-flex size-7 cursor-pointer items-center justify-center rounded-lg text-muted-foreground/80 transition-[color,background-color,scale] duration-150 hover:bg-accent hover:text-foreground motion-safe:active:scale-[0.97] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
                  projectRailEmptyOpen && "bg-accent text-foreground",
                )}
              >
                <PanelRight className="size-4" aria-hidden="true" />
              </PopoverTrigger>
              <PopoverPopup
                align="end"
                sideOffset={8}
                data-testid="zeus-project-rail-empty-popover"
                className="w-[260px] border-border/80 p-3"
              >
                <div className="text-xs font-medium text-foreground">
                  {t("项目侧边栏")}
                </div>
                <p className="mt-1.5 text-2xs leading-relaxed text-muted-foreground">
                  {t(
                    "当前工作台暂无关联项目。发送包含 @项目 的对话或在左侧绑定项目后，可在此一键展开同项目历史上下文。",
                  )}
                </p>
                {!sidebarPinned && (
                  <div className="mt-2.5 flex justify-end">
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => {
                        onProjectRailEmptyOpenChange(false);
                        onToggleSidebarPin();
                      }}
                    >
                      {t("打开左侧项目列表")}
                    </Button>
                  </div>
                )}
              </PopoverPopup>
            </Popover>
          ))}
      </div>
      <div
        aria-hidden="true"
        data-testid="zeus-topbar-fade"
        className="pointer-events-none absolute inset-x-0 top-full h-5 bg-linear-to-b from-background via-background/75 to-transparent"
      />
    </header>
  );
}

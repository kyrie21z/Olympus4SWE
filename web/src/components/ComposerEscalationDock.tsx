/*
 * Composer Escalation Dock / Tray
 * Anchors pending Hermes -> Zeus -> User rulings directly above #zeus-composer,
 * with 1-click collapse/expand, prev/next queue stepping, and cross-thread banner.
 */
import {
  ArrowUpRight,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Scale,
} from "lucide-react";

import type { EscalationResolveResponse, EscalationView } from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import { resolveEscalationDisplay } from "../lib/escalationDisplay";
import type { View } from "../lib/labels";
import { EscalationRulingCard } from "./EscalationRulingCard";
import { InlineCodeText } from "./InlineCodeText";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";
import { StatusDot } from "./ui/status-dot";

export interface ComposerEscalationDockProps {
  escalations: EscalationView[];
  activeEscalationId: string | null;
  currentThreadId: string | null;
  expanded: boolean;
  highlighted?: boolean;
  onToggleExpanded: (next: boolean) => void;
  onSelectEscalationId: (escalationId: string) => void;
  onResolved: (escalation: EscalationView, result?: EscalationResolveResponse) => void;
  onConflictRefresh: () => void;
  onNavigateRun: (runId: string, view?: View) => void;
  onOpenNyxDoc: (ref: string) => void;
  onJumpToThread: (threadId: string) => void;
  onDiscussInChat?: (escalation: EscalationView) => void;
}

export function ComposerEscalationDock({
  escalations,
  activeEscalationId,
  currentThreadId,
  expanded,
  highlighted = false,
  onToggleExpanded,
  onSelectEscalationId,
  onResolved,
  onConflictRefresh,
  onNavigateRun,
  onOpenNyxDoc,
  onJumpToThread,
  onDiscussInChat,
}: ComposerEscalationDockProps) {
  const t = useT();

  if (escalations.length === 0) return null;

  const activeIndexRaw = activeEscalationId
    ? escalations.findIndex((item) => item.escalation_id === activeEscalationId)
    : 0;
  const activeIndex = activeIndexRaw >= 0 ? activeIndexRaw : 0;
  const active = escalations[activeIndex] ?? escalations[0];
  const total = escalations.length;
  const isCurrentThread = Boolean(
    currentThreadId && active.zeus_thread_id && active.zeus_thread_id === currentThreadId,
  );
  const currentThreadCount = escalations.filter(
    (item) => currentThreadId && item.zeus_thread_id === currentThreadId,
  ).length;
  const otherOnly = currentThreadCount === 0;
  const display = resolveEscalationDisplay(active.question_summary, active.raw_error);

  const stepPrev = () => {
    const prevIdx = (activeIndex - 1 + total) % total;
    onSelectEscalationId(escalations[prevIdx].escalation_id);
  };

  const stepNext = () => {
    const nextIdx = (activeIndex + 1) % total;
    onSelectEscalationId(escalations[nextIdx].escalation_id);
  };

  if (!expanded) {
    return (
      <div
        id="zeus-escalation-dock"
        role="region"
        aria-label={t("待裁决停靠栏")}
        data-dock-state="collapsed"
        data-dock-scope={isCurrentThread ? "current" : "other"}
        data-pending-count={total}
        data-active-escalation-id={active.escalation_id}
        className={cn(
          "flex min-w-0 items-center justify-between gap-2 rounded-xl border bg-card px-3 py-2 text-xs shadow-2xs transition-[border-color,box-shadow,background-color] duration-150",
          otherOnly
            ? "border-border/90 bg-card/95"
            : "border-warning/45 bg-warning-surface/55",
          highlighted && "ring-2 ring-warning/60",
        )}
      >
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <StatusDot tone="warn" pulse />
          {otherOnly ? (
            <span className="shrink-0 font-medium text-foreground">
              {t("其他对话有 {count} 项待裁决", { count: total })}
            </span>
          ) : (
            <UiBadge variant="warning" size="sm" className="shrink-0 tabular-nums">
              <Scale className="size-3" aria-hidden="true" />
              <span>
                {!isCurrentThread
                  ? total > 1
                    ? `${t("其他对话待裁决")} ${activeIndex + 1}/${total}`
                    : t("其他对话待裁决")
                  : total > 1
                    ? t("待裁决 {index}/{total}", { index: activeIndex + 1, total })
                    : t("待裁决 {count}", { count: total })}
              </span>
            </UiBadge>
          )}
          {active.project_slug && (
            <UiBadge variant="secondary" size="sm" className="hidden shrink-0 font-mono sm:inline-flex">
              {active.project_slug}
            </UiBadge>
          )}
          <button
            type="button"
            onClick={() => onToggleExpanded(true)}
            className="min-w-0 flex-1 cursor-pointer truncate text-left text-xs text-muted-foreground transition-colors hover:text-foreground"
            title={display.headline}
          >
            <InlineCodeText text={display.headline} />
          </button>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {total > 1 && (
            <div className="hidden items-center gap-0.5 sm:inline-flex">
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                className="esc-dock-prev"
                aria-label={t("上一项待裁决")}
                onClick={stepPrev}
              >
                <ChevronLeft className="size-3.5" />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                className="esc-dock-next"
                aria-label={t("下一项待裁决")}
                onClick={stepNext}
              >
                <ChevronRight className="size-3.5" />
              </Button>
            </div>
          )}
          {!isCurrentThread && active.zeus_thread_id && (
            <Button
              type="button"
              variant="ghost"
              size="xs"
              className="esc-dock-jump text-primary"
              onClick={() => onJumpToThread(active.zeus_thread_id)}
            >
              <span>{t("前往")}</span>
              <ArrowUpRight className="size-3" />
            </Button>
          )}
          <Button
            type="button"
            variant={otherOnly ? "outline" : "default"}
            size="xs"
            className="esc-dock-expand gap-1"
            aria-expanded={false}
            onClick={() => onToggleExpanded(true)}
          >
            <ChevronUp className="size-3.5" />
            <span>{otherOnly ? t("展开处理") : t("展开裁决")}</span>
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div
      id="zeus-escalation-dock"
      role="region"
      aria-label={t("待裁决停靠栏")}
      data-dock-state="expanded"
      data-dock-scope={isCurrentThread ? "current" : "other"}
      data-pending-count={total}
      data-active-escalation-id={active.escalation_id}
      className={cn(
        "flex min-w-0 flex-col overflow-hidden rounded-2xl border border-warning/45 bg-card shadow-composer transition-[border-color,box-shadow] duration-150",
        highlighted && "ring-2 ring-warning/60",
      )}
    >
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border/75 bg-warning-surface/50 px-3.5 py-2">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <UiBadge variant="warning" size="default" className="shrink-0">
            <Scale className="size-3" aria-hidden="true" />
            <span>
              {isCurrentThread ? t("待裁决") : t("其他对话待裁决")}
            </span>
          </UiBadge>
          {active.project_slug && (
            <UiBadge variant="secondary" size="default" className="shrink-0 font-mono">
              {active.project_slug}
            </UiBadge>
          )}
          <span className="hidden font-mono text-2xs text-muted-foreground tabular-nums sm:inline">
            {active.escalation_id} · {active.risk_tier}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {total > 1 && (
            <div className="inline-flex items-center gap-0.5 rounded-lg border border-border/75 bg-background/80 px-1 py-0.5">
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                className="esc-dock-prev size-5"
                aria-label={t("上一项待裁决")}
                onClick={stepPrev}
              >
                <ChevronLeft className="size-3.5" />
              </Button>
              <span className="esc-dock-counter px-1 font-mono text-2xs font-medium tabular-nums text-foreground">
                {activeIndex + 1} / {total}
              </span>
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                className="esc-dock-next size-5"
                aria-label={t("下一项待裁决")}
                onClick={stepNext}
              >
                <ChevronRight className="size-3.5" />
              </Button>
            </div>
          )}

          {!isCurrentThread && active.zeus_thread_id && (
            <Button
              type="button"
              variant="ghost"
              size="xs"
              className="esc-dock-jump text-primary"
              onClick={() => onJumpToThread(active.zeus_thread_id)}
            >
              <span>{t("前往对应对话")}</span>
              <ArrowUpRight className="size-3" />
            </Button>
          )}

          <Button
            type="button"
            variant="ghost"
            size="xs"
            className="esc-dock-collapse gap-1 text-muted-foreground hover:text-foreground"
            aria-expanded={true}
            aria-label={t("收起裁决台")}
            onClick={() => onToggleExpanded(false)}
          >
            <ChevronDown className="size-3.5" />
            <span className="hidden sm:inline">{t("收起")}</span>
          </Button>
        </div>
      </header>

      <div className="max-h-[min(56dvh,540px)] overflow-y-auto">
        <EscalationRulingCard
          key={active.escalation_id}
          escalation={active}
          embedded
          onResolved={onResolved}
          onConflictRefresh={onConflictRefresh}
          onNavigateRun={onNavigateRun}
          onOpenNyxDoc={onOpenNyxDoc}
          onDiscussInChat={onDiscussInChat}
        />
      </div>
    </div>
  );
}

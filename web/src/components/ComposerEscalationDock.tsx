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
  Maximize2,
  Minimize2,
  Scale,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import type { EscalationResolveResponse, EscalationView } from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import { isImeComposingEvent } from "../lib/commandPalette";
import {
  resolveEscalationDisplay,
  resolveFourAgentHeadline,
} from "../lib/escalationDisplay";
import {
  groupEscalationsByProject,
  reconcileDockProjectFilter,
  resolveEntityProjectLabel,
  resolveEscalationStageBadge,
} from "../lib/multiprojectUx";
import { isStopLossEscalation, parseStopLossSummary } from "../lib/stopLossCard";
import type { View } from "../lib/labels";
import {
  createInitialEscalationDraft,
  EscalationRulingCard,
  type EscalationRulingDraft,
} from "./EscalationRulingCard";
import { InlineCodeText } from "./InlineCodeText";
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
  const [zoomOpen, setZoomOpen] = useState(false);
  const [draftsById, setDraftsById] = useState<Record<string, EscalationRulingDraft>>({});
  const [selectedProjectKey, setSelectedProjectKey] = useState<string>("all");
  const zoomBtnRef = useRef<HTMLButtonElement | null>(null);
  const modalCloseBtnRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const prevActiveEscalationIdRef = useRef<string | null>(activeEscalationId);

  const { groups: projectGroups, isMultiProject } = useMemo(
    () => groupEscalationsByProject(escalations, t("全局任务")),
    [escalations, t],
  );

  // Distinguish a genuine external selection (timeline click while previous card is still
  // pending) from a parent fallback after resolving/superseding the previous card.
  useEffect(() => {
    const prevId = prevActiveEscalationIdRef.current;
    if (prevId === activeEscalationId) return;
    const { nextProjectKey, redirectEscalationId } = reconcileDockProjectFilter({
      prevActiveEscalationId: prevId,
      activeEscalationId,
      selectedProjectKey,
      escalations,
      projectGroups,
    });
    if (redirectEscalationId) {
      prevActiveEscalationIdRef.current = redirectEscalationId;
      onSelectEscalationId(redirectEscalationId);
      return;
    }
    prevActiveEscalationIdRef.current = activeEscalationId;
    if (nextProjectKey !== selectedProjectKey) {
      setSelectedProjectKey(nextProjectKey);
    }
  }, [
    activeEscalationId,
    escalations,
    onSelectEscalationId,
    projectGroups,
    selectedProjectKey,
  ]);

  // Collapse filter back to "all" whenever <= 1 project remains or the filtered project empties.
  const effectiveProjectKey = useMemo(() => {
    if (!isMultiProject || selectedProjectKey === "all") return "all";
    return projectGroups.some((group) => group.projectKey === selectedProjectKey)
      ? selectedProjectKey
      : "all";
  }, [isMultiProject, projectGroups, selectedProjectKey]);

  useEffect(() => {
    if (selectedProjectKey !== effectiveProjectKey) {
      setSelectedProjectKey(effectiveProjectKey);
    }
  }, [effectiveProjectKey, selectedProjectKey]);

  const filteredEscalations = useMemo(() => {
    if (effectiveProjectKey === "all") return escalations;
    const group = projectGroups.find((item) => item.projectKey === effectiveProjectKey);
    return group ? group.escalations : escalations;
  }, [effectiveProjectKey, escalations, projectGroups]);

  const activeIndexRaw = activeEscalationId
    ? filteredEscalations.findIndex((item) => item.escalation_id === activeEscalationId)
    : 0;
  const activeIndex = activeIndexRaw >= 0 ? activeIndexRaw : 0;
  const active = filteredEscalations[activeIndex] ?? filteredEscalations[0] ?? null;
  const total = escalations.length;
  const filteredTotal = filteredEscalations.length;

  const handleSelectProjectFilter = useCallback(
    (nextKey: string) => {
      setSelectedProjectKey(nextKey);
      if (nextKey === "all") return;
      const group = projectGroups.find((item) => item.projectKey === nextKey);
      const first = group?.escalations[0];
      if (first && first.escalation_id !== activeEscalationId) {
        prevActiveEscalationIdRef.current = first.escalation_id;
        onSelectEscalationId(first.escalation_id);
      }
    },
    [activeEscalationId, onSelectEscalationId, projectGroups],
  );

  const closeZoomModal = useCallback(() => {
    const prev = previousFocusRef.current;
    previousFocusRef.current = null;
    setZoomOpen(false);
    const restoreTarget = prev && prev.isConnected ? prev : zoomBtnRef.current;
    if (restoreTarget && restoreTarget.isConnected) {
      window.requestAnimationFrame(() => restoreTarget.focus());
    }
  }, []);

  useEffect(() => {
    if ((total === 0 || !expanded) && zoomOpen) {
      setZoomOpen(false);
    }
  }, [expanded, total, zoomOpen]);

  useEffect(() => {
    if (!zoomOpen) return;
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const frame = window.requestAnimationFrame(() => {
      modalCloseBtnRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [zoomOpen]);

  useEffect(() => {
    if (!zoomOpen) return;
    const onGlobalKeyDown = (event: KeyboardEvent) => {
      if (isImeComposingEvent(event)) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        closeZoomModal();
      }
    };
    window.addEventListener("keydown", onGlobalKeyDown, true);
    return () => window.removeEventListener("keydown", onGlobalKeyDown, true);
  }, [zoomOpen, closeZoomModal]);

  const activeDraft = useMemo(() => {
    if (!active) return null;
    return draftsById[active.escalation_id] ?? createInitialEscalationDraft(active);
  }, [active, draftsById]);

  const handleActiveDraftChange = useCallback(
    (updater: (prev: EscalationRulingDraft) => EscalationRulingDraft) => {
      if (!active) return;
      const escId = active.escalation_id;
      setDraftsById((prevMap) => {
        const base = prevMap[escId] ?? createInitialEscalationDraft(active);
        return { ...prevMap, [escId]: updater(base) };
      });
    },
    [active],
  );

  const handleCardResolved = useCallback(
    (resolvedEsc: EscalationView, result?: EscalationResolveResponse) => {
      setDraftsById((prevMap) => {
        if (!(resolvedEsc.escalation_id in prevMap)) return prevMap;
        const next = { ...prevMap };
        delete next[resolvedEsc.escalation_id];
        return next;
      });
      if (effectiveProjectKey !== "all") {
        const nextInProject = filteredEscalations.find(
          (item) => item.escalation_id !== resolvedEsc.escalation_id,
        );
        if (nextInProject) {
          prevActiveEscalationIdRef.current = nextInProject.escalation_id;
          onSelectEscalationId(nextInProject.escalation_id);
        }
      }
      if (total <= 1) {
        setZoomOpen(false);
      }
      onResolved(resolvedEsc, result);
    },
    [effectiveProjectKey, filteredEscalations, onResolved, onSelectEscalationId, total],
  );

  if (!active || !activeDraft) return null;

  const isCurrentThread = Boolean(
    currentThreadId && active.zeus_thread_id && active.zeus_thread_id === currentThreadId,
  );
  const currentThreadCount = escalations.filter(
    (item) => currentThreadId && item.zeus_thread_id === currentThreadId,
  ).length;
  const otherOnly = currentThreadCount === 0;
  const display = resolveEscalationDisplay(active.question_summary, active.raw_error);
  const isStopLoss = isStopLossEscalation(active);
  const stopLossInfo = isStopLoss ? parseStopLossSummary(active) : null;
  const stageBadge = resolveEscalationStageBadge(active);
  const activeProjectLabel = resolveEntityProjectLabel(active, t("全局任务"));
  const conciseHeadline =
    active.pause_kind === "four_agent_spec_ruling" && active.spec_preview
      ? resolveFourAgentHeadline(
          {
            headline: display.headline,
            goalSummary: active.spec_preview.goal_summary,
            projectSlug: active.project_slug,
            decisionForkCount: active.spec_preview.decision_forks?.length ?? 0,
          },
          t,
        )
      : stopLossInfo
        ? stopLossInfo.failureSummary
          ? t("独立验货已触发 {max} 轮止损（已耗 {used}/{max} 轮）：{detail}", {
              used: stopLossInfo.consumedRounds,
              max: stopLossInfo.maxRounds,
              detail: stopLossInfo.failureSummary,
            })
          : t("独立验货已触发 {max} 轮止损（已耗 {used}/{max} 轮），请裁决下一步", {
              used: stopLossInfo.consumedRounds,
              max: stopLossInfo.maxRounds,
            })
        : display.headline;

  const stepPrev = () => {
    if (filteredTotal === 0) return;
    const prevIdx = (activeIndex - 1 + filteredTotal) % filteredTotal;
    const target = filteredEscalations[prevIdx];
    if (target) {
      prevActiveEscalationIdRef.current = target.escalation_id;
      onSelectEscalationId(target.escalation_id);
    }
  };

  const stepNext = () => {
    if (filteredTotal === 0) return;
    const nextIdx = (activeIndex + 1) % filteredTotal;
    const target = filteredEscalations[nextIdx];
    if (target) {
      prevActiveEscalationIdRef.current = target.escalation_id;
      onSelectEscalationId(target.escalation_id);
    }
  };

  const renderProjectFilterBar = (variant: "dock" | "zoom") => {
    if (!isMultiProject) return null;
    return (
      <div
        role="tablist"
        aria-label={t("按项目筛选待裁决")}
        data-testid={variant === "dock" ? "dock-project-filter-bar" : "zoom-project-filter-bar"}
        data-project-count={projectGroups.length}
        className={cn(
          "flex items-center gap-3 overflow-x-auto border-b border-border/60 bg-card",
          variant === "dock" ? "px-3.5" : "px-5",
        )}
      >
        <button
          type="button"
          role="tab"
          aria-selected={effectiveProjectKey === "all"}
          data-active={effectiveProjectKey === "all" ? "true" : "false"}
          data-testid={variant === "dock" ? "dock-project-filter-all" : "zoom-project-filter-all"}
          onClick={() => handleSelectProjectFilter("all")}
          className={cn(
            "inline-flex shrink-0 cursor-pointer items-center gap-1 border-b-2 py-2 text-xs whitespace-nowrap transition-colors",
            effectiveProjectKey === "all"
              ? "border-foreground font-medium text-foreground"
              : "border-transparent text-muted-foreground hover:text-foreground",
          )}
        >
          <span>{t("全部")}</span>
          <span className="font-mono text-2xs tabular-nums text-muted-foreground">({total})</span>
        </button>

        {projectGroups.map((group) => {
          const isSelected = effectiveProjectKey === group.projectKey;
          const slugOrKey = group.projectSlug ?? group.projectKey;
          return (
            <button
              key={group.projectKey}
              type="button"
              role="tab"
              aria-selected={isSelected}
              data-active={isSelected ? "true" : "false"}
              data-project-key={group.projectKey}
              data-project-id={group.projectId ?? ""}
              data-project-slug={group.projectSlug ?? ""}
              data-testid={
                variant === "dock"
                  ? `dock-project-filter-${slugOrKey}`
                  : `zoom-project-filter-${slugOrKey}`
              }
              onClick={() => handleSelectProjectFilter(group.projectKey)}
              className={cn(
                "inline-flex shrink-0 cursor-pointer items-center gap-1.5 border-b-2 py-2 text-xs whitespace-nowrap transition-colors",
                isSelected
                  ? group.hasStopLoss
                    ? "border-error font-medium text-error-foreground"
                    : "border-foreground font-medium text-foreground"
                  : "border-transparent text-muted-foreground hover:text-foreground",
              )}
            >
              {group.hasStopLoss && <StatusDot tone="bad" pulse />}
              <span className="font-mono">{group.label}</span>
              <span className="font-mono text-2xs tabular-nums text-muted-foreground">({group.count})</span>
            </button>
          );
        })}
      </div>
    );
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
        data-project-count={projectGroups.length}
        data-active-escalation-id={active.escalation_id}
        data-active-project-id={active.project_id ?? ""}
        data-pause-kind={active.pause_kind}
        className={cn(
          "flex min-w-0 items-center justify-between gap-2 rounded-xl border border-border bg-card px-3 py-2 text-xs transition-[border-color,background-color] duration-150",
          !otherOnly && (isStopLoss ? "border-l-2 border-l-error/80" : "border-l-2 border-l-warning/80"),
          highlighted && (isStopLoss ? "ring-2 ring-error/50" : "ring-2 ring-warning/50"),
        )}
      >
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <StatusDot tone={isStopLoss ? "bad" : "warn"} pulse />
          {otherOnly ? (
            <span className="shrink-0 font-medium text-foreground">
              {t("其他对话有 {count} 项待裁决", { count: total })}
            </span>
          ) : (
            <span
              className={cn(
                "inline-flex shrink-0 items-center gap-1 font-medium tabular-nums",
                isStopLoss ? "text-error-foreground" : "text-warning-foreground",
              )}
            >
              <Scale className="size-3 shrink-0" aria-hidden="true" />
              <span>
                {!isCurrentThread
                  ? filteredTotal > 1
                    ? `${t("其他对话待裁决")} ${activeIndex + 1}/${filteredTotal}`
                    : t("其他对话待裁决")
                  : stopLossInfo
                    ? t("验证止损 · 已耗 {used}/{max} 轮", {
                        used: stopLossInfo.consumedRounds,
                        max: stopLossInfo.maxRounds,
                      })
                    : filteredTotal > 1
                      ? t("待裁决 {index}/{total}", { index: activeIndex + 1, total: filteredTotal })
                      : t("待裁决 {count}", { count: total })}
              </span>
            </span>
          )}
          {(active.project_slug || isMultiProject) && (
            <>
              <span className="hidden text-border sm:inline" aria-hidden="true">
                ·
              </span>
              <span
                className="hidden shrink-0 font-mono text-2xs text-muted-foreground sm:inline"
                data-project-id={active.project_id ?? ""}
                data-project-slug={active.project_slug ?? ""}
              >
                {activeProjectLabel}
              </span>
            </>
          )}
          <span className="hidden text-border sm:inline" aria-hidden="true">
            ·
          </span>
          <span
            className="hidden shrink-0 text-2xs text-muted-foreground sm:inline"
            data-stage-code={stageBadge.code}
          >
            {t(stageBadge.label)}
          </span>
          <button
            type="button"
            onClick={() => onToggleExpanded(true)}
            className="min-w-0 flex-1 cursor-pointer truncate text-left text-xs text-muted-foreground transition-colors hover:text-foreground"
            title={conciseHeadline}
          >
            <InlineCodeText text={conciseHeadline} />
          </button>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {filteredTotal > 1 && (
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
      data-project-count={projectGroups.length}
      data-active-escalation-id={active.escalation_id}
      data-active-project-id={active.project_id ?? ""}
      data-active-project-slug={active.project_slug ?? ""}
      data-pause-kind={active.pause_kind}
      className={cn(
        "flex min-w-0 flex-col overflow-hidden rounded-2xl border border-border bg-card shadow-composer transition-[border-color,box-shadow] duration-150",
        highlighted && (isStopLoss ? "ring-2 ring-error/50" : "ring-2 ring-warning/50"),
      )}
    >
      {renderProjectFilterBar("dock")}
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 bg-card px-3.5 py-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs">
          <span
            className={cn(
              "inline-flex shrink-0 items-center gap-1.5 font-medium",
              isStopLoss ? "text-error-foreground" : "text-warning-foreground",
            )}
          >
            <StatusDot tone={isStopLoss ? "bad" : "warn"} pulse />
            <span>
              {!isCurrentThread
                ? t("其他对话待裁决")
                : stopLossInfo
                  ? t("验证止损 · 已耗 {used}/{max} 轮", {
                      used: stopLossInfo.consumedRounds,
                      max: stopLossInfo.maxRounds,
                    })
                  : t("待裁决")}
            </span>
          </span>
          {(active.project_slug || isMultiProject) && (
            <>
              <span className="text-border" aria-hidden="true">
                ·
              </span>
              <span
                className="shrink-0 font-mono text-2xs text-foreground"
                data-testid="dock-active-project-badge"
                data-project-id={active.project_id ?? ""}
                data-project-slug={active.project_slug ?? ""}
              >
                {activeProjectLabel}
              </span>
            </>
          )}
          <span className="text-border" aria-hidden="true">
            ·
          </span>
          <span
            className="shrink-0 text-2xs text-muted-foreground"
            data-testid="dock-active-stage-badge"
            data-stage-code={stageBadge.code}
          >
            {t(stageBadge.label)}
          </span>
          <span className="hidden font-mono text-2xs text-muted-foreground/80 tabular-nums sm:inline">
            · {active.escalation_id} · {active.risk_tier}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {filteredTotal > 1 && (
            <div className="inline-flex items-center gap-0.5">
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
              <span className="esc-dock-counter px-1 font-mono text-2xs font-medium tabular-nums text-muted-foreground">
                {activeIndex + 1} / {filteredTotal}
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
            ref={zoomBtnRef}
            type="button"
            variant="ghost"
            size="xs"
            className="esc-dock-zoom gap-1 text-muted-foreground hover:text-foreground"
            aria-label={t("放大阅读")}
            title={t("放大阅读")}
            aria-haspopup="dialog"
            aria-expanded={zoomOpen}
            onClick={() => setZoomOpen(true)}
          >
            <Maximize2 className="size-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">{t("放大阅读")}</span>
          </Button>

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

      {zoomOpen ? (
        <div className="flex items-center justify-between gap-2 px-3.5 py-2.5 text-xs text-muted-foreground">
          <span>{t("已在放大阅读窗口打开")}</span>
          <Button
            type="button"
            variant="ghost"
            size="xs"
            className="gap-1 text-primary"
            onClick={closeZoomModal}
          >
            <Minimize2 className="size-3.5" aria-hidden="true" />
            <span>{t("返回停靠栏")}</span>
          </Button>
        </div>
      ) : (
        <div className="max-h-[min(56dvh,540px)] overflow-y-auto">
          <EscalationRulingCard
            key={`${active.escalation_id}:${active.project_id ?? "unscoped"}`}
            escalation={active}
            embedded
            draft={activeDraft}
            onDraftChange={handleActiveDraftChange}
            onResolved={handleCardResolved}
            onConflictRefresh={onConflictRefresh}
            onNavigateRun={onNavigateRun}
            onOpenNyxDoc={onOpenNyxDoc}
            onDiscussInChat={onDiscussInChat}
          />
        </div>
      )}

      {zoomOpen &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            id="zeus-escalation-zoom-backdrop"
            className="fixed inset-0 z-50 flex items-center justify-center bg-background/70 px-4 py-6 backdrop-blur-[2px]"
            onMouseDown={(event) => {
              if (event.target === event.currentTarget) {
                closeZoomModal();
              }
            }}
          >
            <div
              id="zeus-escalation-zoom-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="zeus-escalation-zoom-title"
              data-escalation-id={active.escalation_id}
              data-project-id={active.project_id ?? ""}
              className="flex max-h-[88vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-border bg-card text-card-foreground shadow-lg"
            >
              {renderProjectFilterBar("zoom")}
              <header className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border/60 bg-card px-5 py-3">
                <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs">
                  <span
                    className={cn(
                      "inline-flex shrink-0 items-center gap-1.5 font-medium",
                      isStopLoss ? "text-error-foreground" : "text-warning-foreground",
                    )}
                  >
                    <StatusDot tone={isStopLoss ? "bad" : "warn"} pulse />
                    <span>
                      {isCurrentThread ? t("待裁决") : t("其他对话待裁决")}
                    </span>
                  </span>
                  {(active.project_slug || isMultiProject) && (
                    <>
                      <span className="text-border" aria-hidden="true">
                        ·
                      </span>
                      <span className="shrink-0 font-mono text-2xs text-foreground">
                        {activeProjectLabel}
                      </span>
                    </>
                  )}
                  <span className="text-border" aria-hidden="true">
                    ·
                  </span>
                  <span className="shrink-0 text-2xs text-muted-foreground">
                    {t(stageBadge.label)}
                  </span>
                  <span
                    id="zeus-escalation-zoom-title"
                    className="font-mono text-2xs text-muted-foreground/80 tabular-nums"
                  >
                    · {active.escalation_id} · {active.risk_tier}
                  </span>
                </div>

                <div className="flex shrink-0 items-center gap-1.5">
                  {filteredTotal > 1 && (
                    <div className="inline-flex items-center gap-0.5">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        className="size-5"
                        aria-label={t("上一项待裁决")}
                        onClick={stepPrev}
                      >
                        <ChevronLeft className="size-3.5" />
                      </Button>
                      <span className="px-1 font-mono text-2xs font-medium tabular-nums text-muted-foreground">
                        {activeIndex + 1} / {filteredTotal}
                      </span>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        className="size-5"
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
                      className="text-primary"
                      onClick={() => {
                        setZoomOpen(false);
                        onJumpToThread(active.zeus_thread_id);
                      }}
                    >
                      <span>{t("前往对应对话")}</span>
                      <ArrowUpRight className="size-3" />
                    </Button>
                  )}

                  <Button
                    ref={modalCloseBtnRef}
                    id="zeus-escalation-zoom-close"
                    type="button"
                    variant="ghost"
                    size="xs"
                    className="gap-1 text-muted-foreground hover:text-foreground"
                    aria-label={t("退出放大阅读")}
                    title={t("退出放大阅读")}
                    onClick={closeZoomModal}
                  >
                    <X className="size-3.5" aria-hidden="true" />
                    <span className="hidden sm:inline">{t("返回停靠栏")}</span>
                  </Button>
                </div>
              </header>

              <div className="min-h-0 flex-1 overflow-y-auto">
                <EscalationRulingCard
                  key={`${active.escalation_id}:${active.project_id ?? "unscoped"}`}
                  escalation={active}
                  embedded
                  readingMode
                  draft={activeDraft}
                  onDraftChange={handleActiveDraftChange}
                  onResolved={handleCardResolved}
                  onConflictRefresh={onConflictRefresh}
                  onNavigateRun={(runId, view) => {
                    setZoomOpen(false);
                    onNavigateRun(runId, view);
                  }}
                  onOpenNyxDoc={(ref) => {
                    setZoomOpen(false);
                    onOpenNyxDoc(ref);
                  }}
                  onDiscussInChat={
                    onDiscussInChat
                      ? (esc) => {
                          setZoomOpen(false);
                          onDiscussInChat(esc);
                        }
                      : undefined
                  }
                />
              </div>
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}

import {
  ArrowUpRight,
  ChevronDown,
  MessageSquareText,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { useI18n } from "../i18n";
import {
  deriveLiveStageHeaderModel,
  deriveLiveStageProjectLiveness,
  deriveLiveStageProjectRowSummary,
  deriveLiveStageTriggerSummary,
  resolveProjectEntryTargetRunId,
  type LiveStageProjectEntry,
  type LiveStageSelection,
  type LiveStageTab,
} from "../lib/deliberationPlayback";
import type { View } from "../lib/labels";
import { DeliberationTheater } from "./DeliberationTheater";
import { VerticalPulseRail } from "./VerticalPulseRail";
import { StatusDot } from "./ui/status-dot";
import "../styles/deliberation-theater.css";

export interface ZeusLiveStagePanelProps {
  selection: LiveStageSelection;
  projectEntries?: readonly LiveStageProjectEntry[];
  activeProjectKey?: string | null;
  onSelectProjectKey?: (projectKey: string) => void;
  expanded: boolean;
  onToggleExpanded: () => void;
  onClose: () => void;
  onOpenRun: (runId: string, view?: View) => void;
}

const DESKTOP_WIDE_QUERY = "(min-width: 1280px)";
const MAX_COLLAPSED_LIVENESS_ROWS = 4;
const LIVENESS_TICK_MS = 5_000;

function readIsDesktopWide(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return true;
  }
  return window.matchMedia(DESKTOP_WIDE_QUERY).matches;
}

export function ZeusLiveStagePanel({
  selection,
  projectEntries = [],
  activeProjectKey = null,
  onSelectProjectKey,
  expanded,
  onToggleExpanded,
  onClose,
  onOpenRun,
}: ZeusLiveStagePanelProps) {
  const { t } = useI18n();
  const [manualTab, setManualTab] = useState<LiveStageTab | null>(null);
  const [isDesktopWide, setIsDesktopWide] = useState<boolean>(readIsDesktopWide);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const lastRecommendedRef = useRef<LiveStageTab | null>(selection.recommendedTab);
  const lastProjectKeyRef = useRef<string | null>(activeProjectKey);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  // Keep a single mounted presentation across breakpoints (floating card >= 1280px vs drawer < 1280px).
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(DESKTOP_WIDE_QUERY);
    setIsDesktopWide(mq.matches);
    const onChange = (event: MediaQueryListEvent) => {
      setIsDesktopWide(event.matches);
      if (!event.matches) {
        onCloseRef.current();
      }
    };
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  // Auto-switch seamlessly whenever the active stage transitions (Align <-> Execute) or project changes.
  useEffect(() => {
    if (
      selection.recommendedTab !== lastRecommendedRef.current ||
      activeProjectKey !== lastProjectKeyRef.current
    ) {
      lastRecommendedRef.current = selection.recommendedTab;
      lastProjectKeyRef.current = activeProjectKey;
      setManualTab(null);
    }
  }, [activeProjectKey, selection.recommendedTab]);

  // Dismiss floating overlay or narrow drawer on Escape without swallowing modal dialog Escape.
  useEffect(() => {
    if (!expanded) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (document.querySelector('dialog[open], [role="dialog"]')) return;
      onCloseRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [expanded]);

  const hasLiveEntry =
    selection.isLiveActivity ||
    projectEntries.some((entry) => entry.selection.isLiveActivity);

  // Refresh relative heartbeat ages while any project is active so stalls (>= 90s) surface without SSE traffic.
  useEffect(() => {
    if (!hasLiveEntry) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => {
      setNowMs(Date.now());
    }, LIVENESS_TICK_MS);
    return () => window.clearInterval(timer);
  }, [hasLiveEntry]);

  if (!selection.recommendedTab) {
    return null;
  }

  const effectiveTab: LiveStageTab =
    manualTab === "theater" && selection.theaterProjection?.deliberation_theater
      ? "theater"
      : manualTab === "topology" && selection.topologyProjection?.dynamic_execution_graph
        ? "topology"
        : selection.recommendedTab;

  const theater = selection.theaterProjection?.deliberation_theater ?? null;
  const theaterRunId = selection.theaterRunId;
  const topologyGraph = selection.topologyProjection?.dynamic_execution_graph ?? null;
  const topologyProjection = selection.topologyProjection;
  const showProjectSwitcher = projectEntries.length >= 2 && Boolean(onSelectProjectKey);
  const activeProjectEntry =
    projectEntries.find((entry) => entry.projectKey === activeProjectKey) ??
    projectEntries[0] ??
    null;

  const triggerSummary = deriveLiveStageTriggerSummary({
    selection,
    projectEntries,
    effectiveTab,
  });
  const activeRunId = triggerSummary.targetRunId;
  const visibleCollapsedEntries = projectEntries.slice(0, MAX_COLLAPSED_LIVENESS_ROWS);
  const overflowCollapsedCount = Math.max(
    0,
    projectEntries.length - visibleCollapsedEntries.length,
  );

  const openRunDetail = (runId: string | null | undefined, view: View = "topology") => {
    if (!runId) return;
    onClose();
    onOpenRun(runId, view);
  };

  const openFloatingForProject = (projectKey: string) => {
    onSelectProjectKey?.(projectKey);
    if (!expanded) {
      onToggleExpanded();
    }
  };

  const headerModel = deriveLiveStageHeaderModel({
    activeProjectEntry,
    selection,
    effectiveTab,
    nowMs,
  });
  const headerDisplayTitle = activeProjectEntry
    ? headerModel.title
    : t(headerModel.title);
  const headerDisplaySubtitle =
    headerModel.subtitleVariant === "mono"
      ? headerModel.subtitle
      : headerModel.subtitle
        ? t(headerModel.subtitle)
        : "";
  const headerDisplayTooltip = activeProjectEntry
    ? headerModel.tooltip
    : headerDisplaySubtitle
      ? `${headerDisplayTitle} · ${headerDisplaySubtitle}`
      : headerDisplayTitle;

  const renderStageInner = (mode: "floating" | "drawer") => (
    <>
      <header className="zeus-live-stage-header">
        <div className="zeus-live-stage-title-group">
          <StatusDot
            tone={headerModel.dotTone}
            pulse={headerModel.dotPulse}
            className="zeus-live-stage-dot"
          />
          <div className="zeus-live-stage-title-stack">
            <h2
              className="zeus-live-stage-title"
              data-testid="live-stage-header-title"
              title={headerDisplayTooltip}
            >
              {headerDisplayTitle}
            </h2>
            {headerDisplaySubtitle && (
              <span
                className="zeus-live-stage-subtitle"
                data-testid="live-stage-header-subtitle"
                data-variant={headerModel.subtitleVariant}
                title={headerDisplayTooltip}
              >
                {headerDisplaySubtitle}
              </span>
            )}
          </div>
        </div>

        <div className="zeus-live-stage-header-actions">
          {activeRunId && (
            <button
              type="button"
              data-testid="live-stage-open-l2-header"
              data-target-run-id={activeRunId}
              className="zeus-live-stage-l2-btn"
              onClick={() => openRunDetail(activeRunId, "topology")}
              title={t("进入完整 L2 详情视图")}
            >
              <span>{t("L2 详情")}</span>
              <ArrowUpRight className="size-3 shrink-0" aria-hidden="true" />
            </button>
          )}

          <button
            type="button"
            id={mode === "floating" ? "zeus-live-stage-collapse" : undefined}
            data-testid={
              mode === "floating" ? "live-stage-collapse-btn" : "live-stage-drawer-close"
            }
            className="zeus-live-stage-close-btn"
            onClick={onClose}
            aria-label={mode === "floating" ? t("收起实时舞台悬浮窗") : t("关闭实时舞台抽屉")}
            title={t("收起 (Esc)")}
          >
            <X className="size-3.5" aria-hidden="true" />
          </button>
        </div>
      </header>

      {showProjectSwitcher && (
        <section
          className="zeus-live-stage-projects-section"
          aria-label={t("切换活跃项目舞台")}
        >
          <div className="zeus-live-stage-projects-heading">
            <span>{t("并发项目")}</span>
            <span className="zeus-live-stage-projects-count">
              {projectEntries.length}
            </span>
          </div>
          <div
            className="zeus-live-stage-projects"
            role="tablist"
            aria-orientation="vertical"
            aria-label={t("切换活跃项目舞台")}
            data-testid="live-stage-project-switcher"
            data-project-count={projectEntries.length}
          >
            {projectEntries.map((entry) => {
              const isSelected = entry.projectKey === activeProjectEntry?.projectKey;
              const rowSummary = deriveLiveStageProjectRowSummary(entry, nowMs);
              const progressPct = Math.round(rowSummary.progressRatio * 100);
              const slugOrKey = entry.projectSlug ?? entry.projectKey;
              const rowTooltip = `${entry.label} · ${t(rowSummary.stageLabel)} · ${t(rowSummary.statusText)} (${progressPct}%)`;
              return (
                <button
                  key={entry.projectKey}
                  type="button"
                  role="tab"
                  aria-selected={isSelected}
                  data-active={isSelected ? "true" : "false"}
                  data-liveness={rowSummary.state}
                  data-progress-pct={progressPct}
                  data-project-key={entry.projectKey}
                  data-project-slug={entry.projectSlug ?? ""}
                  data-testid={`live-stage-project-${slugOrKey}`}
                  className="zeus-live-stage-project-row"
                  title={rowTooltip}
                  onClick={() => onSelectProjectKey?.(entry.projectKey)}
                >
                  <StatusDot
                    tone={rowSummary.dotTone}
                    pulse={rowSummary.pulse}
                    className="zeus-live-stage-dot"
                  />
                  <span className="zeus-live-stage-project-name">{entry.label}</span>
                  <span className="zeus-live-stage-project-meta">
                    <span
                      className="zeus-live-stage-project-track"
                      data-tone={rowSummary.statusTone}
                      aria-hidden="true"
                    >
                      <span
                        className="zeus-live-stage-project-fill"
                        data-tone={rowSummary.statusTone}
                        style={{ width: `${progressPct}%` }}
                      />
                    </span>
                    <span
                      className="zeus-live-stage-project-status"
                      data-tone={rowSummary.statusTone}
                    >
                      {t(rowSummary.statusText)}
                    </span>
                  </span>
                </button>
              );
            })}
          </div>
        </section>
      )}

      {selection.hasBoth && (
        <div className="zeus-live-stage-subbar">
          <div
            className="zeus-live-stage-tabs"
            role="tablist"
            aria-label={t("切换实时舞台视图")}
          >
            <button
              type="button"
              role="tab"
              aria-selected={effectiveTab === "theater"}
              data-testid="live-stage-tab-theater"
              data-active={effectiveTab === "theater" ? "true" : "false"}
              className="zeus-live-stage-tab"
              onClick={() => setManualTab("theater")}
            >
              {t("议事席")}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={effectiveTab === "topology"}
              data-testid="live-stage-tab-topology"
              data-active={effectiveTab === "topology" ? "true" : "false"}
              className="zeus-live-stage-tab"
              onClick={() => setManualTab("topology")}
            >
              {t("执行进度")}
            </button>
          </div>
        </div>
      )}

      <div
        className="zeus-live-stage-body"
        data-mode={effectiveTab === "topology" ? "pulse" : "theater"}
      >
        {effectiveTab === "theater" && theater && theaterRunId ? (
          <DeliberationTheater key={theaterRunId} theater={theater} />
        ) : effectiveTab === "topology" && topologyGraph && topologyProjection ? (
          <div className="live-stage-topology-host" data-testid="live-stage-topology-view">
            <VerticalPulseRail
              key={topologyProjection.run_id}
              graph={topologyGraph}
              runId={topologyProjection.run_id}
              nowMs={nowMs}
              onOpenDetail={(view) => openRunDetail(topologyProjection.run_id, view)}
            />
          </div>
        ) : (
          <div className="vpulse-empty flex items-center gap-2">
            <MessageSquareText className="size-4 shrink-0" aria-hidden="true" />
            <span>{t("当前线程暂无活跃讨论或执行拓扑。")}</span>
          </div>
        )}
      </div>
    </>
  );

  return (
    <>
      {/* Desktop Wide (>= 1280px): Non-layout-pushing Macro Liveness Strip + Floating Overlay Window */}
      {isDesktopWide && (
        <div
          className="zeus-live-stage-floating-host"
          data-testid="zeus-live-stage-floating-host"
          data-expanded={expanded ? "true" : "false"}
        >
          {!expanded && visibleCollapsedEntries.length > 0 ? (
            <div
              className="zeus-live-stage-micro-list"
              data-testid="live-stage-floating-capsule"
              data-expanded="false"
              aria-label={t("活跃项目进度与心跳")}
            >
              {visibleCollapsedEntries.map((entry, idx) => {
                const liveness = deriveLiveStageProjectLiveness(entry, nowMs);
                const rowRunId = resolveProjectEntryTargetRunId(entry);
                const slugOrKey = entry.projectSlug ?? entry.projectKey;
                const isFirst = idx === 0;
                return (
                  <div
                    key={entry.projectKey}
                    className="zeus-live-stage-capsule shadow-edge"
                    data-testid={`live-stage-liveness-row-${slugOrKey}`}
                    data-liveness={liveness.state}
                    data-heartbeat-label={liveness.heartbeatLabel}
                    data-project-slug={entry.projectSlug ?? ""}
                    data-expanded="false"
                  >
                    <button
                      type="button"
                      id={isFirst ? "zeus-live-stage-trigger" : undefined}
                      data-testid={
                        isFirst
                          ? "live-stage-floating-trigger"
                          : `live-stage-liveness-trigger-${slugOrKey}`
                      }
                      aria-expanded={false}
                      className="zeus-live-stage-capsule-main"
                      onClick={() => openFloatingForProject(entry.projectKey)}
                      title={t("点击展开 {project} 实时舞台悬浮窗", {
                        project: entry.label,
                      })}
                    >
                      <StatusDot
                        tone={liveness.state === "idle" ? "muted" : liveness.dotTone}
                        pulse={liveness.pulse}
                        className="zeus-live-stage-dot"
                      />
                      <span className="zeus-live-stage-capsule-label">
                        <span className="zeus-live-stage-capsule-project">
                          {entry.label}
                        </span>
                        <span className="zeus-live-stage-capsule-sep" aria-hidden="true">
                          ·
                        </span>
                        <span className="zeus-live-stage-capsule-stage">
                          {t(liveness.stageLabel)}
                        </span>
                        <span className="zeus-live-stage-capsule-sep" aria-hidden="true">
                          ·
                        </span>
                        <span
                          className="zeus-live-stage-capsule-heartbeat"
                          data-liveness={liveness.state}
                        >
                          {t(liveness.heartbeatLabel)}
                        </span>
                      </span>
                      <ChevronDown
                        className="zeus-live-stage-capsule-chevron size-3.5 shrink-0"
                        data-rotated="false"
                        aria-hidden="true"
                      />
                    </button>

                    {rowRunId && (
                      <>
                        <span className="zeus-live-stage-capsule-divider" aria-hidden="true" />
                        <button
                          type="button"
                          data-testid={
                            isFirst
                              ? "live-stage-trigger-open-l2"
                              : `live-stage-row-open-l2-${slugOrKey}`
                          }
                          className="zeus-live-stage-capsule-detail"
                          onClick={() => openRunDetail(rowRunId, "topology")}
                          aria-label={t("直接进入 {project} L2 详情", {
                            project: entry.label,
                          })}
                          title={t("直接进入 L2 详情")}
                        >
                          <ArrowUpRight className="size-3.5" aria-hidden="true" />
                        </button>
                      </>
                    )}
                  </div>
                );
              })}

              {overflowCollapsedCount > 0 && (
                <button
                  type="button"
                  data-testid="live-stage-overflow-trigger"
                  className="zeus-live-stage-overflow-pill shadow-edge"
                  onClick={onToggleExpanded}
                >
                  <span>
                    {t("+{count} 个项目 · 展开全部", { count: overflowCollapsedCount })}
                  </span>
                  <ChevronDown className="size-3" aria-hidden="true" />
                </button>
              )}
            </div>
          ) : (
            <div
              className="zeus-live-stage-capsule shadow-edge"
              data-testid="live-stage-floating-capsule"
              data-expanded={expanded ? "true" : "false"}
            >
              <button
                type="button"
                id="zeus-live-stage-trigger"
                data-testid="live-stage-floating-trigger"
                aria-expanded={expanded}
                aria-controls={expanded ? "zeus-live-stage" : undefined}
                className="zeus-live-stage-capsule-main"
                onClick={onToggleExpanded}
                title={expanded ? t("收起实时舞台悬浮窗") : t("展开实时舞台悬浮窗")}
              >
                <StatusDot
                  tone={triggerSummary.isLiveActivity ? "live" : "muted"}
                  pulse={triggerSummary.isLiveActivity}
                  className="zeus-live-stage-dot"
                />
                <span className="zeus-live-stage-capsule-label">
                  <span className="zeus-live-stage-capsule-primary">
                    {t(triggerSummary.primaryLabel)}
                  </span>
                  <span className="zeus-live-stage-capsule-sep" aria-hidden="true">
                    ·
                  </span>
                  <span className="zeus-live-stage-capsule-secondary">
                    {t(triggerSummary.secondaryLabel)}
                  </span>
                </span>
                <ChevronDown
                  className="zeus-live-stage-capsule-chevron size-3.5 shrink-0"
                  data-rotated={expanded ? "true" : "false"}
                  aria-hidden="true"
                />
              </button>

              {!expanded && activeRunId && (
                <>
                  <span className="zeus-live-stage-capsule-divider" aria-hidden="true" />
                  <button
                    type="button"
                    data-testid="live-stage-trigger-open-l2"
                    className="zeus-live-stage-capsule-detail"
                    onClick={() => openRunDetail(activeRunId, "topology")}
                    aria-label={t("直接进入 L2 详情")}
                    title={t("直接进入 L2 详情")}
                  >
                    <ArrowUpRight className="size-3.5" aria-hidden="true" />
                  </button>
                </>
              )}
            </div>
          )}

          {expanded && (
            <aside
              id="zeus-live-stage"
              data-testid="zeus-live-stage"
              data-presentation="floating"
              data-active-tab={effectiveTab}
              data-active-project={
                activeProjectEntry?.projectSlug ?? activeProjectEntry?.projectKey ?? ""
              }
              className="zeus-live-stage-floating shadow-edge"
              aria-label={t("左侧实时执行舞台悬浮窗")}
            >
              {renderStageInner("floating")}
            </aside>
          )}
        </div>
      )}

      {/* Narrow Screen (< 1280px): Single-instance Slide-Over Drawer */}
      {!isDesktopWide && expanded && (
        <div
          className="zeus-live-stage-drawer-backdrop"
          data-testid="zeus-live-stage-drawer"
          onClick={onClose}
        >
          <aside
            className="zeus-live-stage-drawer shadow-sheet"
            aria-label={t("实时执行舞台抽屉")}
            onClick={(e) => e.stopPropagation()}
          >
            {renderStageInner("drawer")}
          </aside>
        </div>
      )}
    </>
  );
}

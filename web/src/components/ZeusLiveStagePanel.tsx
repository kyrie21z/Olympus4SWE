import {
  ArrowUpRight,
  GitBranch,
  MessageSquareText,
  PanelLeftClose,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { useI18n } from "../i18n";
import type { LiveStageSelection, LiveStageTab } from "../lib/deliberationPlayback";
import type { View } from "../lib/labels";
import { DeliberationTheater } from "./DeliberationTheater";
import { DynamicExecutionGraph } from "./DynamicExecutionGraph";
import { StatusDot } from "./ui/status-dot";
import "../styles/deliberation-theater.css";

export interface ZeusLiveStagePanelProps {
  selection: LiveStageSelection;
  desktopCollapsed: boolean;
  onToggleDesktopCollapsed: () => void;
  drawerOpen: boolean;
  onCloseDrawer: () => void;
  onOpenRun: (runId: string, view?: View) => void;
}

const DESKTOP_WIDE_QUERY = "(min-width: 1280px)";

function readIsDesktopWide(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return true;
  }
  return window.matchMedia(DESKTOP_WIDE_QUERY).matches;
}

export function ZeusLiveStagePanel({
  selection,
  desktopCollapsed,
  onToggleDesktopCollapsed,
  drawerOpen,
  onCloseDrawer,
  onOpenRun,
}: ZeusLiveStagePanelProps) {
  const { t } = useI18n();
  const [manualTab, setManualTab] = useState<LiveStageTab | null>(null);
  const [isDesktopWide, setIsDesktopWide] = useState<boolean>(readIsDesktopWide);
  const lastRecommendedRef = useRef<LiveStageTab | null>(selection.recommendedTab);
  const onCloseDrawerRef = useRef(onCloseDrawer);
  onCloseDrawerRef.current = onCloseDrawer;

  // Track viewport breakpoint so only ONE stage instance mounts at a time (desktop vs drawer).
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(DESKTOP_WIDE_QUERY);
    const apply = (matches: boolean) => {
      setIsDesktopWide(matches);
      if (matches) {
        onCloseDrawerRef.current();
      }
    };
    apply(mq.matches);
    const onChange = (event: MediaQueryListEvent) => apply(event.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  // Auto-switch seamlessly whenever the active stage transitions (Align <-> Execute).
  useEffect(() => {
    if (selection.recommendedTab !== lastRecommendedRef.current) {
      lastRecommendedRef.current = selection.recommendedTab;
      setManualTab(null);
    }
  }, [selection.recommendedTab]);

  // Close narrow-screen drawer on Escape.
  useEffect(() => {
    if (!drawerOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onCloseDrawer();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [drawerOpen, onCloseDrawer]);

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

  const renderStageInner = (mode: "desktop" | "drawer") => (
    <>
      <header className="zeus-live-stage-header">
        <div className="zeus-live-stage-title-group">
          <StatusDot
            tone={selection.isLiveActivity ? "live" : "ok"}
            pulse={selection.isLiveActivity}
          />
          <h2 className="zeus-live-stage-title">
            {effectiveTab === "theater" ? t("多体讨论剧场") : t("实时执行拓扑")}
          </h2>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {selection.hasBoth && (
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
                {t("讨论剧场")}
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
          )}

          {mode === "desktop" ? (
            <button
              type="button"
              id="zeus-live-stage-collapse"
              data-testid="live-stage-collapse-btn"
              className="dtheater-ctrl-btn"
              onClick={onToggleDesktopCollapsed}
              aria-label={t("收起左侧实时舞台")}
              title={t("收起左侧实时舞台")}
            >
              <PanelLeftClose className="size-3.5" />
            </button>
          ) : (
            <button
              type="button"
              data-testid="live-stage-drawer-close"
              className="dtheater-ctrl-btn"
              onClick={onCloseDrawer}
              aria-label={t("关闭实时舞台抽屉")}
              title={t("关闭")}
            >
              <X className="size-3.5" />
            </button>
          )}
        </div>
      </header>

      <div className="zeus-live-stage-body">
        {effectiveTab === "theater" && theater && theaterRunId ? (
          <DeliberationTheater
            theater={theater}
            onOpenRunDetail={() => {
              onCloseDrawer();
              onOpenRun(theaterRunId, "topology");
            }}
          />
        ) : effectiveTab === "topology" && topologyGraph && topologyProjection ? (
          <div className="live-stage-topology-host" data-testid="live-stage-topology-view">
            <div className="live-stage-topology-meta">
              <span className="inline-flex min-w-0 items-center gap-1.5 truncate">
                <GitBranch className="size-3.5 shrink-0 text-primary" />
                <span className="truncate font-mono text-[11px]">
                  {topologyProjection.run_id}
                </span>
              </span>
              <button
                type="button"
                data-testid="live-stage-open-l2-topology"
                className="dtheater-ctrl-btn"
                data-primary="true"
                onClick={() => {
                  onCloseDrawer();
                  onOpenRun(topologyProjection.run_id, "topology");
                }}
              >
                <span>{t("放大 L2 详情")}</span>
                <ArrowUpRight className="size-3" />
              </button>
            </div>

            <div className="live-stage-topology-scroll">
              <DynamicExecutionGraph
                graph={topologyGraph}
                onJumpEvent={() => {
                  onCloseDrawer();
                  onOpenRun(topologyProjection.run_id, "events");
                }}
              />
            </div>
          </div>
        ) : (
          <div className="dtheater-assignment-card flex items-center gap-2 text-muted-foreground">
            <MessageSquareText className="size-4 shrink-0" />
            <span>{t("当前线程暂无活跃讨论或执行拓扑。")}</span>
          </div>
        )}
      </div>
    </>
  );

  return (
    <>
      {/* Desktop Wide (>= 1280px): Single-instance Left Docked Live Stage */}
      {isDesktopWide && !desktopCollapsed && (
        <aside
          id="zeus-live-stage"
          data-testid="zeus-live-stage"
          data-active-tab={effectiveTab}
          className="zeus-live-stage"
          aria-label={t("左侧实时执行舞台")}
        >
          {renderStageInner("desktop")}
        </aside>
      )}

      {/* Narrow Screen (< 1280px): Single-instance Slide-Over Drawer */}
      {!isDesktopWide && drawerOpen && (
        <div
          className="zeus-live-stage-drawer-backdrop"
          data-testid="zeus-live-stage-drawer"
          onClick={onCloseDrawer}
        >
          <aside
            className="zeus-live-stage-drawer"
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

import { useEffect, useRef, useState, type RefObject } from "react";

import { useRunStream } from "../api/useRunStream";
import { LocaleToggle, useT } from "../i18n";
import { statusMeta } from "../lib/labels";
import type { RunEvidence } from "../lib/runComparison";
import type { AppRoute } from "../state/routes";
import type { Workbench, WorkbenchState } from "../state/workbench";
import { CollaborationView } from "./CollaborationView";
import { DeliberationPanel } from "./DeliberationPanel";
import { HitlDialog } from "./Dialogs";
import { EventBrowser } from "./EventBrowser";
import { ExecutionAnalysis } from "./ExecutionAnalysis";
import { HitlBanner } from "./HitlBanner";
import { InspectorDock } from "./InspectorDock";
import { ClarifyPanel, IntentCard } from "./IntentClarify";
import { StageHeader } from "./StageHeader";
import { ReplayDialog } from "./TaskReplay";
import { TopologyView } from "./TopologyView";
import { DesignView, MatrixView, WaterfallView } from "./Views";
import type { NyxOpenRequest } from "./ZeusShell";

const DOCK_MIN = 320;
const DOCK_MAX = 720;
const DOCK_STEP = 24;

function DockResizer({ cockpit }: { cockpit: RefObject<HTMLDivElement | null> }) {
  const t = useT();
  const drag = useRef<{ startX: number; startWidth: number } | null>(null);
  const dockWidth = () => document.getElementById("dock")?.getBoundingClientRect().width || 0;
  const setWidth = (width: number) =>
    cockpit.current?.style.setProperty(
      "--dock-width",
      `${Math.round(Math.min(Math.max(width, DOCK_MIN), DOCK_MAX))}px`,
    );
  return (
    <div
      id="dock-resizer"
      role="separator"
      aria-orientation="vertical"
      aria-label={t("调整检查器宽度")}
      tabIndex={0}
      onPointerDown={(event) => {
        drag.current = { startX: event.clientX, startWidth: dockWidth() };
        event.currentTarget.setPointerCapture(event.pointerId);
        event.preventDefault();
      }}
      onPointerMove={(event) => {
        if (!drag.current) return;
        setWidth(drag.current.startWidth - (event.clientX - drag.current.startX));
      }}
      onPointerUp={(event) => {
        drag.current = null;
        event.currentTarget.releasePointerCapture(event.pointerId);
      }}
      onKeyDown={(event) => {
        const step =
          event.key === "ArrowLeft" ? DOCK_STEP : event.key === "ArrowRight" ? -DOCK_STEP : 0;
        if (!step) return;
        event.preventDefault();
        setWidth(dockWidth() + step);
      }}
    />
  );
}

export interface AriadneRunDetailProps {
  runId: string;
  workbench: Workbench;
  state: WorkbenchState;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onOpenNyx: (req?: NyxOpenRequest) => void;
}

export function AriadneRunDetail({
  runId,
  workbench,
  state,
  onNavigate,
  onOpenNyx,
}: AriadneRunDetailProps) {
  const t = useT();
  const cockpit = useRef<HTMLDivElement>(null);
  const [replay, setReplay] = useState<{ runId: string; horizon: number; seq?: number } | null>(
    null,
  );

  const projection = state.projection?.run_id === runId ? state.projection : null;
  const eventSeq = state.eventFocus?.runId === runId ? state.eventFocus?.seq : undefined;
  const runMeta = projection ? statusMeta(projection.status) : null;

  useRunStream(
    runId,
    state.streamGeneration,
    {
      current: () => workbench.state.projection,
      apply: workbench.applyProjection,
      phase: (phase) => workbench.setPhase(phase),
      activity: (previews) => workbench.setActivity(previews),
      missing: (message) => workbench.toast(message),
    },
    { sse: workbench.sse },
  );

  function openReplay(seq?: number) {
    if (projection && (seq === undefined || (seq >= 1 && seq <= projection.latest_event_seq))) {
      setReplay({ runId: projection.run_id, horizon: projection.latest_event_seq, seq });
    }
  }

  useEffect(() => {
    if (replay && replay.runId !== runId) setReplay(null);
  }, [replay, runId]);

  function openCompareEvidence(targetRunId: string, evidence: RunEvidence) {
    if (evidence.view === "delivery") {
      workbench.openDeliveryEvidence(targetRunId);
      return;
    }
    workbench.openOracleTab(targetRunId, {
      view: evidence.view,
      eventSeq: evidence.view === "events" ? evidence.seq : undefined,
    });
  }

  const runSummary = state.allRuns.find((item) => item.run_id === runId) ?? null;
  const workspaceLabel =
    runSummary?.workspace_name ||
    (runSummary?.workspace_id
      ? state.workspaces.find((ws) => ws.workspace_id === runSummary.workspace_id)?.name
      : null);

  return (
    <div className="ariadne-detail-shell" id="ariadne-run-detail">
      <header className="ariadne-topbar">
        <div className="ariadne-topbar-left">
          <button
            type="button"
            id="btn-back-zeus"
            className="btn btn-quiet ariadne-back-btn"
            onClick={() => onNavigate({ kind: "zeus" })}
          >
            {t("← 返回 Zeus")}
          </button>
          <span className="ariadne-crumb-sep" aria-hidden="true">
            |
          </span>
          <div className="ariadne-breadcrumb">
            {workspaceLabel && (
              <>
                <span className="ariadne-crumb-ws">{workspaceLabel}</span>
                <span className="ariadne-crumb-sep" aria-hidden="true">
                  /
                </span>
              </>
            )}
            <span className="ariadne-crumb-run">{projection?.title || runId}</span>
            {runMeta && (
              <span className="badge ariadne-crumb-status" data-variant={runMeta.variant}>
                {runMeta.glyph} {runMeta.label}
              </span>
            )}
          </div>
        </div>

        <div className="ariadne-topbar-right">
          <button
            type="button"
            id="nav-oracle-board"
            className="btn btn-quiet zeus-topbar-pill"
            aria-label={t("返回 Oracle Board")}
            onClick={() => onNavigate({ kind: "runs" })}
          >
            {t("全部运行")}
          </button>

          <button
            type="button"
            id="ariadne-nyx-toggle"
            className="btn btn-quiet zeus-topbar-pill"
            onClick={() => onOpenNyx()}
          >
            {t("上下文 Nyx")}
          </button>

          <button
            type="button"
            id="theme-toggle"
            className="btn btn-quiet zeus-icon-btn"
            aria-label={state.theme === "dark" ? t("切换到浅色") : t("切换到深色")}
            title={state.theme === "dark" ? t("切换到浅色") : t("切换到深色")}
            onClick={() => workbench.toggleTheme()}
          >
            {state.theme === "dark" ? "☀" : "☾"}
          </button>

          <LocaleToggle />
        </div>
      </header>

      <div className="cockpit ariadne-detail-cockpit" ref={cockpit}>
        <main id="stage" className="scroller">
          <StageHeader workbench={workbench} state={state} onReplay={() => openReplay()} />
          <div className="stage-inline">
            <HitlBanner workbench={workbench} state={state} />
            <IntentCard state={state} />
            <ClarifyPanel workbench={workbench} state={state} />
            <DeliberationPanel workbench={workbench} state={state} />
          </div>
          <TopologyView workbench={workbench} state={state} />
          <DesignView state={state} workbench={workbench} />
          <MatrixView key={runId} workbench={workbench} state={state} />
          {state.view === "collaboration" && projection && (
            <CollaborationView
              key={projection.run_id}
              projection={projection}
              workbench={workbench}
            />
          )}
          <WaterfallView state={state} workbench={workbench} onReplay={openReplay} />
          {state.view === "analysis" && projection && (
            <ExecutionAnalysis
              key={projection.run_id}
              run={projection}
              runs={state.allRuns}
              onEvidence={openCompareEvidence}
              workbench={workbench}
            />
          )}
          {state.view === "events" && projection && (
            <EventBrowser
              key={`${projection.run_id}:${eventSeq ?? ""}`}
              projection={projection}
              workbench={workbench}
              onReplay={openReplay}
              initialSeq={eventSeq}
            />
          )}
          <footer className="stage-foot">
            <span id="foot-note">
              {projection
                ? t("{run} · 最近事件 #{seq}", {
                    run: projection.run_id,
                    seq: projection.latest_event_seq,
                  })
                : "Ariadne v0.1"}
            </span>
          </footer>
        </main>
        <DockResizer cockpit={cockpit} />
        <InspectorDock workbench={workbench} state={state} />
      </div>

      {replay && projection && replay.runId === projection.run_id && (
        <ReplayDialog
          runId={replay.runId}
          horizon={replay.horizon}
          initialSeq={replay.seq}
          liveSeq={projection.latest_event_seq}
          onExit={() => {
            setReplay(null);
            if (workbench.state.runId === replay.runId) workbench.loadRun(replay.runId);
          }}
        />
      )}
      <HitlDialog workbench={workbench} state={state} />
    </div>
  );
}

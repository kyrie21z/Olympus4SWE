import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";

import type { TaskPlan } from "./api/types";
import { useBoardStream } from "./api/useBoardStream";
import { useRunStream } from "./api/useRunStream";
import { HitlDialog, NewRunDialog, Toast } from "./components/Dialogs";
import { EventBrowser } from "./components/EventBrowser";
import { HitlBanner } from "./components/HitlBanner";
import { InspectorDock } from "./components/InspectorDock";
import { ClarifyPanel, IntentCard } from "./components/IntentClarify";
import { OracleBoard } from "./components/OracleBoard";
import { PantheonDock } from "./components/PantheonDock";
import { PlanEditor } from "./components/PlanEditor";
import { QuickRulingDrawer } from "./components/QuickRulingDrawer";
import { StageHeader } from "./components/StageHeader";
import { ReplayDialog } from "./components/TaskReplay";
import { ThreadRail } from "./components/ThreadRail";
import { TopologyView } from "./components/TopologyView";
import { DesignView, MatrixView, WaterfallView } from "./components/Views";
import { WorkspaceDialog } from "./components/WorkspaceDialog";
import { useT } from "./i18n";
import type { RunEvidence } from "./lib/runComparison";
import { useWorkbench, type Workbench } from "./state/workbench";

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
        const step = event.key === "ArrowLeft" ? DOCK_STEP : event.key === "ArrowRight" ? -DOCK_STEP : 0;
        if (!step) return;
        event.preventDefault();
        setWidth(dockWidth() + step);
      }}
    />
  );
}

export function App({ workbench }: { workbench: Workbench }) {
  const t = useT();
  const state = useWorkbench(workbench);
  const cockpit = useRef<HTMLDivElement>(null);
  const [replay, setReplay] = useState<{ runId: string; horizon: number; seq?: number } | null>(null);
  const [editor, setEditor] = useState<{ runId: string; plan: TaskPlan; review: boolean } | null>(null);
  const [planFeedback, setPlanFeedback] = useState<{ runId: string; hash: string; text: string }>();
  const projection = state.projection?.run_id === state.runId ? state.projection : null;
  const eventSeq = state.eventFocus?.runId === state.runId ? state.eventFocus?.seq : undefined;
  const plan = projection?.plan;
  const planReview = Boolean(plan?.tasks.length && !projection?.plan_approved &&
    state.approvalSnapshot?.runId === projection?.run_id &&
    state.approvalSnapshot?.reviews.get("approve_plan")?.command.target_hash === plan.content_hash);
  const editablePlan = plan?.tasks.length && (planReview || projection?.blueprint_completed) ? plan : null;
  const editorStale = editor?.plan.content_hash !== editablePlan?.content_hash || editor?.review !== planReview;
  const preparedFeedback = planReview && planFeedback?.runId === projection?.run_id &&
    planFeedback?.hash === plan?.content_hash ? planFeedback : undefined;
  const openPlanEditor = projection && editablePlan
    ? () => setEditor({ runId: projection.run_id, plan: editablePlan, review: planReview })
    : undefined;

  function openReplay(seq?: number) {
    if (projection && (seq === undefined || (seq >= 1 && seq <= projection.latest_event_seq))) {
      setReplay({ runId: projection.run_id, horizon: projection.latest_event_seq, seq });
    }
  }

  useEffect(() => {
    if (replay && (state.activeSurface !== "oracle" || state.runId !== replay.runId)) setReplay(null);
  }, [replay, state.activeSurface, state.runId]);

  useEffect(() => {
    if (editor && (state.activeSurface !== "oracle" || state.runId !== editor.runId)) setEditor(null);
  }, [editor, state.activeSurface, state.runId]);

  function openCompareEvidence(runId: string, evidence: RunEvidence) {
    if (evidence.view === "delivery") {
      workbench.openDeliveryEvidence(runId);
      return;
    }
    workbench.openOracleTab(runId, {
      view: evidence.view, eventSeq: evidence.view === "events" ? evidence.seq : undefined,
    });
  }

  useBoardStream(
    {
      apply: workbench.applyBoardSnapshot,
    },
    { sse: workbench.sse },
  );

  useRunStream(
    state.activeSurface === "oracle" ? state.runId : null,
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

  useLayoutEffect(() => {
    document.body.dataset.surface = state.activeSurface;
    document.body.dataset.dock =
      state.activeSurface === "oracle" && state.dockOpen ? "open" : "closed";
    if (state.railCollapsed !== null) {
      document.body.dataset.rail = state.railCollapsed ? "collapsed" : "expanded";
    }
  });

  return (
    <>
      <div className="cockpit" ref={cockpit}>
        <ThreadRail workbench={workbench} state={state} />
        {state.activeSurface === "board" ? (
          <OracleBoard
            workbench={workbench}
            state={state}
            footerSlot={<PantheonDock workbench={workbench} state={state} />}
            onQuickRule={(runId) => workbench.openQuickDrawer(runId)}
            onCompareEvidence={openCompareEvidence}
          />
        ) : (
          <main id="stage" className="scroller">
            <StageHeader workbench={workbench} state={state} onReplay={() => openReplay()} />
            <div className="stage-inline">
              <HitlBanner
                workbench={workbench}
                state={state}
                onEditPlan={planReview ? openPlanEditor : undefined}
                preparedPlanFeedback={preparedFeedback}
                onPlanFeedbackSubmitted={() => setPlanFeedback(undefined)}
              />
              <IntentCard state={state} />
              <ClarifyPanel workbench={workbench} state={state} />
            </div>
            <TopologyView workbench={workbench} state={state} onEditPlan={openPlanEditor} />
            <DesignView state={state} workbench={workbench} />
            <MatrixView key={state.runId} workbench={workbench} state={state} />
            <WaterfallView state={state} workbench={workbench} onReplay={openReplay} />
            {state.view === "events" && projection && (
              <EventBrowser key={`${projection.run_id}:${eventSeq ?? ""}`} projection={projection}
                workbench={workbench} onReplay={openReplay} initialSeq={eventSeq} />
            )}
            <footer className="stage-foot">
              <span id="foot-note">
                {state.projection
                  ? t("{run} · 最近事件 #{seq}", {
                      run: state.projection.run_id,
                      seq: state.projection.latest_event_seq,
                    })
                  : "Ariadne v0.1"}
              </span>
            </footer>
          </main>
        )}
        <DockResizer cockpit={cockpit} />
        <InspectorDock workbench={workbench} state={state} />
      </div>
      {editor && state.activeSurface === "oracle" && editor.runId === state.runId && (
        <PlanEditor
          runId={editor.runId}
          base={editor.plan}
          stale={editorStale}
          onClose={() => setEditor(null)}
          onApply={editor.review && projection?.status === "awaiting_human" ? overrides => workbench.applyPlanEdits(
            editor.runId, editor.plan.content_hash, overrides,
          ) : undefined}
          onPrepareFeedback={editor.review ? text => {
            if (editorStale) return;
            setPlanFeedback({ runId: editor.runId, hash: editor.plan.content_hash, text });
            setEditor(null);
          } : undefined}
        />
      )}
      {replay && projection && state.activeSurface === "oracle" && replay.runId === projection.run_id && (
        <ReplayDialog runId={replay.runId} horizon={replay.horizon} initialSeq={replay.seq}
          liveSeq={projection.latest_event_seq} onExit={() => {
            setReplay(null);
            if (workbench.state.runId === replay.runId) workbench.loadRun(replay.runId);
          }} />
      )}
      <QuickRulingDrawer workbench={workbench} state={state} />
      <WorkspaceDialog workbench={workbench} state={state} />
      <NewRunDialog workbench={workbench} state={state} />
      <HitlDialog workbench={workbench} state={state} />
      <Toast state={state} />
    </>
  );
}

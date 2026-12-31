/*
 * L2 Ariadne Detail Page — Preserves all 7 Ariadne views + InspectorDock + ReplayDialog
 * under a clean T3 Code 52px topbar header.
 */
import { ArrowLeft, BookOpen, Layers, Moon, Sun } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";

import { useRunStream } from "../api/useRunStream";
import { LocaleToggle, useT } from "../i18n";
import { statusMeta } from "../lib/labels";
import { resolveEffectiveRunStatus } from "../lib/verificationTrustFlow";
import type { RunEvidence } from "../lib/runComparison";
import type { AppRoute } from "../state/routes";
import type { Workbench, WorkbenchState } from "../state/workbench";
import { CollaborationView } from "./CollaborationView";
import { DeliberationPanel } from "./DeliberationPanel";
import { HitlDialog } from "./Dialogs";
import { EventBrowser } from "./EventBrowser";
import { ExecutionAnalysis } from "./ExecutionAnalysis";
import { GitPrStatusControl } from "./GitPrStatusControl";
import { HitlBanner } from "./HitlBanner";
import { InspectorDock } from "./InspectorDock";
import { ClarifyPanel, IntentCard } from "./IntentClarify";
import { StageHeader } from "./StageHeader";
import { ReplayDialog } from "./TaskReplay";
import { DeliveryOutputBanner, TopologyView } from "./TopologyView";
import { DesignView, MatrixView, WaterfallView } from "./Views";
import type { NyxOpenRequest } from "./ZeusShell";
import { Button } from "./ui/button";
import { Separator } from "./ui/separator";
import { StatusDot } from "./ui/status-dot";

const DOCK_MIN = 320;
const DOCK_MAX = 720;
const DOCK_STEP = 24;

function statusDotTone(variant: string): "ok" | "warn" | "bad" | "live" | "muted" {
  if (variant === "ok") return "ok";
  if (variant === "warn") return "warn";
  if (variant === "bad") return "bad";
  if (variant === "live" || variant === "accent") return "live";
  return "muted";
}

function statusTextClass(variant: string): string {
  if (variant === "bad") return "text-error-foreground";
  if (variant === "warn") return "text-warning-foreground";
  return "text-muted-foreground";
}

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
  const runMeta = projection ? statusMeta(resolveEffectiveRunStatus(projection)) : null;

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
  const matchedWorkspace = runSummary?.workspace_id
    ? state.workspaces.find((ws) => ws.workspace_id === runSummary.workspace_id) ?? null
    : null;
  const workspaceLabel = runSummary?.workspace_name || matchedWorkspace?.name || null;
  const runProjectSlug = matchedWorkspace?.workspace_id ?? null;

  return (
    <div
      className="ariadne-detail-shell flex min-h-dvh flex-col bg-background text-foreground min-[1025px]:h-dvh min-[1025px]:overflow-hidden"
      id="ariadne-run-detail"
    >
      <header className="ariadne-topbar flex min-h-[var(--workspace-topbar-height)] shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border/50 bg-background px-3 py-1.5 sm:px-4 min-[1025px]:h-[var(--workspace-topbar-height)] min-[1025px]:flex-nowrap min-[1025px]:py-0">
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
            {workspaceLabel && (
              <>
                <span className="hidden truncate text-xs text-muted-foreground sm:inline">
                  {workspaceLabel}
                </span>
                <span className="hidden text-xs text-muted-foreground/50 sm:inline" aria-hidden="true">
                  /
                </span>
              </>
            )}
            <span className="truncate text-sm font-medium tracking-tight text-foreground">
              {projection?.title || runId}
            </span>
            {runMeta && (
              <span
                className={`inline-flex shrink-0 items-center gap-1.5 text-xs font-medium tabular-nums ${statusTextClass(runMeta.variant)}`}
                data-variant={runMeta.variant}
              >
                <StatusDot
                  tone={statusDotTone(runMeta.variant)}
                  pulse={runMeta.variant === "live"}
                  className="size-1.5"
                />
                <span>{runMeta.label}</span>
              </span>
            )}
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {runProjectSlug && (
            <GitPrStatusControl
              projectSlug={runProjectSlug}
              onToast={(message) => workbench.toast(message)}
            />
          )}
          <Button
            type="button"
            id="nav-oracle-board"
            variant="ghost"
            size="compact"
            className="gap-1.5 text-muted-foreground hover:text-foreground"
            aria-label={t("返回 Olympus 工作台")}
            onClick={() => onNavigate({ kind: "runs" })}
          >
            <Layers className="size-3.5" />
            <span className="hidden sm:inline">{t("全部运行")}</span>
          </Button>

          <Button
            type="button"
            id="ariadne-nyx-toggle"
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

      <div className="cockpit ariadne-detail-cockpit" ref={cockpit}>
        <main id="stage" className="scroller">
          <StageHeader workbench={workbench} state={state} onReplay={() => openReplay()} />
          <div className="stage-inline">
            <HitlBanner workbench={workbench} state={state} />
            <DeliveryOutputBanner workbench={workbench} state={state} />
            <IntentCard state={state} />
            <ClarifyPanel workbench={workbench} state={state} />
            <DeliberationPanel key={runId} workbench={workbench} state={state} />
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
                : "Olympus"}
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

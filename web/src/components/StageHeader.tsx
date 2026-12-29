import { Fragment } from "react";
import { Check, X } from "lucide-react";

import { localized, useT } from "../i18n";
import { resolveHeaderStagePipeline } from "../lib/hermesStageStrip";
import { resolveEffectiveRunStatus } from "../lib/verificationTrustFlow";
import type { Workbench, WorkbenchState } from "../state/workbench";
import { statusMeta, VIEWS, type View } from "../lib/labels";
import { highlightProgress } from "../lib/readingPosition";
import { StatCells } from "./ui";

const VIEW_LABELS: Record<View, string> = localized({
  topology: "工作流",
  design: "架构规格",
  matrix: "追踪矩阵",
  collaboration: "协作视图",
  waterfall: "执行瀑布",
  analysis: "执行分析",
  events: "事件浏览",
});

const STAGE_STATUS: Record<string, string> = {
  done: "已完成", active: "运行中", blocked: "中断/阻塞", skipped: "已跳过",
};

// Council alignment, architecture structure, Hermes planning, Hephaestus build and Argus verification.
const STAGES: Record<string, { label: string; icon: string; view: View; target: string }> = {
  align: {
    label: "需求", view: "design", target: "run-spec-detail",
    icon: "M12 2c0 4-5 5-5 8a5 5 0 0 0 10 0V7l-2 2c1-3-1-6-3-7ZM6 15h12m-9 0 2 7h2l2-7",
  },
  design: {
    label: "设计", view: "design", target: "run-design-detail",
    icon: "M2 8l10-5 10 5H2ZM5 11v7m5-7v7m4-7v7m5-7v7M3 21h18",
  },
  plan: {
    label: "编排", view: "topology", target: "topology-title",
    icon: "M2 9h6v6H2zM16 3h6v6h-6zM16 15h6v6h-6zM8 12h4m4-6h-4v12h4",
  },
  execute: {
    label: "执行", view: "waterfall", target: "waterfall-title",
    icon: "m9 5 4-3 9 9-4 4-3-3L6 21a2 2 0 0 1-3-3l9-9z",
  },
  verify: {
    label: "验收", view: "topology", target: "delivery-title",
    icon: "M2 12Q12-3 22 12 12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z",
  },
  hermes_dispatch: {
    label: "Hermes 派工", view: "topology", target: "workflow-graph",
    icon: "M2 9h6v6H2zM16 3h6v6h-6zM16 15h6v6h-6zM8 12h4m4-6h-4v12h4",
  },
  hermes_execute: {
    label: "Worker 实现", view: "topology", target: "workflow-graph",
    icon: "m9 5 4-3 9 9-4 4-3-3L6 21a2 2 0 0 1-3-3l9-9z",
  },
  hermes_verify: {
    label: "独立验货", view: "topology", target: "workflow-graph",
    icon: "M2 12Q12-3 22 12 12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z",
  },
};

function focusStage(target: HTMLElement) {
  const heading = target.querySelector<HTMLElement>("h2, h3") ?? target;
  heading.tabIndex = -1;
  heading.focus({ preventScroll: true });
  const stage = document.getElementById("stage");
  const header = stage?.querySelector(".stage-head");
  if (stage && header && getComputedStyle(header).position === "sticky") {
    stage.scrollBy({ top: target.getBoundingClientRect().top - header.getBoundingClientRect().bottom - 12 });
  } else {
    target.scrollIntoView({ block: "start" });
  }
  highlightProgress(heading);
}

export function StageHeader({ workbench, state, onReplay }: {
  workbench: Workbench; state: WorkbenchState; onReplay: () => void;
}) {
  const t = useT();
  const projection = state.projection;
  const effectiveStatus = projection ? resolveEffectiveRunStatus(projection) : "";
  const runMeta = projection ? statusMeta(effectiveStatus) : null;
  const budgetHold = projection?.hitl_banner?.kind === "budget_exhausted";
  const connection = workbench.connectionText();
  const progress = projection?.progress;
  const paused = effectiveStatus === "paused";
  const hasTasks = Boolean(projection?.dag.nodes.length);
  const showPause = Boolean(projection && hasTasks && (effectiveStatus === "running" || paused));
  const canReopen = Boolean(projection && effectiveStatus === "completed");
  const hasFailedDeliveryCriteria = (projection?.delivery_acceptance?.counts.failed ?? 0) > 0;
  const headerPipeline = resolveHeaderStagePipeline(projection);
  const stages = headerPipeline.stages;

  function jumpToStage(id: string, status: string) {
    const destination = STAGES[id];
    if (!projection || projection.run_id !== state.runId || !destination) return;
    if (status === "skipped") {
      workbench.toast(t("此运行已跳过{stage}阶段。", { stage: t(destination.label) }));
      return;
    }
    const showInput = id === "align" && !projection.spec;
    if (id === "plan" && projection.plan?.content_hash) {
      workbench.openTaskGraph(projection.plan.content_hash);
    } else {
      workbench.setView(showInput ? "topology" : destination.view);
    }
    // setView commits synchronously. Only focus content visible for this run.
    const target = document.getElementById(showInput ? "intent-card" : destination.target);
    if (target?.getClientRects().length) {
      focusStage(target);
      return;
    }
    if (id === "design") {
      const design = document.getElementById("design-title");
      if (design) focusStage(design);
      return;
    }
    const phase = document.querySelector<HTMLElement>(`#workflow-graph [data-stage-id="${id}"]`);
    const fallback = phase ?? document.getElementById("run-progress-title");
    if (fallback) focusStage(fallback);
    workbench.toast(t("当前还没有{stage}阶段的产物。", { stage: t(destination.label) }));
  }

  return (
    <header className="stage-head">
      <div className="stage-title-row">
        <div className="stage-title-group">
          <h1 className="stage-title" id="run-title">
            {projection?.title || t("Olympus 执行工作台")}
          </h1>
          <span
            className="stage-status-inline"
            data-variant={budgetHold ? "warn" : runMeta?.variant || "muted"}
            id="run-kicker"
          >
            <span className="stage-status-dot" aria-hidden="true" />
            <span>
              {budgetHold
                ? t("预算暂停")
                : runMeta
                  ? runMeta.label
                  : t("准备就绪")}
            </span>
          </span>
          {hasFailedDeliveryCriteria && (
            <span className="stage-status-inline" data-variant="bad" id="run-delivery-outcome">
              <span className="stage-status-dot" aria-hidden="true" />
              <span>{t("✕ 交付未通过")}</span>
            </span>
          )}
          <span
            className="stage-status-inline"
            data-variant="warn"
            id="run-connection"
            role="status"
            hidden={!connection}
          >
            <span className="stage-status-dot" aria-hidden="true" />
            <span>{connection}</span>
          </span>
        </div>
        <nav className="view-switcher" aria-label={t("视图切换")}>
          {VIEWS.map((view) => (
            <a
              key={view}
              className="rail-link"
              href={`#${view}`}
              data-view={view}
              aria-current={state.view === view ? "page" : undefined}
              onClick={(event) => {
                event.preventDefault();
                workbench.setView(view);
              }}
            >
              <span className="rail-label">{VIEW_LABELS[view]}</span>
            </a>
          ))}
        </nav>
        <div className="stage-actions">
          {projection && projection.run_id === state.runId && (
            <button className="btn btn-quiet" type="button" onClick={onReplay}>{t("故障复盘")}</button>
          )}
          <button
            type="button"
            className="btn btn-quiet"
            id="btn-reopen-run"
            hidden={!canReopen}
            onClick={() => workbench.openReopenRun()}
          >
            {t("追加工单")}
          </button>
          <button
            type="button"
            className="btn btn-quiet"
            id="btn-dock-open"
            hidden={state.dockOpen}
            onClick={() => workbench.setDockOpen(true, true)}
          >
            {t("检查器")}
          </button>
          <button
            type="button"
            className={paused ? "btn btn-quiet" : "btn btn-danger"}
            id="btn-toggle-pause"
            hidden={!showPause}
            disabled={workbench.recoveryPending()}
            onClick={() => void workbench.togglePause()}
          >
            {paused ? t("恢复运行") : t("暂停调度")}
          </button>
        </div>
      </div>
      <div className="stage-bar-row">
        <nav
          className="stage-pipeline"
          id="stage-pipeline"
          data-stage-mode={headerPipeline.mode}
          aria-label={t("阶段进度")}
        >
          {stages.map((stage, index) => {
            const destination = STAGES[stage.id];
            const label = destination ? t(destination.label) : t(stage.label);
            const status = t(STAGE_STATUS[stage.status] ?? "等待");
            return (
              <Fragment key={stage.id || index}>
                <button type="button" className="stage-step" data-stage-id={stage.id} data-status={stage.status}
                  disabled={!destination || projection?.run_id !== state.runId}
                  title={`${label} · ${status}`} aria-label={`${label} · ${status}`}
                  onClick={() => jumpToStage(stage.id, stage.status)}>
                  {stage.status === "done" || stage.status === "blocked" ? (
                    <span className="stage-step-status" aria-hidden="true">
                      {stage.status === "done" ? (
                        <Check className="size-3 shrink-0" aria-hidden="true" />
                      ) : (
                        <X className="size-3 shrink-0" aria-hidden="true" />
                      )}
                    </span>
                  ) : (
                    <span className="stage-step-dot" aria-hidden="true" />
                  )}
                  <span className="stage-step-label">{label}</span>
                </button>
                {index < stages.length - 1 ? <span className="stage-step-arrow" aria-hidden="true">/</span> : null}
              </Fragment>
            );
          })}
        </nav>
        <div className="stat-band" id="stat-band" aria-label={t("运行指标")}>
          {progress && progress.total_tasks > 0 ? (
            <StatCells
              items={[
                {
                  label: t("已验收任务"),
                  value: `${progress.verified_tasks} / ${progress.total_tasks} · ${Math.floor(
                    (progress.verified_tasks * 100) / progress.total_tasks,
                  )}%`,
                },
              ]}
            />
          ) : null}
        </div>
      </div>
    </header>
  );
}

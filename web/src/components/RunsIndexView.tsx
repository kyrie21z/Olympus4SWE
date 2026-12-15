import { useState } from "react";

import type { RunSummary } from "../api/types";
import { useBoardStream } from "../api/useBoardStream";
import { LocaleToggle, useT } from "../i18n";
import { statusMeta } from "../lib/labels";
import type { RunEvidence } from "../lib/runComparison";
import type { AppRoute } from "../state/routes";
import type { BoardModeFilter, Workbench, WorkbenchState } from "../state/workbench";
import { RunComparison } from "./RunComparison";
import { Badge } from "./ui";
import type { NyxOpenRequest } from "./ZeusShell";

const MAX_COMPARE_RUNS = 4;

const MODE_FILTERS: { id: BoardModeFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "brownfield", label: "Brownfield" },
  { id: "greenfield", label: "Greenfield" },
  { id: "spec_only", label: "Spec-Only" },
];

export interface RunsIndexViewProps {
  projectSlug?: string;
  workbench: Workbench;
  state: WorkbenchState;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onOpenNyx: (req?: NyxOpenRequest) => void;
  onBrowseWorkflows: () => void;
}

const MODE_LABELS: Record<string, string> = {
  brownfield: "Brownfield",
  greenfield: "Greenfield",
  spec_only: "Spec-Only",
};

function matchesProjectSlug(run: RunSummary, slug: string): boolean {
  const needle = slug.toLowerCase();
  if (run.workspace_name && run.workspace_name.toLowerCase() === needle) return true;
  if (run.title.toLowerCase().includes(needle)) return true;
  return false;
}

export function RunsIndexView({
  projectSlug,
  workbench,
  state,
  onNavigate,
  onOpenNyx,
  onBrowseWorkflows,
}: RunsIndexViewProps) {
  const t = useT();
  const [pickingRuns, setPickingRuns] = useState(false);
  const [chosenIds, setChosenIds] = useState<string[]>([]);
  const [comparedRuns, setComparedRuns] = useState<RunSummary[] | null>(null);

  useBoardStream(
    { apply: workbench.applyBoardSnapshot },
    { sse: workbench.sse },
  );

  const modeFiltered = state.runs.filter(
    (run) =>
      (state.boardModeFilter === "all" || run.workspace_mode === state.boardModeFilter) &&
      (!projectSlug || matchesProjectSlug(run, projectSlug)),
  );
  const visibleRuns = state.showArchived
    ? modeFiltered.filter((run) => run.is_archived || run.ball_holder === "done")
    : modeFiltered.filter((run) => !run.is_archived);

  const selectedRuns = chosenIds.flatMap((id) => {
    const found = visibleRuns.find((item) => item.run_id === id);
    return found ? [found] : [];
  });
  const selectedIds = selectedRuns.map((run) => run.run_id);
  const connection = workbench.connectionText();

  function openCompareEvidence(runId: string, evidence: RunEvidence) {
    setComparedRuns(null);
    if (evidence.view === "delivery") {
      workbench.openDeliveryEvidence(runId);
      return;
    }
    onNavigate({
      kind: "run",
      runId,
      view: evidence.view,
      eventSeq: evidence.view === "events" ? evidence.seq : undefined,
    });
  }

  return (
    <div className="runs-page-shell" id="runs-index-page">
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
          <h1 className="runs-page-title">{t("全部运行列表")}</h1>
          {projectSlug && (
            <span className="runs-project-pill">
              <span>{t("筛选项目：{slug}", { slug: projectSlug })}</span>
              <button
                type="button"
                className="runs-project-clear"
                aria-label={t("清除项目筛选")}
                onClick={() => onNavigate({ kind: "runs" })}
              >
                ×
              </button>
            </span>
          )}
          <span
            id="run-connection"
            className="badge"
            data-variant="warn"
            role="status"
            aria-live="polite"
            hidden={!connection}
          >
            {connection}
          </span>
        </div>

        <div className="ariadne-topbar-right">
          <button
            type="button"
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

      <main id="oracle-board" className="runs-main" aria-label={t("全部运行列表")}>
        <div className="runs-toolbar">
          <div className="runs-toolbar-left">
            <select
              id="workspace-switcher"
              className="runs-select"
              aria-label={t("按工作区筛选")}
              value={state.selectedWorkspaceId ?? ""}
              onChange={(e) => workbench.selectWorkspace(e.currentTarget.value || null)}
            >
              <option value="">{t("All Projects")}</option>
              {state.workspaces.map((ws) => (
                <option key={ws.workspace_id} value={ws.workspace_id}>
                  {ws.name}
                </option>
              ))}
            </select>

            <div className="runs-mode-filters" role="group" aria-label={t("按工作区模式筛选")}>
              {MODE_FILTERS.map((filter) => {
                const active = state.boardModeFilter === filter.id;
                return (
                  <button
                    key={filter.id}
                    type="button"
                    className="btn btn-quiet runs-filter-pill"
                    data-mode-filter={filter.id}
                    aria-pressed={active}
                    onClick={() => workbench.setBoardModeFilter(filter.id)}
                  >
                    {t(filter.label)}
                  </button>
                );
              })}
            </div>

            <button
              type="button"
              id="nav-archive"
              className="btn btn-quiet runs-filter-pill"
              aria-pressed={state.showArchived}
              onClick={() => workbench.toggleArchive()}
            >
              {state.showArchived ? t("查看进行中") : t("查看已归档")}
            </button>
          </div>

          <div className="runs-toolbar-right">
            {pickingRuns ? (
              <>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={selectedRuns.length < 2}
                  onClick={() => setComparedRuns(selectedRuns)}
                >
                  {t("对比所选运行")}
                </button>
                <button
                  type="button"
                  className="btn btn-quiet"
                  onClick={() => {
                    setPickingRuns(false);
                    setChosenIds([]);
                  }}
                >
                  {t("取消")}
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn btn-quiet"
                onClick={() => {
                  setPickingRuns(true);
                  setChosenIds([]);
                }}
              >
                {t("比较运行")}
              </button>
            )}

            <button
              type="button"
              id="nav-workspaces"
              className="btn btn-quiet"
              onClick={() => void workbench.openWorkspaceManager()}
            >
              {t("工作区")}
            </button>

            <button
              type="button"
              className="btn btn-quiet"
              onClick={onBrowseWorkflows}
            >
              {t("工作流库")}
            </button>

            <button
              type="button"
              id="btn-issue-oracle"
              className="btn btn-primary"
              onClick={() => void workbench.openNewRun()}
            >
              + {t("新建高级运行")}
            </button>
          </div>
        </div>

        {visibleRuns.length === 0 ? (
          <section className="runs-empty">
            <p>{t("当前筛选条件下暂无运行记录。")}</p>
          </section>
        ) : (
          <ul className="runs-list" id="runs-list">
            {visibleRuns.map((run) => {
              const meta = statusMeta(run.status);
              const modeLabel = t(MODE_LABELS[run.workspace_mode] ?? run.workspace_mode);
              const selected = selectedIds.includes(run.run_id);
              return (
                <li
                  key={run.run_id}
                  className="oracle-card runs-row"
                  data-run-id={run.run_id}
                  data-status={run.status}
                  data-mode={run.workspace_mode}
                  data-workspace-mode={run.workspace_mode}
                >
                  {pickingRuns && (
                    <label className="compare-select runs-compare-check">
                      <input
                        type="checkbox"
                        checked={selected}
                        disabled={!selected && selectedIds.length >= MAX_COMPARE_RUNS}
                        aria-label={t("选择 {title} 进行对比", { title: run.title })}
                        onChange={(event) =>
                          setChosenIds(
                            event.currentTarget.checked
                              ? [...selectedIds, run.run_id]
                              : selectedIds.filter((id) => id !== run.run_id),
                          )
                        }
                      />
                    </label>
                  )}

                  <button
                    type="button"
                    className="oracle-card-trigger runs-row-trigger"
                    onClick={() =>
                      onNavigate({
                        kind: "run",
                        runId: run.run_id,
                        view: "topology",
                      })
                    }
                  >
                    <div className="runs-row-main">
                      <div className="runs-row-title-line">
                        <strong className="runs-row-title">{run.title}</strong>
                        <Badge variant={meta.variant}>
                          {meta.glyph} {meta.label}
                        </Badge>
                        <span className="runs-mode-tag">{modeLabel}</span>
                      </div>
                      <div className="runs-row-meta">
                        <span className="zeus-meta-mono">{run.run_id}</span>
                        {run.workflow_name && <span>· {run.workflow_name}</span>}
                        {run.workspace_name && <span>· {run.workspace_name}</span>}
                      </div>
                    </div>
                    <span className="runs-row-arrow" aria-hidden="true">
                      {t("打开详情")} ↗
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}

        {comparedRuns && (
          <RunComparison
            runs={comparedRuns}
            onClose={() => setComparedRuns(null)}
            onEvidence={openCompareEvidence}
          />
        )}
      </main>
    </div>
  );
}

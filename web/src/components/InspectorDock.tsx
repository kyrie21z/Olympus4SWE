import { ArrowUpRight, ChevronRight, PanelRightClose } from "lucide-react";
import { Fragment, type ReactNode } from "react";

import type { DagNode, DeliveryAcceptance, DeliveryCriterion, RunProjection } from "../api/types";
import { deliveryLogUrl } from "../api/client";
import { useT } from "../i18n";
import { localized } from "../i18n/localized";
import { tr } from "../i18n/translate";
import { formatInspectorEvent, summarizeWorkflowNode } from "../lib/inspectorFormat";
import {
  DELIVERY_STATUS,
  localizeError,
  NODE_LABELS,
  POST_DAG_OUTCOME,
  POST_DAG_PHASE,
  POST_DAG_STATUS,
  retryMessage,
  retryNextStep,
  statusMeta,
  taskDisplayStatus,
  type Tab,
} from "../lib/labels";
import { taskDispatchStates } from "../lib/taskDispatch";
import type { Workbench, WorkbenchState } from "../state/workbench";
import { RecordedArtifactCards } from "./Artifacts";
import { TaskRetryProgress } from "./TaskRetryProgress";
import { Card, KeyValues, Notice, ReceiptBlock, Row, SubPane, ToolRow } from "./ui";
import { StatusDot } from "./ui/status-dot";

type DockTone = "ok" | "live" | "warn" | "bad" | "muted";

function toDockTone(variant?: string): DockTone {
  if (variant === "ok") return "ok";
  if (variant === "warn") return "warn";
  if (variant === "bad") return "bad";
  if (variant === "live" || variant === "accent") return "live";
  return "muted";
}

function DockStatusInline({ variant, children }: { variant?: string; children: ReactNode }) {
  const tone = toDockTone(variant);
  const textTone =
    tone === "bad"
      ? "text-error-foreground"
      : tone === "warn"
        ? "text-warning-foreground"
        : "text-foreground";
  return (
    <span
      className={`inline-flex items-center gap-1.5 text-xs font-medium tabular-nums ${textTone}`}
      data-variant={variant || "muted"}
    >
      <StatusDot tone={tone} pulse={tone === "live"} className="size-1.5" />
      <span>{children}</span>
    </span>
  );
}

function DockMetaRow({
  status,
  items,
}: {
  status?: { variant?: string; label: ReactNode } | null;
  items: Array<{ key: string; label: ReactNode; tone?: "warn" | "bad" | "live" | "muted" }>;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs tabular-nums">
      {status ? <DockStatusInline variant={status.variant}>{status.label}</DockStatusInline> : null}
      {items.map((item, idx) => {
        const cls =
          item.tone === "bad"
            ? "text-error-foreground"
            : item.tone === "warn"
              ? "text-warning-foreground"
              : item.tone === "live"
                ? "text-foreground"
                : "text-muted-foreground";
        return (
          <Fragment key={item.key}>
            {(status || idx > 0) && (
              <span className="text-muted-foreground/45 select-none" aria-hidden="true">
                ·
              </span>
            )}
            <span className={cls}>{item.label}</span>
          </Fragment>
        );
      })}
    </div>
  );
}

interface DockContent {
  title: string;
  stages: ReactNode;
  subpane?: ReactNode;
  tools?: ReactNode;
  tabs?: ReactNode;
  body: ReactNode;
  receipt?: ReactNode;
}

const TAB_LABELS: Record<Tab, string> = localized({
  overview: "概览",
  artifacts: "产物与审查",
  events: "事件日志",
});

function Tabs({ workbench, active }: { workbench: Workbench; active: Tab }) {
  const t = useT();
  return (
    <div
      className="tabs flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-border/60 px-4"
      role="tablist"
      aria-label={t("任务详情视图切换")}
    >
      {(Object.keys(TAB_LABELS) as Tab[]).map((tab) => (
        <button
          type="button"
          role="tab"
          className="tab px-0 text-xs tracking-normal normal-case"
          key={tab}
          data-tab={tab}
          aria-selected={active === tab ? "true" : "false"}
          onClick={() => workbench.setTab(tab)}
        >
          {TAB_LABELS[tab]}
        </button>
      ))}
    </div>
  );
}

function EventRows({ events }: { events: RunProjection["events"] }) {
  return (
    <div className="inspector-event-list">
      {events.map((event) => {
        const formatted = formatInspectorEvent(event, tr, NODE_LABELS);
        return (
          <details className="inspector-event-item" key={event.event_seq}>
            <summary className="inspector-event-summary" title={formatted.headline}>
              <span className="inspector-event-seq">{`#${formatted.seq}`}</span>
              <span className="inspector-event-dot" data-tone={formatted.tone} aria-hidden="true" />
              <span className="inspector-event-label">{formatted.headline}</span>
              <ChevronRight size={13} className="inspector-event-chevron" aria-hidden="true" />
            </summary>
            <pre className="inspector-event-json">{JSON.stringify(formatted.raw, null, 2)}</pre>
          </details>
        );
      })}
    </div>
  );
}

const TOOL_STATUS_LABELS: Record<string, string> = localized({
  ok: "成功",
  error: "出错",
  denied: "已拦截",
});

function activityPreview(state: WorkbenchState, task: DagNode): string {
  if (state.projection?.status !== "running" || task.status !== "running") return "";
  const previews = state.activity;
  if (!previews) return task.live_progress?.preview || "";
  const entry = previews[task.task_id];
  return entry?.attempt === task.attempt ? entry.preview : "";
}

function LiveProgressCard({ state, task }: { state: WorkbenchState; task: DagNode }) {
  const t = useT();
  const progress = task.live_progress;
  if (!progress?.driver_name && !progress?.last_event_at) return null;
  const current = progress.current_tool;
  const preview = activityPreview(state, task);
  return (
    <Card title={task.status === "running" ? t("实时执行") : t("最近执行")}>
      <KeyValues>
        {progress.driver_name ? (
          <Row label={t("驱动")} mono>
            {progress.driver_name}
          </Row>
        ) : null}
        {current ? (
          <Row label={t("当前工具")} mono>
            {`${current.tool} · ${current.target_hint}`}
          </Row>
        ) : null}
        {progress.recent_tools
          .slice()
          .reverse()
          .map((entry, index) => (
            <Row label={entry.tool} mono key={`${entry.step}-${index}`}>
              {`${TOOL_STATUS_LABELS[entry.status]} · ${entry.duration_ms} ms`}
            </Row>
          ))}
      </KeyValues>
      <p className="card-note" data-live-preview="" hidden={!preview}>
        {preview}
      </p>
    </Card>
  );
}

const RETRY_LABELS: Record<string, string> = localized({
  started: "调用超时，正在自动重试",
  recovered: "重试成功，调用已恢复",
  failed: "本次自动重试失败",
});

function TaskBody({ workbench, state, projection, task, waitingOn }: {
  workbench: Workbench; state: WorkbenchState; projection: RunProjection; task: DagNode; waitingOn?: string[];
}) {
  const t = useT();
  if (state.activeTab === "artifacts") {
    return <RecordedArtifactCards artifacts={task.artifacts || {}} manifest={task.manifest_md} />;
  }
  if (state.activeTab === "events") {
    const retries = (task.provider_retry_history || []).slice().reverse();
    const events = (projection.events || []).slice().reverse();
    return (
      <>
        {retries.length ? (
          <Card title={t("调用重试记录")}>
            <KeyValues>
              {retries.map((event) => (
                <Row label={`#${event.event_seq} · ${event.actor}`} key={event.event_seq}>
                  {RETRY_LABELS[event.phase]}
                </Row>
              ))}
            </KeyValues>
          </Card>
        ) : null}
        <div className="event-log scroller">
          {events.length ? <EventRows events={events} /> : <Notice level="info">{t("暂无事件")}</Notice>}
        </div>
      </>
    );
  }
  const checks = (task.acceptance_checks || [])
    .map((check) => `${check.passed ? "✓" : "✕"} ${check.id} · ${check.description}`)
    .join("\n");
  return (
    <>
      {task.provider_retry ? (
        <Notice level="warn">
          {tr("{message}。下一步：{nextStep}。", {
            message: retryMessage(),
            nextStep: retryNextStep(),
          })}
        </Notice>
      ) : null}
      {task.blocker ? (
        <Notice level="bad">
          {t("受影响任务：{tasks}。原因：{reason}", {
            tasks: task.blocker.affected_task_ids.join(t("、")),
            reason: task.blocker.detail,
          })}
        </Notice>
      ) : null}
      {(task.blocked_by || []).map((taskId) => {
        const blocker = projection.dag.nodes.find((node) => node.task_id === taskId)?.blocker;
        if (!blocker) return null;
        return (
          <Notice
            level="bad"
            key={taskId}
            action={
              <button
                type="button"
                className="btn"
                data-blocker-task-id={taskId}
                onClick={() => workbench.showBlockerTask(taskId)}
              >
                {t("查看 {taskId} 的处理操作", { taskId })}
              </button>
            }
          >
            {t("依赖任务 {taskId} 受阻：{detail}", { taskId, detail: blocker.detail })}
          </Notice>
        );
      })}
      <LiveProgressCard state={state} task={task} />
      <Card title={t("执行概览")}>
        <KeyValues>
          <Row label={t("任务目标")}>{task.objective}</Row>
          <Row label={t("执行者")} mono>
            {task.executor}
          </Row>
          <Row label={t("角色 / 类型")} mono>
            {`${task.role || "engineer"} / ${task.kind || "implement"}`}
          </Row>
          <Row label={t("交付物")}>{(task.deliverables || []).join(", ") || t("（未声明）")}</Row>
          <Row label={t("前置任务")} mono>
            {(task.depends_on || []).join(", ") || t("（无）")}
          </Row>
          {waitingOn?.length ? (
            <Row label={t("当前等待验收")} mono>{waitingOn.join(", ")}</Row>
          ) : null}
          <Row label={t("写入范围")} mono>
            {(task.write_scope || []).join(", ") || t("（只读）")}
          </Row>
          <Row label={t("诊断")} mono>
            {`${task.diagnostic_tool} → ${t(task.diagnostic_output)}`}
          </Row>
          <Row label={t("归因")}>{t(task.diagnostic_attribution)}</Row>
        </KeyValues>
      </Card>
      {task.accepted_risk_reason ? (
        <Notice level="warn">
          {t("未验证 · 人工接受：{reason}", { reason: task.accepted_risk_reason })}
        </Notice>
      ) : null}
      {task.review_deferred ? (
        <Notice level="info">
          {t("单任务命令门禁已通过，独立审查已延后至 Post-DAG 全局交付复核。")}
        </Notice>
      ) : null}
      {task.escape_hatch_findings && task.escape_hatch_findings.length ? (
        <Card
          title={t("0-Token 逃生舱预检拦截（累计 {count} 次）", {
            count: task.escape_hatch_rejections || task.escape_hatch_findings.length,
          })}
        >
          <pre className="code-block scroller">{task.escape_hatch_findings.join("\n")}</pre>
        </Card>
      ) : null}
      <Card title={t("验收检查")}>
        <pre className="code-block scroller">{checks || t("（暂无验收检查）")}</pre>
      </Card>
    </>
  );
}

function taskDock(workbench: Workbench, state: WorkbenchState, projection: RunProjection, task: DagNode): DockContent {
  const meta = statusMeta(taskDisplayStatus(task, projection), task.accepted_risk_reason);
  const dispatch = taskDispatchStates(projection).get(task.task_id);
  const tone = dispatch?.kind === "blocked" ? "bad"
    : dispatch?.kind === "paused" || dispatch?.kind === "budget" ? "warn" : meta.variant;
  const live = task.status === "running" || task.status === "verifying";
  const stream = task.subagent_stream || [];
  return {
    title: `${task.task_id} · ${task.title}`,
    stages: (
      <DockMetaRow
        status={{ variant: tone, label: dispatch ? tr(dispatch.label) : meta.label }}
        items={[
          { key: "attempt", label: tr("尝试 {attempt} / {max}", { attempt: task.attempt, max: task.max_cycles }) },
          { key: "review", label: tr("审查 {round} 轮", { round: task.review_cycle }) },
          ...(task.review_deferred
            ? [{ key: "deferred", label: tr("延后至 Post-DAG"), tone: "live" as const }]
            : []),
          ...(task.escape_hatch_rejections
            ? [{ key: "escape", label: tr("逃生舱拦截 ×{count}", { count: task.escape_hatch_rejections }), tone: "warn" as const }]
            : []),
          ...(task.executor ? [{ key: "executor", label: task.executor }] : []),
          { key: "role", label: tr("角色 {role}", { role: task.role || "engineer" }) },
          { key: "kind", label: tr("类型 {kind}", { kind: task.kind || "implement" }) },
        ]}
      />
    ),
    subpane: (
      <SubPane
        title={tr("{taskId} · 沙盒终端", { taskId: task.task_id })}
        tools={stream}
        tailLines={task.terminal_lines}
        live={live}
      />
    ),
    tools: stream.length ? (
      stream.map((entry, index) => <ToolRow tool={entry} key={index} />)
    ) : (
      <Notice level="info">{tr("该任务尚未执行工具调用")}</Notice>
    ),
    tabs: <Tabs workbench={workbench} active={state.activeTab} />,
    body: <>
      {state.view === "topology" && state.dockOpen && (
        <TaskRetryProgress key={projection.run_id} workbench={workbench} projection={projection} task={task} />
      )}
      <TaskBody workbench={workbench} state={state} projection={projection} task={task}
        waitingOn={dispatch?.kind === "waiting" ? dispatch.dependencies : undefined} />
    </>,
    receipt: <ReceiptBlock receipt={task.receipt} />,
  };
}

function workflowDock(workbench: Workbench, projection: RunProjection, name: string): DockContent {
  const workflow = projection.workflow;
  const graph = workflow.graph || { nodes: [], edges: [] };
  const node = (graph.nodes || []).find((item) => item.name === name);
  const status = (workflow.node_statuses || {})[name] || "pending";
  const meta = statusMeta(status);
  const outgoing = (graph.edges || []).filter((edge) => edge.source === name);
  const incoming = (graph.edges || []).filter((edge) => edge.target === name);
  const events = (projection.events || [])
    .filter(
      (event) =>
        (event.payload && event.payload.node === name) ||
        event.stage === name ||
        (name === "intake" && event.event_type === "intake.triaged") ||
        (name === workflow.failed_node && event.event_type === "graph.failed"),
    )
    .slice(-16)
    .reverse();
  const summary = summarizeWorkflowNode(projection, name, events, tr, NODE_LABELS);
  const openArtifact = () => {
    if (!summary.artifactAction) return;
    workbench.setView(summary.artifactAction.view);
    const targetId = summary.artifactAction.targetId;
    if (targetId) {
      window.setTimeout(() => {
        document.getElementById(targetId)?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 60);
    }
  };
  return {
    title: `${NODE_LABELS[name] || name} · ${name}`,
    stages: (
      <DockMetaRow
        status={{ variant: meta.variant, label: meta.label }}
        items={summary.metaChips.map((chip) => ({ key: chip, label: chip }))}
      />
    ),
    body: (
      <>
        {workflow.failed_node === name && workflow.last_error ? (
          <Notice level="bad">{localizeError(workflow.last_error)}</Notice>
        ) : null}

        <section
          className="inspector-summary-card rounded-none border-0 border-b border-border/60 bg-transparent px-0 py-2.5"
          data-inspector-summary="true"
        >
          <p className="inspector-summary-text">{summary.headline}</p>
          {summary.artifactAction ? (
            <div className="inspector-summary-actions">
              <button
                type="button"
                className="btn btn-quiet inspector-artifact-btn px-0 text-foreground hover:bg-transparent hover:underline"
                onClick={openArtifact}
              >
                <span>{summary.artifactAction.label}</span>
                <ArrowUpRight size={14} aria-hidden="true" />
              </button>
            </div>
          ) : null}
        </section>

        <Card title={tr("节点动态")}>
          <div className="event-log scroller">
            {events.length ? <EventRows events={events} /> : <p className="view-note">{tr("该节点暂无动态")}</p>}
          </div>
        </Card>

        <details
          className="inspector-debug-details rounded-none border-0 border-t border-border/60 bg-transparent pt-2"
          data-inspector-debug="true"
        >
          <summary className="px-0 text-xs text-muted-foreground hover:text-foreground">
            {tr("底层图定义与原始事件")}
          </summary>
          <div className="inspector-debug-body px-0">
            <KeyValues>
              <Row label={tr("节点类型")} mono>
                {node?.kind || "node"}
              </Row>
              <Row label={tr("路由模式")}>
                <span className={node?.routed ? "text-warning-foreground" : "text-foreground"}>
                  {node?.routed ? tr("路由分叉") : tr("直连节点")}
                </span>
              </Row>
              <Row label={tr("最大访问")} mono>
                {String(node?.max_visits || 1)}
              </Row>
              {node?.on_error ? (
                <Row label={tr("失败路由")} mono>
                  <span className="text-error-foreground">{node.on_error}</span>
                </Row>
              ) : null}
              <Row label={tr("节点状态")} mono>
                {status}
              </Row>
              <Row label={tr("入边")} mono>
                {incoming.map((edge) => edge.source).join(", ") || tr("（起始节点）")}
              </Row>
              <Row label={tr("出边")} mono>
                {outgoing.map((edge) => `${edge.target}${edge.conditional ? tr("（条件）") : ""}`).join(", ") || tr("（终点）")}
              </Row>
            </KeyValues>
          </div>
        </details>
      </>
    ),
  };
}

function deliveryDock(projection: RunProjection, review: DeliveryAcceptance, row: DeliveryCriterion): DockContent {
  const evidence = row.evidence!;
  const logUrl = deliveryLogUrl(projection.run_id, evidence.event_seq, evidence.check_position);
  const [label, variant] = DELIVERY_STATUS[row.status] || DELIVERY_STATUS.unverified;
  return {
    title: tr("{id} · 条件 {index}", { id: row.requirement_id, index: row.criterion_index }),
    stages: <DockStatusInline variant={variant}>{label}</DockStatusInline>,
    body: (
      <>
        <Card title={tr("证据引用")}>
          <KeyValues>
            <Row label={tr("验收条件")}>{row.text}</Row>
            <Row label={`GoalSpec v${review.spec_version}`} mono>
              {review.spec_hash}
            </Row>
            <Row label={tr("交付版本")} mono>
              {evidence.delivery_version}
            </Row>
            <Row label={tr("执行记录")}>{tr("#{seq} · 退出码 {code}", { seq: evidence.event_seq, code: evidence.exit_code })}</Row>
          </KeyValues>
        </Card>
        <Card title={tr("执行日志")}>
          <pre className="code-block scroller">{evidence.log}</pre>{" "}
          <a className="btn btn-quiet" href={logUrl} target="_blank" rel="noopener">
            {tr("打开完整日志")}
          </a>
        </Card>
      </>
    ),
  };
}

function productDock(projection: RunProjection): DockContent {
  const postDag = projection.post_dag ?? null;
  const [postDagLabel, postDagVariant] = postDag
    ? POST_DAG_STATUS[postDag.status] || POST_DAG_STATUS.idle
    : POST_DAG_STATUS.idle;
  const verdict = postDag?.latest_argus_verdict ?? null;
  return {
    title: tr("Post-DAG 交付级复核"),
    stages: postDag ? (
      <DockMetaRow
        status={{ variant: postDagVariant, label: postDagLabel }}
        items={[{ key: "rounds", label: tr("{count} 轮记录", { count: postDag.total_rounds }) }]}
      />
    ) : null,
    body: (
      <>
        {verdict ? (
          <Card title={tr("Argus 全局交付复核")}>
            <KeyValues>
              <Row label={tr("结论")}>
                <DockStatusInline variant={verdict.passed ? "ok" : "bad"}>
                  {verdict.passed ? tr("✓ 通过") : tr("✕ 未通过")}
                </DockStatusInline>
              </Row>
              <Row label={tr("摘要")}>{verdict.summary || tr("（无摘要）")}</Row>
            </KeyValues>
            {verdict.findings && verdict.findings.length ? (
              <pre className="code-block scroller">
                {verdict.findings
                  .map(
                    (f) =>
                      `[${f.severity}] ${f.file_path || ""}${f.line ? `:${f.line}` : ""}: ${f.message}${f.repro_command ? `\n  repro: ${f.repro_command}` : ""}`,
                  )
                  .join("\n\n")}
              </pre>
            ) : null}
          </Card>
        ) : null}
        {postDag && postDag.rounds && postDag.rounds.length ? (
          <Card title={tr("Post-DAG 轮次历史")}>
            <KeyValues>
              {postDag.rounds.map((round) => {
                const [label, variant] =
                  POST_DAG_OUTCOME[round.outcome] || POST_DAG_OUTCOME.completed;
                return (
                  <Row
                    label={`#${round.sequence} · ${POST_DAG_PHASE[round.phase] || round.phase}`}
                    key={`${round.sequence}-${round.event_seq}`}
                  >
                    <span className="inline-flex flex-wrap items-center gap-1.5">
                      <DockStatusInline variant={variant}>{label}</DockStatusInline>
                      <span className="text-muted-foreground">{round.summary}</span>
                    </span>
                  </Row>
                );
              })}
            </KeyValues>
          </Card>
        ) : null}
      </>
    ),
  };
}

function dockContent(workbench: Workbench, state: WorkbenchState): DockContent {
  const projection = state.projection;
  if (!projection) {
    return {
      title: tr("节点执行详情"),
      stages: null,
      tabs: <Tabs workbench={workbench} active={state.activeTab} />,
      body: null,
    };
  }
  if (
    state.productInspectionRunId === projection.run_id &&
    projection.post_dag
  ) {
    return productDock(projection);
  }
  const review = projection.delivery_acceptance;
  const selection = state.deliveryEvidence;
  const row = selection && review ? review.criteria[selection.index] : undefined;
  if (selection && review && row?.evidence) return deliveryDock(projection, review, row);
  if (state.workflowNode) return workflowDock(workbench, projection, state.workflowNode);
  const task = workbench.currentTask();
  if (task) return taskDock(workbench, state, projection, task);
  const workflow = projection.workflow;
  const focusNode = workflow.failed_node || workflow.current_node || workflow.graph?.nodes?.[0]?.name;
  if (focusNode) return workflowDock(workbench, projection, focusNode);
  return {
    title: tr("节点执行详情"),
    stages: null,
    body: <p className="view-note">{tr("点击工作流或任务节点以查看事件与产物")}</p>,
  };
}

export function InspectorDock({ workbench, state }: { workbench: Workbench; state: WorkbenchState }) {
  const t = useT();
  const content = dockContent(workbench, state);
  return (
    <aside
      id="dock"
      className="scroller border-l border-border/60 bg-background text-foreground"
      aria-label={t("任务检查器")}
      inert={!state.dockOpen}
    >
      <header className="dock-head border-b border-border/60 bg-transparent px-4 py-3">
        <div className="min-w-0">
          <span className="dock-kicker text-muted-foreground">{t("检查器")}</span>
          <h2 className="dock-title truncate text-sm font-medium text-foreground" id="dock-title" tabIndex={-1}>
            {content.title}
          </h2>
        </div>
        <button
          type="button"
          className="btn btn-quiet inline-flex size-7 items-center justify-center rounded-md border-0 p-0 text-muted-foreground hover:bg-secondary/60 hover:text-foreground"
          id="btn-dock-close"
          aria-label={t("收起检查器")}
          onClick={() => workbench.closeDock()}
        >
          <PanelRightClose className="size-3.5" aria-hidden="true" />
        </button>
      </header>
      <div className="dock-stages border-b border-border/60 px-4 py-2.5" id="dock-stages">
        {content.stages}
      </div>
      <div id="dock-subpane">{content.subpane}</div>
      <div className="tool-list" id="dock-tools">
        {content.tools}
      </div>
      <div id="dock-tabs">{content.tabs}</div>
      <div className="dock-body px-4 py-3 [&_.card]:rounded-none [&_.card]:border-0 [&_.card]:border-b [&_.card]:border-border/60 [&_.card]:bg-transparent [&_.card]:px-0 [&_.card]:py-3 [&_.card:last-child]:border-b-0" id="dock-body">
        {content.body}
      </div>
      <div id="dock-receipt">{content.receipt}</div>
    </aside>
  );
}

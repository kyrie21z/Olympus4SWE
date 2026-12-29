import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, Check, Circle, Play, X } from "lucide-react";

import type {
  DynamicExecutionGraph as DynamicExecutionGraphData,
  DynamicGraphActionItem,
  DynamicGraphNode,
} from "../api/types";
import { useI18n } from "../i18n";
import { formatDurationMs } from "../lib/labels";
import { formatDualLayerPlanProgress } from "../lib/verificationTrustFlow";
import "../styles/dynamic-graph.css";

type Tone = "ok" | "live" | "warn" | "bad" | "muted" | "planned" | "fence";

function isGhostNode(node: DynamicGraphNode): boolean {
  return (
    Boolean(node.is_planned) ||
    node.node_state === "planned" ||
    node.node_state === "fence_pending"
  );
}

function nodeTone(node: DynamicGraphNode): Tone {
  if (node.node_state === "fence_pending") {
    return "fence";
  }
  if (isGhostNode(node)) {
    return "planned";
  }
  if (node.verdict === "pass" || node.status === "passed" || node.status === "completed") {
    return "ok";
  }
  if (node.verdict === "stop_loss" || node.verdict === "fail" || node.status === "failed") {
    return "bad";
  }
  if (
    node.verdict === "partial" ||
    node.verdict === "unverified_only" ||
    node.status === "warning" ||
    node.status === "paused" ||
    node.status === "cancelled"
  ) {
    return "warn";
  }
  if (node.status === "running") {
    return "live";
  }
  return "muted";
}

function actionTone(status: DynamicGraphActionItem["status"]): Tone {
  switch (status) {
    case "ok":
      return "ok";
    case "running":
      return "live";
    case "warn":
      return "warn";
    case "error":
      return "bad";
    default:
      return "muted";
  }
}

function ActionStatusIcon({ status }: { status: DynamicGraphActionItem["status"] }) {
  switch (status) {
    case "ok":
      return <Check className="size-3 shrink-0" aria-hidden="true" />;
    case "running":
      return <Play className="size-3 shrink-0" aria-hidden="true" />;
    case "warn":
      return <AlertTriangle className="size-3 shrink-0" aria-hidden="true" />;
    case "error":
      return <X className="size-3 shrink-0" aria-hidden="true" />;
    default:
      return <Circle className="size-2 shrink-0 fill-current" aria-hidden="true" />;
  }
}

function statusBadgeLabel(node: DynamicGraphNode, t: (k: string) => string): string {
  if (node.node_state === "fence_pending") return t("必过护栏");
  if (isGhostNode(node)) return t("计划步骤");
  if (node.verdict === "pass") return "PASS";
  if (node.verdict === "stop_loss") return t("2 轮止损");
  if (node.verdict === "fail") return "FAIL";
  if (node.verdict === "partial") return t("部分通过");
  if (node.verdict === "unverified_only") return t("未核实");
  switch (node.status) {
    case "running":
      return t("运行中");
    case "passed":
      return "PASS";
    case "completed":
      return t("已完成");
    case "failed":
      return t("失败");
    case "warning":
      return t("警告");
    case "paused":
      return t("待裁决/暂停");
    case "cancelled":
      return t("已取消");
    default:
      return t("等待中");
  }
}

function verdictPillMeta(
  verdict: DynamicExecutionGraphData["latest_verdict"],
  stopLoss: boolean,
  t: (k: string) => string,
): { label: string; tone: Tone } | null {
  if (stopLoss || verdict === "stop_loss") {
    return { label: t("已触发 2 轮止损升级 Zeus"), tone: "bad" };
  }
  if (verdict === "pass") {
    return { label: t("Argus 验货通过 · PASS"), tone: "ok" };
  }
  if (verdict === "fail") {
    return { label: t("Argus 验货红牌 · FAIL"), tone: "bad" };
  }
  if (verdict === "partial") {
    return { label: t("Argus 部分通过 · PARTIAL"), tone: "warn" };
  }
  if (verdict === "unverified_only") {
    return { label: t("Argus 存在未核实项"), tone: "warn" };
  }
  return null;
}

function defaultSelectedNodeId(nodes: readonly DynamicGraphNode[]): string {
  const actuals = nodes.filter((n) => !isGhostNode(n));
  const runningArgus = [...actuals].reverse().find((n) => n.kind === "argus" && n.status === "running");
  if (runningArgus) return runningArgus.node_id;
  const runningWorker = [...actuals].reverse().find((n) => n.kind === "worker" && n.status === "running");
  if (runningWorker) return runningWorker.node_id;
  const runningAny = [...actuals].reverse().find((n) => n.status === "running");
  if (runningAny) return runningAny.node_id;
  const argus = [...actuals].reverse().find((n) => n.kind === "argus");
  if (argus) return argus.node_id;
  const worker = [...actuals].reverse().find((n) => n.kind === "worker");
  if (worker) return worker.node_id;
  return actuals.find((n) => n.kind === "hermes")?.node_id ?? nodes[0]?.node_id ?? "";
}

function latestActionPreview(node: DynamicGraphNode): string | null {
  const actions = node.actions ?? [];
  if (actions.length === 0) return null;
  const last = actions[actions.length - 1];
  const tool = (last.tool_name ?? "").trim();
  const label = (last.label ?? "").trim();
  const detail = (last.detail ?? "").trim();
  const parts: string[] = [];
  if (tool && !label.includes(tool)) parts.push(tool);
  if (label) parts.push(label);
  else if (detail) parts.push(detail);
  const text = parts.join(" · ").trim();
  return text ? (text.length > 76 ? `${text.slice(0, 75)}…` : text) : null;
}

function prioritizeLaneNodes(nodes: readonly DynamicGraphNode[]): DynamicGraphNode[] {
  const running = nodes.filter((n) => n.status === "running").reverse();
  const rest = nodes.filter((n) => n.status !== "running").reverse();
  return [...running, ...rest];
}

export interface DynamicExecutionGraphProps {
  graph: DynamicExecutionGraphData;
  onJumpEvent?: (seq: number) => void;
}

export function DynamicExecutionGraph({ graph, onJumpEvent }: DynamicExecutionGraphProps) {
  const { locale, t } = useI18n();
  const nodes = graph.nodes ?? [];
  const [selectedNodeId, setSelectedNodeId] = useState<string>(() => defaultSelectedNodeId(nodes));
  const [userPinned, setUserPinned] = useState(false);

  useEffect(() => {
    const autoTarget = defaultSelectedNodeId(nodes);
    if (!nodes.some((n) => n.node_id === selectedNodeId)) {
      setSelectedNodeId(autoTarget);
      setUserPinned(false);
    } else if (!userPinned && autoTarget && autoTarget !== selectedNodeId) {
      setSelectedNodeId(autoTarget);
    }
  }, [nodes, selectedNodeId, userPinned]);

  const zeusNodes = useMemo(() => nodes.filter((n) => n.kind === "zeus"), [nodes]);
  const hermesNodes = useMemo(() => nodes.filter((n) => n.kind === "hermes"), [nodes]);
  const actualWorkerNodes = useMemo(
    () => prioritizeLaneNodes(nodes.filter((n) => n.kind === "worker" && !isGhostNode(n))),
    [nodes],
  );
  const plannedWorkerNodes = useMemo(
    () => nodes.filter((n) => n.kind === "worker" && isGhostNode(n)),
    [nodes],
  );
  const actualArgusNodes = useMemo(
    () => prioritizeLaneNodes(nodes.filter((n) => n.kind === "argus" && !isGhostNode(n))),
    [nodes],
  );
  const fenceTailNodes = useMemo(
    () => nodes.filter((n) => (n.kind === "argus" || n.kind === "delivery") && isGhostNode(n)),
    [nodes],
  );
  const nodeLabelByStepOrId = useMemo(() => {
    const map = new Map<string, string>();
    for (const n of nodes) {
      map.set(n.node_id, n.title);
      if (n.plan_step_id) {
        map.set(n.plan_step_id, n.title);
      }
    }
    return map;
  }, [nodes]);
  const selected = nodes.find((n) => n.node_id === selectedNodeId) ?? nodes[0] ?? null;

  const hasDualWorkerColumns =
    actualWorkerNodes.length > 0 && plannedWorkerNodes.length > 0;
  const formatNum = (n: number) => n.toLocaleString(locale);
  const verdictPill = verdictPillMeta(graph.latest_verdict, Boolean(graph.stop_loss_triggered), t);
  const planProgress = graph.plan_progress ?? null;
  const planProgressLabel = formatDualLayerPlanProgress(planProgress, t);
  const bg = graph.benchmark_guard ?? null;
  const breakdown = graph.role_breakdown ?? [];
  const maxRoleTokens = breakdown.reduce((m, b) => Math.max(m, b.total_tokens ?? 0), 0);

  const resolveDepLabel = (depKey: string) => nodeLabelByStepOrId.get(depKey) ?? depKey;

  const renderNodeCard = (node: DynamicGraphNode) => {
    const tone = nodeTone(node);
    const ghost = isGhostNode(node);
    const nodeState = node.node_state ?? (ghost ? "planned" : "actual");
    const isSelected = selected?.node_id === node.node_id;
    const isEscalatedArgus = node.kind === "argus" && node.verdict === "stop_loss";
    const livePreview = ghost ? null : latestActionPreview(node);
    const depNames = (node.plan_depends_on ?? []).map(resolveDepLabel);
    return (
      <button
        key={node.node_id}
        type="button"
        className="dg-node"
        data-node-id={node.node_id}
        data-node-kind={node.kind}
        data-node-state={nodeState}
        data-planned={ghost ? "true" : "false"}
        data-plan-step-id={node.plan_step_id ?? undefined}
        data-tone={tone}
        data-selected={isSelected ? "true" : "false"}
        aria-pressed={isSelected}
        onClick={() => {
          setSelectedNodeId(node.node_id);
          setUserPinned(true);
        }}
      >
        <div className="dg-node-top">
          <span className="dg-node-god">
            <span className="dg-dot" data-tone={tone} aria-hidden="true" />
            <span>
              {node.god}
              {node.kind === "worker" && !ghost ? ` · ${node.role}` : ""}
              {ghost && node.subtitle ? ` · ${node.subtitle.split("·").pop()?.trim() ?? ""}` : ""}
            </span>
          </span>
          <span
            className="dg-node-badge"
            data-tone={tone}
            data-prominent={
              node.kind === "argus" ||
              tone === "live" ||
              tone === "warn" ||
              tone === "bad" ||
              tone === "fence"
                ? "true"
                : "false"
            }
          >
            {statusBadgeLabel(node, t)}
          </span>
        </div>
        <div className="dg-node-title">{node.title}</div>
        {!ghost ? (
          <div className="dg-node-metrics">
            {node.plan_step_id ? (
              <span className="dg-materialized-chip" data-testid="dg-materialized-step-chip">
                {t("兑现 {id}", { id: node.plan_step_id })}
              </span>
            ) : null}
            {node.round_index != null ? (
              <span>
                R{node.round_index}
                {node.max_rounds ? `/${node.max_rounds}` : ""}
              </span>
            ) : null}
            {node.step_count && node.step_count > 0 ? (
              <span>{t("{count} 步", { count: node.step_count })}</span>
            ) : null}
            {node.duration_ms != null && node.duration_ms > 0 ? (
              <span>{formatDurationMs(node.duration_ms)}</span>
            ) : null}
            {(node.total_tokens ?? 0) > 0 ? <span>{formatNum(node.total_tokens ?? 0)} tok</span> : null}
            {(node.changed_files_count ?? 0) > 0 ? (
              <span>{t("{count} 文件", { count: node.changed_files_count ?? 0 })}</span>
            ) : null}
            {node.kind === "argus" && ((node.blocking_count ?? 0) > 0 || (node.advisory_count ?? 0) > 0) ? (
              <span>
                {(node.blocking_count ?? 0) > 0 ? `${t("红牌")} ${node.blocking_count}` : ""}
                {(node.blocking_count ?? 0) > 0 && (node.advisory_count ?? 0) > 0 ? " · " : ""}
                {(node.advisory_count ?? 0) > 0 ? `${t("黄牌")} ${node.advisory_count}` : ""}
              </span>
            ) : null}
          </div>
        ) : (
          <div className="dg-node-ghost-meta">
            {depNames.length > 0 ? (
              <span className="dg-node-dep-hint" title={depNames.join("、")}>
                {t("前置：{deps}", { deps: depNames.join("、") })}
              </span>
            ) : node.trigger_condition ? (
              <span className="dg-node-dep-hint" title={node.trigger_condition}>
                {node.trigger_condition}
              </span>
            ) : null}
          </div>
        )}
        {livePreview ? (
          <div className="dg-node-live-action" data-testid="dg-node-live-action" title={livePreview}>
            <span aria-hidden="true">{node.status === "running" ? "▶" : "•"}</span>
            <span>{livePreview}</span>
          </div>
        ) : null}
        {isEscalatedArgus ? (
          <span className="dg-escalate-tag" data-testid="dg-stop-loss-escalate-tag">
            ↩ {t("自动升级回 Zeus 裁决")}
          </span>
        ) : null}
      </button>
    );
  };

  return (
    <section
      className="dg-shell"
      data-testid="dynamic-execution-graph"
      aria-label={t("动态事件执行图")}
    >
      <header className="dg-header">
        <div className="dg-header-title">
          <span className="dg-kicker">{t("动态事件执行图")}</span>
          <span className="dg-sub">
            {t("实线 MCP 事实 · 虚线动态计划与尾端必过护栏")}
          </span>
        </div>
        <div className="dg-header-pills">
          {planProgressLabel ? (
            <span
              className="dg-metric-item"
              data-testid="dg-plan-progress-pill"
              data-tone={
                (planProgress?.running_facts ?? 0) > 0
                  ? "live"
                  : (planProgress?.planned_remaining ?? 0) === 0 &&
                      (planProgress?.completed_facts ?? 0) > 0
                    ? "ok"
                    : "muted"
              }
            >
              {planProgressLabel}
            </span>
          ) : null}
          <span className="dg-metric-item">
            {t("工具调用 {count}", { count: graph.total_tool_calls ?? 0 })}
          </span>
          <span className="dg-metric-item">
            {t("总 Token {count}", { count: formatNum(graph.total_tokens ?? 0) })}
          </span>
          {verdictPill ? (
            <span className="dg-pill" data-tone={verdictPill.tone} data-testid="dg-verdict-pill">
              {verdictPill.label}
            </span>
          ) : null}
        </div>
      </header>

      {bg ? (
        <div className="dg-benchmark-strip" data-testid="dg-benchmark-guard">
          <span className="dg-pill" data-tone={bg.latest_decision === "keep" ? "ok" : bg.latest_decision === "revert" ? "warn" : "live"}>
            benchmark_guard · {bg.latest_decision || "frozen"}
          </span>
          {bg.baseline != null ? (
            <span className="dg-bench-metric">
              {t("基线")} <strong>{bg.baseline}</strong>
              {bg.best != null ? (
                <>
                  {" → "}
                  {t("最佳")} <strong>{bg.best}</strong>
                </>
              ) : null}
              {bg.delta_pct != null ? ` (${bg.delta_pct > 0 ? "+" : ""}${bg.delta_pct.toFixed(2)}%)` : ""}
            </span>
          ) : null}
          <span className="dg-bench-metric">
            {t("轮次")} {bg.rounds ?? 0} · keep {bg.kept_count ?? 0} / revert {bg.reverted_count ?? 0}
          </span>
          {bg.latest_hypothesis ? (
            <span className="dg-bench-hyp" title={bg.latest_hypothesis}>
              {bg.latest_hypothesis}
            </span>
          ) : null}
        </div>
      ) : null}

      <div
        className="dg-flow"
        data-dual-worker={hasDualWorkerColumns ? "true" : "false"}
        role="group"
        aria-label={t("动态角色拓扑流")}
      >
        <div className="dg-lane" data-lane="zeus">
          <div className="dg-lane-head">
            <span>Zeus · {t("派单/裁决")}</span>
            <span className="dg-lane-count">{zeusNodes.length}</span>
          </div>
          <div className="dg-lane-nodes">{zeusNodes.map(renderNodeCard)}</div>
        </div>

        <div className="dg-connector" aria-hidden="true">
          <span className="dg-connector-arrow">→</span>
          <span className="dg-connector-label">{t("派单")}</span>
        </div>

        <div className="dg-lane" data-lane="hermes">
          <div className="dg-lane-head">
            <span>Hermes · {t("总管编排")}</span>
            <span className="dg-lane-count">{hermesNodes.length}</span>
          </div>
          <div className="dg-lane-nodes">{hermesNodes.map(renderNodeCard)}</div>
        </div>

        <div
          className="dg-connector"
          data-planned={actualWorkerNodes.length === 0 && plannedWorkerNodes.length > 0 ? "true" : "false"}
          aria-hidden="true"
        >
          <span className="dg-connector-arrow">→</span>
          <span className="dg-connector-label">
            {actualWorkerNodes.length === 0 && plannedWorkerNodes.length > 0
              ? t("计划路线")
              : t("拆解派工")}
          </span>
        </div>

        <div className="dg-lane" data-lane="worker">
          <div className="dg-lane-head">
            <span>Hephaestus · {t("执行与计划")}</span>
            <span className="dg-lane-count">
              {actualWorkerNodes.length}
              {plannedWorkerNodes.length > 0 ? ` +${plannedWorkerNodes.length}` : ""}
            </span>
          </div>
          {hasDualWorkerColumns ? (
            <div className="dg-worker-split" data-testid="dg-worker-dual-split">
              <div className="dg-lane-nodes">{actualWorkerNodes.map(renderNodeCard)}</div>
              <div className="dg-split-connector" aria-hidden="true">
                <span className="dg-split-arrow">⇢</span>
                <span className="dg-split-label">{t("计划")}</span>
              </div>
              <div className="dg-lane-nodes">
                {plannedWorkerNodes.map((pNode, idx) => (
                  <div key={pNode.node_id} className="dg-planned-stack-item">
                    {idx > 0 ? (
                      <div className="dg-inline-edge-step" aria-hidden="true">
                        <span className="dg-inline-edge-arrow">⇣</span>
                        <span>
                          {(pNode.plan_depends_on ?? []).length > 0 ? t("计划依赖") : t("顺序计划")}
                        </span>
                      </div>
                    ) : null}
                    {renderNodeCard(pNode)}
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div className="dg-lane-nodes">
              {actualWorkerNodes.map(renderNodeCard)}
              {plannedWorkerNodes.length > 0 ? (
                plannedWorkerNodes.map((pNode, idx) => (
                  <div key={pNode.node_id} className="dg-planned-stack-item">
                    {idx > 0 ? (
                      <div className="dg-inline-edge-step" aria-hidden="true">
                        <span className="dg-inline-edge-arrow">⇣</span>
                        <span>
                          {(pNode.plan_depends_on ?? []).length > 0 ? t("计划依赖") : t("顺序计划")}
                        </span>
                      </div>
                    ) : null}
                    {renderNodeCard(pNode)}
                  </div>
                ))
              ) : actualWorkerNodes.length === 0 ? (
                <div className="dg-empty-slot">{t("等待 Hermes 派发编码工兵…")}</div>
              ) : null}
            </div>
          )}
        </div>

        <div
          className="dg-connector"
          data-planned={actualArgusNodes.length === 0 && fenceTailNodes.length > 0 ? "true" : "false"}
          aria-hidden="true"
        >
          <span className="dg-connector-arrow">→</span>
          <span className="dg-connector-label">
            {actualArgusNodes.length === 0 && fenceTailNodes.length > 0
              ? t("必过护栏")
              : t("独立验货")}
          </span>
        </div>

        <div className="dg-lane" data-lane="argus">
          <div className="dg-lane-head">
            <span>Argus · {t("验货与交付护栏")}</span>
            <span className="dg-lane-count">
              {actualArgusNodes.length}
              {fenceTailNodes.length > 0 ? ` +${fenceTailNodes.length}` : ""}
            </span>
          </div>
          <div className="dg-lane-nodes">
            {actualArgusNodes.map(renderNodeCard)}
            {fenceTailNodes.length > 0 ? (
              <>
                {actualArgusNodes.length > 0 ? (
                  <div className="dg-inline-edge" data-testid="dg-fence-divider" aria-hidden="true">
                    <span className="dg-inline-edge-line" />
                    <span className="dg-inline-edge-label">{t("尾端交付护栏")}</span>
                    <span className="dg-inline-edge-line" />
                  </div>
                ) : null}
                {fenceTailNodes.map((fNode, idx) => (
                  <div key={fNode.node_id} className="dg-planned-stack-item">
                    {idx > 0 ? (
                      <div className="dg-inline-edge-step" aria-hidden="true">
                        <span className="dg-inline-edge-arrow">⇣</span>
                        <span>{t("验货通过后交付")}</span>
                      </div>
                    ) : null}
                    {renderNodeCard(fNode)}
                  </div>
                ))}
              </>
            ) : actualArgusNodes.length === 0 ? (
              <div className="dg-empty-slot">{t("尚未进入独立验货轮次")}</div>
            ) : null}
          </div>
        </div>
      </div>

      {selected ? (
        <div
          className="dg-inspector"
          data-testid="dynamic-node-inspector"
          data-selected-node-id={selected.node_id}
        >
          <div className="dg-inspector-head">
            <div className="dg-inspector-title">
              <h4>
                {selected.title.startsWith(selected.god)
                  ? selected.title
                  : `${selected.god} · ${selected.title}`}
              </h4>
              <span className="dg-inspector-sub">
                {selected.subtitle || selected.role}
                {selected.model ? ` · ${selected.model}` : ""}
                {selected.driver_name ? ` (${selected.driver_name})` : ""}
              </span>
            </div>
            <div className="dg-inspector-stats">
              <span className="dg-pill" data-tone={nodeTone(selected)}>
                {statusBadgeLabel(selected, t)}
              </span>
              {selected.plan_step_id && !isGhostNode(selected) ? (
                <span className="dg-metric-item" data-tone="ok">
                  {t("计划原地兑现 · {id}", { id: selected.plan_step_id })}
                </span>
              ) : null}
              {!isGhostNode(selected) ? (
                <>
                  {selected.duration_ms != null && selected.duration_ms > 0 ? (
                    <span className="dg-metric-item">
                      {t("耗时")} {formatDurationMs(selected.duration_ms)}
                    </span>
                  ) : null}
                  <span className="dg-metric-item">
                    Token {formatNum(selected.total_tokens ?? 0)}
                    {(selected.input_tokens ?? 0) > 0 || (selected.output_tokens ?? 0) > 0
                      ? ` (${formatNum(selected.input_tokens ?? 0)} in / ${formatNum(selected.output_tokens ?? 0)} out)`
                      : ""}
                  </span>
                  {(selected.step_count ?? 0) > 0 ? (
                    <span className="dg-metric-item">
                      {t("步数")} {selected.step_count}
                    </span>
                  ) : null}
                </>
              ) : null}
            </div>
          </div>

          {selected.summary ? (
            <p className="dg-inspector-summary" data-testid="dynamic-node-summary">
              {selected.summary}
            </p>
          ) : null}

          {isGhostNode(selected) ? (
            <dl className="dg-plan-meta" data-testid="dynamic-node-plan-meta">
              <div className="dg-plan-meta-row">
                <dt>{t("节点形态")}</dt>
                <dd>
                  {selected.node_state === "fence_pending"
                    ? t("确定性尾端物理护栏（不可跳过，完成后自动收敛）")
                    : t("Hermes 声明式软计划步骤（不阻断派工，可中途动态改写）")}
                </dd>
              </div>
              <div className="dg-plan-meta-row">
                <dt>{t("前置依赖")}</dt>
                <dd>
                  {(selected.plan_depends_on ?? []).length > 0
                    ? (selected.plan_depends_on ?? []).map(resolveDepLabel).join(" → ")
                    : t("无显式前置依赖，随主路线顺序触发")}
                </dd>
              </div>
              {selected.trigger_condition ? (
                <div className="dg-plan-meta-row">
                  <dt>{t("触发条件")}</dt>
                  <dd>{selected.trigger_condition}</dd>
                </div>
              ) : null}
            </dl>
          ) : (
            <>
              <div className="dg-actions-head">
                {t("节点工具动作流 ({count})", { count: (selected.actions ?? []).length })}
              </div>
              {(selected.actions ?? []).length > 0 ? (
                <ol className="dg-actions-list" data-testid="dynamic-node-actions">
                  {(selected.actions ?? []).map((act, idx) => {
                    const aTone = actionTone(act.status);
                    return (
                      <li key={`${act.event_seq}-${idx}`} className="dg-action-row">
                        <span className="dg-action-mark" data-tone={aTone} aria-hidden="true">
                          <ActionStatusIcon status={act.status} />
                        </span>
                        {act.tool_name ? <code className="dg-action-tool">{act.tool_name}</code> : null}
                        <span className="dg-action-label">{act.label}</span>
                        {act.detail ? <span className="dg-action-detail">{act.detail}</span> : null}
                        {act.duration_ms != null && act.duration_ms > 0 ? (
                          <span className="dg-role-meta">{formatDurationMs(act.duration_ms)}</span>
                        ) : null}
                        {act.event_seq > 0 && onJumpEvent ? (
                          <button
                            type="button"
                            className="dg-action-seq"
                            onClick={() => onJumpEvent(act.event_seq)}
                          >
                            #{act.event_seq} ↗
                          </button>
                        ) : act.event_seq > 0 ? (
                          <span className="dg-role-meta">#{act.event_seq}</span>
                        ) : null}
                      </li>
                    );
                  })}
                </ol>
              ) : (
                <p className="dg-sub">{t("该节点暂无已落盘的工具动作记录。")}</p>
              )}
            </>
          )}
        </div>
      ) : null}

      {breakdown.length > 0 ? (
        <div className="dg-breakdown" data-testid="dynamic-role-breakdown">
          <div className="dg-actions-head">{t("按真实角色聚合 Token 与耗时")}</div>
          <div className="dg-breakdown-grid">
            {breakdown.map((row) => {
              const rowTokens = row.total_tokens ?? 0;
              const rowDur = row.duration_ms ?? 0;
              const pct = maxRoleTokens > 0 ? Math.max(4, (rowTokens / maxRoleTokens) * 100) : 0;
              return (
                <div key={row.role_id} className="dg-role-cell" data-role-id={row.role_id}>
                  <div className="dg-role-top">
                    <span className="dg-role-name">{t(row.label)}</span>
                    <span className="dg-role-tokens">{formatNum(rowTokens)} tok</span>
                  </div>
                  <div className="dg-role-bar" aria-hidden="true">
                    <span className="dg-role-bar-fill" style={{ width: `${pct}%` }} />
                  </div>
                  <div className="dg-role-meta">
                    {t("{nodes} 节点 · {calls} 次调用", {
                      nodes: row.node_count ?? 0,
                      calls: row.calls ?? 0,
                    })}
                    {rowDur > 0 ? ` · ${formatDurationMs(rowDur)}` : ""}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}
    </section>
  );
}

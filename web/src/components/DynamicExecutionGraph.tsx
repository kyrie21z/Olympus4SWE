import { useEffect, useMemo, useState } from "react";

import type {
  DynamicExecutionGraph as DynamicExecutionGraphData,
  DynamicGraphActionItem,
  DynamicGraphNode,
} from "../api/types";
import { useI18n } from "../i18n";
import { formatDurationMs } from "../lib/labels";
import "../styles/dynamic-graph.css";

type Tone = "ok" | "live" | "warn" | "bad" | "muted";

function nodeTone(node: DynamicGraphNode): Tone {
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

function actionMark(status: DynamicGraphActionItem["status"]): string {
  switch (status) {
    case "ok":
      return "✓";
    case "running":
      return "▶";
    case "warn":
      return "⚠";
    case "error":
      return "✕";
    default:
      return "•";
  }
}

function statusBadgeLabel(node: DynamicGraphNode, t: (k: string) => string): string {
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
  const runningArgus = [...nodes].reverse().find((n) => n.kind === "argus" && n.status === "running");
  if (runningArgus) return runningArgus.node_id;
  const runningWorker = [...nodes].reverse().find((n) => n.kind === "worker" && n.status === "running");
  if (runningWorker) return runningWorker.node_id;
  const runningAny = [...nodes].reverse().find((n) => n.status === "running");
  if (runningAny) return runningAny.node_id;
  const argus = [...nodes].reverse().find((n) => n.kind === "argus");
  if (argus) return argus.node_id;
  const worker = [...nodes].reverse().find((n) => n.kind === "worker");
  if (worker) return worker.node_id;
  return nodes.find((n) => n.kind === "hermes")?.node_id ?? nodes[0]?.node_id ?? "";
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
  const workerNodes = useMemo(
    () => prioritizeLaneNodes(nodes.filter((n) => n.kind === "worker")),
    [nodes],
  );
  const argusNodes = useMemo(
    () => prioritizeLaneNodes(nodes.filter((n) => n.kind === "argus")),
    [nodes],
  );
  const selected = nodes.find((n) => n.node_id === selectedNodeId) ?? nodes[0] ?? null;

  const formatNum = (n: number) => n.toLocaleString(locale);
  const verdictPill = verdictPillMeta(graph.latest_verdict, Boolean(graph.stop_loss_triggered), t);
  const bg = graph.benchmark_guard ?? null;
  const breakdown = graph.role_breakdown ?? [];
  const maxRoleTokens = breakdown.reduce((m, b) => Math.max(m, b.total_tokens ?? 0), 0);

  const renderNodeCard = (node: DynamicGraphNode) => {
    const tone = nodeTone(node);
    const isSelected = selected?.node_id === node.node_id;
    const isEscalatedArgus = node.kind === "argus" && node.verdict === "stop_loss";
    const livePreview = latestActionPreview(node);
    return (
      <button
        key={node.node_id}
        type="button"
        className="dg-node"
        data-node-id={node.node_id}
        data-node-kind={node.kind}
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
              {node.kind === "worker" ? ` · ${node.role}` : ""}
            </span>
          </span>
          <span className="dg-node-badge" data-tone={tone}>
            {statusBadgeLabel(node, t)}
          </span>
        </div>
        <div className="dg-node-title">{node.title}</div>
        <div className="dg-node-metrics">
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
            {t("由真实运行事件生长：Zeus → Hermes → Hephaestus 工兵 → Argus 独立验货")}
          </span>
        </div>
        <div className="dg-header-pills">
          <span className="dg-pill">
            {t("节点 {count}", { count: nodes.length })}
          </span>
          <span className="dg-pill">
            {t("工具调用 {count}", { count: graph.total_tool_calls ?? 0 })}
          </span>
          <span className="dg-pill">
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

      <div className="dg-flow" role="group" aria-label={t("动态角色拓扑流")}>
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

        <div className="dg-connector" aria-hidden="true">
          <span className="dg-connector-arrow">→</span>
          <span className="dg-connector-label">{t("拆解派工")}</span>
        </div>

        <div className="dg-lane" data-lane="worker">
          <div className="dg-lane-head">
            <span>Hephaestus · {t("编码工兵")}</span>
            <span className="dg-lane-count">{workerNodes.length}</span>
          </div>
          <div className="dg-lane-nodes">
            {workerNodes.length > 0 ? (
              workerNodes.map(renderNodeCard)
            ) : (
              <div className="dg-empty-slot">{t("等待 Hermes 派发编码工兵…")}</div>
            )}
          </div>
        </div>

        <div className="dg-connector" aria-hidden="true">
          <span className="dg-connector-arrow">→</span>
          <span className="dg-connector-label">{t("独立验货")}</span>
        </div>

        <div className="dg-lane" data-lane="argus">
          <div className="dg-lane-head">
            <span>Argus · {t("独立验货")}</span>
            <span className="dg-lane-count">{argusNodes.length}</span>
          </div>
          <div className="dg-lane-nodes">
            {argusNodes.length > 0 ? (
              argusNodes.map(renderNodeCard)
            ) : (
              <div className="dg-empty-slot">{t("尚未进入独立验货轮次")}</div>
            )}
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
              {selected.duration_ms != null && selected.duration_ms > 0 ? (
                <span className="dg-pill">
                  {t("耗时")} {formatDurationMs(selected.duration_ms)}
                </span>
              ) : null}
              <span className="dg-pill">
                Token {formatNum(selected.total_tokens ?? 0)}
                {(selected.input_tokens ?? 0) > 0 || (selected.output_tokens ?? 0) > 0
                  ? ` (${formatNum(selected.input_tokens ?? 0)} in / ${formatNum(selected.output_tokens ?? 0)} out)`
                  : ""}
              </span>
              {(selected.step_count ?? 0) > 0 ? (
                <span className="dg-pill">
                  {t("步数")} {selected.step_count}
                </span>
              ) : null}
            </div>
          </div>

          {selected.summary ? (
            <p className="dg-inspector-summary" data-testid="dynamic-node-summary">
              {selected.summary}
            </p>
          ) : null}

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
                      {actionMark(act.status)}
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

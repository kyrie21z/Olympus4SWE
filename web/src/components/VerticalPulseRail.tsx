import { useMemo } from "react";

import type { DynamicExecutionGraph } from "../api/types";
import { useI18n } from "../i18n";
import {
  deriveVerticalPulseModel,
  type PulseStageKey,
  type PulseTone,
} from "../lib/verticalPulseRail";
import type { View } from "../lib/labels";

export interface VerticalPulseRailProps {
  graph: DynamicExecutionGraph;
  runId: string;
  nowMs?: number;
  onOpenDetail: (view: View, stage?: PulseStageKey) => void;
}

function actionGlyph(tone: PulseTone): string {
  switch (tone) {
    case "ok":
      return "✓";
    case "live":
      return "▶";
    case "warn":
      return "!";
    case "bad":
      return "✕";
    default:
      return "•";
  }
}

export function VerticalPulseRail({
  graph,
  runId,
  nowMs,
  onOpenDetail,
}: VerticalPulseRailProps) {
  const { t } = useI18n();

  const model = useMemo(
    () =>
      deriveVerticalPulseModel({
        graph,
        runId,
        nowMs,
        t,
      }),
    [graph, nowMs, runId, t],
  );

  const metricLine =
    model.metrics.runningCount > 0
      ? t("完成 {done} · 进行 {running} · 工具 {tools} · {tokens}", {
          done: model.metrics.completedCount,
          running: model.metrics.runningCount,
          tools: model.metrics.toolCalls,
          tokens: model.metrics.tokensText,
        })
      : t("已完成 {done} · 工具 {tools} · {tokens}", {
          done: model.metrics.completedCount,
          tools: model.metrics.toolCalls,
          tokens: model.metrics.tokensText,
        });

  return (
    <div className="vpulse-rail" data-testid="vertical-pulse-rail">
      {/* 4-Stage Vertical Pulse Track */}
      <ol
        className="vpulse-stage-list"
        data-testid="vertical-pulse-stages"
        aria-label={t("四阶段执行脉冲")}
      >
        {model.stages.map((stage) => (
          <li key={stage.key} className="vpulse-stage-item">
            <button
              type="button"
              className="vpulse-stage-row"
              data-testid={`vertical-pulse-stage-${stage.key}`}
              data-tone={stage.tone}
              onClick={() => onOpenDetail("topology", stage.key)}
              title={t("点击查看 {god} 在 L2 的完整执行详情", { god: stage.godLabel })}
            >
              <span className="vpulse-rail-track" aria-hidden="true">
                <span
                  className="vpulse-node-dot"
                  data-tone={stage.tone}
                  data-pulse={stage.pulse ? "true" : "false"}
                />
              </span>

              <span className="vpulse-stage-identity">
                <span className="vpulse-stage-god">{stage.godLabel}</span>
                <span className="vpulse-stage-role">{stage.roleLabel}</span>
              </span>

              <span className="vpulse-stage-meta">
                <span className="vpulse-stage-status" data-tone={stage.tone}>
                  {stage.statusText}
                </span>
                {stage.detailText && (
                  <span className="vpulse-stage-detail">{stage.detailText}</span>
                )}
              </span>
            </button>
          </li>
        ))}
      </ol>

      {/* Lightweight Single-Line Tabular Metrics Strip */}
      <div
        className="vpulse-metrics-strip"
        data-testid="vertical-pulse-metrics"
        title={metricLine}
      >
        <span className="vpulse-metrics-text">{metricLine}</span>
      </div>

      {/* Recent 2-3 Live Action Summaries (Hairline-separated, Zero Nested Boxes) */}
      <section
        className="vpulse-actions-section"
        data-testid="vertical-pulse-actions"
        aria-label={t("最近执行动态")}
      >
        <div className="vpulse-section-label">{t("最近动态")}</div>
        {model.recentActions.length > 0 ? (
          <ul className="vpulse-action-list">
            {model.recentActions.map((item) => (
              <li key={item.id} className="vpulse-action-item">
                <button
                  type="button"
                  className="vpulse-action-row"
                  data-testid="vertical-pulse-action-item"
                  onClick={() => onOpenDetail("events")}
                  title={`${item.actor}: ${item.summary}`}
                >
                  <span
                    className="vpulse-action-glyph"
                    data-tone={item.tone}
                    aria-hidden="true"
                  >
                    {actionGlyph(item.tone)}
                  </span>
                  <span className="vpulse-action-actor">{item.actor}</span>
                  <span className="vpulse-action-summary">{item.summary}</span>
                  {item.timeText && (
                    <span className="vpulse-action-time">{item.timeText}</span>
                  )}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <div className="vpulse-empty">{t("等待执行事件…")}</div>
        )}
      </section>
    </div>
  );
}

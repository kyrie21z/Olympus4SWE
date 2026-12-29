import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, XCircle } from "lucide-react";

import type { HermesWorkerView, RunEvent, RunProjection } from "../api/types";
import { useI18n } from "../i18n";
import { eventEvidence } from "../lib/eventEvidence";
import { resolveWorkerCardBadgeVisibility } from "../lib/hermesStageStrip";
import { formatTokens, WORKFLOW_LABELS } from "../lib/labels";
import { DynamicExecutionGraph } from "./DynamicExecutionGraph";
import { findPrimaryInterruptedHermesWorker, isTopHitlBannerActive } from "./HitlBanner";

const STALE_ACTIVITY_SECONDS = 90;

function parseTimeMs(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const parsed = Date.parse(iso);
  return Number.isFinite(parsed) ? parsed : null;
}

function formatElapsed(totalSeconds: number): string {
  const clamped = Math.max(0, Math.floor(totalSeconds));
  const hours = Math.floor(clamped / 3600);
  const minutes = Math.floor((clamped % 3600) / 60);
  const seconds = clamped % 60;
  const mm = String(minutes).padStart(2, "0");
  const ss = String(seconds).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

function formatRelativeAge(seconds: number, t: (key: string, params?: Record<string, string | number>) => string): string {
  const clamped = Math.max(0, Math.floor(seconds));
  if (clamped < 60) return t("{n}s 前", { n: clamped });
  const mins = Math.floor(clamped / 60);
  const rem = clamped % 60;
  if (mins < 60) return rem > 0 ? t("{m}m{s}s 前", { m: mins, s: rem }) : t("{m}m 前", { m: mins });
  const hrs = Math.floor(mins / 60);
  return t("{h}h 前", { h: hrs });
}

function workerTone(status: string, stale: boolean): "live" | "ok" | "bad" | "warn" | "muted" {
  if (status === "running") return stale ? "warn" : "live";
  if (status === "completed") return "ok";
  if (status === "failed" || status === "timed_out") return "bad";
  if (status === "queued" || status === "cancelled") return "warn";
  return "muted";
}

function workerEventsFor(workerId: string, events: RunEvent[]): RunEvent[] {
  return events.filter((event) => {
    const payload = (event.payload ?? {}) as Record<string, unknown>;
    if (payload.worker_id === workerId || payload.task_id === workerId) return true;
    return typeof event.actor === "string" && event.actor.endsWith(`:${workerId}`);
  });
}

function HermesWorkerCard({
  worker,
  nowMs,
  events,
}: {
  worker: HermesWorkerView;
  nowMs: number;
  events: RunEvent[];
}) {
  const { locale, t } = useI18n();
  const isRunning = worker.status === "running";
  const startMs = parseTimeMs(worker.started_at);
  const finishMs = parseTimeMs(worker.finished_at);
  const activityMs = parseTimeMs(worker.last_activity_at) ?? parseTimeMs(worker.updated_at) ?? startMs;

  const elapsedSeconds = startMs != null
    ? Math.max(0, Math.floor(((isRunning ? nowMs : (finishMs ?? nowMs)) - startMs) / 1000))
    : null;
  const idleSeconds = isRunning && activityMs != null
    ? Math.max(0, Math.floor((nowMs - activityMs) / 1000))
    : 0;
  const isStale = isRunning && idleSeconds >= STALE_ACTIVITY_SECONDS;
  const tone = workerTone(worker.status, isStale);

  const timeFormatter = useMemo(
    () => new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
    [locale],
  );
  const fullFormatter = useMemo(
    () => new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "medium" }),
    [locale],
  );

  const statusText = (() => {
    const dur = elapsedSeconds != null ? formatElapsed(elapsedSeconds) : null;
    if (isRunning) {
      const age = formatRelativeAge(idleSeconds, t);
      if (isStale) {
        return dur
          ? t("长时间无新输出 · 已运行 {elapsed} · {age}更新", { elapsed: dur, age })
          : t("长时间无新输出 · {age}更新", { age });
      }
      return dur
        ? t("运行中 · {elapsed} · 刚更新 {age}", { elapsed: dur, age })
        : t("运行中 · 刚更新 {age}", { age });
    }
    if (worker.status === "completed") {
      return dur ? t("✓ 已完成 · {elapsed}", { elapsed: dur }) : t("✓ 已完成");
    }
    if (worker.status === "failed") {
      return dur ? t("✕ 失败 · {elapsed}", { elapsed: dur }) : t("✕ 失败");
    }
    if (worker.status === "timed_out") {
      return dur ? t("◷ 超时 · {elapsed}", { elapsed: dur }) : t("◷ 超时");
    }
    if (worker.status === "cancelled") {
      return t("— 已取消");
    }
    return t("◷ 排队中");
  })();

  const previewText = (() => {
    if (isRunning) return worker.last_action || t("等待首条工具输出…");
    if (worker.status === "failed" || worker.status === "timed_out" || worker.status === "cancelled") {
      return worker.stop_reason || worker.last_action || t("未记录停止原因");
    }
    return worker.summary || worker.diff_stat || worker.last_action || t("执行已完成");
  })();

  const driverLabel = [worker.driver_name, worker.model].filter(Boolean).join(" · ");
  const workflowLabel = worker.workflow_name
    ? (WORKFLOW_LABELS[worker.workflow_name] || worker.workflow_name)
    : "";
  const totalTokens = (worker.input_tokens ?? 0) + (worker.output_tokens ?? 0);
  const workerEvents = useMemo(() => workerEventsFor(worker.worker_id, events), [worker.worker_id, events]);
  const { showWorktreeChip, showDetailsWorkerId } = resolveWorkerCardBadgeVisibility(worker);

  return (
    <article
      className="wf-hermes-card"
      data-worker-id={worker.worker_id}
      data-worker-role={worker.role}
      data-worker-status={worker.status}
      data-worker-stale={isStale ? "true" : "false"}
      data-tone={tone}
    >
      <header className="wf-hermes-card-head">
        <div className="wf-hermes-card-ident">
          <span className="wf-hermes-role" data-role={worker.role}>
            {worker.role}
          </span>
          <h3 className="wf-hermes-title" title={worker.title}>
            {worker.title}
          </h3>
        </div>
        <span className="wf-hermes-status" data-tone={tone} role="status">
          {isRunning ? <span className="wf-hermes-dot" data-stale={isStale ? "true" : "false"} aria-hidden="true" /> : null}
          <span>{statusText}</span>
        </span>
      </header>

      <div className="wf-hermes-meta">
        <span className="wf-hermes-chip" data-kind="steps">
          {t("{count} 步", { count: worker.step_count ?? 0 })}
        </span>
        {driverLabel ? (
          <span className="wf-hermes-chip" data-kind="driver">
            {driverLabel}
          </span>
        ) : null}
        {workflowLabel ? (
          <span className="wf-hermes-chip" data-kind="workflow">
            {workflowLabel}
          </span>
        ) : null}
        {worker.read_only ? (
          <span className="wf-hermes-chip" data-kind="readonly">
            {t("只读")}
          </span>
        ) : null}
        {worker.promoted ? (
          <span className="wf-hermes-chip" data-tone="ok">
            {t("✓ 已合入")}
          </span>
        ) : (worker.changed_files_count ?? 0) > 0 ? (
          <span className="wf-hermes-chip">
            {t("{count} 文件变更", { count: worker.changed_files_count ?? 0 })}
          </span>
        ) : null}
        {showWorktreeChip && worker.worktree_label ? (
          <span className="wf-hermes-chip wf-hermes-mono" title={worker.worktree_path || worker.worktree_label}>
            {worker.worktree_label}
          </span>
        ) : null}
      </div>

      <p className="wf-hermes-preview" data-tone={tone} title={previewText}>
        {previewText}
      </p>

      <details className="wf-hermes-details">
        <summary className="wf-hermes-details-toggle">
          <span>{t("展开 Worker 详情")}</span>
          {showDetailsWorkerId ? (
            <span className="wf-hermes-details-id">{worker.worker_id}</span>
          ) : null}
        </summary>
        <div className="wf-hermes-detail-body">
          <dl className="wf-hermes-dl">
            <div>
              <dt>{t("派发任务")}</dt>
              <dd className="wf-hermes-prewrap">{worker.task_prompt || worker.title}</dd>
            </div>
            <div>
              <dt>{t("工作流与执行器")}</dt>
              <dd>
                {[
                  worker.workflow_name ? `${workflowLabel} (${worker.workflow_name})` : "",
                  driverLabel,
                  worker.workspace_isolation,
                  worker.read_only ? t("只读沙盒") : t("可写沙盒"),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </dd>
            </div>
            {(worker.skill_refs?.length ?? 0) > 0 ? (
              <div>
                <dt>{t("挂载技能")}</dt>
                <dd className="wf-hermes-mono">{worker.skill_refs?.join(", ")}</dd>
              </div>
            ) : null}
            {worker.worktree_path ? (
              <div>
                <dt>{t("工作区路径")}</dt>
                <dd className="wf-hermes-mono wf-hermes-break">{worker.worktree_path}</dd>
              </div>
            ) : null}
            {(worker.write_scope?.length ?? 0) > 0 ? (
              <div>
                <dt>{t("写入作用域")}</dt>
                <dd className="wf-hermes-mono wf-hermes-break">{worker.write_scope?.join(", ")}</dd>
              </div>
            ) : null}
            <div>
              <dt>{t("步数与用量")}</dt>
              <dd className="wf-hermes-mono">
                {totalTokens > 0
                  ? t("{steps} 步 · 输入 {input} / 输出 {output}", {
                      steps: worker.step_count ?? 0,
                      input: formatTokens(worker.input_tokens),
                      output: formatTokens(worker.output_tokens),
                    })
                  : t("{count} 步", { count: worker.step_count ?? 0 })}
              </dd>
            </div>
            {worker.diff_stat ? (
              <div>
                <dt>{t("变更统计")}</dt>
                <dd className="wf-hermes-mono">
                  {worker.diff_stat}
                  {(worker.changed_files?.length ?? 0) > 0 ? ` (${worker.changed_files?.join(", ")})` : ""}
                </dd>
              </div>
            ) : null}
            {worker.stop_reason ? (
              <div>
                <dt>{t("停止原因")}</dt>
                <dd className="wf-hermes-error-text">{worker.stop_reason}</dd>
              </div>
            ) : null}
            {worker.summary ? (
              <div>
                <dt>{t("输出摘要")}</dt>
                <dd className="wf-hermes-prewrap">{worker.summary}</dd>
              </div>
            ) : null}
            <div>
              <dt>{t("时间记录")}</dt>
              <dd className="wf-hermes-mono">
                {[
                  startMs != null ? `${t("开始")} ${fullFormatter.format(new Date(startMs))}` : "",
                  activityMs != null ? `${t("活跃")} ${timeFormatter.format(new Date(activityMs))}` : "",
                  finishMs != null ? `${t("结束")} ${timeFormatter.format(new Date(finishMs))}` : "",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </dd>
            </div>
          </dl>

          {workerEvents.length > 0 ? (
            <div className="wf-hermes-events">
              <span className="wf-hermes-events-title">
                {t("关联事件轨迹（{count}）", { count: workerEvents.length })}
              </span>
              <ol className="wf-hermes-event-list">
                {workerEvents.map((ev) => {
                  const info = eventEvidence(ev);
                  const evMs = parseTimeMs(ev.created_at);
                  return (
                    <li key={ev.event_seq} className="wf-hermes-event-row">
                      <code>#{ev.event_seq}</code>
                      <strong>{info.label ? t(info.label) : ev.event_type}</strong>
                      {info.record.summary ? <span className="wf-hermes-event-summary">{info.record.summary}</span> : null}
                      {evMs != null ? <time dateTime={ev.created_at}>{timeFormatter.format(new Date(evMs))}</time> : null}
                    </li>
                  );
                })}
              </ol>
            </div>
          ) : null}
        </div>
      </details>
    </article>
  );
}

export function HermesWorkersBoard({
  projection,
  onJumpEvent,
}: {
  projection: RunProjection;
  onJumpEvent?: (seq: number) => void;
}) {
  const { t } = useI18n();
  const workers = projection.hermes_workers ?? [];
  const dynamicGraph = projection.dynamic_execution_graph ?? null;
  const hasRunning = workers.some((worker) => worker.status === "running");
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    setNowMs(Date.now());
    if (!hasRunning) return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [hasRunning, workers.length]);

  const runningCount = workers.filter((w) => w.status === "running" || w.status === "queued").length;
  const completedCount = workers.filter((w) => w.status === "completed").length;
  const failedCount = workers.filter((w) => w.status === "failed" || w.status === "timed_out").length;
  const cancelledCount = workers.filter((w) => w.status === "cancelled").length;
  const latestInterrupted = findPrimaryInterruptedHermesWorker(projection);
  const hasTopAlertBanner = isTopHitlBannerActive(projection);
  const showInlineAlert = Boolean(latestInterrupted && !hasTopAlertBanner);

  return (
    <div
      className="wf-board wf-hermes-board"
      id="workflow-graph"
      data-workflow-view="hermes"
      data-has-graph={dynamicGraph ? "true" : "false"}
      data-worker-count={workers.length}
      role="region"
      aria-label={t("Hermes 实时编排 Worker 看板")}
    >
      <header className="wf-hermes-head">
        <div className="wf-hermes-head-main">
          <span className="wf-hermes-kicker">{t("Hermes 实时编排")}</span>
          <code className="wf-hermes-workflow-id">{projection.workflow_name}</code>
        </div>
        <div className="wf-hermes-summary" role="group" aria-label={t("Worker 状态汇总")}>
          {runningCount > 0 ? (
            <span className="wf-hermes-count" data-tone="live">
              {t("运行中 {count}", { count: runningCount })}
            </span>
          ) : null}
          {completedCount > 0 ? (
            <span className="wf-hermes-count" data-tone="ok">
              {t("已完成 {count}", { count: completedCount })}
            </span>
          ) : null}
          {cancelledCount > 0 ? (
            <span className="wf-hermes-count" data-tone="warn">
              {t("已取消 {count}", { count: cancelledCount })}
            </span>
          ) : null}
          {failedCount > 0 ? (
            <span className="wf-hermes-count" data-tone="bad">
              {t("失败 {count}", { count: failedCount })}
            </span>
          ) : null}
          <span className="wf-hermes-count" data-tone="muted">
            {t("共 {count} 个 Worker", { count: workers.length })}
          </span>
        </div>
      </header>

      {showInlineAlert && latestInterrupted ? (
        <div
          className="wf-hermes-alert"
          role="alert"
          data-tone={latestInterrupted.status === "cancelled" ? "warn" : "bad"}
        >
          <strong className="inline-flex items-center gap-1.5">
            {latestInterrupted.status === "cancelled" ? (
              <AlertTriangle className="size-3.5 shrink-0" aria-hidden="true" />
            ) : (
              <XCircle className="size-3.5 shrink-0" aria-hidden="true" />
            )}
            <span>
              {latestInterrupted.status === "cancelled"
                ? t("执行已中断（已取消） · {role}", { role: latestInterrupted.role })
                : latestInterrupted.status === "timed_out"
                  ? t("执行已中断（超时） · {role}", { role: latestInterrupted.role })
                  : t("执行已中断（失败） · {role}", { role: latestInterrupted.role })}
            </span>
          </strong>
          <span>
            {latestInterrupted.stop_reason || t("后台无活跃 Worker，请展开对应卡片查看详情或重新派发。")}
          </span>
        </div>
      ) : null}

      {dynamicGraph ? (
        <DynamicExecutionGraph graph={dynamicGraph} onJumpEvent={onJumpEvent} />
      ) : null}

      {workers.length === 0 ? (
        dynamicGraph ? null : (
          <p className="wf-empty-notice" role="status">
            {t("Hermes 编排器已就绪，等待派发首个 Worker…")}
          </p>
        )
      ) : (
        <div className="wf-hermes-grid">
          {workers.map((worker) => (
            <HermesWorkerCard
              key={worker.worker_id}
              worker={worker}
              nowMs={nowMs}
              events={projection.events}
            />
          ))}
        </div>
      )}
    </div>
  );
}

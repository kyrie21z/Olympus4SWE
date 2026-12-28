/*
 * Continuous execution handoff card for Zeus main screen (Trust-2).
 * Bridges the gap between user spec confirmation (`handoff_hermes`) and
 * independent verification delivery by surfacing live phase transitions
 * (`executing` -> `verifying` -> `repairing`) and `hermes_workers` progress.
 */
import { useEffect, useState } from "react";
import { ArrowUpRight, Check, Cpu, ShieldCheck, Wrench } from "lucide-react";

import type { RunProjection } from "../api/types";
import type {
  EscalationView,
  VerificationReceiptView,
  ZeusDelegationView,
} from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import type { View } from "../lib/labels";
import {
  resolveEscalationAction,
  resolveHandoffDetailTarget,
  resolveHandoffExecutionViewModel,
} from "../lib/verificationTrustFlow";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";
import { StatusDot } from "./ui/status-dot";

export interface ZeusHandoffExecutionCardProps {
  delegation?: ZeusDelegationView | null;
  escalation?: EscalationView | null;
  projection?: RunProjection | null;
  latestReceipt?: VerificationReceiptView | null;
  actionHint?: string | null;
  startedAtIso?: string | null;
  resolvedRunIds?: readonly string[];
  onOpenRun?: (runId: string, view?: View) => void;
  onOpenRuns?: (projectSlug?: string) => void;
  className?: string;
}

function formatElapsedSeconds(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  if (mins === 0) return `${secs}s`;
  return `${mins}m ${String(secs).padStart(2, "0")}s`;
}

export function ZeusHandoffExecutionCard({
  delegation,
  escalation,
  projection,
  latestReceipt,
  actionHint,
  startedAtIso,
  resolvedRunIds,
  onOpenRun,
  onOpenRuns,
  className,
}: ZeusHandoffExecutionCardProps) {
  const t = useT();
  const effectiveStartMs = (() => {
    const raw =
      startedAtIso ||
      delegation?.updated_at ||
      escalation?.updated_at ||
      "";
    const parsed = raw ? Date.parse(raw) : Number.NaN;
    return Number.isFinite(parsed) ? parsed : Date.now();
  })();

  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  const action = resolveEscalationAction(escalation, actionHint);
  const vm = resolveHandoffExecutionViewModel({
    delegation,
    escalation,
    projection,
    latestReceipt,
    actionHint,
    nowMs,
    t,
  });
  const isSettled = vm.phase === "completed" || vm.phase === "failed";

  useEffect(() => {
    setNowMs(Date.now());
    if (isSettled) return;
    const timer = window.setInterval(() => {
      setNowMs(Date.now());
    }, 1000);
    return () => window.clearInterval(timer);
  }, [effectiveStartMs, isSettled]);

  const elapsedSec = Math.max(0, Math.floor((nowMs - effectiveStartMs) / 1000));
  const detailTarget = resolveHandoffDetailTarget({
    delegation,
    escalation,
    projection,
    resolvedRunIds,
  });
  const canOpenDetail = Boolean(
    detailTarget &&
      ((detailTarget.kind === "run" && onOpenRun) ||
        (detailTarget.kind === "runs" && onOpenRuns)),
  );

  const phaseTone =
    vm.phase === "repairing"
      ? "warning"
      : vm.phase === "failed"
        ? "error"
        : vm.phase === "verifying"
          ? "info"
          : "success";

  const surfaceClass =
    vm.phase === "repairing"
      ? "border-warning/35 bg-warning-surface/55"
      : vm.phase === "failed"
        ? "border-error/35 bg-error-surface/55"
        : vm.phase === "verifying"
          ? "border-info/35 bg-info-surface/55"
          : "border-success/30 bg-success/[0.06]";

  const showVerificationStepper =
    vm.isSpecHandoff ||
    vm.phase === "verifying" ||
    vm.phase === "repairing" ||
    Boolean(latestReceipt);

  const steps = [
    { key: "exec", label: t("Hermes 编排实现") },
    { key: "verify", label: t("独立验货员实机验货") },
    { key: "bundle", label: t("出具带图证据包") },
  ] as const;

  const PhaseIcon =
    vm.phase === "verifying"
      ? ShieldCheck
      : vm.phase === "repairing"
        ? Wrench
        : Cpu;

  return (
    <div
      className={cn(
        "esc-live-progress-strip zeus-handoff-execution-card flex flex-col gap-2.5 rounded-xl border px-3.5 py-3 text-xs text-foreground",
        surfaceClass,
        className,
      )}
      role="status"
      aria-live="polite"
      data-action={action || (vm.isSpecHandoff ? "handoff_hermes" : "direct_hermes")}
      data-spec-handoff={vm.isSpecHandoff ? "true" : "false"}
      data-delegation-id={delegation?.delegation_id ?? escalation?.delegation_id ?? ""}
      data-delegation-status={delegation?.status ?? "running"}
      data-handoff-phase={vm.phase}
      data-hidden-historical-workers={vm.hiddenHistoricalWorkerCount}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 flex-1 items-start gap-2">
          <StatusDot
            tone={
              vm.phase === "repairing"
                ? "warn"
                : vm.phase === "failed"
                  ? "bad"
                  : "live"
            }
            pulse={vm.phase !== "completed" && vm.phase !== "failed"}
            className="mt-1 shrink-0"
          />
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <UiBadge variant={phaseTone} size="sm" className="gap-1">
                <PhaseIcon className="size-3 shrink-0" aria-hidden="true" />
                <span>{vm.phaseBadge}</span>
              </UiBadge>
              <span className="esc-live-progress-text min-w-0 break-words [overflow-wrap:anywhere] font-medium leading-snug text-foreground">
                {vm.headline}
              </span>
            </div>
            <p className="zeus-handoff-subcopy m-0 text-xs leading-relaxed text-muted-foreground">
              {vm.subcopy}
            </p>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <span className="esc-live-progress-elapsed font-mono text-3xs text-muted-foreground tabular-nums">
            {formatElapsedSeconds(elapsedSec)}
          </span>
          {canOpenDetail && detailTarget && (
            <Button
              type="button"
              variant="outline"
              size="xs"
              className="zeus-handoff-open-detail shrink-0 gap-1 whitespace-nowrap border-border/80 bg-card/85 text-foreground hover:bg-accent hover:text-accent-foreground"
              onClick={() => {
                if (detailTarget.kind === "run" && onOpenRun) {
                  onOpenRun(detailTarget.runId, "topology");
                } else if (detailTarget.kind === "runs" && onOpenRuns) {
                  onOpenRuns(detailTarget.projectSlug);
                }
              }}
              data-target-kind={detailTarget.kind}
              data-target-run-id={detailTarget.kind === "run" ? detailTarget.runId : ""}
            >
              <span>{t("查看编排详情")}</span>
              <ArrowUpRight className="size-3 shrink-0" aria-hidden="true" />
            </Button>
          )}
        </div>
      </div>

      {/* Continuous 3-step trust micro-stepper (only for spec handoff / verification flows) */}
      {showVerificationStepper && (
      <div
        className="zeus-handoff-stepper flex flex-wrap items-center gap-1.5 text-2xs"
        aria-label={t("连续交付阶段")}
      >
        {steps.map((step, idx) => {
          const isDone =
            vm.phase === "completed" ? true : idx < vm.activeStepIndex;
          const isCurrent =
            vm.phase === "completed" ? false : idx === vm.activeStepIndex;
          const activeStepClass =
            step.key === "verify"
              ? vm.phase === "repairing"
                ? "border-warning/45 bg-warning-surface/85 text-warning-foreground"
                : "border-info/45 bg-info-surface/85 text-info-foreground"
              : "border-foreground/25 bg-card text-foreground";
          return (
            <div key={step.key} className="inline-flex items-center gap-1.5">
              <span
                className={cn(
                  "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-medium",
                  isDone
                    ? "border-success/35 bg-card/80 text-success-foreground"
                    : isCurrent
                      ? activeStepClass
                      : "border-border/70 bg-card/45 text-muted-foreground",
                )}
                data-step-key={step.key}
                data-step-state={isDone ? "done" : isCurrent ? "active" : "pending"}
              >
                {isDone ? (
                  <Check className="size-2.5 shrink-0 text-success" aria-hidden="true" />
                ) : isCurrent ? (
                  <StatusDot
                    tone={vm.phase === "repairing" ? "warn" : "live"}
                    pulse={vm.phase !== "completed" && vm.phase !== "failed"}
                    className="size-1.5"
                  />
                ) : (
                  <span
                    className="inline-block size-1.5 rounded-full bg-muted-foreground/45"
                    aria-hidden="true"
                  />
                )}
                <span>{step.label}</span>
              </span>
              {idx < steps.length - 1 && (
                <span className="text-muted-foreground/60" aria-hidden="true">
                  →
                </span>
              )}
            </div>
          );
        })}
      </div>
      )}

      {/* Same-source dual-layer progress summary (facts vs dynamic plan & fences) */}
      {vm.planProgressSummary && (
        <div
          className="zeus-handoff-plan-progress flex flex-wrap items-center justify-between gap-2 rounded-lg border border-dashed border-border/85 bg-card/75 px-2.5 py-1.5 text-2xs"
          data-testid="zeus-plan-progress-summary"
          data-has-soft-plan={vm.planProgress?.has_soft_plan ? "true" : "false"}
          data-includes-verify-fence={vm.planProgress?.includes_verify_fence ? "true" : "false"}
        >
          <span className="font-medium text-foreground tabular-nums">
            {vm.planProgressSummary}
          </span>
          {vm.planProgress?.next_step_label ? (
            <span
              className="max-w-[320px] truncate rounded-full border border-dashed border-border/80 bg-secondary/50 px-2 py-0.5 text-3xs text-muted-foreground"
              title={vm.planProgress.next_step_label}
              data-testid="zeus-plan-next-step"
            >
              {t("下一步：{step}", { step: vm.planProgress.next_step_label })}
            </span>
          ) : null}
        </div>
      )}

      {/* Live Hermes worker dispatch roster */}
      {vm.totalWorkers > 0 ? (
        <div
          className="zeus-handoff-workers flex flex-col gap-1.5 rounded-lg border border-border/75 bg-card/85 px-2.5 py-2"
          data-hermes-workers-count={vm.totalWorkers}
        >
          <div className="flex flex-wrap items-center justify-between gap-2 text-2xs text-muted-foreground">
            <span className="font-medium text-foreground">
              {t("Hermes 派工进度（共 {total} 个执行单元）", {
                total: vm.totalWorkers,
              })}
            </span>
            <span className="zeus-handoff-worker-breakdown font-mono tabular-nums">
              {t("{running} 运行中 · {done} 已完成", {
                running: vm.runningWorkers,
                done: vm.completedWorkers,
              })}
              {vm.failedWorkers > 0
                ? ` · ${t("{failed} 异常", { failed: vm.failedWorkers })}`
                : ""}
              {vm.cancelledWorkers > 0
                ? ` · ${t("{cancelled} 已取消", { cancelled: vm.cancelledWorkers })}`
                : ""}
              {vm.queuedWorkers > 0
                ? ` · ${t("{queued} 排队中", { queued: vm.queuedWorkers })}`
                : ""}
            </span>
          </div>
          <div className="flex flex-col gap-1">
            {vm.workers.map((worker) => (
              <div
                key={worker.workerId}
                className="zeus-handoff-worker-row flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 bg-background/70 px-2 py-1.5 text-2xs"
                data-worker-id={worker.workerId}
                data-worker-status={worker.status}
              >
                <div className="flex min-w-0 flex-1 items-center gap-1.5">
                  <StatusDot
                    tone={worker.tone}
                    pulse={worker.status === "running"}
                    className="shrink-0"
                  />
                  <span className="shrink-0 font-medium text-foreground">
                    {worker.title}
                  </span>
                  <UiBadge
                    size="sm"
                    variant={
                      worker.tone === "ok"
                        ? "success"
                        : worker.tone === "bad"
                          ? "error"
                          : worker.tone === "warn"
                            ? "warning"
                            : "info"
                    }
                  >
                    {worker.statusLabel}
                  </UiBadge>
                  <span
                    className="min-w-0 flex-1 truncate text-muted-foreground"
                    title={worker.currentTask}
                  >
                    {worker.currentTask}
                  </span>
                </div>
                <div className="flex shrink-0 items-center gap-2 font-mono text-3xs text-muted-foreground tabular-nums">
                  {worker.stepCount > 0 && (
                    <span>{t("{n} 步", { n: worker.stepCount })}</span>
                  )}
                  {worker.elapsedLabel && <span>{worker.elapsedLabel}</span>}
                </div>
              </div>
            ))}
          </div>
        </div>
      ) : (
        <div
          className="zeus-handoff-workers-empty flex items-center gap-1.5 text-2xs text-muted-foreground"
          data-hermes-workers-count="0"
        >
          <span>
            {vm.phase === "verifying"
              ? t("当前由独立验货员接管实机验证，执行单元已收敛。")
              : t("正在等待 Hermes 派发子执行单元，有新进展将实时同步。")}
          </span>
        </div>
      )}

      {vm.hiddenHistoricalWorkerCount > 0 && (
        <div
          className="zeus-handoff-historical-hint text-2xs leading-snug text-muted-foreground/85"
          data-hidden-historical-workers={vm.hiddenHistoricalWorkerCount}
        >
          {t("已收起更早轮次的 {count} 个历史单元，可点击「查看编排详情 ↗」查阅全史", {
            count: vm.hiddenHistoricalWorkerCount,
          })}
        </div>
      )}
    </div>
  );
}

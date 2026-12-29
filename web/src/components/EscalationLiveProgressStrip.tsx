/*
 * L0 Live Progress Strip for recently ruled escalations.
 * Renders a compact pulsing status bar while a ruling (`revise_only`,
 * `handoff_hermes`, `promote_design`, etc.) is actively running in the
 * background and no newer `awaiting_user` card has arrived yet.
 */
import { useEffect, useState } from "react";

import type { EscalationView, ZeusDelegationView } from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import { StatusDot } from "./ui/status-dot";

export interface EscalationLiveProgressStripProps {
  /** Action currently running (used before delegation summary updates or during submit). */
  actionHint?: string | null;
  /** Linked delegation snapshot (when available on the timeline). */
  delegation?: ZeusDelegationView | null;
  /** The resolved escalation record (optional, used to derive fallback action/timestamp). */
  escalation?: EscalationView | null;
  /** Optional ISO start timestamp for elapsed time display. */
  startedAtIso?: string | null;
  className?: string;
}

const ACTIVE_DELEGATION_LIVE_STATUSES = new Set([
  "running",
  "dispatched",
  "queued",
  "pending",
]);

export function isDelegationActivelyRunning(
  delegation: ZeusDelegationView | null | undefined,
): boolean {
  return Boolean(delegation && ACTIVE_DELEGATION_LIVE_STATUSES.has(delegation.status));
}

function resolveActionFromEscalation(
  escalation?: EscalationView | null,
  actionHint?: string | null,
): string {
  if (actionHint && actionHint.trim()) return actionHint.trim();
  const payload = escalation?.ruling_payload;
  if (payload && typeof payload === "object") {
    const postAction = payload.post_approve_action;
    if (typeof postAction === "string" && postAction.trim()) {
      return postAction.trim();
    }
    const selectedOpt = payload.selected_option_id;
    if (typeof selectedOpt === "string" && selectedOpt.trim()) {
      return selectedOpt.trim();
    }
  }
  return "";
}

function formatElapsedSeconds(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  if (mins === 0) return `${secs}s`;
  return `${mins}m ${String(secs).padStart(2, "0")}s`;
}

export function EscalationLiveProgressStrip({
  actionHint,
  delegation,
  escalation,
  startedAtIso,
  className,
}: EscalationLiveProgressStripProps) {
  const t = useT();
  const effectiveStartMs = (() => {
    const raw = startedAtIso || delegation?.updated_at || escalation?.updated_at || "";
    const parsed = raw ? Date.parse(raw) : Number.NaN;
    return Number.isFinite(parsed) ? parsed : Date.now();
  })();

  const [elapsedSec, setElapsedSec] = useState<number>(() =>
    Math.max(0, Math.floor((Date.now() - effectiveStartMs) / 1000)),
  );

  useEffect(() => {
    setElapsedSec(Math.max(0, Math.floor((Date.now() - effectiveStartMs) / 1000)));
    const timer = window.setInterval(() => {
      setElapsedSec(Math.max(0, Math.floor((Date.now() - effectiveStartMs) / 1000)));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [effectiveStartMs]);

  const action = resolveActionFromEscalation(escalation, actionHint);
  const progress = delegation?.four_agent_progress ?? null;
  const phaseLabel = progress
    ? progress.active_phase === "decompose"
      ? t("拆解议题")
      : progress.active_phase === "investigate"
        ? t("调研分析")
        : progress.active_phase === "debate"
          ? t("同伴辩论")
          : progress.active_phase === "synthesize"
            ? t("队长综合修订")
            : ""
    : "";

  const fallbackText =
    action === "revise_only"
      ? t("已收到你的意见，正在重新对齐需求…")
      : action === "handoff_hermes"
        ? t("已冻结验货单，Hermes 正在编排实现…")
        : action === "promote_design"
          ? t("已确认验货单，正在推进架构设计与任务拆解…")
          : t("已收到你的裁决，正在后台推进执行…");

  const headline =
    (delegation?.summary && delegation.summary.trim()) || fallbackText;

  return (
    <div
      className={cn(
        "esc-live-progress-strip flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/75 bg-card px-3 py-2 text-xs text-foreground",
        className,
      )}
      role="status"
      aria-live="polite"
      data-action={action || "resume"}
      data-delegation-id={delegation?.delegation_id ?? escalation?.delegation_id ?? ""}
      data-delegation-status={delegation?.status ?? "running"}
    >
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <StatusDot tone="live" pulse />
        <span className="esc-live-progress-text min-w-0 break-words [overflow-wrap:anywhere] font-medium leading-snug">
          {headline}
        </span>
      </div>
      <div className="flex shrink-0 items-center gap-1.5 font-mono text-3xs text-muted-foreground tabular-nums">
        {progress && phaseLabel && (
          <>
            <span className="esc-live-progress-phase text-muted-foreground">
              {t("第 {round} 轮 · {phase}", {
                round: (progress.round_index ?? 0) + 1,
                phase: phaseLabel,
              })}
            </span>
            <span aria-hidden="true">·</span>
          </>
        )}
        <span className="esc-live-progress-elapsed">
          {formatElapsedSeconds(elapsedSec)}
        </span>
      </div>
    </div>
  );
}

import { ArrowUpRight, Check } from "lucide-react";

import type {
  VerificationReceiptView,
  ZeusDelegationView,
} from "../../api/zeusClient";
import { useT } from "../../i18n";
import { cn } from "../../lib/cn";
import {
  buildFourAgentRolePills,
  delegationStatusLabelKey,
  resolveDelegationSubtitle,
} from "../../lib/delegationDisplay";
import type { View } from "../../lib/labels";
import type { ZeusTrustFlowData } from "../../lib/useZeusTrustFlow";
import {
  matchLatestReceiptForRunIds,
  mergeDelegationRunIds,
  resolveHandoffExecutionViewModel,
  selectActiveProjectionForDelegation,
} from "../../lib/verificationTrustFlow";
import { isDelegationActivelyRunning } from "../EscalationLiveProgressStrip";
import { VerificationReceiptCard } from "../VerificationReceiptCard";
import { ZeusHandoffExecutionCard } from "../ZeusHandoffExecutionCard";
import { UiBadge } from "../ui/badge";
import { Button } from "../ui/button";
import { StatusDot } from "../ui/status-dot";
import { delegationTone } from "./helpers";

export interface ZeusDelegationCardProps {
  delegation: ZeusDelegationView;
  trustFlow: ZeusTrustFlowData;
  chapterSessionIds: Set<string>;
  matchedReceipt: VerificationReceiptView | null;
  escalationOwnsHandoffCard: boolean;
  onNavigateRun: (runId: string, view?: View) => void;
  onOpenProjectRuns: (slug?: string) => void;
  onOpenEvidenceBundle: (receipt: VerificationReceiptView) => void;
}

export function ZeusDelegationCard({
  delegation: del,
  trustFlow,
  chapterSessionIds,
  matchedReceipt,
  escalationOwnsHandoffCard,
  onNavigateRun,
  onOpenProjectRuns,
  onOpenEvidenceBundle,
}: ZeusDelegationCardProps) {
  const t = useT();

  const tone = delegationTone(del.status);
  const primaryRunId = del.dispatched_run_ids?.[0] ?? null;
  const progress = del.four_agent_progress ?? null;
  const completedRoleCount = progress?.roles_completed?.length ?? 0;
  const runningRoleCount = progress?.roles_running?.length ?? 0;
  const pendingDecisionCount = progress?.pending_decision_count ?? 0;
  const rolePills = progress
    ? buildFourAgentRolePills(progress.roles_completed, progress.roles_running)
    : [];
  const subtitleMeta = resolveDelegationSubtitle(
    {
      summary: del.summary,
      objective: del.objective,
      status: del.status,
      progress,
      createdAt: del.created_at,
      updatedAt: del.updated_at,
    },
    t,
  );
  const statusLabel = t(delegationStatusLabelKey(del.status));
  const primaryDebateLabel =
    progress && (pendingDecisionCount > 0 || progress.active_phase === "ready")
      ? t("查看验货单")
      : t("查看辩论");
  const delResolvedRunIds = mergeDelegationRunIds(
    del.dispatched_run_ids,
    trustFlow.matchedRunIdsByDelegation[del.delegation_id],
  );
  const primaryProjection = selectActiveProjectionForDelegation(
    delResolvedRunIds,
    primaryRunId,
    trustFlow.projectionsByRunId,
  );
  const delProjectReceipts = del.project_slug
    ? trustFlow.receiptsByProject[del.project_slug] ?? []
    : [];
  const delLatestReceipt = matchLatestReceiptForRunIds(
    delProjectReceipts,
    del.dispatched_run_ids ?? [],
    del.delegation_id,
    {
      heuristicRunIds: trustFlow.matchedRunIdsByDelegation[del.delegation_id],
      minReceiptCreatedAt: del.created_at,
      allowedSessionIds: chapterSessionIds,
    },
  );
  const delHandoffVm = resolveHandoffExecutionViewModel({
    delegation: del,
    projection: primaryProjection,
    latestReceipt: delLatestReceipt,
    t,
  });
  const showDelegationHandoffCard =
    !escalationOwnsHandoffCard &&
    isDelegationActivelyRunning(del) &&
    delHandoffVm.isHermesFlow;

  return (
    <div className="ml-6 flex flex-col gap-2">
      <div
        className="zeus-delegation-capsule flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border/65 bg-card/75 px-3.5 py-2.5"
        data-delegation-id={del.delegation_id}
        data-status={del.status}
      >
        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <StatusDot
              tone={tone}
              pulse={del.status === "running" || del.status === "dispatched"}
            />
            <span className="text-xs font-semibold text-foreground">
              {del.project_slug ||
                (del.kind === "general_scratch" ? t("临时任务") : t("项目委派"))}
            </span>
            <UiBadge
              size="sm"
              variant={
                tone === "ok"
                  ? "success"
                  : tone === "warn"
                    ? "warning"
                    : tone === "bad"
                      ? "error"
                      : "muted"
              }
            >
              {statusLabel}
            </UiBadge>
            {subtitleMeta.elapsed && (
              <span className="font-mono text-3xs text-muted-foreground tabular-nums">
                {subtitleMeta.elapsed}
              </span>
            )}
            {primaryRunId && (
              <span
                className="zeus-delegation-run-id truncate font-mono text-3xs text-muted-foreground/75"
                title={primaryRunId}
              >
                {primaryRunId}
              </span>
            )}
          </div>
          <div
            className="zeus-delegation-subtitle truncate text-xs text-muted-foreground"
            title={subtitleMeta.tooltip || subtitleMeta.subtitle}
          >
            {subtitleMeta.subtitle}
          </div>
          {progress && (
            <div
              className="zeus-four-agent-progress mt-0.5 flex flex-wrap items-center gap-1.5"
              data-four-agent-progress="true"
              data-phase={progress.active_phase}
              data-run-id={progress.run_id}
              data-completed-count={completedRoleCount}
              data-running-count={runningRoleCount}
              aria-label={`${t("四角色对齐")} · ${t("{completed}/4 完成", { completed: completedRoleCount })}`}
            >
              {rolePills.map((pill) => (
                <span
                  key={pill.role}
                  className={cn(
                    "zeus-role-pill inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-2xs font-medium",
                    pill.state === "completed"
                      ? "border-success/35 bg-success-surface/70 text-foreground"
                      : pill.state === "running"
                        ? "border-primary/40 bg-primary/10 text-foreground"
                        : "border-border/75 bg-secondary/45 text-muted-foreground",
                  )}
                  data-four-agent-role={pill.role}
                  data-role-status={pill.state}
                >
                  {pill.state === "completed" ? (
                    <Check
                      className="size-2.5 shrink-0 text-success"
                      aria-hidden="true"
                    />
                  ) : pill.state === "running" ? (
                    <StatusDot tone="live" pulse className="size-1.5" />
                  ) : (
                    <span
                      className="inline-block size-1.5 shrink-0 rounded-full bg-muted-foreground/45"
                      aria-hidden="true"
                    />
                  )}
                  <span>{t(pill.labelKey)}</span>
                </span>
              ))}
              {pendingDecisionCount > 0 && (
                <UiBadge variant="warning" size="sm" className="tabular-nums">
                  {t("{count} 项待拍板", { count: pendingDecisionCount })}
                </UiBadge>
              )}
            </div>
          )}
        </div>

        {(progress || primaryRunId) && (
          <div className="flex shrink-0 items-center gap-1.5">
            {progress ? (
              <>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="zeus-four-agent-debate-link"
                  onClick={() => onNavigateRun(progress.run_id, "design")}
                >
                  <span>{primaryDebateLabel}</span>
                </Button>
                {primaryRunId && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    aria-label={t("查看拓扑详情 ↗")}
                    title={t("查看拓扑详情 ↗")}
                    onClick={() => onNavigateRun(primaryRunId, "topology")}
                  >
                    <span>{t("详情")}</span>
                    <ArrowUpRight className="size-3" aria-hidden="true" />
                  </Button>
                )}
              </>
            ) : (
              primaryRunId && (
                <>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    aria-label={t("查看拓扑详情 ↗")}
                    title={t("查看拓扑详情 ↗")}
                    onClick={() => onNavigateRun(primaryRunId, "topology")}
                  >
                    <span>{t("详情")}</span>
                    <ArrowUpRight className="size-3" aria-hidden="true" />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    aria-label={t("架构与评审 ↗")}
                    title={t("架构与评审 ↗")}
                    onClick={() => onNavigateRun(primaryRunId, "design")}
                  >
                    <span>{t("评审")}</span>
                    <ArrowUpRight className="size-3" aria-hidden="true" />
                  </Button>
                </>
              )
            )}
          </div>
        )}
      </div>
      {showDelegationHandoffCard && (
        <ZeusHandoffExecutionCard
          delegation={del}
          projection={primaryProjection}
          latestReceipt={delLatestReceipt}
          resolvedRunIds={delResolvedRunIds}
          onOpenRun={onNavigateRun}
          onOpenRuns={onOpenProjectRuns}
        />
      )}
      {matchedReceipt && (
        <VerificationReceiptCard
          receipt={matchedReceipt}
          onOpenEvidenceBundle={onOpenEvidenceBundle}
        />
      )}
    </div>
  );
}

/*
 * L0 Delivery Verification Receipt Card for Zeus main screen (Trust-2 / Wave 1B).
 * Connects directly to Trust-1 `VerificationReceiptView` with strict zero
 * false-green verdict lighting, first-screen per-criterion checklist (default 6
 * rows + inline expand-all toggle), quantitative counts, red/yellow highlights,
 * and a high-scent CTA into the L1 evidence modal.
 */
import { useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  HelpCircle,
  ShieldAlert,
  XCircle,
} from "lucide-react";

import type {
  VerificationCriterionSummary,
  VerificationReceiptView,
} from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import {
  computeReceiptMetrics,
  extractFirstScreenHighlights,
  extractReceiptCriteria,
  formatEvidenceBundleButtonLabel,
  resolveVerdictPresentation,
} from "../lib/verificationTrustFlow";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";

export interface VerificationReceiptCardProps {
  receipt: VerificationReceiptView;
  onOpenEvidenceBundle: (receipt: VerificationReceiptView) => void;
  className?: string;
}

const DEFAULT_VISIBLE_CRITERIA = 6;

function riskTierLabel(
  tier: VerificationReceiptView["risk_tier"],
  t: (k: string) => string,
): string {
  if (tier === "full") return t("高风险全检");
  if (tier === "light") return t("轻量快检");
  return t("标准验货");
}

function criterionStatusFallback(
  item: VerificationCriterionSummary,
  t: (k: string, p?: Record<string, string | number>) => string,
): string {
  if (item.observed && item.observed.trim()) return item.observed.trim();
  if (item.status === "passed") return t("已实测通过");
  if (item.status === "failed") return t("实测未通过");
  if (item.external_dep_name) {
    return t("未验证（缺失 {dep}）", { dep: item.external_dep_name });
  }
  return item.status === "skipped" ? t("已跳过") : t("未验证");
}

function criterionSourceTag(
  source: VerificationCriterionSummary["source"],
  t: (k: string) => string,
): string | null {
  if (source === "holdout") return t("保底");
  if (source === "exploratory") return t("巡检");
  return null;
}

export function VerificationReceiptCard({
  receipt,
  onOpenEvidenceBundle,
  className,
}: VerificationReceiptCardProps) {
  const t = useT();
  const [criteriaExpanded, setCriteriaExpanded] = useState(false);

  const verdict = resolveVerdictPresentation(receipt, t);
  const metrics = computeReceiptMetrics(receipt);
  const highlights = extractFirstScreenHighlights(receipt, t);
  const criteria = extractReceiptCriteria(receipt);
  const ctaLabel = formatEvidenceBundleButtonLabel(receipt, t);

  const visibleCriteria = criteriaExpanded
    ? criteria
    : criteria.slice(0, DEFAULT_VISIBLE_CRITERIA);
  const hasMoreCriteria = criteria.length > DEFAULT_VISIBLE_CRITERIA;

  const cardToneClass =
    verdict.tone === "success"
      ? "border-success/35 bg-card"
      : verdict.tone === "warning"
        ? "border-warning/40 bg-card"
        : "border-error/45 bg-card";

  const accentBarClass =
    verdict.tone === "success"
      ? "bg-success-surface/65 border-b border-success/20"
      : verdict.tone === "warning"
        ? "bg-warning-surface/70 border-b border-warning/25"
        : "bg-error-surface/75 border-b border-error/25";

  const VerdictIcon =
    verdict.kind === "pass"
      ? CheckCircle2
      : verdict.kind === "unverified_only"
        ? ShieldAlert
        : verdict.kind === "fail"
          ? XCircle
          : AlertTriangle;

  return (
    <article
      className={cn(
        "zeus-verification-receipt-card overflow-hidden rounded-xl border text-card-foreground shadow-2xs",
        cardToneClass,
        className,
      )}
      data-receipt-id={receipt.receipt_id}
      data-run-id={receipt.run_id}
      data-verdict={receipt.verdict}
      data-verdict-light={verdict.kind}
      data-verdict-tone={verdict.tone}
      aria-label={t("L0 交货验货卡：{badge}", { badge: verdict.badgeText })}
    >
      {/* Traffic-light decision header */}
      <div
        className={cn(
          "flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5",
          accentBarClass,
        )}
      >
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <UiBadge
            variant={verdict.tone}
            size="default"
            className="zeus-receipt-verdict-badge gap-1 font-medium"
          >
            <VerdictIcon className="size-3.5 shrink-0" aria-hidden="true" />
            <span>{verdict.badgeText}</span>
          </UiBadge>
          <span className="text-xs font-medium text-foreground">
            {verdict.headline}
          </span>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-1.5">
          <UiBadge variant="outline" size="sm" className="font-mono">
            {receipt.project_slug}
          </UiBadge>
          <UiBadge variant="secondary" size="sm">
            {riskTierLabel(receipt.risk_tier, t)}
          </UiBadge>
        </div>
      </div>

      <div className="flex flex-col gap-3 px-3.5 py-3">
        {/* Core quantitative metrics */}
        <div
          className="zeus-receipt-metrics grid grid-cols-2 gap-2 sm:grid-cols-5"
          aria-label={t("核心验货指标")}
        >
          <div className="flex flex-col gap-0.5 rounded-lg border border-border/75 bg-background/60 px-2.5 py-1.5">
            <span className="text-3xs text-muted-foreground">{t("验收项")}</span>
            <span className="font-mono text-sm font-medium tabular-nums text-foreground">
              {metrics.acceptancePassed}/{metrics.acceptanceTotal}
            </span>
          </div>
          <div className="flex flex-col gap-0.5 rounded-lg border border-border/75 bg-background/60 px-2.5 py-1.5">
            <span className="text-3xs text-muted-foreground">{t("保底项")}</span>
            <span className="font-mono text-sm font-medium tabular-nums text-foreground">
              {metrics.holdoutPassed}/{metrics.holdoutTotal}
            </span>
          </div>
          <div
            className={cn(
              "flex flex-col gap-0.5 rounded-lg border px-2.5 py-1.5",
              metrics.blockingCount > 0
                ? "border-error/35 bg-error-surface/65"
                : "border-border/75 bg-background/60",
            )}
          >
            <span className="text-3xs text-muted-foreground">{t("红牌")}</span>
            <span
              className={cn(
                "font-mono text-sm font-medium tabular-nums",
                metrics.blockingCount > 0 ? "text-error-foreground" : "text-foreground",
              )}
            >
              {metrics.blockingCount}
            </span>
          </div>
          <div
            className={cn(
              "flex flex-col gap-0.5 rounded-lg border px-2.5 py-1.5",
              metrics.advisoryCount > 0
                ? "border-warning/35 bg-warning-surface/65"
                : "border-border/75 bg-background/60",
            )}
          >
            <span className="text-3xs text-muted-foreground">{t("黄牌")}</span>
            <span
              className={cn(
                "font-mono text-sm font-medium tabular-nums",
                metrics.advisoryCount > 0 ? "text-warning-foreground" : "text-foreground",
              )}
            >
              {metrics.advisoryCount}
            </span>
          </div>
          <div className="col-span-2 flex flex-col gap-0.5 rounded-lg border border-border/75 bg-background/60 px-2.5 py-1.5 sm:col-span-1">
            <span className="text-3xs text-muted-foreground">{t("修复轮次")}</span>
            <span className="font-mono text-sm font-medium tabular-nums text-foreground">
              {metrics.roundIndex}/{metrics.maxRounds}
            </span>
          </div>
        </div>

        {/* First-screen exposure of blocking findings or unverified/missing deps */}
        {highlights.length > 0 && (
          <div
            className={cn(
              "zeus-receipt-highlights flex flex-col gap-1.5 rounded-lg border px-3 py-2",
              verdict.tone === "error"
                ? "border-error/30 bg-error-surface/45"
                : "border-warning/30 bg-warning-surface/45",
            )}
          >
            <div className="flex items-center justify-between gap-2 text-2xs font-medium text-foreground">
              <span>
                {verdict.kind === "unverified_only"
                  ? t("未验证原因与缺失依赖（需人工介入）")
                  : metrics.blockingCount > 0
                    ? t("红牌阻塞原因（首屏直露）")
                    : t("黄牌建议与待复核提示")}
              </span>
              {metrics.unverifiedCount > 0 && (
                <UiBadge variant="error" size="sm">
                  {t("未验证 {count} 项", { count: metrics.unverifiedCount })}
                </UiBadge>
              )}
            </div>
            <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
              {highlights.slice(0, 4).map((hl) => (
                <li
                  key={hl.id}
                  className="flex flex-col gap-0.5 rounded-md border border-border/60 bg-card/85 px-2.5 py-1.5 text-xs"
                  data-highlight-kind={hl.kind}
                >
                  <div className="flex flex-wrap items-center gap-1.5">
                    <UiBadge
                      size="sm"
                      variant={
                        hl.kind === "blocking"
                          ? "error"
                          : hl.kind === "unverified"
                            ? "error"
                            : "warning"
                      }
                    >
                      {hl.kind === "blocking"
                        ? t("红牌")
                        : hl.kind === "unverified"
                          ? t("未验证")
                          : t("黄牌")}
                    </UiBadge>
                    <span className="font-medium text-foreground">{hl.title}</span>
                    {hl.externalDepName && (
                      <UiBadge size="sm" variant="outline" className="font-mono">
                        {hl.externalDepName}
                      </UiBadge>
                    )}
                  </div>
                  {hl.reason && (
                    <p className="m-0 text-xs leading-relaxed text-muted-foreground">
                      {hl.reason}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}

        {/* First-screen per-criterion checklist (zero-click trust visibility) */}
        {criteria.length > 0 && (
          <div
            className="zeus-receipt-criterion-list overflow-hidden rounded-lg border border-border/75 bg-background/55"
            data-testid="receipt-criterion-checklist"
            data-total-criteria={criteria.length}
            data-expanded={criteriaExpanded ? "true" : "false"}
          >
            <div className="flex items-center justify-between gap-2 border-b border-border/60 bg-muted/30 px-2.5 py-1.5">
              <span className="text-2xs font-medium text-foreground">
                {t("逐条验收清单")}
              </span>
              <span className="font-mono text-3xs tabular-nums text-muted-foreground">
                {criteriaExpanded
                  ? t("共 {total} 条", { total: criteria.length })
                  : hasMoreCriteria
                    ? t("显示 {shown}/{total} 条", {
                        shown: visibleCriteria.length,
                        total: criteria.length,
                      })
                    : t("共 {total} 条", { total: criteria.length })}
              </span>
            </div>
            <ul className="m-0 divide-y divide-border/50 list-none p-0">
              {visibleCriteria.map((item) => {
                const isPassed = item.status === "passed";
                const isFailed = item.status === "failed";
                const StatusIcon = isPassed
                  ? CheckCircle2
                  : isFailed
                    ? XCircle
                    : HelpCircle;
                const iconClass = isPassed
                  ? "text-success"
                  : isFailed
                    ? "text-error"
                    : "text-warning";
                const statusGlyph = isPassed ? "✓" : isFailed ? "✗" : "?";
                const sourceTag = criterionSourceTag(item.source, t);
                const statusText = criterionStatusFallback(item, t);

                return (
                  <li
                    key={`${item.source}:${item.id}`}
                    className="zeus-receipt-criterion-row flex items-center gap-2 px-2.5 py-1.5 text-xs transition-colors hover:bg-muted/25"
                    data-criterion-id={item.id}
                    data-criterion-status={item.status}
                    data-criterion-source={item.source}
                  >
                    <StatusIcon
                      className={cn("size-3.5 shrink-0", iconClass)}
                      aria-hidden="true"
                    />
                    <span className="sr-only">{statusGlyph}</span>
                    <code className="shrink-0 rounded bg-muted/70 px-1.5 py-0.5 font-mono text-3xs font-medium tabular-nums text-foreground/90">
                      {item.id}
                    </code>
                    <span className="min-w-0 flex-1 truncate font-medium text-foreground">
                      {item.title}
                    </span>
                    {sourceTag && (
                      <UiBadge
                        variant="outline"
                        size="sm"
                        className="shrink-0 text-3xs"
                      >
                        {sourceTag}
                      </UiBadge>
                    )}
                    <span
                      className={cn(
                        "hidden max-w-[14rem] shrink-0 truncate text-3xs sm:inline",
                        isFailed
                          ? "text-error-foreground"
                          : !isPassed
                            ? "text-warning-foreground"
                            : "text-muted-foreground",
                      )}
                      title={statusText}
                    >
                      {statusText}
                    </span>
                    {(item.evidence_count ?? 0) > 0 && (
                      <span className="shrink-0 rounded-full border border-border/70 bg-card/80 px-1.5 py-0.5 font-mono text-3xs tabular-nums text-muted-foreground">
                        {t("{n} 证", { n: item.evidence_count ?? 0 })}
                      </span>
                    )}
                  </li>
                );
              })}
            </ul>
            {hasMoreCriteria && (
              <div className="border-t border-border/60 bg-muted/20 px-2.5 py-1">
                <button
                  type="button"
                  className="zeus-receipt-criteria-toggle inline-flex w-full cursor-pointer items-center justify-center gap-1 rounded-md py-1 text-2xs font-medium text-primary transition-transform duration-150 hover:bg-accent/50 active:scale-[0.99]"
                  aria-expanded={criteriaExpanded}
                  onClick={() => setCriteriaExpanded((prev) => !prev)}
                >
                  {criteriaExpanded ? (
                    <>
                      <span>{t("收起至前 {n} 条", { n: DEFAULT_VISIBLE_CRITERIA })}</span>
                      <ChevronUp className="size-3.5 shrink-0" aria-hidden="true" />
                    </>
                  ) : (
                    <>
                      <span>{t("展开全部 {total} 条", { total: criteria.length })}</span>
                      <ChevronDown className="size-3.5 shrink-0" aria-hidden="true" />
                    </>
                  )}
                </button>
              </div>
            )}
          </div>
        )}

        {/* Concise human summary when clean pass */}
        {highlights.length === 0 && receipt.summary && (
          <p className="m-0 text-xs leading-relaxed text-muted-foreground">
            {receipt.summary}
          </p>
        )}

        {/* High-scent CTA into L1 full evidence bundle modal */}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
          <div className="flex flex-wrap items-center gap-2 text-2xs text-muted-foreground">
            {metrics.screenshotCount > 0 && (
              <span>{t("{n} 张真机截图", { n: metrics.screenshotCount })}</span>
            )}
            {metrics.logArtifactCount > 0 && (
              <span>{t("{n} 份脱敏日志", { n: metrics.logArtifactCount })}</span>
            )}
          </div>
          <Button
            type="button"
            variant={verdict.tone === "error" ? "destructive-outline" : "outline"}
            size="sm"
            className="zeus-open-evidence-bundle-btn active:scale-[0.98]"
            onClick={() => onOpenEvidenceBundle(receipt)}
          >
            <span>{ctaLabel}</span>
            <ArrowUpRight className="size-3.5 shrink-0" aria-hidden="true" />
          </Button>
        </div>
      </div>
    </article>
  );
}

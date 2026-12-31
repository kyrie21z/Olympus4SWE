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

  const verdictTextClass =
    verdict.tone === "success"
      ? "text-success-foreground"
      : verdict.tone === "warning"
        ? "text-warning-foreground"
        : "text-error-foreground";

  const verdictIconClass =
    verdict.tone === "success"
      ? "text-success"
      : verdict.tone === "warning"
        ? "text-warning"
        : "text-error";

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
        "zeus-verification-receipt-card overflow-hidden rounded-xl border border-border bg-card text-card-foreground",
        className,
      )}
      data-receipt-id={receipt.receipt_id}
      data-run-id={receipt.run_id}
      data-verdict={receipt.verdict}
      data-verdict-light={verdict.kind}
      data-verdict-tone={verdict.tone}
      aria-label={t("L0 交货验货卡：{badge}", { badge: verdict.badgeText })}
    >
      {/* Flat neutral decision header with semantic micro-signal */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 px-3.5 py-2.5">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <span
            className={cn(
              "zeus-receipt-verdict-badge inline-flex shrink-0 items-center gap-1.5 text-xs font-medium",
              verdictTextClass,
            )}
          >
            <VerdictIcon className={cn("size-3.5 shrink-0", verdictIconClass)} aria-hidden="true" />
            <span>{verdict.badgeText}</span>
          </span>
          <span className="text-border" aria-hidden="true">
            ·
          </span>
          <span className="min-w-0 truncate text-xs font-medium text-foreground">
            {verdict.headline}
          </span>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-1.5 text-2xs text-muted-foreground">
          <span className="font-mono">{receipt.project_slug}</span>
          <span aria-hidden="true">·</span>
          <span>{riskTierLabel(receipt.risk_tier, t)}</span>
        </div>
      </div>

      <div className="flex flex-col gap-3 px-3.5 py-3">
        {/* Flat hairline-divided quantitative metrics strip (zero nested boxes) */}
        <div
          className="zeus-receipt-metrics grid grid-cols-2 gap-x-4 gap-y-2 border-b border-border/60 pb-2.5 sm:grid-cols-5"
          aria-label={t("核心验货指标")}
        >
          <div className="flex flex-col gap-0.5">
            <span className="text-3xs text-muted-foreground">{t("验收项")}</span>
            <span className="font-mono text-sm font-medium tabular-nums text-foreground">
              {metrics.acceptancePassed}/{metrics.acceptanceTotal}
            </span>
          </div>
          <div className="flex flex-col gap-0.5">
            <span className="text-3xs text-muted-foreground">{t("保底项")}</span>
            <span className="font-mono text-sm font-medium tabular-nums text-foreground">
              {metrics.holdoutPassed}/{metrics.holdoutTotal}
            </span>
          </div>
          <div className="flex flex-col gap-0.5">
            <span className="text-3xs text-muted-foreground">{t("红牌")}</span>
            <span
              className={cn(
                "inline-flex items-center gap-1.5 font-mono text-sm font-medium tabular-nums",
                metrics.blockingCount > 0 ? "text-error-foreground" : "text-muted-foreground",
              )}
            >
              {metrics.blockingCount > 0 && (
                <span className="size-1.5 shrink-0 rounded-full bg-error" aria-hidden="true" />
              )}
              <span>{metrics.blockingCount}</span>
            </span>
          </div>
          <div className="flex flex-col gap-0.5">
            <span className="text-3xs text-muted-foreground">{t("黄牌")}</span>
            <span
              className={cn(
                "inline-flex items-center gap-1.5 font-mono text-sm font-medium tabular-nums",
                metrics.advisoryCount > 0 ? "text-warning-foreground" : "text-muted-foreground",
              )}
            >
              {metrics.advisoryCount > 0 && (
                <span className="size-1.5 shrink-0 rounded-full bg-warning" aria-hidden="true" />
              )}
              <span>{metrics.advisoryCount}</span>
            </span>
          </div>
          <div className="col-span-2 flex flex-col gap-0.5 sm:col-span-1">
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
              "zeus-receipt-highlights flex flex-col gap-1.5 border-b border-border/60 border-l-2 pl-3 pb-2.5",
              verdict.tone === "error" ? "border-l-error/70" : "border-l-warning/70",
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
                <span className="inline-flex items-center gap-1 font-mono text-3xs tabular-nums text-error-foreground">
                  <span className="size-1.5 shrink-0 rounded-full bg-error" aria-hidden="true" />
                  <span>{t("未验证 {count} 项", { count: metrics.unverifiedCount })}</span>
                </span>
              )}
            </div>
            <ul className="m-0 flex list-none flex-col divide-y divide-border/50 p-0">
              {highlights.slice(0, 4).map((hl) => (
                <li
                  key={hl.id}
                  className="flex flex-col gap-0.5 py-1.5 text-xs first:pt-0.5 last:pb-0"
                  data-highlight-kind={hl.kind}
                >
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span
                      className={cn(
                        "inline-flex shrink-0 items-center gap-1 text-2xs font-medium",
                        hl.kind === "blocking" || hl.kind === "unverified"
                          ? "text-error-foreground"
                          : "text-warning-foreground",
                      )}
                    >
                      <span
                        className={cn(
                          "size-1.5 shrink-0 rounded-full",
                          hl.kind === "blocking" || hl.kind === "unverified"
                            ? "bg-error"
                            : "bg-warning",
                        )}
                        aria-hidden="true"
                      />
                      <span>
                        {hl.kind === "blocking"
                          ? t("红牌")
                          : hl.kind === "unverified"
                            ? t("未验证")
                            : t("黄牌")}
                      </span>
                    </span>
                    <span className="font-medium text-foreground">{hl.title}</span>
                    {hl.externalDepName && (
                      <span className="font-mono text-2xs text-muted-foreground">
                        {hl.externalDepName}
                      </span>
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

        {/* First-screen per-criterion checklist (flat hairline rows, zero inner border box) */}
        {criteria.length > 0 && (
          <div
            className="zeus-receipt-criterion-list flex flex-col"
            data-testid="receipt-criterion-checklist"
            data-total-criteria={criteria.length}
            data-expanded={criteriaExpanded ? "true" : "false"}
          >
            <div className="flex items-center justify-between gap-2 pb-1.5">
              <span className="text-2xs font-medium text-muted-foreground">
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
            <ul className="m-0 divide-y divide-border/50 border-t border-border/50 list-none p-0">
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
                    className="zeus-receipt-criterion-row flex items-center gap-2 py-1.5 text-xs transition-colors hover:bg-muted/30"
                    data-criterion-id={item.id}
                    data-criterion-status={item.status}
                    data-criterion-source={item.source}
                  >
                    <StatusIcon
                      className={cn("size-3.5 shrink-0", iconClass)}
                      aria-hidden="true"
                    />
                    <span className="sr-only">{statusGlyph}</span>
                    <code className="shrink-0 font-mono text-2xs tabular-nums text-muted-foreground">
                      {item.id}
                    </code>
                    <span className="min-w-0 flex-1 truncate font-medium text-foreground">
                      {item.title}
                    </span>
                    {sourceTag && (
                      <span className="shrink-0 text-3xs text-muted-foreground">
                        {sourceTag}
                      </span>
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
                      <span className="shrink-0 font-mono text-3xs tabular-nums text-muted-foreground">
                        {t("{n} 证", { n: item.evidence_count ?? 0 })}
                      </span>
                    )}
                  </li>
                );
              })}
            </ul>
            {hasMoreCriteria && (
              <div className="border-t border-border/50 pt-1">
                <button
                  type="button"
                  className="zeus-receipt-criteria-toggle inline-flex w-full cursor-pointer items-center justify-center gap-1 rounded-md py-1 text-2xs font-medium text-muted-foreground transition-[color,background-color,scale] duration-150 hover:bg-muted/40 hover:text-foreground motion-safe:active:scale-[0.99]"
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
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-2.5">
          <div className="flex flex-wrap items-center gap-2 font-mono text-2xs tabular-nums text-muted-foreground">
            {metrics.screenshotCount > 0 && (
              <span>{t("{n} 张真机截图", { n: metrics.screenshotCount })}</span>
            )}
            {metrics.screenshotCount > 0 && metrics.logArtifactCount > 0 && (
              <span aria-hidden="true">·</span>
            )}
            {metrics.logArtifactCount > 0 && (
              <span>{t("{n} 份脱敏日志", { n: metrics.logArtifactCount })}</span>
            )}
          </div>
          <Button
            type="button"
            variant={verdict.tone === "error" ? "destructive-outline" : "outline"}
            size="sm"
            className="zeus-open-evidence-bundle-btn motion-safe:active:scale-[0.98]"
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

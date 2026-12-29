/*
 * L1 Full Verification Evidence Bundle Wide Modal + L2 Collapsible Audit Footer.
 * Reuses the global centered native `<dialog>` rules in `dialog.css` with
 * light/dark theme tokens, Esc & backdrop close, real screenshot gallery +
 * lightbox zoom, on-demand redacted log preview, and collapsed L2 audit metadata.
 */
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  FileText,
  Image as ImageIcon,
  ShieldAlert,
  X,
  XCircle,
  ZoomIn,
} from "lucide-react";

import {
  fetchVerificationArtifactText,
  type VerificationArtifactItem,
  type VerificationFindingSummary,
  type VerificationReceiptItemSummary,
  type VerificationReceiptView,
} from "../api/zeusClient";
import { useT } from "../i18n";
import { copyTextToClipboard } from "../lib/clipboard";
import { cn } from "../lib/cn";
import { tokenizeInlineCode, tokenizeInlineMarkdown } from "../lib/inlineCode";
import {
  collectAllFindings,
  computeReceiptMetrics,
  findMatchingArtifactByUrl,
  formatArtifactBytes,
  formatDurationMs,
  groupVerificationItemsBySource,
  partitionVerificationArtifacts,
  resolveVerdictPresentation,
} from "../lib/verificationTrustFlow";
import { Button } from "./ui/button";

export interface VerificationEvidenceModalProps {
  receipt: VerificationReceiptView | null;
  onClose: () => void;
}

type ModalSectionFilter = "all" | "items" | "findings" | "media";

function itemStatusBadge(
  status: VerificationReceiptItemSummary["status"],
  t: (k: string) => string,
): { variant: "success" | "error" | "warning" | "muted"; label: string } {
  if (status === "passed") return { variant: "success", label: t("通过") };
  if (status === "failed") return { variant: "error", label: t("失败") };
  if (status === "unverified") return { variant: "error", label: t("未验证") };
  return { variant: "muted", label: t("已跳过") };
}

function isolationLabel(
  mode: VerificationReceiptView["isolation_mode"],
  t: (k: string) => string,
): string {
  if (mode === "os_bwrap") return t("OS 级隔离 (os_bwrap)");
  return t("策略与完整性校验 (policy_plus_integrity)");
}

function renderInlineCodeNodes(text: string, keyPrefix: string) {
  return tokenizeInlineCode(text).map((tok, idx) =>
    tok.kind === "code" ? (
      <code
        key={`${keyPrefix}-c-${idx}`}
        className="mx-0.5 inline rounded border border-border/65 bg-secondary/75 px-1 py-0.5 font-mono text-[0.88em] font-medium text-foreground [box-decoration-break:clone]"
      >
        {tok.value}
      </code>
    ) : (
      <Fragment key={`${keyPrefix}-t-${idx}`}>{tok.value}</Fragment>
    ),
  );
}

/**
 * Pure React inline Markdown renderer (`**strong**` and `` `code` ``) with
 * zero `dangerouslySetInnerHTML`, ensuring finding descriptions, repro steps,
 * fix hints, and summaries never leak raw Markdown markers.
 */
function InlineEvidenceMarkdown({ text }: { text: string }) {
  const tokens = tokenizeInlineMarkdown(text);
  if (tokens.length === 0) return null;
  return (
    <>
      {tokens.map((tok, idx) => {
        if (tok.kind === "code") {
          return (
            <code
              key={idx}
              className="mx-0.5 inline rounded border border-border/65 bg-secondary/75 px-1 py-0.5 font-mono text-[0.88em] font-medium text-foreground [box-decoration-break:clone]"
            >
              {tok.value}
            </code>
          );
        }
        if (tok.kind === "strong") {
          return (
            <strong key={idx} className="font-semibold text-foreground">
              {renderInlineCodeNodes(tok.value, `s-${idx}`)}
            </strong>
          );
        }
        return <Fragment key={idx}>{tok.value}</Fragment>;
      })}
    </>
  );
}

export function VerificationEvidenceModal({
  receipt,
  onClose,
}: VerificationEvidenceModalProps) {
  const t = useT();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const [section, setSection] = useState<ModalSectionFilter>("all");
  const [lightboxIndex, setLightboxIndex] = useState<number | null>(null);
  const lightboxIndexRef = useRef<number | null>(null);
  lightboxIndexRef.current = lightboxIndex;
  const [selectedLogRelpath, setSelectedLogRelpath] = useState<string | null>(null);
  const activeLogUrlRef = useRef<string | null>(null);
  const [logCache, setLogCache] = useState<Record<string, string>>({});
  const [logLoadingUrl, setLogLoadingUrl] = useState<string | null>(null);
  const [logError, setLogError] = useState<string | null>(null);
  const [copiedLog, setCopiedLog] = useState(false);

  const { screenshots, textArtifacts } = useMemo(
    () => (receipt ? partitionVerificationArtifacts(receipt) : { screenshots: [], textArtifacts: [] }),
    [receipt],
  );
  const allFindings = useMemo(
    () => (receipt ? collectAllFindings(receipt) : []),
    [receipt],
  );
  const itemGroups = useMemo(
    () => (receipt ? groupVerificationItemsBySource(receipt.items ?? [], t) : []),
    [receipt, t],
  );

  // Reset modal internal state when switching receipts
  useEffect(() => {
    setSection("all");
    setLightboxIndex(null);
    setSelectedLogRelpath(null);
    activeLogUrlRef.current = null;
    setLogError(null);
    setLogLoadingUrl(null);
    setCopiedLog(false);
  }, [receipt?.receipt_id]);

  // Reset modal body scroll position whenever the active tab or receipt changes
  useEffect(() => {
    if (bodyRef.current) {
      bodyRef.current.scrollTop = 0;
    }
  }, [section, receipt?.receipt_id]);

  // Synchronize native `<dialog>` top-layer lifecycle, Esc, and backdrop dismiss.
  // Keyed on `Boolean(receipt)` rather than `receipt_id` so switching receipts while
  // open never calls `dialog.close()` and queues a spurious async `close` event.
  const isOpen = Boolean(receipt);
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog || !isOpen) return undefined;

    if (!dialog.open) {
      dialog.showModal();
    }

    const handleCancel = (event: Event) => {
      // If screenshot lightbox is open, Esc closes lightbox first instead of the whole modal.
      if (lightboxIndexRef.current !== null) {
        event.preventDefault();
        setLightboxIndex(null);
      }
    };

    const handleClose = () => {
      onCloseRef.current();
    };

    const handleBackdropClick = (event: MouseEvent) => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      const inside =
        rect.top <= event.clientY &&
        event.clientY <= rect.top + rect.height &&
        rect.left <= event.clientX &&
        event.clientX <= rect.left + rect.width;
      if (!inside) {
        dialog.close();
      }
    };

    dialog.addEventListener("cancel", handleCancel);
    dialog.addEventListener("close", handleClose);
    dialog.addEventListener("click", handleBackdropClick);
    return () => {
      dialog.removeEventListener("cancel", handleCancel);
      dialog.removeEventListener("close", handleClose);
      dialog.removeEventListener("click", handleBackdropClick);
      if (dialog.open) dialog.close();
    };
  }, [isOpen]);

  const handleLoadTextArtifact = async (artifact: VerificationArtifactItem) => {
    setSelectedLogRelpath(artifact.relpath);
    activeLogUrlRef.current = artifact.url;
    setLogError(null);
    setCopiedLog(false);
    if (Object.prototype.hasOwnProperty.call(logCache, artifact.url)) {
      setLogLoadingUrl(null);
      return;
    }
    setLogLoadingUrl(artifact.url);
    try {
      const content = await fetchVerificationArtifactText(artifact.url);
      setLogCache((prev) => ({ ...prev, [artifact.url]: content }));
      if (activeLogUrlRef.current === artifact.url) {
        setLogError(null);
      }
    } catch (err) {
      if (activeLogUrlRef.current === artifact.url) {
        setLogError(err instanceof Error ? err.message : t("加载脱敏日志失败"));
      }
    } finally {
      setLogLoadingUrl((cur) => (cur === artifact.url ? null : cur));
    }
  };

  const handleOpenEvidenceUrl = (evidenceUrl: string | null | undefined) => {
    if (!receipt || !evidenceUrl) return;
    const matched = findMatchingArtifactByUrl(receipt, evidenceUrl);
    if (matched) {
      if (matched.is_image) {
        const idx = screenshots.findIndex((s) => s.url === matched.url);
        if (idx >= 0) {
          setSection("all");
          setLightboxIndex(idx);
          return;
        }
      } else {
        setSection("media");
        void handleLoadTextArtifact(matched);
        return;
      }
    }
    // Fallback: match by URL in screenshots or text artifacts directly
    const shotIdx = screenshots.findIndex((s) => s.url === evidenceUrl);
    if (shotIdx >= 0) {
      setLightboxIndex(shotIdx);
      return;
    }
    const textArt = textArtifacts.find((a) => a.url === evidenceUrl);
    if (textArt) {
      setSection("media");
      void handleLoadTextArtifact(textArt);
    }
  };

  if (!receipt) return null;

  const verdict = resolveVerdictPresentation(receipt, t);
  const metrics = computeReceiptMetrics(receipt);
  const activeLightboxShot =
    lightboxIndex !== null && lightboxIndex >= 0 && lightboxIndex < screenshots.length
      ? screenshots[lightboxIndex]
      : null;
  const activeLogArtifact = selectedLogRelpath
    ? textArtifacts.find((a) => a.relpath === selectedLogRelpath) ?? null
    : null;
  const activeLogContent = activeLogArtifact ? logCache[activeLogArtifact.url] : undefined;

  const VerdictIcon =
    verdict.kind === "pass"
      ? CheckCircle2
      : verdict.kind === "unverified_only"
        ? ShieldAlert
        : verdict.kind === "fail"
          ? XCircle
          : AlertTriangle;

  const showFindings =
    (section === "all" || section === "findings") && allFindings.length > 0;
  const showItems = section === "all" || section === "items";
  const showMedia = section === "all" || section === "media";

  const renderFindingCard = (finding: VerificationFindingSummary) => {
    const isBlocking = finding.severity === "blocking";
    return (
      <div
        key={finding.finding_id}
        className={cn(
          "verification-finding-card flex flex-col gap-2 border-b border-border/50 border-l-2 py-2.5 pl-3 text-xs last:border-b-0",
          isBlocking ? "border-l-error/75" : "border-l-warning/75",
        )}
        data-finding-id={finding.finding_id}
        data-severity={finding.severity}
      >
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
            <span
              className={cn(
                "inline-flex shrink-0 items-center gap-1 text-2xs font-medium",
                isBlocking ? "text-error-foreground" : "text-warning-foreground",
              )}
            >
              <span
                className={cn(
                  "size-1.5 shrink-0 rounded-full",
                  isBlocking ? "bg-error" : "bg-warning",
                )}
                aria-hidden="true"
              />
              <span>{isBlocking ? t("红牌阻塞") : t("黄牌建议")}</span>
            </span>
            <span className="font-medium text-foreground">
              <InlineEvidenceMarkdown text={finding.title} />
            </span>
          </div>
          {finding.evidence_url && (
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => handleOpenEvidenceUrl(finding.evidence_url)}
            >
              {t("查看关联证据")}
            </Button>
          )}
        </div>
        {finding.description && (
          <p className="m-0 leading-relaxed text-muted-foreground">
            <InlineEvidenceMarkdown text={finding.description} />
          </p>
        )}
        {(finding.repro_steps?.length ?? 0) > 0 && (
          <div className="flex flex-col gap-1 border-l border-border/70 pl-2.5">
            <span className="text-2xs font-medium text-muted-foreground">
              {t("复现步骤")}
            </span>
            <ol className="m-0 flex list-decimal flex-col gap-1 pl-4 text-xs text-foreground/90">
              {(finding.repro_steps ?? []).map((step, idx) => (
                <li key={`${finding.finding_id}-step-${idx}`}>
                  <InlineEvidenceMarkdown text={step} />
                </li>
              ))}
            </ol>
          </div>
        )}
        {finding.remediation_hint && (
          <div className="border-t border-border/50 pt-1.5 text-xs text-muted-foreground">
            <span className="font-medium text-foreground">{t("修复建议：")}</span>
            <span>
              <InlineEvidenceMarkdown text={finding.remediation_hint} />
            </span>
          </div>
        )}
      </div>
    );
  };

  return (
    <dialog
      ref={dialogRef}
      id="verification-evidence-dialog"
      className="verification-evidence-dialog"
      aria-labelledby="verification-evidence-title"
      data-receipt-id={receipt.receipt_id}
      data-verdict-light={verdict.kind}
      {...{ closedby: "any" }}
    >
      <div className="flex max-h-[88dvh] flex-col bg-card text-card-foreground">
        {/* Sticky L1 Modal Header */}
        <header className="flex flex-col gap-3 border-b border-border bg-card px-5 py-4">
          <div className="flex items-start justify-between gap-3">
            <div className="flex min-w-0 flex-1 flex-col gap-1.5">
              <div className="flex flex-wrap items-center gap-2 text-2xs">
                <span
                  className={cn(
                    "inline-flex items-center gap-1.5 font-medium",
                    verdict.tone === "success"
                      ? "text-success-foreground"
                      : verdict.tone === "warning"
                        ? "text-warning-foreground"
                        : "text-error-foreground",
                  )}
                >
                  <VerdictIcon className="size-3.5 shrink-0" aria-hidden="true" />
                  <span>{verdict.badgeText}</span>
                </span>
                <span className="text-border" aria-hidden="true">
                  ·
                </span>
                <span className="font-mono text-muted-foreground">
                  {receipt.project_slug}
                </span>
                <span className="text-border" aria-hidden="true">
                  ·
                </span>
                <span className="font-mono text-muted-foreground tabular-nums">
                  {t("第 {round}/{max} 轮", {
                    round: metrics.roundIndex,
                    max: metrics.maxRounds,
                  })}
                </span>
              </div>
              <h2
                id="verification-evidence-title"
                className="dialog-title m-0 text-lg font-medium text-foreground"
              >
                {t("完整验货证据包")}
              </h2>
              <p className="verification-modal-summary m-0 text-xs text-muted-foreground">
                <InlineEvidenceMarkdown text={receipt.summary || verdict.headline} />
              </p>
            </div>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="verification-modal-close shrink-0"
              aria-label={t("关闭验货证据包")}
              onClick={() => dialogRef.current?.close()}
            >
              <X className="size-4" aria-hidden="true" />
            </Button>
          </div>

          {/* Flat quantitative strip + section switcher */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 font-mono text-2xs tabular-nums text-muted-foreground">
              <span>
                {t("验收项 {p}/{t}", {
                  p: metrics.acceptancePassed,
                  t: metrics.acceptanceTotal,
                })}
              </span>
              <span className="text-border" aria-hidden="true">
                ·
              </span>
              <span>
                {t("保底项 {p}/{t}", {
                  p: metrics.holdoutPassed,
                  t: metrics.holdoutTotal,
                })}
              </span>
              <span className="text-border" aria-hidden="true">
                ·
              </span>
              <span className={cn(metrics.blockingCount > 0 && "font-medium text-error-foreground")}>
                {t("红牌 {n}", { n: metrics.blockingCount })}
              </span>
              <span className="text-border" aria-hidden="true">
                ·
              </span>
              <span className={cn(metrics.advisoryCount > 0 && "font-medium text-warning-foreground")}>
                {t("黄牌 {n}", { n: metrics.advisoryCount })}
              </span>
              {metrics.unverifiedCount > 0 && (
                <>
                  <span className="text-border" aria-hidden="true">
                    ·
                  </span>
                  <span className="font-medium text-error-foreground">
                    {t("未验证 {n}", { n: metrics.unverifiedCount })}
                  </span>
                </>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label={t("证据包视图切换")}>
              {(
                [
                  { id: "all", label: t("全部概览") },
                  { id: "items", label: t("验货清单 ({n})", { n: metrics.itemCount }) },
                  { id: "findings", label: t("红黄牌 ({n})", { n: allFindings.length }) },
                  {
                    id: "media",
                    label: t("截图与日志 ({n})", {
                      n: screenshots.length + textArtifacts.length,
                    }),
                  },
                ] as const
              ).map((tab) => (
                <Button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={section === tab.id}
                  variant={section === tab.id ? "secondary" : "ghost"}
                  size="xs"
                  className="verification-modal-tab"
                  data-tab-id={tab.id}
                  onClick={() => setSection(tab.id)}
                >
                  {tab.label}
                </Button>
              ))}
            </div>
          </div>
        </header>

        {/* Scrollable L1 Content Body */}
        <div
          ref={bodyRef}
          className="verification-modal-body flex flex-1 flex-col gap-5 overflow-y-auto px-5 py-4"
        >
          {/* Unverified external dependencies banner (if any) */}
          {(receipt.unverified_dependencies?.length ?? 0) > 0 && (
            <section
              className="flex flex-col gap-1.5 border-l-2 border-l-error/75 py-1 pl-3 text-xs"
              aria-label={t("缺失外部依赖")}
            >
              <div className="flex items-center gap-1.5 font-medium text-error-foreground">
                <ShieldAlert className="size-3.5 shrink-0" aria-hidden="true" />
                <span>{t("缺失外部依赖，部分或全部验收未真跑，严禁按绿灯放行")}</span>
              </div>
              <div className="flex flex-wrap items-center gap-2 font-mono text-2xs text-error-foreground">
                {(receipt.unverified_dependencies ?? []).map((dep, idx) => (
                  <span key={dep}>
                    {idx > 0 ? "· " : ""}
                    {dep}
                  </span>
                ))}
              </div>
            </section>
          )}

          {/* Findings Section (Blocking + Advisory) */}
          {showFindings && (
            <section className="verification-findings-section flex flex-col gap-2.5">
              <div className="flex items-center justify-between gap-2">
                <h3 className="m-0 text-sm font-medium text-foreground">
                  {t("红牌与黄牌发现（{count}）", { count: allFindings.length })}
                </h3>
              </div>
              <div className="flex flex-col gap-2.5">
                {allFindings.map(renderFindingCard)}
              </div>
            </section>
          )}

          {section === "findings" && allFindings.length === 0 && (
            <div className="rounded-lg border border-border/80 bg-background/60 px-4 py-6 text-center text-xs text-muted-foreground">
              {t("本轮独立验货未发现红牌或黄牌问题。")}
            </div>
          )}

          {/* Grouped Verification Items Section */}
          {showItems && (
            <section className="verification-items-section flex flex-col gap-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="m-0 text-sm font-medium text-foreground">
                  {t("逐条验货清单（{count}）", { count: metrics.itemCount })}
                </h3>
              </div>
              {itemGroups.length === 0 ? (
                <div className="rounded-lg border border-border/80 bg-background/60 px-4 py-5 text-center text-xs text-muted-foreground">
                  {t("本轮回执暂无逐条验货明细。")}
                </div>
              ) : (
                <div className="flex flex-col gap-3">
                  {itemGroups.map((group) => (
                    <div
                      key={group.source}
                      className="verification-item-group flex flex-col gap-2 rounded-xl border border-border/80 bg-background/45 p-3"
                      data-item-source={group.source}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="text-xs font-medium text-foreground">
                            {group.label}
                          </span>
                          <span className="font-mono text-2xs text-muted-foreground">
                            {group.source}
                          </span>
                        </div>
                        <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                          {t("通过 {p} · 失败 {f} · 未验 {u}", {
                            p: group.passedCount,
                            f: group.failedCount,
                            u: group.unverifiedCount,
                          })}
                        </span>
                      </div>

                      <div className="flex flex-col divide-y divide-border/50 border-t border-border/50">
                        {group.items.map((item) => {
                          const badge = itemStatusBadge(item.status, t);
                          const statusToneClass =
                            badge.variant === "success"
                              ? "text-success-foreground"
                              : badge.variant === "error"
                                ? "text-error-foreground"
                                : badge.variant === "warning"
                                  ? "text-warning-foreground"
                                  : "text-muted-foreground";
                          const dotClass =
                            badge.variant === "success"
                              ? "bg-success"
                              : badge.variant === "error"
                                ? "bg-error"
                                : badge.variant === "warning"
                                  ? "bg-warning"
                                  : "bg-muted-foreground/50";
                          return (
                            <div
                              key={item.item_id}
                              className="verification-item-row flex flex-col gap-1 py-2 text-xs"
                              data-item-id={item.item_id}
                              data-item-status={item.status}
                            >
                              <div className="flex flex-wrap items-start justify-between gap-2">
                                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                                  <span className={cn("inline-flex shrink-0 items-center gap-1 text-2xs font-medium", statusToneClass)}>
                                    <span className={cn("size-1.5 shrink-0 rounded-full", dotClass)} aria-hidden="true" />
                                    <span>{badge.label}</span>
                                  </span>
                                  <span className="font-medium text-foreground">
                                    <InlineEvidenceMarkdown text={item.title} />
                                  </span>
                                  {item.external_dep_name && (
                                    <span className="font-mono text-2xs text-muted-foreground">
                                      {item.external_dep_name}
                                    </span>
                                  )}
                                </div>
                                {item.evidence_url && (
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    size="xs"
                                    className="verification-item-evidence-btn"
                                    onClick={() => handleOpenEvidenceUrl(item.evidence_url)}
                                  >
                                    {t("查看证据")}
                                  </Button>
                                )}
                              </div>
                              {item.evidence_summary && (
                                <p className="m-0 leading-relaxed text-muted-foreground">
                                  <InlineEvidenceMarkdown text={item.evidence_summary} />
                                </p>
                              )}
                              {item.unverified_reason && (
                                <p className="m-0 rounded-md border border-error/25 bg-error-surface/40 px-2 py-1 text-2xs leading-relaxed text-error-foreground">
                                  <InlineEvidenceMarkdown
                                    text={t("未验证原因：{reason}", {
                                      reason: item.unverified_reason,
                                    })}
                                  />
                                </p>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>
          )}

          {/* Screenshot Gallery + On-Demand Redacted Log Preview */}
          {showMedia && (
            <section className="verification-media-section flex flex-col gap-4">
              {/* Screenshots Gallery */}
              <div className="flex flex-col gap-2">
                <div className="flex items-center gap-1.5">
                  <ImageIcon className="size-4 text-muted-foreground" aria-hidden="true" />
                  <h3 className="m-0 text-sm font-medium text-foreground">
                    {t("真实截图画廊（{count}）", { count: screenshots.length })}
                  </h3>
                </div>
                {screenshots.length === 0 ? (
                  <div className="rounded-lg border border-border/75 bg-background/50 px-3.5 py-3 text-xs text-muted-foreground">
                    {t("本轮验货未产生图片截图产物。")}
                  </div>
                ) : (
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {screenshots.map((shot, idx) => (
                      <button
                        key={shot.relpath}
                        type="button"
                        className="verification-screenshot-tile group flex cursor-pointer flex-col overflow-hidden rounded-lg border border-border bg-background text-left transition-colors hover:border-foreground/35 focus-visible:outline-2 focus-visible:outline-ring"
                        data-screenshot-relpath={shot.relpath}
                        onClick={() => setLightboxIndex(idx)}
                      >
                        <div className="relative aspect-video w-full overflow-hidden bg-muted/60">
                          <img
                            src={shot.url}
                            alt={shot.filename}
                            loading="lazy"
                            className="h-full w-full object-cover"
                          />
                          <span className="pointer-events-none absolute right-2 bottom-2 inline-flex items-center gap-1 rounded bg-card/90 px-1.5 py-0.5 text-3xs font-medium text-foreground">
                            <ZoomIn className="size-3" aria-hidden="true" />
                            <span>{t("放大")}</span>
                          </span>
                        </div>
                        <div className="flex items-center justify-between gap-2 px-2.5 py-2 text-2xs">
                          <span className="truncate font-mono text-foreground" title={shot.filename}>
                            {shot.filename}
                          </span>
                          <span className="shrink-0 font-mono text-3xs text-muted-foreground tabular-nums">
                            {formatArtifactBytes(shot.size_bytes)}
                          </span>
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Redacted Text / Log Artifacts */}
              <div className="flex flex-col gap-2">
                <div className="flex items-center gap-1.5">
                  <FileText className="size-4 text-muted-foreground" aria-hidden="true" />
                  <h3 className="m-0 text-sm font-medium text-foreground">
                    {t("脱敏日志与文本产物（{count}）", { count: textArtifacts.length })}
                  </h3>
                </div>
                {textArtifacts.length === 0 ? (
                  <div className="rounded-lg border border-border/75 bg-background/50 px-3.5 py-3 text-xs text-muted-foreground">
                    {t("本轮验货暂无可预览的文本/日志产物。")}
                  </div>
                ) : (
                  <div className="flex flex-col gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {textArtifacts.map((art) => {
                        const isSelected = selectedLogRelpath === art.relpath;
                        return (
                          <Button
                            key={art.relpath}
                            type="button"
                            variant={isSelected ? "secondary" : "outline"}
                            size="xs"
                            className="verification-log-chip font-mono"
                            data-artifact-relpath={art.relpath}
                            aria-pressed={isSelected}
                            onClick={() => void handleLoadTextArtifact(art)}
                          >
                            <FileText className="size-3 shrink-0" aria-hidden="true" />
                            <span>{art.filename}</span>
                            <span className="text-3xs text-muted-foreground">
                              ({formatArtifactBytes(art.size_bytes)})
                            </span>
                          </Button>
                        );
                      })}
                    </div>

                    {activeLogArtifact && (
                      <div
                        className="verification-log-viewer flex flex-col overflow-hidden rounded-lg border border-border bg-background"
                        data-active-log={activeLogArtifact.relpath}
                      >
                        <div className="flex items-center justify-between gap-2 border-b border-border/80 bg-card/80 px-3 py-1.5 text-2xs">
                          <span className="truncate font-mono text-foreground">
                            {activeLogArtifact.filename}
                          </span>
                          <div className="flex shrink-0 items-center gap-1.5">
                            {activeLogContent !== undefined && (
                              <Button
                                type="button"
                                variant="ghost"
                                size="xs"
                                onClick={() => {
                                  void copyTextToClipboard(activeLogContent).then((ok) => {
                                    if (ok) {
                                      setCopiedLog(true);
                                      window.setTimeout(() => setCopiedLog(false), 1800);
                                    }
                                  });
                                }}
                              >
                                <Copy className="size-3" aria-hidden="true" />
                                <span>{copiedLog ? t("已复制") : t("复制")}</span>
                              </Button>
                            )}
                            <Button
                              type="button"
                              variant="ghost"
                              size="xs"
                              onClick={() => setSelectedLogRelpath(null)}
                            >
                              {t("收起")}
                            </Button>
                          </div>
                        </div>
                        {logLoadingUrl === activeLogArtifact.url ? (
                          <div className="px-3 py-4 text-xs text-muted-foreground">
                            {t("正在加载脱敏日志…")}
                          </div>
                        ) : logError ? (
                          <div className="px-3 py-3 text-xs text-error-foreground">
                            {logError}
                          </div>
                        ) : (
                          <pre className="m-0 max-h-64 overflow-auto p-3 font-mono text-2xs leading-relaxed text-foreground whitespace-pre-wrap break-words">
                            {activeLogContent ?? ""}
                          </pre>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </section>
          )}

          {/* L2 Bottom Collapsible Technical Audit Metadata (Collapsed by default) */}
          <details
            className="dialog-disclosure verification-l2-audit mt-1"
            data-l2-audit="true"
          >
            <summary className="verification-l2-audit-summary select-none">
              {t("L2 技术审计元数据（默认折叠）")}
            </summary>
            <div className="dialog-disclosure-body">
              <dl className="m-0 grid grid-cols-1 gap-x-4 gap-y-2 text-2xs sm:grid-cols-2">
                <div className="flex flex-col gap-0.5">
                  <dt className="text-3xs text-muted-foreground">run_id</dt>
                  <dd className="m-0 break-all font-mono text-foreground">{receipt.run_id}</dd>
                </div>
                <div className="flex flex-col gap-0.5">
                  <dt className="text-3xs text-muted-foreground">receipt_id</dt>
                  <dd className="m-0 break-all font-mono text-foreground">{receipt.receipt_id}</dd>
                </div>
                <div className="flex flex-col gap-0.5">
                  <dt className="text-3xs text-muted-foreground">receipt_sha256</dt>
                  <dd className="m-0 break-all font-mono text-foreground">
                    {receipt.receipt_sha256}
                  </dd>
                </div>
                <div className="flex flex-col gap-0.5">
                  <dt className="text-3xs text-muted-foreground">manifest_sha256</dt>
                  <dd className="m-0 break-all font-mono text-foreground">
                    {receipt.holdout_manifest_sha256 || "—"}
                  </dd>
                </div>
                <div className="flex flex-col gap-0.5">
                  <dt className="text-3xs text-muted-foreground">acceptance_spec_hash</dt>
                  <dd className="m-0 break-all font-mono text-foreground">
                    {receipt.spec_sha256 || "—"}
                  </dd>
                </div>
                <div className="flex flex-col gap-0.5">
                  <dt className="text-3xs text-muted-foreground">isolation_level</dt>
                  <dd className="m-0 font-mono text-foreground">
                    {isolationLabel(receipt.isolation_mode, t)}
                  </dd>
                </div>
                <div className="flex flex-col gap-0.5">
                  <dt className="text-3xs text-muted-foreground">duration</dt>
                  <dd className="m-0 font-mono text-foreground">
                    {formatDurationMs(receipt.duration_ms)}
                  </dd>
                </div>
                <div className="flex flex-col gap-0.5">
                  <dt className="text-3xs text-muted-foreground">created_at</dt>
                  <dd className="m-0 font-mono text-foreground">{receipt.created_at}</dd>
                </div>
              </dl>
            </div>
          </details>
        </div>

        {/* In-dialog Screenshot Lightbox Overlay (lives in the same top layer) */}
        {activeLightboxShot && (
          <div
            className="verification-screenshot-lightbox fixed inset-0 z-50 flex flex-col items-center justify-center gap-3 bg-background/95 p-4"
            role="region"
            aria-label={t("截图放大预览：{name}", { name: activeLightboxShot.filename })}
            data-lightbox-open="true"
          >
            <div className="flex w-full max-w-5xl items-center justify-between gap-3 rounded-lg border border-border bg-card px-3.5 py-2 text-xs">
              <div className="flex min-w-0 items-center gap-2">
                <span className="truncate font-mono font-medium text-foreground">
                  {activeLightboxShot.filename}
                </span>
                <span className="shrink-0 font-mono text-3xs text-muted-foreground tabular-nums">
                  {(lightboxIndex ?? 0) + 1}/{screenshots.length} ·{" "}
                  {formatArtifactBytes(activeLightboxShot.size_bytes)}
                </span>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                {screenshots.length > 1 && (
                  <>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      className="verification-lightbox-prev"
                      aria-label={t("上一张截图")}
                      onClick={() =>
                        setLightboxIndex((cur) =>
                          cur === null
                            ? 0
                            : (cur - 1 + screenshots.length) % screenshots.length,
                        )
                      }
                    >
                      <ChevronLeft className="size-3.5" aria-hidden="true" />
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      className="verification-lightbox-next"
                      aria-label={t("下一张截图")}
                      onClick={() =>
                        setLightboxIndex((cur) =>
                          cur === null ? 0 : (cur + 1) % screenshots.length,
                        )
                      }
                    >
                      <ChevronRight className="size-3.5" aria-hidden="true" />
                    </Button>
                  </>
                )}
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  className="verification-lightbox-close"
                  onClick={() => setLightboxIndex(null)}
                >
                  <X className="size-3.5" aria-hidden="true" />
                  <span>{t("退出放大")}</span>
                </Button>
              </div>
            </div>
            <div className="flex max-h-[76dvh] w-full max-w-5xl flex-1 items-center justify-center overflow-auto rounded-xl border border-border bg-card p-3">
              <img
                src={activeLightboxShot.url}
                alt={activeLightboxShot.filename}
                className="max-h-[72dvh] max-w-full rounded-md object-contain"
              />
            </div>
          </div>
        )}
      </div>
    </dialog>
  );
}

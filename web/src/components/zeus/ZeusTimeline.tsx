import {
  AlertCircle,
  ArrowDown,
  ChevronDown,
  ChevronRight,
  Clock,
  FolderGit2,
  History,
  RotateCcw,
  Scale,
  Sparkles,
  Wrench,
} from "lucide-react";
import type { Dispatch, RefObject, SetStateAction } from "react";

import type {
  EscalationView,
  VerificationReceiptView,
  ZeusQueuedMessageView,
  ZeusThreadDetailResponse,
  ZeusTurnStatus,
} from "../../api/zeusClient";
import { useT } from "../../i18n";
import { cn } from "../../lib/cn";
import {
  cleanEscalationDumpFromMessage,
  resolveEscalationDisplay,
  resolveFourAgentHeadline,
} from "../../lib/escalationDisplay";
import type { View } from "../../lib/labels";
import type { ProjectRailMeta } from "../../lib/projectRailState";
import { isStopLossEscalation, parseStopLossSummary } from "../../lib/stopLossCard";
import type { ZeusTrustFlowData } from "../../lib/useZeusTrustFlow";
import {
  matchLatestReceiptForRunIds,
  mergeDelegationRunIds,
  planChapterReceiptOwnership,
  resolveHandoffExecutionViewModel,
  selectActiveProjectionForDelegation,
} from "../../lib/verificationTrustFlow";
import type { AppRoute } from "../../state/routes";
import {
  EscalationLiveProgressStrip,
  isDelegationActivelyRunning,
} from "../EscalationLiveProgressStrip";
import { EscalationRulingCard } from "../EscalationRulingCard";
import { InlineCodeText } from "../InlineCodeText";
import { MarkdownContent } from "../MarkdownContent";
import { OlympusMark } from "../OlympusMark";
import { ToolCallDisclosure } from "../ToolCallDisclosure";
import { VerificationReceiptCard } from "../VerificationReceiptCard";
import { ZeusHandoffExecutionCard } from "../ZeusHandoffExecutionCard";
import { UiBadge } from "../ui/badge";
import { Button } from "../ui/button";
import { StatusDot } from "../ui/status-dot";
import {
  chapterDisplayTitle,
  formatAttachmentBytes,
  formatChapterDate,
  nyxProvenanceForMessage,
} from "./helpers";
import type { LightboxAttachment, TimelineItem } from "./types";
import { parseMessageCitations } from "../../lib/citation";
import { MessageCitationChip } from "./AssistantCitationChip";
import {
  AssistantSelectionToolbar,
  type TextSelectionPayload,
} from "./AssistantSelectionToolbar";
import { ZeusDelegationCard } from "./ZeusDelegationCard";
import { MessageCopyButton } from "./ZeusMessageCopyButton";

export interface RenderedChapterEntry {
  chapter: ZeusThreadDetailResponse;
  items: TimelineItem[];
}

export interface ZeusTimelineProps {
  timelineScrollRef: RefObject<HTMLDivElement | null>;
  endRef: RefObject<HTMLDivElement | null>;
  hasVisibleDock: boolean;
  isFocusedHistorical: boolean;
  activeChapterTitle: string;
  hiddenChapterCount: number;
  detailError: string | null;
  targetThreadId: string | null;
  renderedChapters: RenderedChapterEntry[];
  trustFlow: ZeusTrustFlowData;
  highlightedMessageId: string | null;
  expandedDigests: Record<string, boolean>;
  dockExpanded: boolean;
  activeDockEscalation: EscalationView | null;
  isTurnRunning: boolean;
  isActiveTurnRunning: boolean;
  activeTurn: ZeusTurnStatus | null;
  queuedForThread: ZeusQueuedMessageView[];
  showScrollToEnd: boolean;
  hasActivePopovers: boolean;
  onTimelineScroll: () => void;
  onCancelScrollingToEnd: () => void;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onLoadEarlierChapters: () => void;
  onOpenProjectRail: (slug: string, meta?: ProjectRailMeta) => void;
  onOpenLightbox: (attachment: LightboxAttachment) => void;
  onSetExpandedDigests: Dispatch<SetStateAction<Record<string, boolean>>>;
  onNavigateRun: (runId: string, view?: View) => void;
  onOpenEvidenceBundle: (receipt: VerificationReceiptView) => void;
  onFocusEscalationDock: (escalationId?: string) => void;
  onEscalationResolved: (resolved?: EscalationView) => void;
  onOpenNyxRef: (ref: string) => void;
  onDiscussEscalationInChat: (escalation: EscalationView) => void;
  onRetryFailedTurn: () => void;
  onScrollToTimelineEnd: (behavior?: ScrollBehavior) => void;
  onQuoteToComposer: (payload: TextSelectionPayload) => void;
  onAskInSideChat: (payload: TextSelectionPayload) => void;
  onFocusMessage: (messageId: string) => void;
}

export function ZeusTimeline({
  timelineScrollRef,
  endRef,
  hasVisibleDock,
  isFocusedHistorical,
  activeChapterTitle,
  hiddenChapterCount,
  detailError,
  targetThreadId,
  renderedChapters,
  trustFlow,
  highlightedMessageId,
  expandedDigests,
  dockExpanded,
  activeDockEscalation,
  isTurnRunning,
  isActiveTurnRunning,
  activeTurn,
  queuedForThread,
  showScrollToEnd,
  hasActivePopovers,
  onTimelineScroll,
  onCancelScrollingToEnd,
  onNavigate,
  onLoadEarlierChapters,
  onOpenProjectRail,
  onOpenLightbox,
  onSetExpandedDigests,
  onNavigateRun,
  onOpenEvidenceBundle,
  onFocusEscalationDock,
  onEscalationResolved,
  onOpenNyxRef,
  onDiscussEscalationInChat,
  onRetryFailedTurn,
  onScrollToTimelineEnd,
  onQuoteToComposer,
  onAskInSideChat,
  onFocusMessage,
}: ZeusTimelineProps) {
  const t = useT();

  const chapterSessionIds = new Set<string>(
    [
      targetThreadId,
      ...renderedChapters.map((entry) => entry.chapter.thread.thread_id),
    ]
      .map((id) => (id ?? "").trim())
      .filter(Boolean),
  );
  const receiptOwnership = planChapterReceiptOwnership(
    renderedChapters.map((entry) => entry.chapter),
    trustFlow.receiptsByProject,
    2,
    {
      currentSessionId: targetThreadId,
      matchedRunIdsByDelegation: trustFlow.matchedRunIdsByDelegation,
    },
  );

  return (
    /* ── Continuous Zeus Conversation Timeline ── */
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
      <AssistantSelectionToolbar
        containerRef={timelineScrollRef}
        onQuoteToComposer={onQuoteToComposer}
        onAskInSideChat={onAskInSideChat}
      />
      <div
        ref={timelineScrollRef}
        id="zeus-timeline"
        onScroll={onTimelineScroll}
        onWheel={onCancelScrollingToEnd}
        onTouchMove={onCancelScrollingToEnd}
        onPointerDown={onCancelScrollingToEnd}
        className={cn(
          "flex-1 overflow-y-auto px-4 pt-6 sm:px-6",
          hasVisibleDock ? "pb-12" : "pb-8",
        )}
      >
        <div className="mx-auto flex w-full max-w-[var(--chat-content-max-width)] flex-col gap-5">
          {isFocusedHistorical && (
            <div className="flex items-center justify-between gap-2 rounded-xl border border-primary/25 bg-primary/[0.06] px-3.5 py-2 text-xs text-foreground">
              <span className="inline-flex items-center gap-2">
                <History className="size-3.5 text-primary" />
                <span>
                  {t("正在查看历史章节")}：<strong>{activeChapterTitle}</strong>
                </span>
              </span>
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => onNavigate({ kind: "zeus" })}
              >
                {t("返回连续主流")}
              </Button>
            </div>
          )}

          {hiddenChapterCount > 0 && (
            <div className="flex justify-center">
              <Button
                type="button"
                id="zeus-load-earlier-chapters"
                variant="outline"
                size="xs"
                className="rounded-full text-muted-foreground hover:text-foreground"
                onClick={onLoadEarlierChapters}
              >
                <History className="size-3" />
                <span>
                  {t("展开更早 {count} 段记忆章节", { count: hiddenChapterCount })}
                </span>
              </Button>
            </div>
          )}

          {detailError && (
            <div
              className="flex items-start gap-2 rounded-xl border border-error/30 bg-error-surface px-3.5 py-2.5 text-xs text-error-foreground"
              role="alert"
            >
              <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
              <span>{detailError}</span>
            </div>
          )}

          {renderedChapters.map(({ chapter, items }, chapterIdx) => {
            const displayTitle = chapterDisplayTitle(chapter, t("对话片段"));
            const showDivider =
              renderedChapters.length > 1 ||
              chapter.thread.title.trim().toLowerCase() !== "zeus";
            const escalationOwnsHandoffCard = new Set<string>();
            for (const esc of chapter.escalations ?? []) {
              if (
                esc.delegation_id &&
                (esc.status === "user_resolved" || esc.status === "applied")
              ) {
                const linked = (chapter.delegations ?? []).find(
                  (d) => d.delegation_id === esc.delegation_id,
                );
                const hasNewerPending = (chapter.escalations ?? []).some(
                  (other) =>
                    other.delegation_id === esc.delegation_id &&
                    other.escalation_id !== esc.escalation_id &&
                    other.status === "awaiting_user",
                );
                if (isDelegationActivelyRunning(linked) && !hasNewerPending) {
                  escalationOwnsHandoffCard.add(esc.delegation_id);
                }
              }
            }
            const chapterDeliveryReceipts =
              receiptOwnership.deliveryReceiptsByChapterIdx.get(chapterIdx) ?? [];
            const chapterUnattached =
              receiptOwnership.unattachedReceiptsByChapterIdx.get(chapterIdx) ?? [];
            return (
              <section
                key={chapter.thread.thread_id}
                data-chapter-id={chapter.thread.thread_id}
                className="flex flex-col gap-4"
              >
                {showDivider && (
                  <div className="flex items-center gap-3 py-1">
                    <div className="h-px flex-1 bg-border/80" />
                    <span className="inline-flex max-w-[80%] items-center gap-1.5 rounded-full border border-border/80 bg-card px-3 py-0.5 text-2xs text-muted-foreground">
                      <span className="shrink-0 font-mono text-3xs">
                        {formatChapterDate(chapter.thread.created_at)}
                      </span>
                      <span className="shrink-0">·</span>
                      <span className="truncate font-medium text-foreground/85">
                        {displayTitle}
                      </span>
                      {chapterIdx === renderedChapters.length - 1 &&
                        renderedChapters.length > 1 && (
                          <UiBadge
                            size="sm"
                            variant="outline"
                            className="ml-0.5 shrink-0 border-primary/35 text-primary"
                          >
                            {t("当前阶段")}
                          </UiBadge>
                        )}
                    </span>
                    <div className="h-px flex-1 bg-border/80" />
                  </div>
                )}

                {items.length === 0 &&
                  chapterIdx === renderedChapters.length - 1 &&
                  renderedChapters.length > 1 && (
                    <div className="rounded-xl border border-dashed border-border/80 bg-card/50 px-4 py-3 text-center text-xs text-muted-foreground">
                      {t("已完成上下文交接，可直接在下方继续对话。")}
                    </div>
                  )}

                {items.map((item) => {
                  const chapterHasEscalations = items.some(
                    (entry) => entry.kind === "escalation",
                  );
                  if (item.kind === "message") {
                    const msg = item.data;
                    const isUser = msg.role === "user";
                    const provenance = !isUser ? nyxProvenanceForMessage(msg) : null;

                    if (isUser) {
                      const isHighlighted = highlightedMessageId === msg.message_id;
                      const parsedUserMsg = parseMessageCitations(msg.content);
                      return (
                        <article
                          key={msg.message_id}
                          data-message-id={msg.message_id}
                          data-role="user"
                          data-highlighted={isHighlighted ? "true" : undefined}
                          className="group/msg flex flex-col items-end gap-1"
                        >
                          <div className="flex items-center gap-1.5">
                            {msg.content.trim() && (
                              <MessageCopyButton
                                messageId={msg.message_id}
                                text={msg.content}
                              />
                            )}
                            {msg.project_slug && (
                              <button
                                type="button"
                                data-msg-project-pill={msg.project_slug}
                                onClick={() =>
                                  onOpenProjectRail(msg.project_slug!, { autoPulled: false })
                                }
                                className="inline-flex cursor-pointer items-center gap-1 rounded-full bg-secondary/70 px-2 py-0.5 font-mono text-3xs text-muted-foreground/85 transition-colors hover:bg-primary/10 hover:text-primary"
                                title={t("在右侧查看该项目历史问答")}
                              >
                                <span>#{msg.project_slug}</span>
                              </button>
                            )}
                          </div>
                          <div
                            className={cn(
                              "max-w-[80%] rounded-2xl border border-border/45 bg-message px-4 py-2.5 text-sm leading-[1.7] text-message-foreground transition-[background-color,border-color,box-shadow] duration-150",
                              isHighlighted && "bg-primary/[0.08] ring-2 ring-primary/65",
                            )}
                          >
                            {(msg.attachments?.length ?? 0) > 0 && (
                              <div
                                data-zeus-message-attachments={msg.message_id}
                                className={cn(
                                  "flex flex-wrap gap-2",
                                  msg.content.trim() && "mb-2",
                                )}
                              >
                                {msg.attachments!.map((att) => (
                                  <button
                                    key={att.attachment_id}
                                    type="button"
                                    data-message-attachment={att.attachment_id}
                                    title={`${att.name} (${formatAttachmentBytes(att.size_bytes)})`}
                                    aria-label={`${t("查看图片")}: ${att.name}`}
                                    onClick={() =>
                                      onOpenLightbox({
                                        url: att.url,
                                        name: att.name,
                                        mimeType: att.mime_type,
                                        sizeBytes: att.size_bytes,
                                      })
                                    }
                                    className="group relative cursor-zoom-in overflow-hidden rounded-lg border border-border/70 bg-background/60 motion-safe:transition-[scale] duration-150 motion-safe:hover:scale-[1.01] focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                  >
                                    <img
                                      src={att.url}
                                      alt={att.name}
                                      loading="lazy"
                                      className={cn(
                                        "media-inner-outline block object-cover",
                                        msg.attachments!.length === 1
                                          ? "max-h-52 max-w-[260px]"
                                          : "size-24 sm:size-28",
                                      )}
                                    />
                                  </button>
                                ))}
                              </div>
                            )}
                            {parsedUserMsg.citations.length > 0 && (
                              <div
                                className={cn(
                                  "flex flex-col gap-1.5",
                                  parsedUserMsg.body.trim() && "mb-2",
                                )}
                              >
                                {parsedUserMsg.citations.map((cite, idx) => (
                                  <MessageCitationChip
                                    key={`${msg.message_id}-cite-${idx}`}
                                    citation={cite}
                                    onFocusMessage={onFocusMessage}
                                  />
                                ))}
                              </div>
                            )}
                            {parsedUserMsg.body.trim() && (
                              <div className="whitespace-pre-wrap break-words">
                                {parsedUserMsg.body}
                              </div>
                            )}
                          </div>
                        </article>
                      );
                    }

                    const modelMeta =
                      typeof msg.metadata?.model === "string" && msg.metadata.model.trim()
                        ? msg.metadata.model.trim()
                        : null;
                    const isHighlighted = highlightedMessageId === msg.message_id;
                    const renderedAssistantMarkdown = cleanEscalationDumpFromMessage(
                      msg.content,
                      chapterHasEscalations,
                    );

                    return (
                      <article
                        key={msg.message_id}
                        data-message-id={msg.message_id}
                        data-role={msg.role}
                        data-highlighted={isHighlighted ? "true" : undefined}
                        className={cn(
                          "group/msg -mx-2 flex min-w-0 flex-col gap-2 rounded-xl px-2 py-1.5 transition-[background-color,box-shadow] duration-150",
                          isHighlighted && "bg-primary/[0.07] ring-2 ring-primary/55",
                        )}
                      >
                        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                          <OlympusMark size={16} />
                          <span className="font-display font-medium text-foreground">
                            Zeus
                          </span>
                          {msg.project_slug && (
                            <button
                              type="button"
                              data-msg-project-pill={msg.project_slug}
                              onClick={() =>
                                onOpenProjectRail(msg.project_slug!, { autoPulled: false })
                              }
                              className="inline-flex cursor-pointer items-center gap-1 rounded-full bg-secondary/70 px-2 py-0.5 font-mono text-3xs text-muted-foreground/85 transition-colors hover:bg-primary/10 hover:text-primary"
                              title={t("在右侧查看该项目历史问答")}
                            >
                              <span>#{msg.project_slug}</span>
                            </button>
                          )}
                          {modelMeta && (
                            <span className="font-mono text-2xs text-muted-foreground">
                              {modelMeta}
                            </span>
                          )}
                          {renderedAssistantMarkdown.trim() && (
                            <div className="ml-auto">
                              <MessageCopyButton
                                messageId={msg.message_id}
                                text={renderedAssistantMarkdown}
                              />
                            </div>
                          )}
                        </div>

                        <div className="zeus-assistant-text min-w-0 pl-6 text-sm leading-[1.7] break-words text-foreground">
                          <MarkdownContent content={renderedAssistantMarkdown} />
                        </div>

                        {msg.tool_calls && msg.tool_calls.length > 0 && (
                          <details className="group ml-6 rounded-xl border border-border/80 bg-card/70">
                            <summary className="zeus-tool-summary flex cursor-pointer list-none items-center gap-1.5 px-3 py-1.5 text-xs text-muted-foreground select-none hover:text-foreground [&::-webkit-details-marker]:hidden">
                              <ChevronRight className="size-3.5 transition-transform duration-150 group-open:rotate-90" />
                              <Wrench className="size-3" />
                              <span>
                                {t("工具调用（{count}）", { count: msg.tool_calls.length })}
                              </span>
                            </summary>
                            <ul className="m-0 flex list-none flex-col gap-1.5 border-t border-border/70 px-2.5 py-2">
                              {msg.tool_calls.map((call, idx) => (
                                <ToolCallDisclosure key={idx} call={call} index={idx} />
                              ))}
                            </ul>
                          </details>
                        )}

                        {provenance && (
                          <div className="zeus-nyx-provenance ml-6 inline-flex w-fit items-center gap-2 rounded-lg border border-border/80 bg-secondary/50 px-2.5 py-1 text-2xs text-muted-foreground">
                            <Sparkles className="size-3 text-primary" />
                            <span>
                              {provenance === "update"
                                ? t("已更新全局上下文")
                                : t("已参考 Nyx 上下文")}
                            </span>
                            <button
                              type="button"
                              className="cursor-pointer font-medium text-primary hover:underline"
                              onClick={() => onNavigate({ kind: "context" })}
                            >
                              {t("查看便签")}
                            </button>
                          </div>
                        )}
                      </article>
                    );
                  }

                  if (item.kind === "digest") {
                    const dig = item.data;
                    const isExpanded = Boolean(expandedDigests[dig.digest_id]);
                    const triggerLabel =
                      dig.trigger === "idle_auto"
                        ? t("闲置自动提炼要点")
                        : dig.trigger === "gap_auto"
                          ? t("续聊前自动提炼要点")
                          : t("阶段要点归档");
                    const projectKeys = Object.keys(dig.project_highlights ?? {});
                    return (
                      <div
                        key={dig.digest_id}
                        data-digest-id={dig.digest_id}
                        className="my-2 border-y border-border/55 py-2.5 text-xs"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2 text-muted-foreground">
                            <Clock className="size-3.5 shrink-0 text-muted-foreground/75" />
                            <span className="font-medium text-foreground/85">{triggerLabel}</span>
                            <span className="font-mono text-3xs text-muted-foreground/75">
                              gen#{dig.generation} · {dig.message_count} {t("条对话")}
                            </span>
                          </div>
                          <button
                            type="button"
                            className="inline-flex cursor-pointer items-center gap-1 text-2xs font-medium text-muted-foreground transition-colors hover:text-primary"
                            onClick={() =>
                              onSetExpandedDigests((prev) => ({
                                ...prev,
                                [dig.digest_id]: !prev[dig.digest_id],
                              }))
                            }
                          >
                            <span>{isExpanded ? t("收起要点") : t("展开要点")}</span>
                            {isExpanded ? (
                              <ChevronDown className="size-3" />
                            ) : (
                              <ChevronRight className="size-3" />
                            )}
                          </button>
                        </div>
                        {isExpanded && (
                          <div className="mt-2.5 flex flex-col gap-2 border-t border-border/70 pt-2 text-2xs leading-relaxed text-muted-foreground">
                            {(dig.decisions?.length ?? 0) > 0 && (
                              <div>
                                <div className="font-medium text-foreground">
                                  {t("核心结论")}
                                </div>
                                <ul className="m-0 mt-1 list-disc pl-4">
                                  {dig.decisions!.map((d, idx) => (
                                    <li key={idx}>{d}</li>
                                  ))}
                                </ul>
                              </div>
                            )}
                            {projectKeys.length > 0 && (
                              <div>
                                <div className="font-medium text-foreground">
                                  {t("分项目要点")}
                                </div>
                                <div className="mt-1 flex flex-col gap-1">
                                  {projectKeys.map((slug) => (
                                    <div key={slug} className="flex items-start gap-1.5">
                                      <button
                                        type="button"
                                        className="shrink-0 cursor-pointer font-mono text-primary hover:underline"
                                        onClick={() =>
                                          onOpenProjectRail(slug, { autoPulled: false })
                                        }
                                      >
                                        #{slug}
                                      </button>
                                      <span>
                                        {(dig.project_highlights?.[slug] ?? []).join(" / ")}
                                      </span>
                                    </div>
                                  ))}
                                </div>
                              </div>
                            )}
                            {(dig.open_loops?.length ?? 0) > 0 && (
                              <div>
                                <div className="font-medium text-foreground">
                                  {t("待跟进事项")}
                                </div>
                                <ul className="m-0 mt-1 list-disc pl-4">
                                  {dig.open_loops!.map((loop, idx) => (
                                    <li key={idx}>{loop}</li>
                                  ))}
                                </ul>
                              </div>
                            )}
                            {(!dig.decisions || dig.decisions.length === 0) &&
                              projectKeys.length === 0 &&
                              (!dig.open_loops || dig.open_loops.length === 0) && (
                                <MarkdownContent content={dig.summary_markdown} compact />
                              )}
                          </div>
                        )}
                      </div>
                    );
                  }

                  if (item.kind === "delegation") {
                    const del = item.data;
                    const matchedReceipt =
                      receiptOwnership.receiptByDelegationId.get(del.delegation_id) ?? null;
                    return (
                      <ZeusDelegationCard
                        key={del.delegation_id}
                        delegation={del}
                        trustFlow={trustFlow}
                        chapterSessionIds={chapterSessionIds}
                        matchedReceipt={matchedReceipt}
                        escalationOwnsHandoffCard={escalationOwnsHandoffCard.has(
                          del.delegation_id,
                        )}
                        onNavigateRun={onNavigateRun}
                        onOpenProjectRuns={(slug) =>
                          onNavigate({ kind: "runs", projectSlug: slug })
                        }
                        onOpenEvidenceBundle={onOpenEvidenceBundle}
                      />
                    );
                  }

                  const isActionableEsc =
                    item.data.scope === "user_inbox" &&
                    item.data.status === "awaiting_user";

                  if (isActionableEsc) {
                    const escDisplay = resolveEscalationDisplay(
                      item.data.question_summary,
                      item.data.raw_error,
                    );
                    const escStopLoss = isStopLossEscalation(item.data)
                      ? parseStopLossSummary(item.data)
                      : null;
                    const escHeadline =
                      item.data.pause_kind === "four_agent_spec_ruling" &&
                      item.data.spec_preview
                        ? resolveFourAgentHeadline(
                            {
                              headline: escDisplay.headline,
                              goalSummary: item.data.spec_preview.goal_summary,
                              projectSlug: item.data.project_slug,
                              decisionForkCount:
                                item.data.spec_preview.decision_forks?.length ?? 0,
                            },
                            t,
                          )
                        : escStopLoss
                          ? escStopLoss.failureSummary
                            ? t("独立验货已触发 {max} 轮止损（已耗 {used}/{max} 轮）：{detail}", {
                                used: escStopLoss.consumedRounds,
                                max: escStopLoss.maxRounds,
                                detail: escStopLoss.failureSummary,
                              })
                            : t("独立验货已触发 {max} 轮止损（已耗 {used}/{max} 轮），请裁决下一步", {
                                used: escStopLoss.consumedRounds,
                                max: escStopLoss.maxRounds,
                              })
                          : escDisplay.headline;
                    const isFocusedInDock =
                      dockExpanded &&
                      activeDockEscalation?.escalation_id === item.data.escalation_id;
                    return (
                      <div
                        key={item.data.escalation_id}
                        className={cn(
                          "esc-timeline-anchor ml-0 grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2.5 gap-y-1.5 rounded-xl border px-3.5 py-2.5 text-xs transition-colors sm:ml-6 sm:flex sm:items-center sm:justify-between",
                          isFocusedInDock
                            ? escStopLoss
                              ? "border-error/45 bg-error-surface/45"
                              : "border-warning/45 bg-warning-surface/45"
                            : "border-border bg-card/90 hover:border-warning/40",
                        )}
                        data-escalation-id={item.data.escalation_id}
                        data-status={item.data.status}
                        data-dock-active={isFocusedInDock ? "true" : "false"}
                      >
                        <div className="flex min-w-0 items-center gap-1.5 sm:shrink-0">
                          <UiBadge
                            variant={escStopLoss ? "error" : "warning"}
                            size="sm"
                            className="shrink-0"
                          >
                            <Scale className="size-3" aria-hidden="true" />
                            <span>
                              {escStopLoss
                                ? t("验证止损 · 已耗 {used}/{max} 轮", {
                                    used: escStopLoss.consumedRounds,
                                    max: escStopLoss.maxRounds,
                                  })
                                : t("待裁决")}
                            </span>
                          </UiBadge>
                          {item.data.project_slug && (
                            <UiBadge variant="secondary" size="sm" className="shrink-0 font-mono">
                              {item.data.project_slug}
                            </UiBadge>
                          )}
                        </div>
                        <span className="col-span-2 min-w-0 break-words [overflow-wrap:anywhere] font-medium leading-relaxed text-foreground sm:order-2 sm:col-span-1 sm:flex-1">
                          <InlineCodeText text={escHeadline} />
                        </span>
                        <div className="col-start-2 row-start-1 shrink-0 sm:order-3">
                          {isFocusedInDock ? (
                            <span className="text-2xs font-medium text-warning-foreground">
                              {t("已在下方裁决台展开")}
                            </span>
                          ) : (
                            <Button
                              type="button"
                              variant="outline"
                              size="xs"
                              className="esc-anchor-open"
                              onClick={() => onFocusEscalationDock(item.data.escalation_id)}
                            >
                              {t("在下方裁决台处理")}
                            </Button>
                          )}
                        </div>
                      </div>
                    );
                  }

                  const linkedDelegation = item.data.delegation_id
                    ? (chapter.delegations ?? []).find(
                        (d) => d.delegation_id === item.data.delegation_id,
                      ) ?? null
                    : null;
                  const delegationHasNewerPending = Boolean(
                    item.data.delegation_id &&
                      (chapter.escalations ?? []).some(
                        (other) =>
                          other.delegation_id === item.data.delegation_id &&
                          other.escalation_id !== item.data.escalation_id &&
                          other.status === "awaiting_user",
                      ),
                  );
                  const latestResolvedForDelegationId = item.data.delegation_id
                    ? [...(chapter.escalations ?? [])]
                        .reverse()
                        .find(
                          (other) =>
                            other.delegation_id === item.data.delegation_id &&
                            (other.status === "user_resolved" || other.status === "applied"),
                        )?.escalation_id ?? null
                    : null;
                  const showLiveProgressStrip =
                    (item.data.status === "user_resolved" || item.data.status === "applied") &&
                    item.data.escalation_id === latestResolvedForDelegationId &&
                    isDelegationActivelyRunning(linkedDelegation) &&
                    !delegationHasNewerPending;

                  const linkedResolvedRunIds = mergeDelegationRunIds(
                    linkedDelegation?.dispatched_run_ids,
                    linkedDelegation
                      ? trustFlow.matchedRunIdsByDelegation[linkedDelegation.delegation_id]
                      : undefined,
                  );
                  const escProjection = selectActiveProjectionForDelegation(
                    linkedResolvedRunIds,
                    item.data.run_id,
                    trustFlow.projectionsByRunId,
                  );
                  const escProjectSlug =
                    item.data.project_slug || linkedDelegation?.project_slug || null;
                  const escProjectReceipts = escProjectSlug
                    ? trustFlow.receiptsByProject[escProjectSlug] ?? []
                    : [];
                  const escExplicitRunIds = [
                    ...(linkedDelegation?.dispatched_run_ids ?? []),
                    ...(item.data.run_id ? [item.data.run_id] : []),
                  ];
                  const escLatestReceipt = matchLatestReceiptForRunIds(
                    escProjectReceipts,
                    escExplicitRunIds,
                    linkedDelegation?.delegation_id ?? item.data.delegation_id,
                    {
                      heuristicRunIds: linkedDelegation
                        ? trustFlow.matchedRunIdsByDelegation[linkedDelegation.delegation_id]
                        : undefined,
                      minReceiptCreatedAt: linkedDelegation?.created_at ?? item.data.created_at,
                      allowedSessionIds: chapterSessionIds,
                    },
                  );
                  const escOwnedReceipt =
                    receiptOwnership.receiptByEscalationId.get(item.data.escalation_id) ?? null;
                  const escHandoffVm = resolveHandoffExecutionViewModel({
                    delegation: linkedDelegation,
                    escalation: item.data,
                    projection: escProjection,
                    latestReceipt: escLatestReceipt,
                    t,
                  });
                  const showEscReceiptInline = escOwnedReceipt !== null;

                  return (
                    <div
                      key={item.data.escalation_id}
                      className="ml-0 flex flex-col gap-2 sm:ml-6"
                    >
                      <EscalationRulingCard
                        escalation={item.data}
                        onResolved={onEscalationResolved}
                        onConflictRefresh={onEscalationResolved}
                        onNavigateRun={onNavigateRun}
                        onOpenNyxDoc={onOpenNyxRef}
                        onDiscussInChat={onDiscussEscalationInChat}
                      />
                      {showLiveProgressStrip &&
                        (escHandoffVm.isHermesFlow ? (
                          <ZeusHandoffExecutionCard
                            delegation={linkedDelegation}
                            escalation={item.data}
                            projection={escProjection}
                            latestReceipt={escLatestReceipt}
                            resolvedRunIds={linkedResolvedRunIds}
                            onOpenRun={onNavigateRun}
                            onOpenRuns={(slug) =>
                              onNavigate({ kind: "runs", projectSlug: slug })
                            }
                          />
                        ) : (
                          <EscalationLiveProgressStrip
                            delegation={linkedDelegation}
                            escalation={item.data}
                          />
                        ))}
                      {showEscReceiptInline && escOwnedReceipt && (
                        <VerificationReceiptCard
                          receipt={escOwnedReceipt}
                          onOpenEvidenceBundle={onOpenEvidenceBundle}
                        />
                      )}
                    </div>
                  );
                })}

                {(chapterDeliveryReceipts.length > 0 || chapterUnattached.length > 0) && (
                  <div
                    className="ml-0 flex flex-col gap-2.5 sm:ml-6"
                    data-receipt-slot={
                      chapterDeliveryReceipts.length > 0 ? "delivery-turn" : "unattached"
                    }
                  >
                    {chapterDeliveryReceipts.map((receipt) => (
                      <VerificationReceiptCard
                        key={receipt.receipt_id}
                        receipt={receipt}
                        onOpenEvidenceBundle={onOpenEvidenceBundle}
                      />
                    ))}
                    {chapterUnattached.map((receipt) => (
                      <VerificationReceiptCard
                        key={receipt.receipt_id}
                        receipt={receipt}
                        onOpenEvidenceBundle={onOpenEvidenceBundle}
                      />
                    ))}
                  </div>
                )}
              </section>
            );
          })}

          {isTurnRunning && (
            <div
              id="zeus-running-status"
              className="ml-6 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/80 bg-card/80 px-3.5 py-2.5 text-xs text-muted-foreground"
              role="status"
            >
              <div className="flex flex-wrap items-center gap-2">
                <StatusDot tone="live" pulse />
                <span>
                  {activeTurn?.cancel_requested
                    ? t("正在安全中断当前回合…")
                    : t("Zeus 正在思考并调用控制工具…")}
                </span>
                {isActiveTurnRunning && !activeTurn?.cancel_requested && (
                  <span className="inline-flex items-center rounded-full border border-border/70 bg-secondary/60 px-2 py-0.5 font-mono text-3xs text-muted-foreground">
                    {activeTurn?.supports_steer ? t("即时注入") : t("可中断续发")}
                  </span>
                )}
                {(activeTurn?.steer_count ?? 0) > 0 && (
                  <span className="inline-flex items-center rounded-full border border-primary/30 bg-primary/[0.06] px-2 py-0.5 font-mono text-3xs text-primary">
                    {t("已插话 {count} 次", { count: activeTurn?.steer_count ?? 0 })}
                  </span>
                )}
              </div>
              {activeTurn?.resolved_project_slug && (
                <button
                  type="button"
                  onClick={() =>
                    onOpenProjectRail(activeTurn.resolved_project_slug!, {
                      source: activeTurn.routing_source,
                      reason: activeTurn.routing_reason,
                      autoPulled: false,
                    })
                  }
                  className="inline-flex cursor-pointer items-center gap-1 rounded-full border border-primary/35 bg-primary/[0.06] px-2.5 py-0.5 font-mono text-3xs text-primary hover:bg-primary/10"
                >
                  <FolderGit2 className="size-3" />
                  <span>
                    {t("已判定归属")} #{activeTurn.resolved_project_slug}
                  </span>
                </button>
              )}
            </div>
          )}

          {queuedForThread.length > 0 && (
            <div
              id="zeus-queued-list"
              className="flex flex-col items-end gap-2"
              aria-label={t("排队待发")}
            >
              {queuedForThread.map((item) => (
                <div
                  key={item.queue_id}
                  data-queued-id={item.queue_id}
                  data-queued-mode={item.mode}
                  className="zeus-queued-bubble max-w-[82%] rounded-2xl rounded-br-sm border border-dashed border-border bg-secondary/50 px-3.5 py-2.5 text-sm text-foreground/90"
                >
                  <div className="mb-1 flex items-center justify-end gap-1.5">
                    <span
                      className={cn(
                        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-3xs",
                        item.mode === "steer"
                          ? "border border-primary/35 bg-primary/10 text-primary"
                          : "border border-border/80 bg-background/70 text-muted-foreground",
                      )}
                    >
                      <Clock className="size-2.5" />
                      <span>{item.mode === "steer" ? t("中断续发") : t("排队待发")}</span>
                    </span>
                  </div>
                  {(item.attachments?.length ?? 0) > 0 && (
                    <div
                      className={cn(
                        "flex flex-wrap gap-1.5",
                        item.message.trim() && "mb-1.5",
                      )}
                    >
                      {item.attachments!.map((att) => (
                        <button
                          key={att.attachment_id}
                          type="button"
                          onClick={() =>
                            onOpenLightbox({
                              url: att.url,
                              name: att.name,
                              mimeType: att.mime_type,
                              sizeBytes: att.size_bytes,
                            })
                          }
                          className="cursor-zoom-in overflow-hidden rounded-lg border border-border/70 bg-background/60"
                        >
                          <img
                            src={att.url}
                            alt={att.name}
                            loading="lazy"
                            className="media-inner-outline size-16 object-cover"
                          />
                        </button>
                      ))}
                    </div>
                  )}
                  {item.message.trim() && (
                    <p className="whitespace-pre-wrap break-words leading-relaxed">
                      {item.message}
                    </p>
                  )}
                </div>
              ))}
            </div>
          )}

          {activeTurn?.status === "cancelled" &&
            !isActiveTurnRunning &&
            queuedForThread.length === 0 && (
              <div
                id="zeus-cancelled-banner"
                className="ml-6 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/80 bg-secondary/45 px-3.5 py-2.5 text-xs text-muted-foreground"
                role="status"
              >
                <span>{t("当前回合已中断")}</span>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={onRetryFailedTurn}
                >
                  <RotateCcw className="size-3" />
                  <span>{t("重试")}</span>
                </Button>
              </div>
            )}

          {activeTurn?.status === "failed" && (
            <div
              className="zeus-error-banner ml-6 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-error/30 bg-error-surface px-3.5 py-2.5 text-xs text-error-foreground"
              role="alert"
            >
              <div className="flex min-w-0 items-center gap-2">
                <AlertCircle className="size-3.5 shrink-0" />
                <span>
                  <strong>{t("回合执行失败")}：</strong>
                  {activeTurn.error || t("发送消息给 Zeus 失败")}
                </span>
              </div>
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={onRetryFailedTurn}
              >
                <RotateCcw className="size-3" />
                <span>{t("重试")}</span>
              </Button>
            </div>
          )}

          <div ref={endRef} />
        </div>
      </div>

      {showScrollToEnd && !hasActivePopovers && (
        <button
          type="button"
          id="zeus-scroll-to-end"
          data-scroll-to-end="true"
          data-dock-anchored={hasVisibleDock ? "corner" : "center"}
          aria-label={t("回到底部")}
          title={t("回到底部")}
          onClick={() => onScrollToTimelineEnd("smooth")}
          className={cn(
            "absolute z-20 inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-border/90 bg-card/95 px-3 py-1.5 text-xs font-medium text-foreground shadow-popover backdrop-blur-xs transition-[scale,background-color] duration-150 ease-[var(--ease-drawer)] hover:bg-accent motion-safe:active:scale-[0.97]",
            hasVisibleDock
              ? "right-5 bottom-4 sm:right-6"
              : "bottom-3 left-1/2 -translate-x-1/2",
          )}
        >
          <ArrowDown className="size-3.5 text-primary" aria-hidden="true" />
          <span>{t("回到底部")}</span>
        </button>
      )}
    </div>
  );
}

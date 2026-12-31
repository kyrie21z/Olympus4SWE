import {
  AlertCircle,
  ArrowUp,
  Clock,
  FileText,
  ImagePlus,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Square,
  X,
} from "lucide-react";
import type { ClipboardEvent, DragEvent, MutableRefObject, RefObject } from "react";

import type { ZeusProjectView, ZeusTurnStatus } from "../../api/zeusClient";
import { useT } from "../../i18n";
import type { MessageCitation } from "../../lib/citation";
import { cn } from "../../lib/cn";
import {
  formatPastedByteSize,
  type PastedTextItem,
  type SlashCommandEntry,
} from "../../lib/composerUtils";
import type { SendShortcutMode } from "../../state/preferences";
import { ModelSwitcherPopover } from "../ModelSwitcherPopover";
import { Button } from "../ui/button";
import { Kbd } from "../ui/kbd";
import { ComposerCitationChip } from "./AssistantCitationChip";
import {
  isCaretOnFirstLine,
  isCaretOnLastLine,
  MAX_COMPOSER_ATTACHMENTS,
} from "./helpers";
import type { ComposerAttachmentItem, LightboxAttachment } from "./types";

export interface ZeusComposerProps {
  composerRef: RefObject<HTMLTextAreaElement | null>;
  fileInputRef: RefObject<HTMLInputElement | null>;
  draftRef: MutableRefObject<string>;
  historyCursorRef: MutableRefObject<number | null>;
  draftBeforeHistoryRef: MutableRefObject<string>;
  draft: string;
  isEmptyState: boolean;
  composerPlaceholder: string;
  isComposing: boolean;
  isDraggingImages: boolean;
  composerAttachments: ComposerAttachmentItem[];
  pastedTexts: PastedTextItem[];
  citations: readonly MessageCitation[];
  unicodeNotice: string | null;
  attachmentNotice: string | null;
  slashQuery: string | null;
  slashSuggestions: SlashCommandEntry[];
  safeSlashIndex: number;
  mentionSuggestions: ZeusProjectView[];
  sentUserHistory: string[];
  isActiveTurnRunning: boolean;
  activeTurn: ZeusTurnStatus | null;
  cancelling: boolean;
  canSubmitComposer: boolean;
  sendShortcut: SendShortcutMode;
  sendShortcutTitle: string;
  shortcutKbdLabel: string;
  onDraftChange: (value: string) => void;
  onSetIsComposing: (value: boolean) => void;
  onSetSlashActiveIndex: (updater: number | ((idx: number) => number)) => void;
  onSetSlashDismissedQuery: (query: string | null) => void;
  onApplySlashCommand: (entry: SlashCommandEntry, mode: "complete" | "execute") => void;
  onInsertProjectMention: (slug: string) => void;
  onComposerPaste: (e: ClipboardEvent<HTMLDivElement>) => void;
  onComposerDragEnter: (e: DragEvent<HTMLDivElement>) => void;
  onComposerDragOver: (e: DragEvent<HTMLDivElement>) => void;
  onComposerDragLeave: (e: DragEvent<HTMLDivElement>) => void;
  onComposerDrop: (e: DragEvent<HTMLDivElement>) => void;
  onEnqueueImageFiles: (files: File[]) => void;
  onOpenLightbox: (attachment: LightboxAttachment) => void;
  onRetryComposerAttachment: (localId: string) => void;
  onRemoveComposerAttachment: (localId: string) => void;
  onPreviewPastedText: (item: PastedTextItem) => void;
  onRemovePastedText: (pasteId: string) => void;
  onRemoveCitation: (id: string) => void;
  onFocusCitedMessage?: (messageId: string) => void;
  onClearUnicodeNotice: () => void;
  onClearAttachmentNotice: () => void;
  onNavigateTimelineMessages: (direction: "prev" | "next") => boolean;
  onSubmitMessage: (text: string, mode: "send" | "steer" | "queue") => void;
  onCancelTurn: () => void;
  onOpenSettings: () => void;
}

export function ZeusComposer({
  composerRef,
  fileInputRef,
  draftRef,
  historyCursorRef,
  draftBeforeHistoryRef,
  draft,
  isEmptyState,
  composerPlaceholder,
  isComposing,
  isDraggingImages,
  composerAttachments,
  pastedTexts,
  citations,
  unicodeNotice,
  attachmentNotice,
  slashQuery,
  slashSuggestions,
  safeSlashIndex,
  mentionSuggestions,
  sentUserHistory,
  isActiveTurnRunning,
  activeTurn,
  cancelling,
  canSubmitComposer,
  sendShortcut,
  sendShortcutTitle,
  shortcutKbdLabel,
  onDraftChange,
  onSetIsComposing,
  onSetSlashActiveIndex,
  onSetSlashDismissedQuery,
  onApplySlashCommand,
  onInsertProjectMention,
  onComposerPaste,
  onComposerDragEnter,
  onComposerDragOver,
  onComposerDragLeave,
  onComposerDrop,
  onEnqueueImageFiles,
  onOpenLightbox,
  onRetryComposerAttachment,
  onRemoveComposerAttachment,
  onPreviewPastedText,
  onRemovePastedText,
  onRemoveCitation,
  onFocusCitedMessage,
  onClearUnicodeNotice,
  onClearAttachmentNotice,
  onNavigateTimelineMessages,
  onSubmitMessage,
  onCancelTurn,
  onOpenSettings,
}: ZeusComposerProps) {
  const t = useT();

  return (
    <div className="relative w-full min-w-0 max-w-[var(--chat-content-max-width)]">
      {slashSuggestions.length > 0 && (
        <div
          id="zeus-slash-menu"
          role="listbox"
          aria-label={t("斜杠命令")}
          className="floating-popover-enter absolute bottom-full left-3 z-30 mb-2 flex w-96 max-w-[calc(100%-1.5rem)] origin-bottom-left flex-col gap-0.5 rounded-xl border border-border bg-popover p-1 shadow-popover"
        >
          {slashSuggestions.map((entry, idx) => {
            const isSelected = idx === safeSlashIndex;
            return (
              <button
                key={entry.id}
                type="button"
                role="option"
                aria-selected={isSelected}
                data-slash-command={entry.command}
                onMouseEnter={() => onSetSlashActiveIndex(idx)}
                onMouseDown={(e) => {
                  e.preventDefault();
                  onApplySlashCommand(entry, "execute");
                }}
                className={cn(
                  "flex cursor-pointer items-center justify-between gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                  isSelected
                    ? "bg-accent text-accent-foreground"
                    : "text-popover-foreground hover:bg-accent/70",
                )}
              >
                <div className="flex min-w-0 flex-col gap-0.5">
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono font-medium">{entry.command}</span>
                    {entry.argsHintKey && (
                      <span className="font-mono text-3xs text-muted-foreground">
                        {t(entry.argsHintKey)}
                      </span>
                    )}
                  </div>
                  <span className="truncate text-3xs text-muted-foreground">
                    {t(entry.descriptionKey)}
                  </span>
                </div>
                <span className="shrink-0 rounded-md border border-border/70 bg-secondary/70 px-1.5 py-0.5 text-3xs text-muted-foreground">
                  {entry.kind === "template" ? t("快捷模板") : t("命令")}
                </span>
              </button>
            );
          })}
        </div>
      )}

      {mentionSuggestions.length > 0 && (
        <div
          id="zeus-mention-menu"
          role="listbox"
          aria-label={t("项目")}
          className="floating-popover-enter absolute bottom-full left-3 z-30 mb-2 flex w-64 origin-bottom-left flex-col gap-0.5 rounded-xl border border-border bg-popover p-1 shadow-popover"
        >
          {mentionSuggestions.map((proj) => (
            <button
              key={proj.project_id}
              type="button"
              role="option"
              className="flex cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-popover-foreground transition-colors hover:bg-accent"
              onClick={() => onInsertProjectMention(proj.slug)}
            >
              <span className="font-mono font-medium">@{proj.slug}</span>
              <span className="truncate text-muted-foreground">{proj.name}</span>
            </button>
          ))}
        </div>
      )}

      <div
        id="zeus-composer"
        data-dragging={isDraggingImages ? "true" : undefined}
        onPaste={onComposerPaste}
        onDragEnter={onComposerDragEnter}
        onDragOver={onComposerDragOver}
        onDragLeave={onComposerDragLeave}
        onDrop={onComposerDrop}
        className={cn(
          "relative w-full min-w-0 overflow-hidden rounded-2xl border border-input bg-card shadow-composer transition-colors focus-within:border-ring/70 focus-within:ring-2 focus-within:ring-ring/15",
          isDraggingImages && "border-primary bg-primary/[0.04] ring-2 ring-primary/30",
        )}
      >
        <input
          ref={fileInputRef}
          id="zeus-composer-file-input"
          type="file"
          accept="image/png,image/jpeg,image/webp,image/gif"
          multiple
          className="hidden"
          onChange={(e) => {
            const selected = Array.from(e.currentTarget.files ?? []);
            if (selected.length > 0) {
              onEnqueueImageFiles(selected);
            }
            e.currentTarget.value = "";
          }}
        />

        {isDraggingImages && (
          <div className="pointer-events-none absolute inset-0 z-30 flex items-center justify-center rounded-2xl bg-background/75 backdrop-blur-[1px]">
            <div className="inline-flex items-center gap-2 rounded-[var(--radius)] border border-primary/40 bg-card px-3.5 py-1.5 text-xs font-medium text-primary">
              <ImagePlus className="size-3.5" />
              <span>{t("松开鼠标以添加图片")}</span>
            </div>
          </div>
        )}

        {(composerAttachments.length > 0 ||
          pastedTexts.length > 0 ||
          citations.length > 0 ||
          attachmentNotice ||
          unicodeNotice) && (
          <div
            id="zeus-composer-attachments"
            className="flex flex-col gap-2 border-b border-border/50 px-3 pt-2.5 pb-2"
          >
            {citations.length > 0 && (
              <div className="flex flex-col gap-1.5">
                {citations.map((citation) => (
                  <ComposerCitationChip
                    key={citation.id}
                    citation={citation}
                    onRemove={onRemoveCitation}
                    onFocusMessage={onFocusCitedMessage}
                  />
                ))}
              </div>
            )}
            {composerAttachments.length > 0 && (
              <div className="flex flex-wrap items-center gap-2">
                {composerAttachments.map((item) => {
                  const isReady = item.status === "ready" && Boolean(item.attachment);
                  const isError = item.status === "error";
                  const isUploading = item.status === "uploading";
                  return (
                    <div
                      key={item.localId}
                      data-composer-attachment={item.attachment?.attachment_id ?? item.localId}
                      data-attachment-status={item.status}
                      title={
                        isError ? `${item.name} — ${item.error ?? t("上传图片失败")}` : item.name
                      }
                      className={cn(
                        "group relative flex size-14 shrink-0 items-center justify-center overflow-hidden rounded-lg border bg-secondary/50 transition-colors",
                        isError
                          ? "border-error/70 ring-1 ring-error/30"
                          : "border-border/80 hover:border-ring/60",
                      )}
                    >
                      <button
                        type="button"
                        disabled={!isReady}
                        aria-label={`${t("查看图片")}: ${item.name}`}
                        onClick={() => {
                          if (item.attachment) {
                            onOpenLightbox({
                              url: item.attachment.url,
                              name: item.attachment.name,
                              mimeType: item.attachment.mime_type,
                              sizeBytes: item.attachment.size_bytes,
                            });
                          }
                        }}
                        className={cn(
                          "h-full w-full overflow-hidden p-0 focus:outline-none",
                          isReady ? "cursor-zoom-in" : "cursor-default",
                        )}
                      >
                        <img
                          src={item.attachment?.url ?? item.previewUrl}
                          alt={item.name}
                          className={cn(
                            "media-inner-outline h-full w-full object-cover transition-opacity",
                            isUploading && "opacity-55",
                            isError && "opacity-45",
                          )}
                        />
                      </button>

                      {isUploading && (
                        <div
                          className="pointer-events-none absolute inset-0 flex items-center justify-center bg-background/45"
                          aria-label={t("正在上传图片…")}
                        >
                          <Loader2 className="size-4 animate-spin text-foreground" />
                        </div>
                      )}

                      {isError && (
                        <div className="absolute inset-0 flex items-center justify-center bg-background/60">
                          <button
                            type="button"
                            data-retry-attachment={item.localId}
                            title={item.error ? `${t("重新上传")} (${item.error})` : t("重新上传")}
                            aria-label={t("重新上传")}
                            onClick={() => onRetryComposerAttachment(item.localId)}
                            className="inline-flex size-7 cursor-pointer items-center justify-center rounded-full border border-error/50 bg-card text-error shadow-xs transition-colors hover:bg-error-surface"
                          >
                            <RefreshCw className="size-3.5" />
                          </button>
                        </div>
                      )}

                      <button
                        type="button"
                        data-remove-attachment={item.localId}
                        aria-label={t("移除图片")}
                        title={t("移除图片")}
                        onClick={() => onRemoveComposerAttachment(item.localId)}
                        className="absolute top-0.5 right-0.5 inline-flex size-4.5 cursor-pointer items-center justify-center rounded-full bg-background/85 text-foreground shadow-xs ring-1 ring-border/70 transition-colors hover:bg-destructive hover:text-destructive-foreground"
                      >
                        <X className="size-2.5" />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}

            {pastedTexts.length > 0 && (
              <div
                id="zeus-composer-pasted-texts"
                className="flex flex-wrap items-center gap-1.5"
              >
                {pastedTexts.map((item) => (
                  <div
                    key={item.id}
                    data-pasted-text-capsule={item.id}
                    data-pasted-text-name={item.name}
                    className="inline-flex max-w-full items-center gap-1.5 rounded-lg border border-border/80 bg-secondary/60 px-2.5 py-1 text-2xs text-foreground transition-colors hover:border-ring/60"
                  >
                    <button
                      type="button"
                      data-preview-pasted-text={item.id}
                      onClick={() => onPreviewPastedText(item)}
                      title={t("查看粘贴文本")}
                      className="inline-flex min-w-0 cursor-pointer items-center gap-1.5 text-left focus:outline-none"
                    >
                      <FileText className="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                      <span className="truncate font-mono font-medium">{item.name}</span>
                      <span className="shrink-0 font-mono text-3xs text-muted-foreground">
                        {formatPastedByteSize(item.byteSize)} ·{" "}
                        {t("{chars} 字符 · {lines} 行", {
                          chars: item.charCount.toLocaleString(),
                          lines: item.lineCount.toLocaleString(),
                        })}
                      </span>
                    </button>
                    <button
                      type="button"
                      data-remove-pasted-text={item.id}
                      aria-label={`${t("移除粘贴文本")}: ${item.name}`}
                      title={t("移除粘贴文本")}
                      onClick={() => onRemovePastedText(item.id)}
                      className="hit-area-chip-close inline-flex size-4 shrink-0 cursor-pointer items-center justify-center rounded-full text-muted-foreground transition-[color,background-color,scale] duration-150 hover:bg-destructive hover:text-destructive-foreground motion-safe:active:scale-[0.95]"
                    >
                      <X className="size-2.5" aria-hidden="true" />
                    </button>
                  </div>
                ))}
              </div>
            )}

            {unicodeNotice && (
              <div
                id="zeus-composer-unicode-notice"
                data-notice-kind="unicode"
                role="status"
                className="flex items-center justify-between gap-2 rounded-lg border border-warning/35 bg-warning-surface px-2.5 py-1 text-2xs text-warning-foreground"
              >
                <div className="flex min-w-0 items-center gap-1.5">
                  <ShieldAlert className="size-3 shrink-0" aria-hidden="true" />
                  <span className="truncate">{unicodeNotice}</span>
                </div>
                <button
                  type="button"
                  onClick={onClearUnicodeNotice}
                  aria-label={t("关闭提示")}
                  className="shrink-0 cursor-pointer rounded p-0.5 hover:bg-background/30"
                >
                  <X className="size-3" />
                </button>
              </div>
            )}

            {attachmentNotice && (
              <div
                id="zeus-composer-attachment-notice"
                role="status"
                className="flex items-center justify-between gap-2 rounded-lg border border-error/30 bg-error-surface/80 px-2.5 py-1 text-2xs text-error-foreground"
              >
                <div className="flex min-w-0 items-center gap-1.5">
                  <AlertCircle className="size-3 shrink-0" />
                  <span className="truncate">{attachmentNotice}</span>
                </div>
                <button
                  type="button"
                  onClick={onClearAttachmentNotice}
                  aria-label={t("关闭预览")}
                  className="shrink-0 cursor-pointer rounded p-0.5 hover:bg-background/30"
                >
                  <X className="size-3" />
                </button>
              </div>
            )}
          </div>
        )}

        <textarea
          ref={composerRef}
          id="zeus-composer-input"
          className="block max-h-44 min-h-[60px] w-full resize-none bg-transparent px-4 pt-3.5 pb-2 text-sm leading-relaxed text-foreground outline-none placeholder:text-muted-foreground"
          rows={isEmptyState ? 3 : 2}
          placeholder={composerPlaceholder}
          value={draft}
          onCompositionStart={() => onSetIsComposing(true)}
          onCompositionEnd={() => onSetIsComposing(false)}
          onChange={(e) => {
            const nextValue = e.currentTarget.value;
            historyCursorRef.current = null;
            onSetSlashDismissedQuery(null);
            draftRef.current = nextValue;
            onDraftChange(nextValue);
          }}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || isComposing || e.keyCode === 229) return;

            if (slashSuggestions.length > 0) {
              if (
                e.key === "ArrowDown" &&
                !e.shiftKey &&
                !e.metaKey &&
                !e.ctrlKey &&
                !e.altKey
              ) {
                e.preventDefault();
                onSetSlashActiveIndex((idx) => (idx + 1) % slashSuggestions.length);
                return;
              }
              if (e.key === "ArrowUp" && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey) {
                e.preventDefault();
                onSetSlashActiveIndex(
                  (idx) => (idx - 1 + slashSuggestions.length) % slashSuggestions.length,
                );
                return;
              }
              if (
                (e.key === "Tab" || e.key === "Enter") &&
                !e.shiftKey &&
                !e.metaKey &&
                !e.ctrlKey &&
                !e.altKey
              ) {
                e.preventDefault();
                onApplySlashCommand(
                  slashSuggestions[safeSlashIndex],
                  e.key === "Tab" ? "complete" : "execute",
                );
                return;
              }
              if (e.key === "Escape") {
                e.preventDefault();
                onSetSlashDismissedQuery(slashQuery);
                return;
              }
            }

            if (
              (e.key === "ArrowUp" || e.key === "ArrowDown") &&
              e.shiftKey &&
              !e.metaKey &&
              !e.ctrlKey &&
              !e.altKey
            ) {
              if (onNavigateTimelineMessages(e.key === "ArrowUp" ? "prev" : "next")) {
                e.preventDefault();
              }
              return;
            }

            if (e.key === "ArrowUp" && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey) {
              if (sentUserHistory.length === 0) return;
              const el = e.currentTarget;
              if (el.selectionStart !== el.selectionEnd) return;
              if (el.value.length > 0 && !isCaretOnFirstLine(el)) return;
              if (historyCursorRef.current === 0) return;
              e.preventDefault();
              if (historyCursorRef.current === null) {
                draftBeforeHistoryRef.current = draft;
                historyCursorRef.current = sentUserHistory.length - 1;
              } else {
                historyCursorRef.current -= 1;
              }
              onDraftChange(sentUserHistory[historyCursorRef.current]);
              return;
            }

            if (e.key === "ArrowDown" && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey) {
              if (historyCursorRef.current === null) return;
              const el = e.currentTarget;
              if (el.selectionStart !== el.selectionEnd) return;
              if (el.value.length > 0 && !isCaretOnLastLine(el)) return;
              e.preventDefault();
              if (historyCursorRef.current < sentUserHistory.length - 1) {
                historyCursorRef.current += 1;
                onDraftChange(sentUserHistory[historyCursorRef.current]);
              } else {
                historyCursorRef.current = null;
                onDraftChange(draftBeforeHistoryRef.current);
              }
              return;
            }

            if (e.key === "Escape") {
              if (historyCursorRef.current !== null) {
                e.preventDefault();
                historyCursorRef.current = null;
                onDraftChange(draftBeforeHistoryRef.current);
              }
              return;
            }

            if (e.key === "Enter") {
              if (
                mentionSuggestions.length > 0 &&
                !e.metaKey &&
                !e.ctrlKey &&
                !e.altKey &&
                !e.shiftKey
              ) {
                e.preventDefault();
                onInsertProjectMention(mentionSuggestions[0].slug);
                return;
              }
              if (e.altKey && isActiveTurnRunning && !e.shiftKey && !e.metaKey && !e.ctrlKey) {
                e.preventDefault();
                onSubmitMessage(draft, "queue");
                return;
              }
              const shouldSubmit =
                sendShortcut === "enter"
                  ? !e.shiftKey && !e.altKey
                  : (e.metaKey || e.ctrlKey) && !e.altKey;
              if (shouldSubmit) {
                e.preventDefault();
                onSubmitMessage(draft, isActiveTurnRunning ? "steer" : "send");
              }
            }
          }}
        />

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/50 px-3 py-2">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <ModelSwitcherPopover onOpenSettings={onOpenSettings} />
            <button
              type="button"
              id="zeus-composer-attach-btn"
              title={t("附加图片（或直接 Ctrl+V 粘贴截图）")}
              aria-label={t("附加图片（或直接 Ctrl+V 粘贴截图）")}
              disabled={composerAttachments.length >= MAX_COMPOSER_ATTACHMENTS}
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex size-7 cursor-pointer items-center justify-center rounded-lg border border-transparent text-muted-foreground transition-colors hover:border-border/70 hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-45"
            >
              <ImagePlus className="size-3.5" />
            </button>
            <span className="hidden font-mono text-2xs text-muted-foreground/75 md:inline">
              @project · /recall · Ctrl+V
            </span>
          </div>

          <div className="flex items-center gap-1.5">
            {isActiveTurnRunning && (
              <>
                <Button
                  type="button"
                  id="zeus-composer-stop"
                  variant="outline"
                  size="sm"
                  title={t("中断当前正在运行的回合")}
                  disabled={cancelling || Boolean(activeTurn?.cancel_requested)}
                  onClick={onCancelTurn}
                  className="gap-1.5 text-muted-foreground hover:text-foreground"
                >
                  <Square className="size-3 fill-current" />
                  <span className="inline-grid place-items-center">
                    <span
                      aria-hidden={cancelling || Boolean(activeTurn?.cancel_requested) ? "true" : undefined}
                      className={cn(
                        "[grid-area:1/1]",
                        (cancelling || activeTurn?.cancel_requested) && "invisible",
                      )}
                    >
                      {t("停止")}
                    </span>
                    <span
                      aria-hidden={cancelling || Boolean(activeTurn?.cancel_requested) ? undefined : "true"}
                      className={cn(
                        "[grid-area:1/1]",
                        !(cancelling || activeTurn?.cancel_requested) && "invisible",
                      )}
                    >
                      {t("停止中…")}
                    </span>
                  </span>
                </Button>
                <Button
                  type="button"
                  id="zeus-composer-queue"
                  variant="outline"
                  size="sm"
                  title={t("等待本轮结束后自动发送（Alt+Enter）")}
                  disabled={!canSubmitComposer}
                  onClick={() => onSubmitMessage(draft, "queue")}
                  className="gap-1.5"
                >
                  <Clock className="size-3.5" />
                  <span>{t("排队")}</span>
                </Button>
              </>
            )}

            <Button
              type="button"
              id="zeus-composer-send"
              variant="default"
              size="sm"
              title={
                isActiveTurnRunning
                  ? activeTurn?.supports_steer
                    ? t("原生即时注入当前回合")
                    : t("安全中断当前回合后立即续跑")
                  : sendShortcutTitle
              }
              disabled={!canSubmitComposer}
              onClick={() => onSubmitMessage(draft, isActiveTurnRunning ? "steer" : "send")}
              className="gap-1.5"
            >
              <ArrowUp className="size-3.5" />
              <span>
                {isActiveTurnRunning
                  ? activeTurn?.supports_steer
                    ? t("插话")
                    : t("中断续发")
                  : t("发送")}
              </span>
              <Kbd className="border-primary-foreground/25 bg-primary-foreground/15 text-primary-foreground">
                {shortcutKbdLabel}
              </Kbd>
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}

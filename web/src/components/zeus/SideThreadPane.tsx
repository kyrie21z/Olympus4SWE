import {
  ArrowUp,
  ArrowUpLeft,
  Loader2,
  MessageSquareText,
  Quote,
  RotateCcw,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useRef } from "react";

import { useT } from "../../i18n";
import { cn } from "../../lib/cn";
import { MarkdownContent } from "../MarkdownContent";
import { Button } from "../ui/button";
import type { UseSideChatResult } from "./useSideChat";

export interface SideThreadPaneProps {
  sideChat: UseSideChatResult;
  projectName?: string | null;
  onPromoteToMain: (text: string) => void;
  autoFocusInput?: boolean;
}

export function SideThreadPane({
  sideChat,
  projectName,
  onPromoteToMain,
  autoFocusInput = false,
}: SideThreadPaneProps) {
  const t = useT();
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const hasContent =
    sideChat.messages.length > 0 ||
    sideChat.draft.trim().length > 0 ||
    Boolean(sideChat.quotedContext);

  useEffect(() => {
    if (autoFocusInput) {
      window.setTimeout(() => inputRef.current?.focus(), 0);
    }
  }, [autoFocusInput]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [sideChat.messages.length, sideChat.sending]);

  const handlePromote = () => {
    const promoted = sideChat.buildPromoteDraft();
    if (!promoted) return;
    onPromoteToMain(promoted);
  };

  return (
    <div
      className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
      data-testid="sidechat-pane"
    >
      {/* Calm Header Strip — read-only cue + promote & clear actions */}
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-border/70 bg-secondary/40 px-3.5 py-2">
        <div className="min-w-0 flex-1">
          <div className="truncate text-2xs font-medium text-muted-foreground">
            {t("只读追问 · 不写入主线程")}
          </div>
          {projectName && (
            <div className="mt-0.5 truncate font-mono text-3xs text-muted-foreground/80">
              {projectName}
            </div>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <Button
            type="button"
            variant="ghost"
            size="xs"
            data-testid="sidechat-promote-btn"
            disabled={!hasContent}
            onClick={handlePromote}
            title={t("将当前讨论摘要转入主对话框执行")}
            className="gap-1 px-2 text-2xs text-foreground/85 hover:bg-muted/70 hover:text-foreground"
          >
            <ArrowUpLeft className="size-3 shrink-0" aria-hidden="true" />
            <span>{t("转入主对话框执行")}</span>
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            data-testid="sidechat-clear-btn"
            disabled={!hasContent && !sideChat.sending}
            onClick={sideChat.clearChat}
            aria-label={t("清空 Side Chat")}
            title={t("清空")}
            className="text-muted-foreground hover:text-foreground"
          >
            <Trash2 className="size-3.5" aria-hidden="true" />
          </Button>
        </div>
      </div>

      {/* Optional Quoted Excerpt Strip */}
      {sideChat.quotedContext && (
        <div
          data-testid="sidechat-quote-strip"
          className="flex shrink-0 items-start gap-2 border-b border-border/70 bg-muted/40 px-3.5 py-2"
        >
          <div className="min-w-0 flex-1 border-l-2 border-l-primary/70 pl-2.5">
            <div className="flex items-center gap-1 text-3xs font-medium text-muted-foreground">
              <Quote className="size-3 shrink-0" aria-hidden="true" />
              <span>{t("已引用主线片段")}</span>
            </div>
            <p className="mt-0.5 line-clamp-2 break-words text-2xs leading-relaxed text-foreground/90">
              {sideChat.quotedContext.excerpt}
            </p>
          </div>
          <button
            type="button"
            onClick={sideChat.clearQuote}
            aria-label={t("移除引用片段")}
            title={t("移除引用片段")}
            className="hit-area-chip-close inline-flex size-5 shrink-0 cursor-pointer items-center justify-center rounded text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <X className="size-3" aria-hidden="true" />
          </button>
        </div>
      )}

      {/* Ephemeral Message Stream */}
      <div className="min-h-0 min-w-0 flex-1 overflow-y-auto px-3.5 py-3">
        {sideChat.messages.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 px-3 py-8 text-center">
            <MessageSquareText
              className="size-5 text-muted-foreground/60"
              aria-hidden="true"
            />
            <p className="m-0 text-xs font-medium text-balance text-foreground">
              {t("临时追问 · 零污染主线")}
            </p>
            <p className="m-0 max-w-[260px] text-2xs leading-relaxed text-pretty text-muted-foreground">
              {t(
                "按 Alt+/ 随时呼出，可针对代码、方案或选中段落快速追问；需要落盘执行时一键转入主对话框。",
              )}
            </p>
          </div>
        ) : (
          <div className="flex min-w-0 flex-col gap-3">
            {sideChat.messages.map((msg) => {
              const isUser = msg.role === "user";
              return (
                <div
                  key={msg.id}
                  data-sidechat-role={msg.role}
                  className={cn(
                    "flex min-w-0 flex-col gap-1",
                    isUser ? "items-end" : "items-start",
                  )}
                >
                  {isUser ? (
                    <div className="max-w-[92%] break-words whitespace-pre-wrap rounded-xl bg-message px-3 py-2 text-xs leading-relaxed text-message-foreground">
                      {msg.content}
                    </div>
                  ) : (
                    <div className="w-full min-w-0 border-l-2 border-l-border pl-2.5 text-xs leading-relaxed text-foreground">
                      <div className="min-w-0 overflow-x-auto">
                        <MarkdownContent content={msg.content} compact />
                      </div>
                      {msg.model && (
                        <div className="mt-1 font-mono text-3xs text-muted-foreground/70">
                          {msg.model}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}

            {sideChat.sending && (
              <div className="flex items-center gap-2 pl-1 text-2xs text-muted-foreground">
                <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
                <span>{t("Side Chat 思考中…")}</span>
              </div>
            )}

            {sideChat.error && (
              <div
                role="alert"
                className="flex items-start justify-between gap-2 border-l-2 border-l-error/75 bg-error-surface/60 px-2.5 py-2 text-2xs text-error-foreground"
              >
                <span className="min-w-0 break-words">{sideChat.error}</span>
                {sideChat.canRetry && (
                  <button
                    type="button"
                    onClick={() => void sideChat.retryLastTurn()}
                    className="inline-flex shrink-0 cursor-pointer items-center gap-1 font-medium text-error-foreground underline underline-offset-2 hover:opacity-80"
                  >
                    <RotateCcw className="size-3" aria-hidden="true" />
                    <span>{t("重试")}</span>
                  </button>
                )}
              </div>
            )}

            <div ref={bottomRef} />
          </div>
        )}
      </div>

      {/* Bottom Composer */}
      <div className="shrink-0 border-t border-border/70 bg-card px-3 py-2.5">
        <div className="flex items-end gap-2 rounded-lg border border-border/80 bg-background px-2.5 py-1.5 focus-within:border-ring">
          <textarea
            ref={inputRef}
            data-testid="sidechat-input"
            rows={2}
            value={sideChat.draft}
            onChange={(e) => sideChat.setDraft(e.currentTarget.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                if (!sideChat.sending && sideChat.draft.trim()) {
                  void sideChat.sendMessage();
                }
              }
            }}
            placeholder={t("只读追问（Enter 发送，Shift+Enter 换行）…")}
            className="max-h-28 min-h-[40px] min-w-0 flex-1 resize-none bg-transparent py-0.5 text-xs leading-relaxed text-foreground outline-none placeholder:text-muted-foreground/75"
          />
          {sideChat.sending ? (
            <button
              type="button"
              data-testid="sidechat-send-btn"
              onClick={sideChat.abort}
              aria-label={t("停止 Side Chat 生成")}
              title={t("停止生成")}
              className="inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-full bg-foreground text-background motion-safe:transition-[scale] duration-150 motion-safe:active:scale-[0.97]"
            >
              <Square className="size-3 fill-current" aria-hidden="true" />
            </button>
          ) : (
            <button
              type="button"
              data-testid="sidechat-send-btn"
              disabled={!sideChat.draft.trim()}
              onClick={() => void sideChat.sendMessage()}
              aria-label={t("发送 Side Chat 追问")}
              title={t("发送")}
              className="inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-full bg-primary text-primary-foreground motion-safe:transition-[scale] duration-150 motion-safe:active:scale-[0.97] disabled:pointer-events-none disabled:opacity-40"
            >
              <ArrowUp className="size-3.5" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

import { Check, CheckCircle2, ChevronRight, Copy, Terminal, XCircle } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useT } from "../i18n";
import { copyTextToClipboard } from "../lib/clipboard";
import { cn } from "../lib/cn";
import { formatToolCall } from "../lib/toolCallFormat";

export interface ToolCallDisclosureProps {
  call: Record<string, unknown>;
  index: number;
}

export function ToolCallDisclosure({ call, index }: ToolCallDisclosureProps) {
  const t = useT();
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  const formatted = useMemo(() => formatToolCall(call), [call]);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopy = useCallback(async () => {
    const ok = await copyTextToClipboard(formatted.copyPayload);
    if (!ok) return;
    setCopied(true);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      setCopied(false);
      timerRef.current = null;
    }, 1800);
  }, [formatted.copyPayload]);

  const statusIcon =
    formatted.status === "ok" ? (
      <CheckCircle2 className="size-3 shrink-0 text-success-foreground" aria-hidden="true" />
    ) : formatted.status === "error" ? (
      <XCircle className="size-3 shrink-0 text-error-foreground" aria-hidden="true" />
    ) : (
      <Terminal className="size-3 shrink-0 text-muted-foreground" aria-hidden="true" />
    );

  const statusLabel =
    formatted.status === "ok"
      ? t("成功")
      : formatted.status === "error"
        ? t("失败")
        : null;

  return (
    <li
      data-tool-call-index={index}
      data-tool-call-name={formatted.name}
      data-tool-call-expanded={expanded ? "true" : "false"}
      className="zeus-tool-call-item overflow-hidden rounded-lg border border-border/70 bg-background/60"
    >
      <div className="flex min-w-0 items-center gap-1 px-2 py-1">
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
          className="zeus-tool-call-toggle flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 rounded-md py-0.5 text-left font-mono text-2xs text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
        >
          <ChevronRight
            className={cn(
              "size-3 shrink-0 transition-transform duration-150",
              expanded && "rotate-90",
            )}
            aria-hidden="true"
          />
          {statusIcon}
          <span className="shrink-0 font-medium text-foreground">{formatted.name}</span>
          {formatted.summaryLine && (
            <span className="min-w-0 flex-1 truncate text-muted-foreground">
              {formatted.summaryLine}
            </span>
          )}
          {formatted.durationMs !== null && (
            <span className="shrink-0 tabular-nums text-3xs text-muted-foreground">
              {formatted.durationMs}ms
            </span>
          )}
          {statusLabel && (
            <span
              className={cn(
                "shrink-0 rounded px-1 py-0.5 font-sans text-3xs",
                formatted.status === "ok"
                  ? "bg-success-surface text-success-foreground"
                  : "bg-error-surface text-error-foreground",
              )}
            >
              {statusLabel}
            </span>
          )}
        </button>

        <button
          type="button"
          data-tool-call-copy={index}
          data-copied={copied ? "true" : undefined}
          onClick={() => void handleCopy()}
          aria-label={copied ? t("已复制") : t("复制工具调用")}
          title={copied ? t("已复制") : t("复制工具调用 JSON")}
          className={cn(
            "inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-md border border-transparent px-1.5 py-0.5 font-sans text-3xs font-medium transition-colors active:scale-[0.97]",
            copied
              ? "border-success/25 bg-success-surface text-success-foreground"
              : "text-muted-foreground hover:border-border/70 hover:bg-accent hover:text-foreground",
          )}
        >
          {copied ? (
            <>
              <Check className="size-3" aria-hidden="true" />
              <span>{t("已复制")}</span>
            </>
          ) : (
            <>
              <Copy className="size-3" aria-hidden="true" />
              <span className="hidden sm:inline">{t("复制")}</span>
            </>
          )}
        </button>
      </div>

      {expanded && (
        <div className="zeus-tool-call-details flex flex-col gap-2 border-t border-border/60 bg-secondary/35 px-2.5 py-2">
          {formatted.args && (
            <div className="flex flex-col gap-1">
              <div className="flex items-center justify-between gap-2 font-sans text-3xs font-medium text-muted-foreground">
                <span>{t("参数")}</span>
                {formatted.args.truncated && (
                  <span className="tabular-nums">
                    {t("已截断显示（复制可获取完整内容）")}
                  </span>
                )}
              </div>
              <pre
                data-tool-call-section="args"
                className="m-0 max-h-64 overflow-auto rounded-md border border-border/60 bg-background/85 p-2 font-mono text-2xs leading-relaxed whitespace-pre-wrap break-words text-foreground"
              >
                {formatted.args.text}
              </pre>
            </div>
          )}

          {formatted.result && (
            <div className="flex flex-col gap-1">
              <div className="flex items-center justify-between gap-2 font-sans text-3xs font-medium text-muted-foreground">
                <span>{t("结果摘要")}</span>
                {formatted.result.truncated && (
                  <span className="tabular-nums">
                    {t("已截断显示（复制可获取完整内容）")}
                  </span>
                )}
              </div>
              <pre
                data-tool-call-section="result"
                className="m-0 max-h-64 overflow-auto rounded-md border border-border/60 bg-background/85 p-2 font-mono text-2xs leading-relaxed whitespace-pre-wrap break-words text-foreground"
              >
                {formatted.result.text}
              </pre>
            </div>
          )}

          {!formatted.args && !formatted.result && (
            <p className="m-0 font-sans text-2xs text-muted-foreground">
              {t("无额外参数或输出")}
            </p>
          )}
        </div>
      )}
    </li>
  );
}

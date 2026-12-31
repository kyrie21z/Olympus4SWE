import { Check, Copy } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { useT } from "../../i18n";
import { copyTextToClipboard } from "../../lib/clipboard";
import { cn } from "../../lib/cn";

export function MessageCopyButton({
  messageId,
  text,
}: {
  messageId: string;
  text: string;
}) {
  const t = useT();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);
  const attemptRef = useRef(0);

  useEffect(() => {
    return () => {
      attemptRef.current += 1;
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, []);

  const handleCopy = useCallback(async () => {
    if (!text) return;
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    const attemptId = ++attemptRef.current;
    let ok = false;
    try {
      ok = await copyTextToClipboard(text);
    } catch {
      ok = false;
    }
    if (!ok || attemptId !== attemptRef.current) return;
    setCopied(true);
    timerRef.current = window.setTimeout(() => {
      if (attemptId === attemptRef.current) {
        setCopied(false);
      }
      timerRef.current = null;
    }, 1800);
  }, [text]);

  return (
    <button
      type="button"
      data-copy-message={messageId}
      data-copied={copied ? "true" : undefined}
      data-keep-visible={copied ? "true" : undefined}
      onClick={() => void handleCopy()}
      aria-label={t("复制消息")}
      title={copied ? t("已复制") : t("复制消息")}
      className={cn(
        "hover-reveal-opacity inline-grid cursor-pointer place-items-center rounded-md border border-transparent px-1.5 py-0.5 text-3xs font-medium transition-[opacity,color,background-color,border-color,scale] duration-150 motion-safe:active:scale-[0.97]",
        copied
          ? "border-success/25 bg-success-surface text-success-foreground opacity-100"
          : "text-muted-foreground hover:border-border/70 hover:bg-accent hover:text-foreground focus-visible:opacity-100",
      )}
    >
      <span
        aria-hidden={copied ? "true" : undefined}
        className={cn(
          "inline-flex items-center justify-center gap-1 [grid-area:1/1]",
          copied && "invisible",
        )}
      >
        <Copy className="size-3 shrink-0" aria-hidden="true" />
        <span>{t("复制")}</span>
      </span>
      <span
        aria-hidden={copied ? undefined : "true"}
        aria-live="polite"
        className={cn(
          "inline-flex items-center justify-center gap-1 [grid-area:1/1]",
          !copied && "invisible",
        )}
      >
        <Check className="size-3 shrink-0" aria-hidden="true" />
        <span>{t("已复制")}</span>
      </span>
    </button>
  );
}

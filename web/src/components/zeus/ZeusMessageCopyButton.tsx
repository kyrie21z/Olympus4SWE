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

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopy = useCallback(async () => {
    if (!text) return;
    const ok = await copyTextToClipboard(text);
    if (!ok) return;
    setCopied(true);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      setCopied(false);
      timerRef.current = null;
    }, 1800);
  }, [text]);

  return (
    <button
      type="button"
      data-copy-message={messageId}
      data-copied={copied ? "true" : undefined}
      onClick={() => void handleCopy()}
      aria-label={copied ? t("已复制") : t("复制消息")}
      title={copied ? t("已复制") : t("复制消息")}
      className={cn(
        "inline-flex cursor-pointer items-center gap-1 rounded-md border border-transparent px-1.5 py-0.5 text-3xs font-medium transition-[opacity,colors,transform] duration-150 active:scale-[0.97]",
        copied
          ? "border-success/25 bg-success-surface text-success-foreground opacity-100"
          : "text-muted-foreground opacity-0 hover:border-border/70 hover:bg-accent hover:text-foreground focus-visible:opacity-100 group-hover/msg:opacity-100 group-focus-within/msg:opacity-100",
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
          <span>{t("复制")}</span>
        </>
      )}
    </button>
  );
}

import { Quote, X } from "lucide-react";

import { useT } from "../../i18n";
import { cn } from "../../lib/cn";
import type { MessageCitation, ParsedMessageCitation } from "../../lib/citation";

export interface ComposerCitationChipProps {
  citation: MessageCitation;
  onRemove: (id: string) => void;
  onFocusMessage?: (messageId: string) => void;
}

export function ComposerCitationChip({
  citation,
  onRemove,
  onFocusMessage,
}: ComposerCitationChipProps) {
  const t = useT();
  return (
    <div
      data-testid="zeus-composer-citation-chip"
      data-citation-id={citation.id}
      data-citation-target={citation.messageId}
      className="group flex max-w-full min-w-0 items-center gap-1.5 rounded-r-md border-l-2 border-l-primary/70 bg-secondary/50 py-1 pr-1.5 pl-2 text-2xs text-foreground/90"
    >
      <Quote className="size-3 shrink-0 text-muted-foreground" aria-hidden="true" />
      {onFocusMessage ? (
        <button
          type="button"
          onClick={() => onFocusMessage(citation.messageId)}
          title={citation.excerpt}
          className="min-w-0 flex-1 cursor-pointer truncate text-left transition-colors hover:text-primary"
        >
          {citation.label}
        </button>
      ) : (
        <span title={citation.excerpt} className="min-w-0 flex-1 truncate">
          {citation.label}
        </span>
      )}
      <button
        type="button"
        data-remove-citation={citation.id}
        onClick={() => onRemove(citation.id)}
        aria-label={t("移除引用")}
        title={t("移除引用")}
        className="hit-area-chip-close inline-flex size-4 shrink-0 cursor-pointer items-center justify-center rounded text-muted-foreground transition-[color,background-color,scale] duration-150 hover:bg-muted hover:text-foreground motion-safe:active:scale-[0.95]"
      >
        <X className="size-3" aria-hidden="true" />
      </button>
    </div>
  );
}

export interface MessageCitationChipProps {
  citation: ParsedMessageCitation;
  onFocusMessage: (messageId: string) => void;
  className?: string;
}

export function MessageCitationChip({
  citation,
  onFocusMessage,
  className,
}: MessageCitationChipProps) {
  const t = useT();
  return (
    <button
      type="button"
      data-testid="zeus-message-citation-chip"
      data-citation-target={citation.messageId}
      onClick={() => onFocusMessage(citation.messageId)}
      title={t("定位到原消息：{excerpt}", { excerpt: citation.excerpt })}
      className={cn(
        "flex w-full max-w-full min-w-0 cursor-pointer items-center gap-1.5 rounded-r-md border-l-2 border-l-primary/70 bg-background/55 py-1 pr-2 pl-2 text-left text-2xs text-muted-foreground transition-colors hover:bg-background/85 hover:text-foreground",
        className,
      )}
    >
      <Quote className="size-3 shrink-0 text-primary/75" aria-hidden="true" />
      <span className="min-w-0 flex-1 truncate">{citation.label}</span>
    </button>
  );
}

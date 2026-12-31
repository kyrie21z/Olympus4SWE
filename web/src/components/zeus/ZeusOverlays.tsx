import { Check, Copy, ExternalLink, FileText, X } from "lucide-react";
import { useEffect, useRef } from "react";

import type { VerificationReceiptView } from "../../api/zeusClient";
import { useT } from "../../i18n";
import { copyTextToClipboard } from "../../lib/clipboard";
import { cn } from "../../lib/cn";
import { formatPastedByteSize, type PastedTextItem } from "../../lib/composerUtils";
import { CommandPalette, type CommandPaletteAction } from "../CommandPalette";
import { ShortcutsDialog } from "../ShortcutsDialog";
import { VerificationEvidenceModal } from "../VerificationEvidenceModal";
import { formatAttachmentBytes, PASTED_TEXT_PREVIEW_CHAR_LIMIT } from "./helpers";
import type { LightboxAttachment } from "./types";

export interface ZeusOverlaysProps {
  previewPastedText: PastedTextItem | null;
  previewCopied: boolean;
  onSetPreviewCopied: (copied: boolean) => void;
  onClosePreviewPastedText: () => void;
  lightboxAttachment: LightboxAttachment | null;
  onCloseLightbox: () => void;
  commandPaletteOpen: boolean;
  onCloseCommandPalette: () => void;
  commandPaletteCommands: CommandPaletteAction[];
  shortcutsOpen: boolean;
  onCloseShortcuts: () => void;
  onOpenSettings: () => void;
  activeEvidenceReceipt: VerificationReceiptView | null;
  onCloseEvidenceReceipt: () => void;
}

export function ZeusOverlays({
  previewPastedText,
  previewCopied,
  onSetPreviewCopied,
  onClosePreviewPastedText,
  lightboxAttachment,
  onCloseLightbox,
  commandPaletteOpen,
  onCloseCommandPalette,
  commandPaletteCommands,
  shortcutsOpen,
  onCloseShortcuts,
  onOpenSettings,
  activeEvidenceReceipt,
  onCloseEvidenceReceipt,
}: ZeusOverlaysProps) {
  const t = useT();
  const previewCopyTimerRef = useRef<number | null>(null);
  const previewCopyAttemptRef = useRef(0);

  useEffect(() => {
    return () => {
      previewCopyAttemptRef.current += 1;
      if (previewCopyTimerRef.current !== null) {
        window.clearTimeout(previewCopyTimerRef.current);
        previewCopyTimerRef.current = null;
      }
    };
  }, []);

  return (
    <>
      {previewPastedText && (
        <div
          id="zeus-pasted-text-preview"
          role="dialog"
          aria-modal="true"
          aria-label={previewPastedText.name}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-xs"
          onClick={onClosePreviewPastedText}
        >
          <div
            className="relative flex max-h-[86vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-border bg-card shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-3 border-b border-border/70 px-4 py-2.5 text-xs">
              <div className="flex min-w-0 items-center gap-2">
                <FileText className="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                <span className="truncate font-mono font-medium text-foreground">
                  {previewPastedText.name}
                </span>
                <span className="shrink-0 font-mono text-3xs text-muted-foreground">
                  {formatPastedByteSize(previewPastedText.byteSize)} ·{" "}
                  {t("{chars} 字符 · {lines} 行", {
                    chars: previewPastedText.charCount.toLocaleString(),
                    lines: previewPastedText.lineCount.toLocaleString(),
                  })}
                </span>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <button
                  type="button"
                  onClick={async () => {
                    if (previewCopyTimerRef.current !== null) {
                      window.clearTimeout(previewCopyTimerRef.current);
                      previewCopyTimerRef.current = null;
                    }
                    const attemptId = ++previewCopyAttemptRef.current;
                    let ok = false;
                    try {
                      ok = await copyTextToClipboard(previewPastedText.content);
                    } catch {
                      ok = false;
                    }
                    if (!ok || attemptId !== previewCopyAttemptRef.current) return;
                    onSetPreviewCopied(true);
                    previewCopyTimerRef.current = window.setTimeout(() => {
                      if (attemptId === previewCopyAttemptRef.current) {
                        onSetPreviewCopied(false);
                      }
                      previewCopyTimerRef.current = null;
                    }, 1600);
                  }}
                  aria-label={t("复制全部")}
                  className="inline-grid cursor-pointer place-items-center rounded-lg border border-border px-2 py-1 text-2xs font-medium text-foreground transition-[color,background-color,border-color,scale] duration-150 hover:bg-accent motion-safe:active:scale-[0.97]"
                >
                  <span
                    aria-hidden={previewCopied ? "true" : undefined}
                    className={cn(
                      "inline-flex items-center justify-center gap-1 [grid-area:1/1]",
                      previewCopied && "invisible",
                    )}
                  >
                    <Copy className="size-3 shrink-0" aria-hidden="true" />
                    <span>{t("复制全部")}</span>
                  </span>
                  <span
                    aria-hidden={previewCopied ? undefined : "true"}
                    aria-live="polite"
                    className={cn(
                      "inline-flex items-center justify-center gap-1 [grid-area:1/1]",
                      !previewCopied && "invisible",
                    )}
                  >
                    <Check className="size-3 shrink-0 text-success-foreground" aria-hidden="true" />
                    <span>{t("已复制")}</span>
                  </span>
                </button>
                <button
                  type="button"
                  aria-label={t("关闭预览")}
                  onClick={onClosePreviewPastedText}
                  className="inline-flex size-7 cursor-pointer items-center justify-center rounded-lg border border-border text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              </div>
            </div>
            <div className="flex-1 overflow-auto bg-background/70 p-4">
              <pre className="m-0 whitespace-pre-wrap break-all font-mono text-xs leading-relaxed text-foreground">
                {previewPastedText.content.length > PASTED_TEXT_PREVIEW_CHAR_LIMIT
                  ? `${previewPastedText.content.slice(0, PASTED_TEXT_PREVIEW_CHAR_LIMIT)}\n…`
                  : previewPastedText.content}
              </pre>
            </div>
          </div>
        </div>
      )}

      {lightboxAttachment && (
        <div
          id="zeus-image-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label={lightboxAttachment.name}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-xs"
          onClick={onCloseLightbox}
        >
          <div
            className="relative flex max-h-[92vh] max-w-[92vw] flex-col overflow-hidden rounded-2xl border border-border bg-card shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-4 border-b border-border/70 px-4 py-2.5 text-xs">
              <div className="flex min-w-0 items-center gap-2">
                <span className="truncate font-medium text-foreground">
                  {lightboxAttachment.name}
                </span>
                {lightboxAttachment.sizeBytes ? (
                  <span className="shrink-0 font-mono text-3xs text-muted-foreground">
                    {formatAttachmentBytes(lightboxAttachment.sizeBytes)}
                  </span>
                ) : null}
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <a
                  href={lightboxAttachment.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 rounded-lg border border-border px-2 py-1 text-2xs font-medium text-foreground transition-colors hover:bg-accent"
                >
                  <ExternalLink className="size-3" />
                  <span>{t("在新标签页打开原图")}</span>
                </a>
                <button
                  type="button"
                  aria-label={t("关闭预览")}
                  onClick={onCloseLightbox}
                  className="inline-flex size-7 cursor-pointer items-center justify-center rounded-lg border border-border text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              </div>
            </div>
            <div className="flex items-center justify-center overflow-auto bg-background/80 p-4">
              <img
                src={lightboxAttachment.url}
                alt={lightboxAttachment.name}
                className="media-inner-outline max-h-[78vh] max-w-[86vw] rounded-lg object-contain"
              />
            </div>
          </div>
        </div>
      )}
      <CommandPalette
        open={commandPaletteOpen}
        onClose={onCloseCommandPalette}
        commands={commandPaletteCommands}
      />

      <ShortcutsDialog
        open={shortcutsOpen}
        onClose={onCloseShortcuts}
        onOpenSettings={onOpenSettings}
      />

      <VerificationEvidenceModal
        receipt={activeEvidenceReceipt}
        onClose={onCloseEvidenceReceipt}
      />
    </>
  );
}

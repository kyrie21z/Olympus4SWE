import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type Dispatch,
  type DragEvent,
  type MutableRefObject,
  type RefObject,
  type SetStateAction,
} from "react";

import { uploadZeusAttachment } from "../../api/zeusClient";
import { useT } from "../../i18n";
import { extractClipboardImageFiles, isSupportedImageFile } from "../../lib/clipboard";
import {
  createPastedTextItem,
  LARGE_PASTE_CHAR_THRESHOLD,
  MAX_PASTE_TEXT_ITEMS,
  stripInvisibleUnicode,
  type PastedTextItem,
} from "../../lib/composerUtils";
import {
  makeLocalAttachmentId,
  MAX_COMPOSER_ATTACHMENT_BYTES,
  MAX_COMPOSER_ATTACHMENTS,
} from "./helpers";
import type { ComposerAttachmentItem, LightboxAttachment } from "./types";

export interface UseZeusComposerAttachmentsArgs {
  targetThreadId: string | null;
  composerRef: RefObject<HTMLTextAreaElement | null>;
  draftRef: MutableRefObject<string>;
  historyCursorRef: MutableRefObject<number | null>;
  pastedTextsRef: MutableRefObject<PastedTextItem[]>;
  previewPastedText: PastedTextItem | null;
  setDraft: Dispatch<SetStateAction<string>>;
  setPastedTexts: Dispatch<SetStateAction<PastedTextItem[]>>;
  setPreviewPastedText: Dispatch<SetStateAction<PastedTextItem | null>>;
  setSlashDismissedQuery: Dispatch<SetStateAction<string | null>>;
}

export function useZeusComposerAttachments({
  targetThreadId,
  composerRef,
  draftRef,
  historyCursorRef,
  pastedTextsRef,
  previewPastedText,
  setDraft,
  setPastedTexts,
  setPreviewPastedText,
  setSlashDismissedQuery,
}: UseZeusComposerAttachmentsArgs) {
  const t = useT();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const dragDepthRef = useRef<number>(0);
  const [composerAttachments, setComposerAttachments] = useState<ComposerAttachmentItem[]>([]);
  const composerAttachmentsRef = useRef<ComposerAttachmentItem[]>([]);
  const [isDraggingImages, setIsDraggingImages] = useState(false);
  const [attachmentNotice, setAttachmentNotice] = useState<string | null>(null);
  const [lightboxAttachment, setLightboxAttachment] = useState<LightboxAttachment | null>(null);
  const [unicodeNotice, setUnicodeNotice] = useState<string | null>(null);
  const unicodeNoticeTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (unicodeNoticeTimerRef.current !== null) {
        window.clearTimeout(unicodeNoticeTimerRef.current);
      }
    };
  }, []);

  const showUnicodeNotice = useCallback((message: string) => {
    setUnicodeNotice(message);
    if (unicodeNoticeTimerRef.current !== null) {
      window.clearTimeout(unicodeNoticeTimerRef.current);
    }
    unicodeNoticeTimerRef.current = window.setTimeout(() => {
      setUnicodeNotice(null);
      unicodeNoticeTimerRef.current = null;
    }, 6000);
  }, []);

  const clearComposerAttachments = useCallback(() => {
    setComposerAttachments((prev) => {
      for (const item of prev) {
        URL.revokeObjectURL(item.previewUrl);
      }
      return [];
    });
    setAttachmentNotice(null);
  }, []);

  const prevTargetThreadIdRef = useRef<string | null>(targetThreadId);
  useEffect(() => {
    const prev = prevTargetThreadIdRef.current;
    prevTargetThreadIdRef.current = targetThreadId;
    if (prev !== null && prev !== targetThreadId) {
      clearComposerAttachments();
    }
  }, [targetThreadId, clearComposerAttachments]);

  useEffect(() => {
    composerAttachmentsRef.current = composerAttachments;
  }, [composerAttachments]);

  useEffect(() => {
    return () => {
      for (const item of composerAttachmentsRef.current) {
        URL.revokeObjectURL(item.previewUrl);
      }
    };
  }, []);

  useEffect(() => {
    if (!lightboxAttachment && !previewPastedText) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setLightboxAttachment(null);
        setPreviewPastedText(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lightboxAttachment, previewPastedText, setPreviewPastedText]);

  const startAttachmentUpload = useCallback(
    (localId: string, file: File) => {
      void uploadZeusAttachment(file)
        .then((res) => {
          setComposerAttachments((prev) =>
            prev.map((item) =>
              item.localId === localId
                ? {
                    ...item,
                    status: "ready",
                    attachment: res.attachment,
                    name: res.attachment.name,
                    error: undefined,
                  }
                : item,
            ),
          );
        })
        .catch((err) => {
          const message = err instanceof Error ? err.message : t("上传图片失败");
          setComposerAttachments((prev) =>
            prev.map((item) =>
              item.localId === localId
                ? {
                    ...item,
                    status: "error",
                    error: message,
                  }
                : item,
            ),
          );
        });
    },
    [t],
  );

  const enqueueImageFiles = useCallback(
    (incoming: File[]) => {
      if (incoming.length === 0) return;
      const notices: string[] = [];
      const currentCount = composerAttachmentsRef.current.length;
      let remainingSlots = Math.max(0, MAX_COMPOSER_ATTACHMENTS - currentCount);
      const accepted: ComposerAttachmentItem[] = [];

      for (const file of incoming) {
        if (!isSupportedImageFile(file)) {
          notices.push(t("仅支持 PNG、JPEG、GIF、WebP 图片（不支持 SVG）"));
          continue;
        }
        if (file.size > MAX_COMPOSER_ATTACHMENT_BYTES) {
          notices.push(t("单张图片不能超过 10 MiB"));
          continue;
        }
        if (remainingSlots <= 0) {
          notices.push(t("单条消息最多附带 6 张图片"));
          break;
        }
        remainingSlots -= 1;
        const localId = makeLocalAttachmentId();
        const fallbackExt =
          file.type === "image/jpeg"
            ? "jpg"
            : file.type === "image/gif"
              ? "gif"
              : file.type === "image/webp"
                ? "webp"
                : "png";
        const displayName = file.name?.trim() || `pasted-image.${fallbackExt}`;
        accepted.push({
          localId,
          file,
          name: displayName,
          previewUrl: URL.createObjectURL(file),
          status: "uploading",
        });
      }

      if (notices.length > 0) {
        setAttachmentNotice(Array.from(new Set(notices)).join("；"));
      } else {
        setAttachmentNotice(null);
      }
      if (accepted.length === 0) return;

      setComposerAttachments((prev) => [...prev, ...accepted]);
      for (const item of accepted) {
        startAttachmentUpload(item.localId, item.file);
      }
    },
    [startAttachmentUpload, t],
  );

  const removeComposerAttachment = useCallback((localId: string) => {
    setComposerAttachments((prev) => {
      const target = prev.find((item) => item.localId === localId);
      if (target) {
        URL.revokeObjectURL(target.previewUrl);
      }
      return prev.filter((item) => item.localId !== localId);
    });
  }, []);

  const retryComposerAttachment = useCallback(
    (localId: string) => {
      const target = composerAttachmentsRef.current.find((item) => item.localId === localId);
      if (!target) return;
      setComposerAttachments((prev) =>
        prev.map((item) =>
          item.localId === localId ? { ...item, status: "uploading", error: undefined } : item,
        ),
      );
      startAttachmentUpload(localId, target.file);
    },
    [startAttachmentUpload],
  );

  const removePastedText = useCallback(
    (pasteId: string) => {
      setPastedTexts((prev) => prev.filter((item) => item.id !== pasteId));
      setPreviewPastedText((prev) => (prev?.id === pasteId ? null : prev));
    },
    [setPastedTexts, setPreviewPastedText],
  );

  const handleComposerPaste = useCallback(
    (e: ClipboardEvent<HTMLElement>) => {
      const { files, hadUnsupportedImage, readFailed } = extractClipboardImageFiles(
        e.clipboardData,
      );
      if (readFailed) {
        setAttachmentNotice(t("无法读取剪贴板中的图片，请重试或点击图片按钮选择文件"));
      } else if (hadUnsupportedImage && files.length === 0) {
        setAttachmentNotice(t("仅支持 PNG、JPEG、GIF、WebP 图片（不支持 SVG）"));
      }
      if (files.length > 0) {
        enqueueImageFiles(files);
      }

      const plainText = e.clipboardData?.getData("text/plain") ?? "";
      if (!plainText) {
        if (files.length > 0) {
          e.preventDefault();
        }
        return;
      }

      const { cleaned, removedCount } = stripInvisibleUnicode(plainText);
      if (removedCount > 0) {
        showUnicodeNotice(t("已移除 {count} 个不可见字符", { count: removedCount }));
      }

      if (cleaned.length >= LARGE_PASTE_CHAR_THRESHOLD) {
        e.preventDefault();
        if (pastedTextsRef.current.length >= MAX_PASTE_TEXT_ITEMS) {
          setAttachmentNotice(t("最多附加 8 份大段粘贴文本"));
          return;
        }
        const created = createPastedTextItem(cleaned, pastedTextsRef.current);
        setPastedTexts((prev) => [...prev, created]);
        return;
      }

      if (removedCount > 0) {
        e.preventDefault();
        const el = composerRef.current;
        const current = draftRef.current;
        const start = el ? el.selectionStart : current.length;
        const end = el ? el.selectionEnd : current.length;
        const nextDraft = `${current.slice(0, start)}${cleaned}${current.slice(end)}`;
        historyCursorRef.current = null;
        setSlashDismissedQuery(null);
        setDraft(nextDraft);
        const nextCursor = start + cleaned.length;
        window.requestAnimationFrame(() => {
          const targetEl = composerRef.current;
          if (!targetEl) return;
          targetEl.focus();
          targetEl.setSelectionRange(nextCursor, nextCursor);
        });
      }
    },
    [
      composerRef,
      draftRef,
      enqueueImageFiles,
      historyCursorRef,
      pastedTextsRef,
      setDraft,
      setPastedTexts,
      setSlashDismissedQuery,
      showUnicodeNotice,
      t,
    ],
  );

  const handleComposerDragEnter = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!Array.from(e.dataTransfer.types).includes("Files")) return;
    e.preventDefault();
    dragDepthRef.current += 1;
    setIsDraggingImages(true);
  }, []);

  const handleComposerDragOver = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!Array.from(e.dataTransfer.types).includes("Files")) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  }, []);

  const handleComposerDragLeave = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!Array.from(e.dataTransfer.types).includes("Files")) return;
    e.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) {
      setIsDraggingImages(false);
    }
  }, []);

  const handleComposerDrop = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      if (!Array.from(e.dataTransfer.types).includes("Files")) return;
      e.preventDefault();
      dragDepthRef.current = 0;
      setIsDraggingImages(false);
      const droppedFiles = Array.from(e.dataTransfer.files ?? []);
      if (droppedFiles.length > 0) {
        enqueueImageFiles(droppedFiles);
      }
    },
    [enqueueImageFiles],
  );

  const readyComposerAttachments = useMemo(
    () =>
      composerAttachments
        .filter((item) => item.status === "ready" && item.attachment)
        .map((item) => item.attachment!),
    [composerAttachments],
  );
  const hasUploadingAttachments = useMemo(
    () => composerAttachments.some((item) => item.status === "uploading"),
    [composerAttachments],
  );
  const hasFailedAttachments = useMemo(
    () => composerAttachments.some((item) => item.status === "error"),
    [composerAttachments],
  );

  return {
    fileInputRef,
    composerAttachments,
    isDraggingImages,
    attachmentNotice,
    setAttachmentNotice,
    lightboxAttachment,
    setLightboxAttachment,
    unicodeNotice,
    setUnicodeNotice,
    showUnicodeNotice,
    clearComposerAttachments,
    enqueueImageFiles,
    removeComposerAttachment,
    retryComposerAttachment,
    removePastedText,
    handleComposerPaste,
    handleComposerDragEnter,
    handleComposerDragOver,
    handleComposerDragLeave,
    handleComposerDrop,
    readyComposerAttachments,
    hasUploadingAttachments,
    hasFailedAttachments,
  };
}

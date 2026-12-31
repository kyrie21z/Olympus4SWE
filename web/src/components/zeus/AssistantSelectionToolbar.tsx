import { MessageSquareText, Quote } from "lucide-react";
import { useCallback, useEffect, useState, type RefObject } from "react";
import { createPortal } from "react-dom";

import { useT } from "../../i18n";

export interface TextSelectionPayload {
  messageId: string;
  role: "user" | "assistant";
  text: string;
}

export interface AssistantSelectionToolbarProps {
  containerRef: RefObject<HTMLElement | null>;
  onQuoteToComposer: (payload: TextSelectionPayload) => void;
  onAskInSideChat: (payload: TextSelectionPayload) => void;
}

interface FloatingSelectionState extends TextSelectionPayload {
  top: number;
  left: number;
  placement: "above" | "below";
}

function closestElement(node: Node | null): HTMLElement | null {
  if (!node) return null;
  if (node instanceof HTMLElement) return node;
  return node.parentElement;
}

function isIgnoredSelectionTarget(el: HTMLElement | null): boolean {
  if (!el) return true;
  if (
    el.closest(
      'button, input, textarea, select, [contenteditable="true"], [data-testid="zeus-selection-toolbar"]',
    )
  ) {
    return true;
  }
  const style = window.getComputedStyle(el);
  return style.userSelect === "none";
}

function clearWindowSelection(): void {
  try {
    window.getSelection()?.removeAllRanges();
  } catch {
    // ignore browser quirks
  }
}

export function AssistantSelectionToolbar({
  containerRef,
  onQuoteToComposer,
  onAskInSideChat,
}: AssistantSelectionToolbarProps) {
  const t = useT();
  const [selectionState, setSelectionState] = useState<FloatingSelectionState | null>(null);

  const inspectSelection = useCallback(() => {
    const container = containerRef.current;
    if (!container) {
      setSelectionState(null);
      return;
    }

    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
      setSelectionState(null);
      return;
    }

    const rawText = sel.toString().trim();
    if (!rawText) {
      setSelectionState(null);
      return;
    }

    const range = sel.getRangeAt(0);
    const startEl = closestElement(range.startContainer);
    const endEl = closestElement(range.endContainer);
    const commonEl = closestElement(range.commonAncestorContainer);

    if (
      !startEl ||
      !endEl ||
      !commonEl ||
      !container.contains(startEl) ||
      !container.contains(endEl)
    ) {
      setSelectionState(null);
      return;
    }

    if (isIgnoredSelectionTarget(startEl) || isIgnoredSelectionTarget(endEl)) {
      setSelectionState(null);
      return;
    }

    const startMsg = startEl.closest<HTMLElement>("[data-message-id]");
    const endMsg = endEl.closest<HTMLElement>("[data-message-id]");
    if (!startMsg || !endMsg || startMsg !== endMsg) {
      setSelectionState(null);
      return;
    }

    const messageId = startMsg.getAttribute("data-message-id")?.trim();
    if (!messageId) {
      setSelectionState(null);
      return;
    }

    const rect = range.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) {
      setSelectionState(null);
      return;
    }

    const roleAttr = startMsg.getAttribute("data-role");
    const role: "user" | "assistant" = roleAttr === "user" ? "user" : "assistant";

    const margin = 12;
    const estimatedHalfWidth = 132;
    const centerX = rect.left + rect.width / 2;
    const clampedLeft = Math.min(
      Math.max(centerX, margin + estimatedHalfWidth),
      Math.max(margin + estimatedHalfWidth, window.innerWidth - margin - estimatedHalfWidth),
    );
    const placeBelow = rect.top < 56;
    const top = placeBelow ? rect.bottom + 8 : rect.top - 8;

    setSelectionState({
      messageId,
      role,
      text: rawText,
      top,
      left: clampedLeft,
      placement: placeBelow ? "below" : "above",
    });
  }, [containerRef]);

  useEffect(() => {
    let rafId = 0;
    const scheduleInspect = () => {
      window.cancelAnimationFrame(rafId);
      rafId = window.requestAnimationFrame(inspectSelection);
    };

    const handleScroll = () => {
      setSelectionState(null);
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setSelectionState(null);
      }
    };

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target instanceof HTMLElement ? event.target : null;
      if (target?.closest('[data-testid="zeus-selection-toolbar"]')) {
        return;
      }
      setSelectionState(null);
    };

    const container = containerRef.current;
    document.addEventListener("selectionchange", scheduleInspect);
    document.addEventListener("mouseup", scheduleInspect);
    document.addEventListener("keyup", scheduleInspect);
    document.addEventListener("keydown", handleKeyDown);
    document.addEventListener("pointerdown", handlePointerDown);
    container?.addEventListener("scroll", handleScroll, { passive: true });
    window.addEventListener("resize", handleScroll, { passive: true });

    return () => {
      window.cancelAnimationFrame(rafId);
      document.removeEventListener("selectionchange", scheduleInspect);
      document.removeEventListener("mouseup", scheduleInspect);
      document.removeEventListener("keyup", scheduleInspect);
      document.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("pointerdown", handlePointerDown);
      container?.removeEventListener("scroll", handleScroll);
      window.removeEventListener("resize", handleScroll);
    };
  }, [containerRef, inspectSelection]);

  if (!selectionState || typeof document === "undefined") {
    return null;
  }

  const payload: TextSelectionPayload = {
    messageId: selectionState.messageId,
    role: selectionState.role,
    text: selectionState.text,
  };

  return createPortal(
    <div
      data-testid="zeus-selection-toolbar"
      data-placement={selectionState.placement}
      role="toolbar"
      aria-label={t("选中文本引用操作")}
      style={{
        position: "fixed",
        top: selectionState.top,
        left: selectionState.left,
        transform:
          selectionState.placement === "above"
            ? "translate(-50%, -100%)"
            : "translate(-50%, 0)",
        zIndex: 60,
      }}
    >
      <div
        className={
          selectionState.placement === "above"
            ? "floating-popover-enter flex origin-bottom items-center gap-0.5 rounded-xl border border-border bg-card p-1 shadow-popover"
            : "floating-popover-enter flex origin-top items-center gap-0.5 rounded-xl border border-border bg-card p-1 shadow-popover"
        }
      >
        <button
          type="button"
          data-testid="zeus-selection-quote-btn"
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => {
            onQuoteToComposer(payload);
            clearWindowSelection();
            setSelectionState(null);
          }}
          className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg px-2 py-1 text-2xs font-medium text-foreground transition-[color,background-color,scale] duration-150 hover:bg-accent motion-safe:active:scale-[0.97]"
        >
          <Quote className="size-3 shrink-0 text-muted-foreground" aria-hidden="true" />
          <span>{t("引用到输入框")}</span>
        </button>
        <span className="h-3.5 w-px bg-border/70" aria-hidden="true" />
        <button
          type="button"
          data-testid="zeus-selection-sidechat-btn"
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => {
            onAskInSideChat(payload);
            clearWindowSelection();
            setSelectionState(null);
          }}
          className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg px-2 py-1 text-2xs font-medium text-foreground transition-[color,background-color,scale] duration-150 hover:bg-accent motion-safe:active:scale-[0.97]"
        >
          <MessageSquareText className="size-3 shrink-0 text-muted-foreground" aria-hidden="true" />
          <span>{t("在 Side Chat 追问")}</span>
        </button>
      </div>
    </div>,
    document.body,
  );
}

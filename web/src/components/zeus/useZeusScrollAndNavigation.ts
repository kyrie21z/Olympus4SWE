import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import type {
  ZeusMessageView,
  ZeusThreadDetailResponse,
  ZeusTurnStatus,
} from "../../api/zeusClient";
import {
  computeTimelineScrollState,
  readZeusScrollPosition,
  resolveRestoreScrollTarget,
  writeZeusScrollPosition,
} from "../../lib/zeusScrollMemory";
import type { AppRoute } from "../../state/routes";
import { MESSAGE_NAV_HIGHLIGHT_MS } from "./helpers";

export interface UseZeusScrollAndNavigationArgs {
  activeMode: "zeus" | "context" | "settings";
  targetThreadId: string | null;
  activeDetail: ZeusThreadDetailResponse | null;
  allChronologicalMessages: ZeusMessageView[];
  totalRenderedItems: number;
  isTurnRunning: boolean;
  activeTurn: ZeusTurnStatus | null;
  queuedCount: number;
  sendError: string | null;
  dockExpanded: boolean;
  hasVisibleDock: boolean;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
}

export function useZeusScrollAndNavigation({
  activeMode,
  targetThreadId,
  activeDetail,
  allChronologicalMessages,
  totalRenderedItems,
  isTurnRunning,
  activeTurn,
  queuedCount,
  sendError,
  dockExpanded,
  hasVisibleDock,
  onNavigate,
}: UseZeusScrollAndNavigationArgs) {
  const [highlightedMessageId, setHighlightedMessageId] = useState<string | null>(null);
  const pendingFocusMessageIdRef = useRef<string | null>(null);
  const highlightTimerRef = useRef<number | null>(null);
  const navCursorRef = useRef<number | null>(null);

  const timelineScrollRef = useRef<HTMLDivElement>(null);
  const isNearBottomRef = useRef<boolean>(true);
  const hydratedScrollKeyRef = useRef<string | null>(null);
  const restoringScrollRef = useRef<boolean>(false);
  const expectedProgrammaticScrollTopRef = useRef<number | null>(null);
  const restoringRafRef = useRef<number | null>(null);
  const scrollingToEndRef = useRef<boolean>(false);
  const scrollingToEndTimerRef = useRef<number | null>(null);
  const [showScrollToEnd, setShowScrollToEnd] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);

  const highlightMessageInDom = useCallback(
    (messageId: string, durationMs = 2200): boolean => {
      const targetEl = document.querySelector(`[data-message-id="${CSS.escape(messageId)}"]`);
      if (!(targetEl instanceof HTMLElement)) return false;
      setHighlightedMessageId(messageId);
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current);
      }
      targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
      highlightTimerRef.current = window.setTimeout(() => {
        setHighlightedMessageId((cur) => (cur === messageId ? null : cur));
      }, durationMs);
      return true;
    },
    [],
  );

  const handleFocusRailMessage = useCallback(
    (messageId: string, msgThreadId?: string) => {
      if (highlightMessageInDom(messageId)) {
        pendingFocusMessageIdRef.current = null;
        return;
      }
      if (msgThreadId) {
        pendingFocusMessageIdRef.current = messageId;
        onNavigate({ kind: "zeus", threadId: msgThreadId });
      }
    },
    [highlightMessageInDom, onNavigate],
  );

  const navigateTimelineMessages = useCallback(
    (direction: "prev" | "next"): boolean => {
      const total = allChronologicalMessages.length;
      if (total === 0) return false;
      let nextIdx: number;
      if (direction === "prev") {
        nextIdx =
          navCursorRef.current === null ? total - 1 : Math.max(0, navCursorRef.current - 1);
      } else {
        nextIdx =
          navCursorRef.current === null
            ? total - 1
            : Math.min(total - 1, navCursorRef.current + 1);
      }
      navCursorRef.current = nextIdx;
      const target = allChronologicalMessages[nextIdx];
      if (!target) return false;
      return highlightMessageInDom(target.message_id, MESSAGE_NAV_HIGHLIGHT_MS);
    },
    [allChronologicalMessages, highlightMessageInDom],
  );

  useEffect(() => {
    navCursorRef.current = null;
  }, [targetThreadId, allChronologicalMessages.length]);

  useEffect(() => {
    if (activeMode !== "zeus") return;
    function onWindowKeyDown(e: KeyboardEvent) {
      if (e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
      if (!e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
      const active = document.activeElement;
      if (
        active instanceof HTMLElement &&
        (active.tagName === "INPUT" ||
          active.tagName === "TEXTAREA" ||
          active.tagName === "SELECT" ||
          active.isContentEditable)
      ) {
        return;
      }
      if (navigateTimelineMessages(e.key === "ArrowUp" ? "prev" : "next")) {
        e.preventDefault();
      }
    }
    window.addEventListener("keydown", onWindowKeyDown);
    return () => window.removeEventListener("keydown", onWindowKeyDown);
  }, [activeMode, navigateTimelineMessages]);

  // Complete deferred scroll/highlight once a cross-chapter focus navigation finishes loading
  useEffect(() => {
    const pendingId = pendingFocusMessageIdRef.current;
    if (!pendingId) return;
    if (highlightMessageInDom(pendingId) || Boolean(activeDetail)) {
      pendingFocusMessageIdRef.current = null;
    }
  }, [activeDetail, allChronologicalMessages, highlightMessageInDom]);

  const hasTargetChapterLoaded = Boolean(activeDetail);
  const hasTimelineContent = totalRenderedItems > 0 || isTurnRunning;

  const cancelScrollingToEnd = useCallback(() => {
    scrollingToEndRef.current = false;
    if (scrollingToEndTimerRef.current !== null) {
      window.clearTimeout(scrollingToEndTimerRef.current);
      scrollingToEndTimerRef.current = null;
    }
  }, []);

  const clearRestoringGuard = useCallback(() => {
    restoringScrollRef.current = false;
    expectedProgrammaticScrollTopRef.current = null;
    if (restoringRafRef.current !== null) {
      window.cancelAnimationFrame(restoringRafRef.current);
      restoringRafRef.current = null;
    }
  }, []);

  const applyProgrammaticScrollTop = useCallback(
    (node: HTMLDivElement, targetTop: number) => {
      if (restoringRafRef.current !== null) {
        window.cancelAnimationFrame(restoringRafRef.current);
        restoringRafRef.current = null;
      }
      restoringScrollRef.current = true;
      node.scrollTop = targetTop;
      expectedProgrammaticScrollTopRef.current = node.scrollTop;
      restoringRafRef.current = window.requestAnimationFrame(() => {
        restoringScrollRef.current = false;
        expectedProgrammaticScrollTopRef.current = null;
        restoringRafRef.current = null;
      });
    },
    [],
  );

  useEffect(() => {
    return () => {
      cancelScrollingToEnd();
      clearRestoringGuard();
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current);
      }
    };
  }, [cancelScrollingToEnd, clearRestoringGuard]);

  const handleTimelineScroll = useCallback(() => {
    const el = timelineScrollRef.current;
    if (!el) return;
    if (
      activeMode !== "zeus" ||
      !targetThreadId ||
      !hasTargetChapterLoaded ||
      hydratedScrollKeyRef.current !== targetThreadId
    ) {
      return;
    }
    if (el.clientHeight <= 0 || el.scrollHeight <= 0) return;

    if (restoringScrollRef.current) {
      const expected = expectedProgrammaticScrollTopRef.current;
      clearRestoringGuard();
      if (expected !== null && Math.abs(el.scrollTop - expected) <= 1) {
        return;
      }
    }

    const scrollState = computeTimelineScrollState(el);
    if (scrollingToEndRef.current) {
      if (scrollState.nearBottom) {
        cancelScrollingToEnd();
        isNearBottomRef.current = true;
        setShowScrollToEnd(false);
        writeZeusScrollPosition(targetThreadId, {
          scrollTop: scrollState.scrollTop,
          nearBottom: true,
        });
      }
      return;
    }

    isNearBottomRef.current = scrollState.nearBottom;
    setShowScrollToEnd(scrollState.showScrollToEnd);
    writeZeusScrollPosition(targetThreadId, {
      scrollTop: scrollState.scrollTop,
      nearBottom: scrollState.nearBottom,
    });
  }, [
    activeMode,
    cancelScrollingToEnd,
    clearRestoringGuard,
    hasTargetChapterLoaded,
    targetThreadId,
  ]);

  const scrollToTimelineEnd = useCallback(
    (behavior: ScrollBehavior = "smooth") => {
      isNearBottomRef.current = true;
      setShowScrollToEnd(false);
      const el = timelineScrollRef.current;
      if (el) {
        if (targetThreadId) {
          writeZeusScrollPosition(targetThreadId, {
            scrollTop: Math.max(0, el.scrollHeight - el.clientHeight),
            nearBottom: true,
          });
        }
        if (behavior === "smooth") {
          cancelScrollingToEnd();
          scrollingToEndRef.current = true;
          scrollingToEndTimerRef.current = window.setTimeout(() => {
            cancelScrollingToEnd();
          }, 1200);
          el.scrollTo({ top: el.scrollHeight, behavior });
        } else {
          cancelScrollingToEnd();
          applyProgrammaticScrollTop(el, el.scrollHeight);
        }
      } else {
        endRef.current?.scrollIntoView({ behavior, block: "end" });
      }
    },
    [applyProgrammaticScrollTop, cancelScrollingToEnd, targetThreadId],
  );

  // Restore saved per-chapter scroll position instantaneously before paint (no smooth replay)
  // when entering Zeus mode or switching chapters, and auto-follow new items/turns only while near bottom.
  useLayoutEffect(() => {
    if (activeMode !== "zeus") {
      cancelScrollingToEnd();
      clearRestoringGuard();
      hydratedScrollKeyRef.current = null;
      return;
    }
    if (!targetThreadId || !hasTargetChapterLoaded || !hasTimelineContent) {
      if (hydratedScrollKeyRef.current !== targetThreadId) {
        cancelScrollingToEnd();
        clearRestoringGuard();
        hydratedScrollKeyRef.current = null;
      }
      return;
    }
    const el = timelineScrollRef.current;
    if (!el) {
      cancelScrollingToEnd();
      clearRestoringGuard();
      hydratedScrollKeyRef.current = null;
      return;
    }

    const needsRestore = hydratedScrollKeyRef.current !== targetThreadId;
    if (needsRestore) {
      cancelScrollingToEnd();
      if (pendingFocusMessageIdRef.current) {
        if (el.clientHeight > 0 && el.scrollHeight > 0) {
          const focusState = computeTimelineScrollState(el);
          isNearBottomRef.current = focusState.nearBottom;
          setShowScrollToEnd(focusState.showScrollToEnd);
        }
        hydratedScrollKeyRef.current = targetThreadId;
        return;
      }
      const saved = readZeusScrollPosition(targetThreadId);
      const applyInstantRestore = (): boolean => {
        const node = timelineScrollRef.current;
        if (!node || node.clientHeight <= 0 || node.scrollHeight <= 0) return false;
        const target = resolveRestoreScrollTarget(saved, node);
        applyProgrammaticScrollTop(
          node,
          target.nearBottom ? node.scrollHeight : target.targetScrollTop,
        );
        const actual = computeTimelineScrollState(node);
        const nearBottom = target.nearBottom ? true : actual.nearBottom;
        const showButton = target.nearBottom ? false : actual.showScrollToEnd;
        isNearBottomRef.current = nearBottom;
        setShowScrollToEnd(showButton);
        hydratedScrollKeyRef.current = targetThreadId;
        return true;
      };

      if (!applyInstantRestore()) {
        const rafId = window.requestAnimationFrame(() => {
          applyInstantRestore();
        });
        return () => window.cancelAnimationFrame(rafId);
      }
      return;
    }

    if (isNearBottomRef.current) {
      cancelScrollingToEnd();
      applyProgrammaticScrollTop(el, el.scrollHeight);
      setShowScrollToEnd(false);
      if (el.clientHeight > 0 && el.scrollHeight > 0) {
        writeZeusScrollPosition(targetThreadId, {
          scrollTop: el.scrollTop,
          nearBottom: true,
        });
      }
    }
  }, [
    activeMode,
    activeTurn?.status,
    activeTurn?.steer_count,
    activeTurn?.turn_id,
    applyProgrammaticScrollTop,
    cancelScrollingToEnd,
    clearRestoringGuard,
    hasTargetChapterLoaded,
    hasTimelineContent,
    isTurnRunning,
    queuedCount,
    sendError,
    targetThreadId,
    totalRenderedItems,
  ]);

  // Keep timeline anchored to bottom when Composer Dock toggles/expands while already near bottom.
  useLayoutEffect(() => {
    if (
      activeMode !== "zeus" ||
      !targetThreadId ||
      !hasTargetChapterLoaded ||
      !hasTimelineContent ||
      !isNearBottomRef.current
    ) {
      return;
    }
    const el = timelineScrollRef.current;
    if (!el || el.clientHeight <= 0 || el.scrollHeight <= 0) return;
    cancelScrollingToEnd();
    applyProgrammaticScrollTop(el, el.scrollHeight);
    setShowScrollToEnd(false);
    writeZeusScrollPosition(targetThreadId, {
      scrollTop: el.scrollTop,
      nearBottom: true,
    });
  }, [
    activeMode,
    applyProgrammaticScrollTop,
    cancelScrollingToEnd,
    dockExpanded,
    hasTargetChapterLoaded,
    hasTimelineContent,
    hasVisibleDock,
    targetThreadId,
  ]);

  const snapToBottomForSubmit = useCallback(
    (threadIdToPersist: string | null) => {
      cancelScrollingToEnd();
      isNearBottomRef.current = true;
      setShowScrollToEnd(false);
      if (threadIdToPersist) {
        const el = timelineScrollRef.current;
        if (el) {
          applyProgrammaticScrollTop(el, el.scrollHeight);
        }
        writeZeusScrollPosition(threadIdToPersist, {
          scrollTop: el ? el.scrollTop : 0,
          nearBottom: true,
        });
      }
    },
    [applyProgrammaticScrollTop, cancelScrollingToEnd],
  );

  return {
    timelineScrollRef,
    endRef,
    highlightedMessageId,
    showScrollToEnd,
    handleFocusRailMessage,
    navigateTimelineMessages,
    cancelScrollingToEnd,
    handleTimelineScroll,
    scrollToTimelineEnd,
    snapToBottomForSubmit,
  };
}

import { useCallback, useEffect, useRef, useState } from "react";

export function useZeusSidebarState() {
  const [sidebarPinned, setSidebarPinned] = useState(false);
  const [sidebarHovered, setSidebarHovered] = useState(false);
  const suppressHoverRef = useRef(false);
  const hoverCloseTimerRef = useRef<number | null>(null);
  const projectInteractionActiveRef = useRef(false);
  const sidebarPointerInsideRef = useRef(false);

  const isSidebarPeek = !sidebarPinned && sidebarHovered;
  const isSidebarVisible = sidebarPinned || isSidebarPeek;

  const clearHoverCloseTimer = useCallback(() => {
    if (hoverCloseTimerRef.current !== null) {
      window.clearTimeout(hoverCloseTimerRef.current);
      hoverCloseTimerRef.current = null;
    }
  }, []);

  const openHoverPeek = useCallback(() => {
    sidebarPointerInsideRef.current = true;
    if (sidebarPinned || suppressHoverRef.current) return;
    clearHoverCloseTimer();
    setSidebarHovered(true);
  }, [clearHoverCloseTimer, sidebarPinned]);

  const scheduleCloseHoverPeek = useCallback(() => {
    sidebarPointerInsideRef.current = false;
    if (projectInteractionActiveRef.current) return;
    clearHoverCloseTimer();
    hoverCloseTimerRef.current = window.setTimeout(() => {
      hoverCloseTimerRef.current = null;
      if (projectInteractionActiveRef.current) return;
      suppressHoverRef.current = false;
      setSidebarHovered(false);
    }, 140);
  }, [clearHoverCloseTimer]);

  const handleToggleSidebarPin = useCallback(() => {
    clearHoverCloseTimer();
    if (sidebarPinned) {
      suppressHoverRef.current = true;
      setSidebarHovered(false);
      setSidebarPinned(false);
    } else {
      suppressHoverRef.current = false;
      setSidebarHovered(false);
      setSidebarPinned(true);
    }
  }, [clearHoverCloseTimer, sidebarPinned]);

  const dismissPeekOnSelect = useCallback(() => {
    if (!sidebarPinned) {
      clearHoverCloseTimer();
      setSidebarHovered(false);
    }
  }, [clearHoverCloseTimer, sidebarPinned]);

  const handleProjectInteractionActiveChange = useCallback(
    (active: boolean) => {
      projectInteractionActiveRef.current = active;
      if (active) {
        clearHoverCloseTimer();
      } else if (!sidebarPinned && !sidebarPointerInsideRef.current) {
        scheduleCloseHoverPeek();
      }
    },
    [clearHoverCloseTimer, scheduleCloseHoverPeek, sidebarPinned],
  );

  useEffect(() => {
    return () => clearHoverCloseTimer();
  }, [clearHoverCloseTimer]);

  return {
    sidebarPinned,
    isSidebarPeek,
    isSidebarVisible,
    openHoverPeek,
    scheduleCloseHoverPeek,
    handleToggleSidebarPin,
    dismissPeekOnSelect,
    handleProjectInteractionActiveChange,
  };
}

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";

import {
  getZeusRuntimeConfig,
  type ZeusMessageView,
  type ZeusProjectView,
  type ZeusThreadDetailResponse,
  type ZeusTurnStatus,
} from "../../api/zeusClient";
import {
  INITIAL_PROJECT_RAIL_STATE,
  collapseProjectRailState,
  dismissProjectRailState,
  openProjectRailState,
  resolveRecallProjectSlug,
  toggleProjectRailFromTopbar,
  type ProjectRailMeta,
  type ProjectRailState,
} from "../../lib/projectRailState";
import {
  INITIAL_RIGHT_PANEL_STATE,
  closeRightPanel,
  openRightPanelForTab,
  setRightPanelTab,
  toggleRightPanelSideChat,
  toggleRightPanelWidth,
  type RightPanelState,
  type RightPanelTab,
} from "../../lib/rightPanelState";

export interface UseZeusProjectRailArgs {
  activeMode: "zeus" | "context" | "settings";
  activeDetail: ZeusThreadDetailResponse | null;
  activeTurn: ZeusTurnStatus | null;
  allChronologicalMessages: ZeusMessageView[];
  projects: ZeusProjectView[];
  setMoreMenuOpen: Dispatch<SetStateAction<boolean>>;
  setShortcutsOpen: Dispatch<SetStateAction<boolean>>;
}

export function useZeusProjectRail({
  activeMode,
  activeDetail,
  activeTurn,
  allChronologicalMessages,
  projects,
  setMoreMenuOpen,
  setShortcutsOpen,
}: UseZeusProjectRailArgs) {
  const [projectRailState, setProjectRailState] = useState<ProjectRailState>(
    INITIAL_PROJECT_RAIL_STATE,
  );
  const projectRailStateRef = useRef<ProjectRailState>(INITIAL_PROJECT_RAIL_STATE);
  const [rightPanelState, setRightPanelState] = useState<RightPanelState>(
    INITIAL_RIGHT_PANEL_STATE,
  );
  const rightPanelStateRef = useRef<RightPanelState>(INITIAL_RIGHT_PANEL_STATE);

  const [projectRailEmptyOpen, setProjectRailEmptyOpen] = useState(false);
  const projectRailSlug = projectRailState.activeSlug;
  const projectRailMeta = projectRailState.meta;
  const [projectRailRefresh, setProjectRailRefresh] = useState(0);
  const [autoPullDrawer, setAutoPullDrawer] = useState<boolean | null>(null);
  const seenAutoPullKeysRef = useRef<Set<string>>(new Set());
  const activeAutoPullTurnRef = useRef<{ turnId: string; slug: string } | null>(null);

  const commitProjectRailState = useCallback((next: ProjectRailState) => {
    projectRailStateRef.current = next;
    setProjectRailState(next);
  }, []);

  const commitRightPanelState = useCallback((next: RightPanelState) => {
    rightPanelStateRef.current = next;
    setRightPanelState(next);
  }, []);

  useEffect(() => {
    let active = true;
    void getZeusRuntimeConfig()
      .then((res) => {
        if (active && res.config) {
          setAutoPullDrawer(Boolean(res.config.auto_pull_project_drawer));
        }
      })
      .catch(() => {
        if (active) setAutoPullDrawer(true);
      });
    return () => {
      active = false;
    };
  }, []);

  const openProjectRail = useCallback(
    (slug: string, meta?: ProjectRailMeta) => {
      const panel = rightPanelStateRef.current;
      const next = openProjectRailState(projectRailStateRef.current, slug, meta);
      commitProjectRailState(next);
      const isActiveOtherTab =
        Boolean(meta?.autoPulled) && panel.open && panel.activeTab !== "project_qa";
      if (next.expanded && !isActiveOtherTab) {
        commitRightPanelState(openRightPanelForTab(panel, "project_qa"));
      }
      setProjectRailEmptyOpen(false);
      setProjectRailRefresh((n) => n + 1);
    },
    [commitProjectRailState, commitRightPanelState],
  );

  const markProjectAutoPullSeen = useCallback(
    (slug: string | null) => {
      if (!slug) return;
      if (activeTurn?.turn_id) {
        seenAutoPullKeysRef.current.add(`turn:${activeTurn.turn_id}:${slug}`);
        activeAutoPullTurnRef.current = { turnId: activeTurn.turn_id, slug };
      }
      for (const msg of allChronologicalMessages.slice(-2)) {
        if (msg.project_slug === slug) {
          seenAutoPullKeysRef.current.add(`msg:${msg.message_id}:${slug}`);
        }
      }
    },
    [activeTurn?.turn_id, allChronologicalMessages],
  );

  const handleCollapseProjectRail = useCallback(() => {
    const current = projectRailStateRef.current;
    markProjectAutoPullSeen(current.activeSlug);
    commitProjectRailState(collapseProjectRailState(current));
    commitRightPanelState(closeRightPanel(rightPanelStateRef.current));
  }, [commitProjectRailState, commitRightPanelState, markProjectAutoPullSeen]);

  const handleDismissProjectRail = useCallback(() => {
    const current = projectRailStateRef.current;
    markProjectAutoPullSeen(current.activeSlug);
    commitProjectRailState(dismissProjectRailState(current));
    commitRightPanelState(closeRightPanel(rightPanelStateRef.current));
  }, [commitProjectRailState, commitRightPanelState, markProjectAutoPullSeen]);

  const handleToggleProjectRailExpanded = useCallback(() => {
    const current = projectRailStateRef.current;
    const panel = rightPanelStateRef.current;
    if (panel.open) {
      markProjectAutoPullSeen(current.activeSlug);
      commitProjectRailState(collapseProjectRailState(current));
      commitRightPanelState(closeRightPanel(panel));
      return;
    }
    if (!current.activeSlug) return;
    commitProjectRailState({
      ...current,
      lastSlug: current.activeSlug,
      expanded: true,
    });
    commitRightPanelState(openRightPanelForTab(panel, "project_qa"));
    setProjectRailRefresh((n) => n + 1);
  }, [commitProjectRailState, commitRightPanelState, markProjectAutoPullSeen]);

  const handleSelectRightPanelTab = useCallback(
    (tab: RightPanelTab) => {
      const current = projectRailStateRef.current;
      commitRightPanelState(setRightPanelTab(rightPanelStateRef.current, tab));
      if (tab === "project_qa") {
        const targetSlug = resolveRecallProjectSlug({
          currentRailSlug: current.activeSlug,
          lastRailSlug: current.lastSlug,
          activeTurnProjectSlug: activeTurn?.resolved_project_slug,
          messages: allChronologicalMessages,
          projects,
        });
        if (targetSlug) {
          commitProjectRailState(
            openProjectRailState(current, targetSlug, {
              source: current.meta?.source ?? "topbar_toggle",
              autoPulled: false,
            }),
          );
        }
        setProjectRailRefresh((n) => n + 1);
      } else {
        if (current.expanded) {
          commitProjectRailState(collapseProjectRailState(current));
        }
        if (tab === "diff") {
          setProjectRailRefresh((n) => n + 1);
        }
      }
    },
    [
      activeTurn?.resolved_project_slug,
      allChronologicalMessages,
      commitProjectRailState,
      commitRightPanelState,
      projects,
    ],
  );

  const handleToggleSideChat = useCallback(() => {
    setMoreMenuOpen(false);
    setShortcutsOpen(false);
    setProjectRailEmptyOpen(false);
    const nextPanel = toggleRightPanelSideChat(rightPanelStateRef.current);
    commitRightPanelState(nextPanel);
    if (!nextPanel.open) {
      const current = projectRailStateRef.current;
      if (current.expanded) {
        commitProjectRailState(collapseProjectRailState(current));
      }
    }
  }, [commitProjectRailState, commitRightPanelState, setMoreMenuOpen, setShortcutsOpen]);

  const handleOpenSideChat = useCallback(() => {
    setMoreMenuOpen(false);
    setShortcutsOpen(false);
    setProjectRailEmptyOpen(false);
    commitRightPanelState(openRightPanelForTab(rightPanelStateRef.current, "side_chat"));
  }, [commitRightPanelState, setMoreMenuOpen, setShortcutsOpen]);

  const handleToggleRightPanelWidth = useCallback(() => {
    commitRightPanelState(toggleRightPanelWidth(rightPanelStateRef.current));
  }, [commitRightPanelState]);

  const recallProjectSlug = useMemo(
    () =>
      resolveRecallProjectSlug({
        currentRailSlug: projectRailState.activeSlug,
        lastRailSlug: projectRailState.lastSlug,
        activeTurnProjectSlug: activeTurn?.resolved_project_slug,
        messages: allChronologicalMessages,
        projects,
      }),
    [
      projectRailState.activeSlug,
      projectRailState.lastSlug,
      activeTurn?.resolved_project_slug,
      allChronologicalMessages,
      projects,
    ],
  );

  const recallProjectTitle = useMemo(() => {
    if (!recallProjectSlug) return null;
    return projects.find((p) => p.slug === recallProjectSlug)?.name ?? recallProjectSlug;
  }, [projects, recallProjectSlug]);

  const isDrawerOpen = activeMode === "zeus" && rightPanelState.open;
  const isProjectRailOpen =
    isDrawerOpen &&
    projectRailSlug !== null &&
    rightPanelState.activeTab === "project_qa";
  const isSideChatOpen = isDrawerOpen && rightPanelState.activeTab === "side_chat";

  useEffect(() => {
    if (recallProjectSlug !== null || activeMode !== "zeus") {
      setProjectRailEmptyOpen(false);
    }
  }, [recallProjectSlug, activeMode]);

  const handleToggleProjectRailFromTopbar = useCallback(() => {
    setMoreMenuOpen(false);
    setShortcutsOpen(false);

    const panel = rightPanelStateRef.current;
    const current = projectRailStateRef.current;

    // If drawer is open on Project Q&A, always collapse cleanly on first click
    if (panel.open && panel.activeTab === "project_qa") {
      setProjectRailEmptyOpen(false);
      markProjectAutoPullSeen(current.activeSlug);
      commitProjectRailState(collapseProjectRailState(current));
      commitRightPanelState(closeRightPanel(panel));
      return;
    }

    // If drawer is open on another tab (Side Chat / Diff), switch directly to Project Q&A if a project exists
    if (panel.open && panel.activeTab !== "project_qa") {
      const targetSlug = resolveRecallProjectSlug({
        currentRailSlug: current.activeSlug,
        lastRailSlug: current.lastSlug,
        activeTurnProjectSlug: activeTurn?.resolved_project_slug,
        messages: allChronologicalMessages,
        projects,
      });
      if (!targetSlug) {
        setProjectRailEmptyOpen((prev) => !prev);
        return;
      }
      setProjectRailEmptyOpen(false);
      commitProjectRailState(openProjectRailState(current, targetSlug, { autoPulled: false }));
      commitRightPanelState(openRightPanelForTab(panel, "project_qa"));
      setProjectRailRefresh((n) => n + 1);
      return;
    }

    const result = toggleProjectRailFromTopbar(current, {
      activeTurnProjectSlug: activeTurn?.resolved_project_slug,
      messages: allChronologicalMessages,
      projects,
    });
    if (result.outcome === "no_project") {
      setProjectRailEmptyOpen((prev) => !prev);
      return;
    }
    setProjectRailEmptyOpen(false);
    if (result.outcome === "collapsed") {
      markProjectAutoPullSeen(result.targetSlug);
      commitProjectRailState(result.state);
      commitRightPanelState(closeRightPanel(panel));
      return;
    }
    commitProjectRailState(result.state);
    commitRightPanelState(openRightPanelForTab(panel, "project_qa"));
    setProjectRailRefresh((n) => n + 1);
  }, [
    activeTurn?.resolved_project_slug,
    allChronologicalMessages,
    commitProjectRailState,
    commitRightPanelState,
    markProjectAutoPullSeen,
    projects,
    setMoreMenuOpen,
    setShortcutsOpen,
  ]);

  const isProjectContextBuried = useCallback(
    (slug: string, currentTurnMsgIds: Set<string> = new Set()): boolean => {
      const priorMessages = allChronologicalMessages.filter(
        (m) => !currentTurnMsgIds.has(m.message_id),
      );
      let lastSameIdx = -1;
      for (let i = priorMessages.length - 1; i >= 0; i -= 1) {
        if (priorMessages[i].project_slug === slug) {
          lastSameIdx = i;
          break;
        }
      }
      if (lastSameIdx === -1) {
        const proj = projects.find((p) => p.slug === slug);
        // Earlier Q&A exists in storage outside the currently loaded chapters
        return Boolean(proj && (proj.message_count ?? 0) >= 2);
      }
      const lastSame = priorMessages[lastSameIdx];
      // Buried if another project's or global message intervened after lastSame
      for (let i = lastSameIdx + 1; i < priorMessages.length; i += 1) {
        if (priorMessages[i].project_slug !== slug) {
          return true;
        }
      }
      // Or if lastSame belongs to an earlier generation than the active chapter
      const activeGen = activeDetail?.thread.generation ?? 0;
      if ((lastSame.generation ?? 0) < activeGen) {
        return true;
      }
      return false;
    },
    [allChronologicalMessages, projects, activeDetail?.thread.generation],
  );

  // Auto-pull right Project Q&A Drawer mid-turn as soon as Step-0 Router or Step-1 Tool binds project
  useEffect(() => {
    if (activeMode !== "zeus" || autoPullDrawer !== true) return;
    const resolvedSlug = activeTurn?.resolved_project_slug;
    if (!resolvedSlug || !activeTurn?.turn_id) return;
    const key = `turn:${activeTurn.turn_id}:${resolvedSlug}`;
    if (seenAutoPullKeysRef.current.has(key)) return;
    if (isProjectContextBuried(resolvedSlug)) {
      seenAutoPullKeysRef.current.add(key);
      activeAutoPullTurnRef.current = { turnId: activeTurn.turn_id, slug: resolvedSlug };
      openProjectRail(resolvedSlug, {
        source: activeTurn.routing_source,
        reason: activeTurn.routing_reason,
        autoPulled: true,
      });
    }
  }, [
    activeMode,
    autoPullDrawer,
    activeTurn?.turn_id,
    activeTurn?.resolved_project_slug,
    activeTurn?.routing_source,
    activeTurn?.routing_reason,
    isProjectContextBuried,
    openProjectRail,
  ]);

  // Also auto-pull right Project Q&A Drawer when a completed/loaded latest turn reveals buried context
  useEffect(() => {
    if (activeMode !== "zeus" || autoPullDrawer !== true) return;
    if (allChronologicalMessages.length === 0) return;
    const latest = allChronologicalMessages[allChronologicalMessages.length - 1];
    const slug = latest.project_slug;
    if (!slug) return;
    const key = `msg:${latest.message_id}:${slug}`;
    if (seenAutoPullKeysRef.current.has(key)) return;

    const currentTurnIds = new Set<string>([latest.message_id]);
    const relatedKeys = [key];
    if (
      latest.role === "assistant" &&
      allChronologicalMessages.length >= 2 &&
      allChronologicalMessages[allChronologicalMessages.length - 2].role === "user" &&
      allChronologicalMessages[allChronologicalMessages.length - 2].project_slug === slug
    ) {
      const pairUser = allChronologicalMessages[allChronologicalMessages.length - 2];
      currentTurnIds.add(pairUser.message_id);
      relatedKeys.push(`msg:${pairUser.message_id}:${slug}`);
    }
    // If this turn was already auto-pulled (or dismissed) mid-turn by Hook 1, don't reopen or wipe reason.
    if (
      activeAutoPullTurnRef.current?.slug === slug &&
      (activeTurn?.status === "running" ||
        relatedKeys.some((k) => seenAutoPullKeysRef.current.has(k)))
    ) {
      for (const k of relatedKeys) seenAutoPullKeysRef.current.add(k);
      if (activeTurn?.status !== "running") {
        activeAutoPullTurnRef.current = null;
      }
      return;
    }

    if (isProjectContextBuried(slug, currentTurnIds)) {
      for (const k of relatedKeys) seenAutoPullKeysRef.current.add(k);
      openProjectRail(slug, {
        source: "message_attribution",
        reason: null,
        autoPulled: true,
      });
    }
  }, [
    activeMode,
    autoPullDrawer,
    allChronologicalMessages,
    activeTurn?.status,
    isProjectContextBuried,
    openProjectRail,
  ]);

  // Keep open ProjectContextRail synced whenever new messages arrive in the main stream
  useEffect(() => {
    if (projectRailSlug && allChronologicalMessages.length > 0) {
      setProjectRailRefresh((n) => n + 1);
    }
  }, [projectRailSlug, allChronologicalMessages.length]);

  const bumpProjectRailRefresh = useCallback(() => {
    setProjectRailRefresh((n) => n + 1);
  }, []);

  return {
    projectRailSlug,
    projectRailExpanded: isDrawerOpen,
    rightPanelTab: rightPanelState.activeTab,
    rightPanelExpandedWidth: rightPanelState.expandedWidth,
    projectRailMeta,
    projectRailEmptyOpen,
    setProjectRailEmptyOpen,
    projectRailRefresh,
    bumpProjectRailRefresh,
    setAutoPullDrawer,
    recallProjectSlug,
    recallProjectTitle,
    isDrawerOpen,
    isProjectRailOpen,
    isSideChatOpen,
    openProjectRail,
    handleCollapseProjectRail,
    handleDismissProjectRail,
    handleToggleProjectRailExpanded,
    handleToggleProjectRailFromTopbar,
    handleSelectRightPanelTab,
    handleToggleSideChat,
    handleOpenSideChat,
    handleToggleRightPanelWidth,
  };
}

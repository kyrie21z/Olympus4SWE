export type RightPanelTab = "side_chat" | "diff" | "project_qa";

export interface RightPanelState {
  open: boolean;
  activeTab: RightPanelTab;
  expandedWidth: boolean;
}

export const INITIAL_RIGHT_PANEL_STATE: RightPanelState = {
  open: false,
  activeTab: "project_qa",
  expandedWidth: false,
};

export function resolveDefaultRightPanelTab(hasProjectSlug: boolean): RightPanelTab {
  return hasProjectSlug ? "project_qa" : "side_chat";
}

export function openRightPanelForTab(
  prev: RightPanelState,
  tab: RightPanelTab,
): RightPanelState {
  return {
    ...prev,
    open: true,
    activeTab: tab,
  };
}

export function setRightPanelTab(
  prev: RightPanelState,
  tab: RightPanelTab,
): RightPanelState {
  if (prev.activeTab === tab && prev.open) {
    return prev;
  }
  return {
    ...prev,
    open: true,
    activeTab: tab,
  };
}

/**
 * Alt+/ and topbar Side Chat toggle semantics:
 * - Closed -> opens right drawer on "side_chat"
 * - Open on another tab -> switches to "side_chat" without closing
 * - Open on "side_chat" -> closes the right drawer
 */
export function toggleRightPanelSideChat(prev: RightPanelState): RightPanelState {
  if (prev.open && prev.activeTab === "side_chat") {
    return {
      ...prev,
      open: false,
    };
  }
  return {
    ...prev,
    open: true,
    activeTab: "side_chat",
  };
}

export function closeRightPanel(prev: RightPanelState): RightPanelState {
  if (!prev.open) return prev;
  return {
    ...prev,
    open: false,
  };
}

export function toggleRightPanelWidth(prev: RightPanelState): RightPanelState {
  return {
    ...prev,
    expandedWidth: !prev.expandedWidth,
  };
}

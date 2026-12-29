export interface ProjectRailMeta {
  source?: string | null;
  reason?: string | null;
  autoPulled?: boolean;
}

export interface ProjectRailState {
  activeSlug: string | null;
  lastSlug: string | null;
  expanded: boolean;
  meta: ProjectRailMeta | null;
}

export interface RecallProjectCandidateInput {
  currentRailSlug: string | null;
  lastRailSlug: string | null;
  activeTurnProjectSlug?: string | null;
  messages: ReadonlyArray<{ project_slug?: string | null }>;
  projects: ReadonlyArray<{ slug: string; is_archived?: boolean | null }>;
}

export type TopbarRailToggleOutcome =
  | "collapsed"
  | "expanded"
  | "opened"
  | "no_project";

export interface TopbarRailToggleResult {
  state: ProjectRailState;
  outcome: TopbarRailToggleOutcome;
  targetSlug: string | null;
}

export const INITIAL_PROJECT_RAIL_STATE: ProjectRailState = {
  activeSlug: null,
  lastSlug: null,
  expanded: false,
  meta: null,
};

export function resolveRecallProjectSlug(
  input: RecallProjectCandidateInput,
): string | null {
  const knownSlugs = new Set(input.projects.map((p) => p.slug));
  const isValid = (slug: string | null | undefined): slug is string => {
    if (!slug) return false;
    return knownSlugs.size === 0 || knownSlugs.has(slug);
  };

  if (isValid(input.currentRailSlug)) return input.currentRailSlug;
  if (isValid(input.lastRailSlug)) return input.lastRailSlug;
  if (isValid(input.activeTurnProjectSlug)) return input.activeTurnProjectSlug;

  for (let i = input.messages.length - 1; i >= 0; i -= 1) {
    const slug = input.messages[i]?.project_slug;
    if (isValid(slug)) return slug;
  }

  const activeProject = input.projects.find((p) => !p.is_archived);
  if (activeProject) return activeProject.slug;
  return input.projects[0]?.slug ?? null;
}

export function openProjectRailState(
  prev: ProjectRailState,
  slug: string,
  meta?: ProjectRailMeta | null,
): ProjectRailState {
  const sameProject = prev.activeSlug === slug;
  const expanded =
    meta?.autoPulled === true ? (sameProject ? prev.expanded : false) : true;
  return {
    activeSlug: slug,
    lastSlug: slug,
    expanded,
    meta: meta ?? null,
  };
}

export function collapseProjectRailState(
  prev: ProjectRailState,
): ProjectRailState {
  return {
    activeSlug: prev.activeSlug,
    lastSlug: prev.activeSlug ?? prev.lastSlug,
    expanded: false,
    meta: prev.meta,
  };
}

export function dismissProjectRailState(
  prev: ProjectRailState,
): ProjectRailState {
  return {
    activeSlug: null,
    lastSlug: prev.activeSlug ?? prev.lastSlug,
    expanded: false,
    meta: null,
  };
}

export function toggleProjectRailFromTopbar(
  prev: ProjectRailState,
  candidates: Omit<RecallProjectCandidateInput, "currentRailSlug" | "lastRailSlug">,
): TopbarRailToggleResult {
  if (prev.activeSlug !== null && prev.expanded) {
    return {
      state: collapseProjectRailState(prev),
      outcome: "collapsed",
      targetSlug: prev.activeSlug,
    };
  }

  const targetSlug = resolveRecallProjectSlug({
    ...candidates,
    currentRailSlug: prev.activeSlug,
    lastRailSlug: prev.lastSlug,
  });

  if (!targetSlug) {
    return {
      state: prev,
      outcome: "no_project",
      targetSlug: null,
    };
  }

  if (prev.activeSlug === targetSlug) {
    return {
      state: {
        ...prev,
        lastSlug: targetSlug,
        expanded: true,
      },
      outcome: "expanded",
      targetSlug,
    };
  }

  return {
    state: openProjectRailState(prev, targetSlug, {
      source: "topbar_toggle",
      reason: null,
      autoPulled: false,
    }),
    outcome: "opened",
    targetSlug,
  };
}

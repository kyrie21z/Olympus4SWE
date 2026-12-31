/*
 * T3-style flat sidebar project run tree domain logic.
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * Sidebar.tsx, SidebarThreadRow.tsx, ThreadStatusIndicators.tsx.
 */

export const SIDEBAR_RUN_PREVIEW_COUNT = 5;
export const SIDEBAR_EXPANDED_STORAGE_KEY = "olympus.sidebar.projectExpanded.v1";
export const SIDEBAR_VISITED_RUNS_STORAGE_KEY = "olympus.sidebar.visitedRuns.v1";

export type SidebarRunStatusKind = "working" | "approval" | "failed" | "unread" | "idle";

export interface SidebarRunItem {
  readonly run_id: string;
  readonly title: string;
  readonly status: string;
  readonly workflow_name?: string;
  readonly updated_at: string;
  readonly created_at?: string;
  readonly has_pending_escalation?: boolean;
  readonly delegation_id?: string | null;
}

export interface SidebarRunPresentation {
  readonly kind: SidebarRunStatusKind;
  readonly priority: number;
  readonly dotTone: "live" | "warn" | "bad" | "ok" | "muted";
  readonly pulse: boolean;
  /** Non-null label rendered in the right slot; null gracefully degrades to relative time. */
  readonly statusLabel: string | null;
  readonly statusTextClass: string;
}

const WORKING_RUN_STATUSES: ReadonlySet<string> = new Set([
  "running",
  "aligning",
  "designing",
  "planning",
  "created",
]);

const APPROVAL_RUN_STATUSES: ReadonlySet<string> = new Set([
  "awaiting_human",
  "paused",
]);

export const SIDEBAR_STATUS_PRIORITY: Readonly<Record<SidebarRunStatusKind, number>> = {
  working: 0,
  approval: 1,
  failed: 2,
  unread: 3,
  idle: 4,
};

export function parseIsoTimestampMs(iso: string | null | undefined): number {
  if (!iso) return Number.NEGATIVE_INFINITY;
  const parsed = Date.parse(iso);
  return Number.isFinite(parsed) ? parsed : Number.NEGATIVE_INFINITY;
}

/**
 * Resolve a run row's visual status with T3 priority:
 * working > approval (awaiting_human) > failed > unread > idle.
 *
 * Unread applies only when a completed run finished after the user's last visit
 * (or after `sessionBaselineMs` when never visited), avoiding noisy unread marks
 * on historical archived runs during cold page load.
 */
export function resolveSidebarRunStatus(
  run: SidebarRunItem,
  options: {
    readonly visitedAtIso?: string | null;
    readonly unreadRunIds?: ReadonlySet<string>;
  } = {},
): SidebarRunStatusKind {
  const status = (run.status || "").trim().toLowerCase();

  if (WORKING_RUN_STATUSES.has(status)) {
    return "working";
  }
  if (APPROVAL_RUN_STATUSES.has(status) || run.has_pending_escalation === true) {
    return "approval";
  }
  if (status === "failed") {
    return "failed";
  }
  if (status === "completed") {
    const updatedMs = parseIsoTimestampMs(run.updated_at || run.created_at);
    const visitedMs = parseIsoTimestampMs(options.visitedAtIso);
    if (options.unreadRunIds?.has(run.run_id)) {
      if (!Number.isFinite(visitedMs) || (Number.isFinite(updatedMs) && updatedMs > visitedMs)) {
        return "unread";
      }
    }
    if (
      options.visitedAtIso !== undefined &&
      options.visitedAtIso !== null &&
      Number.isFinite(visitedMs) &&
      Number.isFinite(updatedMs) &&
      updatedMs > visitedMs
    ) {
      return "unread";
    }
  }
  return "idle";
}

export function resolveSidebarRunPresentation(
  kind: SidebarRunStatusKind,
): SidebarRunPresentation {
  switch (kind) {
    case "working":
      return {
        kind,
        priority: SIDEBAR_STATUS_PRIORITY.working,
        dotTone: "live",
        pulse: true,
        statusLabel: "运行中",
        statusTextClass: "text-info-foreground",
      };
    case "approval":
      return {
        kind,
        priority: SIDEBAR_STATUS_PRIORITY.approval,
        dotTone: "warn",
        pulse: false,
        statusLabel: "待拍板",
        statusTextClass: "text-warning-foreground",
      };
    case "failed":
      return {
        kind,
        priority: SIDEBAR_STATUS_PRIORITY.failed,
        dotTone: "bad",
        pulse: false,
        statusLabel: "失败",
        statusTextClass: "text-error-foreground",
      };
    case "unread":
      return {
        kind,
        priority: SIDEBAR_STATUS_PRIORITY.unread,
        dotTone: "ok",
        pulse: false,
        statusLabel: "已完工",
        statusTextClass: "text-success-foreground",
      };
    case "idle":
    default:
      return {
        kind: "idle",
        priority: SIDEBAR_STATUS_PRIORITY.idle,
        dotTone: "muted",
        pulse: false,
        statusLabel: null,
        statusTextClass: "text-sidebar-muted-foreground",
      };
  }
}

export interface DecoratedSidebarRun<T extends SidebarRunItem = SidebarRunItem> {
  readonly run: T;
  readonly presentation: SidebarRunPresentation;
}

/**
 * Sort a project's runs so active, approval-blocked, failed, and unread runs
 * always float above idle history, breaking ties by updated_at descending.
 */
export function sortSidebarProjectRuns<T extends SidebarRunItem>(
  runs: readonly T[],
  options: {
    readonly visitedRuns?: Readonly<Record<string, string>>;
    readonly unreadRunIds?: ReadonlySet<string>;
  } = {},
): DecoratedSidebarRun<T>[] {
  const decorated = runs.map((run) => {
    const kind = resolveSidebarRunStatus(run, {
      visitedAtIso: options.visitedRuns?.[run.run_id],
      unreadRunIds: options.unreadRunIds,
    });
    return {
      run,
      presentation: resolveSidebarRunPresentation(kind),
      updatedMs: parseIsoTimestampMs(run.updated_at || run.created_at),
    };
  });

  decorated.sort((a, b) => {
    if (a.presentation.priority !== b.presentation.priority) {
      return a.presentation.priority - b.presentation.priority;
    }
    if (a.updatedMs !== b.updatedMs) {
      return b.updatedMs - a.updatedMs;
    }
    return b.run.run_id.localeCompare(a.run.run_id);
  });

  return decorated.map(({ run, presentation }) => ({ run, presentation }));
}

export interface SlicedSidebarRuns<T extends SidebarRunItem = SidebarRunItem> {
  readonly visible: readonly DecoratedSidebarRun<T>[];
  readonly hiddenCount: number;
  readonly totalCount: number;
  readonly canToggleMore: boolean;
}

export function sliceSidebarProjectRuns<T extends SidebarRunItem>(
  sorted: readonly DecoratedSidebarRun<T>[],
  showAll: boolean,
  previewCount: number = SIDEBAR_RUN_PREVIEW_COUNT,
): SlicedSidebarRuns<T> {
  const limit = Math.max(1, previewCount);
  const canToggleMore = sorted.length > limit;
  if (showAll || !canToggleMore) {
    return {
      visible: sorted,
      hiddenCount: 0,
      totalCount: sorted.length,
      canToggleMore,
    };
  }
  return {
    visible: sorted.slice(0, limit),
    hiddenCount: sorted.length - limit,
    totalCount: sorted.length,
    canToggleMore: true,
  };
}

/**
 * Compact tabular-nums relative time for idle run right slots.
 */
export function formatCompactRelativeTime(
  iso: string | null | undefined,
  nowMs: number = Date.now(),
): string {
  const ts = parseIsoTimestampMs(iso);
  if (!Number.isFinite(ts)) return "";
  const diffSec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (diffSec < 60) return "刚刚";
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m`;
  const diffHour = Math.floor(diffMin / 60);
  if (diffHour < 24) return `${diffHour}h`;
  const diffDay = Math.floor(diffHour / 24);
  if (diffDay < 14) return `${diffDay}d`;
  const diffWeek = Math.floor(diffDay / 7);
  if (diffWeek < 8) return `${diffWeek}w`;
  const date = new Date(ts);
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${month}/${day}`;
}

export function readExpandedProjects(
  storage: Pick<Storage, "getItem"> | null | undefined =
    typeof window !== "undefined" ? window.localStorage : null,
): Record<string, boolean> {
  if (!storage) return {};
  try {
    const raw = storage.getItem(SIDEBAR_EXPANDED_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const clean: Record<string, boolean> = {};
    for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof value === "boolean") clean[key] = value;
    }
    return clean;
  } catch {
    return {};
  }
}

export function writeExpandedProjects(
  next: Readonly<Record<string, boolean>>,
  storage: Pick<Storage, "setItem"> | null | undefined =
    typeof window !== "undefined" ? window.localStorage : null,
): void {
  if (!storage) return;
  try {
    storage.setItem(SIDEBAR_EXPANDED_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // Ignore storage quota or private mode failures.
  }
}

export function resolveProjectExpandedState(
  slug: string,
  overrides: Readonly<Record<string, boolean>>,
  options: { readonly isArchived?: boolean } = {},
): boolean {
  if (options.isArchived) return false;
  if (Object.prototype.hasOwnProperty.call(overrides, slug)) {
    return overrides[slug] === true;
  }
  // Active projects default to expanded so recent runs are immediately reachable.
  return true;
}

export function readVisitedRuns(
  storage: Pick<Storage, "getItem"> | null | undefined =
    typeof window !== "undefined" ? window.localStorage : null,
): Record<string, string> {
  if (!storage) return {};
  try {
    const raw = storage.getItem(SIDEBAR_VISITED_RUNS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const clean: Record<string, string> = {};
    for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof value === "string" && value.trim()) clean[key] = value;
    }
    return clean;
  } catch {
    return {};
  }
}

export function writeVisitedRuns(
  next: Readonly<Record<string, string>>,
  storage: Pick<Storage, "setItem"> | null | undefined =
    typeof window !== "undefined" ? window.localStorage : null,
): void {
  if (!storage) return;
  try {
    // Cap persisted entries to prevent unbounded growth.
    const entries = Object.entries(next).slice(-200);
    storage.setItem(SIDEBAR_VISITED_RUNS_STORAGE_KEY, JSON.stringify(Object.fromEntries(entries)));
  } catch {
    // Ignore storage quota or private mode failures.
  }
}

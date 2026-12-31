/*
 * Background completion & escalation notification transition gate.
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * apps/web/src/components/ThreadNotificationCoordinator.tsx (isAtRest + hasNewerResult).
 */
import type { AppRoute } from "../state/routes";

function parseIsoTimestampMs(iso: string | null | undefined): number {
  if (!iso) return Number.NEGATIVE_INFINITY;
  const parsed = Date.parse(iso);
  return Number.isFinite(parsed) ? parsed : Number.NEGATIVE_INFINITY;
}

export type BackgroundNotificationKind = "completion" | "failed" | "approval";

export interface TrackedRunSnapshot {
  readonly run_id: string;
  readonly title: string;
  readonly status: string;
  readonly updated_at: string;
  readonly created_at?: string;
  readonly project_slug?: string;
  readonly project_name?: string;
  readonly delegation_id?: string | null;
  readonly is_archived?: boolean;
}

export interface TrackedDelegationSnapshot {
  readonly delegation_id: string;
  readonly zeus_thread_id: string;
  readonly project_slug?: string | null;
  readonly objective: string;
  readonly status: string;
  readonly dispatched_run_ids?: readonly string[];
  readonly summary?: string | null;
  readonly updated_at: string;
}

export interface TrackedEscalationSnapshot {
  readonly escalation_id: string;
  readonly zeus_thread_id: string;
  readonly project_slug?: string | null;
  readonly run_id?: string | null;
  readonly status: string;
  readonly question_summary: string;
  readonly updated_at: string;
}

export interface BackgroundNotificationSnapshotInput {
  readonly runs: readonly TrackedRunSnapshot[];
  readonly delegations: readonly TrackedDelegationSnapshot[];
  readonly escalations: readonly TrackedEscalationSnapshot[];
  /** Optional known project slugs in this snapshot (including archived) for baseline seeding. */
  readonly projectSlugs?: readonly string[];
}

export interface BackgroundNotificationEvent {
  readonly kind: BackgroundNotificationKind;
  readonly dedupeKey: string;
  readonly entityType: "run" | "delegation" | "escalation";
  readonly entityId: string;
  readonly title: string;
  readonly body: string;
  readonly targetRoute: AppRoute;
  readonly focusEscalationDock?: boolean;
  readonly runId?: string;
  readonly runUpdatedAt?: string;
}

const RESTING_RUN_STATUSES: ReadonlySet<string> = new Set([
  "completed",
  "failed",
  "cancelled",
]);

const RESTING_DELEGATION_STATUSES: ReadonlySet<string> = new Set([
  "completed",
  "failed",
  "cancelled",
]);

/** No active execution or pending approval holds this run's completion. */
export function isRunAtRest(status: string): boolean {
  return RESTING_RUN_STATUSES.has((status || "").trim().toLowerCase());
}

/** No active execution holds this delegation's completion. */
export function isDelegationAtRest(status: string): boolean {
  return RESTING_DELEGATION_STATUSES.has((status || "").trim().toLowerCase());
}

/**
 * Whether `newer` carries a result finished strictly after `older`.
 * Prevents stale snapshots, reconnect replays, or rollbacks from re-announcing.
 */
export function hasNewerResult(
  olderUpdatedAt: string | null | undefined,
  newerUpdatedAt: string | null | undefined,
): boolean {
  const olderMs = parseIsoTimestampMs(olderUpdatedAt);
  const newerMs = parseIsoTimestampMs(newerUpdatedAt);
  if (!Number.isFinite(newerMs)) return false;
  if (!Number.isFinite(olderMs)) return true;
  return newerMs > olderMs;
}

/**
 * Background-only delivery guard: suppress OS notifications and chimes whenever
 * the user is actively viewing and focusing this browser tab.
 */
export function shouldDeliverBackgroundAlert(env: {
  readonly visibilityState: DocumentVisibilityState | string;
  readonly hasFocus: boolean;
}): boolean {
  if (env.visibilityState === "visible" && env.hasFocus) {
    return false;
  }
  return true;
}

/**
 * Decide whether a run completion event should mark the run unread in L1 sidebar
 * or immediately clear/visit it because the user is actively viewing that run
 * in the foreground on `/runs/<runId>/topology`.
 */
export function classifyRunCompletionUnreadAction(input: {
  readonly eventRunId: string;
  readonly activeRunId?: string | null;
  readonly isBackground: boolean;
}): "mark_read" | "mark_unread" {
  if (!input.isBackground && input.activeRunId && input.activeRunId === input.eventRunId) {
    return "mark_read";
  }
  return "mark_unread";
}

export interface BackgroundNotificationTrackerOptions {
  readonly now?: () => number;
}

export interface BackgroundNotificationTracker {
  observe(snapshot: BackgroundNotificationSnapshotInput): BackgroundNotificationEvent[];
  readonly hydrated: boolean;
  readonly hydratedAtMs: number;
}

export function createBackgroundNotificationTracker(
  options: BackgroundNotificationTrackerOptions = {},
): BackgroundNotificationTracker {
  const now = options.now ?? (() => Date.now());
  let hydrated = false;
  let hydratedAtMs = Number.NEGATIVE_INFINITY;
  const previousRuns = new Map<string, TrackedRunSnapshot>();
  const previousDelegations = new Map<string, TrackedDelegationSnapshot>();
  const seenProjectSlugs = new Set<string>();
  const seenEscalations = new Set<string>();
  const announcedKeys = new Set<string>();

  const collectProjectSlugs = (snapshot: BackgroundNotificationSnapshotInput): Set<string> => {
    const slugs = new Set<string>();
    for (const slug of snapshot.projectSlugs ?? []) {
      if (slug) slugs.add(slug);
    }
    for (const run of snapshot.runs) {
      if (run.project_slug) slugs.add(run.project_slug);
    }
    return slugs;
  };

  return {
    get hydrated() {
      return hydrated;
    },

    get hydratedAtMs() {
      return hydratedAtMs;
    },

    observe(snapshot: BackgroundNotificationSnapshotInput): BackgroundNotificationEvent[] {
      const events: BackgroundNotificationEvent[] = [];
      const announcedRunIdsThisWave = new Set<string>();
      const announcedDelegationIdsThisWave = new Set<string>();
      const snapshotSlugs = collectProjectSlugs(snapshot);

      if (!hydrated) {
        hydratedAtMs = now();
        for (const slug of snapshotSlugs) {
          seenProjectSlugs.add(slug);
        }
        for (const run of snapshot.runs) {
          previousRuns.set(run.run_id, run);
        }
        for (const del of snapshot.delegations) {
          previousDelegations.set(del.delegation_id, del);
        }
        for (const esc of snapshot.escalations) {
          if (esc.status === "awaiting_user") {
            seenEscalations.add(esc.escalation_id);
          }
        }
        hydrated = true;
        return events;
      }

      const newlyAddedProjectSlugs = new Set<string>();
      for (const slug of snapshotSlugs) {
        if (!seenProjectSlugs.has(slug)) {
          newlyAddedProjectSlugs.add(slug);
        }
      }

      // 1. New awaiting_user escalations (highest user urgency)
      for (const esc of snapshot.escalations) {
        if (esc.status !== "awaiting_user") continue;
        if (seenEscalations.has(esc.escalation_id)) continue;
        seenEscalations.add(esc.escalation_id);
        const dedupeKey = `escalation:${esc.escalation_id}`;
        if (announcedKeys.has(dedupeKey)) continue;
        announcedKeys.add(dedupeKey);
        const scopePrefix = esc.project_slug ? `[${esc.project_slug}] ` : "";
        events.push({
          kind: "approval",
          dedupeKey,
          entityType: "escalation",
          entityId: esc.escalation_id,
          title: "需要人工拍板",
          body: `${scopePrefix}${esc.question_summary || "有新的待裁决事项"}`,
          targetRoute: esc.zeus_thread_id
            ? { kind: "zeus", threadId: esc.zeus_thread_id }
            : { kind: "zeus" },
          focusEscalationDock: true,
          runId: esc.run_id ?? undefined,
        });
      }

      // 2. Run transitions into terminal completed / failed
      for (const run of snapshot.runs) {
        const prev = previousRuns.get(run.run_id);
        // Always record baseline even for archived projects so unarchiving never replays history.
        previousRuns.set(run.run_id, run);

        if (run.is_archived === true) continue;

        const nextStatus = (run.status || "").trim().toLowerCase();
        if (nextStatus !== "completed" && nextStatus !== "failed") continue;

        const updatedMs = parseIsoTimestampMs(run.updated_at || run.created_at);
        const isFreshAfterHydration =
          Number.isFinite(updatedMs) && updatedMs > hydratedAtMs;

        let shouldAnnounce = false;
        if (prev !== undefined) {
          const transitionedFromActive = !isRunAtRest(prev.status);
          const newerRestingResult =
            isRunAtRest(prev.status) &&
            hasNewerResult(prev.updated_at, run.updated_at) &&
            isFreshAfterHydration;
          shouldAnnounce = transitionedFromActive || newerRestingResult;
        } else {
          // Brand-new project entering the workspace: seed historical runs silently on first frame.
          const isNewProjectBaseline =
            Boolean(run.project_slug) && newlyAddedProjectSlugs.has(run.project_slug ?? "");
          shouldAnnounce = !isNewProjectBaseline && isFreshAfterHydration;
        }

        if (!shouldAnnounce) continue;

        const dedupeKey = `run:${run.run_id}:${nextStatus}:${run.updated_at || ""}`;
        if (announcedKeys.has(dedupeKey)) continue;
        announcedKeys.add(dedupeKey);
        announcedRunIdsThisWave.add(run.run_id);
        if (run.delegation_id) {
          announcedDelegationIdsThisWave.add(run.delegation_id);
        }

        const projectPrefix = run.project_name
          ? `[${run.project_name}] `
          : run.project_slug
            ? `[${run.project_slug}] `
            : "";
        events.push({
          kind: nextStatus === "failed" ? "failed" : "completion",
          dedupeKey,
          entityType: "run",
          entityId: run.run_id,
          title: nextStatus === "failed" ? "运行失败" : "运行已完工",
          body: `${projectPrefix}${run.title || run.run_id}`,
          targetRoute: { kind: "run", runId: run.run_id, view: "topology" },
          runId: run.run_id,
          runUpdatedAt: run.updated_at || run.created_at,
        });
      }

      // 3. Delegation transitions into terminal completed / failed (deduped against runs)
      for (const del of snapshot.delegations) {
        const prev = previousDelegations.get(del.delegation_id);
        previousDelegations.set(del.delegation_id, del);

        const nextStatus = (del.status || "").trim().toLowerCase();
        if (nextStatus !== "completed" && nextStatus !== "failed") continue;

        const updatedMs = parseIsoTimestampMs(del.updated_at);
        const transitionedFromActive = prev !== undefined && !isDelegationAtRest(prev.status);
        const newerRestingResult =
          prev !== undefined &&
          isDelegationAtRest(prev.status) &&
          hasNewerResult(prev.updated_at, del.updated_at) &&
          Number.isFinite(updatedMs) &&
          updatedMs > hydratedAtMs;
        if (!transitionedFromActive && !newerRestingResult) continue;

        const linkedRunIds = del.dispatched_run_ids ?? [];
        if (
          announcedDelegationIdsThisWave.has(del.delegation_id) ||
          linkedRunIds.some((rid) => announcedRunIdsThisWave.has(rid))
        ) {
          continue;
        }

        const dedupeKey = `delegation:${del.delegation_id}:${nextStatus}:${del.updated_at || ""}`;
        if (announcedKeys.has(dedupeKey)) continue;
        announcedKeys.add(dedupeKey);

        const latestLinkedRun =
          linkedRunIds.length > 0 ? linkedRunIds[linkedRunIds.length - 1] : null;
        const scopePrefix = del.project_slug ? `[${del.project_slug}] ` : "";
        events.push({
          kind: nextStatus === "failed" ? "failed" : "completion",
          dedupeKey,
          entityType: "delegation",
          entityId: del.delegation_id,
          title: nextStatus === "failed" ? "后台委派失败" : "后台委派已完成",
          body: `${scopePrefix}${del.objective || del.summary || del.delegation_id}`,
          targetRoute: latestLinkedRun
            ? { kind: "run", runId: latestLinkedRun, view: "topology" }
            : del.zeus_thread_id
              ? { kind: "zeus", threadId: del.zeus_thread_id }
              : { kind: "zeus" },
          runId: latestLinkedRun ?? undefined,
          runUpdatedAt: del.updated_at,
        });
      }

      for (const slug of newlyAddedProjectSlugs) {
        seenProjectSlugs.add(slug);
      }

      return events;
    },
  };
}

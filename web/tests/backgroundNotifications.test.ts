import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  classifyRunCompletionUnreadAction,
  createBackgroundNotificationTracker,
  hasNewerResult,
  isDelegationAtRest,
  isRunAtRest,
  shouldDeliverBackgroundAlert,
} from "../src/lib/backgroundNotifications.ts";
import {
  createUnreadRunsStore,
  SIDEBAR_UNREAD_RUNS_STORAGE_KEY,
  SIDEBAR_VISITED_RUNS_STORAGE_KEY,
} from "../src/lib/sidebarProjectTree.ts";

function makeMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear() {
      store.clear();
    },
    getItem(key: string) {
      return store.has(key) ? (store.get(key) ?? null) : null;
    },
    key(index: number) {
      return Array.from(store.keys())[index] ?? null;
    },
    removeItem(key: string) {
      store.delete(key);
    },
    setItem(key: string, value: string) {
      store.set(key, value);
    },
  };
}

describe("backgroundNotifications resting & recency predicates", () => {
  it("classifies resting vs active run and delegation statuses", () => {
    assert.equal(isRunAtRest("completed"), true);
    assert.equal(isRunAtRest("failed"), true);
    assert.equal(isRunAtRest("cancelled"), true);
    assert.equal(isRunAtRest("running"), false);
    assert.equal(isRunAtRest("awaiting_human"), false);
    assert.equal(isRunAtRest("aligning"), false);

    assert.equal(isDelegationAtRest("completed"), true);
    assert.equal(isDelegationAtRest("failed"), true);
    assert.equal(isDelegationAtRest("running"), false);
    assert.equal(isDelegationAtRest("dispatched"), false);
  });

  it("detects strictly newer completion timestamps and ignores rollbacks or repeats", () => {
    assert.equal(hasNewerResult("2026-12-30T10:00:00Z", "2026-12-30T10:01:00Z"), true);
    assert.equal(hasNewerResult("2026-12-30T10:01:00Z", "2026-12-30T10:01:00Z"), false);
    assert.equal(hasNewerResult("2026-12-30T10:02:00Z", "2026-12-30T10:01:00Z"), false);
  });

  it("suppresses alerts whenever the document is visible and focused", () => {
    assert.equal(
      shouldDeliverBackgroundAlert({ visibilityState: "visible", hasFocus: true }),
      false,
    );
    assert.equal(
      shouldDeliverBackgroundAlert({ visibilityState: "visible", hasFocus: false }),
      true,
    );
    assert.equal(
      shouldDeliverBackgroundAlert({ visibilityState: "hidden", hasFocus: false }),
      true,
    );
    assert.equal(
      shouldDeliverBackgroundAlert({ visibilityState: "hidden", hasFocus: true }),
      true,
    );
  });
});

describe("createBackgroundNotificationTracker transition & anti-spam gate", () => {
  it("hydrates silently on initial snapshot without firing historical runs or escalations", () => {
    const tracker = createBackgroundNotificationTracker();
    assert.equal(tracker.hydrated, false);

    const initial = tracker.observe({
      runs: [
        {
          run_id: "run-hist",
          title: "Old finished run",
          status: "completed",
          updated_at: "2026-12-30T09:00:00Z",
          project_slug: "alpha",
        },
        {
          run_id: "run-active",
          title: "Implement sidebar",
          status: "running",
          updated_at: "2026-12-30T10:00:00Z",
          project_slug: "alpha",
          delegation_id: "del-1",
        },
      ],
      delegations: [
        {
          delegation_id: "del-1",
          zeus_thread_id: "zt-1",
          project_slug: "alpha",
          objective: "Implement sidebar",
          status: "running",
          dispatched_run_ids: ["run-active"],
          updated_at: "2026-12-30T10:00:00Z",
        },
      ],
      escalations: [
        {
          escalation_id: "esc-old",
          zeus_thread_id: "zt-1",
          project_slug: "alpha",
          run_id: "run-hist",
          status: "awaiting_user",
          question_summary: "Already pending before load",
          updated_at: "2026-12-30T09:30:00Z",
        },
      ],
    });

    assert.equal(tracker.hydrated, true);
    assert.deepEqual(initial, []);
  });

  it("emits once on active -> completed transition and deduplicates parent delegation", () => {
    const tracker = createBackgroundNotificationTracker();
    tracker.observe({
      runs: [
        {
          run_id: "run-1",
          title: "Build dashboard",
          status: "running",
          updated_at: "2026-12-30T10:00:00Z",
          project_slug: "alpha",
          project_name: "Alpha",
          delegation_id: "del-1",
        },
      ],
      delegations: [
        {
          delegation_id: "del-1",
          zeus_thread_id: "zt-1",
          project_slug: "alpha",
          objective: "Build dashboard",
          status: "running",
          dispatched_run_ids: ["run-1"],
          updated_at: "2026-12-30T10:00:00Z",
        },
      ],
      escalations: [],
    });

    const finishedSnapshot = {
      runs: [
        {
          run_id: "run-1",
          title: "Build dashboard",
          status: "completed",
          updated_at: "2026-12-30T10:05:00Z",
          project_slug: "alpha",
          project_name: "Alpha",
          delegation_id: "del-1",
        },
      ],
      delegations: [
        {
          delegation_id: "del-1",
          zeus_thread_id: "zt-1",
          project_slug: "alpha",
          objective: "Build dashboard",
          status: "completed",
          dispatched_run_ids: ["run-1"],
          updated_at: "2026-12-30T10:05:00Z",
        },
      ],
      escalations: [],
    };

    const events = tracker.observe(finishedSnapshot);
    assert.equal(events.length, 1);
    assert.equal(events[0]?.kind, "completion");
    assert.equal(events[0]?.entityType, "run");
    assert.deepEqual(events[0]?.targetRoute, {
      kind: "run",
      runId: "run-1",
      view: "topology",
    });

    // Replaying the same snapshot must never re-emit.
    assert.deepEqual(tracker.observe(finishedSnapshot), []);
  });

  it("emits failed and new awaiting_user escalation events with correct target routes", () => {
    const tracker = createBackgroundNotificationTracker();
    tracker.observe({
      runs: [
        {
          run_id: "run-err",
          title: "Migration",
          status: "running",
          updated_at: "2026-12-30T10:00:00Z",
          project_slug: "beta",
        },
      ],
      delegations: [],
      escalations: [],
    });

    const events = tracker.observe({
      runs: [
        {
          run_id: "run-err",
          title: "Migration",
          status: "failed",
          updated_at: "2026-12-30T10:03:00Z",
          project_slug: "beta",
        },
      ],
      delegations: [],
      escalations: [
        {
          escalation_id: "esc-new",
          zeus_thread_id: "zt-9",
          project_slug: "beta",
          run_id: "run-err",
          status: "awaiting_user",
          question_summary: "Approve schema rollback?",
          updated_at: "2026-12-30T10:03:10Z",
        },
      ],
    });

    assert.equal(events.length, 2);
    assert.equal(events[0]?.kind, "approval");
    assert.equal(events[0]?.focusEscalationDock, true);
    assert.deepEqual(events[0]?.targetRoute, { kind: "zeus", threadId: "zt-9" });
    assert.equal(events[1]?.kind, "failed");
    assert.deepEqual(events[1]?.targetRoute, {
      kind: "run",
      runId: "run-err",
      view: "topology",
    });
  });

  it("emits delegation completion when delegation has no dispatched_run_ids", () => {
    const tracker = createBackgroundNotificationTracker();
    tracker.observe({
      runs: [],
      delegations: [
        {
          delegation_id: "del-direct",
          zeus_thread_id: "zt-2",
          project_slug: "gamma",
          objective: "Draft release notes",
          status: "dispatched",
          dispatched_run_ids: [],
          updated_at: "2026-12-30T10:00:00Z",
        },
      ],
      escalations: [],
    });

    const events = tracker.observe({
      runs: [],
      delegations: [
        {
          delegation_id: "del-direct",
          zeus_thread_id: "zt-2",
          project_slug: "gamma",
          objective: "Draft release notes",
          status: "completed",
          dispatched_run_ids: [],
          updated_at: "2026-12-30T10:02:00Z",
        },
      ],
      escalations: [],
    });

    assert.equal(events.length, 1);
    assert.equal(events[0]?.entityType, "delegation");
    assert.deepEqual(events[0]?.targetRoute, { kind: "zeus", threadId: "zt-2" });
  });

  it("does not fire false notifications when unarchiving a project with historical terminal runs", () => {
    const tracker = createBackgroundNotificationTracker({
      now: () => Date.parse("2026-12-30T12:00:00Z"),
    });

    // Hydrate while project-old is archived (its historical terminal runs are seeded as baseline).
    assert.deepEqual(
      tracker.observe({
        projectSlugs: ["alpha", "project-old"],
        runs: [
          {
            run_id: "old-done-1",
            title: "Historical completed run",
            status: "completed",
            updated_at: "2026-12-20T08:00:00Z",
            project_slug: "project-old",
            is_archived: true,
          },
          {
            run_id: "old-fail-2",
            title: "Historical failed run",
            status: "failed",
            updated_at: "2026-12-21T08:00:00Z",
            project_slug: "project-old",
            is_archived: true,
          },
        ],
        delegations: [],
        escalations: [],
      }),
      [],
    );

    // Unarchive project-old: historical terminal runs must NOT emit alerts or unread marks.
    const afterUnarchive = tracker.observe({
      projectSlugs: ["alpha", "project-old"],
      runs: [
        {
          run_id: "old-done-1",
          title: "Historical completed run",
          status: "completed",
          updated_at: "2026-12-20T08:00:00Z",
          project_slug: "project-old",
          is_archived: false,
        },
        {
          run_id: "old-fail-2",
          title: "Historical failed run",
          status: "failed",
          updated_at: "2026-12-21T08:00:00Z",
          project_slug: "project-old",
          is_archived: false,
        },
      ],
      delegations: [],
      escalations: [],
    });
    assert.deepEqual(afterUnarchive, []);
  });

  it("seeds baseline for a newly registered existing project without firing historical runs, then notifies on subsequent completion", () => {
    const tracker = createBackgroundNotificationTracker({
      now: () => Date.parse("2026-12-30T12:00:00Z"),
    });

    tracker.observe({
      projectSlugs: ["alpha"],
      runs: [],
      delegations: [],
      escalations: [],
    });

    // Newly registered project "imported-repo" arrives with old completed/failed runs AND one live running run.
    const firstSeenNewProject = tracker.observe({
      projectSlugs: ["alpha", "imported-repo"],
      runs: [
        {
          run_id: "hist-1",
          title: "Last week build",
          status: "completed",
          updated_at: "2026-12-25T10:00:00Z",
          project_slug: "imported-repo",
        },
        {
          run_id: "hist-2",
          title: "Yesterday failure",
          status: "failed",
          updated_at: "2026-12-29T10:00:00Z",
          project_slug: "imported-repo",
        },
        {
          run_id: "hist-future-clock",
          title: "Pre-existing completed run on import",
          status: "completed",
          updated_at: "2026-12-30T12:05:00Z",
          project_slug: "imported-repo",
        },
        {
          run_id: "live-new-1",
          title: "Active migration",
          status: "running",
          updated_at: "2026-12-30T12:01:00Z",
          project_slug: "imported-repo",
        },
      ],
      delegations: [],
      escalations: [],
    });
    assert.deepEqual(firstSeenNewProject, []);

    // Now live-new-1 finishes -> MUST emit exactly once.
    const onLiveFinish = tracker.observe({
      projectSlugs: ["alpha", "imported-repo"],
      runs: [
        {
          run_id: "hist-1",
          title: "Last week build",
          status: "completed",
          updated_at: "2026-12-25T10:00:00Z",
          project_slug: "imported-repo",
        },
        {
          run_id: "live-new-1",
          title: "Active migration",
          status: "completed",
          updated_at: "2026-12-30T12:06:00Z",
          project_slug: "imported-repo",
        },
      ],
      delegations: [],
      escalations: [],
    });
    assert.equal(onLiveFinish.length, 1);
    assert.equal(onLiveFinish[0]?.runId, "live-new-1");
    assert.equal(onLiveFinish[0]?.kind, "completion");
    assert.equal(onLiveFinish[0]?.runUpdatedAt, "2026-12-30T12:06:00Z");
  });

  it("ignores unseen historical runs older than hydratedAtMs while alerting on fresh completions after hydration", () => {
    const tracker = createBackgroundNotificationTracker({
      now: () => Date.parse("2026-12-30T12:00:00Z"),
    });

    tracker.observe({
      projectSlugs: ["alpha"],
      runs: [],
      delegations: [],
      escalations: [],
    });

    const events = tracker.observe({
      projectSlugs: ["alpha"],
      runs: [
        {
          run_id: "stale-window-run",
          title: "Old run that slid into recent_runs",
          status: "completed",
          updated_at: "2026-12-30T11:59:00Z",
          project_slug: "alpha",
        },
        {
          run_id: "fresh-fast-run",
          title: "Fast run completed after hydration",
          status: "completed",
          updated_at: "2026-12-30T12:00:30Z",
          project_slug: "alpha",
        },
      ],
      delegations: [],
      escalations: [],
    });

    assert.equal(events.length, 1);
    assert.equal(events[0]?.runId, "fresh-fast-run");
  });
});

describe("createUnreadRunsStore persistence across L1 <-> L2 view transitions", () => {
  it("preserves unread run IDs across store remounts and clears only the visited run while updating visitedRuns", () => {
    const session = makeMemoryStorage();
    const local = makeMemoryStorage();

    // 1. User is on L2 Run Detail for run-A while background runs B and C finish.
    const storeInL2 = createUnreadRunsStore({
      sessionStorage: session,
      localStorage: local,
      nowIso: () => "2026-12-30T12:10:00Z",
    });
    storeInL2.markRunUnread("run-B");
    storeInL2.markRunUnread("run-C");

    // Clicking desktop notification for run-B marks run-B read + visited, keeping run-C unread.
    storeInL2.markRunReadAndVisited("run-B", "2026-12-30T12:09:00Z");
    assert.equal(storeInL2.getUnreadRunIds().has("run-B"), false);
    assert.equal(storeInL2.getUnreadRunIds().has("run-C"), true);
    assert.equal(storeInL2.getVisitedRuns()["run-B"], "2026-12-30T12:09:00Z");
    assert.ok(session.getItem(SIDEBAR_UNREAD_RUNS_STORAGE_KEY));
    assert.ok(local.getItem(SIDEBAR_VISITED_RUNS_STORAGE_KEY));

    // 2. User returns to Zeus (fresh store rehydration simulates component remount): run-C stays unread!
    const storeBackInZeus = createUnreadRunsStore({
      sessionStorage: session,
      localStorage: local,
    });
    assert.equal(storeBackInZeus.getUnreadRunIds().has("run-B"), false);
    assert.equal(storeBackInZeus.getUnreadRunIds().has("run-C"), true);
    assert.equal(storeBackInZeus.getVisitedRuns()["run-B"], "2026-12-30T12:09:00Z");
  });

  it("clears unread state when completing while the user stays in foreground on /runs/<runId>/topology", () => {
    const session = makeMemoryStorage();
    const local = makeMemoryStorage();
    const store = createUnreadRunsStore({
      sessionStorage: session,
      localStorage: local,
      nowIso: () => "2026-12-30T12:15:00Z",
    });

    // Foreground on /runs/run-A/topology when run-A finishes -> mark_read (no stale dot on L1 return).
    assert.equal(
      classifyRunCompletionUnreadAction({
        eventRunId: "run-A",
        activeRunId: "run-A",
        isBackground: false,
      }),
      "mark_read",
    );
    store.markRunReadAndVisited("run-A", "2026-12-30T12:14:00Z");
    assert.equal(store.getUnreadRunIds().has("run-A"), false);
    assert.equal(store.getVisitedRuns()["run-A"], "2026-12-30T12:14:00Z");

    // Foreground on /runs/run-A/topology when a different run (run-B) finishes -> mark_unread.
    assert.equal(
      classifyRunCompletionUnreadAction({
        eventRunId: "run-B",
        activeRunId: "run-A",
        isBackground: false,
      }),
      "mark_unread",
    );

    // Tab unfocused/hidden while on /runs/run-A/topology -> still mark_unread.
    assert.equal(
      classifyRunCompletionUnreadAction({
        eventRunId: "run-A",
        activeRunId: "run-A",
        isBackground: true,
      }),
      "mark_unread",
    );
  });
});

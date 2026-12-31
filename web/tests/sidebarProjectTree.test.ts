import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  buildProjectActionMenuItems,
  buildRunActionMenuItems,
} from "../src/lib/sidebarActionMenu.ts";
import {
  formatCompactRelativeTime,
  readExpandedProjects,
  readVisitedRuns,
  resolveProjectExpandedState,
  resolveSidebarRunPresentation,
  resolveSidebarRunStatus,
  SIDEBAR_EXPANDED_STORAGE_KEY,
  SIDEBAR_RUN_PREVIEW_COUNT,
  SIDEBAR_VISITED_RUNS_STORAGE_KEY,
  sliceSidebarProjectRuns,
  sortSidebarProjectRuns,
  writeExpandedProjects,
  writeVisitedRuns,
  type SidebarRunItem,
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

function makeRun(overrides: Partial<SidebarRunItem> & { run_id: string }): SidebarRunItem {
  return {
    title: overrides.run_id,
    status: "completed",
    updated_at: "2026-12-30T10:00:00Z",
    created_at: "2026-12-30T09:00:00Z",
    has_pending_escalation: false,
    ...overrides,
  };
}

describe("sidebarProjectTree status priority & presentation", () => {
  it("enforces strict priority: working > approval > failed > unread > idle", () => {
    const runs: SidebarRunItem[] = [
      makeRun({ run_id: "r-idle-new", status: "completed", updated_at: "2026-12-30T12:00:00Z" }),
      makeRun({ run_id: "r-unread", status: "completed", updated_at: "2026-12-30T11:30:00Z" }),
      makeRun({ run_id: "r-failed", status: "failed", updated_at: "2026-12-30T11:00:00Z" }),
      makeRun({ run_id: "r-approval", status: "awaiting_human", updated_at: "2026-12-30T10:30:00Z" }),
      makeRun({ run_id: "r-working", status: "running", updated_at: "2026-12-30T10:00:00Z" }),
      makeRun({ run_id: "r-aligning", status: "aligning", updated_at: "2026-12-30T10:05:00Z" }),
      makeRun({
        run_id: "r-paused-esc",
        status: "paused",
        has_pending_escalation: true,
        updated_at: "2026-12-30T10:40:00Z",
      }),
    ];

    const sorted = sortSidebarProjectRuns(runs, {
      unreadRunIds: new Set(["r-unread"]),
      visitedRuns: { "r-idle-new": "2026-12-30T12:00:00Z" },
    });

    assert.deepEqual(
      sorted.map((item) => item.run.run_id),
      [
        "r-aligning",
        "r-working",
        "r-paused-esc",
        "r-approval",
        "r-failed",
        "r-unread",
        "r-idle-new",
      ],
    );
    assert.deepEqual(
      sorted.map((item) => item.presentation.kind),
      ["working", "working", "approval", "approval", "failed", "unread", "idle"],
    );
  });

  it("clears unread once the run is visited at or after updated_at", () => {
    const run = makeRun({
      run_id: "r-done",
      status: "completed",
      updated_at: "2026-12-30T11:00:00Z",
    });

    assert.equal(
      resolveSidebarRunStatus(run, { unreadRunIds: new Set(["r-done"]) }),
      "unread",
    );
    assert.equal(
      resolveSidebarRunStatus(run, {
        unreadRunIds: new Set(["r-done"]),
        visitedAtIso: "2026-12-30T11:00:00Z",
      }),
      "idle",
    );
    // Newer completion after an earlier visit turns unread again.
    assert.equal(
      resolveSidebarRunStatus(
        { ...run, updated_at: "2026-12-30T11:05:00Z" },
        { visitedAtIso: "2026-12-30T11:00:00Z" },
      ),
      "unread",
    );
  });

  it("degrades right slot to null (relative time) when idle and pulses only while working", () => {
    const working = resolveSidebarRunPresentation("working");
    assert.equal(working.pulse, true);
    assert.equal(working.dotTone, "live");
    assert.equal(working.statusLabel, "运行中");

    const idle = resolveSidebarRunPresentation("idle");
    assert.equal(idle.pulse, false);
    assert.equal(idle.dotTone, "muted");
    assert.equal(idle.statusLabel, null);
  });
});

describe("sidebarProjectTree preview slicing & persistence", () => {
  it("slices to PREVIEW_COUNT=5 by default and reveals all when expanded", () => {
    const runs = Array.from({ length: 8 }, (_, idx) =>
      makeRun({
        run_id: `run-${idx + 1}`,
        updated_at: `2026-12-30T10:0${idx}:00Z`,
      }),
    );
    const sorted = sortSidebarProjectRuns(runs);

    assert.equal(SIDEBAR_RUN_PREVIEW_COUNT, 5);
    const collapsed = sliceSidebarProjectRuns(sorted, false);
    assert.equal(collapsed.visible.length, 5);
    assert.equal(collapsed.hiddenCount, 3);
    assert.equal(collapsed.canToggleMore, true);

    const expanded = sliceSidebarProjectRuns(sorted, true);
    assert.equal(expanded.visible.length, 8);
    assert.equal(expanded.hiddenCount, 0);
    assert.equal(expanded.canToggleMore, true);
  });

  it("persists project expand/collapse overrides and defaults active projects to expanded", () => {
    const storage = makeMemoryStorage();
    assert.equal(resolveProjectExpandedState("alpha", {}), true);
    assert.equal(resolveProjectExpandedState("alpha", {}, { isArchived: true }), false);

    writeExpandedProjects({ alpha: false, beta: true }, storage);
    assert.ok(storage.getItem(SIDEBAR_EXPANDED_STORAGE_KEY));

    const loaded = readExpandedProjects(storage);
    assert.equal(resolveProjectExpandedState("alpha", loaded), false);
    assert.equal(resolveProjectExpandedState("beta", loaded), true);
    assert.equal(resolveProjectExpandedState("gamma", loaded), true);
  });

  it("persists visited run timestamps safely", () => {
    const storage = makeMemoryStorage();
    writeVisitedRuns({ "run-1": "2026-12-30T10:00:00Z" }, storage);
    assert.ok(storage.getItem(SIDEBAR_VISITED_RUNS_STORAGE_KEY));
    assert.deepEqual(readVisitedRuns(storage), { "run-1": "2026-12-30T10:00:00Z" });
  });

  it("formats compact tabular relative times", () => {
    const now = Date.parse("2026-12-30T12:00:00Z");
    assert.equal(formatCompactRelativeTime("2026-12-30T11:59:35Z", now), "刚刚");
    assert.equal(formatCompactRelativeTime("2026-12-30T11:45:00Z", now), "15m");
    assert.equal(formatCompactRelativeTime("2026-12-30T09:00:00Z", now), "3h");
    assert.equal(formatCompactRelativeTime("2026-12-27T12:00:00Z", now), "3d");
    assert.equal(formatCompactRelativeTime("2026-12-01T12:00:00Z", now), "4w");
  });
});

describe("sidebarActionMenu builders", () => {
  it("provides copy path, new conversation, view all runs, rename, archive/unarchive", () => {
    const activeItems = buildProjectActionMenuItems({
      is_archived: false,
      root_path: "/workspace/alpha",
    });
    assert.deepEqual(
      activeItems.map((i) => i.id),
      [
        "mention-project",
        "open-rail",
        "open-runs",
        "copy-path",
        "change-icon",
        "rename",
        "archive",
      ],
    );

    const archivedItems = buildProjectActionMenuItems({
      is_archived: true,
      root_path: "/workspace/old",
    });
    assert.deepEqual(
      archivedItems.map((i) => i.id),
      ["open-runs", "copy-path", "change-icon", "rename", "unarchive"],
    );
  });

  it("builds run row context actions including copy Run ID and copy path", () => {
    const runItems = buildRunActionMenuItems({
      is_archived: false,
      root_path: "/workspace/alpha",
    });
    assert.deepEqual(
      runItems.map((i) => i.id),
      ["open-run", "copy-run-id", "copy-path", "mention-project", "open-runs"],
    );
  });
});

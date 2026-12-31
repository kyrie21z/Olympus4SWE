import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  createBackgroundNotificationTracker,
  hasNewerResult,
  isDelegationAtRest,
  isRunAtRest,
  shouldDeliverBackgroundAlert,
} from "../src/lib/backgroundNotifications.ts";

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
});

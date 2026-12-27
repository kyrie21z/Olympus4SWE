import assert from "node:assert/strict";
import test from "node:test";

import { matchesRunQuery, tokenizeRunQuery } from "../src/lib/runsFilter.ts";

const sampleRun = {
  run_id: "run-campus-waitlist",
  title: "Campus course waitlist notification service",
  workflow_name: "full-delivery",
  status: "waiting_human",
  status_badge: "Waiting for ruling",
  workspace_name: "campus-hub",
  workspace_mode: "brownfield" as const,
  worktree_branch: "feat/waitlist-alerts",
};

test("tokenizeRunQuery splits whitespace and lowercases tokens", () => {
  assert.deepEqual(tokenizeRunQuery("  Waitlist   FEAT/Alerts "), [
    "waitlist",
    "feat/alerts",
  ]);
  assert.deepEqual(tokenizeRunQuery("   "), []);
});

test("matchesRunQuery matches across run_id, title, workflow, status, workspace, and branch", () => {
  assert.equal(matchesRunQuery(sampleRun, tokenizeRunQuery("campus-waitlist")), true);
  assert.equal(matchesRunQuery(sampleRun, tokenizeRunQuery("notification")), true);
  assert.equal(matchesRunQuery(sampleRun, tokenizeRunQuery("full-delivery")), true);
  assert.equal(matchesRunQuery(sampleRun, tokenizeRunQuery("waiting_human")), true);
  assert.equal(matchesRunQuery(sampleRun, tokenizeRunQuery("feat/waitlist-alerts")), true);
  assert.equal(matchesRunQuery(sampleRun, tokenizeRunQuery("campus-hub")), true);
  assert.equal(
    matchesRunQuery(sampleRun, tokenizeRunQuery("待裁决"), { statusLabel: "待裁决" }),
    true,
  );
});

test("matchesRunQuery applies AND logic across multiple tokens and rejects mismatches", () => {
  assert.equal(
    matchesRunQuery(sampleRun, tokenizeRunQuery("waitlist full-delivery alerts")),
    true,
  );
  assert.equal(
    matchesRunQuery(sampleRun, tokenizeRunQuery("waitlist nonexistent")),
    false,
  );
  assert.equal(
    matchesRunQuery({ ...sampleRun, worktree_branch: null }, tokenizeRunQuery("feat/waitlist")),
    false,
  );
});

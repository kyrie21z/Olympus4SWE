import assert from "node:assert/strict";
import test from "node:test";

import type { RunEvent, RunProjection } from "../src/api/types.ts";
import {
  activeNonClarificationPause,
  extractPauseEventDetail,
  isBlockedPauseEvent,
  isClarifyPauseEvent,
  pauseKindDisplayKey,
  publicPauseDetail,
} from "../src/lib/pauseDetails.ts";

function makeEvent(overrides: Partial<RunEvent>): RunEvent {
  return {
    run_id: "run-hillclimb-1",
    event_seq: 4,
    event_type: "graph.paused",
    actor: "workflow_engine",
    stage: "graph",
    state_revision: 3,
    created_at: "2026-12-27T10:00:00Z",
    payload: {},
    ...overrides,
  };
}

function makeProjection(overrides: Partial<RunProjection>): RunProjection {
  return {
    run_id: "run-hillclimb-1",
    title: "Optimize matrix kernel",
    raw_input: "Optimize matrix kernel",
    workspace_root: "/tmp/ws",
    mode: "brownfield",
    status: "awaiting_human",
    state_revision: 3,
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:00:00Z",
    workflow_name: "pstack_hillclimb",
    workflow: {
      name: "pstack_hillclimb",
      family: "pstack",
      autonomy: "autonomous",
      nodes: [{ name: "hillclimb", status: "paused" }],
      node_statuses: { hillclimb: "paused" },
      traversed_edges: [],
      paused: {
        node: "hillclimb",
        stage: "hillclimb",
        pause_kind: "blocked",
        reason: "Failed to freeze harness before iteration 1: missing scripts/eval.py",
        event_seq: 5,
        event_type: "graph.paused",
      },
      finished: false,
    },
    blueprint_completed: false,
    key_outputs: [],
    spec_approved: false,
    design_approved: false,
    plan_approved: false,
    stage_pipeline: [],
    budget: {
      calls_used: 0,
      calls_reserved: 0,
      max_calls: 20,
      input_tokens: 0,
      output_tokens: 0,
      reasoning_tokens: 0,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
      cache_hit_rate: 0,
      total_tokens: 0,
      unknown_outcome_calls: 0,
    },
    progress: {
      accepted_tasks: 0,
      verified_tasks: 0,
      total_tasks: 0,
      ratio_text: "0 / 0",
    },
    hitl_banner: null,
    active_pause: {
      node: "hillclimb",
      stage: "hillclimb",
      pause_kind: "blocked",
      reason: "Failed to freeze harness before iteration 1: missing scripts/eval.py",
      event_seq: 5,
      event_type: "graph.paused",
    },
    failure_summary: {
      failure_count: 1,
      human_intervention_count: 1,
      active_pause_blocked: true,
    },
    approval_reviews: {},
    pending_resynthesis: false,
    resynthesis_error: null,
    unresolved_blockers: [],
    clarification_notes: [],
    deliberation: null,
    spec: null,
    design: null,
    plan: null,
    dag: { nodes: [], edges: [] },
    swimlanes: [],
    waterfall_turns: [],
    traceability_matrix: [],
    delivery_acceptance: null,
    post_dag: null,
    hermes_workers: [],
    events: [],
    latest_event_seq: 5,
    ...overrides,
  };
}

test("activeNonClarificationPause surfaces blocked hillclimb pause and suppresses clarify pauses", () => {
  const blocked = activeNonClarificationPause(makeProjection({}));
  assert.deepEqual(blocked, {
    node: "hillclimb",
    stage: "hillclimb",
    pauseKind: "blocked",
    reason: "Failed to freeze harness before iteration 1: missing scripts/eval.py",
    eventSeq: 5,
    eventType: "graph.paused",
  });

  const clarify = activeNonClarificationPause(
    makeProjection({
      active_pause: {
        node: "explore",
        stage: "craft",
        pause_kind: "clarify",
        reason: "Support floats or integers?",
        event_seq: 3,
        event_type: "graph.paused",
      },
    }),
  );
  assert.equal(clarify, null);

  const manualNoReason = activeNonClarificationPause(
    makeProjection({
      status: "paused",
      active_pause: {
        node: null,
        pause_kind: "manual_pause",
        reason: null,
      },
    }),
  );
  assert.equal(manualNoReason, null);
});

test("isBlockedPauseEvent distinguishes stage errors from SDLC gates and clarify pauses", () => {
  assert.equal(
    isBlockedPauseEvent(
      makeEvent({
        event_type: "graph.node_paused",
        payload: {
          node: "hillclimb",
          reason: "Failed to freeze harness before iteration 1: missing eval.py",
        },
      }),
    ),
    true,
  );
  assert.equal(
    isBlockedPauseEvent(
      makeEvent({
        event_type: "graph.paused",
        payload: { node: "gate_spec", reason: "human_gate" },
      }),
    ),
    false,
  );
  assert.equal(
    isBlockedPauseEvent(
      makeEvent({
        event_type: "graph.paused",
        payload: { node: "explore", reason: "Need input", pause_kind: "clarify" },
      }),
    ),
    false,
  );
  assert.equal(
    isClarifyPauseEvent(
      makeEvent({
        event_type: "graph.paused",
        payload: { node: "explore", reason: "Need input", pause_kind: "clarify" },
      }),
    ),
    true,
  );
});

test("publicPauseDetail preserves diagnostic paths while blocking secret-like values", () => {
  assert.equal(
    publicPauseDetail("Failed to freeze harness: path 'scripts/eval_metric.py' missing\ncheck repo"),
    "Failed to freeze harness: path 'scripts/eval_metric.py' missing check repo",
  );
  assert.equal(publicPauseDetail("Auth failed with sk-secret-token-12345"), undefined);
  assert.equal(publicPauseDetail("Authorization: Bearer abcdef"), undefined);
  const extracted = extractPauseEventDetail(
    makeEvent({
      event_type: "run.paused",
      stage: "arena",
      payload: { paused_node: "arena_race", error: "Worktree setup failed" },
    }),
  );
  assert.deepEqual(extracted, {
    node: "arena_race",
    stage: "arena",
    pauseKind: undefined,
    reason: "Worktree setup failed",
  });
  assert.equal(pauseKindDisplayKey("blocked"), "受阻拦截");
});

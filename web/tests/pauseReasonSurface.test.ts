import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { registerHooks } from "node:module";
import test from "node:test";
import { fileURLToPath } from "node:url";

import type { RunEvent, RunProjection } from "../src/api/types.ts";
import {
  activeNonClarificationPause,
  extractPauseEventDetail,
  isBlockedPauseEvent,
  isClarifyPauseEvent,
  pauseKindDisplayKey,
  publicPauseDetail,
} from "../src/lib/pauseDetails.ts";

// Allow Node's native TS loader to resolve Vite-style extensionless relative imports inside src/lib/.
registerHooks({
  resolve(specifier, context, nextResolve) {
    try {
      return nextResolve(specifier, context);
    } catch (err) {
      if (specifier.startsWith(".") && !specifier.endsWith(".ts") && context.parentURL) {
        const candidate = `${specifier}.ts`;
        const candidateUrl = new URL(candidate, context.parentURL);
        if (existsSync(fileURLToPath(candidateUrl))) {
          return nextResolve(candidate, context);
        }
      }
      throw err;
    }
  },
});

const { createEventEvidenceProjector, eventEvidence } = await import("../src/lib/eventEvidence.ts");
const { indexMilestones } = await import("../src/lib/replayMilestones.ts");
const { indexIncidents } = await import("../src/lib/taskIncidents.ts");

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

test("publicPauseDetail preserves diagnostic paths while redacting all secret shapes", () => {
  assert.equal(
    publicPauseDetail("Failed to freeze harness: path 'scripts/eval_metric.py' missing\ncheck repo"),
    "Failed to freeze harness: path 'scripts/eval_metric.py' missing check repo",
  );

  const authMsg = publicPauseDetail("Auth failed with sk-secret-token-12345");
  assert.equal(authMsg, "Auth failed with [REDACTED]");

  const bearerMsg = publicPauseDetail("Authorization: Bearer abcdef");
  assert.equal(bearerMsg, "Authorization: Bearer [REDACTED]");

  const pemRaw =
    "Key load error:\n-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA12345\n-----END RSA PRIVATE KEY-----\nin config/tls.py";
  const pemRedacted = publicPauseDetail(pemRaw) ?? "";
  assert.ok(!pemRedacted.includes("MIIEowIBAAKCAQEA12345"));
  assert.ok(pemRedacted.includes("[REDACTED]"));
  assert.ok(pemRedacted.includes("config/tls.py"));

  const jwtRaw =
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U";
  const jwtRedacted = publicPauseDetail(`Rejected JWT ${jwtRaw} at api/auth.ts`) ?? "";
  assert.ok(!jwtRedacted.includes(jwtRaw));
  assert.ok(jwtRedacted.includes("[REDACTED]"));
  assert.ok(jwtRedacted.includes("api/auth.ts"));

  const urlRedacted =
    publicPauseDetail("Connect failed: postgres://admin:s3cr3tPass!@db.internal:5432/app") ?? "";
  assert.ok(!urlRedacted.includes("s3cr3tPass!"));
  assert.ok(urlRedacted.includes("postgres://admin:[REDACTED]@db.internal:5432/app"));

  const googleKey = "AIzaSyDaGmWKa4JsXZ-HjGw7ISLn_3namBGtQe";
  const kvInput = [
    "dsn=postgres://host/db",
    "database_url=postgresql://host/prod",
    "passwd=hunter299",
    "password=topsecret",
    "cookie=sess_99887766",
    "private_key=myprivkeyvalue",
    "access_key=myaccesskeyval",
    "auth_key=myauthkeyvalue",
    "token=tok_abcdef12345",
    "secret=sec_abcdef12345",
    "api_key=key_abcdef12345",
    googleKey,
  ].join(" ");
  const kvRedacted = publicPauseDetail(kvInput) ?? "";
  for (const raw of [
    "postgres://host/db",
    "postgresql://host/prod",
    "hunter299",
    "topsecret",
    "sess_99887766",
    "myprivkeyvalue",
    "myaccesskeyval",
    "myauthkeyvalue",
    "tok_abcdef12345",
    "sec_abcdef12345",
    "key_abcdef12345",
    googleKey,
  ]) {
    assert.ok(!kvRedacted.includes(raw), `Expected raw secret to be redacted: ${raw}`);
  }
  assert.ok(kvRedacted.includes("[REDACTED]"));

  const ev = eventEvidence(
    makeEvent({
      event_type: "graph.paused",
      payload: {
        node: "hillclimb",
        reason: `Failed with ${jwtRaw} and passwd=hunter299 on scripts/eval.py`,
      },
    }),
  );
  assert.ok(ev.record.reason && !ev.record.reason.includes(jwtRaw));
  assert.ok(ev.record.reason && !ev.record.reason.includes("hunter299"));
  assert.ok(ev.record.reason && ev.record.reason.includes("scripts/eval.py"));
  assert.ok(ev.record.summary && !ev.record.summary.includes(jwtRaw));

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

test("HitlBanner precedence preserves budget_exhausted, review_delivery, and resynthesis_failed", () => {
  for (const kind of ["budget_exhausted", "review_delivery", "resynthesis_failed"]) {
    const blocked = activeNonClarificationPause(
      makeProjection({
        hitl_banner: {
          kind,
          tone: "warn",
          task_id: null,
          headline: `Banner ${kind}`,
          detail: "Higher priority banner",
          actions: [],
        },
      }),
    );
    assert.equal(blocked, null, `Pause card must not override ${kind}`);
  }

  for (const kind of ["stage_paused", "run_paused"]) {
    const allowed = activeNonClarificationPause(
      makeProjection({
        hitl_banner: {
          kind,
          tone: "warn",
          task_id: null,
          headline: `Banner ${kind}`,
          detail: "Pause banner",
          actions: ["retry_workflow"],
        },
      }),
    );
    assert.ok(allowed !== null, `Pause card should surface for ${kind}`);
  }
});

test("legacy pstack_craft clarify pause, deliberate_design blocked, and clarify/manual_pause dedup", () => {
  // 1. deliberate_design with explicit pause_kind='blocked' classifies as blocked.
  assert.equal(
    isBlockedPauseEvent(
      makeEvent({
        event_type: "graph.paused",
        payload: {
          node: "deliberate_design",
          reason: "Deliberation LLM timeout",
          pause_kind: "blocked",
        },
      }),
    ),
    true,
  );

  // 2. Legacy pstack_craft explore clarify pause without pause_kind is NOT a failure.
  const legacyClarifyEvents: RunEvent[] = [
    makeEvent({
      event_seq: 1,
      event_type: "graph.node_started",
      payload: { node: "explore" },
    }),
    makeEvent({
      event_seq: 2,
      event_type: "craft.evidence_recorded",
      stage: "craft",
      actor: "prometheus",
      payload: { unresolved_questions: ["Support decimal numbers?"] },
    }),
    makeEvent({
      event_seq: 3,
      event_type: "graph.node_paused",
      payload: { node: "explore", reason: "Support decimal numbers?" },
    }),
    makeEvent({
      event_seq: 4,
      event_type: "graph.paused",
      payload: { node: "explore", reason: "Support decimal numbers?" },
    }),
  ];

  // Failure review incidents must stay empty.
  const incidentsAt = indexIncidents(legacyClarifyEvents);
  assert.deepEqual(incidentsAt(4), []);

  // Milestones must classify as 1 human intervention (deduplicated) and 0 failures.
  const milestones = indexMilestones(legacyClarifyEvents);
  const categories = milestones.categoriesAt(4);
  assert.equal(categories.find((c) => c.category === "故障")?.count, 0);
  assert.equal(categories.find((c) => c.category === "人工干预")?.count, 1);

  // EventBrowser stateful projector must classify explore pause as clarify, not failure.
  const project = createEventEvidenceProjector();
  const projected = legacyClarifyEvents.map(project);
  assert.equal(projected[2].category, "人工干预");
  assert.equal(projected[2].label, "等待人工澄清");
  assert.equal(projected[2].record.pause_kind, "clarify");
  assert.equal(projected[3].category, "人工干预");
  assert.equal(projected[3].record.pause_kind, "clarify");

  // 3. Explicit manual_pause pair deduplicates to 1 intervention in indexMilestones.
  const manualPairEvents: RunEvent[] = [
    makeEvent({
      event_seq: 1,
      event_type: "graph.node_paused",
      payload: { node: "execute", reason: "paused_by_human", pause_kind: "manual_pause" },
    }),
    makeEvent({
      event_seq: 2,
      event_type: "graph.paused",
      payload: { node: "execute", reason: "paused_by_human", pause_kind: "manual_pause" },
    }),
  ];
  const manualCategories = indexMilestones(manualPairEvents).categoriesAt(2);
  assert.equal(manualCategories.find((c) => c.category === "故障")?.count, 0);
  assert.equal(manualCategories.find((c) => c.category === "人工干预")?.count, 1);
});

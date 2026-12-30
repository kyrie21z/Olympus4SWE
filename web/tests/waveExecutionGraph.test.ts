import assert from "node:assert/strict";
import test from "node:test";

import type {
  DynamicExecutionGraph,
  DynamicGraphNode,
} from "../src/api/types.ts";
import {
  buildWaveExecutionPlan,
  selectDefaultFocusNodeId,
} from "../src/lib/waveExecutionGraph.ts";

function makeNode(overrides: Partial<DynamicGraphNode> = {}): DynamicGraphNode {
  return {
    node_id: "worker:wrk-1",
    kind: "worker",
    role: "builder",
    god: "Hephaestus",
    title: "Implement core handler",
    subtitle: "builder · gemini-4-neon",
    status: "completed",
    is_planned: false,
    node_state: "actual",
    plan_step_id: null,
    plan_phase: "implement",
    plan_depends_on: [],
    trigger_condition: "",
    verdict: null,
    round_index: null,
    max_rounds: null,
    worker_id: "wrk-1",
    delegation_id: null,
    driver_name: "pi",
    model: "gemini-4-neon",
    step_count: 4,
    tool_calls_count: 4,
    duration_ms: 12000,
    input_tokens: 1200,
    output_tokens: 800,
    total_tokens: 2000,
    summary: "Completed implementation",
    changed_files_count: 2,
    blocking_count: 0,
    advisory_count: 0,
    unverified_count: 0,
    started_at: "2026-12-30T10:00:00Z",
    finished_at: "2026-12-30T10:01:00Z",
    actions: [],
    ...overrides,
  };
}

function makeGraph(
  nodes: DynamicGraphNode[],
  overrides: Partial<DynamicExecutionGraph> = {},
): DynamicExecutionGraph {
  return {
    mode: "dynamic_hermes",
    latest_round: 0,
    latest_verdict: null,
    stop_loss_triggered: false,
    total_duration_ms: 0,
    total_tokens: 0,
    total_tool_calls: 0,
    nodes,
    edges: [],
    role_breakdown: [],
    ...overrides,
  };
}

const ZEUS = makeNode({
  node_id: "zeus",
  kind: "zeus",
  role: "zeus",
  god: "Zeus",
  title: "Zeus 派单与裁决",
  subtitle: "总控派单",
  step_count: 1,
  changed_files_count: 0,
});

const HERMES = makeNode({
  node_id: "hermes",
  kind: "hermes",
  role: "hermes",
  god: "Hermes",
  title: "Hermes 编排总管",
  subtitle: "6 次工具调用",
  step_count: 6,
  changed_files_count: 5,
});

test("collapses Zeus and Hermes into context breadcrumb and degrades simple runs to 2 columns", () => {
  const graph = makeGraph([
    ZEUS,
    HERMES,
    makeNode({
      node_id: "worker:wrk-1",
      title: "Build REST endpoint",
      started_at: "2026-12-30T10:00:05Z",
      finished_at: "2026-12-30T10:01:00Z",
    }),
    makeNode({
      node_id: "argus:round-1",
      kind: "argus",
      role: "verifier",
      god: "Argus",
      title: "Argus 独立验货 · 第 1 轮",
      status: "passed",
      verdict: "pass",
      round_index: 1,
      max_rounds: 2,
      started_at: "2026-12-30T10:01:05Z",
      finished_at: "2026-12-30T10:02:00Z",
    }),
  ]);

  const plan = buildWaveExecutionPlan(graph);

  assert.equal(plan.context.zeus?.node_id, "zeus");
  assert.equal(plan.context.hermes?.node_id, "hermes");
  assert.equal(plan.context.nodes.length, 2);

  // Zero Zeus/Hermes columns, zero Phase 0 column -> clean 2-column Wave 1 -> Argus layout
  assert.equal(plan.columns.length, 2);
  assert.equal(plan.columns[0].kind, "wave");
  assert.equal(plan.columns[0].nodes.map((n) => n.node_id).join(","), "worker:wrk-1");
  assert.equal(plan.columns[1].kind, "argus");
  assert.equal(plan.columns[1].title, "Argus · 独立验货");
  assert.equal(plan.columns[1].isFinalPass, true);
  assert.equal(plan.columns[1].connectorBefore?.kind, "flow");
  assert.equal(plan.defaultFocusNodeId, "argus:round-1");
});

test("renders Phase 0 conditionally and groups concurrent vs sequential workers into waves", () => {
  const graph = makeGraph([
    ZEUS,
    HERMES,
    makeNode({
      node_id: "worker:wrk-spec",
      role: "spec",
      plan_phase: "discover",
      plan_step_id: "step-spec",
      title: "prepare_acceptance_spec · 冻结验收规格",
      started_at: "2026-12-30T10:00:00Z",
      finished_at: "2026-12-30T10:00:30Z",
    }),
    makeNode({
      node_id: "worker:wrk-ops",
      role: "ops",
      plan_step_id: "step-ops",
      plan_depends_on: ["step-spec"],
      title: "Setup staging harness",
      started_at: "2026-12-30T10:00:35Z",
      finished_at: "2026-12-30T10:02:00Z",
    }),
    makeNode({
      node_id: "worker:wrk-builder",
      role: "builder",
      plan_step_id: "step-builder",
      plan_depends_on: ["step-spec"],
      title: "Implement wave layout",
      started_at: "2026-12-30T10:00:40Z",
      finished_at: "2026-12-30T10:02:10Z",
    }),
    makeNode({
      node_id: "worker:wrk-integrate",
      role: "builder",
      plan_step_id: "step-int",
      plan_depends_on: ["step-builder"],
      title: "Wire integration tests",
      started_at: "2026-12-30T10:02:20Z",
      finished_at: "2026-12-30T10:03:00Z",
    }),
  ]);

  const plan = buildWaveExecutionPlan(graph);

  assert.deepEqual(
    plan.columns.map((c) => c.kind),
    ["spec", "wave", "wave"],
  );
  assert.equal(plan.columns[0].title, "规格前置 / Council");
  assert.equal(plan.columns[1].isParallel, true);
  assert.equal(plan.columns[1].subtitle, "并发 2");
  assert.deepEqual(
    plan.columns[1].nodes.map((n) => n.node_id),
    ["worker:wrk-ops", "worker:wrk-builder"],
  );
  assert.equal(plan.columns[2].isParallel, false);
  assert.deepEqual(
    plan.columns[2].nodes.map((n) => n.node_id),
    ["worker:wrk-integrate"],
  );
});

test("interleaves multi-round Argus FAIL -> Fix Worker -> Argus PASS retry loop chronologically", () => {
  const graph = makeGraph(
    [
      ZEUS,
      HERMES,
      makeNode({
        node_id: "worker:wrk-ops",
        role: "ops",
        title: "Provision DB migration",
        started_at: "2026-12-30T10:00:00Z",
        finished_at: "2026-12-30T10:01:00Z",
      }),
      makeNode({
        node_id: "worker:wrk-be",
        role: "builder",
        title: "Implement billing service",
        started_at: "2026-12-30T10:00:05Z",
        finished_at: "2026-12-30T10:01:10Z",
      }),
      makeNode({
        node_id: "argus:round-1",
        kind: "argus",
        role: "verifier",
        god: "Argus",
        title: "Argus 独立验货 · 第 1 轮",
        status: "failed",
        verdict: "fail",
        round_index: 1,
        max_rounds: 3,
        blocking_count: 2,
        started_at: "2026-12-30T10:01:20Z",
        finished_at: "2026-12-30T10:02:00Z",
      }),
      makeNode({
        node_id: "worker:wrk-fix-1",
        role: "builder",
        title: "Fix idempotency race condition",
        started_at: "2026-12-30T10:02:10Z",
        finished_at: "2026-12-30T10:03:00Z",
      }),
      makeNode({
        node_id: "argus:round-2",
        kind: "argus",
        role: "verifier",
        god: "Argus",
        title: "Argus 独立验货 · 第 2 轮",
        status: "failed",
        verdict: "fail",
        round_index: 2,
        max_rounds: 3,
        blocking_count: 1,
        started_at: "2026-12-30T10:03:10Z",
        finished_at: "2026-12-30T10:03:50Z",
      }),
      makeNode({
        node_id: "worker:wrk-fix-2",
        role: "builder",
        title: "Patch rollback edge case",
        started_at: "2026-12-30T10:04:00Z",
        finished_at: "2026-12-30T10:04:40Z",
      }),
      makeNode({
        node_id: "argus:round-3",
        kind: "argus",
        role: "verifier",
        god: "Argus",
        title: "Argus 独立验货 · 第 3 轮",
        status: "passed",
        verdict: "pass",
        round_index: 3,
        max_rounds: 3,
        started_at: "2026-12-30T10:04:50Z",
        finished_at: "2026-12-30T10:05:30Z",
      }),
    ],
    { latest_round: 3, latest_verdict: "pass" },
  );

  const plan = buildWaveExecutionPlan(graph);

  assert.equal(plan.hasRetryLoop, true);
  assert.deepEqual(
    plan.columns.map((c) => c.kind),
    ["wave", "argus", "fix", "argus", "fix", "argus"],
  );
  assert.equal(plan.columns[0].isParallel, true);
  assert.equal(plan.columns[1].tone, "bad");
  assert.equal(plan.columns[2].connectorBefore?.kind, "retry");
  assert.equal(plan.columns[2].title, "返工修复 · R1→R2");
  assert.equal(plan.columns[3].connectorBefore?.kind, "flow");
  assert.equal(plan.columns[3].connectorBefore?.label, "复验");
  assert.equal(plan.columns[4].connectorBefore?.kind, "retry");
  assert.equal(plan.columns[4].title, "返工修复 · R2→R3");
  assert.equal(plan.columns[5].isFinalPass, true);
  assert.equal(plan.columns[5].subtitle, "PASS 收束");
  assert.equal(plan.defaultFocusNodeId, "argus:round-3");
});

test("connects consecutive multi-round Argus nodes with retry connectors when no separate fix worker exists", () => {
  const graph = makeGraph([
    ZEUS,
    HERMES,
    makeNode({
      node_id: "worker:wrk-api-1",
      started_at: "2026-12-30T10:00:00Z",
      finished_at: null,
    }),
    makeNode({
      node_id: "worker:wrk-ui-2",
      started_at: "2026-12-30T10:00:01Z",
      finished_at: null,
    }),
    makeNode({
      node_id: "argus:round-1",
      kind: "argus",
      role: "verifier",
      god: "Argus",
      status: "failed",
      verdict: "fail",
      round_index: 1,
      started_at: "2026-12-30T10:01:00Z",
      finished_at: "2026-12-30T10:01:20Z",
    }),
    makeNode({
      node_id: "argus:round-2",
      kind: "argus",
      role: "verifier",
      god: "Argus",
      status: "passed",
      verdict: "pass",
      round_index: 2,
      started_at: "2026-12-30T10:01:30Z",
      finished_at: "2026-12-30T10:01:50Z",
    }),
  ]);

  const plan = buildWaveExecutionPlan(graph);

  assert.deepEqual(
    plan.columns.map((c) => c.kind),
    ["wave", "argus", "argus"],
  );
  assert.equal(plan.columns[0].nodes.length, 2);
  assert.equal(plan.columns[2].connectorBefore?.kind, "retry");
  assert.equal(plan.columns[2].isFinalPass, true);
});

test("keeps planned ghost steps and deterministic tail fences without creating empty columns", () => {
  const graph = makeGraph([
    ZEUS,
    HERMES,
    makeNode({
      node_id: "fence:argus-verify",
      kind: "argus",
      role: "verifier",
      god: "Argus",
      title: "Test-Diff 审计 & Argus 独立验货",
      status: "pending",
      is_planned: true,
      node_state: "fence_pending",
    }),
    makeNode({
      node_id: "fence:l0-delivery",
      kind: "delivery",
      role: "delivery",
      god: "Zeus",
      title: "L0 交付收口",
      status: "pending",
      is_planned: true,
      node_state: "fence_pending",
    }),
  ]);

  const plan = buildWaveExecutionPlan(graph);

  assert.equal(plan.columns.length, 1);
  assert.equal(plan.columns[0].kind, "fence");
  assert.equal(plan.columns[0].nodes.length, 2);
  assert.equal(plan.columns[0].connectorBefore, null);
});

test("selectDefaultFocusNodeId prioritizes running worker, then latest Argus verdict, then failed worker", () => {
  const runningWorker = makeNode({ node_id: "worker:run", status: "running" });
  const failedWorker = makeNode({ node_id: "worker:fail", status: "failed" });
  const argusFail = makeNode({
    node_id: "argus:round-1",
    kind: "argus",
    status: "failed",
    verdict: "fail",
  });

  assert.equal(
    selectDefaultFocusNodeId([ZEUS, HERMES, argusFail, runningWorker]),
    "worker:run",
  );
  assert.equal(
    selectDefaultFocusNodeId([ZEUS, HERMES, failedWorker, argusFail]),
    "argus:round-1",
  );
  assert.equal(
    selectDefaultFocusNodeId([ZEUS, HERMES, failedWorker]),
    "worker:fail",
  );
});

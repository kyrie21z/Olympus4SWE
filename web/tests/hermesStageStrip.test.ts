import assert from "node:assert/strict";
import test from "node:test";

import type { RunProjection } from "../src/api/types.ts";
import { EN as TOPOLOGY_EN, ZH as TOPOLOGY_ZH } from "../src/i18n/messages/topology.ts";
import {
  localizeHermesProgressSummary,
  resolveHeaderStagePipeline,
  resolveWorkerCardBadgeVisibility,
} from "../src/lib/hermesStageStrip.ts";

function makeTranslator(table: Record<string, string>) {
  return (key: string, vars?: Record<string, string | number>): string => {
    const template = Object.prototype.hasOwnProperty.call(table, key) ? table[key] : key;
    if (!vars) return template;
    return template.replace(/\{(\w+)\}/g, (match, k: string) =>
      Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : match,
    );
  };
}

test("resolveHeaderStagePipeline renders live Hermes 3-stage strip instead of 5 pending SDLC clocks", () => {
  const runningProj = {
    run_id: "orch-1",
    workflow_name: "hermes_orchestrator",
    status: "running",
    stage_pipeline: [
      { id: "align", label: "需求", status: "pending" },
      { id: "design", label: "设计", status: "pending" },
      { id: "plan", label: "编排", status: "pending" },
      { id: "execute", label: "执行", status: "pending" },
      { id: "verify", label: "验收", status: "pending" },
    ],
    hermes_workers: [
      { worker_id: "w-1", role: "builder", title: "Build", status: "running" },
      { worker_id: "w-2", role: "ops", title: "Ops", status: "completed" },
    ],
  } as unknown as RunProjection;

  const running = resolveHeaderStagePipeline(runningProj);
  assert.equal(running.mode, "hermes");
  assert.deepEqual(
    running.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "active"],
      ["hermes_verify", "pending"],
    ],
  );

  // When verifier worker is running alongside completed builders
  const verifying = resolveHeaderStagePipeline({
    ...runningProj,
    hermes_workers: [
      { worker_id: "w-1", role: "builder", title: "Build", status: "completed" },
      { worker_id: "w-ver", role: "verifier", title: "Verify", status: "running" },
    ],
  } as unknown as RunProjection);
  assert.deepEqual(
    verifying.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "done"],
      ["hermes_verify", "active"],
    ],
  );

  // Completed Hermes run marks all 3 stages done
  const completed = resolveHeaderStagePipeline({
    ...runningProj,
    status: "completed",
    hermes_workers: [
      { worker_id: "w-1", role: "builder", title: "Build", status: "completed" },
    ],
  } as unknown as RunProjection);
  assert.deepEqual(
    completed.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "done"],
      ["hermes_verify", "done"],
    ],
  );

  // Non-Hermes SDLC workflow preserves original 5-stage pipeline untouched
  const sdlc = resolveHeaderStagePipeline({
    ...runningProj,
    workflow_name: "full_sdlc_tdd",
  } as unknown as RunProjection);
  assert.equal(sdlc.mode, "sdlc");
  assert.equal(sdlc.stages.length, 5);
  assert.equal(sdlc.stages[0]?.id, "align");

  // Round 3 PASS via dynamic_execution_graph marks Verify as done (never stuck on waiting clock)
  const round3Passed = resolveHeaderStagePipeline({
    ...runningProj,
    status: "running",
    hermes_workers: [
      { worker_id: "w-1", role: "builder", title: "Build", status: "completed", started_at: "2026-12-27T10:00:00Z" },
    ],
    delivery_acceptance: {
      counts: { passed: 3, failed: 1, unverified: 0, total: 4 },
      product_verification: null,
    },
    dynamic_execution_graph: {
      mode: "dynamic_hermes",
      nodes: [],
      edges: [],
      role_breakdown: [],
      total_tool_calls: 5,
      total_tokens: 1000,
      total_duration_ms: 5000,
      latest_verdict: "pass",
      latest_round: 3,
      stop_loss_triggered: false,
    },
  } as unknown as RunProjection);
  assert.deepEqual(
    round3Passed.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "done"],
      ["hermes_verify", "done"],
    ],
  );

  // Stop-loss escalation marks Verify as blocked
  const stopLoss = resolveHeaderStagePipeline({
    ...runningProj,
    status: "paused",
    hermes_workers: [
      { worker_id: "w-1", role: "builder", title: "Build", status: "completed", started_at: "2026-12-27T10:00:00Z" },
    ],
    dynamic_execution_graph: {
      mode: "dynamic_hermes",
      nodes: [],
      edges: [],
      role_breakdown: [],
      total_tool_calls: 4,
      total_tokens: 900,
      total_duration_ms: 4000,
      latest_verdict: "stop_loss",
      latest_round: 2,
      stop_loss_triggered: true,
    },
  } as unknown as RunProjection);
  assert.equal(stopLoss.stages[2]?.status, "blocked");
});

test("resolveWorkerCardBadgeVisibility deduplicates repeated worker_id across title and worktree_label", () => {
  // Default sandbox worktree named after worker_id -> suppress duplicate chip
  assert.deepEqual(
    resolveWorkerCardBadgeVisibility({
      worker_id: "wrk-ops-2",
      title: "Bootstrap fixtures",
      worktree_label: "wrk-ops-2",
    }),
    { showWorktreeChip: false, showDetailsWorkerId: true },
  );

  // Distinct worktree label -> keep both chip and details worker_id
  assert.deepEqual(
    resolveWorkerCardBadgeVisibility({
      worker_id: "wrk-ops-2",
      title: "Bootstrap fixtures",
      worktree_label: "wt-fixtures",
    }),
    { showWorktreeChip: true, showDetailsWorkerId: true },
  );

  // Fallback title equal to worker_id -> suppress details duplicate as well
  assert.deepEqual(
    resolveWorkerCardBadgeVisibility({
      worker_id: "wrk-raw-1",
      title: "wrk-raw-1",
      worktree_label: "wrk-raw-1",
    }),
    { showWorktreeChip: false, showDetailsWorkerId: false },
  );
});

test("localizeHermesProgressSummary localizes worker summaries cleanly in EN and ZH", () => {
  const tEn = makeTranslator(TOPOLOGY_EN);
  const tZh = makeTranslator(TOPOLOGY_ZH);

  assert.equal(
    localizeHermesProgressSummary("ops 已完成（11 步）", tEn),
    "ops completed (11 steps)",
  );
  assert.equal(
    localizeHermesProgressSummary("ops 已完成 (11 步)", tEn),
    "ops completed (11 steps)",
  );
  assert.equal(localizeHermesProgressSummary("builder 运行中", tEn), "builder running");
  assert.equal(
    localizeHermesProgressSummary("builder 已取消（WorkerOrchestrator shutting down）", tEn),
    "builder cancelled (WorkerOrchestrator shutting down)",
  );
  assert.equal(
    localizeHermesProgressSummary("ops 失败（3 步） · port 8091 refused", tEn),
    "ops failed (3 steps) · port 8091 refused",
  );
  assert.equal(
    localizeHermesProgressSummary("builder 变更已合入", tEn),
    "builder changes promoted",
  );
  assert.equal(
    localizeHermesProgressSummary("编排已中断（user cancelled）", tEn),
    "Orchestration interrupted (user cancelled)",
  );

  assert.equal(
    localizeHermesProgressSummary("ops 已完成（11 步）", tZh),
    "ops 已完成 (11 步)",
  );
  assert.equal(
    localizeHermesProgressSummary("ops 已完成 (11 步)", tZh),
    "ops 已完成 (11 步)",
  );
  assert.equal(localizeHermesProgressSummary("builder 运行中", tZh), "builder 运行中");
  assert.equal(
    localizeHermesProgressSummary("builder 已取消（WorkerOrchestrator shutting down）", tZh),
    "builder 已取消（WorkerOrchestrator shutting down）",
  );
});

test("resolveHeaderStagePipeline tracks latest wave across multi-round recovery, rework failure, and paused interruptions", () => {
  const baseProj = {
    run_id: "orch-waves",
    workflow_name: "hermes_orchestrator",
    status: "running",
    stage_pipeline: [],
  };

  // 1. Round 1 verifier failed/cancelled, Round 2 verifier completed -> Verify stage must recover to done
  const recovered = resolveHeaderStagePipeline({
    ...baseProj,
    hermes_workers: [
      {
        worker_id: "w-ver-2",
        role: "verifier",
        title: "Verify R2",
        status: "completed",
        started_at: "2026-12-27T10:15:00Z",
      },
      {
        worker_id: "w-build-2",
        role: "builder",
        title: "Build R2",
        status: "completed",
        started_at: "2026-12-27T10:10:00Z",
      },
      {
        worker_id: "w-ver-1",
        role: "verifier",
        title: "Verify R1",
        status: "failed",
        started_at: "2026-12-27T10:05:00Z",
      },
      {
        worker_id: "w-build-1",
        role: "builder",
        title: "Build R1",
        status: "completed",
        started_at: "2026-12-27T10:00:00Z",
      },
    ],
  } as unknown as RunProjection);
  assert.deepEqual(
    recovered.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "done"],
      ["hermes_verify", "done"],
    ],
  );

  // 2. Round 2 rework builder fails after Round 1 builder + verifier -> Stage 2 must be blocked, Stage 3 not done
  const reworkFailed = resolveHeaderStagePipeline({
    ...baseProj,
    status: "failed",
    hermes_workers: [
      {
        worker_id: "w-build-2",
        role: "builder",
        title: "Rework R2",
        status: "failed",
        started_at: "2026-12-27T10:10:00Z",
      },
      {
        worker_id: "w-ver-1",
        role: "verifier",
        title: "Verify R1",
        status: "completed",
        started_at: "2026-12-27T10:05:00Z",
      },
      {
        worker_id: "w-build-1",
        role: "builder",
        title: "Build R1",
        status: "completed",
        started_at: "2026-12-27T10:00:00Z",
      },
    ],
  } as unknown as RunProjection);
  assert.deepEqual(
    reworkFailed.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "blocked"],
      ["hermes_verify", "pending"],
    ],
  );

  // 3. Paused before any worker spawns -> Dispatch stage is blocked (not active)
  const pausedBeforeSpawn = resolveHeaderStagePipeline({
    ...baseProj,
    status: "paused",
    hermes_workers: [],
  } as unknown as RunProjection);
  assert.deepEqual(
    pausedBeforeSpawn.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "blocked"],
      ["hermes_execute", "pending"],
      ["hermes_verify", "pending"],
    ],
  );

  // 4. Paused after impl completes but before verifier spawns -> Verify stage shows blocked
  const pausedBeforeVerify = resolveHeaderStagePipeline({
    ...baseProj,
    status: "paused",
    hermes_workers: [
      { worker_id: "w-build-1", role: "builder", title: "Build", status: "completed" },
    ],
  } as unknown as RunProjection);
  assert.deepEqual(
    pausedBeforeVerify.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "done"],
      ["hermes_verify", "blocked"],
    ],
  );

  // 5. Non-standard active worker status ("spawning" / "pending") marks stage active
  const spawning = resolveHeaderStagePipeline({
    ...baseProj,
    status: "running",
    hermes_workers: [
      { worker_id: "w-build-1", role: "builder", title: "Build", status: "spawning" },
    ],
  } as unknown as RunProjection);
  assert.deepEqual(
    spawning.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "active"],
      ["hermes_verify", "pending"],
    ],
  );

  // 6. Running Argus node in dynamic_execution_graph marks Verify stage active
  const argusRunning = resolveHeaderStagePipeline({
    ...baseProj,
    status: "running",
    hermes_workers: [
      { worker_id: "w-build-1", role: "builder", title: "Build", status: "completed" },
    ],
    dynamic_execution_graph: {
      mode: "dynamic_hermes",
      nodes: [
        { node_id: "argus:round-1", kind: "argus", role: "argus", god: "Argus", title: "Argus R1", status: "running" },
      ],
      edges: [],
      role_breakdown: [],
      latest_verdict: null,
      latest_round: 1,
      stop_loss_triggered: false,
    },
  } as unknown as RunProjection);
  assert.deepEqual(
    argusRunning.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "done"],
      ["hermes_verify", "active"],
    ],
  );

  // 7. New active implementation wave on shared orch-* resets Verify stage to pending when latest_verdict is null
  const newWaveAfterPriorPass = resolveHeaderStagePipeline({
    ...baseProj,
    status: "running",
    hermes_workers: [
      { worker_id: "w-build-2", role: "builder", title: "Hillclimb Iter 2", status: "running" },
      { worker_id: "w-build-1", role: "builder", title: "Bugfix", status: "completed" },
    ],
    dynamic_execution_graph: {
      mode: "dynamic_hermes",
      nodes: [
        { node_id: "worker:w-build-2", kind: "worker", role: "builder", god: "Hephaestus", title: "Hillclimb Iter 2", status: "running" },
        { node_id: "argus:round-1", kind: "argus", role: "argus", god: "Argus", title: "Argus R1", status: "passed", verdict: "pass" },
      ],
      edges: [],
      role_breakdown: [],
      latest_verdict: null,
      latest_round: 1,
      stop_loss_triggered: false,
    },
  } as unknown as RunProjection);
  assert.deepEqual(
    newWaveAfterPriorPass.stages.map((s) => [s.id, s.status]),
    [
      ["hermes_dispatch", "done"],
      ["hermes_execute", "active"],
      ["hermes_verify", "pending"],
    ],
  );
});

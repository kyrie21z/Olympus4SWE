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

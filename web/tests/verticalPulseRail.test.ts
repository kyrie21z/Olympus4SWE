import assert from "node:assert/strict";
import test from "node:test";

import type { DynamicExecutionGraph, DynamicGraphNode } from "../src/api/types.ts";
import {
  deriveVerticalPulseModel,
  formatCompactTokens,
} from "../src/lib/verticalPulseRail.ts";

function makeNode(overrides: Partial<DynamicGraphNode>): DynamicGraphNode {
  return {
    node_id: "node-1",
    kind: "worker",
    god: "Hephaestus",
    role: "builder",
    title: "Implement feature",
    subtitle: "",
    summary: "",
    status: "completed",
    node_state: "actual",
    is_planned: false,
    step_count: 1,
    tool_calls_count: 2,
    changed_files_count: 1,
    input_tokens: 1000,
    output_tokens: 500,
    total_tokens: 1500,
    advisory_count: 0,
    blocking_count: 0,
    unverified_count: 0,
    trigger_condition: "",
    actions: [],
    ...overrides,
  };
}

test("formatCompactTokens formats token counts across raw, K, and M scales", () => {
  assert.equal(formatCompactTokens(0), "0 tok");
  assert.equal(formatCompactTokens(842), "842 tok");
  assert.equal(formatCompactTokens(5_018), "5.0K tok");
  assert.equal(formatCompactTokens(155_328), "155K tok");
  assert.equal(formatCompactTokens(19_461_898), "19.5M tok");
});

test("deriveVerticalPulseModel aggregates 29-worker run with Zeus, Hermes, Hephaestus, and Argus PASS + advisory into 4 compact stages", () => {
  const nowMs = Date.parse("2026-12-28T20:00:00Z");
  const workers: DynamicGraphNode[] = [];
  for (let i = 0; i < 23; i++) {
    workers.push(
      makeNode({
        node_id: `w-ok-${i}`,
        status: "completed",
        title: `Worker task ${i + 1}`,
      }),
    );
  }
  for (let i = 0; i < 4; i++) {
    workers.push(
      makeNode({
        node_id: `w-fail-${i}`,
        status: "failed",
        title: `Failed task ${i + 1}`,
      }),
    );
  }
  for (let i = 0; i < 2; i++) {
    workers.push(
      makeNode({
        node_id: `w-cancel-${i}`,
        status: "cancelled",
        title: `Cancelled task ${i + 1}`,
      }),
    );
  }

  const graph: DynamicExecutionGraph = {
    mode: "dynamic_hermes",
    latest_round: 3,
    latest_verdict: "pass",
    stop_loss_triggered: false,
    total_duration_ms: 43010800,
    total_tokens: 19_461_898,
    total_tool_calls: 585,
    plan_progress: {
      completed_facts: 24,
      running_facts: 0,
      planned_remaining: 2,
      has_soft_plan: true,
      includes_verify_fence: true,
    },
    nodes: [
      makeNode({
        node_id: "zeus-1",
        kind: "zeus",
        god: "Zeus",
        role: "zeus",
        status: "completed",
        step_count: 4,
        actions: [
          {
            event_seq: 10,
            event_type: "zeus.dispatch",
            label: "解锁额外验货轮次",
            detail: "",
            status: "ok",
            created_at: "2026-12-28T19:40:00Z",
          },
        ],
      }),
      makeNode({
        node_id: "hermes-1",
        kind: "hermes",
        god: "Hermes",
        role: "hermes",
        status: "paused",
        step_count: 64,
        changed_files_count: 33,
        actions: [
          {
            event_seq: 80,
            event_type: "hermes.spawn",
            label: "调用 spawn_worker",
            detail: "",
            status: "ok",
            created_at: "2026-12-28T19:55:00Z",
          },
        ],
      }),
      ...workers,
      makeNode({
        node_id: "argus-2",
        kind: "argus",
        god: "Argus",
        role: "argus",
        status: "failed",
        verdict: "stop_loss",
        round_index: 2,
        blocking_count: 1,
        actions: [
          {
            event_seq: 90,
            event_type: "argus.verify",
            label: "第 2 轮触发止损",
            detail: "",
            status: "error",
            created_at: "2026-12-28T19:56:00Z",
          },
        ],
      }),
      makeNode({
        node_id: "argus-3",
        kind: "argus",
        god: "Argus",
        role: "argus",
        status: "passed",
        verdict: "pass",
        round_index: 3,
        advisory_count: 2,
        actions: [
          {
            event_seq: 120,
            event_type: "argus.verify",
            label: "第 3 轮独立验货结论：PASS",
            detail: "",
            status: "ok",
            created_at: "2026-12-28T19:59:30Z",
          },
          {
            event_seq: 110,
            event_type: "argus.start",
            label: "开始第 3 轮独立验货",
            detail: "",
            status: "ok",
            created_at: "2026-12-28T19:58:00Z",
          },
        ],
      }),
    ],
  };

  const model = deriveVerticalPulseModel({
    graph,
    runId: "orch-bde3c50b17e9",
    nowMs,
  });

  assert.equal(model.stages.length, 4);
  assert.equal(model.stages[0]?.key, "zeus");
  assert.equal(model.stages[0]?.tone, "ok");
  assert.equal(model.stages[0]?.statusText, "已完成");
  assert.equal(model.stages[0]?.detailText, "4 步");

  assert.equal(model.stages[1]?.key, "hermes");
  assert.equal(model.stages[1]?.tone, "warn");
  assert.equal(model.stages[1]?.statusText, "待裁决");
  assert.equal(model.stages[1]?.detailText, "64 步 · 33 文件");

  assert.equal(model.stages[2]?.key, "hephaestus");
  assert.equal(model.stages[2]?.tone, "bad");
  assert.equal(model.stages[2]?.statusText, "23/29");
  assert.equal(model.stages[2]?.detailText, "4 失败");

  assert.equal(model.stages[3]?.key, "argus");
  assert.equal(model.stages[3]?.tone, "ok");
  assert.equal(model.stages[3]?.statusText, "PASS · 黄牌 2");
  assert.equal(model.stages[3]?.detailText, "第 3 轮");

  assert.deepEqual(model.metrics, {
    completedCount: 24,
    runningCount: 0,
    toolCalls: 585,
    totalTokens: 19_461_898,
    tokensText: "19.5M tok",
  });

  assert.equal(model.recentActions.length, 3);
  assert.deepEqual(
    model.recentActions.map((a) => a.eventSeq),
    [120, 110, 90],
  );
  assert.equal(model.recentActions[0]?.actor, "Argus");
  assert.equal(model.recentActions[0]?.summary, "第 3 轮独立验货结论：PASS");
  assert.equal(model.recentActions[0]?.timeText, "刚刚");
});

test("deriveVerticalPulseModel falls back to node summaries without actions and surfaces stop-loss", () => {
  const graph: DynamicExecutionGraph = {
    mode: "dynamic_hermes",
    latest_round: 2,
    latest_verdict: "stop_loss",
    stop_loss_triggered: true,
    total_duration_ms: 12000,
    total_tokens: 4200,
    total_tool_calls: 9,
    nodes: [
      makeNode({
        node_id: "w-1",
        kind: "worker",
        role: "ops",
        status: "running",
        summary: "Running regression suite",
        started_at: "2026-12-28T19:59:45Z",
      }),
      makeNode({
        node_id: "zeus-empty",
        kind: "zeus",
        god: "Zeus",
        role: "   ",
        title: "   ",
        summary: "   ",
        status: "completed",
        finished_at: "2026-12-28T19:59:55Z",
      }),
      makeNode({
        node_id: "argus-2",
        kind: "argus",
        god: "Argus",
        role: "argus",
        status: "failed",
        verdict: "stop_loss",
        round_index: 2,
        blocking_count: 2,
        summary: "Stop-loss triggered after 2 rounds",
        finished_at: "2026-12-28T19:59:50Z",
      }),
    ],
  };

  const model = deriveVerticalPulseModel({
    graph,
    runId: "orch-stoploss01",
    nowMs: Date.parse("2026-12-28T20:00:00Z"),
  });

  assert.equal(model.overallTone, "live");
  assert.equal(model.overallPulse, true);
  assert.equal(model.stages[2]?.tone, "live");
  assert.equal(model.stages[2]?.statusText, "0/1");
  assert.equal(model.stages[2]?.detailText, "1 运行中");
  assert.equal(model.stages[3]?.tone, "bad");
  assert.equal(model.stages[3]?.statusText, "2 轮止损");
  assert.equal(model.stages[3]?.detailText, "红牌 2");
  assert.equal(model.recentActions.length, 2);
  assert.equal(
    model.recentActions[0]?.summary,
    "Stop-loss triggered after 2 rounds",
  );
});

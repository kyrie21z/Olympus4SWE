import assert from "node:assert/strict";
import test from "node:test";

import type { RunEvent, RunProjection } from "../src/api/types.ts";
import {
  formatInspectorEvent,
  parseActorParts,
  summarizeWorkflowNode,
} from "../src/lib/inspectorFormat.ts";

function makeEvent(overrides: Partial<RunEvent>): RunEvent {
  return {
    run_id: "run-1",
    event_seq: 19,
    event_type: "deliberation.agent_completed",
    actor: "align:logician:investigate",
    stage: "align",
    state_revision: 12,
    created_at: "2026-12-27T05:12:00Z",
    payload: { round_index: 0 },
    ...overrides,
  };
}

test("parseActorParts splits stage:role:phase actor strings cleanly", () => {
  assert.deepEqual(parseActorParts("align:logician:investigate"), {
    stage: "align",
    role: "logician",
    phase: "investigate",
  });
  assert.deepEqual(parseActorParts("align:captain:decompose"), {
    stage: "align",
    role: "captain",
    phase: "decompose",
  });
});

test("formatInspectorEvent translates 0-based round_index and role/phase keys cleanly", () => {
  // 0-based round_index: 0 -> Round 1
  assert.equal(
    formatInspectorEvent(makeEvent({ actor: "align:logician:investigate", payload: { round_index: 0 } })).headline,
    "逻辑师 · 第 1 轮调查",
  );
  // 0-based round_index: 6 -> Round 7
  assert.equal(
    formatInspectorEvent(makeEvent({ actor: "align:contrarian:investigate", payload: { round_index: 6 } })).headline,
    "反方审查 · 第 7 轮调查",
  );
  assert.equal(
    formatInspectorEvent(makeEvent({ actor: "align:researcher:investigate", payload: { round_index: 6 } })).headline,
    "调研员 · 第 7 轮调查",
  );
  assert.equal(
    formatInspectorEvent(makeEvent({ actor: "align:captain:decompose", payload: { round_index: 6 } })).headline,
    "队长 · 第 7 轮拆解",
  );
  assert.equal(
    formatInspectorEvent(
      makeEvent({
        event_type: "deliberation.agent_started",
        actor: "align:captain:synthesize",
        payload: { round_index: 1 },
      }),
    ).headline,
    "队长 · 第 2 轮开始综合定稿",
  );
  assert.equal(
    formatInspectorEvent(
      makeEvent({
        event_type: "run.status_changed",
        actor: "align",
        payload: { from: "aligning", to: "awaiting_human" },
      }),
    ).headline,
    "运行状态更新 · 待人工确认",
  );
});

test("summarizeWorkflowNode produces accurate rounds without falling back to state_revision", () => {
  const projection = {
    workflow: {
      node_statuses: { align: "completed", gate_design: "waiting", intake: "completed" },
      graph: { nodes: [], edges: [] },
    },
    spec: {
      version: 2,
      requirements: [{ id: "REQ-1" }, { id: "REQ-2" }],
      open_ambiguities: [{ id: "A1", blocking: true, answer: null }],
    },
    design: {
      version: 1,
      modules: [{ id: "M1" }, { id: "M2" }],
    },
    approval_reviews: { approve_spec: {} },
  } as unknown as RunProjection;

  const events = [
    makeEvent({ event_seq: 19, created_at: "2026-12-27T05:12:42Z", state_revision: 15, payload: { round_index: 1 } }),
    makeEvent({ event_seq: 12, created_at: "2026-12-27T05:12:00Z", state_revision: 9, payload: { round_index: 0 } }),
  ];

  const alignSummary = summarizeWorkflowNode(projection, "align", events);
  assert.match(alignSummary.headline, /GoalSpec v2/);
  assert.match(alignSummary.headline, /2 条需求/);
  assert.match(alignSummary.headline, /1 项待拍板/);
  assert.equal(alignSummary.metaChips.includes("第 2 轮"), true);
  assert.equal(alignSummary.metaChips.some((chip) => chip.includes("第 15 轮")), false);
  assert.equal(alignSummary.metaChips.some((chip) => chip.includes("耗时 42s")), true);
  assert.equal(alignSummary.artifactAction?.label, "查看 GoalSpec");
  assert.equal(alignSummary.artifactAction?.view, "design");

  // Non-deliberation node must not emit a fabricated round chip from state_revision
  const intakeSummary = summarizeWorkflowNode(projection, "intake", [
    makeEvent({ event_seq: 1, event_type: "intake.triaged", actor: "intake", stage: "intake", state_revision: 8, payload: {} }),
  ]);
  assert.equal(intakeSummary.metaChips.some((chip) => chip.includes("轮")), false);

  // Waiting design gate must not claim completion
  const gateDesignSummary = summarizeWorkflowNode(projection, "gate_design", []);
  assert.match(gateDesignSummary.headline, /等待人工确认/);
  assert.doesNotMatch(gateDesignSummary.headline, /已完成/);
});

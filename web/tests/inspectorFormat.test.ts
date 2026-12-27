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
    state_revision: 7,
    created_at: "2026-12-27T05:12:00Z",
    payload: {},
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

test("formatInspectorEvent translates four-agent deliberation events into clean Chinese labels", () => {
  assert.equal(
    formatInspectorEvent(makeEvent({ actor: "align:logician:investigate" })).headline,
    "逻辑师 · 第 7 轮调查",
  );
  assert.equal(
    formatInspectorEvent(makeEvent({ actor: "align:contrarian:investigate" })).headline,
    "反方审查 · 第 7 轮调查",
  );
  assert.equal(
    formatInspectorEvent(makeEvent({ actor: "align:researcher:investigate" })).headline,
    "调研员 · 第 7 轮调查",
  );
  assert.equal(
    formatInspectorEvent(makeEvent({ actor: "align:captain:decompose" })).headline,
    "队长 · 第 7 轮拆解",
  );
  assert.equal(
    formatInspectorEvent(
      makeEvent({
        event_type: "deliberation.agent_started",
        actor: "align:captain:synthesize",
        state_revision: 8,
      }),
    ).headline,
    "队长 · 第 8 轮开始综合定稿",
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

test("summarizeWorkflowNode produces align summary with artifact link, round count, and duration", () => {
  const projection = {
    workflow: {
      node_statuses: { align: "completed" },
      graph: { nodes: [], edges: [] },
    },
    spec: {
      version: 2,
      requirements: [{ id: "REQ-1" }, { id: "REQ-2" }],
      open_ambiguities: [{ id: "A1", blocking: true, answer: null }],
    },
    approval_reviews: { approve_spec: {} },
  } as unknown as RunProjection;

  const events = [
    makeEvent({ event_seq: 19, created_at: "2026-12-27T05:12:42Z", state_revision: 7 }),
    makeEvent({ event_seq: 12, created_at: "2026-12-27T05:12:00Z", state_revision: 6 }),
  ];

  const summary = summarizeWorkflowNode(projection, "align", events);
  assert.match(summary.headline, /GoalSpec v2/);
  assert.match(summary.headline, /2 条需求/);
  assert.match(summary.headline, /1 项待拍板/);
  assert.equal(summary.metaChips.some((chip) => chip.includes("第 7 轮")), true);
  assert.equal(summary.metaChips.some((chip) => chip.includes("耗时 42s")), true);
  assert.equal(summary.artifactAction?.label, "查看 GoalSpec");
  assert.equal(summary.artifactAction?.view, "design");
});

import assert from "node:assert/strict";
import test from "node:test";

import {
  buildFourAgentRolePills,
  formatDelegationElapsed,
  isMachineDelegationSummary,
  resolveDelegationSubtitle,
} from "../src/lib/delegationDisplay.ts";

test("detects contradictory machine receipt summaries while keeping human text", () => {
  assert.equal(
    isMachineDelegationSummary("spec_deliberate:run-f37cac33001a (queued)"),
    true,
  );
  assert.equal(
    isMachineDelegationSummary("direct_agent:run-abc123 (running)"),
    true,
  );
  assert.equal(
    isMachineDelegationSummary(
      "spec_deliberate:run-1 (queued), full_sdlc_tdd:run-2 (running)",
    ),
    true,
  );
  assert.equal(
    isMachineDelegationSummary("read receipt for run-f37cac33001a (running)"),
    true,
  );
  assert.equal(
    isMachineDelegationSummary("正在执行前端样式修复并运行回归测试"),
    false,
  );
});

test("replaces machine receipt with human round and phase when four-agent progress exists", () => {
  const result = resolveDelegationSubtitle({
    summary: "spec_deliberate:run-f37cac33001a (queued)",
    objective: "对齐 blacknote-v2 首版技术笔记社区需求",
    status: "running",
    progress: {
      round_index: 0,
      active_phase: "synthesize",
    },
    createdAt: "2026-12-27T05:00:00Z",
    updatedAt: "2026-12-27T05:01:25Z",
    nowMs: Date.parse("2026-12-27T05:01:25Z"),
  });

  assert.equal(result.subtitle, "需求对齐 · 第 1 轮 · 队长提炼分歧");
  assert.equal(result.elapsed, "1m 25s");
  assert.equal(result.tooltip, "对齐 blacknote-v2 首版技术笔记社区需求");
  assert.ok(!result.subtitle.includes("queued"));
  assert.ok(!result.subtitle.includes("spec_deliberate"));
});

test("falls back to workflow + status human label when both summary and objective are machine or empty", () => {
  const result = resolveDelegationSubtitle({
    summary: "spec_deliberate:run-f37cac33001a (queued)",
    objective: "",
    status: "running",
    progress: null,
  });
  assert.equal(result.subtitle, "需求对齐 · 进行中");
});

test("preserves non-machine human summary for non-four-agent delegations", () => {
  const result = resolveDelegationSubtitle({
    summary: "已派发全流程实现并启动测试",
    objective: "Implement feature X",
    status: "running",
    progress: null,
  });
  assert.equal(result.subtitle, "已派发全流程实现并启动测试");
});

test("builds four ordered role pills with running > completed > pending precedence", () => {
  const pills = buildFourAgentRolePills(
    ["captain", "researcher", "logician"],
    ["contrarian"],
  );
  assert.deepEqual(pills, [
    { role: "captain", labelKey: "队长", state: "completed" },
    { role: "researcher", labelKey: "调研", state: "completed" },
    { role: "logician", labelKey: "逻辑", state: "completed" },
    { role: "contrarian", labelKey: "反方", state: "running" },
  ]);

  const overlapPills = buildFourAgentRolePills(["captain"], ["captain"]);
  assert.equal(overlapPills[0].state, "running");
  assert.equal(overlapPills[1].state, "pending");
});

test("formats compact elapsed durations cleanly and ignores invalid or zero deltas", () => {
  assert.equal(
    formatDelegationElapsed(
      "2026-12-27T05:00:00Z",
      "2026-12-27T05:00:42Z",
      "completed",
    ),
    "42s",
  );
  assert.equal(
    formatDelegationElapsed(
      "2026-12-27T05:00:00Z",
      "2026-12-27T05:00:00Z",
      "completed",
    ),
    null,
  );
});

import assert from "node:assert/strict";
import test from "node:test";

import { resolveFourAgentHeadline } from "../src/lib/escalationDisplay.ts";

test("compresses four-agent headline when it verbatim-repeats goal_summary", () => {
  const goal =
    "构建 blacknote-v2：面向 AI 工程师与 CS 方向大学生的极简黑白高对比技术笔记社区（类似极简版小红书的卡片流阅读体验），在首版完整交付黑白卡片流浏览与 Markdown 详情深读。";
  const headline = `四体需求对齐已完成（待裁决分歧 3 项），请审阅验货单并选择下一步：${goal}`;

  assert.equal(
    resolveFourAgentHeadline({
      headline,
      goalSummary: goal,
      projectSlug: "blacknote-v2",
      decisionForkCount: 3,
    }),
    "blacknote-v2 需求已对齐，待你拍板 3 项取舍",
  );
});

test("compresses four-agent headline when goal excerpt was truncated with ellipsis", () => {
  const goal =
    "构建 blacknote-v2：面向 AI 工程师与 CS 方向大学生的极简黑白高对比技术笔记社区（类似极简版小红书的卡片流阅读体验）。";
  const headline =
    "四体需求对齐已完成，请审阅验货单并确认下一步：构建 blacknote-v2：面向 AI 工程师与 CS 方向大学生的极简黑白高对比…";

  assert.equal(
    resolveFourAgentHeadline({
      headline,
      goalSummary: goal,
      projectSlug: "blacknote-v2",
      decisionForkCount: 0,
    }),
    "blacknote-v2 需求已对齐，请审阅验货单并选择下一步",
  );
});

test("preserves distinct non-repeating headline such as unbound workspace warnings", () => {
  const headline = "验货单已生成，但当前尚未绑定项目工作区目录。";
  assert.equal(
    resolveFourAgentHeadline({
      headline,
      goalSummary: "构建 blacknote-v2 极简技术笔记社区",
      projectSlug: null,
      decisionForkCount: 1,
    }),
    headline,
  );
});

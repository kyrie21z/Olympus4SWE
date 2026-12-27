import assert from "node:assert/strict";
import test from "node:test";

import type { ApprovalReview, GoalSpec, RunProjection } from "../src/api/types.ts";
import {
  describeSpecNextStep,
  groupGoalSpecReview,
  isEmptyComparisonGap,
  splitRequirementText,
} from "../src/lib/goalSpecGuide.ts";

function sampleSpec(): GoalSpec {
  return {
    spec_id: "blacknote-v2-mvp-v1",
    version: 2,
    status: "draft",
    goal: "构建极简黑白技术笔记社区，交付卡片流阅读、发帖预览与标签筛选。",
    assumptions: [
      "无登录场景下以同一浏览器访客记录个人已赞状态",
      "空白存储首次启动时自动准备 6 篇示例笔记",
    ],
    agent_high_impact_assumptions: [
      "无登录场景下以同一浏览器访客记录个人已赞状态",
    ],
    requirements: [
      {
        id: "REQ-1",
        description: "极简黑白卡片流浏览与详情阅读：以纯黑白灰高对比卡片流展示技术笔记。",
        acceptance_criteria: [
          "系统始终以极简黑白灰高对比卡片流按发布时间倒序展示笔记",
          "点击任意笔记卡片打开完整详情并保留筛选位置",
        ],
      },
      {
        id: "REQ-2",
        description: "发布技术笔记与发前预览：支持标题、Markdown 正文与标签校验。",
        acceptance_criteria: [
          "合法提交后持久保存并置顶展示",
        ],
      },
    ],
    out_of_scope: ["用户注册与第三方登录", "评论回复与消息通知"],
    content_hash: "sha256:deadbeef",
  };
}

function sampleReview(): ApprovalReview {
  return {
    artifact: "spec",
    target_hash: "sha256:deadbeef",
    comparison_gap: "暂无已批准版本可供对照。",
    sections: [
      { title: "目标", entries: [{ ref: "/goal", text: sampleSpec().goal }] },
      {
        title: "假设",
        entries: [
          {
            ref: "/assumptions/0",
            text: "无登录场景下以同一浏览器访客记录个人已赞状态",
            provenance: "agent_high_impact",
          },
          {
            ref: "/assumptions/1",
            text: "空白存储首次启动时自动准备 6 篇示例笔记",
            provenance: "unknown",
          },
        ],
      },
      {
        title: "范围",
        entries: [
          {
            ref: "/requirements/0/description",
            label: "REQ-1",
            text: "极简黑白卡片流浏览与详情阅读：以纯黑白灰高对比卡片流展示技术笔记。",
          },
          {
            ref: "/requirements/1/description",
            label: "REQ-2",
            text: "发布技术笔记与发前预览：支持标题、Markdown 正文与标签校验。",
          },
        ],
      },
      {
        title: "排除项",
        entries: [
          { ref: "/out_of_scope/0", text: "用户注册与第三方登录" },
          { ref: "/out_of_scope/1", text: "评论回复与消息通知" },
        ],
      },
      {
        title: "验收条件",
        entries: [
          {
            ref: "/requirements/0/acceptance_criteria/0",
            label: "REQ-1 · 条件 1",
            text: "系统始终以极简黑白灰高对比卡片流按发布时间倒序展示笔记",
          },
          {
            ref: "/requirements/0/acceptance_criteria/1",
            label: "REQ-1 · 条件 2",
            text: "点击任意笔记卡片打开完整详情并保留筛选位置",
          },
          {
            ref: "/requirements/1/acceptance_criteria/0",
            label: "REQ-2 · 条件 1",
            text: "合法提交后持久保存并置顶展示",
          },
        ],
      },
    ],
  };
}

test("isEmptyComparisonGap filters empty boilerplate while preserving real baseline warnings", () => {
  assert.equal(isEmptyComparisonGap(undefined), true);
  assert.equal(isEmptyComparisonGap("暂无已批准版本可供对照。"), true);
  assert.equal(
    isEmptyComparisonGap("缺少上次批准版本的可靠原文。以下展示本次候选的全部关键承诺。"),
    false,
  );
});

test("splitRequirementText splits concise title prefixes without chopping plain prose", () => {
  assert.deepEqual(splitRequirementText("极简黑白卡片流浏览：展示技术笔记卡片流"), {
    title: "极简黑白卡片流浏览",
    detail: "展示技术笔记卡片流",
  });
  assert.deepEqual(splitRequirementText("仅管理员可以导出"), {
    title: "",
    detail: "仅管理员可以导出",
  });
});

test("groupGoalSpecReview reunites each requirement with its acceptance criteria and separates assumptions", () => {
  const grouped = groupGoalSpecReview(sampleReview(), sampleSpec());
  assert.equal(grouped.goalEntries.length, 1);
  assert.equal(grouped.highImpactAssumptions.length, 1);
  assert.equal(grouped.routineAssumptions.length, 1);
  assert.equal(grouped.requirements.length, 2);
  assert.equal(grouped.requirements[0].id, "REQ-1");
  assert.equal(grouped.requirements[0].title, "极简黑白卡片流浏览与详情阅读");
  assert.equal(grouped.requirements[0].criteria.length, 2);
  assert.equal(grouped.requirements[1].id, "REQ-2");
  assert.equal(grouped.requirements[1].criteria.length, 1);
  assert.equal(grouped.outOfScope.length, 2);
});

test("groupGoalSpecReview preserves orphan changed criteria during partial rereviews", () => {
  const partialReview: ApprovalReview = {
    artifact: "spec",
    target_hash: "sha256:v2",
    sections: [
      {
        title: "验收条件",
        entries: [
          {
            ref: "/requirements/0/acceptance_criteria/0",
            label: "REQ-1 · 条件 1",
            text: "更新后的验收条件",
            change: "changed",
          },
        ],
      },
    ],
  };
  const grouped = groupGoalSpecReview(partialReview, sampleSpec());
  assert.equal(grouped.requirements.length, 1);
  assert.equal(grouped.requirements[0].id, "REQ-1");
  assert.equal(grouped.requirements[0].criteria[0].text, "更新后的验收条件");
});

test("describeSpecNextStep derives concrete next-step copy from workflow stop_after and nodes", () => {
  const goalOnly = {
    workflow: { stop_after: "goal", graph: { nodes: [] } },
  } as unknown as RunProjection;
  assert.match(describeSpecNextStep(goalOnly), /结束本阶段/);

  const fullSdlc = {
    workflow: {
      stop_after: "verify",
      graph: { nodes: [{ kind: "design_spec" }, { kind: "execute_task_dag" }] },
    },
  } as unknown as RunProjection;
  assert.match(describeSpecNextStep(fullSdlc), /白盒架构设计/);
  assert.match(describeSpecNextStep(fullSdlc), /Hermes/);

  const fastPatch = {
    workflow: {
      stop_after: "execute",
      graph: { nodes: [{ kind: "pm_decompose" }, { kind: "execute_task_dag" }] },
    },
  } as unknown as RunProjection;
  assert.match(describeSpecNextStep(fastPatch), /直接拆解任务/);
});

import assert from "node:assert/strict";
import test from "node:test";

import type { GoalSpec } from "../src/api/types.ts";
import {
  buildBrowserSuite, recommendTemplates, type TemplateFields,
} from "../src/lib/browserTemplates.ts";

const spec: GoalSpec = {
  goal: "在线书架", deliverable_kind: "web_app", status: "confirmed", version: 1,
  content_hash: "sha256:" + "ab".repeat(32),
  requirements: [
    { id: "R1", description: "按关键词搜索，打开图书详情" },
    { id: "R2", description: "编辑书评并保存", acceptance_criteria: ["保存后刷新仍可读"] },
    { id: "R3", description: "Support desktop and mobile", ears_criteria: [
      { id: "AC1", pattern: "event_driven", condition: "On submit", outcome: "Show a receipt" },
    ] },
  ],
};
const fields: TemplateFields = {
  input: "#review", value: " A & B ", button: 'button[type="submit"]',
  result: ".posted", expected: "读者能看到新书评",
};

test("ranks distinct flows in priority order and cites only primary requirement IDs", () => {
  assert.deepEqual(recommendTemplates(spec), {
    primary: "save", related: ["search", "detail"], evidence: ["R2", "R3"],
    extras: ["retry", "concurrency", "dual"],
  });
  const requirements = [{ id: "A", description: "View details", acceptance_criteria: ["Filter by tag"] }];
  assert.deepEqual(recommendTemplates({ ...spec, requirements }), {
    primary: "search", related: ["detail"], evidence: ["A"], extras: [],
  });
});

test("excludes unrelated metadata, negations and read-only mentions of published data", () => {
  const limited = {
    ...spec, goal: "提交表单", out_of_scope: ["Search", "Multi-tab editing", "双端"],
    requirements: [
      { id: "A", description: "展示已发布笔记的发布时间。不支持搜索、筛选和保存。" },
      { id: "B", description: "Do not submit or retry. No details page." },
    ],
  };
  assert.deepEqual(recommendTemplates(limited), {
    primary: "visible", related: [], evidence: [], extras: [],
  });
  const requirements = [{ id: "C", description: "支持详情，不允许保存" }];
  assert.equal(recommendTemplates({ ...spec, requirements })?.primary, "detail");
});

test("recognizes explicit risk and device requirements without inventing a save flow", () => {
  const requirements = [
    { id: "A", description: "Search, but do not create records. No editing." },
    { id: "B", description: "两标签页同步，断线后重试。桌面和手机均可使用。" },
  ];
  assert.deepEqual(recommendTemplates({ ...spec, requirements }), {
    primary: "search", related: [], evidence: ["A"], extras: ["retry", "concurrency", "dual"],
  });
});

test("restricts templates to web apps and requires approval of a complete hash for export", () => {
  const other: GoalSpec = { ...spec, deliverable_kind: "cli" };
  assert.equal(recommendTemplates(other), null);
  assert.equal(buildBrowserSuite(other, true, "visible", fields), null);
  assert.equal(buildBrowserSuite(spec, false, "save", fields), null);
  for (const content_hash of ["", "sha256:abcd", "sha256:" + "A".repeat(64), "0".repeat(64)]) {
    assert.equal(buildBrowserSuite({ ...spec, content_hash }, true, "save", fields), null);
  }
});

test("builds only the selected actions and checks a save both before and after reload", () => {
  const fill = { op: "fill", selector: fields.input, value: fields.value };
  const click = { op: "click", selector: fields.button };
  const visible = { op: "visible", selector: fields.result };
  const suite = (...actions: unknown[]) => ({
    spec_hash: spec.content_hash, before_restart: [{ expected: fields.expected, actions }],
  });
  assert.deepEqual(buildBrowserSuite(spec, true, "save", fields),
    suite(fill, click, visible, { op: "reload" }, visible));
  assert.deepEqual(buildBrowserSuite(spec, true, "search", fields), suite(fill, click, visible));
  const blank = { ...fields, input: "", value: "" };
  assert.deepEqual(buildBrowserSuite(spec, true, "detail", blank), suite(click, visible));
  assert.deepEqual(buildBrowserSuite(spec, true, "visible", { ...blank, button: "" }), suite(visible));
});

test("rejects missing fields, chained locators and values beyond runner limits", () => {
  for (const key of Object.keys(fields)) {
    assert.equal(buildBrowserSuite(spec, true, "save", { ...fields, [key]: "  " }), null);
  }
  for (const invalid of [
    { expected: "字".repeat(161) }, { input: "i".repeat(301) }, { value: "x".repeat(1001) },
    { button: "xpath=//button" }, { result: "div >> text=done" }, { result: "#" },
    { input: "input[name=q" }, { result: "div:has([)]" }, { button: "https://example.invalid" },
  ]) {
    assert.equal(buildBrowserSuite(spec, true, "search", { ...fields, ...invalid }), null);
  }
  assert.ok(buildBrowserSuite(spec, true, "save", {
    ...fields, input: "i".repeat(300), value: "值".repeat(1000), expected: "📚".repeat(160),
  }));
});

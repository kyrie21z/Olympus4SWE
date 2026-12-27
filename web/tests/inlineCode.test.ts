import assert from "node:assert/strict";
import test from "node:test";

import { tokenizeInlineCode, tokenizeInlineMarkdown } from "../src/lib/inlineCode.ts";

test("splits single and multiple inline backtick spans while preserving surrounding text", () => {
  const input =
    "统一字段 `{ active, count }` 或 `{ liked, likeCount }` 并去重 `POST /api/notes/:id/like`。";
  const tokens = tokenizeInlineCode(input);
  assert.deepEqual(tokens, [
    { kind: "text", value: "统一字段 " },
    { kind: "code", value: "{ active, count }" },
    { kind: "text", value: " 或 " },
    { kind: "code", value: "{ liked, likeCount }" },
    { kind: "text", value: " 并去重 " },
    { kind: "code", value: "POST /api/notes/:id/like" },
    { kind: "text", value: "。" },
  ]);
});

test("keeps unmatched backticks, empty ticks, and HTML-like strings as safe plain text", () => {
  assert.deepEqual(tokenizeInlineCode("plain text without ticks"), [
    { kind: "text", value: "plain text without ticks" },
  ]);
  assert.deepEqual(tokenizeInlineCode("dangling `tick only"), [
    { kind: "text", value: "dangling `tick only" },
  ]);
  assert.deepEqual(tokenizeInlineCode("empty `` ticks"), [
    { kind: "text", value: "empty `` ticks" },
  ]);
  assert.deepEqual(tokenizeInlineCode("`<script>alert(1)</script>`"), [
    { kind: "code", value: "<script>alert(1)</script>" },
  ]);
});

test("tokenizeInlineMarkdown splits **bold** and `code` cleanly without losing text", () => {
  const input = "请先看 **验货单结论** 并执行 `uv run pytest -q`，注意 **保留 `handoff_hermes`**。";
  assert.deepEqual(tokenizeInlineMarkdown(input), [
    { kind: "text", value: "请先看 " },
    { kind: "strong", value: "验货单结论" },
    { kind: "text", value: " 并执行 " },
    { kind: "code", value: "uv run pytest -q" },
    { kind: "text", value: "，注意 " },
    { kind: "strong", value: "保留 `handoff_hermes`" },
    { kind: "text", value: "。" },
  ]);
});

test("tokenizeInlineMarkdown keeps **literal** inside backticks as code and preserves unmatched markers", () => {
  assert.deepEqual(tokenizeInlineMarkdown("`**not-bold**` and **real**"), [
    { kind: "code", value: "**not-bold**" },
    { kind: "text", value: " and " },
    { kind: "strong", value: "real" },
  ]);
  assert.deepEqual(tokenizeInlineMarkdown("dangling **marker only"), [
    { kind: "text", value: "dangling **marker only" },
  ]);
  assert.deepEqual(tokenizeInlineMarkdown("empty **** marker"), [
    { kind: "text", value: "empty **** marker" },
  ]);
});

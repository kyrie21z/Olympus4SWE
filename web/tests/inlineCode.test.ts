import assert from "node:assert/strict";
import test from "node:test";

import { tokenizeInlineCode } from "../src/lib/inlineCode.ts";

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

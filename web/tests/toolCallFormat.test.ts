import assert from "node:assert/strict";
import test from "node:test";

import {
  extractToolName,
  extractToolStatus,
  formatToolCall,
  safeJsonStringify,
  summarizeToolCall,
  truncateDisplayText,
} from "../src/lib/toolCallFormat.ts";

test("extracts tool name and status across canonical and legacy payload shapes", () => {
  assert.equal(extractToolName({ tool: "recall_memory" }), "recall_memory");
  assert.equal(extractToolName({ name: "dispatch_run" }), "dispatch_run");
  assert.equal(extractToolName({ tool_name: "read_file" }), "read_file");
  assert.equal(extractToolName({}), "tool");

  assert.equal(extractToolStatus({ ok: true }), "ok");
  assert.equal(extractToolStatus({ ok: false }), "error");
  assert.equal(extractToolStatus({ status: "completed" }), "ok");
  assert.equal(extractToolStatus({ status: "denied" }), "error");
  assert.equal(extractToolStatus({ error: "timeout" }), "error");
  assert.equal(extractToolStatus({ tool: "inspect" }), "neutral");
});

test("formats JSON arguments, parsed JSON strings, and full untruncated copyPayload", () => {
  const formatted = formatToolCall(
    {
      tool: "recall_memory",
      arguments: JSON.stringify({ query: "composer focus", limit: 3 }),
      ok: true,
      summary: "Matched 2 lessons\nabout composer stability",
      duration_ms: 42.6,
    },
    { maxDisplayChars: 24, maxSummaryChars: 60 },
  );

  assert.equal(formatted.name, "recall_memory");
  assert.equal(formatted.status, "ok");
  assert.equal(formatted.highlightArg, "composer focus");
  assert.equal(formatted.durationMs, 43);
  assert.equal(formatted.summaryLine, "composer focus · Matched 2 lessons about composer stability");

  assert.ok(formatted.args);
  assert.equal(formatted.args.truncated, true);
  assert.match(formatted.args.text, /\+\d+ chars truncated\)$/);

  const copied = JSON.parse(formatted.copyPayload);
  assert.deepEqual(copied, {
    tool: "recall_memory",
    ok: true,
    duration_ms: 43,
    arguments: { query: "composer focus", limit: 3 },
    summary: "Matched 2 lessons\nabout composer stability",
  });
});

test("respects exact truncation boundary without truncating at limit", () => {
  const exact = truncateDisplayText("0123456789", 10);
  assert.equal(exact.truncated, false);
  assert.equal(exact.text, "0123456789");
  assert.equal(exact.totalChars, 10);

  const over = truncateDisplayText("0123456789X", 10);
  assert.equal(over.truncated, true);
  assert.equal(over.text, "0123456789\n… (+1 chars truncated)");
  assert.equal(over.totalChars, 11);
});

test("handles circular references, BigInt values, empty arguments, and summarizeToolCall", () => {
  const circular: Record<string, unknown> = { count: BigInt(99) };
  circular.self = circular;

  const encoded = safeJsonStringify(circular);
  assert.match(encoded, /"count": "99"/);
  assert.match(encoded, /"self": "\[Circular\]"/);

  const formatted = formatToolCall({
    name: "list_projects",
    args: {},
    error: "permission denied",
  });
  assert.equal(formatted.status, "error");
  assert.equal(formatted.args?.text, "{}");
  assert.equal(formatted.result?.text, "permission denied");
  assert.equal(summarizeToolCall({ tool: "dispatch_run", arguments: { project_slug: "olympus" } }), "dispatch_run(olympus)");
});

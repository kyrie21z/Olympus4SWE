import assert from "node:assert/strict";
import test from "node:test";

import {
  escapeMarkdownHeading,
  formatChapterMarkdown,
  sanitizeExportFilename,
  wrapFencedCodeBlock,
} from "../src/lib/exportTranscript.ts";

test("sanitizes chapter titles into safe .md filenames across CJK, punctuation, and empty inputs", () => {
  assert.equal(
    sanitizeExportFilename("Fix #414: Composer / Focus & Export?.md"),
    "Fix-#414-Composer-Focus-&-Export.md",
  );
  assert.equal(
    sanitizeExportFilename("Zeus 章节导出：前端优化", "thread_123456"),
    "Zeus-章节导出：前端优化.md",
  );
  assert.equal(sanitizeExportFilename("///...   ", "thr_abc9876543210"), "zeus-thr_abc98765.md");
  assert.equal(sanitizeExportFilename("", ""), "zeus-chapter.md");
  assert.ok(sanitizeExportFilename("a".repeat(120)).length <= 67);
});

test("escapes headings and uses dynamic backtick fences when content contains triple backticks", () => {
  assert.equal(escapeMarkdownHeading("## Line 1\nLine 2\r\nLine 3"), "Line 1 Line 2 Line 3");

  const fenced = wrapFencedCodeBlock("before\n```ts\nconst x = 1;\n```\nafter", "json");
  assert.ok(fenced.startsWith("````json\n"));
  assert.ok(fenced.endsWith("\n````"));
});

test("formats chapter transcript with messages, optional tool calls, and clean escaping", () => {
  const chapter = {
    thread_id: "thr_001",
    title: "# Sprint Review\nPart 2",
    created_at: "2026-12-27T01:00:00.000Z",
    messages: [
      {
        role: "user",
        content: "Please check @olympus status.",
        created_at: "2026-12-27T01:01:00.000Z",
        project_slug: "olympus",
      },
      {
        role: "assistant",
        content: "All checks are green.",
        created_at: "2026-12-27T01:01:05.000Z",
        tool_calls: [
          {
            tool: "recall_memory",
            ok: true,
            summary: "Found 1 note",
            arguments: { query: "```fence```", limit: 2 },
          },
          {
            tool: "list_projects",
            ok: true,
            arguments: {},
            summary: "2 active projects",
          },
        ],
      },
    ],
  };

  const withTools = formatChapterMarkdown(chapter, {
    exportedAt: "2026-12-27T02:00:00.000Z",
  });
  assert.match(withTools, /^# Sprint Review Part 2\n/);
  assert.match(withTools, /- Thread ID: `thr_001`/);
  assert.match(withTools, /- Messages: 2/);
  assert.match(withTools, /## User · 2026-12-27 01:01:00Z · @olympus/);
  assert.match(withTools, /## Zeus · 2026-12-27 01:01:05Z/);
  assert.match(withTools, /### Tool Calls \(2\)/);
  assert.match(withTools, /- `recall_memory` \[ok\] — Found 1 note/);
  assert.match(withTools, /````json/);
  assert.match(withTools, /- `list_projects` \[ok\] — 2 active projects/);
  assert.ok(withTools.endsWith("\n"));

  const withoutTools = formatChapterMarkdown(chapter, {
    includeToolCalls: false,
    exportedAt: "2026-12-27T02:00:00.000Z",
  });
  assert.doesNotMatch(withoutTools, /### Tool Calls/);
  assert.match(withoutTools, /All checks are green\./);
});

test("handles empty chapter messages gracefully", () => {
  const md = formatChapterMarkdown(
    { thread_id: "thr_empty", title: "", messages: [] },
    { exportedAt: "2026-12-27T02:00:00Z" },
  );
  assert.match(md, /^# Zeus Chapter\n/);
  assert.match(md, /_No messages in this chapter\._/);
});

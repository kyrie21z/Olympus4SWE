import assert from "node:assert/strict";
import test from "node:test";

import type {
  ZeusDelegationView,
  ZeusMessageView,
  ZeusThreadDetailResponse,
  ZeusThreadSummary,
} from "../src/api/zeusClient.ts";
import {
  buildTimeline,
  chapterDisplayTitle,
  delegationTone,
  formatAttachmentBytes,
  formatChapterDate,
  isCaretOnFirstLine,
  isCaretOnLastLine,
  nyxProvenanceForMessage,
  orderContinuousChapters,
  sortChaptersByHeadPriority,
} from "../src/components/zeus/helpers.ts";

function fakeTextarea(value: string, selectionStart: number, selectionEnd = selectionStart) {
  return { value, selectionStart, selectionEnd } as HTMLTextAreaElement;
}

test("isCaretOnFirstLine and isCaretOnLastLine honor collapsed caret line boundaries", () => {
  assert.equal(isCaretOnFirstLine(fakeTextarea("line1\nline2", 0)), true);
  assert.equal(isCaretOnFirstLine(fakeTextarea("line1\nline2", 5)), true);
  assert.equal(isCaretOnFirstLine(fakeTextarea("line1\nline2", 6)), false);
  assert.equal(isCaretOnFirstLine(fakeTextarea("line1\nline2", 0, 3)), false);

  assert.equal(isCaretOnLastLine(fakeTextarea("line1\nline2", 6)), true);
  assert.equal(isCaretOnLastLine(fakeTextarea("line1\nline2", 11)), true);
  assert.equal(isCaretOnLastLine(fakeTextarea("line1\nline2", 5)), false);
  assert.equal(isCaretOnLastLine(fakeTextarea("line1\nline2", 6, 8)), false);
});

test("formatAttachmentBytes formats bytes, kilobytes, and megabytes", () => {
  assert.equal(formatAttachmentBytes(undefined), "");
  assert.equal(formatAttachmentBytes(0), "");
  assert.equal(formatAttachmentBytes(512), "512 B");
  assert.equal(formatAttachmentBytes(1536), "1.5 KB");
  assert.equal(formatAttachmentBytes(2 * 1024 * 1024), "2.0 MB");
});

test("nyxProvenanceForMessage prioritizes update over recall", () => {
  const baseMsg = {
    message_id: "m1",
    role: "assistant",
    content: "ok",
    created_at: "2026-01-01T00:00:00Z",
    tool_calls: [],
  } as unknown as ZeusMessageView;

  assert.equal(nyxProvenanceForMessage(baseMsg), null);
  assert.equal(
    nyxProvenanceForMessage({ ...baseMsg, tool_calls: [{ name: "recall_memory" }] }),
    "recall",
  );
  assert.equal(
    nyxProvenanceForMessage({
      ...baseMsg,
      tool_calls: [{ name: "recall_memory" }, { name: "update_global_context" }],
    }),
    "update",
  );
});

test("delegationTone maps delegation statuses to semantic tones", () => {
  const cases: Array<[ZeusDelegationView["status"], "ok" | "warn" | "bad" | "muted"]> = [
    ["awaiting_human", "warn"],
    ["paused", "warn"],
    ["running", "ok"],
    ["dispatched", "ok"],
    ["completed", "ok"],
    ["failed", "bad"],
    ["cancelled", "muted"],
  ];
  for (const [status, expected] of cases) {
    assert.equal(delegationTone(status), expected);
  }
});

test("formatChapterDate handles ISO timestamps and invalid strings safely", () => {
  assert.equal(formatChapterDate(undefined), "");
  assert.equal(formatChapterDate("not-a-date-extra"), "not-a-date");
  assert.match(formatChapterDate("2026-05-14T12:00:00Z"), /^\d{2}-\d{2}$/);
});

test("chapterDisplayTitle falls back to first user message when title is default Zeus", () => {
  const makeDetail = (title: string, firstUser?: string): ZeusThreadDetailResponse =>
    ({
      thread: {
        thread_id: "th-1",
        title,
        pinned: true,
        status: "active",
        generation: 1,
        message_count: firstUser ? 1 : 0,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      messages: firstUser
        ? [
            {
              message_id: "u1",
              role: "user",
              content: firstUser,
              created_at: "2026-01-01T00:00:01Z",
            },
          ]
        : [],
      delegations: [],
      escalations: [],
      digests: [],
      queued_messages: [],
    }) as unknown as ZeusThreadDetailResponse;

  assert.equal(chapterDisplayTitle(makeDetail("Custom Title", "ignored"), "fallback"), "Custom Title");
  assert.equal(chapterDisplayTitle(makeDetail("Zeus", "Short prompt"), "fallback"), "Short prompt");
  assert.equal(
    chapterDisplayTitle(
      makeDetail("zeus", "A very long user message exceeding thirty six characters easily"),
      "fallback",
    ),
    "A very long user message exceeding …",
  );
  assert.equal(chapterDisplayTitle(makeDetail("Zeus"), "fallback"), "fallback");
});

test("sortChaptersByHeadPriority and orderContinuousChapters preserve pinned head priority", () => {
  const makeSummary = (
    id: string,
    created: string,
    updated: string,
    pinned: boolean,
  ): ZeusThreadSummary =>
    ({
      thread_id: id,
      title: id,
      pinned,
      status: "active",
      generation: 1,
      message_count: 1,
      pending_escalation_count: 0,
      created_at: created,
      updated_at: updated,
    }) as unknown as ZeusThreadSummary;

  const list = [
    makeSummary("old", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", false),
    makeSummary("pinned-head", "2026-01-02T00:00:00Z", "2026-01-02T01:00:00Z", true),
    makeSummary("newer-unpinned", "2026-01-03T00:00:00Z", "2026-01-03T01:00:00Z", false),
  ];

  const sorted = sortChaptersByHeadPriority(list);
  assert.deepEqual(
    sorted.map((s) => s.thread_id),
    ["pinned-head", "newer-unpinned", "old"],
  );

  const ordered = orderContinuousChapters(sorted, "pinned-head");
  assert.deepEqual(ordered, ["old", "newer-unpinned", "pinned-head"]);
});

test("buildTimeline merges messages, delegations, escalations, and digests in deterministic rank order", () => {
  const ts = "2026-01-01T10:00:00Z";
  const detail = {
    thread: { thread_id: "th-1", title: "T", created_at: ts, updated_at: ts },
    messages: [
      { message_id: "m-a", role: "assistant", content: "hi", created_at: ts },
      { message_id: "m-u", role: "user", content: "hello", created_at: ts },
    ],
    delegations: [{ delegation_id: "d1", status: "running", created_at: ts }],
    escalations: [{ escalation_id: "e1", status: "awaiting_user", created_at: ts }],
    digests: [{ digest_id: "dg1", created_at: ts, last_message_at: ts }],
  } as unknown as ZeusThreadDetailResponse;

  const timeline = buildTimeline(detail);
  assert.deepEqual(
    timeline.map((item) =>
      item.kind === "message" ? `${item.kind}:${item.data.role}` : item.kind,
    ),
    ["message:user", "message:assistant", "delegation", "escalation", "digest"],
  );
});

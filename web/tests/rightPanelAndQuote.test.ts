import assert from "node:assert/strict";
import test from "node:test";

import {
  buildSideChatPromoteText,
  createMessageCitation,
  formatCitedMessage,
  parseMessageCitations,
} from "../src/lib/citation.ts";
import {
  buildDiffFileTree,
  clearCollapsedDirsCache,
  getCollapsedDirs,
  parseUnifiedDiffLines,
  shouldAutoCollapseDiff,
  toggleCollapsedDir,
  type DiffFileLike,
  type DiffFileTreeFolderNode,
  type StorageLike,
} from "../src/lib/diffFileTree.ts";
import {
  INITIAL_RIGHT_PANEL_STATE,
  closeRightPanel,
  openRightPanelForTab,
  resolveDefaultRightPanelTab,
  setRightPanelTab,
  toggleRightPanelSideChat,
  toggleRightPanelWidth,
} from "../src/lib/rightPanelState.ts";

// ── rightPanelState.ts ──────────────────────────────────────────────────

test("rightPanelState: Alt+/ toggle opens from closed, switches from other tabs, and closes from side_chat", () => {
  assert.equal(resolveDefaultRightPanelTab(true), "project_qa");
  assert.equal(resolveDefaultRightPanelTab(false), "side_chat");

  const opened = toggleRightPanelSideChat(INITIAL_RIGHT_PANEL_STATE);
  assert.equal(opened.open, true);
  assert.equal(opened.activeTab, "side_chat");

  const onDiff = setRightPanelTab(opened, "diff");
  assert.equal(onDiff.open, true);
  assert.equal(onDiff.activeTab, "diff");

  // Pressing Alt+/ while on Diff switches to Side Chat without closing
  const switchedBack = toggleRightPanelSideChat(onDiff);
  assert.equal(switchedBack.open, true);
  assert.equal(switchedBack.activeTab, "side_chat");

  // Pressing Alt+/ while already on Side Chat closes the drawer
  const closed = toggleRightPanelSideChat(switchedBack);
  assert.equal(closed.open, false);
  assert.equal(closed.activeTab, "side_chat");
});

test("rightPanelState: openRightPanelForTab, closeRightPanel, and width toggle preserve state cleanly", () => {
  const onQa = openRightPanelForTab(INITIAL_RIGHT_PANEL_STATE, "project_qa");
  assert.equal(onQa.open, true);
  assert.equal(onQa.activeTab, "project_qa");
  assert.equal(onQa.expandedWidth, false);

  const wide = toggleRightPanelWidth(onQa);
  assert.equal(wide.expandedWidth, true);

  const closed = closeRightPanel(wide);
  assert.equal(closed.open, false);
  assert.equal(closed.expandedWidth, true);
  assert.equal(closeRightPanel(closed), closed);
});

// ── citation.ts ─────────────────────────────────────────────────────────

test("citation: create, format, and parse roundtrip for single and multiple citations", () => {
  const longText = "Line one   with   spaces.\n\n\n" + "a".repeat(700);
  const c1 = createMessageCitation("msg-101", longText, "assistant");
  assert.equal(c1.messageId, "msg-101");
  assert.equal(c1.role, "assistant");
  assert.ok(c1.excerpt.length <= 600);
  assert.ok(c1.label.length <= 48);
  assert.ok(c1.label.endsWith("…"));

  const c2 = createMessageCitation("msg-202", "Keep border nesting <= 2 levels.", "assistant");
  assert.equal(c2.label, "Keep border nesting <= 2 levels.");

  const formatted = formatCitedMessage([c1, c2], "请按这两条约束检查一下代码。");
  assert.ok(formatted.startsWith("> [cite:msg-101] "));
  assert.ok(formatted.includes("\n> [cite:msg-202] Keep border nesting <= 2 levels.\n\n"));

  const parsed = parseMessageCitations(formatted);
  assert.equal(parsed.citations.length, 2);
  assert.equal(parsed.citations[0].messageId, "msg-101");
  assert.equal(parsed.citations[1].messageId, "msg-202");
  assert.equal(parsed.citations[1].excerpt, "Keep border nesting <= 2 levels.");
  assert.equal(parsed.body, "请按这两条约束检查一下代码。");
});

test("citation: plain messages and ordinary blockquotes pass through unchanged", () => {
  const plain = "Hello Zeus, run tests please.";
  assert.deepEqual(parseMessageCitations(plain), { citations: [], body: plain });

  const regularQuote = "> Not a structured citation\n\nBody text";
  assert.deepEqual(parseMessageCitations(regularQuote), {
    citations: [],
    body: regularQuote,
  });
});

test("citation: buildSideChatPromoteText composes concise actionable prompt", () => {
  const text = buildSideChatPromoteText(
    [
      { role: "user", content: "为什么这里要禁用 rounded-full？" },
      { role: "assistant", content: "DESIGN.md 零胶囊规范要求标签采用平铺排版。" },
    ],
    "Zero-Pill Discipline across L0-L2 surfaces",
  );
  assert.ok(text.includes("> Zero-Pill Discipline across L0-L2 surfaces"));
  assert.ok(text.includes("追问：为什么这里要禁用 rounded-full？"));
  assert.ok(text.includes("结论：DESIGN.md 零胶囊规范要求标签采用平铺排版。"));
});

// ── diffFileTree.ts ─────────────────────────────────────────────────────

function makeDiffFile(overrides: Partial<DiffFileLike> & { path: string }): DiffFileLike {
  return {
    status: "modified",
    additions: 1,
    deletions: 0,
    is_binary: false,
    diff: "@@ -1,1 +1,2 @@\n line\n+added\n",
    ...overrides,
  };
}

test("diffFileTree: builds flattened intermediate directories, sorts folders before files, and aggregates counts", () => {
  const files: DiffFileLike[] = [
    makeDiffFile({ path: "README.md", additions: 2, deletions: 1 }),
    makeDiffFile({ path: "web/src/components/diffs/DiffPanel.tsx", additions: 40, deletions: 5 }),
    makeDiffFile({ path: "web/src/components/diffs/DiffFileTree.tsx", additions: 20, deletions: 3 }),
    makeDiffFile({ path: "web/src/components/zeus/SideThreadPane.tsx", additions: 10, deletions: 2 }),
  ];

  const tree = buildDiffFileTree(files, { flattenEmptyDirectories: true });
  assert.equal(tree.length, 2);
  assert.equal(tree[0].kind, "folder");
  assert.equal(tree[1].kind, "file");
  assert.equal(tree[1].name, "README.md");

  const topFolder = tree[0] as DiffFileTreeFolderNode;
  // web -> src -> components has single child chain so it flattens to "web/src/components"
  assert.equal(topFolder.name, "web/src/components");
  assert.equal(topFolder.additions, 70);
  assert.equal(topFolder.deletions, 10);
  assert.equal(topFolder.fileCount, 3);
  assert.equal(topFolder.children.length, 2);
  assert.equal(topFolder.children[0].name, "diffs");
  assert.equal(topFolder.children[1].name, "zeus");

  const diffsFolder = topFolder.children[0] as DiffFileTreeFolderNode;
  assert.deepEqual(
    diffsFolder.children.map((c) => c.name),
    ["DiffFileTree.tsx", "DiffPanel.tsx"],
  );
});

test("diffFileTree: persists collapsed directory state per expansionKey", () => {
  clearCollapsedDirsCache();
  const backing = new Map<string, string>();
  const mockStorage: StorageLike = {
    getItem: (key) => backing.get(key) ?? null,
    setItem: (key, value) => {
      backing.set(key, value);
    },
  };

  assert.equal(getCollapsedDirs("projA:main", mockStorage).size, 0);
  const afterCollapse = toggleCollapsedDir("projA:main", "web/src", mockStorage);
  assert.equal(afterCollapse.has("web/src"), true);

  // Separate expansionKey stays independent
  assert.equal(getCollapsedDirs("projB:main", mockStorage).has("web/src"), false);

  // Reloading from storage preserves collapsed state
  clearCollapsedDirsCache();
  assert.equal(getCollapsedDirs("projA:main", mockStorage).has("web/src"), true);

  // Toggling again expands it
  const afterExpand = toggleCollapsedDir("projA:main", "web/src", mockStorage);
  assert.equal(afterExpand.has("web/src"), false);
});

test("diffFileTree: shouldAutoCollapseDiff handles binary, long line count, and large byte size", () => {
  assert.equal(
    shouldAutoCollapseDiff(makeDiffFile({ path: "small.ts", additions: 5, deletions: 2 })),
    false,
  );
  assert.equal(
    shouldAutoCollapseDiff(makeDiffFile({ path: "logo.png", is_binary: true, diff: "" })),
    true,
  );
  assert.equal(
    shouldAutoCollapseDiff(
      makeDiffFile({ path: "many-lines.ts", diff: "+a\n".repeat(260), additions: 260 }),
    ),
    true,
  );
  assert.equal(
    shouldAutoCollapseDiff(
      makeDiffFile({ path: "wide.ts", diff: `+${"x".repeat(17000)}\n`, additions: 1 }),
    ),
    true,
  );
});

test("diffFileTree: parseUnifiedDiffLines tracks header, hunk, add, del, and context line numbers", () => {
  const sampleDiff = [
    "diff --git a/src/app.ts b/src/app.ts",
    "index 1111111..2222222 100644",
    "--- a/src/app.ts",
    "+++ b/src/app.ts",
    "@@ -10,3 +10,4 @@ function demo() {",
    " const a = 1;",
    "-const b = 2;",
    "+const b = 3;",
    "+const c = 4;",
    " return a + b;",
  ].join("\n");

  const lines = parseUnifiedDiffLines(sampleDiff);
  assert.equal(lines[0].kind, "header");
  assert.equal(lines[3].kind, "header");
  assert.equal(lines[4].kind, "hunk");
  assert.deepEqual(lines[5], {
    kind: "context",
    oldLine: 10,
    newLine: 10,
    text: " const a = 1;",
  });
  assert.deepEqual(lines[6], {
    kind: "del",
    oldLine: 11,
    newLine: null,
    text: "-const b = 2;",
  });
  assert.deepEqual(lines[7], {
    kind: "add",
    oldLine: null,
    newLine: 11,
    text: "+const b = 3;",
  });
  assert.deepEqual(lines[8], {
    kind: "add",
    oldLine: null,
    newLine: 12,
    text: "+const c = 4;",
  });
  assert.deepEqual(lines[9], {
    kind: "context",
    oldLine: 12,
    newLine: 13,
    text: " return a + b;",
  });
});

import assert from "node:assert/strict";
import test from "node:test";

import {
  buildShortcutGroups,
  filterAndRankCommands,
  filterSidebarProjects,
  firstEnabledIndex,
  groupCommandsByCategory,
  isCommandPaletteTrigger,
  isShortcutsHelpTrigger,
  moveSelectionIndex,
  scoreFuzzyToken,
  type CommandEntry,
  type SidebarProjectLike,
} from "../src/lib/commandPalette.ts";

const SAMPLE_COMMANDS: readonly CommandEntry[] = [
  {
    id: "slash-recall",
    category: "slash",
    title: "/recall <query>",
    subtitle: "Search Nyx memory context",
    keywords: ["/recall", "recall", "nyx"],
  },
  {
    id: "nav-nyx",
    category: "navigation",
    title: "记忆与上下文 (Nyx Context)",
    subtitle: "Inspect sticky notes",
    keywords: ["nyx", "context", "memory"],
  },
  {
    id: "nav-settings",
    category: "navigation",
    title: "工作台设置 (Settings)",
    subtitle: "Configure models and shortcuts",
    keywords: ["settings", "preferences"],
  },
  {
    id: "action-clear",
    category: "actions",
    title: "清空当前输入",
    keywords: ["clear", "draft", "composer"],
    disabled: true,
  },
  {
    id: "action-theme",
    category: "actions",
    title: "切换到深色主题",
    keywords: ["theme", "dark", "light"],
  },
  {
    id: "project-olympus",
    category: "projects",
    title: "Olympus4SWE",
    subtitle: "@olympus4swe",
    keywords: ["olympus4swe", "project"],
  },
  {
    id: "chapter-alpha",
    category: "chapters",
    title: "Alpha Architecture Review",
    keywords: ["chapter", "alpha"],
  },
];

test("filterAndRankCommands returns canonical category order when query is empty", () => {
  const ordered = filterAndRankCommands(SAMPLE_COMMANDS, "   ");
  assert.deepEqual(
    ordered.map((c) => c.category),
    ["navigation", "navigation", "actions", "actions", "projects", "chapters", "slash"],
  );
  const grouped = groupCommandsByCategory(ordered);
  assert.deepEqual(
    grouped.map((g) => g.category),
    ["navigation", "actions", "projects", "chapters", "slash"],
  );
});

test("filterAndRankCommands ranks exact/prefix/substring/fuzzy matches accurately", () => {
  assert.ok(scoreFuzzyToken("Settings", "settings") > scoreFuzzyToken("Settings View", "settings"));
  assert.ok(scoreFuzzyToken("Settings", "set") > scoreFuzzyToken("Presets", "set"));
  assert.ok(scoreFuzzyToken("Olympus4SWE", "o4s") > 0);

  const nyxMatches = filterAndRankCommands(SAMPLE_COMMANDS, "nyx");
  assert.equal(nyxMatches[0].id, "nav-nyx");
  assert.ok(nyxMatches.some((c) => c.id === "slash-recall"));

  const fuzzyProject = filterAndRankCommands(SAMPLE_COMMANDS, "o4s");
  assert.equal(fuzzyProject[0].id, "project-olympus");

  const multiToken = filterAndRankCommands(SAMPLE_COMMANDS, "alpha review");
  assert.deepEqual(
    multiToken.map((c) => c.id),
    ["chapter-alpha"],
  );

  assert.deepEqual(filterAndRankCommands(SAMPLE_COMMANDS, "nonexistent-xyz"), []);
});

test("moveSelectionIndex wraps cleanly and skips disabled commands", () => {
  const items = [
    { disabled: false },
    { disabled: true },
    { disabled: false },
  ];
  assert.equal(firstEnabledIndex(items), 0);
  assert.equal(moveSelectionIndex(items, 0, "next"), 2);
  assert.equal(moveSelectionIndex(items, 2, "next"), 0);
  assert.equal(moveSelectionIndex(items, 0, "prev"), 2);
  assert.equal(moveSelectionIndex([], 0, "next"), -1);
  assert.equal(moveSelectionIndex([{ disabled: true }], 0, "next"), -1);
});

test("isCommandPaletteTrigger honors Ctrl/Cmd+K and ignores IME composition or extra modifiers", () => {
  assert.equal(isCommandPaletteTrigger({ key: "k", ctrlKey: true }), true);
  assert.equal(isCommandPaletteTrigger({ key: "K", metaKey: true }), true);
  assert.equal(isCommandPaletteTrigger({ key: "k", ctrlKey: true, shiftKey: true }), false);
  assert.equal(isCommandPaletteTrigger({ key: "k", ctrlKey: true, altKey: true }), false);
  assert.equal(isCommandPaletteTrigger({ key: "k", ctrlKey: true, isComposing: true }), false);
  assert.equal(isCommandPaletteTrigger({ key: "k", ctrlKey: true, keyCode: 229 }), false);
  assert.equal(isCommandPaletteTrigger({ key: "Process", ctrlKey: true }), false);
});

test("isShortcutsHelpTrigger fires only on ? outside editable targets and IME composition", () => {
  assert.equal(isShortcutsHelpTrigger({ key: "?" }, { tagName: "BODY" }), true);
  assert.equal(
    isShortcutsHelpTrigger({ key: "?", shiftKey: true, code: "Slash" }, { tagName: "DIV" }),
    true,
  );
  assert.equal(isShortcutsHelpTrigger({ key: "?" }, { tagName: "INPUT" }), false);
  assert.equal(isShortcutsHelpTrigger({ key: "?" }, { tagName: "TEXTAREA" }), false);
  assert.equal(isShortcutsHelpTrigger({ key: "?" }, { tagName: "SELECT" }), false);
  assert.equal(
    isShortcutsHelpTrigger({ key: "?" }, { tagName: "DIV", isContentEditable: true }),
    false,
  );
  assert.equal(
    isShortcutsHelpTrigger(
      { key: "?" },
      { tagName: "DIV", getAttribute: (attr) => (attr === "role" ? "textbox" : null) },
    ),
    false,
  );
  assert.equal(
    isShortcutsHelpTrigger({ key: "?", isComposing: true }, { tagName: "BODY" }),
    false,
  );
  assert.equal(
    isShortcutsHelpTrigger({ key: "?", ctrlKey: true }, { tagName: "BODY" }),
    false,
  );
});

test("filterSidebarProjects filters active and archived projects by name, slug, and basename", () => {
  const projects: readonly SidebarProjectLike[] = [
    { slug: "olympus4swe", name: "Olympus Core", root_path: "/repo/Olympus4SWE", is_archived: false },
    { slug: "blacknote-beta", name: "Blacknote", root_path: "/repo/blacknote", is_archived: false },
    { slug: "legacy-alpha", name: "Legacy Portal", root_path: "/repo/legacy-portal", is_archived: true },
  ];

  const all = filterSidebarProjects(projects, "");
  assert.equal(all.hasQuery, false);
  assert.equal(all.active.length, 2);
  assert.equal(all.archived.length, 1);
  assert.equal(all.totalMatched, 3);

  const bySlug = filterSidebarProjects(projects, "blacknote-beta");
  assert.equal(bySlug.hasQuery, true);
  assert.deepEqual(bySlug.active.map((p) => p.slug), ["blacknote-beta"]);
  assert.equal(bySlug.archived.length, 0);

  const byNameMulti = filterSidebarProjects(projects, "olympus core");
  assert.deepEqual(byNameMulti.active.map((p) => p.slug), ["olympus4swe"]);

  const archivedMatch = filterSidebarProjects(projects, "legacy");
  assert.equal(archivedMatch.active.length, 0);
  assert.deepEqual(archivedMatch.archived.map((p) => p.slug), ["legacy-alpha"]);
  assert.equal(archivedMatch.totalMatched, 1);

  const empty = filterSidebarProjects(projects, "does-not-exist");
  assert.equal(empty.totalMatched, 0);
  assert.equal(empty.hasQuery, true);
});

test("buildShortcutGroups reflects active sendShortcut preference and platform modifier", () => {
  const enterLinux = buildShortcutGroups("enter", false);
  const composerGroup = enterLinux.find((g) => g.id === "composer");
  assert.ok(composerGroup);
  const sendItem = composerGroup.items.find((i) => i.id === "composer-send");
  const newlineItem = composerGroup.items.find((i) => i.id === "composer-newline");
  assert.deepEqual(sendItem?.keys, ["↵"]);
  assert.deepEqual(newlineItem?.keys, ["Shift", "↵"]);

  const modMac = buildShortcutGroups("mod_enter", true);
  const macGlobal = modMac.find((g) => g.id === "global");
  const macComposer = modMac.find((g) => g.id === "composer");
  assert.deepEqual(macGlobal?.items[0].keys, ["⌘", "K"]);
  assert.deepEqual(macComposer?.items.find((i) => i.id === "composer-send")?.keys, ["⌘", "↵"]);
  assert.deepEqual(macComposer?.items.find((i) => i.id === "composer-newline")?.keys, ["↵"]);
});

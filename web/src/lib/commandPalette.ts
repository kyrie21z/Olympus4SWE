/*
 * Pure domain logic for the Global Command Palette, Keyboard Shortcuts Catalog,
 * and Sidebar Project Filter. Zero React/DOM side effects for direct unit testing.
 */
import type { SendShortcutMode } from "../state/preferences";

export type CommandCategory =
  | "navigation"
  | "actions"
  | "projects"
  | "chapters"
  | "slash";

export const COMMAND_CATEGORY_ORDER: readonly CommandCategory[] = [
  "navigation",
  "actions",
  "projects",
  "chapters",
  "slash",
];

export interface CommandEntry {
  id: string;
  category: CommandCategory;
  title: string;
  subtitle?: string;
  keywords?: readonly string[];
  shortcut?: readonly string[];
  badge?: string;
  active?: boolean;
  disabled?: boolean;
}

export interface ScoredCommand<T extends CommandEntry = CommandEntry> {
  item: T;
  score: number;
}

export interface KeyboardEventLike {
  key: string;
  code?: string;
  metaKey?: boolean;
  ctrlKey?: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
  isComposing?: boolean;
  keyCode?: number;
  defaultPrevented?: boolean;
}

export interface EditableTargetLike {
  tagName?: string;
  isContentEditable?: boolean;
  getAttribute?: (name: string) => string | null;
  closest?: (selector: string) => unknown;
}

export function isImeComposingEvent(event: KeyboardEventLike): boolean {
  return Boolean(event.isComposing) || event.keyCode === 229 || event.key === "Process";
}

const EDITABLE_TAGS = new Set(["INPUT", "TEXTAREA", "SELECT"]);
const EDITABLE_ROLES = new Set(["textbox", "combobox", "searchbox"]);

export function isEditableKeyboardTarget(target: EditableTargetLike | null | undefined): boolean {
  if (!target) return false;
  const tag = target.tagName?.toUpperCase();
  if (tag && EDITABLE_TAGS.has(tag)) return true;
  if (target.isContentEditable) return true;
  const role = target.getAttribute?.("role")?.toLowerCase();
  if (role && EDITABLE_ROLES.has(role)) return true;
  if (
    typeof target.closest === "function" &&
    target.closest("input, textarea, select, [contenteditable='true'], [role='textbox'], [role='combobox'], [role='searchbox']")
  ) {
    return true;
  }
  return false;
}

export function isCommandPaletteTrigger(event: KeyboardEventLike): boolean {
  if (isImeComposingEvent(event)) return false;
  if (!event.metaKey && !event.ctrlKey) return false;
  if (event.altKey || event.shiftKey) return false;
  return event.key.toLowerCase() === "k";
}

export function isShortcutsHelpTrigger(
  event: KeyboardEventLike,
  target: EditableTargetLike | null | undefined,
): boolean {
  if (event.defaultPrevented || isImeComposingEvent(event)) return false;
  if (event.metaKey || event.ctrlKey || event.altKey) return false;
  if (isEditableKeyboardTarget(target)) return false;
  return event.key === "?" || (Boolean(event.shiftKey) && event.code === "Slash");
}

function normalizeToken(value: string): string {
  return value.trim().toLowerCase();
}

/**
 * Computes a positive match score for a single lowercase token against a candidate string,
 * or 0 if it does not match. Supports exact, prefix, word-boundary, substring, and ordered
 * subsequence (fuzzy) matching.
 */
export function scoreFuzzyToken(candidate: string, token: string): number {
  const haystack = candidate.toLowerCase();
  if (!haystack || !token) return 0;
  if (haystack === token) return 120;
  if (haystack.startsWith(token)) return 92;

  const idx = haystack.indexOf(token);
  if (idx !== -1) {
    const prev = haystack[idx - 1];
    const atBoundary = prev === " " || prev === "-" || prev === "_" || prev === "/" || prev === ".";
    return atBoundary ? 72 : 56;
  }

  // Ordered subsequence fuzzy match (only for queries >= 2 chars to avoid single-char noise).
  if (token.length < 2) return 0;
  let cursor = 0;
  let firstMatch = -1;
  let consecutive = 0;
  let maxConsecutive = 0;
  let prevIdx = -2;

  for (let i = 0; i < token.length; i += 1) {
    const ch = token[i];
    const found = haystack.indexOf(ch, cursor);
    if (found === -1) return 0;
    if (firstMatch === -1) firstMatch = found;
    if (found === prevIdx + 1) {
      consecutive += 1;
      if (consecutive > maxConsecutive) maxConsecutive = consecutive;
    } else {
      consecutive = 1;
    }
    prevIdx = found;
    cursor = found + 1;
  }

  const span = Math.max(1, prevIdx - firstMatch + 1);
  const compactness = Math.round((token.length / span) * 16);
  const earlyBonus = firstMatch === 0 ? 8 : firstMatch <= 3 ? 4 : 0;
  return 16 + compactness + maxConsecutive * 3 + earlyBonus;
}

function scoreItemAgainstTokens(item: CommandEntry, tokens: readonly string[]): number {
  let total = 0;
  const keywords = item.keywords ?? [];
  const subtitle = item.subtitle ?? "";

  for (const token of tokens) {
    const titleScore = scoreFuzzyToken(item.title, token);
    const subtitleScore = subtitle ? Math.round(scoreFuzzyToken(subtitle, token) * 0.65) : 0;
    let keywordScore = 0;
    for (const kw of keywords) {
      const s = Math.round(scoreFuzzyToken(kw, token) * 0.8);
      if (s > keywordScore) keywordScore = s;
    }
    const best = Math.max(titleScore, subtitleScore, keywordScore);
    if (best <= 0) return 0;
    total += best;
  }
  return total;
}

const CATEGORY_RANK = new Map<CommandCategory, number>(
  COMMAND_CATEGORY_ORDER.map((category, index) => [category, index]),
);

export function filterAndRankCommands<T extends CommandEntry>(
  items: readonly T[],
  query: string,
): T[] {
  const tokens = query
    .trim()
    .split(/\s+/)
    .map(normalizeToken)
    .filter(Boolean);

  if (tokens.length === 0) {
    return items
      .map((item, index) => ({ item, index }))
      .sort((a, b) => {
        const catDiff =
          (CATEGORY_RANK.get(a.item.category) ?? 99) -
          (CATEGORY_RANK.get(b.item.category) ?? 99);
        return catDiff !== 0 ? catDiff : a.index - b.index;
      })
      .map((entry) => entry.item);
  }

  const scored: Array<{ item: T; score: number; index: number }> = [];
  for (let i = 0; i < items.length; i += 1) {
    const item = items[i];
    const score = scoreItemAgainstTokens(item, tokens);
    if (score > 0) {
      scored.push({ item, score, index: i });
    }
  }

  scored.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    const catDiff =
      (CATEGORY_RANK.get(a.item.category) ?? 99) -
      (CATEGORY_RANK.get(b.item.category) ?? 99);
    return catDiff !== 0 ? catDiff : a.index - b.index;
  });

  return scored.map((entry) => entry.item);
}

export function groupCommandsByCategory<T extends CommandEntry>(
  items: readonly T[],
): Array<{ category: CommandCategory; items: T[] }> {
  const buckets = new Map<CommandCategory, T[]>();
  for (const item of items) {
    const existing = buckets.get(item.category);
    if (existing) {
      existing.push(item);
    } else {
      buckets.set(item.category, [item]);
    }
  }
  const ordered: Array<{ category: CommandCategory; items: T[] }> = [];
  for (const category of COMMAND_CATEGORY_ORDER) {
    const group = buckets.get(category);
    if (group && group.length > 0) {
      ordered.push({ category, items: group });
    }
  }
  return ordered;
}

export function moveSelectionIndex<T extends Pick<CommandEntry, "disabled">>(
  items: readonly T[],
  currentIndex: number,
  direction: "next" | "prev",
): number {
  const count = items.length;
  if (count === 0) return -1;

  const delta = direction === "next" ? 1 : -1;
  const start =
    currentIndex >= 0 && currentIndex < count
      ? currentIndex
      : direction === "next"
        ? -1
        : 0;

  for (let step = 1; step <= count; step += 1) {
    const candidate = (start + delta * step + count * 2) % count;
    if (!items[candidate].disabled) return candidate;
  }
  return -1;
}

export function firstEnabledIndex<T extends Pick<CommandEntry, "disabled">>(
  items: readonly T[],
): number {
  for (let i = 0; i < items.length; i += 1) {
    if (!items[i].disabled) return i;
  }
  return -1;
}

export interface SidebarProjectLike {
  slug: string;
  name: string;
  root_path?: string;
  is_archived?: boolean;
}

export interface FilteredSidebarProjects<T extends SidebarProjectLike> {
  active: T[];
  archived: T[];
  totalMatched: number;
  hasQuery: boolean;
}

function projectBasename(rootPath: string | undefined): string {
  if (!rootPath) return "";
  const trimmed = rootPath.replace(/[/\\]+$/, "");
  const parts = trimmed.split(/[/\\]/);
  return parts[parts.length - 1] ?? "";
}

export function filterSidebarProjects<T extends SidebarProjectLike>(
  projects: readonly T[],
  query: string,
): FilteredSidebarProjects<T> {
  const tokens = query
    .trim()
    .split(/\s+/)
    .map(normalizeToken)
    .filter(Boolean);

  const hasQuery = tokens.length > 0;
  const active: T[] = [];
  const archived: T[] = [];

  for (const project of projects) {
    if (hasQuery) {
      const fields = [project.name, project.slug, projectBasename(project.root_path)];
      const matchesAll = tokens.every((token) =>
        fields.some((field) => field && field.toLowerCase().includes(token)),
      );
      if (!matchesAll) continue;
    }
    if (project.is_archived) {
      archived.push(project);
    } else {
      active.push(project);
    }
  }

  return {
    active,
    archived,
    totalMatched: active.length + archived.length,
    hasQuery,
  };
}

export interface ShortcutItem {
  id: string;
  keys: readonly string[];
  labelKey: string;
  detailKey?: string;
}

export interface ShortcutGroup {
  id: "global" | "composer" | "timeline";
  titleKey: string;
  items: readonly ShortcutItem[];
}

/**
 * Returns only verified, live shortcuts wired in App.tsx, ZeusShell.tsx, and NyxContextBoard.tsx.
 */
export function buildShortcutGroups(
  sendShortcut: SendShortcutMode,
  isMac: boolean,
): readonly ShortcutGroup[] {
  const mod = isMac ? "⌘" : "Ctrl";
  const sendKeys = sendShortcut === "enter" ? ["↵"] : [mod, "↵"];
  const newlineKeys = sendShortcut === "enter" ? ["Shift", "↵"] : ["↵"];

  return [
    {
      id: "global",
      titleKey: "全局导航与面板",
      items: [
        {
          id: "command-palette",
          keys: [mod, "K"],
          labelKey: "打开 / 关闭全局命令面板",
        },
        {
          id: "shortcuts-help",
          keys: ["?"],
          labelKey: "打开快捷键速查表（非输入焦点）",
        },
        {
          id: "escape-dismiss",
          keys: ["Esc"],
          labelKey: "关闭当前弹窗、命令面板、图片预览或补全菜单",
        },
      ],
    },
    {
      id: "composer",
      titleKey: "主控对话输入框",
      items: [
        {
          id: "composer-send",
          keys: sendKeys,
          labelKey: "发送指令（运行中为实时转向）",
          detailKey:
            sendShortcut === "enter"
              ? "当前偏好：Enter 发送"
              : "当前偏好：Ctrl/⌘+Enter 发送",
        },
        {
          id: "composer-newline",
          keys: newlineKeys,
          labelKey: "输入框内换行",
        },
        {
          id: "composer-queue",
          keys: [isMac ? "⌥" : "Alt", "↵"],
          labelKey: "运行中排队发送（当前回合结束后接续）",
        },
        {
          id: "composer-slash",
          keys: ["/"],
          labelKey: "呼出斜杠命令补全（↑/↓ 选择，Tab 补全，Enter 执行）",
        },
        {
          id: "composer-mention",
          keys: ["@"],
          labelKey: "呼出项目引用补全（Enter 插入项目）",
        },
        {
          id: "composer-history",
          keys: ["↑", "↓"],
          labelKey: "在输入框首行 / 末行回溯历史已发指令（Esc 恢复草稿）",
        },
        {
          id: "composer-paste",
          keys: [mod, "V"],
          labelKey: "粘贴截图附件或自动折叠大段文本胶囊",
        },
      ],
    },
    {
      id: "timeline",
      titleKey: "时间线浏览",
      items: [
        {
          id: "timeline-jump",
          keys: ["Shift", "↑ / ↓"],
          labelKey: "在对话时间线消息节点间上下跳转",
        },
      ],
    },
  ];
}

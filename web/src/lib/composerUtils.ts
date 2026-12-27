/**
 * Pure domain helpers for the Zeus composer:
 * - Per-thread localStorage draft persistence with safe try/catch & LRU cap
 * - Large text paste auto-collapsing into named `pasted-text.txt` capsules
 * - Slash (`/`) command registry & prefix filtering (real supported commands only)
 * - Invisible / BiDi Unicode stripping on paste (preserving legitimate emoji ZWJ)
 */

export const COMPOSER_DRAFT_STORAGE_PREFIX = "olympus.zeus.draft.v1:";
export const NEW_THREAD_DRAFT_KEY = "__new__";
export const MAX_PERSISTED_DRAFT_CHARS = 120_000;
export const MAX_PERSISTED_PASTE_TOTAL_CHARS = 256_000;
export const MAX_PERSISTED_DRAFT_ENTRIES = 30;

export const LARGE_PASTE_CHAR_THRESHOLD = 32_768;
export const MAX_PASTE_TEXT_ITEMS = 8;

export interface PastedTextItem {
  id: string;
  name: string;
  content: string;
  charCount: number;
  lineCount: number;
  byteSize: number;
}

export interface PersistedComposerDraft {
  text: string;
  pastedTexts: PastedTextItem[];
}

interface StoredDraftEnvelope {
  text: string;
  pastedTexts?: PastedTextItem[];
  updatedAt: number;
}

export function resolveDraftStorageKey(threadId: string | null | undefined): string {
  const clean = typeof threadId === "string" ? threadId.trim() : "";
  return clean ? clean : NEW_THREAD_DRAFT_KEY;
}

function fullDraftKey(storageKey: string): string {
  return `${COMPOSER_DRAFT_STORAGE_PREFIX}${storageKey}`;
}

function isValidPastedTextItem(value: unknown): value is PastedTextItem {
  if (!value || typeof value !== "object") return false;
  const rec = value as Record<string, unknown>;
  return (
    typeof rec.id === "string" &&
    typeof rec.name === "string" &&
    typeof rec.content === "string" &&
    typeof rec.charCount === "number" &&
    typeof rec.lineCount === "number" &&
    typeof rec.byteSize === "number"
  );
}

export function readComposerDraft(storageKey: string): PersistedComposerDraft {
  if (typeof window === "undefined") {
    return { text: "", pastedTexts: [] };
  }
  try {
    const raw = window.localStorage.getItem(fullDraftKey(storageKey));
    if (!raw) return { text: "", pastedTexts: [] };
    const parsed = JSON.parse(raw) as Partial<StoredDraftEnvelope>;
    const text = typeof parsed.text === "string" ? parsed.text : "";
    const pastedTexts = Array.isArray(parsed.pastedTexts)
      ? parsed.pastedTexts.filter(isValidPastedTextItem).slice(0, MAX_PASTE_TEXT_ITEMS)
      : [];
    return { text, pastedTexts };
  } catch {
    return { text: "", pastedTexts: [] };
  }
}

function pruneDraftStorageIfNeeded(keepKey: string): void {
  if (typeof window === "undefined") return;
  try {
    const entries: Array<{ key: string; updatedAt: number }> = [];
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const key = window.localStorage.key(i);
      if (!key || !key.startsWith(COMPOSER_DRAFT_STORAGE_PREFIX)) continue;
      let updatedAt = 0;
      try {
        const raw = window.localStorage.getItem(key);
        if (raw) {
          const parsed = JSON.parse(raw) as Partial<StoredDraftEnvelope>;
          if (typeof parsed.updatedAt === "number") {
            updatedAt = parsed.updatedAt;
          }
        }
      } catch {
        updatedAt = 0;
      }
      entries.push({ key, updatedAt });
    }
    if (entries.length <= MAX_PERSISTED_DRAFT_ENTRIES) return;
    entries.sort((a, b) => a.updatedAt - b.updatedAt);
    let toRemove = entries.length - MAX_PERSISTED_DRAFT_ENTRIES;
    for (const entry of entries) {
      if (toRemove <= 0) break;
      if (entry.key === keepKey) continue;
      window.localStorage.removeItem(entry.key);
      toRemove -= 1;
    }
  } catch {
    // Ignore storage enumeration failures.
  }
}

export function writeComposerDraft(
  storageKey: string,
  text: string,
  pastedTexts: readonly PastedTextItem[] = [],
): void {
  if (typeof window === "undefined") return;
  const fullKey = fullDraftKey(storageKey);
  const boundedText =
    text.length > MAX_PERSISTED_DRAFT_CHARS ? text.slice(0, MAX_PERSISTED_DRAFT_CHARS) : text;
  const totalPastedChars = pastedTexts.reduce((sum, item) => sum + item.content.length, 0);
  const persistedPastes =
    totalPastedChars <= MAX_PERSISTED_PASTE_TOTAL_CHARS ? [...pastedTexts] : [];

  if (!boundedText && persistedPastes.length === 0) {
    clearComposerDraft(storageKey);
    return;
  }

  const envelope: StoredDraftEnvelope = {
    text: boundedText,
    ...(persistedPastes.length > 0 ? { pastedTexts: persistedPastes } : {}),
    updatedAt: Date.now(),
  };

  try {
    window.localStorage.setItem(fullKey, JSON.stringify(envelope));
    pruneDraftStorageIfNeeded(fullKey);
  } catch {
    // Retry with text only if quota was exceeded by pastedText payloads.
    if (persistedPastes.length > 0 && boundedText) {
      try {
        const slim: StoredDraftEnvelope = { text: boundedText, updatedAt: Date.now() };
        window.localStorage.setItem(fullKey, JSON.stringify(slim));
      } catch {
        // Ignore private mode / strict storage quota errors.
      }
    }
  }
}

export function clearComposerDraft(storageKey: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(fullDraftKey(storageKey));
  } catch {
    // Ignore storage removal errors.
  }
}

const PASTED_FILENAME_RE = /^pasted-text(?:-(\d+))?\.txt$/;

export function nextPastedTextFilename(existing: readonly PastedTextItem[]): string {
  const used = new Set<number>();
  for (const item of existing) {
    const match = PASTED_FILENAME_RE.exec(item.name);
    if (!match) continue;
    used.add(match[1] ? Number.parseInt(match[1], 10) : 1);
  }
  if (!used.has(1)) return "pasted-text.txt";
  let n = 2;
  while (used.has(n)) {
    n += 1;
  }
  return `pasted-text-${n}.txt`;
}

function measureUtf8Bytes(text: string): number {
  if (typeof TextEncoder !== "undefined") {
    return new TextEncoder().encode(text).length;
  }
  return text.length;
}

export function createPastedTextItem(
  content: string,
  existing: readonly PastedTextItem[],
): PastedTextItem {
  const lineCount = content.length === 0 ? 0 : content.split(/\r\n|\r|\n/).length;
  return {
    id: `paste-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    name: nextPastedTextFilename(existing),
    content,
    charCount: content.length,
    lineCount,
    byteSize: measureUtf8Bytes(content),
  };
}

export function composeMessageWithPastedTexts(
  draftText: string,
  pastedTexts: readonly PastedTextItem[],
): string {
  const base = draftText.trim();
  if (pastedTexts.length === 0) return base;
  const blocks = pastedTexts.map((item) => `--- ${item.name} ---\n${item.content}`);
  if (!base) {
    return blocks.join("\n\n");
  }
  return `${base}\n\n${blocks.join("\n\n")}`;
}

export function formatPastedByteSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export interface SlashCommandEntry {
  id: string;
  command: string;
  kind: "command" | "template";
  descriptionKey: string;
  argsHintKey?: string;
  insertText?: string;
  localizedInsertTextKey?: string;
}

/**
 * Only commands backed by real ZeusShell handlers or concrete Zeus prompt templates.
 */
export const SLASH_COMMANDS: readonly SlashCommandEntry[] = [
  {
    id: "recall",
    command: "/recall",
    kind: "command",
    descriptionKey: "检索 Nyx 记忆上下文",
    argsHintKey: "<关键词>",
    insertText: "/recall ",
  },
  {
    id: "status",
    command: "/status",
    kind: "template",
    descriptionKey: "预填当前项目、委派与升级状态巡检指令",
    localizedInsertTextKey: "请汇总当前所有活跃项目、运行中委派任务和待处理升级的状态。",
  },
  {
    id: "context",
    command: "/context",
    kind: "command",
    descriptionKey: "打开 Nyx 记忆便签面板",
    insertText: "/context",
  },
  {
    id: "runs",
    command: "/runs",
    kind: "command",
    descriptionKey: "查看全部运行记录",
    insertText: "/runs",
  },
  {
    id: "settings",
    command: "/settings",
    kind: "command",
    descriptionKey: "打开模型与快捷键设置",
    insertText: "/settings",
  },
];

const SLASH_QUERY_RE = /^\/([a-zA-Z0-9_-]*)$/;

export function matchSlashCommandQuery(draft: string): string | null {
  const match = SLASH_QUERY_RE.exec(draft);
  return match ? match[1].toLowerCase() : null;
}

export function filterSlashCommands(query: string): SlashCommandEntry[] {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return [...SLASH_COMMANDS];
  return SLASH_COMMANDS.filter((entry) => {
    const cmdName = entry.command.slice(1).toLowerCase();
    return cmdName.startsWith(normalized) || cmdName.includes(normalized);
  });
}

// Always-strip invisible / BiDi control characters (Trojan Source & zero-width noise).
// Preserves normal whitespace (\n, \r, \t, space), CJK characters, and valid emoji ZWJ sequences.
const ALWAYS_STRIP_INVISIBLE_RE =
  /[\u00AD\u061C\u200B\u200C\u200E\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF]/g;

let emojiCharRe: RegExp | null = null;
try {
  emojiCharRe = /\p{Extended_Pictographic}/u;
} catch {
  emojiCharRe = null;
}

function isEmojiAdjacentZwj(text: string, index: number): boolean {
  if (!emojiCharRe) return false;
  const prevChar = index > 0 ? Array.from(text.slice(Math.max(0, index - 2), index)).pop() : "";
  const nextChar = index + 1 < text.length ? Array.from(text.slice(index + 1, index + 3))[0] : "";
  return Boolean(prevChar && nextChar && (emojiCharRe.test(prevChar) || emojiCharRe.test(nextChar)));
}

export interface InvisibleUnicodeStripResult {
  cleaned: string;
  removedCount: number;
}

export function stripInvisibleUnicode(input: string): InvisibleUnicodeStripResult {
  let removedCount = 0;
  let intermediate = input.replace(ALWAYS_STRIP_INVISIBLE_RE, () => {
    removedCount += 1;
    return "";
  });

  if (intermediate.includes("\u200D")) {
    let out = "";
    for (let i = 0; i < intermediate.length; i += 1) {
      const ch = intermediate[i];
      if (ch === "\u200D" && !isEmojiAdjacentZwj(intermediate, i)) {
        removedCount += 1;
        continue;
      }
      out += ch;
    }
    intermediate = out;
  }

  return { cleaned: intermediate, removedCount };
}

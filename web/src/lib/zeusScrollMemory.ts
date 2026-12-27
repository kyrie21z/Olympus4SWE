/**
 * Per-thread scroll position memory and restoration helpers for the Zeus timeline.
 *
 * Uses a bounded LRU in-memory Map mirrored to sessionStorage (with safe try/catch)
 * so reading positions survive both activeMode switches (Settings/Nyx) and full
 * ZeusShell unmounts (Runs/Ariadne Run detail) without cross-tab pollution.
 */

export const ZEUS_SCROLL_MEMORY_STORAGE_KEY = "olympus.zeus.scroll.v1";
export const MAX_ZEUS_SCROLL_MEMORY_ENTRIES = 64;
export const SCROLL_TO_END_THRESHOLD = 120;
export const SCROLL_OVERFLOW_THRESHOLD = 80;

export interface ZeusScrollMemoryEntry {
  scrollTop: number;
  nearBottom: boolean;
}

export interface TimelineScrollMetrics {
  scrollTop: number;
  scrollHeight: number;
  clientHeight: number;
}

export interface TimelineScrollState {
  scrollTop: number;
  nearBottom: boolean;
  showScrollToEnd: boolean;
}

export interface RestoreScrollTarget {
  targetScrollTop: number;
  nearBottom: boolean;
  showScrollToEnd: boolean;
}

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export interface ZeusScrollMemory {
  read(threadId: string | null | undefined): ZeusScrollMemoryEntry | null;
  write(threadId: string | null | undefined, entry: ZeusScrollMemoryEntry): void;
  clear(): void;
  size(): number;
}

function normalizeThreadKey(threadId: string | null | undefined): string | null {
  const clean = typeof threadId === "string" ? threadId.trim() : "";
  return clean || null;
}

function isValidEntry(value: unknown): value is ZeusScrollMemoryEntry {
  if (!value || typeof value !== "object") return false;
  const rec = value as Record<string, unknown>;
  return (
    typeof rec.scrollTop === "number" &&
    Number.isFinite(rec.scrollTop) &&
    rec.scrollTop >= 0 &&
    typeof rec.nearBottom === "boolean"
  );
}

function getDefaultSessionStorage(): StorageLike | null {
  if (typeof window === "undefined") return null;
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

export function computeTimelineScrollState(
  metrics: TimelineScrollMetrics,
  nearBottomThreshold = SCROLL_TO_END_THRESHOLD,
  overflowThreshold = SCROLL_OVERFLOW_THRESHOLD,
): TimelineScrollState {
  const scrollHeight =
    Number.isFinite(metrics.scrollHeight) && metrics.scrollHeight > 0
      ? metrics.scrollHeight
      : 0;
  const clientHeight =
    Number.isFinite(metrics.clientHeight) && metrics.clientHeight > 0
      ? metrics.clientHeight
      : 0;
  const maxScrollTop = Math.max(0, scrollHeight - clientHeight);
  const rawScrollTop =
    Number.isFinite(metrics.scrollTop) && metrics.scrollTop > 0 ? metrics.scrollTop : 0;
  const scrollTop = Math.min(maxScrollTop, rawScrollTop);
  const distanceFromBottom = Math.max(0, scrollHeight - scrollTop - clientHeight);
  const nearBottom = distanceFromBottom <= nearBottomThreshold;
  const hasOverflow = scrollHeight > clientHeight + overflowThreshold;

  return {
    scrollTop,
    nearBottom,
    showScrollToEnd: !nearBottom && hasOverflow,
  };
}

export function resolveRestoreScrollTarget(
  saved: ZeusScrollMemoryEntry | null | undefined,
  metrics: Pick<TimelineScrollMetrics, "scrollHeight" | "clientHeight">,
  nearBottomThreshold = SCROLL_TO_END_THRESHOLD,
  overflowThreshold = SCROLL_OVERFLOW_THRESHOLD,
): RestoreScrollTarget {
  const scrollHeight =
    Number.isFinite(metrics.scrollHeight) && metrics.scrollHeight > 0
      ? metrics.scrollHeight
      : 0;
  const clientHeight =
    Number.isFinite(metrics.clientHeight) && metrics.clientHeight > 0
      ? metrics.clientHeight
      : 0;
  const maxScrollTop = Math.max(0, scrollHeight - clientHeight);

  if (
    saved &&
    !saved.nearBottom &&
    Number.isFinite(saved.scrollTop) &&
    saved.scrollTop > 0
  ) {
    const clampedTop = Math.min(saved.scrollTop, maxScrollTop);
    const state = computeTimelineScrollState(
      { scrollTop: clampedTop, scrollHeight, clientHeight },
      nearBottomThreshold,
      overflowThreshold,
    );
    return {
      targetScrollTop: clampedTop,
      nearBottom: state.nearBottom,
      showScrollToEnd: state.showScrollToEnd,
    };
  }

  return {
    targetScrollTop: maxScrollTop,
    nearBottom: true,
    showScrollToEnd: false,
  };
}

export function createZeusScrollMemory(options?: {
  maxEntries?: number;
  storage?: StorageLike | null;
  storageKey?: string;
}): ZeusScrollMemory {
  const maxEntries = Math.max(1, options?.maxEntries ?? MAX_ZEUS_SCROLL_MEMORY_ENTRIES);
  const storageKey = options?.storageKey ?? ZEUS_SCROLL_MEMORY_STORAGE_KEY;
  const hasExplicitStorage = options !== undefined && "storage" in options;
  const entries = new Map<string, ZeusScrollMemoryEntry>();
  let hydratedFromStorage = false;

  const resolveStorage = (): StorageLike | null =>
    hasExplicitStorage ? (options?.storage ?? null) : getDefaultSessionStorage();

  const hydrateOnce = (): void => {
    if (hydratedFromStorage) return;
    hydratedFromStorage = true;
    const storage = resolveStorage();
    if (!storage) return;
    try {
      const raw = storage.getItem(storageKey);
      if (!raw) return;
      const parsed = JSON.parse(raw) as unknown;
      if (!Array.isArray(parsed)) return;
      for (const item of parsed) {
        if (!Array.isArray(item) || item.length !== 2) continue;
        const [rawKey, rawEntry] = item;
        const key = normalizeThreadKey(typeof rawKey === "string" ? rawKey : null);
        if (!key || !isValidEntry(rawEntry)) continue;
        entries.delete(key);
        entries.set(key, {
          scrollTop: Math.max(0, rawEntry.scrollTop),
          nearBottom: rawEntry.nearBottom,
        });
      }
      while (entries.size > maxEntries) {
        const oldestKey = entries.keys().next().value;
        if (oldestKey === undefined) break;
        entries.delete(oldestKey);
      }
    } catch {
      // Ignore corrupted or inaccessible sessionStorage.
    }
  };

  const persist = (): void => {
    const storage = resolveStorage();
    if (!storage) return;
    try {
      storage.setItem(storageKey, JSON.stringify(Array.from(entries.entries())));
    } catch {
      // Ignore quota / privacy-mode storage errors.
    }
  };

  return {
    read(threadId) {
      const key = normalizeThreadKey(threadId);
      if (!key) return null;
      hydrateOnce();
      const found = entries.get(key);
      if (!found) return null;
      // Promote to most-recently-used without re-serializing on read.
      entries.delete(key);
      entries.set(key, found);
      return { scrollTop: found.scrollTop, nearBottom: found.nearBottom };
    },

    write(threadId, entry) {
      const key = normalizeThreadKey(threadId);
      if (!key || !Number.isFinite(entry.scrollTop)) return;
      hydrateOnce();
      const normalized: ZeusScrollMemoryEntry = {
        scrollTop: Math.max(0, entry.scrollTop),
        nearBottom: Boolean(entry.nearBottom),
      };
      entries.delete(key);
      entries.set(key, normalized);
      while (entries.size > maxEntries) {
        const oldestKey = entries.keys().next().value;
        if (oldestKey === undefined) break;
        entries.delete(oldestKey);
      }
      persist();
    },

    clear() {
      entries.clear();
      hydratedFromStorage = true;
      const storage = resolveStorage();
      if (!storage) return;
      try {
        storage.removeItem(storageKey);
      } catch {
        // Ignore storage removal errors.
      }
    },

    size() {
      hydrateOnce();
      return entries.size;
    },
  };
}

const defaultZeusScrollMemory = createZeusScrollMemory();

export function readZeusScrollPosition(
  threadId: string | null | undefined,
): ZeusScrollMemoryEntry | null {
  return defaultZeusScrollMemory.read(threadId);
}

export function writeZeusScrollPosition(
  threadId: string | null | undefined,
  entry: ZeusScrollMemoryEntry,
): void {
  defaultZeusScrollMemory.write(threadId, entry);
}

export function clearZeusScrollMemory(): void {
  defaultZeusScrollMemory.clear();
}

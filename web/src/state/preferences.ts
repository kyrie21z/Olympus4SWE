/*
 * Persistent Client Preferences Store (Appearance, Typography, Accent, Model Selection)
 * Single source for client-side UI preferences persisted in localStorage.
 */
import { useSyncExternalStore } from "react";

export type AccentPreset = "gold" | "indigo" | "emerald" | "crimson" | "graphite";
export type FontPreset = "editorial" | "sans" | "serif" | "mono";
export type FontSizePreset = "sm" | "md" | "lg" | "xl";

export interface UserPreferences {
  accent: AccentPreset;
  fontPreset: FontPreset;
  fontSize: FontSizePreset;
  defaultProvider: string | null;
  defaultModel: string | null;
}

export const DEFAULT_PREFERENCES: UserPreferences = {
  accent: "gold",
  fontPreset: "editorial",
  fontSize: "md",
  defaultProvider: null,
  defaultModel: null,
};

const STORAGE_KEY = "olympus.preferences.v1";

const VALID_ACCENTS = new Set<AccentPreset>(["gold", "indigo", "emerald", "crimson", "graphite"]);
const VALID_FONTS = new Set<FontPreset>(["editorial", "sans", "serif", "mono"]);
const VALID_SIZES = new Set<FontSizePreset>(["sm", "md", "lg", "xl"]);

function sanitize(raw: unknown): UserPreferences {
  if (!raw || typeof raw !== "object") return { ...DEFAULT_PREFERENCES };
  const record = raw as Record<string, unknown>;
  const accent = VALID_ACCENTS.has(record.accent as AccentPreset)
    ? (record.accent as AccentPreset)
    : DEFAULT_PREFERENCES.accent;
  const fontPreset = VALID_FONTS.has(record.fontPreset as FontPreset)
    ? (record.fontPreset as FontPreset)
    : DEFAULT_PREFERENCES.fontPreset;
  const fontSize = VALID_SIZES.has(record.fontSize as FontSizePreset)
    ? (record.fontSize as FontSizePreset)
    : DEFAULT_PREFERENCES.fontSize;
  const defaultProvider =
    typeof record.defaultProvider === "string" && record.defaultProvider.trim()
      ? record.defaultProvider.trim()
      : null;
  const defaultModel =
    typeof record.defaultModel === "string" && record.defaultModel.trim()
      ? record.defaultModel.trim()
      : null;
  return { accent, fontPreset, fontSize, defaultProvider, defaultModel };
}

function readStored(): UserPreferences {
  if (typeof window === "undefined") return { ...DEFAULT_PREFERENCES };
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULT_PREFERENCES };
    return sanitize(JSON.parse(raw));
  } catch {
    return { ...DEFAULT_PREFERENCES };
  }
}

let currentPreferences: UserPreferences = readStored();
const listeners = new Set<() => void>();

export function applyPreferencesToDocument(prefs: UserPreferences = currentPreferences): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.dataset.accent = prefs.accent;
  root.dataset.font = prefs.fontPreset;
  root.dataset.fontSize = prefs.fontSize;
}

function persist(next: UserPreferences): void {
  currentPreferences = next;
  applyPreferencesToDocument(next);
  if (typeof window !== "undefined") {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch {
      // Ignore storage quota / private mode failures.
    }
  }
  for (const listener of listeners) {
    listener();
  }
}

export function getPreferences(): UserPreferences {
  return currentPreferences;
}

export function updatePreferences(patch: Partial<UserPreferences>): UserPreferences {
  const merged = sanitize({ ...currentPreferences, ...patch });
  persist(merged);
  return merged;
}

export function resetAppearancePreferences(): UserPreferences {
  const merged: UserPreferences = {
    ...currentPreferences,
    accent: DEFAULT_PREFERENCES.accent,
    fontPreset: DEFAULT_PREFERENCES.fontPreset,
    fontSize: DEFAULT_PREFERENCES.fontSize,
  };
  persist(merged);
  return merged;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function usePreferences(): UserPreferences {
  return useSyncExternalStore(subscribe, getPreferences, getPreferences);
}

// Apply immediately on module load to prevent theme/font flash on first paint.
applyPreferencesToDocument(currentPreferences);

/*
 * Persistent Client Preferences Store (Appearance, Typography, Accent, Model Selection)
 * Single source for client-side UI preferences persisted in localStorage.
 */
import { useSyncExternalStore } from "react";

export type AccentPreset = "gold" | "indigo" | "emerald" | "crimson" | "graphite";
export type FontPreset = "editorial" | "sans" | "serif" | "mono";
export type FontSizePreset = "sm" | "md" | "lg" | "xl";
export type SendShortcutMode = "enter" | "mod_enter";

export const SEND_SHORTCUT_STORAGE_KEY = "olympus.zeus.sendShortcut";

export function isMacPlatform(): boolean {
  if (typeof navigator === "undefined") return false;
  return /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent);
}

function readStoredSendShortcut(): SendShortcutMode {
  if (typeof window === "undefined") return "enter";
  try {
    const raw = window.localStorage.getItem(SEND_SHORTCUT_STORAGE_KEY);
    if (raw === "mod_enter" || raw === "enter") return raw;
  } catch {
    // Ignore restricted storage environments.
  }
  return "enter";
}

let currentSendShortcut: SendShortcutMode = readStoredSendShortcut();
const sendShortcutListeners = new Set<() => void>();

export function getSendShortcut(): SendShortcutMode {
  return currentSendShortcut;
}

export function setSendShortcut(mode: SendShortcutMode): SendShortcutMode {
  const next: SendShortcutMode = mode === "mod_enter" ? "mod_enter" : "enter";
  currentSendShortcut = next;
  if (typeof window !== "undefined") {
    try {
      window.localStorage.setItem(SEND_SHORTCUT_STORAGE_KEY, next);
    } catch {
      // Ignore storage quota / private mode failures.
    }
  }
  for (const listener of sendShortcutListeners) {
    listener();
  }
  return next;
}

function subscribeSendShortcut(listener: () => void): () => void {
  sendShortcutListeners.add(listener);
  return () => {
    sendShortcutListeners.delete(listener);
  };
}

if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key === SEND_SHORTCUT_STORAGE_KEY) {
      const next = readStoredSendShortcut();
      if (next !== currentSendShortcut) {
        currentSendShortcut = next;
        for (const listener of sendShortcutListeners) {
          listener();
        }
      }
    }
  });
}

export function useSendShortcut(): SendShortcutMode {
  return useSyncExternalStore(subscribeSendShortcut, getSendShortcut, getSendShortcut);
}

export interface UserPreferences {
  accent: AccentPreset;
  fontPreset: FontPreset;
  fontSize: FontSizePreset;
  defaultProvider: string | null;
  defaultModel: string | null;
  desktopNotifications: boolean;
  notificationSound: boolean;
}

export const DEFAULT_PREFERENCES: UserPreferences = {
  accent: "gold",
  fontPreset: "editorial",
  fontSize: "md",
  defaultProvider: null,
  defaultModel: null,
  desktopNotifications: true,
  notificationSound: true,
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
  const desktopNotifications =
    typeof record.desktopNotifications === "boolean"
      ? record.desktopNotifications
      : DEFAULT_PREFERENCES.desktopNotifications;
  const notificationSound =
    typeof record.notificationSound === "boolean"
      ? record.notificationSound
      : DEFAULT_PREFERENCES.notificationSound;
  return {
    accent,
    fontPreset,
    fontSize,
    defaultProvider,
    defaultModel,
    desktopNotifications,
    notificationSound,
  };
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

export function syncFaviconFromTokens(): void {
  if (typeof document === "undefined" || typeof window === "undefined") return;
  const styles = window.getComputedStyle(document.documentElement);
  const frameFill = styles.getPropertyValue("--brand-frame-fill").trim();
  const frameStroke = styles.getPropertyValue("--brand-frame-stroke").trim();
  const peakStroke = styles.getPropertyValue("--brand-peak-stroke").trim();
  const baseStroke = styles.getPropertyValue("--brand-base-stroke").trim();
  const coreFill = styles.getPropertyValue("--brand-core-fill").trim();
  if (!frameStroke || !peakStroke) return;

  const svg = [
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">',
    `<path d="M12 2L22 12L12 22L2 12Z" fill="${frameFill}" fill-opacity="0.86" stroke="${frameStroke}" stroke-width="1.65" stroke-linejoin="miter"/>`,
    `<path d="M7.5 14.25L12 7.75L16.5 14.25" stroke="${peakStroke}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>`,
    `<path d="M9 16.5H15" stroke="${baseStroke}" stroke-opacity="0.9" stroke-width="1.5" stroke-linecap="round"/>`,
    `<path d="M12 11.2L13.45 12.65L12 14.1L10.55 12.65Z" fill="${coreFill}"/>`,
    "</svg>",
  ].join("");

  let link = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
  if (!link) {
    link = document.createElement("link");
    link.rel = "icon";
    link.type = "image/svg+xml";
    document.head.appendChild(link);
  }
  link.href = `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

export function applyPreferencesToDocument(prefs: UserPreferences = currentPreferences): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.dataset.accent = prefs.accent;
  root.dataset.font = prefs.fontPreset;
  root.dataset.fontSize = prefs.fontSize;
  window.requestAnimationFrame(() => syncFaviconFromTokens());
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

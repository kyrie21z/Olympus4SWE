import type { ProjectIconColor, ProjectIconPresetName } from "../api/zeusClient";

export const MAX_PROJECT_ICON_BYTES = 512 * 1024;

export const PROJECT_ICON_PRESET_NAMES: readonly ProjectIconPresetName[] = [
  "folder-git",
  "terminal",
  "code",
  "cpu",
  "database",
  "globe",
  "layers",
  "rocket",
  "shield",
  "book-open",
  "flask",
  "sparkles",
  "wrench",
  "compass",
  "box",
  "activity",
  "file-text",
  "message-square",
] as const;

export const PROJECT_ICON_COLORS: readonly ProjectIconColor[] = [
  "slate",
  "amber",
  "sky",
  "emerald",
  "violet",
  "rose",
  "teal",
  "copper",
] as const;

export const PROJECT_ICON_COLOR_LABELS: Readonly<Record<ProjectIconColor, string>> = {
  slate: "石墨灰",
  amber: "琥珀金",
  sky: "晴空蓝",
  emerald: "翡翠绿",
  violet: "鸢尾紫",
  rose: "绛红",
  teal: "青碧",
  copper: "赤铜",
};

const ALLOWED_EXTENSIONS = new Set([".png", ".jpg", ".jpeg", ".webp", ".svg"]);

/**
 * Deterministically map a project slug to one of the 8 restrained icon palettes
 * using 32-bit FNV-1a so default project badges are visually distinct and stable.
 */
export function deterministicProjectIconColor(slug: string): ProjectIconColor {
  const input = (slug || "project").trim().toLowerCase();
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  const index = (hash >>> 0) % PROJECT_ICON_COLORS.length;
  return PROJECT_ICON_COLORS[index] ?? "slate";
}

/**
 * Extract a crisp single-glyph initial for default project icons (supports Latin & CJK).
 */
export function extractProjectInitial(name: string, slug: string): string {
  const source = name.trim() || slug.trim() || "P";
  const chars = Array.from(source);
  for (const ch of chars) {
    if (/[\p{L}\p{N}]/u.test(ch)) {
      return ch.toLocaleUpperCase();
    }
  }
  return (chars[0] ?? "P").toLocaleUpperCase();
}

export function projectIconToneVars(color: ProjectIconColor): {
  backgroundColor: string;
  color: string;
} {
  return {
    backgroundColor: `var(--proj-icon-${color}-bg)`,
    color: `var(--proj-icon-${color}-fg)`,
  };
}

export function projectIconSwatchVar(color: ProjectIconColor): string {
  return `var(--proj-icon-${color}-swatch)`;
}

export function validateProjectIconFile(file: {
  readonly name: string;
  readonly size: number;
}): "empty" | "too_large" | "unsupported_type" | null {
  if (file.size <= 0) return "empty";
  if (file.size > MAX_PROJECT_ICON_BYTES) return "too_large";
  const lower = file.name.trim().toLowerCase();
  const dotIdx = lower.lastIndexOf(".");
  const ext = dotIdx >= 0 ? lower.slice(dotIdx) : "";
  if (!ALLOWED_EXTENSIONS.has(ext)) return "unsupported_type";
  return null;
}

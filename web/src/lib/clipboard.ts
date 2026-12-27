/**
 * Shared clipboard helper with legacy execCommand fallback for non-secure origins,
 * plus lightweight file-path detection for inline Markdown copy actions.
 */

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to legacy textarea copy when clipboard API is restricted.
    }
  }
  if (typeof document === "undefined") return false;
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  textarea.style.pointerEvents = "none";
  document.body.appendChild(textarea);
  textarea.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  } finally {
    document.body.removeChild(textarea);
  }
  return ok;
}

const KNOWN_PATH_EXT_RE =
  /\.(?:ts|tsx|js|jsx|mjs|cjs|py|pyi|json|jsonl|md|mdx|css|scss|html|htm|yaml|yml|toml|ini|cfg|env|sh|bash|zsh|sql|rs|go|java|kt|c|h|cc|cpp|hpp|rb|php|swift|vue|svelte|txt|log|lock|diff|patch)(?::\d+(?:-\d+)?|#L\d+(?:-L\d+)?)?$/i;

const KNOWN_ROOT_DIR_RE =
  /^(?:\/|\.\.?\/|~\/|(?:src|web|tests|docs|scripts|packages|apps|lib|config|migrations|examples|benchmarks)\/)/;

const URL_SCHEME_RE = /^[a-z][a-z0-9+.-]*:\/\//i;

export function looksLikeCopyableFilePath(raw: string): boolean {
  const trimmed = raw.trim();
  if (trimmed.length < 4 || trimmed.length > 220) return false;
  if (/\s/.test(trimmed)) return false;
  if (URL_SCHEME_RE.test(trimmed)) return false;
  if (!trimmed.includes("/")) return false;
  // Avoid matching regex literals like /foo/bar or pure slash commands like /recall
  if (trimmed.startsWith("/") && !trimmed.slice(1).includes("/")) return false;
  return KNOWN_PATH_EXT_RE.test(trimmed) || KNOWN_ROOT_DIR_RE.test(trimmed);
}

export const ALLOWED_ATTACHMENT_MIMES = new Set([
  "image/png",
  "image/jpeg",
  "image/gif",
  "image/webp",
]);

const ALLOWED_ATTACHMENT_EXT_RE = /\.(png|jpe?g|gif|webp)$/i;

export interface ClipboardItemLike {
  readonly kind: string;
  readonly type: string;
  getAsFile(): File | null;
}

export interface ClipboardDataLike {
  readonly items?: ArrayLike<ClipboardItemLike> | null;
  readonly files?: ArrayLike<File> | null;
}

export interface ExtractedClipboardImages {
  files: File[];
  hadUnsupportedImage: boolean;
  readFailed: boolean;
}

export function isSupportedImageFile(file: File): boolean {
  const mime = (file.type || "").toLowerCase();
  if (mime === "image/svg+xml" || /\.svg$/i.test(file.name || "")) {
    return false;
  }
  if (ALLOWED_ATTACHMENT_MIMES.has(mime)) {
    return true;
  }
  if (!mime && ALLOWED_ATTACHMENT_EXT_RE.test(file.name || "")) {
    return true;
  }
  return false;
}

export function extractClipboardImageFiles(
  data: ClipboardDataLike | null | undefined,
): ExtractedClipboardImages {
  if (!data) {
    return { files: [], hadUnsupportedImage: false, readFailed: false };
  }
  const seen = new Set<string>();
  const files: File[] = [];
  let hadUnsupportedImage = false;
  let readFailed = false;
  let hasFileItemInItems = false;

  const considerFile = (file: File | null, fallbackMime = "") => {
    if (!file) {
      if (fallbackMime.startsWith("image/")) {
        readFailed = true;
      }
      return;
    }
    const key = `${file.name}:${file.size}:${file.type}:${file.lastModified}`;
    if (seen.has(key)) return;
    seen.add(key);
    const mime = (file.type || fallbackMime || "").toLowerCase();
    if (isSupportedImageFile(file)) {
      files.push(file);
    } else if (mime.startsWith("image/") || /\.svg$/i.test(file.name || "")) {
      hadUnsupportedImage = true;
    }
  };

  if (data.items && data.items.length > 0) {
    for (let i = 0; i < data.items.length; i += 1) {
      const item = data.items[i];
      if (item.kind !== "file") continue;
      hasFileItemInItems = true;
      considerFile(item.getAsFile(), item.type);
    }
  }

  // Chromium/Electron populates both clipboardData.items and clipboardData.files for the
  // same screenshot, often with different lastModified timestamps or generated names.
  // Only fall back to data.files when data.items is absent or has no file entries.
  if (!hasFileItemInItems && data.files && data.files.length > 0) {
    for (let i = 0; i < data.files.length; i += 1) {
      considerFile(data.files[i]);
    }
  }

  return { files, hadUnsupportedImage, readFailed };
}

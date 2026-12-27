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

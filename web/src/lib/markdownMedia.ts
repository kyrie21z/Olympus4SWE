const HTTP_URL_RE = /^https?:\/\/[^\s\\]/i;
const MAILTO_URL_RE = /^mailto:[^\s]+$/i;
const LEADING_UNSAFE_SLASH_RE = /^(?:\\|\/[\\/])/;
const SCHEME_PREFIX_RE = /^[^/?#]*:/;

/**
 * Strip ASCII control characters before checking URL scheme/prefix so obfuscated
 * schemes (`java\tscript:`, `https:\t//`) and backslash-relative URLs (`/\evil.com`)
 * cannot bypass the allowlist or external-link isolation.
 */
export function safeUrlTransform(url: string): string {
  const cleaned = url.replace(/[\u0000-\u001f\u007f]+/g, "").trim();
  if (!cleaned) return "";
  if (HTTP_URL_RE.test(cleaned) || MAILTO_URL_RE.test(cleaned)) {
    return cleaned;
  }
  if (LEADING_UNSAFE_SLASH_RE.test(cleaned) || SCHEME_PREFIX_RE.test(cleaned)) {
    return "";
  }
  return cleaned;
}

export function isExternalHref(href: string): boolean {
  return HTTP_URL_RE.test(href);
}

/**
 * Allow safe https/http URLs and same-origin relative paths (including
 * `/api/projects/{slug}/verification-artifacts/...`), rejecting mailto,
 * protocol-relative (`//evil.com`), backslash-relative (`/\evil.com`), and
 * dangerous schemes (`javascript:`, `data:`, `vbscript:`).
 */
export function safeImageSrc(src: string | undefined): string {
  if (typeof src !== "string") return "";
  const safe = safeUrlTransform(src);
  if (!safe || MAILTO_URL_RE.test(safe)) return "";
  return safe;
}

export interface HastLikeNode {
  type?: string;
  tagName?: string;
  value?: string;
  children?: HastLikeNode[];
}

/**
 * Return the count of `<img>` elements when a Markdown paragraph contains ONLY
 * images, whitespace, and line breaks; otherwise return 0.
 */
export function countMediaOnlyParagraphImages(node: HastLikeNode | undefined): number {
  const rawChildren = node?.children;
  if (!Array.isArray(rawChildren) || rawChildren.length === 0) return 0;
  let imageCount = 0;
  for (const child of rawChildren) {
    if (child.type === "text") {
      if ((child.value ?? "").trim() !== "") return 0;
      continue;
    }
    if (child.type === "element" && child.tagName === "br") {
      continue;
    }
    if (child.type === "element" && child.tagName === "img") {
      imageCount += 1;
      continue;
    }
    return 0;
  }
  return imageCount;
}

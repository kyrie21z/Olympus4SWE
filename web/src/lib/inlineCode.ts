/*
 * Pure lexer splitting inline Markdown backtick spans (`code`) into safe tokens.
 * Consumed by React components without dangerouslySetInnerHTML.
 */

export type InlineCodeToken =
  | { readonly kind: "text"; readonly value: string }
  | { readonly kind: "code"; readonly value: string };

const INLINE_BACKTICK_RE = /`([^`\n]+)`/g;

export function tokenizeInlineCode(input: string): InlineCodeToken[] {
  if (!input) return [];
  const tokens: InlineCodeToken[] = [];
  let cursor = 0;

  INLINE_BACKTICK_RE.lastIndex = 0;
  let match: RegExpExecArray | null = INLINE_BACKTICK_RE.exec(input);
  while (match !== null) {
    const start = match.index;
    const rawCode = match[1];
    if (start > cursor) {
      tokens.push({ kind: "text", value: input.slice(cursor, start) });
    }
    if (rawCode.trim().length > 0) {
      tokens.push({ kind: "code", value: rawCode });
    } else {
      tokens.push({ kind: "text", value: match[0] });
    }
    cursor = start + match[0].length;
    match = INLINE_BACKTICK_RE.exec(input);
  }

  if (cursor < input.length) {
    tokens.push({ kind: "text", value: input.slice(cursor) });
  }
  return tokens;
}

export type InlineMarkdownToken =
  | { readonly kind: "text"; readonly value: string }
  | { readonly kind: "code"; readonly value: string }
  | { readonly kind: "strong"; readonly value: string };

const INLINE_MARKDOWN_RE = /(`([^`\n]+)`|\*\*((?:[^*\n]|\*(?!\*))+?)\*\*)/g;

/**
 * Pure lexer splitting inline Markdown backtick spans (`code`) and bold spans
 * (`**strong**`) into safe phrasing tokens without dangerouslySetInnerHTML.
 * Backtick spans take precedence so `**literal**` inside code stays code.
 */
export function tokenizeInlineMarkdown(input: string): InlineMarkdownToken[] {
  if (!input) return [];
  const tokens: InlineMarkdownToken[] = [];
  let cursor = 0;

  INLINE_MARKDOWN_RE.lastIndex = 0;
  let match: RegExpExecArray | null = INLINE_MARKDOWN_RE.exec(input);
  while (match !== null) {
    const start = match.index;
    const rawCode = match[2];
    const rawStrong = match[3];
    if (start > cursor) {
      tokens.push({ kind: "text", value: input.slice(cursor, start) });
    }
    if (rawCode !== undefined) {
      if (rawCode.trim().length > 0) {
        tokens.push({ kind: "code", value: rawCode });
      } else {
        tokens.push({ kind: "text", value: match[0] });
      }
    } else if (rawStrong !== undefined) {
      if (rawStrong.trim().length > 0) {
        tokens.push({ kind: "strong", value: rawStrong });
      } else {
        tokens.push({ kind: "text", value: match[0] });
      }
    }
    cursor = start + match[0].length;
    match = INLINE_MARKDOWN_RE.exec(input);
  }

  if (cursor < input.length) {
    tokens.push({ kind: "text", value: input.slice(cursor) });
  }
  return tokens;
}

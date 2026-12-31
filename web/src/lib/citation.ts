export interface MessageCitation {
  id: string;
  messageId: string;
  excerpt: string;
  role: "user" | "assistant";
  label: string;
}

export interface ParsedMessageCitation {
  messageId: string;
  excerpt: string;
  label: string;
}

export interface SideChatTurnLike {
  role: "user" | "assistant";
  content: string;
}

const MAX_EXCERPT_LENGTH = 600;
const MAX_LABEL_LENGTH = 48;

function normalizeWhitespace(raw: string): string {
  return raw.replace(/\r\n/g, "\n").replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
}

function toSingleLine(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

export function buildCitationLabel(excerpt: string): string {
  const single = toSingleLine(excerpt);
  if (single.length <= MAX_LABEL_LENGTH) {
    return single;
  }
  return `${single.slice(0, MAX_LABEL_LENGTH - 1).trimEnd()}…`;
}

let citationSeq = 0;

export function createMessageCitation(
  messageId: string,
  rawText: string,
  role: "user" | "assistant" = "assistant",
): MessageCitation {
  const cleaned = normalizeWhitespace(rawText);
  const excerpt =
    cleaned.length > MAX_EXCERPT_LENGTH
      ? `${cleaned.slice(0, MAX_EXCERPT_LENGTH - 1).trimEnd()}…`
      : cleaned;
  citationSeq += 1;
  return {
    id: `cite-${messageId}-${citationSeq}`,
    messageId: messageId.trim(),
    excerpt,
    role,
    label: buildCitationLabel(excerpt),
  };
}

export function formatCitedMessage(
  citations: readonly Pick<MessageCitation, "messageId" | "excerpt">[],
  body: string,
): string {
  const trimmedBody = body.trim();
  if (citations.length === 0) {
    return trimmedBody;
  }
  const quoteLines = citations
    .map((cite) => {
      const safeId = cite.messageId.replace(/[\]\r\n]/g, "").trim();
      const singleLineExcerpt = toSingleLine(cite.excerpt);
      if (!safeId || !singleLineExcerpt) return null;
      return `> [cite:${safeId}] ${singleLineExcerpt}`;
    })
    .filter((line): line is string => line !== null);

  if (quoteLines.length === 0) {
    return trimmedBody;
  }
  if (!trimmedBody) {
    return quoteLines.join("\n");
  }
  return `${quoteLines.join("\n")}\n\n${trimmedBody}`;
}

const CITE_LINE_RE = /^>\s*\[cite:([^\]]+)\]\s*(.+)$/;

export function parseMessageCitations(content: string): {
  citations: ParsedMessageCitation[];
  body: string;
} {
  if (!content || !content.startsWith(">")) {
    return { citations: [], body: content };
  }

  const lines = content.replace(/\r\n/g, "\n").split("\n");
  const citations: ParsedMessageCitation[] = [];
  let cursor = 0;

  while (cursor < lines.length) {
    const match = CITE_LINE_RE.exec(lines[cursor]);
    if (!match) break;
    const messageId = match[1].trim();
    const excerpt = match[2].trim();
    if (!messageId || !excerpt) break;
    citations.push({
      messageId,
      excerpt,
      label: buildCitationLabel(excerpt),
    });
    cursor += 1;
  }

  if (citations.length === 0) {
    return { citations: [], body: content };
  }

  while (cursor < lines.length && lines[cursor].trim() === "") {
    cursor += 1;
  }

  return {
    citations,
    body: lines.slice(cursor).join("\n"),
  };
}

export function buildSideChatPromoteText(
  messages: readonly SideChatTurnLike[],
  quotedExcerpt?: string | null,
): string {
  const parts: string[] = [];
  const trimmedQuote = quotedExcerpt ? toSingleLine(quotedExcerpt) : "";
  if (trimmedQuote) {
    const shortQuote =
      trimmedQuote.length > 220 ? `${trimmedQuote.slice(0, 219).trimEnd()}…` : trimmedQuote;
    parts.push(`> ${shortQuote}`);
  }

  const recent = messages
    .filter((m) => m.content.trim().length > 0)
    .slice(-4);

  if (recent.length > 0) {
    const summaryLines = recent.map((turn) => {
      const prefix = turn.role === "user" ? "追问" : "结论";
      const flat = toSingleLine(turn.content);
      const clipped = flat.length > 240 ? `${flat.slice(0, 239).trimEnd()}…` : flat;
      return `- ${prefix}：${clipped}`;
    });
    parts.push(`基于刚才 Side Chat 的讨论，请在主流程中推进执行：\n${summaryLines.join("\n")}`);
  }

  return parts.join("\n\n").trim();
}

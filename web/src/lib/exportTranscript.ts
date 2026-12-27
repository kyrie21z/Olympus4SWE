/**
 * Client-side chapter transcript Markdown export helpers.
 * Pure formatting functions are framework-free so they can be verified directly in Node tests.
 */

export interface ExportableMessage {
  role: string;
  content: string;
  created_at?: string;
  project_slug?: string | null;
  tool_calls?: Record<string, unknown>[];
}

export interface ExportableChapter {
  thread_id: string;
  title: string;
  created_at?: string;
  updated_at?: string;
  messages: ExportableMessage[];
}

export interface ExportMarkdownOptions {
  includeToolCalls?: boolean;
  exportedAt?: string;
}

export interface DownloadMarkdownOptions extends ExportMarkdownOptions {
  revokeDelayMs?: number;
}

const UNSAFE_FILENAME_CHARS_RE = /[<>:"/\\|?*\u0000-\u001f]+/g;
const MAX_FILENAME_STEM_LENGTH = 64;

export function escapeMarkdownHeading(raw: string): string {
  return raw
    .replace(/[\r\n]+/g, " ")
    .replace(/^#+\s*/, "")
    .replace(/\s+/g, " ")
    .trim();
}

export function wrapFencedCodeBlock(content: string, language = ""): string {
  const matches = content.match(/`+/g);
  let longestRun = 0;
  if (matches) {
    for (const run of matches) {
      if (run.length > longestRun) longestRun = run.length;
    }
  }
  const fence = "`".repeat(Math.max(3, longestRun + 1));
  const safeLang = language.replace(/[^a-zA-Z0-9_-]/g, "");
  return `${fence}${safeLang}\n${content}\n${fence}`;
}

export function sanitizeExportFilename(title: string, threadId?: string): string {
  const stripped = title
    .replace(/\.md$/i, "")
    .replace(UNSAFE_FILENAME_CHARS_RE, "-")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^[.-]+|[.-]+$/g, "");

  const fallbackId = (threadId ?? "")
    .replace(/[^a-zA-Z0-9_-]+/g, "")
    .slice(0, 12);
  const base = stripped || (fallbackId ? `zeus-${fallbackId}` : "zeus-chapter");
  const clipped = Array.from(base).slice(0, MAX_FILENAME_STEM_LENGTH).join("").replace(/[.-]+$/, "");
  const finalStem = clipped || "zeus-chapter";
  return `${finalStem}.md`;
}

function safeSerializeJson(value: unknown): string {
  const seen = new WeakSet<object>();
  try {
    const text = JSON.stringify(
      value,
      (_key, current: unknown) => {
        if (typeof current === "bigint") return current.toString();
        if (current !== null && typeof current === "object") {
          if (seen.has(current)) return "[Circular]";
          seen.add(current);
        }
        return current;
      },
      2,
    );
    return text ?? String(value);
  } catch {
    return String(value);
  }
}

function formatRoleHeading(role: string): string {
  const normalized = role.trim().toLowerCase();
  if (normalized === "user") return "User";
  if (normalized === "assistant") return "Zeus";
  if (normalized === "system") return "System";
  return escapeMarkdownHeading(role) || "Message";
}

function formatTimestamp(iso?: string): string {
  if (!iso) return "";
  const trimmed = iso.trim();
  if (!trimmed) return "";
  return trimmed.replace("T", " ").replace(/\.\d+Z$/, "Z");
}

function formatToolCallMarkdownEntry(call: Record<string, unknown>): string {
  const rawName = call.tool ?? call.name ?? call.tool_name;
  const name = typeof rawName === "string" && rawName.trim() ? rawName.trim() : "tool";
  const statusTag =
    call.ok === true
      ? "ok"
      : call.ok === false
        ? "error"
        : typeof call.status === "string" && call.status.trim()
          ? call.status.trim()
          : "";
  const rawSummary = call.summary ?? call.result ?? call.output ?? call.error;
  const summaryText =
    typeof rawSummary === "string"
      ? rawSummary.replace(/\s+/g, " ").trim()
      : rawSummary !== undefined && rawSummary !== null
        ? safeSerializeJson(rawSummary).replace(/\s+/g, " ").trim()
        : "";

  const headerParts = [`- \`${name.replace(/`/g, "\\`")}\``];
  if (statusTag) headerParts.push(`[${statusTag}]`);
  if (summaryText) {
    const clipped = summaryText.length > 180 ? `${summaryText.slice(0, 179)}…` : summaryText;
    headerParts.push(`— ${clipped}`);
  }

  const rawArgs = call.arguments ?? call.args ?? call.input;
  const hasNonEmptyArgs =
    rawArgs !== undefined &&
    rawArgs !== null &&
    !(
      typeof rawArgs === "object" &&
      !Array.isArray(rawArgs) &&
      Object.keys(rawArgs as Record<string, unknown>).length === 0
    );

  if (!hasNonEmptyArgs) {
    return headerParts.join(" ");
  }

  let argsJson: string;
  if (typeof rawArgs === "string") {
    try {
      argsJson = safeSerializeJson(JSON.parse(rawArgs));
    } catch {
      argsJson = rawArgs;
    }
  } else {
    argsJson = safeSerializeJson(rawArgs);
  }
  const fenced = wrapFencedCodeBlock(argsJson, "json")
    .split("\n")
    .map((line) => `  ${line}`)
    .join("\n");
  return `${headerParts.join(" ")}\n\n${fenced}`;
}

export function formatChapterMarkdown(
  chapter: ExportableChapter,
  options: ExportMarkdownOptions = {},
): string {
  const includeToolCalls = options.includeToolCalls ?? true;
  const heading = escapeMarkdownHeading(chapter.title) || "Zeus Chapter";
  const lines: string[] = [`# ${heading}`, ""];

  const metaLines: string[] = [];
  if (chapter.thread_id) {
    metaLines.push(`- Thread ID: \`${chapter.thread_id.replace(/`/g, "\\`")}\``);
  }
  const created = formatTimestamp(chapter.created_at);
  if (created) {
    metaLines.push(`- Created: ${created}`);
  }
  const exportedAt = formatTimestamp(options.exportedAt ?? new Date().toISOString());
  if (exportedAt) {
    metaLines.push(`- Exported: ${exportedAt}`);
  }
  metaLines.push(`- Messages: ${chapter.messages.length}`);

  lines.push(...metaLines, "", "---", "");

  if (chapter.messages.length === 0) {
    lines.push("_No messages in this chapter._", "");
    return lines.join("\n");
  }

  for (const msg of chapter.messages) {
    const roleLabel = formatRoleHeading(msg.role);
    const metaParts: string[] = [];
    const ts = formatTimestamp(msg.created_at);
    if (ts) metaParts.push(ts);
    if (msg.project_slug && msg.project_slug.trim()) {
      metaParts.push(`@${msg.project_slug.trim()}`);
    }
    const suffix = metaParts.length > 0 ? ` · ${metaParts.join(" · ")}` : "";
    lines.push(`## ${roleLabel}${suffix}`, "");

    const body = msg.content.trim();
    lines.push(body || "_(empty)_", "");

    if (includeToolCalls && msg.tool_calls && msg.tool_calls.length > 0) {
      lines.push(`### Tool Calls (${msg.tool_calls.length})`, "");
      for (const call of msg.tool_calls) {
        lines.push(formatToolCallMarkdownEntry(call));
      }
      lines.push("");
    }
  }

  return `${lines.join("\n").trimEnd()}\n`;
}

export function downloadChapterMarkdown(
  chapter: ExportableChapter,
  options: DownloadMarkdownOptions = {},
): { filename: string; markdown: string } {
  const markdown = formatChapterMarkdown(chapter, options);
  const filename = sanitizeExportFilename(chapter.title, chapter.thread_id);

  if (typeof document === "undefined" || typeof URL === "undefined") {
    return { filename, markdown };
  }

  const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" });
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = filename;
  anchor.style.display = "none";

  document.body.appendChild(anchor);
  try {
    anchor.click();
  } finally {
    document.body.removeChild(anchor);
    const revokeDelayMs = options.revokeDelayMs ?? 1000;
    if (revokeDelayMs <= 0) {
      URL.revokeObjectURL(objectUrl);
    } else {
      globalThis.setTimeout(() => {
        URL.revokeObjectURL(objectUrl);
      }, revokeDelayMs);
    }
  }

  return { filename, markdown };
}

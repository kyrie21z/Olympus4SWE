/**
 * Pure formatting and truncation helpers for Zeus tool call traces.
 * Kept framework-free so both React UI components and Node unit tests share one source of truth.
 */

export type ToolCallStatus = "ok" | "error" | "neutral";

export interface FormattedToolBlock {
  text: string;
  truncated: boolean;
  totalChars: number;
}

export interface FormattedToolCall {
  name: string;
  status: ToolCallStatus;
  highlightArg: string | null;
  summaryLine: string;
  durationMs: number | null;
  args: FormattedToolBlock | null;
  result: FormattedToolBlock | null;
  copyPayload: string;
}

export interface FormatToolCallOptions {
  maxDisplayChars?: number;
  maxSummaryChars?: number;
}

export const DEFAULT_TOOL_DISPLAY_LIMIT = 8_000;
export const DEFAULT_TOOL_SUMMARY_LIMIT = 120;

const HIGHLIGHT_ARG_KEYS = [
  "project_slug",
  "project",
  "query",
  "slug",
  "title",
  "path",
  "file_path",
  "command",
  "run_id",
  "thread_id",
] as const;

export function extractToolName(call: Record<string, unknown>): string {
  for (const key of ["tool", "name", "tool_name"]) {
    const val = call[key];
    if (typeof val === "string" && val.trim()) {
      return val.trim();
    }
  }
  return "tool";
}

export function extractToolStatus(call: Record<string, unknown>): ToolCallStatus {
  if (typeof call.ok === "boolean") {
    return call.ok ? "ok" : "error";
  }
  if (typeof call.status === "string") {
    const normalized = call.status.trim().toLowerCase();
    if (normalized === "ok" || normalized === "success" || normalized === "completed") {
      return "ok";
    }
    if (
      normalized === "error" ||
      normalized === "failed" ||
      normalized === "denied" ||
      normalized === "timeout"
    ) {
      return "error";
    }
  }
  if (call.error !== undefined && call.error !== null && call.error !== "") {
    return "error";
  }
  return "neutral";
}

function tryParseJsonString(value: string): unknown {
  const trimmed = value.trim();
  if (
    (trimmed.startsWith("{") && trimmed.endsWith("}")) ||
    (trimmed.startsWith("[") && trimmed.endsWith("]"))
  ) {
    try {
      return JSON.parse(trimmed);
    } catch {
      return value;
    }
  }
  return value;
}

export function safeJsonStringify(value: unknown, space = 2): string {
  const seen = new WeakSet<object>();
  try {
    const encoded = JSON.stringify(
      value,
      (_key, current: unknown) => {
        if (typeof current === "bigint") {
          return current.toString();
        }
        if (current !== null && typeof current === "object") {
          if (seen.has(current)) {
            return "[Circular]";
          }
          seen.add(current);
        }
        return current;
      },
      space,
    );
    return encoded ?? String(value);
  } catch {
    return String(value);
  }
}

export function truncateDisplayText(
  raw: string,
  maxChars: number = DEFAULT_TOOL_DISPLAY_LIMIT,
): FormattedToolBlock {
  const limit = Math.max(1, Math.floor(maxChars));
  if (raw.length <= limit) {
    return { text: raw, truncated: false, totalChars: raw.length };
  }
  return {
    text: `${raw.slice(0, limit)}\n… (+${raw.length - limit} chars truncated)`,
    truncated: true,
    totalChars: raw.length,
  };
}

function normalizeSingleLine(raw: string, maxChars: number): string {
  const compact = raw.replace(/\s+/g, " ").trim();
  if (!compact) return "";
  if (compact.length <= maxChars) return compact;
  return `${compact.slice(0, Math.max(1, maxChars - 1))}…`;
}

function resolveRawArgs(call: Record<string, unknown>): unknown {
  if (call.arguments !== undefined && call.arguments !== null) return call.arguments;
  if (call.args !== undefined && call.args !== null) return call.args;
  if (call.input !== undefined && call.input !== null) return call.input;
  return undefined;
}

function extractHighlightArg(parsedArgs: unknown): string | null {
  if (!parsedArgs || typeof parsedArgs !== "object" || Array.isArray(parsedArgs)) {
    return null;
  }
  const record = parsedArgs as Record<string, unknown>;
  for (const key of HIGHLIGHT_ARG_KEYS) {
    const val = record[key];
    if (typeof val === "string" && val.trim()) {
      return normalizeSingleLine(val, 64);
    }
  }
  return null;
}

function extractResultText(call: Record<string, unknown>): string | null {
  const sections: string[] = [];

  const appendValue = (label: string | null, raw: unknown) => {
    if (raw === undefined || raw === null) return;
    const text =
      typeof raw === "string" ? raw.trim() : safeJsonStringify(raw, 2).trim();
    if (!text) return;
    if (sections.some((existing) => existing === text || existing.endsWith(text))) {
      return;
    }
    sections.push(label ? `${label}: ${text}` : text);
  };

  const hasSummary = typeof call.summary === "string" && call.summary.trim().length > 0;
  const rawOutput = call.result ?? call.output;
  const rawError = call.error;

  if (hasSummary) {
    appendValue(null, call.summary);
  }
  if (rawOutput !== undefined && rawOutput !== null) {
    appendValue(hasSummary ? "output" : null, rawOutput);
  }
  if (rawError !== undefined && rawError !== null && rawError !== "") {
    appendValue(sections.length > 0 ? "error" : null, rawError);
  }

  return sections.length > 0 ? sections.join("\n\n") : null;
}

export function summarizeToolCall(call: Record<string, unknown>): string {
  const name = extractToolName(call);
  const rawArgs = resolveRawArgs(call);
  const parsedArgs =
    typeof rawArgs === "string" ? tryParseJsonString(rawArgs) : rawArgs;
  const highlight = extractHighlightArg(parsedArgs);
  if (highlight) {
    return `${name}(${highlight})`;
  }
  return name;
}

export function formatToolCall(
  call: Record<string, unknown>,
  options: FormatToolCallOptions = {},
): FormattedToolCall {
  const maxDisplayChars = options.maxDisplayChars ?? DEFAULT_TOOL_DISPLAY_LIMIT;
  const maxSummaryChars = options.maxSummaryChars ?? DEFAULT_TOOL_SUMMARY_LIMIT;

  const name = extractToolName(call);
  const status = extractToolStatus(call);

  const rawArgs = resolveRawArgs(call);
  const parsedArgs =
    typeof rawArgs === "string" ? tryParseJsonString(rawArgs) : rawArgs;
  const highlightArg = extractHighlightArg(parsedArgs);

  let args: FormattedToolBlock | null = null;
  if (parsedArgs !== undefined) {
    const formattedArgs =
      typeof parsedArgs === "string"
        ? parsedArgs
        : safeJsonStringify(parsedArgs, 2);
    args = truncateDisplayText(formattedArgs, maxDisplayChars);
  }

  const rawResultText = extractResultText(call);
  const result =
    rawResultText !== null
      ? truncateDisplayText(rawResultText, maxDisplayChars)
      : null;

  const durationMs =
    typeof call.duration_ms === "number" &&
    Number.isFinite(call.duration_ms) &&
    call.duration_ms >= 0
      ? Math.round(call.duration_ms)
      : null;

  const summaryParts: string[] = [];
  if (highlightArg) {
    summaryParts.push(highlightArg);
  }
  if (rawResultText) {
    const compactResult = normalizeSingleLine(rawResultText, maxSummaryChars);
    if (compactResult && compactResult !== highlightArg) {
      summaryParts.push(compactResult);
    }
  }
  const summaryLine = normalizeSingleLine(summaryParts.join(" · "), maxSummaryChars);

  const payloadObject: Record<string, unknown> = { tool: name };
  if (typeof call.ok === "boolean") {
    payloadObject.ok = call.ok;
  } else if (status !== "neutral") {
    payloadObject.status = status;
  }
  if (durationMs !== null) {
    payloadObject.duration_ms = durationMs;
  }
  if (parsedArgs !== undefined) {
    payloadObject.arguments = parsedArgs;
  }
  if (typeof call.summary === "string" && call.summary.trim()) {
    payloadObject.summary = call.summary.trim();
  }
  if (call.result !== undefined && call.result !== null) {
    payloadObject.result = call.result;
  } else if (call.output !== undefined && call.output !== null) {
    payloadObject.output = call.output;
  }
  if (call.error !== undefined && call.error !== null && call.error !== "") {
    payloadObject.error = call.error;
  }

  const copyPayload = safeJsonStringify(payloadObject, 2);

  return {
    name,
    status,
    highlightArg,
    summaryLine,
    durationMs,
    args,
    result,
    copyPayload,
  };
}

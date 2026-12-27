/*
 * Pure display helper separating human-readable escalation headlines from raw error dumps.
 * Also defensively folds legacy escalation records created before raw_error separation.
 */

const TASK_BLOCKED_PREFIX_RE = /^\s*Task execution blocked:\s*/i;
const TASK_BLOCKED_ID_RE = /Task execution blocked:\s*([A-Za-z0-9._-]+)\s*:/i;
const COMMAND_CHECK_FAILED_RE =
  /Command check\s+([A-Za-z0-9._-]+)(?:\s*\([^)]*\))?\s+failed with code\s+(-?\d+)/i;
const FAILING_TESTS_RE = /(\d+)\s*(?:[✖×x]\s*)?(?:failing tests?|tests?\s+failed)/i;
const PY_TRACEBACK_RE = /Traceback \(most recent call last\):/i;
const STACK_FRAME_RE = /(?:^|\s)at\s+[A-Za-z0-9_$.<>]+\s*\([^)]*:\d+/m;
const NODE_INTERNAL_RE = /node:internal\/|processTicksAndRejections/i;
const ABS_PATH_RE = /(?:\/(?:home|Users|var|tmp|opt|etc|usr)\/[^\s:)]+|[A-Za-z]:\\[^\s:)]+)/g;

const RAW_ERROR_TOKENS = [
  "AssertionError",
  "TypeError:",
  "ReferenceError:",
  "SyntaxError:",
  "RuntimeError:",
  "ValueError:",
  "✖ failing tests",
  "failing tests:",
] as const;

export interface EscalationDisplayParts {
  headline: string;
  rawError: string;
  isLegacyFolded: boolean;
}

export function looksLikeRawErrorDump(text: string): boolean {
  const stripped = (text || "").trim();
  if (!stripped) return false;
  if (TASK_BLOCKED_PREFIX_RE.test(stripped)) return true;
  if (PY_TRACEBACK_RE.test(stripped)) return true;
  if (COMMAND_CHECK_FAILED_RE.test(stripped)) return true;
  if (STACK_FRAME_RE.test(stripped)) return true;
  if (NODE_INTERNAL_RE.test(stripped)) return true;
  if (RAW_ERROR_TOKENS.some((tok) => stripped.includes(tok))) return true;
  const lower = stripped.toLowerCase();
  ABS_PATH_RE.lastIndex = 0;
  if (
    ABS_PATH_RE.test(stripped) &&
    (stripped.length > 160 ||
      stripped.includes("\n") ||
      lower.includes("error") ||
      lower.includes("failed") ||
      lower.includes("exit code"))
  ) {
    return true;
  }
  const lineCount = stripped.split("\n").length;
  return (
    lineCount >= 5 &&
    (lower.includes("error") || lower.includes("failed") || lower.includes("exit code"))
  );
}

function cleanSnippet(text: string, maxLen = 88): string {
  const cleaned = text
    .replace(NODE_INTERNAL_RE, "")
    .replace(STACK_FRAME_RE, "")
    .replace(ABS_PATH_RE, "<path>")
    .replace(/\s+/g, " ")
    .replace(/^[\s:;-]+|[\s:;-]+$/g, "");
  if (cleaned.length <= maxLen) return cleaned;
  return `${cleaned.slice(0, maxLen - 1).trimEnd()}…`;
}

export function summarizeLegacyRawError(raw: string): string {
  const trimmed = (raw || "").trim();
  const taskMatch = TASK_BLOCKED_ID_RE.exec(trimmed);
  const checkMatch = COMMAND_CHECK_FAILED_RE.exec(trimmed);
  const failCountMatch = FAILING_TESTS_RE.exec(trimmed);

  const taskId = taskMatch?.[1];
  const checkName = checkMatch?.[1];
  const exitCode = checkMatch?.[2];
  const failingCount = failCountMatch?.[1];
  const failSuffix = failingCount ? `，共 ${failingCount} 项测试失败` : "";

  if (taskId && checkName) {
    return `任务 ${taskId} 的检查 ${checkName} 未通过（退出码 ${exitCode}${failSuffix}）。请决定下一步处理方式。`;
  }
  if (checkName) {
    return `检查 ${checkName} 未通过（退出码 ${exitCode}${failSuffix}）。请决定下一步处理方式。`;
  }
  if (taskId) {
    return `任务 ${taskId} 执行受阻，原始报错已折叠保存。请决定下一步处理方式。`;
  }

  const lines = trimmed
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line && !PY_TRACEBACK_RE.test(line) && !STACK_FRAME_RE.test(line));
  const firstClean = lines.map((line) => cleanSnippet(line)).find((line) => line && !looksLikeRawErrorDump(line));
  if (firstClean) {
    return `执行受阻（${firstClean}）。请决定下一步处理方式。`;
  }
  return "任务执行受阻，原始报错已折叠保存。请决定下一步处理方式。";
}

export function resolveEscalationDisplay(
  questionSummary: string,
  rawError?: string | null,
): EscalationDisplayParts {
  const trimmedSummary = (questionSummary || "").trim();
  const trimmedRaw = (rawError || "").trim();

  if (trimmedRaw) {
    if (looksLikeRawErrorDump(trimmedSummary)) {
      return {
        headline: summarizeLegacyRawError(trimmedSummary),
        rawError: trimmedRaw,
        isLegacyFolded: true,
      };
    }
    return {
      headline: trimmedSummary,
      rawError: trimmedRaw,
      isLegacyFolded: false,
    };
  }

  if (looksLikeRawErrorDump(trimmedSummary)) {
    return {
      headline: summarizeLegacyRawError(trimmedSummary),
      rawError: trimmedSummary,
      isLegacyFolded: true,
    };
  }

  return {
    headline: trimmedSummary,
    rawError: "",
    isLegacyFolded: false,
  };
}

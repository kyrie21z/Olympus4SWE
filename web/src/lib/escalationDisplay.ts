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
  "KeyError:",
  "AttributeError:",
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

const PLACEHOLDER_FAILURE_COSTS = new Set([
  "not explicitly analyzed; confirm downside before approving.",
  "downside not yet analyzed; confirm risk before selecting.",
]);

export function isPlaceholderFailureCost(text?: string | null): boolean {
  const cleaned = (text || "").trim().toLowerCase();
  if (!cleaned) return true;
  return PLACEHOLDER_FAILURE_COSTS.has(cleaned);
}

export function getDistinctOptionSummary(label: string, summary?: string | null): string {
  const cleanLabel = (label || "").replace(/\s+/g, " ").trim();
  const cleanSummary = (summary || "").replace(/\s+/g, " ").trim();
  if (!cleanSummary || cleanSummary === cleanLabel) return "";
  const trimPunct = (s: string) => s.replace(/[。.;；:]+$/g, "");
  if (trimPunct(cleanSummary) === trimPunct(cleanLabel)) return "";
  return cleanSummary;
}

const ESCALATION_DUMP_HEADER_RE = /\[Escalation\s+esc-[a-z0-9]+\]/i;
const ESCALATION_DUMP_BLOCK_RE =
  /\[Escalation\s+esc-[a-z0-9]+\][\s\S]*?(?=\n{2,}(?!\s*[-•]|\s*(?:Question|Target|Observed evidence|Known limitations|Residual risk|Symmetric options|Options):)|$)/gi;

function parseDumpBlockToConciseNotice(block: string): string {
  const questionMatch = /Question:\s*([\s\S]*?)(?=\n(?:Target:|Observed evidence:|Known limitations:|Residual risk:|Symmetric options|Options:)|$)/i.exec(
    block,
  );
  const rawQuestion = (questionMatch?.[1] || "").replace(/\s+/g, " ").trim();
  const headline = rawQuestion
    ? resolveEscalationDisplay(rawQuestion, "").headline
    : "当前有待确认事项，请查看并选择处理方案。";

  const optionLines: string[] = [];
  const optRe = /^\s*-\s*\[([^\]]+)\]\s*(.+)$/gm;
  let match: RegExpExecArray | null = null;
  while ((match = optRe.exec(block)) !== null) {
    const optId = match[1].trim();
    let body = match[2].trim();
    body = body.replace(
      /\s*\|\s*Failure\/downside cost:\s*(?:Not explicitly analyzed; confirm downside before approving\.|Downside not yet analyzed; confirm risk before selecting\.)/gi,
      "",
    );
    body = body.replace(/\s*\|\s*Failure\/downside cost:\s*/gi, "（代价：");
    if (body.includes("（代价：")) {
      body = `${body}）`;
    }
    const colonIdx = body.indexOf(": ");
    if (colonIdx > 0) {
      const left = body.slice(0, colonIdx).trim();
      const right = body.slice(colonIdx + 2).trim();
      const leftClean = left.replace(/\s*\[(do-nothing baseline|recommended)\]/gi, "").trim();
      if (right.startsWith(leftClean)) {
        const tail = right.slice(leftClean.length).trim();
        body = tail ? `${left} ${tail}` : left;
      }
    }
    body = body
      .replace(/\[do-nothing baseline\]/gi, "（暂缓基线）")
      .replace(/\[recommended\]/gi, "（建议）")
      .replace(/\s+/g, " ")
      .trim();
    if (optId.toLowerCase() === "defer" && /Keep paused/i.test(body)) {
      optionLines.push("- 暂缓并保持现状（暂缓基线）");
    } else if (body) {
      optionLines.push(`- ${body}`);
    }
  }

  const lines = [`需要你拍板：${headline}`];
  if (optionLines.length > 0) {
    lines.push(...optionLines.slice(0, 4));
  }
  return lines.join("\n");
}

export function cleanEscalationDumpFromMessage(
  content: string,
  hasStructuredCard: boolean,
): string {
  const trimmed = (content || "").trim();
  if (!trimmed || !ESCALATION_DUMP_HEADER_RE.test(trimmed)) {
    return content;
  }

  const matches = trimmed.match(ESCALATION_DUMP_BLOCK_RE) || [];
  if (matches.length === 0) return content;

  const stripped = trimmed
    .replace(ESCALATION_DUMP_BLOCK_RE, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim();

  if (hasStructuredCard) {
    if (stripped) return stripped;
    return "已整理待裁决问题与可选方案，请直接在下方裁决卡片中查看并选择。";
  }

  const notices = matches.map((block) => parseDumpBlockToConciseNotice(block));
  return stripped ? `${stripped}\n\n${notices.join("\n\n")}` : notices.join("\n\n");
}

export function mergeEscalationDiscussionDraft(
  prevDraft: string,
  escalationId: string,
  prefill: string,
): string {
  const cleanId = escalationId.trim();
  if (!prefill.trim()) return prevDraft;
  const normalizedPrefill = prefill.trimStart();
  if (cleanId && prevDraft.includes(cleanId)) return prevDraft;
  if (!prevDraft.trim()) return normalizedPrefill;
  return `${prevDraft.replace(/\s+$/, "")}\n${normalizedPrefill}`;
}

export interface FourAgentHeadlineInput {
  headline: string;
  goalSummary?: string | null;
  projectSlug?: string | null;
  decisionForkCount?: number;
}

export type HeadlineTranslateFn = (
  key: string,
  params?: Record<string, string | number>,
) => string;

const DEFAULT_HEADLINE_TRANSLATE: HeadlineTranslateFn = (key, params) => {
  if (!params) return key;
  return key.replace(/\{(\w+)\}/g, (_match, name: string) =>
    params[name] !== undefined ? String(params[name]) : `{${name}}`,
  );
};

/**
 * When a four-agent spec ruling headline verbatim-repeats `spec_preview.goal_summary`,
 * compress the top heading to a concise status summary so the goal is only read once
 * inside `FourAgentSpecPreviewCard`.
 */
export function resolveFourAgentHeadline(
  input: FourAgentHeadlineInput,
  t: HeadlineTranslateFn = DEFAULT_HEADLINE_TRANSLATE,
): string {
  const rawHeadline = (input.headline || "").trim();
  const cleanHeadline = rawHeadline.replace(/\s+/g, " ");
  const cleanGoal = (input.goalSummary || "").replace(/\s+/g, " ").trim();
  if (!cleanHeadline || !cleanGoal) return rawHeadline;

  let duplicatesGoal = cleanHeadline.includes(cleanGoal);
  if (!duplicatesGoal) {
    const colonIdx = Math.max(cleanHeadline.indexOf("："), cleanHeadline.indexOf(":"));
    if (colonIdx >= 0) {
      const tail = cleanHeadline
        .slice(colonIdx + 1)
        .replace(/[….。]+$/, "")
        .trim();
      if (tail.length >= 12 && cleanGoal.startsWith(tail)) {
        duplicatesGoal = true;
      }
    }
  }
  if (!duplicatesGoal && cleanGoal.length >= 24) {
    duplicatesGoal = cleanHeadline.includes(cleanGoal.slice(0, 24));
  }

  if (!duplicatesGoal) return rawHeadline;

  const slug = (input.projectSlug || "").trim();
  const forkCount = Math.max(0, input.decisionForkCount ?? 0);
  if (slug) {
    return forkCount > 0
      ? t("{project} 需求已对齐，待你拍板 {count} 项取舍", {
          project: slug,
          count: forkCount,
        })
      : t("{project} 需求已对齐，请审阅验货单并选择下一步", { project: slug });
  }
  return forkCount > 0
    ? t("需求已对齐，待你拍板 {count} 项取舍", { count: forkCount })
    : t("需求已对齐，请审阅验货单并选择下一步");
}

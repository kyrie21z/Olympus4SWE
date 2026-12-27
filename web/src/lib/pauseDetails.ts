import type { RunEvent, RunProjection } from "../api/types";

const PEM_BLOCK_RE =
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/g;

const UNCLOSED_PEM_RE = /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*$/g;

const URL_CREDS_RE = /(\b[a-z][a-z0-9+.-]*:\/\/)([^/\s:@]+):([^/\s@]+)@/gi;

const TOKEN_PREFIX_RE =
  /(?<![A-Za-z0-9_])(?:sk-ant-[A-Za-z0-9_-]{16,}|sk-proj-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{22,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[baprs]-[0-9A-Za-z-]{16,}|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})/g;

const AUTH_HEADER_RE =
  /(\bAuthorization\s*:\s*(?:Bearer|Basic|Token)\s+)([^\s'",;)}\]]+)/gi;

const BEARER_TOKEN_RE = /(\bBearer\s+)([A-Za-z0-9._~+/=-]{6,})/gi;

const KV_SECRET_RE =
  /((?:^|[\s,'"({;])(?:export\s+)?[A-Za-z0-9_.-]*(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|access[_-]?key|auth[_-]?key|client[_-]?secret|database[_-]?url|dsn|cookie)[A-Za-z0-9_.-]*)(\s*[:=]\s*)(['"]?)([^\s'",;)}\]]{4,})\3/gim;

const PLACEHOLDER_VALUES = new Set([
  "none",
  "null",
  "true",
  "false",
  "empty",
  "unset",
  "placeholder",
  "changeme",
  "your_api_key",
  "your-api-key",
  "example",
  "redacted",
]);

const PRIVATE_LABEL =
  /(?:sk-|gh[pousr]_|github_pat_|akia[0-9a-z]{16}|aiza[0-9a-z_-]{30,}|xox[baprs]-|eyj[a-z0-9_-]{10,}\.|private[ _-]?key|access[ _-]?key|auth[ _-]?key|client[ _-]?secret|database[ _-]?url|api[ _-]?key|authorization|bearer|password|passwd|secret|dsn[ :=_-]|cookie[ :=_-]|token[ :=_-])/i;

function safePublicId(id: unknown): id is string {
  return typeof id === "string" && /^[\p{L}\p{N}_.-]{1,96}$/u.test(id) && !PRIVATE_LABEL.test(id);
}

/** Mirror backend host_exec_policy.redact_secrets for browser-side defense-in-depth. */
export function redactPauseSecrets(text: string): string {
  if (!text) return text;

  let scrubbed = text.replace(PEM_BLOCK_RE, "[REDACTED]");
  scrubbed = scrubbed.replace(UNCLOSED_PEM_RE, "[REDACTED]");

  scrubbed = scrubbed.replace(
    URL_CREDS_RE,
    (full: string, scheme: string, user: string, password: string) => {
      if (password.startsWith("[REDACTED")) return full;
      return `${scheme}${user}:[REDACTED]@`;
    },
  );

  scrubbed = scrubbed.replace(TOKEN_PREFIX_RE, "[REDACTED]");

  scrubbed = scrubbed.replace(AUTH_HEADER_RE, (full: string, prefix: string, value: string) => {
    if (value.startsWith("[REDACTED")) return full;
    return `${prefix}[REDACTED]`;
  });

  scrubbed = scrubbed.replace(BEARER_TOKEN_RE, (full: string, prefix: string, value: string) => {
    if (value.startsWith("[REDACTED")) return full;
    return `${prefix}[REDACTED]`;
  });

  scrubbed = scrubbed.replace(
    KV_SECRET_RE,
    (full: string, prefix: string, sep: string, quote: string, value: string) => {
      const lowered = value.toLowerCase();
      if (
        value.startsWith("[REDACTED") ||
        value.startsWith("$") ||
        PLACEHOLDER_VALUES.has(lowered) ||
        /^[*xX.]+$/.test(value)
      ) {
        return full;
      }
      return `${prefix}${sep}${quote}[REDACTED]${quote}`;
    },
  );

  return scrubbed;
}

/** Keep diagnostic pause/error reasons while redacting credential-shaped values. */
export function publicPauseDetail(value: unknown, maxLen = 500): string | undefined {
  if (typeof value !== "string") return;
  const redacted = redactPauseSecrets(value);
  const collapsed = redacted.replace(/[\r\n\t]+/g, " ").replace(/\s{2,}/g, " ").trim();
  if (!collapsed) return;
  if (collapsed.length <= maxLen) return collapsed;
  return `${collapsed.slice(0, maxLen - 1).trimEnd()}…`;
}

export const NON_ERROR_PAUSE_KINDS = new Set([
  "clarify",
  "approval",
  "direction",
  "manual_pause",
  "awaiting_human",
  "requirement_selection",
  "plan_handoff",
  "four_agent_spec_ruling",
]);

export const ROUTINE_PAUSE_REASONS = new Set([
  "human_gate",
  "awaiting",
  "awaiting_human",
  "human_paused",
  "manual_pause",
  "paused_by_human",
  "clarify",
  "direction",
  "approval",
]);

export const GATE_PAUSE_NODES = new Set([
  "gate_spec",
  "gate_design",
  "gate_plan",
  "gate_direction",
  "align",
  "deliberate_design",
]);

const EXPLICIT_PAUSE_EVENTS = new Set([
  "graph.paused",
  "graph.node_paused",
  "run.paused",
  "session.paused",
  "session.awaiting_human",
  "run.awaiting_human",
]);

const PAUSE_OR_ERROR_EVENTS = new Set([
  ...EXPLICIT_PAUSE_EVENTS,
  "run.resumed",
  "graph.node_error",
  "graph.failed",
  "spec.resynthesis_failed",
  "craft.diff_gate_rejected",
  "craft.failing_test_still_red",
]);

export function isExplicitPauseEventType(eventType: string | undefined): boolean {
  if (!eventType) return false;
  return EXPLICIT_PAUSE_EVENTS.has(eventType) || eventType.endsWith(".paused");
}

export function isPauseOrErrorEvent(event: RunEvent): boolean {
  const type = event.event_type;
  if (PAUSE_OR_ERROR_EVENTS.has(type) || type.endsWith(".paused")) return true;
  if (type === "run.status_changed") {
    const to = event.payload?.to;
    return to === "awaiting_human" || to === "paused" || to === "failed";
  }
  return false;
}

export interface PauseEventDetail {
  node?: string;
  stage?: string;
  pauseKind?: string;
  reason?: string;
}

export function extractPauseEventDetail(event: RunEvent): PauseEventDetail {
  const p = event.payload ?? {};
  const node = safePublicId(p.node)
    ? p.node
    : safePublicId(p.paused_node)
      ? p.paused_node
      : undefined;
  const stage = safePublicId(p.paused_stage)
    ? p.paused_stage
    : safePublicId(p.stage)
      ? p.stage
      : safePublicId(event.stage) && event.stage !== "graph"
        ? event.stage
        : undefined;
  const pauseKind = safePublicId(p.pause_kind) ? p.pause_kind : undefined;
  const reason = publicPauseDetail(
    p.reason ?? p.pause_reason ?? p.error ?? p.failure ?? p.message ?? p.detail,
  );
  return { node, stage, pauseKind, reason };
}

export interface PauseClassificationContext {
  hasCraftQuestions?: boolean;
}

export function hasCraftUnresolvedQuestions(event: RunEvent): boolean {
  if (event.event_type !== "craft.evidence_recorded") return false;
  const raw = event.payload?.unresolved_questions;
  return (
    Array.isArray(raw) &&
    raw.some((item) => typeof item === "string" && item.trim().length > 0)
  );
}

export function nextCraftQuestionsState(current: boolean, event: RunEvent): boolean {
  if (
    event.event_type === "graph.node_started" ||
    event.event_type === "craft.recovery_reset" ||
    event.event_type === "craft.clarification_recorded"
  ) {
    return false;
  }
  if (hasCraftUnresolvedQuestions(event)) {
    return true;
  }
  return current;
}

export function hasCraftUnresolvedQuestionsBefore(
  events: readonly RunEvent[],
  pauseIndex: number,
): boolean {
  for (let idx = pauseIndex - 1; idx >= 0; idx -= 1) {
    const ev = events[idx];
    if (
      ev.event_type === "graph.node_started" ||
      ev.event_type === "craft.recovery_reset" ||
      ev.event_type === "craft.clarification_recorded"
    ) {
      break;
    }
    if (hasCraftUnresolvedQuestions(ev)) {
      return true;
    }
  }
  return false;
}

export function isBlockedPauseEvent(
  event: RunEvent,
  context?: PauseClassificationContext,
): boolean {
  if (!isExplicitPauseEventType(event.event_type)) return false;
  const { node, pauseKind, reason } = extractPauseEventDetail(event);
  if (pauseKind) {
    return !NON_ERROR_PAUSE_KINDS.has(pauseKind.toLowerCase());
  }
  if (node === "explore" && context?.hasCraftQuestions) {
    return false;
  }
  const loweredReason = (reason ?? "").trim().toLowerCase();
  if (node && GATE_PAUSE_NODES.has(node)) {
    const p = event.payload ?? {};
    return Boolean(publicPauseDetail(p.error ?? p.failure));
  }
  if (loweredReason && ROUTINE_PAUSE_REASONS.has(loweredReason)) {
    return false;
  }
  if (event.event_type === "run.paused") {
    return Boolean(loweredReason);
  }
  return Boolean(loweredReason || node);
}

export function isClarifyPauseEvent(
  event: RunEvent,
  context?: PauseClassificationContext,
): boolean {
  if (!isExplicitPauseEventType(event.event_type)) return false;
  const { node, pauseKind } = extractPauseEventDetail(event);
  if (pauseKind) {
    return pauseKind.toLowerCase() === "clarify";
  }
  return node === "explore" && Boolean(context?.hasCraftQuestions);
}

export function isManualPauseEvent(
  event: RunEvent,
  context?: PauseClassificationContext,
): boolean {
  if (!isExplicitPauseEventType(event.event_type)) return false;
  if (isBlockedPauseEvent(event, context) || isClarifyPauseEvent(event, context)) {
    return false;
  }
  const { pauseKind, reason } = extractPauseEventDetail(event);
  if (pauseKind?.toLowerCase() === "manual_pause") {
    return true;
  }
  const loweredReason = (reason ?? "").trim().toLowerCase();
  return (
    event.event_type === "run.paused" &&
    (!loweredReason || ROUTINE_PAUSE_REASONS.has(loweredReason))
  );
}

export interface ActivePauseBannerInfo {
  node?: string;
  stage?: string;
  pauseKind: string;
  reason: string;
  eventSeq?: number;
  eventType?: string;
}

export function isErrorPauseKind(pauseKind: string | null | undefined, reason?: string | null): boolean {
  const normalized = (pauseKind ?? "").trim().toLowerCase();
  if (normalized) {
    return !NON_ERROR_PAUSE_KINDS.has(normalized);
  }
  const loweredReason = (reason ?? "").trim().toLowerCase();
  return Boolean(loweredReason && !ROUTINE_PAUSE_REASONS.has(loweredReason));
}

/**
 * Returns structured pause metadata when a run is paused/awaiting_human due to a
 * non-clarification error/blocker (and has no pending GoalSpec clarification questions).
 */
export function activeNonClarificationPause(
  projection: RunProjection | null | undefined,
): ActivePauseBannerInfo | null {
  if (!projection) return null;
  if (projection.status !== "awaiting_human" && projection.status !== "paused") {
    return null;
  }
  const hasGoalClarifications = Boolean(
    !projection.spec_approved &&
      (projection.spec?.open_ambiguities || []).some((amb) => amb && !amb.answer),
  );
  if (hasGoalClarifications) return null;

  const bannerKind = projection.hitl_banner?.kind;
  if (bannerKind && bannerKind !== "stage_paused" && bannerKind !== "run_paused") {
    return null;
  }

  const pause = projection.active_pause ?? projection.workflow?.paused ?? null;
  if (!pause) return null;

  const pauseKind = (pause.pause_kind ?? "").trim();
  const reason = publicPauseDetail(pause.reason) ?? "";
  if (!isErrorPauseKind(pauseKind, reason)) {
    return null;
  }

  return {
    node: pause.node ?? undefined,
    stage: pause.stage ?? undefined,
    pauseKind: pauseKind || "blocked",
    reason: reason || publicPauseDetail(projection.hitl_banner?.detail) || "",
    eventSeq: pause.event_seq ?? undefined,
    eventType: pause.event_type ?? undefined,
  };
}

export function pauseKindDisplayKey(kind: string): string {
  switch (kind.trim().toLowerCase()) {
    case "blocked":
      return "受阻拦截";
    case "infra_error":
      return "基础设施异常";
    case "verification_stop_loss":
      return "验证止损";
    case "holdout_mutation_approval":
      return "保留集变更审批";
    case "manual_pause":
      return "人工暂停";
    case "clarify":
      return "待澄清";
    case "approval":
      return "待审批";
    case "direction":
      return "路线拍板";
    default:
      return kind;
  }
}

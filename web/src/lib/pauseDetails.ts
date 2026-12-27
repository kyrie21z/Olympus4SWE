import type { RunEvent, RunProjection } from "../api/types";

const PRIVATE_LABEL =
  /(?:sk-|gh[pousr]_|github_pat_|akia[0-9a-z]{16}|aiza[0-9a-z_-]{35}|xox[baprs]-|api[ _-]?key|authorization|bearer|password|secret|token[ :=_-])/i;

function safePublicId(id: unknown): id is string {
  return typeof id === "string" && /^[\p{L}\p{N}_.-]{1,96}$/u.test(id) && !PRIVATE_LABEL.test(id);
}

/** Keep diagnostic pause/error reasons while rejecting credential-shaped strings. */
export function publicPauseDetail(value: unknown, maxLen = 500): string | undefined {
  if (typeof value !== "string") return;
  const collapsed = value.replace(/[\r\n\t]+/g, " ").replace(/\s{2,}/g, " ").trim();
  if (!collapsed || PRIVATE_LABEL.test(collapsed)) return;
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

export function isBlockedPauseEvent(event: RunEvent): boolean {
  if (!isExplicitPauseEventType(event.event_type)) return false;
  const { node, pauseKind, reason } = extractPauseEventDetail(event);
  if (pauseKind) {
    return !NON_ERROR_PAUSE_KINDS.has(pauseKind.toLowerCase());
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

export function isClarifyPauseEvent(event: RunEvent): boolean {
  if (!isExplicitPauseEventType(event.event_type)) return false;
  const { pauseKind } = extractPauseEventDetail(event);
  return pauseKind?.toLowerCase() === "clarify";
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

  const pause = projection.active_pause ?? projection.workflow?.paused ?? null;
  if (!pause) return null;

  const pauseKind = (pause.pause_kind ?? "").trim();
  const reason = (pause.reason ?? "").trim();
  if (!isErrorPauseKind(pauseKind, reason)) {
    return null;
  }

  return {
    node: pause.node ?? undefined,
    stage: pause.stage ?? undefined,
    pauseKind: pauseKind || "blocked",
    reason: reason || projection.hitl_banner?.detail || "",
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

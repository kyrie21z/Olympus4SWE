/**
 * Pure presentation helpers for Zeus inline delegation progress cards.
 * Eliminates raw machine receipts (e.g. `spec_deliberate:run-xxx (queued)`)
 * and builds structured four-agent role status pills.
 */

export type FourAgentRoleId = "captain" | "researcher" | "logician" | "contrarian";
export type FourAgentRoleState = "completed" | "running" | "pending";

export interface FourAgentRolePill {
  role: FourAgentRoleId;
  labelKey: string;
  state: FourAgentRoleState;
}

export const FOUR_AGENT_ROLE_ORDER: readonly {
  role: FourAgentRoleId;
  labelKey: string;
}[] = [
  { role: "captain", labelKey: "队长" },
  { role: "researcher", labelKey: "调研" },
  { role: "logician", labelKey: "逻辑" },
  { role: "contrarian", labelKey: "反方" },
] as const;

const MACHINE_RUN_RECEIPT_ITEM_RE =
  /^[a-z0-9_-]+:(?:run[-_][A-Za-z0-9_-]+)\s*\([^)]*\)$/i;
const MACHINE_WORKFLOW_PREFIX_RE = /^([a-z0-9_-]+):run[-_][A-Za-z0-9_-]+/i;
const READ_RECEIPT_RE = /^read receipt for\s+run[-_][A-Za-z0-9_-]+\s*\([^)]*\)$/i;
const RECORDED_DELEGATION_RE =
  /^Recorded delegation\s+[A-Za-z0-9_-]+\s*\([^)]*\)\.?$/i;

export type TranslateFn = (
  key: string,
  params?: Record<string, string | number>,
) => string;

const DEFAULT_TRANSLATE: TranslateFn = (key, params) => {
  if (!params) return key;
  return key.replace(/\{(\w+)\}/g, (_match, name: string) =>
    params[name] !== undefined ? String(params[name]) : `{${name}}`,
  );
};

export function isMachineDelegationSummary(
  summary: string | null | undefined,
): boolean {
  const trimmed = (summary || "").trim();
  if (!trimmed) return false;
  if (READ_RECEIPT_RE.test(trimmed) || RECORDED_DELEGATION_RE.test(trimmed)) {
    return true;
  }
  const parts = trimmed
    .split(/[,;]/)
    .map((part) => part.trim())
    .filter(Boolean);
  if (parts.length === 0) return false;
  return parts.every((part) => MACHINE_RUN_RECEIPT_ITEM_RE.test(part));
}

export function extractMachineWorkflowName(
  summary: string | null | undefined,
): string | null {
  const trimmed = (summary || "").trim();
  if (!trimmed || !isMachineDelegationSummary(trimmed)) return null;
  const match = MACHINE_WORKFLOW_PREFIX_RE.exec(trimmed);
  return match ? match[1].toLowerCase() : null;
}

export function workflowLabelKey(workflowName: string | null | undefined): string | null {
  const normalized = (workflowName || "").trim().toLowerCase();
  if (!normalized) return null;
  switch (normalized) {
    case "spec_deliberate":
      return "需求对齐";
    case "full_sdlc_tdd":
      return "全流程开发";
    case "direct_agent":
      return "定向执行";
    case "bugfix_tdd":
      return "缺陷修复";
    case "investigate":
      return "问题排查";
    case "quick_fix":
      return "快速修复";
    default:
      return null;
  }
}

export function delegationStatusLabelKey(status: string): string {
  switch (status) {
    case "dispatched":
      return "已派发";
    case "running":
      return "进行中";
    case "awaiting_human":
      return "待拍板";
    case "paused":
      return "已暂停";
    case "completed":
      return "已完成";
    case "failed":
      return "执行失败";
    case "cancelled":
      return "已取消";
    default:
      return status;
  }
}

export function fourAgentPhaseLabelKey(activePhase: string): string {
  switch (activePhase) {
    case "decompose":
      return "队长拆解";
    case "investigate":
      return "三专长并行";
    case "debate":
      return "同伴互审辩论";
    case "synthesize":
      return "队长提炼分歧";
    case "ready":
      return "待拍板定稿";
    default:
      return "队长提炼分歧";
  }
}

export function buildFourAgentRolePills(
  rolesCompleted?: readonly string[] | null,
  rolesRunning?: readonly string[] | null,
): FourAgentRolePill[] {
  const completedSet = new Set(
    (rolesCompleted ?? []).map((role) => role.trim().toLowerCase()).filter(Boolean),
  );
  const runningSet = new Set(
    (rolesRunning ?? []).map((role) => role.trim().toLowerCase()).filter(Boolean),
  );

  return FOUR_AGENT_ROLE_ORDER.map(({ role, labelKey }) => {
    let state: FourAgentRoleState = "pending";
    if (runningSet.has(role)) {
      state = "running";
    } else if (completedSet.has(role)) {
      state = "completed";
    }
    return { role, labelKey, state };
  });
}

export function formatDelegationElapsed(
  createdAt?: string | null,
  updatedAt?: string | null,
  status?: string,
  nowMs?: number,
): string | null {
  if (!createdAt) return null;
  const startMs = Date.parse(createdAt);
  if (!Number.isFinite(startMs)) return null;

  const isActive = status === "running" || status === "dispatched";
  const parsedUpdated = updatedAt ? Date.parse(updatedAt) : Number.NaN;
  const endMs = isActive
    ? Math.max(
        Number.isFinite(parsedUpdated) ? parsedUpdated : startMs,
        nowMs ?? Date.now(),
      )
    : Number.isFinite(parsedUpdated)
      ? parsedUpdated
      : Number.NaN;

  if (!Number.isFinite(endMs)) return null;
  const deltaMs = endMs - startMs;
  if (deltaMs < 1_000 || deltaMs > 24 * 60 * 60 * 1_000) return null;

  const totalSeconds = Math.floor(deltaMs / 1_000);
  if (totalSeconds < 60) {
    return `${totalSeconds}s`;
  }
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes < 60) {
    return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`;
  }
  const hours = Math.floor(minutes / 60);
  const remMinutes = minutes % 60;
  return remMinutes > 0 ? `${hours}h ${remMinutes}m` : `${hours}h`;
}

export interface DelegationSubtitleInput {
  summary?: string | null;
  objective?: string | null;
  status: string;
  progress?: {
    round_index?: number | null;
    active_phase: string;
  } | null;
  createdAt?: string | null;
  updatedAt?: string | null;
  nowMs?: number;
}

export interface DelegationSubtitleResult {
  subtitle: string;
  elapsed: string | null;
  tooltip?: string;
}

export function resolveDelegationSubtitle(
  input: DelegationSubtitleInput,
  t: TranslateFn = DEFAULT_TRANSLATE,
): DelegationSubtitleResult {
  const cleanSummary = (input.summary || "").trim();
  const cleanObjective = (input.objective || "").trim();
  const elapsed = formatDelegationElapsed(
    input.createdAt,
    input.updatedAt,
    input.status,
    input.nowMs,
  );

  if (input.progress) {
    const round = (input.progress.round_index ?? 0) + 1;
    const phaseLabel = t(fourAgentPhaseLabelKey(input.progress.active_phase));
    const subtitle = `${t("需求对齐 · 第 {round} 轮", { round })} · ${phaseLabel}`;
    const tooltip =
      cleanObjective && !isMachineDelegationSummary(cleanObjective)
        ? cleanObjective
        : undefined;
    return { subtitle, elapsed, tooltip };
  }

  if (cleanSummary && !isMachineDelegationSummary(cleanSummary)) {
    return { subtitle: cleanSummary, elapsed };
  }

  const workflowKey = workflowLabelKey(extractMachineWorkflowName(cleanSummary));
  if (cleanObjective && !isMachineDelegationSummary(cleanObjective)) {
    return { subtitle: cleanObjective, elapsed };
  }

  const statusLabel = t(delegationStatusLabelKey(input.status));
  const subtitle = workflowKey
    ? `${t(workflowKey)} · ${statusLabel}`
    : `${t("后台执行")} · ${statusLabel}`;
  return { subtitle, elapsed };
}

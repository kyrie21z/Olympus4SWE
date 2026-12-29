export type CoreRole = "Zeus" | "Council" | "Hermes" | "Hephaestus" | "Argus";

export const CORE_ROLE_LABELS: Record<CoreRole, string> = {
  Zeus: "统御与裁决",
  Council: "需求对齐",
  Hermes: "编排与调度",
  Hephaestus: "代码实现",
  Argus: "独立验货",
};

export const RIGHT_COLUMN_ROLES = new Set<CoreRole>(["Hermes", "Argus"]);

const EXACT_ROLE_MAP = new Map<string, CoreRole>([
  ["zeus", "Zeus"],
  ["intake", "Zeus"],
  ["council", "Council"],
  ["prometheus", "Council"],
  ["athena", "Council"],
  ["metis", "Council"],
  ["align", "Council"],
  ["design", "Council"],
  ["captain", "Council"],
  ["researcher", "Council"],
  ["logician", "Council"],
  ["critic", "Council"],
  ["contrarian", "Council"],
  ["deliberation", "Council"],
  ["explorer", "Council"],
  ["architect", "Council"],
  ["hermes", "Hermes"],
  ["chronos", "Hermes"],
  ["planner", "Hermes"],
  ["plan", "Hermes"],
  ["orchestrator", "Hermes"],
  ["orchestrate", "Hermes"],
  ["hephaestus", "Hephaestus"],
  ["builder", "Hephaestus"],
  ["worker", "Hephaestus"],
  ["coder", "Hephaestus"],
  ["implementer", "Hephaestus"],
  ["optimizer", "Hephaestus"],
  ["argus", "Argus"],
  ["hermes_verifier", "Argus"],
  ["verifier", "Argus"],
  ["momus", "Argus"],
  ["reviewer", "Argus"],
  ["auditor", "Argus"],
]);

const EXECUTION_STAGE_PREFIXES = new Set(["craft", "arena", "hillclimb", "pstack"]);

function matchRoleToken(token: string): CoreRole | null {
  if (!token) return null;
  const exact = EXACT_ROLE_MAP.get(token);
  if (exact) return exact;
  if (
    token.startsWith("hermes_verifier") ||
    token.startsWith("argus") ||
    token.startsWith("verifier") ||
    token.startsWith("momus") ||
    token.startsWith("reviewer") ||
    token.startsWith("auditor")
  ) {
    return "Argus";
  }
  if (
    token.startsWith("hephaestus") ||
    token.startsWith("builder") ||
    token.startsWith("worker") ||
    token.startsWith("coder") ||
    token.startsWith("implementer") ||
    token.startsWith("optimizer")
  ) {
    return "Hephaestus";
  }
  if (
    token.startsWith("council") ||
    token.startsWith("prometheus") ||
    token.startsWith("athena") ||
    token.startsWith("metis") ||
    token.startsWith("explorer") ||
    token.startsWith("architect")
  ) {
    return "Council";
  }
  if (
    token.startsWith("hermes") ||
    token.startsWith("chronos") ||
    token.startsWith("planner") ||
    token.startsWith("orchestr")
  ) {
    return "Hermes";
  }
  if (token.startsWith("zeus")) {
    return "Zeus";
  }
  return null;
}

export type OlympianMedallionKey =
  | "zeus"
  | "council"
  | "hermes"
  | "hephaestus"
  | "argus"
  | "captain"
  | "researcher"
  | "logician"
  | "critic";

const COUNCIL_SEAT_KEYS: Record<string, OlympianMedallionKey> = {
  captain: "captain",
  researcher: "researcher",
  logician: "logician",
  critic: "critic",
  contrarian: "critic",
};

/** Map any raw event actor string (including legacy gods and per-task workers) to one of the 5 canonical Olympus roles. */
export function canonicalizeCollaborationRole(rawActor: string): CoreRole | null {
  const trimmed = rawActor.trim();
  if (!trimmed) return null;
  const [prefix, suffix = ""] = trimmed.split(":");
  const lowerPrefix = prefix.toLowerCase();
  if (lowerPrefix === "hermes_verifier") {
    return "Argus";
  }
  if (lowerPrefix === "hermes_worker") {
    const workerRole = suffix.toLowerCase();
    const mapped = matchRoleToken(workerRole);
    return mapped ?? "Hermes";
  }
  if (EXECUTION_STAGE_PREFIXES.has(lowerPrefix)) {
    const mapped = matchRoleToken(suffix.toLowerCase());
    return mapped ?? "Hephaestus";
  }
  return matchRoleToken(lowerPrefix);
}

/** Resolve any role/actor/seat label to its canonical B1 mineral-ink medallion key. */
export function resolveOlympianMedallionKey(name: string): OlympianMedallionKey {
  const token = name.trim().toLowerCase().split(":")[0];
  const seat = COUNCIL_SEAT_KEYS[token];
  if (seat) return seat;
  const canonical = canonicalizeCollaborationRole(name) ?? "Council";
  return canonical.toLowerCase() as OlympianMedallionKey;
}

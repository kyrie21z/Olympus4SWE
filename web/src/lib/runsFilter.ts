import type { RunSummary } from "../api/types";

export interface RunSearchMetadata {
  statusLabel?: string;
  modeLabel?: string;
}

export function tokenizeRunQuery(raw: string, locale = "en"): string[] {
  const normalized = raw.trim().toLocaleLowerCase(locale);
  if (!normalized) return [];
  return normalized.split(/\s+/).filter(Boolean);
}

/**
 * Instant case-insensitive multi-token AND matching across run ID, title/summary,
 * workflow name, status (raw & localized), workspace name, mode, and git branch.
 */
export function matchesRunQuery(
  run: Pick<
    RunSummary,
    | "run_id"
    | "title"
    | "workflow_name"
    | "status"
    | "status_badge"
    | "workspace_name"
    | "workspace_mode"
    | "worktree_branch"
  >,
  tokens: readonly string[],
  meta: RunSearchMetadata = {},
  locale = "en",
): boolean {
  if (tokens.length === 0) return true;
  const haystack = [
    run.run_id,
    run.title,
    run.workflow_name,
    run.status,
    run.status_badge,
    meta.statusLabel ?? "",
    run.workspace_name,
    run.workspace_mode,
    meta.modeLabel ?? "",
    run.worktree_branch ?? "",
  ]
    .filter(Boolean)
    .join(" ")
    .toLocaleLowerCase(locale);

  return tokens.every((token) => haystack.includes(token));
}

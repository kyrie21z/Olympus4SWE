/*
 * Pure multi-project Escalation Dock grouping and stage badge helpers (v0.5.0 Wave 2).
 * Leaf module with zero runtime relative imports so `node --test` runs directly.
 */
import type { EscalationView } from "../api/zeusClient";

export const UNSCOPED_PROJECT_KEY = "__unscoped__";

export type EscalationStageCode =
  | "stop_loss"
  | "align"
  | "verify"
  | "design"
  | "clarify"
  | "blocked"
  | "retry"
  | "execute";

export interface EscalationStageBadge {
  code: EscalationStageCode;
  label: string;
  tone: "error" | "warning" | "info" | "secondary";
}

export interface EscalationProjectGroup {
  projectKey: string;
  projectId: string | null;
  projectSlug: string | null;
  label: string;
  count: number;
  hasStopLoss: boolean;
  stageCodes: EscalationStageCode[];
  escalations: EscalationView[];
}

export interface GroupedEscalationsResult {
  groups: EscalationProjectGroup[];
  isMultiProject: boolean;
}

export function resolveEntityProjectKey(entity: {
  project_id?: string | null;
  project_slug?: string | null;
}): string {
  const pid = (entity.project_id ?? "").trim();
  if (pid) return pid;
  const slug = (entity.project_slug ?? "").trim();
  if (slug) return `slug:${slug}`;
  return UNSCOPED_PROJECT_KEY;
}

export function resolveEntityProjectLabel(
  entity: {
    project_id?: string | null;
    project_slug?: string | null;
  },
  fallbackLabel = "全局任务",
): string {
  const slug = (entity.project_slug ?? "").trim();
  if (slug) return slug;
  const pid = (entity.project_id ?? "").trim();
  if (pid) return pid;
  return fallbackLabel;
}

export function resolveEscalationStageBadge(
  escalation: Pick<
    EscalationView,
    "stage_label" | "pause_kind" | "gate" | "category" | "spec_preview" | "raw_error"
  >,
): EscalationStageBadge {
  const rawStage = (escalation.stage_label ?? "").trim().toLowerCase();
  const pauseKind = (escalation.pause_kind ?? "").trim().toLowerCase();
  const gate = (escalation.gate ?? "").trim().toLowerCase();
  const category = (escalation.category ?? "").trim().toLowerCase();

  if (rawStage === "stop-loss" || pauseKind === "verification_stop_loss") {
    return { code: "stop_loss", label: "验货止损", tone: "error" };
  }
  if (
    rawStage === "align" ||
    gate === "spec" ||
    Boolean(escalation.spec_preview) ||
    pauseKind === "spec_approval"
  ) {
    return { code: "align", label: "需求拍板", tone: "warning" };
  }
  if (rawStage === "design" || gate === "design" || pauseKind === "design_approval") {
    return { code: "design", label: "架构拍板", tone: "info" };
  }
  if (
    rawStage === "verify" ||
    gate === "verify" ||
    gate === "verification" ||
    gate === "delivery" ||
    pauseKind === "verify" ||
    pauseKind === "verification" ||
    pauseKind === "delivery"
  ) {
    return { code: "verify", label: "验货裁决", tone: "warning" };
  }
  if (
    rawStage === "clarify" ||
    pauseKind === "clarify" ||
    pauseKind === "clarification" ||
    category === "clarify" ||
    category === "clarification"
  ) {
    return { code: "clarify", label: "澄清", tone: "info" };
  }
  if (
    rawStage === "retry" ||
    (category === "failed" && Boolean((escalation.raw_error ?? "").trim()))
  ) {
    return { code: "retry", label: "交接重试", tone: "error" };
  }
  if (rawStage === "blocked" || pauseKind === "blocked" || category === "blocked") {
    return { code: "blocked", label: "阻塞裁决", tone: "error" };
  }
  return { code: "execute", label: "执行裁决", tone: "warning" };
}

export function groupEscalationsByProject(
  escalations: readonly EscalationView[],
  fallbackLabel = "全局任务",
): GroupedEscalationsResult {
  const map = new Map<string, EscalationProjectGroup>();

  for (const esc of escalations) {
    const projectKey = resolveEntityProjectKey(esc);
    const badge = resolveEscalationStageBadge(esc);
    let group = map.get(projectKey);
    if (!group) {
      group = {
        projectKey,
        projectId: (esc.project_id ?? "").trim() || null,
        projectSlug: (esc.project_slug ?? "").trim() || null,
        label: resolveEntityProjectLabel(esc, fallbackLabel),
        count: 0,
        hasStopLoss: false,
        stageCodes: [],
        escalations: [],
      };
      map.set(projectKey, group);
    } else if (!group.projectSlug && esc.project_slug?.trim()) {
      group.projectSlug = esc.project_slug.trim();
      group.label = group.projectSlug;
    }

    group.escalations.push(esc);
    group.count += 1;
    if (badge.code === "stop_loss") {
      group.hasStopLoss = true;
    }
    if (!group.stageCodes.includes(badge.code)) {
      group.stageCodes.push(badge.code);
    }
  }

  const groups = [...map.values()];
  return {
    groups,
    isMultiProject: groups.length >= 2,
  };
}

export interface DockFilterReconciliation {
  nextProjectKey: string;
  redirectEscalationId: string | null;
}

/**
 * Distinguish a genuine external selection (e.g. clicking a timeline card from another
 * project while the previous card is still pending) from a parent fallback triggered
 * because the previous card was just resolved or superseded.
 */
export function reconcileDockProjectFilter(args: {
  prevActiveEscalationId: string | null;
  activeEscalationId: string | null;
  selectedProjectKey: string;
  escalations: readonly EscalationView[];
  projectGroups: readonly EscalationProjectGroup[];
}): DockFilterReconciliation {
  const {
    prevActiveEscalationId,
    activeEscalationId,
    selectedProjectKey,
    escalations,
    projectGroups,
  } = args;

  if (
    prevActiveEscalationId === activeEscalationId ||
    !activeEscalationId ||
    selectedProjectKey === "all"
  ) {
    return { nextProjectKey: selectedProjectKey, redirectEscalationId: null };
  }

  const matched = escalations.find((item) => item.escalation_id === activeEscalationId);
  if (!matched || resolveEntityProjectKey(matched) === selectedProjectKey) {
    return { nextProjectKey: selectedProjectKey, redirectEscalationId: null };
  }

  const prevStillPending =
    Boolean(prevActiveEscalationId) &&
    escalations.some((item) => item.escalation_id === prevActiveEscalationId);
  if (prevStillPending) {
    return { nextProjectKey: "all", redirectEscalationId: null };
  }

  const remainingGroup = projectGroups.find(
    (group) => group.projectKey === selectedProjectKey && group.escalations.length > 0,
  );
  if (remainingGroup) {
    return {
      nextProjectKey: selectedProjectKey,
      redirectEscalationId: remainingGroup.escalations[0].escalation_id,
    };
  }

  return { nextProjectKey: "all", redirectEscalationId: null };
}

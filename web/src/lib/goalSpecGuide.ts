import type { ApprovalReview, GoalSpec, ReviewEntry, ReviewSection, RunProjection } from "../api/types";

export type Translator = (key: string, vars?: Record<string, string | number>) => string;

const identityTranslate: Translator = (key, vars) =>
  vars ? key.replace(/\{(\w+)\}/g, (_, k: string) => String(vars[k] ?? `{${k}}`)) : key;

const EMPTY_COMPARISON_GAPS = new Set([
  "暂无已批准版本可供对照。",
  "暂无已批准版本可供对照",
  "No previously approved version available for comparison.",
]);

export function isEmptyComparisonGap(gap?: string | null): boolean {
  const normalized = String(gap || "").trim();
  return !normalized || EMPTY_COMPARISON_GAPS.has(normalized);
}

/**
 * Derive a concrete, workflow-grounded summary of what happens right after
 * the user approves the GoalSpec.
 */
export function describeSpecNextStep(
  projection?: RunProjection | null,
  t: Translator = identityTranslate,
): string {
  const workflow = projection?.workflow;
  const stopAfter = workflow?.stop_after || "";
  const nodes = workflow?.graph?.nodes || [];
  const kinds = new Set(nodes.map((node) => node.kind));

  if (stopAfter === "goal") {
    return t("批准后将冻结规格并结束本阶段，随后可随时转入设计或交由 Hermes 实现");
  }
  if (stopAfter === "plan") {
    return kinds.has("design_spec") || kinds.has("design_deliberate")
      ? t("批准后将冻结规格并进入白盒架构设计，生成任务计划后停下供确认")
      : t("批准后将冻结规格并生成任务计划，完成后停下供确认");
  }
  if (kinds.has("design_spec") || kinds.has("design_deliberate")) {
    return t("批准后将冻结规格并进入白盒架构设计，随后交由 Hermes 编排实现");
  }
  if (kinds.has("pm_decompose") || kinds.has("execute_task_dag")) {
    return t("批准后将冻结规格并直接拆解任务，交由 Hermes 编排实现");
  }
  return t("批准后将冻结规格并推进工作流下一步");
}

/**
 * Split a "Title：details" or "Title: details" requirement description into a
 * concise heading and body text so cards scan cleanly without chopping prose.
 */
export function splitRequirementText(text: string): { title: string; detail: string } {
  const trimmed = text.trim();
  const match = /^([^：:\n]{2,36})(?:：|:\s+)(.+)$/s.exec(trimmed);
  if (!match) return { title: "", detail: trimmed };
  return { title: match[1].trim(), detail: match[2].trim() };
}

export interface EditorialRequirement {
  key: string;
  id: string;
  index: number;
  title: string;
  detail: string;
  entry?: ReviewEntry;
  criteria: ReviewEntry[];
}

export interface EditorialGoalSpecModel {
  goalEntries: ReviewEntry[];
  highImpactAssumptions: ReviewEntry[];
  routineAssumptions: ReviewEntry[];
  requirements: EditorialRequirement[];
  outOfScope: ReviewEntry[];
  outOfScopeEmptyText?: string;
  extraSections: ReviewSection[];
}

function requirementIndexFromRef(ref?: string): number | null {
  if (!ref) return null;
  const match = /^\/requirements\/(\d+)(?:\/|$)/.exec(ref);
  return match ? Number(match[1]) : null;
}

function requirementIdFromLabel(label?: string | null): string {
  if (!label) return "";
  return label.split(/\s*·\s*/)[0].trim();
}

/**
 * Reorganize the flat 5-section GoalSpec ApprovalReview into a layered
 * single-column editorial structure that reunites each requirement with its
 * acceptance criteria and separates high-impact assumptions from routine ones.
 */
export function groupGoalSpecReview(review: ApprovalReview, spec: GoalSpec): EditorialGoalSpecModel {
  let goalEntries: ReviewEntry[] = [];
  const highImpactAssumptions: ReviewEntry[] = [];
  const routineAssumptions: ReviewEntry[] = [];
  let scopeEntries: ReviewEntry[] = [];
  let criteriaEntries: ReviewEntry[] = [];
  let outOfScope: ReviewEntry[] = [];
  let outOfScopeEmptyText: string | undefined;
  const extraSections: ReviewSection[] = [];

  for (const section of review.sections || []) {
    const title = section.title.trim();
    if (title === "目标" || title === "Goal") {
      goalEntries = section.entries;
    } else if (title === "假设" || title === "Assumptions") {
      for (const entry of section.entries) {
        if (entry.provenance === "agent_high_impact" || entry.change || entry.previous) {
          highImpactAssumptions.push(entry);
        } else {
          routineAssumptions.push(entry);
        }
      }
    } else if (title === "范围" || title === "Scope") {
      scopeEntries = section.entries;
    } else if (title === "验收条件" || title === "Acceptance criteria") {
      criteriaEntries = section.entries;
    } else if (title === "排除项" || title === "Out of scope") {
      outOfScope = section.entries;
      outOfScopeEmptyText = section.empty_text ?? undefined;
    } else if (section.entries.length || section.empty_text) {
      extraSections.push(section);
    }
  }

  const byIndex = new Map<number, EditorialRequirement>();
  const byId = new Map<string, EditorialRequirement>();
  const requirements: EditorialRequirement[] = [];

  const registerRequirement = (req: EditorialRequirement) => {
    requirements.push(req);
    if (req.index >= 0 && !byIndex.has(req.index)) byIndex.set(req.index, req);
    if (req.id && !byId.has(req.id)) byId.set(req.id, req);
  };

  scopeEntries.forEach((entry, order) => {
    const refIdx = requirementIndexFromRef(entry.ref);
    const index = refIdx ?? order;
    const id = entry.label || spec.requirements?.[index]?.id || `REQ-${index + 1}`;
    const { title, detail } = splitRequirementText(entry.text);
    registerRequirement({
      key: `${entry.ref}-${order}`,
      id,
      index,
      title,
      detail,
      entry,
      criteria: [],
    });
  });

  // Attach acceptance criteria to their parent requirement (or synthesize a
  // lightweight group header when a partial rereview only includes criteria).
  criteriaEntries.forEach((criterion, order) => {
    const refIdx = requirementIndexFromRef(criterion.ref);
    const labelId = requirementIdFromLabel(criterion.label);
    let target =
      (refIdx !== null ? byIndex.get(refIdx) : undefined) ||
      (labelId ? byId.get(labelId) : undefined);
    if (!target) {
      const specReq = refIdx !== null ? spec.requirements?.[refIdx] : spec.requirements?.find((r) => r.id === labelId);
      const id = labelId || specReq?.id || `REQ-${(refIdx ?? order) + 1}`;
      const { title, detail } = splitRequirementText(specReq?.description || "");
      target = {
        key: `orphan-${id}-${refIdx ?? order}`,
        id,
        index: refIdx ?? requirements.length,
        title,
        detail,
        criteria: [],
      };
      registerRequirement(target);
    }
    target.criteria.push(criterion);
  });

  return {
    goalEntries,
    highImpactAssumptions,
    routineAssumptions,
    requirements,
    outOfScope,
    outOfScopeEmptyText,
    extraSections,
  };
}

/**
 * Scroll cleanly to the first unresolved blocker/decision card on the page so
 * the user never hunts through the layout for where to rule on open questions.
 */
export function scrollToFirstBlocker(ambId?: string): boolean {
  if (typeof document === "undefined") return false;
  const candidates: (Element | null)[] = [];
  if (ambId) {
    const escaped = CSS.escape(ambId);
    candidates.push(
      document.querySelector(`[data-decision-id="${escaped}"]`),
      document.querySelector(`#clarify-panel:not([hidden]) [data-amb-id="${escaped}"]`),
      document.querySelector(`#deliberation-panel [data-amb-id="${escaped}"]`),
    );
  }
  candidates.push(
    document.querySelector('#deliberation-panel [data-decided="false"]'),
    document.querySelector(".four-agent-fork-card[data-decision-id]"),
    document.querySelector("#delib-stage1-choices [data-choice-id]"),
    document.querySelector("#clarify-panel:not([hidden]) .clarify-item"),
    document.getElementById("deliberation-panel"),
    document.getElementById("goalspec-decisions"),
  );
  const target = candidates.find((el): el is HTMLElement => el instanceof HTMLElement);
  if (!target) return false;
  // Auto-open any collapsed ancestor <details> so the target input/options are immediately visible.
  let parent: HTMLElement | null = target.parentElement;
  while (parent) {
    if (parent.tagName === "DETAILS") {
      (parent as HTMLDetailsElement).open = true;
    }
    parent = parent.parentElement;
  }
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  const focusable = target.querySelector<HTMLElement>(
    'input:not([disabled]), textarea:not([disabled]), button:not([disabled]), [tabindex]:not([tabindex="-1"])',
  );
  if (focusable) {
    window.setTimeout(() => focusable.focus({ preventScroll: true }), 180);
  }
  return true;
}

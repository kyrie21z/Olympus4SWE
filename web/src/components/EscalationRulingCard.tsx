/*
 * Symmetric Escalation Ruling Card
 * Built on T3 Code MIT Button/Badge primitives with unbiased equal-width option comparison.
 */
import {
  AlertCircle,
  AlertTriangle,
  ArrowUpRight,
  Check,
  ChevronRight,
  FileText,
  GitBranch,
  MessageSquare,
  PenLine,
  Scale,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { ApiError } from "../api/client";
import {
  overrideEscalation,
  resolveEscalation,
  type EscalationResolveResponse,
  type EscalationView,
  type FourAgentSpecPreview,
  type PostApproveAction,
  type SymmetricOptionView,
  type UnresolvedBlockerInfo,
} from "../api/zeusClient";
import { useI18n } from "../i18n";
import { cn } from "../lib/cn";
import {
  getDistinctOptionSummary,
  isPlaceholderFailureCost,
  resolveEscalationDisplay,
  resolveFourAgentHeadline,
} from "../lib/escalationDisplay";
import { isView, type View } from "../lib/labels";
import {
  formatStopLossOption,
  isStopLossEscalation,
  parseStopLossSummary,
} from "../lib/stopLossCard";
import { EscalationLiveProgressStrip } from "./EscalationLiveProgressStrip";
import {
  extractCustomForkText,
  FourAgentSpecPreviewCard,
  isCustomForkValue,
} from "./FourAgentSpecPreviewCard";
import { InlineCodeText } from "./InlineCodeText";
import { Button } from "./ui/button";

export interface EscalationRulingDraft {
  selectedOptionId: string | null;
  forkRulings: Record<string, string>;
  rulingMessage: string;
  saveProfileRule: boolean;
  profileRuleText: string;
}

export interface EscalationRulingCardProps {
  escalation: EscalationView;
  compact?: boolean;
  embedded?: boolean;
  readingMode?: boolean;
  draft?: EscalationRulingDraft;
  onDraftChange?: (
    updater: (prev: EscalationRulingDraft) => EscalationRulingDraft,
  ) => void;
  onResolved: (escalation: EscalationView, result?: EscalationResolveResponse) => void;
  onConflictRefresh: () => void;
  onNavigateRun: (runId: string, view?: View) => void;
  onOpenNyxDoc: (ref: string) => void;
  onJumpToThread?: (threadId: string) => void;
  onDiscussInChat?: (escalation: EscalationView) => void;
}

function generateRequestId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `ruling_${crypto.randomUUID()}`;
  }
  return `ruling_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

function parseRunRef(ref: string): { runId: string; view: View } | null {
  const trimmed = ref.trim();
  const pathMatch =
    /^\/?runs\/([^/#?]+)(?:\/([a-z_]+))?(?:\?([^#]*))?(?:#([a-z_]+))?$/i.exec(trimmed);
  if (pathMatch) {
    const queryTab = pathMatch[3]
      ? new URLSearchParams(pathMatch[3]).get("tab")?.trim().toLowerCase()
      : null;
    const rawView =
      pathMatch[2] || pathMatch[4] || (queryTab === "spec" ? "design" : "topology");
    return {
      runId: decodeURIComponent(pathMatch[1]),
      view: isView(rawView) ? rawView : "topology",
    };
  }
  const shortMatch = /^(run[_-][A-Za-z0-9_-]+)(?:#([a-z_]+))?$/i.exec(trimmed);
  if (shortMatch) {
    const rawView = shortMatch[2] || "topology";
    return {
      runId: shortMatch[1],
      view: isView(rawView) ? rawView : "topology",
    };
  }
  return null;
}

function buildInitialForkRulings(
  preview: FourAgentSpecPreview | null | undefined,
): Record<string, string> {
  const initial: Record<string, string> = {};
  for (const fork of preview?.decision_forks ?? []) {
    if (fork.chosen_option_id && fork.chosen_option_id.trim()) {
      initial[fork.decision_id] = fork.chosen_option_id.trim();
    }
  }
  return initial;
}

export function createInitialEscalationDraft(
  escalation: EscalationView,
): EscalationRulingDraft {
  return {
    selectedOptionId: null,
    forkRulings: buildInitialForkRulings(escalation.spec_preview),
    rulingMessage: "",
    saveProfileRule: false,
    profileRuleText: escalation.profile_rule_suggestion || "",
  };
}

function toPostApproveAction(optionId: string | null): PostApproveAction | null {
  if (
    optionId === "handoff_hermes" ||
    optionId === "promote_design" ||
    optionId === "revise_only"
  ) {
    return optionId;
  }
  return null;
}

function isContextRef(ref: string): boolean {
  const base = ref.trim().split("#", 1)[0].trim();
  if (!base) return false;
  if (/^(lesson|project):.+$/i.test(base)) return true;
  const normalized = base.replace(/^context\//, "");
  return (
    normalized === "profile.md" ||
    normalized === "profile" ||
    normalized === "handoff.md" ||
    normalized === "handoff" ||
    normalized.startsWith("projects/") ||
    normalized.startsWith("lessons/")
  );
}

function resolvedBadgeMeta(
  status: EscalationView["status"],
  t: (k: string) => string,
): { label: string; variant: "success" | "warning" | "muted" } {
  if (status === "applied") return { label: t("已应用"), variant: "success" };
  if (status === "fenced") return { label: t("已围栏阻断（下游未应用）"), variant: "warning" };
  if (status === "zeus_resolved") return { label: t("已由 Zeus 自动裁决"), variant: "success" };
  if (status === "superseded") return { label: t("已由更晚裁决替代"), variant: "muted" };
  return { label: t("已裁决"), variant: "success" };
}

function extractChosenLabel(escalation: EscalationView, locale: string): string {
  const payload = escalation.ruling_payload || {};
  const optionId =
    typeof payload.selected_option_id === "string" ? payload.selected_option_id : null;
  if (optionId) {
    const found = (escalation.options || []).find((opt) => opt.option_id === optionId);
    if (found) {
      if (isStopLossEscalation(escalation)) {
        return formatStopLossOption(found, locale).label;
      }
      return `${found.option_id}: ${found.label}`;
    }
    return optionId;
  }
  if (typeof payload.ruling_message === "string" && payload.ruling_message.trim()) {
    return payload.ruling_message.trim();
  }
  return "";
}

export function EscalationRulingCard({
  escalation,
  compact = false,
  embedded = false,
  readingMode = false,
  draft: controlledDraft,
  onDraftChange,
  onResolved,
  onConflictRefresh,
  onNavigateRun,
  onOpenNyxDoc,
  onJumpToThread,
  onDiscussInChat,
}: EscalationRulingCardProps) {
  const { locale, t } = useI18n();
  const isStopLoss = isStopLossEscalation(escalation);
  const stopLossInfo = isStopLoss ? parseStopLossSummary(escalation) : null;
  const options: SymmetricOptionView[] = escalation.options || [];
  const specPreview = escalation.spec_preview ?? null;
  const isFourAgentSpecRuling =
    escalation.pause_kind === "four_agent_spec_ruling" && Boolean(specPreview);
  const isHandoffRetryEscalation =
    isFourAgentSpecRuling &&
    (escalation.category === "failed" || escalation.category === "emergency") &&
    options.some((opt) => opt.option_id === "handoff_hermes") &&
    options.some((opt) => opt.option_id === "hold_for_now");
  const canHandoffToHermes = isHandoffRetryEscalation
    ? true
    : specPreview
      ? specPreview.can_handoff_to_hermes !== false
      : true;
  const sanitizedFrozenPreview: FourAgentSpecPreview | null =
    isHandoffRetryEscalation && specPreview
      ? {
          ...specPreview,
          decision_forks: [],
          can_handoff_to_hermes: true,
          handoff_blocked_reason: "",
        }
      : specPreview;
  const isActionable =
    escalation.scope === "user_inbox" && escalation.status === "awaiting_user";

  const [internalDraft, setInternalDraft] = useState<EscalationRulingDraft>(() =>
    createInitialEscalationDraft(escalation),
  );
  const isControlled = controlledDraft !== undefined && onDraftChange !== undefined;
  const activeDraft = isControlled ? controlledDraft : internalDraft;
  const updateDraft = (
    updater: (prev: EscalationRulingDraft) => EscalationRulingDraft,
  ) => {
    if (isControlled && onDraftChange) {
      onDraftChange(updater);
    } else {
      setInternalDraft(updater);
    }
  };

  const selectedOptionId = activeDraft.selectedOptionId;
  const forkRulings = activeDraft.forkRulings;
  const rulingMessage = activeDraft.rulingMessage;
  const saveProfileRule = activeDraft.saveProfileRule;
  const profileRuleText = activeDraft.profileRuleText;

  const setSelectedOptionId = (
    next: string | null | ((prev: string | null) => string | null),
  ) =>
    updateDraft((prev) => ({
      ...prev,
      selectedOptionId: typeof next === "function" ? next(prev.selectedOptionId) : next,
    }));
  const setForkRulings = (
    next:
      | Record<string, string>
      | ((prev: Record<string, string>) => Record<string, string>),
  ) =>
    updateDraft((prev) => ({
      ...prev,
      forkRulings: typeof next === "function" ? next(prev.forkRulings) : next,
    }));
  const setRulingMessage = (next: string) =>
    updateDraft((prev) => ({ ...prev, rulingMessage: next }));
  const setSaveProfileRule = (next: boolean) =>
    updateDraft((prev) => ({ ...prev, saveProfileRule: next }));
  const setProfileRuleText = (next: string) =>
    updateDraft((prev) => ({ ...prev, profileRuleText: next }));

  const cardRef = useRef<HTMLElement | null>(null);
  const guardrailRef = useRef<HTMLDivElement | null>(null);
  const noteInputRef = useRef<HTMLInputElement | null>(null);
  const requestIdRef = useRef<{ draftKey: string; requestId: string } | null>(null);
  const submittingRef = useRef(false);
  const [submitting, setSubmitting] = useState(false);
  const [submittingAction, setSubmittingAction] = useState<string | null>(null);
  const [highlightedForkIds, setHighlightedForkIds] = useState<string[]>([]);
  const [serverBlockedItems, setServerBlockedItems] = useState<UnresolvedBlockerInfo[]>([]);
  const [gateIntercepted, setGateIntercepted] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [fencedNotice, setFencedNotice] = useState(escalation.status === "fenced");

  const [overrideOpen, setOverrideOpen] = useState(false);
  const [overrideOptionId, setOverrideOptionId] = useState<string>(
    typeof escalation.ruling_payload?.selected_option_id === "string"
      ? escalation.ruling_payload.selected_option_id
      : "",
  );
  const [overrideMessage, setOverrideMessage] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [overriding, setOverriding] = useState(false);

  useEffect(() => {
    if (!isControlled) {
      setInternalDraft(createInitialEscalationDraft(escalation));
    }
    setHighlightedForkIds([]);
    setServerBlockedItems([]);
    setGateIntercepted(false);
    setError(null);
    requestIdRef.current = null;
  }, [escalation.escalation_id, escalation.artifact_hash, isControlled]);

  useEffect(() => {
    if (!isControlled) {
      setInternalDraft((prev) => ({
        ...prev,
        profileRuleText: escalation.profile_rule_suggestion || "",
      }));
    }
    setFencedNotice(escalation.status === "fenced");
  }, [
    escalation.escalation_id,
    escalation.profile_rule_suggestion,
    escalation.status,
    isControlled,
  ]);

  useEffect(() => {
    if (selectedOptionId && !options.some((opt) => opt.option_id === selectedOptionId)) {
      if (isControlled && onDraftChange) {
        onDraftChange((prev) => ({ ...prev, selectedOptionId: null }));
      } else {
        setInternalDraft((prev) => ({ ...prev, selectedOptionId: null }));
      }
    }
  }, [isControlled, onDraftChange, options, selectedOptionId]);

  const display = resolveEscalationDisplay(
    escalation.question_summary,
    escalation.raw_error,
  );
  const cardHeadline =
    isFourAgentSpecRuling && specPreview && !isHandoffRetryEscalation
      ? resolveFourAgentHeadline(
          {
            headline: display.headline,
            goalSummary: specPreview.goal_summary,
            projectSlug: escalation.project_slug,
            decisionForkCount: specPreview.decision_forks?.length ?? 0,
          },
          t,
        )
      : stopLossInfo
        ? t("独立验货已触发 {max} 轮止损上限（已消耗 {used}/{max} 轮）", {
            used: stopLossInfo.consumedRounds,
            max: stopLossInfo.maxRounds,
          })
        : display.headline;
  const recommendedOptionId = escalation.recommended_option_id || null;
  const evidence = stopLossInfo ? stopLossInfo.otherEvidence : escalation.hermes_evidence || [];
  const limitations = escalation.known_limitations || [];
  const groundingRefs = escalation.grounding_refs || [];
  const hasEvidenceBlock =
    Boolean(display.rawError) ||
    evidence.length > 0 ||
    limitations.length > 0 ||
    Boolean(escalation.residual_risk?.trim());

  const initialForkRulings = isHandoffRetryEscalation
    ? {}
    : buildInitialForkRulings(specPreview);
  const changedForkRulings: Record<string, string> = {};
  let hasIncompleteCustomFork = false;
  if (!isHandoffRetryEscalation) {
    for (const [decisionId, optionId] of Object.entries(forkRulings)) {
      const cleanDecisionId = decisionId.trim();
      const cleanOptionId = optionId.trim();
      if (!cleanDecisionId || !cleanOptionId) continue;
      if (isCustomForkValue(cleanOptionId)) {
        const customText = extractCustomForkText(cleanOptionId).trim();
        if (!customText) {
          hasIncompleteCustomFork = true;
          continue;
        }
        const normalizedCustom = `custom:${customText}`;
        if (initialForkRulings[cleanDecisionId] !== normalizedCustom) {
          changedForkRulings[cleanDecisionId] = normalizedCustom;
        }
        continue;
      }
      if (initialForkRulings[cleanDecisionId] !== cleanOptionId) {
        changedForkRulings[cleanDecisionId] = cleanOptionId;
      }
    }
  }
  const hasForkSelection = Object.keys(changedForkRulings).length > 0;
  const trimmedNote = rulingMessage.trim();
  const hasSubstantiveNote = isFourAgentSpecRuling
    ? Boolean(trimmedNote) && trimmedNote.toLowerCase() !== "approve"
    : Boolean(trimmedNote);

  const missingBlockingForks = (() => {
    if (
      !isFourAgentSpecRuling ||
      isHandoffRetryEscalation ||
      !specPreview ||
      hasSubstantiveNote
    ) {
      return [];
    }
    return (specPreview.decision_forks ?? []).filter((fork) => {
      if (fork.blocking === false) return false;
      const chosen = (
        forkRulings[fork.decision_id] ??
        fork.chosen_option_id ??
        ""
      ).trim();
      if (!chosen) return true;
      if (isCustomForkValue(chosen)) {
        return !extractCustomForkText(chosen).trim();
      }
      return false;
    });
  })();

  const activeUnresolvedBlockers: UnresolvedBlockerInfo[] = (() => {
    if (isHandoffRetryEscalation || hasSubstantiveNote) return [];
    if (serverBlockedItems.length > 0) return serverBlockedItems;
    const byId = new Map<string, UnresolvedBlockerInfo>();
    for (const fork of missingBlockingForks) {
      const rec =
        fork.options?.find((opt) => opt.is_recommended)?.label ??
        fork.options?.[0]?.label ??
        null;
      byId.set(fork.decision_id, {
        decision_id: fork.decision_id,
        topic: fork.topic,
        default_assumption: rec,
        impact: fork.why_human_must_decide || "",
      });
    }
    const projected =
      escalation.unresolved_blockers?.length
        ? escalation.unresolved_blockers
        : specPreview?.unresolved_blockers ?? [];
    for (const item of projected) {
      const chosen = (forkRulings[item.decision_id] ?? "").trim();
      if (chosen && (!isCustomForkValue(chosen) || extractCustomForkText(chosen).trim())) {
        continue;
      }
      if (!byId.has(item.decision_id)) {
        byId.set(item.decision_id, item);
      }
    }
    return Array.from(byId.values());
  })();

  function focusUnresolvedBlockers() {
    const ids = activeUnresolvedBlockers.map((b) => b.decision_id);
    setHighlightedForkIds(ids);
    const firstId = ids[0];
    if (firstId) {
      const targetEl = cardRef.current?.querySelector<HTMLElement>(
        `.four-agent-fork-card[data-decision-id="${CSS.escape(firstId)}"]`,
      );
      if (targetEl) {
        let parent: HTMLElement | null = targetEl.parentElement;
        while (parent) {
          if (parent.tagName === "DETAILS") {
            (parent as HTMLDetailsElement).open = true;
          }
          parent = parent.parentElement;
        }
        targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
        const focusable = targetEl.querySelector<HTMLElement>(
          'input:not([disabled]), textarea:not([disabled]), button:not([disabled])',
        );
        if (focusable) {
          window.setTimeout(() => focusable.focus({ preventScroll: true }), 160);
        }
        return;
      }
    }
    noteInputRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    window.setTimeout(() => noteInputRef.current?.focus({ preventScroll: true }), 160);
  }

  const canSubmit = (() => {
    if (submitting || hasIncompleteCustomFork) return false;
    if (isFourAgentSpecRuling) {
      if (selectedOptionId === "handoff_hermes" || selectedOptionId === "promote_design") {
        return canHandoffToHermes;
      }
      if (selectedOptionId === "revise_only") {
        return hasSubstantiveNote || hasForkSelection;
      }
      if (selectedOptionId) {
        return true;
      }
      return hasSubstantiveNote;
    }
    return options.length > 0
      ? Boolean(selectedOptionId || trimmedNote)
      : Boolean(trimmedNote);
  })();

  async function submitRuling(
    overrideOptionId?: string | null,
    submitOptions?: { acceptRisk?: boolean; riskReason?: string },
  ) {
    const acceptRisk = Boolean(submitOptions?.acceptRisk);
    const effectiveOptionId =
      overrideOptionId !== undefined ? overrideOptionId : selectedOptionId;
    const effectiveOption =
      options.find((opt) => opt.option_id === effectiveOptionId) || null;
    if (submitting || submittingRef.current) return;
    if (hasIncompleteCustomFork && !acceptRisk) {
      setError(t("请先填写已选自定义分歧的具体裁决内容，或改选预设选项。"));
      return;
    }
    if (isFourAgentSpecRuling) {
      if (
        (effectiveOptionId === "handoff_hermes" || effectiveOptionId === "promote_design") &&
        !canHandoffToHermes
      ) {
        return;
      }
      if (
        !acceptRisk &&
        (effectiveOptionId === "handoff_hermes" || effectiveOptionId === "promote_design") &&
        activeUnresolvedBlockers.length > 0
      ) {
        const missingIds = activeUnresolvedBlockers.map((b) => b.decision_id);
        setHighlightedForkIds(missingIds);
        setGateIntercepted(true);
        setError(null);
        guardrailRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
        return;
      }
      if (
        !acceptRisk &&
        effectiveOptionId === "revise_only" &&
        !hasSubstantiveNote &&
        !hasForkSelection
      ) {
        return;
      }
      if (!acceptRisk && !effectiveOptionId && !hasSubstantiveNote) return;
    } else if (!acceptRisk) {
      const allowed =
        options.length > 0
          ? Boolean(effectiveOptionId || trimmedNote)
          : Boolean(trimmedNote);
      if (!allowed) return;
    }

    setHighlightedForkIds([]);
    setGateIntercepted(false);

    submittingRef.current = true;
    setSubmitting(true);
    setSubmittingAction(
      isFourAgentSpecRuling
        ? toPostApproveAction(effectiveOptionId) ?? effectiveOptionId ?? "revise_only"
        : effectiveOptionId ?? "resume",
    );
    setError(null);
    const effectiveMessage = isFourAgentSpecRuling
      ? trimmedNote
      : trimmedNote ||
        (effectiveOption
          ? isStopLoss
            ? formatStopLossOption(effectiveOption, locale).label
            : `${effectiveOption.option_id}: ${effectiveOption.label}`
          : "");
    const effectiveRuleText = saveProfileRule ? profileRuleText.trim() || null : null;
    const postApproveAction = isFourAgentSpecRuling
      ? toPostApproveAction(effectiveOptionId)
      : null;
    const approveGate =
      isFourAgentSpecRuling && postApproveAction !== null
        ? postApproveAction !== "revise_only"
        : acceptRisk
          ? true
          : undefined;
    const blockerIdsText = activeUnresolvedBlockers.map((b) => b.decision_id).join(", ");
    const effectiveRiskReason = acceptRisk
      ? submitOptions?.riskReason?.trim() ||
        trimmedNote ||
        (blockerIdsText
          ? t("用户一键确认按当前规格与默认假设直接推进（跳过未决分歧：{ids}）", {
              ids: blockerIdsText,
            })
          : t("用户一键确认按当前规格与默认假设直接推进"))
      : "";
    const draftKey = JSON.stringify([
      escalation.escalation_id,
      effectiveOptionId ?? "",
      effectiveMessage,
      saveProfileRule,
      effectiveRuleText ?? "",
      isFourAgentSpecRuling ? changedForkRulings : null,
      postApproveAction ?? "",
      acceptRisk,
      effectiveRiskReason,
    ]);
    if (!requestIdRef.current || requestIdRef.current.draftKey !== draftKey) {
      requestIdRef.current = { draftKey, requestId: generateRequestId() };
    }
    const rulingRequestId = requestIdRef.current.requestId;
    try {
      const result = await resolveEscalation(escalation.escalation_id, {
        ruling_request_id: rulingRequestId,
        expected_project_id: escalation.project_id ?? null,
        selected_option_id: effectiveOptionId,
        ruling_message: effectiveMessage,
        ...(isFourAgentSpecRuling
          ? {
              fork_rulings: changedForkRulings,
              post_approve_action: postApproveAction,
              approve_gate: approveGate ?? null,
            }
          : approveGate !== undefined
            ? { approve_gate: approveGate }
            : {}),
        accept_risk: acceptRisk,
        risk_reason: effectiveRiskReason,
        save_profile_rule: saveProfileRule,
        profile_rule_text: effectiveRuleText,
      });
      setServerBlockedItems([]);
      if (result.escalation.status === "fenced" || !result.downstream_applied) {
        setFencedNotice(true);
      }
      onResolved(result.escalation, result);
    } catch (err) {
      if (err instanceof ApiError && err.status >= 400 && err.status < 500) {
        requestIdRef.current = null;
      }
      if (err instanceof ApiError && err.status === 409) {
        setError(t("该裁决状态已变化，已自动刷新最新状态。"));
        onConflictRefresh();
      } else if (err instanceof ApiError && err.unresolvedBlockers.length > 0) {
        setServerBlockedItems(err.unresolvedBlockers);
        setHighlightedForkIds(err.unresolvedBlockers.map((b) => b.decision_id));
        setGateIntercepted(true);
        setError(null);
        guardrailRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
      } else {
        setError(err instanceof Error ? err.message : t("提交裁决失败"));
      }
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
      setSubmittingAction(null);
    }
  }

  async function handleConfirm() {
    if (!canSubmit) return;
    await submitRuling();
  }

  async function handleOverride() {
    if (overriding || !overrideMessage.trim()) return;
    setOverriding(true);
    setError(null);
    try {
      const result = await overrideEscalation(escalation.escalation_id, {
        selected_option_id: overrideOptionId || null,
        ruling_message: overrideMessage.trim(),
        override_reason: overrideReason.trim(),
      });
      setOverrideOpen(false);
      setOverrideMessage("");
      setOverrideReason("");
      onResolved(result.escalation);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("覆盖裁决失败"));
    } finally {
      setOverriding(false);
    }
  }

  function renderRefPill(ref: string) {
    const runRef = parseRunRef(ref);
    if (runRef) {
      return (
        <button
          key={ref}
          type="button"
          className="esc-ref-pill esc-ref-link inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 font-mono text-2xs text-foreground transition-colors hover:bg-muted/60"
          onClick={() => onNavigateRun(runRef.runId, runRef.view)}
        >
          <GitBranch className="size-3 shrink-0 text-muted-foreground" />
          <span>{ref}</span>
          <ArrowUpRight className="size-3 shrink-0 text-muted-foreground" />
        </button>
      );
    }
    if (isContextRef(ref)) {
      return (
        <button
          key={ref}
          type="button"
          className="esc-ref-pill esc-ref-link inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 font-mono text-2xs text-foreground transition-colors hover:bg-muted/60"
          onClick={() => onOpenNyxDoc(ref)}
        >
          <FileText className="size-3 shrink-0 text-muted-foreground" />
          <span>{ref}</span>
          <ArrowUpRight className="size-3 shrink-0 text-muted-foreground" />
        </button>
      );
    }
    return (
      <span
        key={ref}
        className="esc-ref-pill inline-flex items-center gap-1 font-mono text-2xs text-muted-foreground"
      >
        {ref}
      </span>
    );
  }

  if (!isActionable) {
    const badge = resolvedBadgeMeta(escalation.status, t);
    const chosen = extractChosenLabel(escalation, locale);
    const badgeToneClass =
      badge.variant === "success"
        ? "text-success-foreground"
        : badge.variant === "warning"
          ? "text-warning-foreground"
          : "text-muted-foreground";
    return (
      <section
        className="esc-receipt flex flex-col gap-2.5 rounded-xl border border-border bg-card px-4 py-3"
        data-escalation-id={escalation.escalation_id}
        data-pause-kind={escalation.pause_kind}
        data-status={escalation.status}
        data-fenced={escalation.status === "fenced" ? "true" : "false"}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span
              className={cn(
                "esc-receipt-badge inline-flex shrink-0 items-center gap-1 text-xs font-medium",
                badgeToneClass,
              )}
              data-variant={badge.variant}
            >
              <Check className="size-3 shrink-0" />
              <span>{badge.label}</span>
            </span>
            <span className="text-border" aria-hidden="true">
              ·
            </span>
            <span className="esc-receipt-question min-w-0 break-words [overflow-wrap:anywhere] text-sm font-medium text-foreground">
              <InlineCodeText text={cardHeadline} />
            </span>
            {chosen && (
              <>
                <span className="text-border" aria-hidden="true">
                  ·
                </span>
                <span className="esc-receipt-choice max-w-full break-words [overflow-wrap:anywhere] text-xs text-muted-foreground">
                  <InlineCodeText text={chosen} />
                </span>
              </>
            )}
          </div>
          <Button
            type="button"
            variant="ghost"
            size="xs"
            className="esc-override-toggle"
            onClick={() => setOverrideOpen((prev) => !prev)}
          >
            <PenLine className="size-3" />
            <span>{overrideOpen ? t("取消") : t("覆盖裁决")}</span>
          </Button>
        </div>

        {(groundingRefs.length > 0 || escalation.run_id) && (
          <div className="esc-grounding flex flex-wrap items-center gap-1.5 border-t border-border/50 pt-2">
            <span className="text-2xs font-medium text-muted-foreground">{t("证据链：")}</span>
            {escalation.run_id && (
              <button
                type="button"
                className="esc-ref-pill esc-ref-link inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 font-mono text-2xs text-foreground transition-colors hover:bg-muted/60"
                onClick={() =>
                  onNavigateRun(escalation.run_id!, isStopLoss ? "topology" : "design")
                }
              >
                <GitBranch className="size-3 text-muted-foreground" />
                <span>{isStopLoss ? t("查看执行图") : `${escalation.run_id}#design`}</span>
                <ArrowUpRight className="size-3 text-muted-foreground" />
              </button>
            )}
            {groundingRefs.map((ref) => renderRefPill(ref))}
          </div>
        )}

        {(fencedNotice || escalation.status === "fenced") && (
          <div
            className="esc-fenced-note flex items-start gap-2 border-l-2 border-l-warning/75 pl-2.5 py-1 text-xs text-warning-foreground"
            role="status"
          >
            <ShieldAlert className="mt-0.5 size-3.5 shrink-0" />
            <span>{t("该裁决被下游围栏拦截（可能已过期或被替代），下游运行未应用此更改。")}</span>
          </div>
        )}

        {error && (
          <p className="esc-error text-xs text-error-foreground" role="alert">
            {error}
          </p>
        )}

        {overrideOpen && (
          <div className="esc-override-form flex flex-col gap-2.5 rounded-lg border border-border bg-background p-3">
            {options.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {options.map((opt) => {
                  const active = overrideOptionId === opt.option_id;
                  const optLabel = isStopLoss
                    ? formatStopLossOption(opt, locale).label
                    : opt.label;
                  return (
                    <Button
                      key={opt.option_id}
                      type="button"
                      size="xs"
                      variant={active ? "secondary" : "outline"}
                      className={cn(
                        "esc-override-opt h-auto min-h-6 max-w-full whitespace-normal py-1 text-left break-words [overflow-wrap:anywhere]",
                        active && "border-primary text-foreground",
                      )}
                      data-option-id={opt.option_id}
                      data-selected={active ? "true" : "false"}
                      title={isStopLoss ? optLabel : opt.option_id}
                      onClick={() => {
                        setOverrideOptionId(opt.option_id);
                        if (!overrideMessage.trim()) {
                          setOverrideMessage(
                            isStopLoss ? optLabel : `${opt.option_id}: ${opt.label}`,
                          );
                        }
                      }}
                    >
                      <InlineCodeText text={optLabel} />
                    </Button>
                  );
                })}
              </div>
            )}
            <label className="flex flex-col gap-1 text-xs font-medium text-muted-foreground">
              <span>{t("新的裁决说明")}</span>
              <input
                type="text"
                className="h-8 rounded-lg border border-border bg-card px-2.5 text-xs text-foreground outline-none transition-colors placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
                value={overrideMessage}
                placeholder={t("输入新的裁决结论…")}
                onChange={(e) => setOverrideMessage(e.currentTarget.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-xs font-medium text-muted-foreground">
              <span>{t("覆盖原因")}</span>
              <input
                type="text"
                className="h-8 rounded-lg border border-border bg-card px-2.5 text-xs text-foreground outline-none transition-colors placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
                value={overrideReason}
                placeholder={t("说明为何覆盖原裁决…")}
                onChange={(e) => setOverrideReason(e.currentTarget.value)}
              />
            </label>
            <div className="flex items-center justify-end gap-2 pt-1">
              <Button type="button" variant="ghost" size="xs" onClick={() => setOverrideOpen(false)}>
                {t("取消")}
              </Button>
              <Button
                type="button"
                variant="default"
                size="xs"
                className="esc-override-submit"
                disabled={overriding || !overrideMessage.trim()}
                onClick={() => void handleOverride()}
              >
                {t("提交覆盖")}
              </Button>
            </div>
          </div>
        )}
      </section>
    );
  }

  const gridColsClass =
    options.length === 2
      ? "@[500px]:grid-cols-2"
      : options.length === 4
        ? "@[520px]:grid-cols-2"
        : options.length >= 3
          ? "@[520px]:grid-cols-2 @[720px]:grid-cols-3"
          : "";
  const detailCount =
    (display.rawError ? 1 : 0) +
    evidence.length +
    limitations.length +
    (escalation.residual_risk ? 1 : 0);

  return (
    <section
      ref={cardRef}
      className={cn(
        "esc-card @container flex min-w-0 flex-col",
        readingMode
          ? "gap-4 p-5 sm:p-6"
          : embedded
            ? "gap-3 p-3.5 sm:px-4 sm:py-3.5"
            : cn("gap-3 rounded-xl border border-border bg-card shadow-2xs", compact ? "p-3.5" : "p-4"),
      )}
      data-escalation-id={escalation.escalation_id}
      data-pause-kind={escalation.pause_kind}
      data-status={escalation.status}
      data-risk-tier={escalation.risk_tier}
      data-reading-mode={readingMode ? "true" : "false"}
      data-handoff-retry={isHandoffRetryEscalation ? "true" : "false"}
      aria-label={cardHeadline}
    >
      {!embedded && (
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 pb-2">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="inline-flex items-center gap-1.5 font-medium text-warning-foreground">
              <Scale className="size-3 shrink-0" />
              <span>
                {t("Hermes → Zeus 强上报")} · {escalation.status}
              </span>
            </span>
            {escalation.project_slug && (
              <>
                <span className="text-border" aria-hidden="true">
                  ·
                </span>
                <span className="font-mono text-2xs text-muted-foreground">
                  {escalation.project_slug}
                </span>
              </>
            )}
          </div>
          <div className="flex items-center gap-2">
            <span className="font-mono text-2xs text-muted-foreground tabular-nums">
              {escalation.escalation_id} · {escalation.risk_tier}
            </span>
            {onJumpToThread && escalation.zeus_thread_id && (
              <Button
                type="button"
                variant="ghost"
                size="xs"
                className="esc-jump-thread"
                onClick={() => onJumpToThread(escalation.zeus_thread_id)}
              >
                <span>{t("前往对应对话")}</span>
                <ArrowUpRight className="size-3" />
              </Button>
            )}
          </div>
        </header>
      )}

      <h3 className="esc-question min-w-0 break-words [overflow-wrap:anywhere] text-sm font-semibold leading-relaxed tracking-tight text-foreground">
        <InlineCodeText text={cardHeadline} />
      </h3>

      {stopLossInfo && (
        <div
          data-testid="zeus-stop-loss-panel"
          role="region"
          aria-label={t("2 轮止损摘要与红牌复现")}
          className="esc-stop-loss-panel flex min-w-0 flex-col gap-2 border-t border-b border-border/60 border-l-2 border-l-error/75 py-2.5 pl-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-1.5 text-xs font-medium text-error-foreground">
              <ShieldAlert className="size-3.5 shrink-0" aria-hidden="true" />
              <span>{t("已达独立验货止损上限，自动暂停并交由你拍板")}</span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5 font-mono text-2xs tabular-nums">
              <span className="text-muted-foreground">
                {t("已消耗 {used} / {max} 轮", {
                  used: stopLossInfo.consumedRounds,
                  max: stopLossInfo.maxRounds,
                })}
              </span>
              <span className="text-border" aria-hidden="true">
                ·
              </span>
              <span
                className={cn(
                  "inline-flex items-center gap-1 font-medium",
                  stopLossInfo.verdict === "fail"
                    ? "text-error-foreground"
                    : "text-warning-foreground",
                )}
              >
                <span
                  className={cn(
                    "size-1.5 shrink-0 rounded-full",
                    stopLossInfo.verdict === "fail" ? "bg-error" : "bg-warning",
                  )}
                  aria-hidden="true"
                />
                <span>
                  {stopLossInfo.verdict === "fail"
                    ? t("红牌 FAIL")
                    : stopLossInfo.verdict === "partial"
                      ? t("部分通过 PARTIAL")
                      : t("未核实 UNVERIFIED")}
                </span>
              </span>
            </div>
          </div>

          {stopLossInfo.failureSummary && (
            <p
              data-testid="zeus-stop-loss-failure-summary"
              className="m-0 min-w-0 break-words [overflow-wrap:anywhere] text-xs leading-snug text-foreground"
            >
              <InlineCodeText text={stopLossInfo.failureSummary} />
            </p>
          )}

          {stopLossInfo.blockingFindings.length > 0 && (
            <ul
              data-testid="zeus-stop-loss-repro-list"
              className="m-0 flex max-h-36 list-none flex-col divide-y divide-border/50 overflow-y-auto p-0 pr-0.5"
            >
              {stopLossInfo.blockingFindings.map((finding, idx) => (
                <li
                  key={idx}
                  className="flex min-w-0 flex-col gap-0.5 py-1.5 text-xs first:pt-0.5 last:pb-0"
                >
                  <div className="flex min-w-0 flex-wrap items-baseline gap-1.5">
                    <span className="inline-flex shrink-0 items-center gap-1 text-2xs font-medium text-error-foreground">
                      <span className="size-1.5 shrink-0 rounded-full bg-error" aria-hidden="true" />
                      <span>{t("红牌阻断")}</span>
                    </span>
                    <strong className="min-w-0 flex-1 break-words [overflow-wrap:anywhere] font-medium text-foreground">
                      <InlineCodeText text={finding.title} />
                    </strong>
                  </div>
                  {finding.detail && (
                    <span className="min-w-0 break-words [overflow-wrap:anywhere] text-2xs text-muted-foreground">
                      <InlineCodeText text={finding.detail} />
                    </span>
                  )}
                  {finding.reproSteps.length > 0 && (
                    <div className="mt-0.5 flex flex-col gap-0.5 border-l border-border/70 pl-2.5 font-mono text-2xs text-muted-foreground">
                      <span className="font-sans text-3xs font-medium text-muted-foreground">
                        {t("复现步骤")}
                      </span>
                      {finding.reproSteps.map((step, sIdx) => (
                        <span key={sIdx} className="break-words [overflow-wrap:anywhere]">
                          {sIdx + 1}. {step}
                        </span>
                      ))}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}

          {stopLossInfo.unverifiedItems.length > 0 && (
            <ul className="m-0 flex list-none flex-col divide-y divide-border/50 p-0">
              {stopLossInfo.unverifiedItems.map((item, idx) => (
                <li
                  key={idx}
                  className="flex min-w-0 flex-wrap items-baseline gap-1.5 py-1 text-xs"
                >
                  <span className="inline-flex shrink-0 items-center gap-1 text-2xs font-medium text-warning-foreground">
                    <span className="size-1.5 shrink-0 rounded-full bg-warning" aria-hidden="true" />
                    <span>{t("未核实")}</span>
                  </span>
                  <span className="min-w-0 flex-1 break-words [overflow-wrap:anywhere] font-medium text-foreground">
                    <InlineCodeText text={item.label} />
                    {item.reason ? `：${item.reason}` : ""}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {(isFourAgentSpecRuling || escalation.gate === "spec") &&
        !isHandoffRetryEscalation &&
        activeUnresolvedBlockers.length > 0 && (
          <div
            ref={guardrailRef}
            data-testid="zeus-blocker-guardrail"
            data-intercepted={gateIntercepted ? "true" : "false"}
            role={gateIntercepted ? "alert" : "region"}
            aria-label={t("未决规格阻断项")}
            className={cn(
              "esc-blocker-guardrail flex min-w-0 flex-col gap-2 border-t border-b border-border/60 border-l-2 py-2.5 pl-3 transition-colors",
              gateIntercepted ? "border-l-error/75" : "border-l-warning/75",
            )}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-1.5 text-xs font-medium text-foreground">
                <AlertTriangle
                  className={cn(
                    "size-3.5 shrink-0",
                    gateIntercepted ? "text-error-foreground" : "text-warning-foreground",
                  )}
                  aria-hidden="true"
                />
                <span>
                  {gateIntercepted
                    ? t("确认已由规格门禁拦截 · 尚有 {count} 项未决分歧", {
                        count: activeUnresolvedBlockers.length,
                      })
                    : t("当前卡在 {count} 项未决分歧，可先补答或直接按默认假设开跑", {
                        count: activeUnresolvedBlockers.length,
                      })}
                </span>
              </div>
              <span
                className={cn(
                  "font-mono text-2xs tabular-nums",
                  gateIntercepted ? "text-error-foreground" : "text-warning-foreground",
                )}
              >
                {activeUnresolvedBlockers.map((b) => b.decision_id).join(" · ")}
              </span>
            </div>

            <ul className="m-0 flex flex-col divide-y divide-border/50 p-0 list-none">
              {activeUnresolvedBlockers.map((blocker) => (
                <li
                  key={blocker.decision_id}
                  data-blocker-id={blocker.decision_id}
                  className="flex min-w-0 flex-col gap-0.5 py-1.5 text-xs first:pt-0.5 last:pb-0"
                >
                  <div className="flex min-w-0 flex-wrap items-baseline gap-1.5">
                    <span className="shrink-0 font-mono text-2xs text-muted-foreground">
                      {blocker.decision_id}
                    </span>
                    <span className="min-w-0 break-words [overflow-wrap:anywhere] font-medium text-foreground">
                      <InlineCodeText text={blocker.topic} />
                    </span>
                  </div>
                  {blocker.default_assumption && (
                    <span className="text-2xs text-muted-foreground">
                      {t("默认假设：")}
                      <InlineCodeText text={blocker.default_assumption} />
                    </span>
                  )}
                </li>
              ))}
            </ul>

            <div className="flex flex-wrap items-center gap-2 pt-0.5">
              <Button
                type="button"
                size="sm"
                variant="default"
                data-testid="zeus-accept-risk-run-btn"
                disabled={submitting || (isFourAgentSpecRuling && !canHandoffToHermes)}
                onClick={() => {
                  const targetAction =
                    selectedOptionId === "promote_design"
                      ? "promote_design"
                      : isFourAgentSpecRuling
                        ? "handoff_hermes"
                        : selectedOptionId || "approve";
                  void submitRuling(targetAction, { acceptRisk: true });
                }}
              >
                <Sparkles className="size-3.5" aria-hidden="true" />
                <span>{t("按当前规格与默认假设直接开跑")}</span>
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                data-testid="zeus-focus-blockers-btn"
                disabled={submitting}
                onClick={focusUnresolvedBlockers}
              >
                <span>
                  {t("先补答这 {count} 项", { count: activeUnresolvedBlockers.length })}
                </span>
              </Button>
            </div>
          </div>
        )}

      {isFourAgentSpecRuling && specPreview && !isHandoffRetryEscalation && (
        <FourAgentSpecPreviewCard
          preview={specPreview}
          forkRulings={forkRulings}
          highlightedDecisionIds={highlightedForkIds}
          onSelectForkOption={(decisionId, optionId) => {
            setForkRulings((prev) => ({ ...prev, [decisionId]: optionId }));
            setHighlightedForkIds((prev) => prev.filter((id) => id !== decisionId));
            setServerBlockedItems((prev) => prev.filter((b) => b.decision_id !== decisionId));
            setGateIntercepted(false);
            setError(null);
          }}
          onOpenAriadneDebate={() => onNavigateRun(specPreview.run_id, "design")}
          disabled={submitting}
          defaultExpandedItems={readingMode}
        />
      )}

      {options.length > 0 && (
        <div
          className={cn("esc-options-grid grid min-w-0 grid-cols-1 gap-2.5", gridColsClass)}
          role="radiogroup"
          aria-label={cardHeadline}
        >
          {options.map((opt) => {
            const isSelected = selectedOptionId === opt.option_id;
            const isRecommended = recommendedOptionId === opt.option_id;
            const isMutatingFourAgentOption =
              isFourAgentSpecRuling &&
              (opt.option_id === "handoff_hermes" || opt.option_id === "promote_design");
            const isOptionDisabled =
              submitting || (isMutatingFourAgentOption && !canHandoffToHermes);
            const stopLossOpt = isStopLoss ? formatStopLossOption(opt, locale) : null;
            const optionLabel = stopLossOpt ? stopLossOpt.label : opt.label;
            const optionSummaryRaw = stopLossOpt ? stopLossOpt.summary : opt.summary;
            const optionFailureCost = stopLossOpt ? stopLossOpt.failureCost : opt.failure_cost;
            const distinctSummary = getDistinctOptionSummary(optionLabel, optionSummaryRaw);
            const showFailureCost = !isPlaceholderFailureCost(optionFailureCost);
            return (
              <button
                key={opt.option_id}
                type="button"
                role="radio"
                aria-checked={isSelected}
                disabled={isOptionDisabled}
                aria-disabled={isOptionDisabled ? "true" : undefined}
                className={cn(
                  "esc-option-card group flex min-w-0 flex-col justify-between rounded-lg border p-3 text-left transition-[border-color,background-color,box-shadow,transform] duration-150 outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  isOptionDisabled
                    ? "cursor-not-allowed border-border/70 bg-muted/35 opacity-55"
                    : "cursor-pointer active:scale-[0.99]",
                  !isOptionDisabled &&
                    (isSelected
                      ? "border-primary bg-primary/[0.05] ring-1 ring-primary shadow-2xs"
                      : isRecommended
                        ? "border-primary/40 bg-primary/[0.02] hover:border-primary/65 hover:bg-primary/[0.045]"
                        : "border-border bg-background hover:border-input hover:bg-accent/40"),
                )}
                data-option-id={opt.option_id}
                data-baseline={opt.is_do_nothing_baseline ? "true" : "false"}
                data-recommended={isRecommended ? "true" : "false"}
                data-selected={isSelected ? "true" : "false"}
                data-disabled={isOptionDisabled ? "true" : "false"}
                onClick={() => {
                  if (isOptionDisabled) return;
                  setSelectedOptionId(opt.option_id);
                  if (isMutatingFourAgentOption) {
                    void submitRuling(opt.option_id);
                  }
                }}
              >
                <div className="flex min-w-0 flex-col gap-2">
                  <div className="flex min-w-0 items-start justify-between gap-2">
                    <span className="flex min-w-0 flex-1 items-start gap-2">
                      <span
                        aria-hidden="true"
                        className={cn(
                          "mt-0.5 inline-flex size-4 shrink-0 items-center justify-center rounded-full border transition-colors",
                          isSelected
                            ? "border-primary bg-primary text-primary-foreground"
                            : "border-input bg-card group-hover:border-muted-foreground",
                        )}
                      >
                        {isSelected && <span className="size-1.5 rounded-full bg-primary-foreground" />}
                      </span>
                      <strong className="min-w-0 flex-1 break-words [overflow-wrap:anywhere] text-[13px] font-semibold leading-snug text-foreground">
                        <InlineCodeText text={optionLabel} />
                      </strong>
                    </span>
                    {(isRecommended || opt.is_do_nothing_baseline) && (
                      <span className="inline-flex shrink-0 flex-wrap items-center justify-end gap-1.5 text-2xs">
                        {isRecommended && (
                          <span className="esc-recommended-tag inline-flex shrink-0 items-center gap-1 font-medium text-primary">
                            <Sparkles className="size-2.5 shrink-0" aria-hidden="true" />
                            <span>{t("建议")}</span>
                          </span>
                        )}
                        {opt.is_do_nothing_baseline && (
                          <span className="esc-baseline-tag shrink-0 text-muted-foreground">
                            {t("基线")}
                          </span>
                        )}
                      </span>
                    )}
                  </div>
                  {distinctSummary && (
                    <p className="min-w-0 break-words [overflow-wrap:anywhere] text-xs leading-relaxed text-muted-foreground">
                      <InlineCodeText text={distinctSummary} />
                    </p>
                  )}
                </div>

                {showFailureCost && (
                  <div className="esc-failure-cost mt-2.5 flex min-w-0 flex-col gap-0.5 border-t border-border/50 pt-2">
                    <span className="inline-flex items-center gap-1 text-3xs font-medium uppercase tracking-wider text-muted-foreground">
                      <AlertTriangle className="size-3 shrink-0 text-warning" />
                      <span>{t("失败代价")}</span>
                    </span>
                    <span className="min-w-0 break-words [overflow-wrap:anywhere] text-xs leading-snug text-foreground/85">
                      <InlineCodeText text={optionFailureCost} />
                    </span>
                  </div>
                )}
              </button>
            );
          })}
        </div>
      )}

      {isHandoffRetryEscalation && sanitizedFrozenPreview && (
        <details
          className="esc-frozen-spec-details group border-t border-border/60 pt-2"
          data-frozen-spec-disclosure="true"
        >
          <summary className="flex cursor-pointer list-none items-center justify-between gap-2 py-1 text-xs font-medium text-muted-foreground select-none hover:text-foreground [&::-webkit-details-marker]:hidden">
            <span className="inline-flex items-center gap-1.5">
              <ChevronRight className="size-3.5 shrink-0 transition-transform duration-150 group-open:rotate-90" />
              <span>{t("已冻结验货单摘要（点击展开查看）")}</span>
            </span>
            <span className="font-mono text-2xs tabular-nums text-muted-foreground">
              v{sanitizedFrozenPreview.spec_version ?? 1}
            </span>
          </summary>
          <div className="pt-2">
            <FourAgentSpecPreviewCard
              preview={sanitizedFrozenPreview}
              forkRulings={{}}
              highlightedDecisionIds={[]}
              onSelectForkOption={() => {}}
              onOpenAriadneDebate={() => onNavigateRun(sanitizedFrozenPreview.run_id, "design")}
              disabled={submitting}
              defaultExpandedItems={false}
            />
          </div>
        </details>
      )}

      {hasEvidenceBlock && (
        <details
          className="esc-evidence group border-t border-border/60 pt-2"
          data-has-raw-error={display.rawError ? "true" : "false"}
          data-legacy-folded={display.isLegacyFolded ? "true" : "false"}
        >
          <summary className="flex cursor-pointer list-none items-center justify-between gap-2 py-1 text-xs font-medium text-muted-foreground select-none hover:text-foreground [&::-webkit-details-marker]:hidden">
            <span className="inline-flex items-center gap-1.5">
              <ChevronRight className="size-3.5 shrink-0 transition-transform duration-150 group-open:rotate-90" />
              <span>
                {display.rawError ? t("查看原始报错与证据") : t("技术细节与证据")}
              </span>
            </span>
            {detailCount > 0 && (
              <span className="font-mono text-2xs tabular-nums text-muted-foreground">
                {detailCount}
              </span>
            )}
          </summary>
          <div className="flex flex-col gap-2.5 pt-2 text-xs">
            {display.rawError && (
              <div>
                <div className="mb-1 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  {t("原始报错")}
                </div>
                <pre className="esc-raw-error m-0 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border/70 bg-muted/50 p-2.5 font-mono text-2xs leading-relaxed text-foreground/90">
                  {display.rawError}
                </pre>
              </div>
            )}
            {evidence.length > 0 && (
              <div>
                <div className="mb-1 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  {t("Hermes 证据")}
                </div>
                <ul className="m-0 flex flex-col gap-1 pl-4 text-foreground/90">
                  {evidence.map((item, idx) => (
                    <li key={idx} className="min-w-0 break-words [overflow-wrap:anywhere]">
                      <InlineCodeText text={item} />
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {limitations.length > 0 && (
              <div>
                <div className="mb-1 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  {t("已知局限")}
                </div>
                <ul className="m-0 flex flex-col gap-1 pl-4 text-foreground/90">
                  {limitations.map((item, idx) => (
                    <li key={idx} className="min-w-0 break-words [overflow-wrap:anywhere]">
                      <InlineCodeText text={item} />
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {escalation.residual_risk && (
              <div>
                <div className="mb-1 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  {t("残余风险")}
                </div>
                <p className="min-w-0 break-words [overflow-wrap:anywhere] text-foreground/90">
                  <InlineCodeText text={escalation.residual_risk} />
                </p>
              </div>
            )}
          </div>
        </details>
      )}

      <div className="flex flex-col gap-2">
        <input
          ref={noteInputRef}
          data-testid="zeus-ruling-note-input"
          type="text"
          className="h-8 w-full rounded-lg border border-border bg-background px-3 text-xs text-foreground outline-none transition-colors placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
          value={rulingMessage}
          placeholder={
            isFourAgentSpecRuling && selectedOptionId === "revise_only" && !hasForkSelection
              ? t("请补充修改意见或先选择上方分歧选项…")
              : t("补充裁决说明或约束条件…")
          }
          aria-label={t("补充说明（可选）")}
          onChange={(e) => {
            setRulingMessage(e.currentTarget.value);
            if (e.currentTarget.value.trim()) {
              setHighlightedForkIds([]);
              setServerBlockedItems([]);
              setGateIntercepted(false);
              setError(null);
            }
          }}
        />

        {saveProfileRule && (
          <input
            type="text"
            className="h-8 w-full rounded-lg border border-border bg-background px-3 text-xs text-foreground outline-none transition-colors placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
            value={profileRuleText}
            placeholder={t("待写入 profile.md 的长期偏好规则…")}
            onChange={(e) => setProfileRuleText(e.currentTarget.value)}
          />
        )}
      </div>

      {submitting && (
        <EscalationLiveProgressStrip
          actionHint={submittingAction}
          escalation={escalation}
        />
      )}

      {error && (
        <div
          className="esc-error flex items-start gap-2 rounded-lg border border-error/30 bg-error-surface px-3 py-2 text-xs text-error-foreground"
          role="alert"
        >
          <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      <footer
        className={cn(
          "esc-card-foot flex flex-wrap items-center justify-between gap-3 border-t border-border/70 pt-3",
          readingMode &&
            "sticky bottom-0 z-10 -mx-5 -mb-5 bg-card/95 px-5 py-3 backdrop-blur-xs sm:-mx-6 sm:-mb-6 sm:px-6",
        )}
      >
        <div className="flex flex-wrap items-center gap-1.5">
          {onDiscussInChat &&
            escalation.pause_kind !== "four_agent_spec_ruling" &&
            escalation.pause_kind !== "host_exec_approval" && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="esc-discuss-btn gap-1.5 text-muted-foreground hover:text-foreground"
                onClick={() => onDiscussInChat(escalation)}
              >
                <MessageSquare className="size-3.5" aria-hidden="true" />
                <span>{t("都不满意，继续聊")}</span>
              </Button>
            )}
          {escalation.run_id && (
            <button
              type="button"
              className="esc-ref-pill esc-ref-link inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 font-mono text-2xs text-foreground transition-colors hover:bg-muted/60"
              onClick={() =>
                onNavigateRun(escalation.run_id!, isStopLoss ? "topology" : "design")
              }
            >
              <GitBranch className="size-3 text-muted-foreground" />
              <span>{isStopLoss ? t("查看执行图") : `${escalation.run_id}#design`}</span>
            </button>
          )}
          {groundingRefs.map((ref) => renderRefPill(ref))}
        </div>

        <div className="ml-auto flex flex-wrap items-center gap-3">
          <label className="esc-profile-check inline-flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground select-none hover:text-foreground">
            <input
              type="checkbox"
              className="size-3.5 rounded border-input accent-primary"
              checked={saveProfileRule}
              onChange={(e) => setSaveProfileRule(e.currentTarget.checked)}
            />
            <span>{t("写入 profile.md")}</span>
          </label>
          <Button
            type="button"
            variant="default"
            size="sm"
            className="esc-confirm-btn"
            disabled={!canSubmit}
            onClick={() => void handleConfirm()}
          >
            {submitting
              ? t("正在提交裁决…")
              : selectedOptionId
                ? isStopLoss
                  ? t("确认裁决：{label}", {
                      label: formatStopLossOption(
                        options.find((o) => o.option_id === selectedOptionId) ?? {
                          option_id: selectedOptionId,
                          label: selectedOptionId,
                          summary: "",
                          failure_cost: "",
                        },
                        locale,
                      ).label,
                    })
                  : t("确认裁决（选 {opt}）", { opt: selectedOptionId })
                : t("确认裁决")}
          </Button>
        </div>
      </footer>
    </section>
  );
}

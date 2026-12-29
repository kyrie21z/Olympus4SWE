/*
 * Progressive White-Box Four-Agent Spec Preview Card
 * Renders inside EscalationRulingCard for Stage 1 `four_agent_spec_ruling` pauses:
 * Layer 1 summary (round, resolved conflicts, readable Acceptance Checklist,
 * HumanDecisionFork selectors, workspace guard) + 1-click Layer 2 Ariadne debate link.
 */
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ClipboardCheck,
  GitFork,
  Sparkles,
} from "lucide-react";
import { useState } from "react";

import type { FourAgentSpecPreview } from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import { InlineCodeText } from "./InlineCodeText";
import { Button } from "./ui/button";

const DEFAULT_VISIBLE_ACCEPTANCE_ITEMS = 4;
export const CUSTOM_FORK_PREFIX = "custom:";

export function isCustomForkValue(value: string | null | undefined): boolean {
  return Boolean(value && value.toLowerCase().startsWith(CUSTOM_FORK_PREFIX));
}

export function extractCustomForkText(value: string | null | undefined): string {
  if (!value || !isCustomForkValue(value)) return "";
  return value.slice(CUSTOM_FORK_PREFIX.length);
}

export interface FourAgentSpecPreviewCardProps {
  preview: FourAgentSpecPreview;
  forkRulings: Record<string, string>;
  onSelectForkOption: (decisionId: string, optionId: string) => void;
  onOpenAriadneDebate: () => void;
  disabled?: boolean;
  defaultExpandedItems?: boolean;
  highlightedDecisionIds?: string[];
}

export function FourAgentSpecPreviewCard({
  preview,
  forkRulings,
  onSelectForkOption,
  onOpenAriadneDebate,
  disabled = false,
  defaultExpandedItems = false,
  highlightedDecisionIds = [],
}: FourAgentSpecPreviewCardProps) {
  const t = useT();
  const [conflictsOpen, setConflictsOpen] = useState(false);
  const [showAllItems, setShowAllItems] = useState(defaultExpandedItems);

  const roundNumber = (preview.round_index ?? 0) + 1;
  const resolvedCount = preview.resolved_conflict_count ?? 0;
  const resolvedSummaries = preview.resolved_conflict_summaries ?? [];
  const acceptanceItems = preview.acceptance_items ?? [];
  const outOfScope = preview.out_of_scope ?? [];
  const observableSurfaces = preview.observable_surfaces ?? [];
  const decisionForks = preview.decision_forks ?? [];
  const canHandoff = preview.can_handoff_to_hermes !== false;

  const goalSummary = (preview.goal_summary || "").trim();
  const execSummary = (preview.executive_summary || "").trim();
  const showExecSummary = Boolean(execSummary) && execSummary !== goalSummary;

  const visibleItems = showAllItems
    ? acceptanceItems
    : acceptanceItems.slice(0, DEFAULT_VISIBLE_ACCEPTANCE_ITEMS);
  const hiddenCount = Math.max(0, acceptanceItems.length - visibleItems.length);
  const canToggleConflicts = resolvedSummaries.length > 0;

  return (
    <div
      className="four-agent-spec-preview flex min-w-0 flex-col gap-2.5 border-t border-border/60 pt-2.5"
      data-run-id={preview.run_id}
      data-round-index={preview.round_index ?? 0}
      data-can-handoff={canHandoff ? "true" : "false"}
    >
      {/* 1. Header strip */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2 text-2xs">
          <span className="four-agent-round-badge inline-flex shrink-0 items-center gap-1 font-medium text-foreground tabular-nums">
            <ClipboardCheck className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span>{t("第 {round} 轮四角色验货单", { round: roundNumber })}</span>
          </span>
          <span className="text-border" aria-hidden="true">
            ·
          </span>
          {canToggleConflicts ? (
            <button
              type="button"
              className="four-agent-conflicts-toggle inline-flex cursor-pointer items-center gap-1 rounded px-1 py-0.5 text-2xs font-medium text-muted-foreground transition-colors hover:bg-muted/50 hover:text-foreground"
              aria-expanded={conflictsOpen}
              onClick={() => setConflictsOpen((prev) => !prev)}
            >
              <CheckCircle2 className="size-3 shrink-0 text-success" aria-hidden="true" />
              <span>{t("已内部消解 {count} 项争议", { count: resolvedCount })}</span>
              {conflictsOpen ? (
                <ChevronDown className="size-3 shrink-0" aria-hidden="true" />
              ) : (
                <ChevronRight className="size-3 shrink-0" aria-hidden="true" />
              )}
            </button>
          ) : (
            <span className="four-agent-conflicts-pill inline-flex shrink-0 items-center gap-1 text-2xs text-muted-foreground tabular-nums">
              <CheckCircle2 className="size-3 shrink-0 text-success" aria-hidden="true" />
              <span>{t("已内部消解 {count} 项争议", { count: resolvedCount })}</span>
            </span>
          )}
        </div>

        <Button
          type="button"
          variant="ghost"
          size="xs"
          className="four-agent-open-debate shrink-0 text-muted-foreground hover:text-foreground"
          onClick={onOpenAriadneDebate}
        >
          <span>{t("查看四角色完整辩论")}</span>
          <ArrowUpRight className="size-3" aria-hidden="true" />
        </Button>
      </div>

      {conflictsOpen && resolvedSummaries.length > 0 && (
        <ul
          className="four-agent-conflicts-list m-0 flex flex-col gap-1 border-l border-border/70 pl-3 py-1 text-xs text-muted-foreground"
          aria-label={t("已内部消解的争议")}
        >
          {resolvedSummaries.map((item, idx) => (
            <li
              key={idx}
              className="min-w-0 list-disc ml-3.5 break-words [overflow-wrap:anywhere] leading-snug text-foreground/85"
            >
              <InlineCodeText text={item} />
            </li>
          ))}
        </ul>
      )}

      {/* 4. Workspace guard banner */}
      {!canHandoff && (
        <div
          className="four-agent-handoff-guard flex items-start gap-2 rounded-lg border border-warning/35 bg-warning-surface px-3 py-2 text-xs text-warning-foreground"
          role="alert"
          data-handoff-blocked="true"
        >
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
          <span className="min-w-0 break-words [overflow-wrap:anywhere] leading-snug">
            {preview.handoff_blocked_reason?.trim() || t("需先绑定项目目录才可启动实现")}
          </span>
        </div>
      )}

      {/* 2. Readable Acceptance Checklist */}
      <div className="four-agent-checklist flex min-w-0 flex-col gap-2 rounded-lg border border-border/80 bg-card px-3 py-2.5">
        {goalSummary && (
          <div className="flex flex-col gap-1">
            <div className="text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
              {t("验货目标")}
            </div>
            <p className="m-0 min-w-0 break-words [overflow-wrap:anywhere] text-xs font-medium leading-relaxed text-foreground">
              <InlineCodeText text={goalSummary} />
            </p>
            {showExecSummary && (
              <p className="m-0 min-w-0 break-words [overflow-wrap:anywhere] text-xs leading-relaxed text-muted-foreground">
                <InlineCodeText text={execSummary} />
              </p>
            )}
          </div>
        )}

        {acceptanceItems.length > 0 && (
          <div className="flex min-w-0 flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <span className="text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                {t("验收清单")} ({acceptanceItems.length})
              </span>
              {acceptanceItems.length > DEFAULT_VISIBLE_ACCEPTANCE_ITEMS && (
                <button
                  type="button"
                  className="four-agent-items-toggle cursor-pointer text-2xs font-medium text-primary hover:underline"
                  aria-expanded={showAllItems}
                  onClick={() => setShowAllItems((prev) => !prev)}
                >
                  {showAllItems
                    ? t("收起验收清单")
                    : t("展开全部 {count} 项", { count: acceptanceItems.length })}
                </button>
              )}
            </div>

            <div className="flex flex-col divide-y divide-border/50 border-t border-border/50">
              {visibleItems.map((item) => (
                <div
                  key={item.id}
                  className="four-agent-acceptance-item flex min-w-0 flex-col gap-1 py-2"
                  data-acceptance-id={item.id}
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <span className="min-w-0 break-words [overflow-wrap:anywhere] text-xs font-medium text-foreground">
                      <InlineCodeText text={item.title} />
                    </span>
                    {item.actor && item.actor.trim() && (
                      <span className="shrink-0 text-2xs text-muted-foreground">
                        {item.actor.trim()}
                      </span>
                    )}
                  </div>
                  {(item.criteria ?? []).length > 0 && (
                    <ul className="m-0 flex flex-col gap-0.5 pl-4 text-xs leading-snug text-foreground/85">
                      {(item.criteria ?? []).map((criterion, cIdx) => (
                        <li
                          key={cIdx}
                          className="min-w-0 list-disc break-words [overflow-wrap:anywhere]"
                        >
                          <InlineCodeText text={criterion} />
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ))}
            </div>

            {!showAllItems && hiddenCount > 0 && (
              <button
                type="button"
                className="four-agent-items-toggle-more self-start cursor-pointer text-2xs font-medium text-primary hover:underline"
                onClick={() => setShowAllItems(true)}
              >
                {t("展开全部 {count} 项", { count: acceptanceItems.length })}
              </button>
            )}
          </div>
        )}

        {(outOfScope.length > 0 || observableSurfaces.length > 0) && (
          <div className="flex flex-col gap-1.5 border-t border-border/60 pt-2">
            {outOfScope.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  {t("不做范围")}
                </span>
                {outOfScope.map((entry, idx) => (
                  <span
                    key={idx}
                    className="rounded-md border border-border/60 bg-muted/50 px-1.5 py-0.5 text-2xs text-muted-foreground"
                  >
                    <InlineCodeText text={entry} />
                  </span>
                ))}
              </div>
            )}
            {observableSurfaces.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  {t("可观测入口")}
                </span>
                {observableSurfaces.map((surface, idx) => (
                  <code
                    key={idx}
                    className="rounded-md border border-border/75 bg-secondary/75 px-1.5 py-0.5 font-mono text-2xs text-foreground/90"
                  >
                    {surface}
                  </code>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* 3. Interactive HumanDecisionFork choices */}
      {decisionForks.length === 0 &&
        ((preview.round_index ?? 0) > 0 || (preview.spec_version ?? 1) > 1) && (
          <div
            className="four-agent-zero-forks-banner flex items-center gap-2 rounded-lg border border-success/35 bg-success/[0.06] px-2.5 py-2 text-xs text-foreground"
            data-spec-version={preview.spec_version ?? 1}
          >
            <CheckCircle2 className="size-3.5 shrink-0 text-success" aria-hidden="true" />
            <span className="min-w-0 break-words [overflow-wrap:anywhere] font-medium">
              {t("已更新至 v{version}，当前无未决分歧，确认即可开工。", {
                version: preview.spec_version ?? 1,
              })}
            </span>
          </div>
        )}

      {decisionForks.length > 0 && (
        <div className="four-agent-forks flex min-w-0 flex-col gap-2">
          <div className="flex items-center gap-1.5 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
            <GitFork className="size-3 shrink-0" aria-hidden="true" />
            <span>{t("需你拍板的分歧点")} ({decisionForks.length})</span>
          </div>

          {decisionForks.map((fork) => {
            const selectedForkOptionId =
              forkRulings[fork.decision_id] ?? fork.chosen_option_id ?? null;
            const customSelected = isCustomForkValue(selectedForkOptionId);
            const customText = extractCustomForkText(selectedForkOptionId);
            const isMissingHighlight = highlightedDecisionIds.includes(fork.decision_id);
            const forkOptions = fork.options ?? [];
            return (
              <div
                key={fork.decision_id}
                className={cn(
                  "four-agent-fork-card flex min-w-0 flex-col gap-2 rounded-lg border p-2.5 transition-colors",
                  isMissingHighlight
                    ? "border-error bg-error-surface/35 ring-1 ring-error/50"
                    : "border-border/85 bg-card",
                )}
                data-decision-id={fork.decision_id}
                data-blocking={fork.blocking ? "true" : "false"}
                data-missing-highlight={isMissingHighlight ? "true" : "false"}
              >
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <span className="min-w-0 break-words [overflow-wrap:anywhere] text-xs font-semibold text-foreground">
                    <InlineCodeText text={fork.topic} />
                  </span>
                  <div className="flex shrink-0 items-center gap-2 text-2xs">
                    {fork.blocking && (
                      <span className="inline-flex items-center gap-1 font-medium text-warning-foreground">
                        <span className="size-1.5 shrink-0 rounded-full bg-warning" aria-hidden="true" />
                        <span>{t("阻断项")}</span>
                      </span>
                    )}
                    {selectedForkOptionId && (
                      <span className="font-mono text-success-foreground tabular-nums">
                        {customSelected
                          ? t("已选 自定义")
                          : `${t("已选")} ${selectedForkOptionId}`}
                      </span>
                    )}
                  </div>
                </div>

                {fork.why_human_must_decide && (
                  <p className="m-0 min-w-0 break-words [overflow-wrap:anywhere] text-2xs leading-relaxed text-muted-foreground">
                    <InlineCodeText text={fork.why_human_must_decide} />
                  </p>
                )}

                {forkOptions.length > 0 && (
                  <div
                    className={cn(
                      "grid min-w-0 grid-cols-1 gap-2",
                      forkOptions.length >= 2 && "sm:grid-cols-2",
                    )}
                    role="radiogroup"
                    aria-label={fork.topic}
                  >
                    {forkOptions.map((opt) => {
                      const isSelected = !customSelected && selectedForkOptionId === opt.option_id;
                      return (
                        <button
                          key={opt.option_id}
                          type="button"
                          role="radio"
                          aria-checked={isSelected}
                          disabled={disabled}
                          className={cn(
                            "four-agent-fork-option group flex min-w-0 flex-col gap-1 rounded-md border px-2.5 py-2 text-left transition-[border-color,background-color,box-shadow] duration-150 outline-none focus-visible:ring-2 focus-visible:ring-ring",
                            disabled
                              ? "cursor-not-allowed opacity-60"
                              : "cursor-pointer",
                            isSelected
                              ? "border-primary bg-primary/[0.06] ring-1 ring-primary"
                              : opt.is_recommended
                                ? "border-primary/35 bg-primary/[0.02] hover:border-primary/60 hover:bg-primary/[0.04]"
                                : "border-border bg-background hover:border-input hover:bg-accent/40",
                          )}
                          data-decision-id={fork.decision_id}
                          data-fork-option-id={opt.option_id}
                          data-selected={isSelected ? "true" : "false"}
                          onClick={() => onSelectForkOption(fork.decision_id, opt.option_id)}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-1">
                            <span className="inline-flex min-w-0 items-center gap-1.5">
                              <span
                                aria-hidden="true"
                                className={cn(
                                  "inline-flex size-3.5 shrink-0 items-center justify-center rounded-full border",
                                  isSelected
                                    ? "border-primary bg-primary"
                                    : "border-input bg-card",
                                )}
                              >
                                {isSelected && (
                                  <span className="size-1.5 rounded-full bg-primary-foreground" />
                                )}
                              </span>
                              <span
                                className={cn(
                                  "rounded px-1 py-0.5 font-mono text-3xs font-semibold leading-none",
                                  isSelected
                                    ? "bg-primary text-primary-foreground"
                                    : "border border-border bg-secondary text-foreground",
                                )}
                              >
                                {opt.option_id}
                              </span>
                            </span>
                            {opt.is_recommended && (
                              <span className="inline-flex shrink-0 items-center gap-1 text-2xs font-medium text-primary">
                                <Sparkles className="size-2.5 shrink-0" aria-hidden="true" />
                                <span>{t("建议")}</span>
                              </span>
                            )}
                          </div>
                          <span className="min-w-0 break-words [overflow-wrap:anywhere] text-xs font-semibold leading-snug text-foreground">
                            <InlineCodeText text={opt.label} />
                          </span>
                          {opt.summary && (
                            <span className="min-w-0 break-words [overflow-wrap:anywhere] text-2xs leading-snug text-muted-foreground">
                              <InlineCodeText text={opt.summary} />
                            </span>
                          )}
                          {opt.tradeoff && (
                            <span className="min-w-0 break-words [overflow-wrap:anywhere] rounded bg-muted/50 px-1.5 py-1 text-2xs leading-snug text-foreground/80">
                              {t("权衡：")}
                              <InlineCodeText text={opt.tradeoff} />
                            </span>
                          )}
                        </button>
                      );
                    })}

                    <button
                      type="button"
                      role="radio"
                      aria-checked={customSelected}
                      disabled={disabled}
                      className={cn(
                        "four-agent-fork-option four-agent-fork-custom-option group flex min-w-0 flex-col gap-1 rounded-md border border-dashed px-2.5 py-2 text-left transition-[border-color,background-color,box-shadow] duration-150 outline-none focus-visible:ring-2 focus-visible:ring-ring sm:col-span-2",
                        disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer",
                        customSelected
                          ? "border-primary bg-primary/[0.06] ring-1 ring-primary"
                          : "border-border bg-background/70 hover:border-input hover:bg-accent/40",
                      )}
                      data-decision-id={fork.decision_id}
                      data-fork-option-id="custom"
                      data-selected={customSelected ? "true" : "false"}
                      onClick={() =>
                        onSelectForkOption(
                          fork.decision_id,
                          `${CUSTOM_FORK_PREFIX}${customText}`,
                        )
                      }
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          aria-hidden="true"
                          className={cn(
                            "inline-flex size-3.5 shrink-0 items-center justify-center rounded-full border",
                            customSelected
                              ? "border-primary bg-primary"
                              : "border-input bg-card",
                          )}
                        >
                          {customSelected && (
                            <span className="size-1.5 rounded-full bg-primary-foreground" />
                          )}
                        </span>
                        <span className="text-xs font-semibold text-foreground">
                          {t("自定义答案（Other）")}
                        </span>
                        <span className="text-2xs text-muted-foreground">
                          {t("以上选项都不满意？直接填写你的明确决定")}
                        </span>
                      </div>
                    </button>
                  </div>
                )}

                {customSelected && (
                  <input
                    type="text"
                    disabled={disabled}
                    className="four-agent-fork-custom-input h-8 w-full rounded-md border border-primary/50 bg-background px-2.5 text-xs text-foreground outline-none transition-colors placeholder:text-muted-foreground focus:border-primary focus:ring-2 focus:ring-ring/20"
                    data-decision-id={fork.decision_id}
                    value={customText}
                    placeholder={t("输入你对该分歧的明确裁决（如：必须登录后才能发布笔记）…")}
                    aria-label={t("自定义裁决：{topic}", { topic: fork.topic })}
                    onChange={(e) =>
                      onSelectForkOption(
                        fork.decision_id,
                        `${CUSTOM_FORK_PREFIX}${e.currentTarget.value}`,
                      )
                    }
                  />
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

import { ArrowRight, ChevronDown, ChevronUp, FileCode2, Sparkles, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type {
  AmbiguityItem,
  ApprovalReview,
  GoalSpec,
  ReviewEntry,
  ReviewSection,
  RunProjection,
  UnresolvedBlockerInfo,
} from "../api/types";
import { useT } from "../i18n";
import { localizedTable } from "../i18n/localized";
import {
  describeSpecNextStep,
  groupGoalSpecReview,
  isEmptyComparisonGap,
  scrollToFirstBlocker,
  type EditorialRequirement,
} from "../lib/goalSpecGuide";
import { APPROVAL_BUTTONS, type Variant } from "../lib/labels";
import { waitingForFullReview } from "../lib/workflowCatalog";
import type { ApprovalOrigin, Workbench } from "../state/workbench";
import { DiscussionReview } from "./DiscussionReview";
import { RequirementComparison } from "./RequirementComparison";
import { RequirementQuality } from "./RequirementQuality";
import { Badge } from "./ui";

const CHANGE_LABELS: Record<string, [string, Variant]> = localizedTable({
  changed: ["变更", "warn"],
  added: ["新增", "ok"],
  removed: ["移除", "warn"],
  affected: ["需复核", "warn"],
});

type SectionAnchorId = "goalspec-goal" | "goalspec-decisions" | "goalspec-requirements" | "goalspec-out-of-scope";

function QuietOriginButton({
  pointer,
  baseline,
  entryName,
  onLocate,
}: {
  pointer: string;
  baseline: boolean;
  entryName: string;
  onLocate: (ref: string, baseline: boolean) => void;
}) {
  const t = useT();
  const label = baseline
    ? t("定位 上次批准的 {name}", { name: entryName })
    : t("定位 {name}", { name: entryName });
  return (
    <button
      type="button"
      className="goalspec-origin-btn"
      data-review-ref={pointer}
      data-review-old-ref={baseline ? "" : undefined}
      aria-label={label}
      title={label}
      onClick={() => onLocate(pointer, baseline)}
    >
      <FileCode2 size={13} aria-hidden="true" />
    </button>
  );
}

function ChangePill({ change }: { change?: ReviewEntry["change"] }) {
  const status = change ? CHANGE_LABELS[change] : null;
  if (!status) return null;
  return <Badge variant={status[1]}>{status[0]}</Badge>;
}

function OriginPanel({ origin }: { origin: ApprovalOrigin | undefined }) {
  const t = useT();
  return (
    <div className="approval-origin" hidden={!origin}>
      {origin ? (
        <>
          <code tabIndex={-1}>{origin.ref}</code>
          <p>{origin.text}</p>
          {origin.source ? <p>{t("规格引用 · {source}", { source: origin.source })}</p> : null}
        </>
      ) : null}
    </div>
  );
}

function CriterionRow({
  criterion,
  index,
  onLocate,
}: {
  criterion: ReviewEntry;
  index: number;
  onLocate: (ref: string, baseline: boolean) => void;
}) {
  const t = useT();
  const entryName = criterion.label || t("条件 {index}", { index: index + 1 });
  return (
    <li className="goalspec-criterion-row">
      <span className="goalspec-criterion-index">{`${index + 1}.`}</span>
      <div className="goalspec-criterion-body">
        <ChangePill change={criterion.change} />
        {criterion.previous ? (
          <div className="goalspec-diff-prev">
            <small>{t("上次批准")}</small>{" "}
            <span>{criterion.previous.text}</span>
            <QuietOriginButton
              pointer={criterion.previous.ref}
              baseline
              entryName={entryName}
              onLocate={onLocate}
            />
          </div>
        ) : null}
        <span className="goalspec-criterion-text">{criterion.text}</span>
      </div>
      {criterion.related ? null : (
        <QuietOriginButton
          pointer={criterion.ref}
          baseline={criterion.change === "removed"}
          entryName={entryName}
          onLocate={onLocate}
        />
      )}
    </li>
  );
}

function RequirementEditorialCard({
  req,
  onLocate,
}: {
  req: EditorialRequirement;
  onLocate: (ref: string, baseline: boolean) => void;
}) {
  const t = useT();
  const hasCriterionDiff = req.criteria.some((item) => Boolean(item.change || item.previous));
  const collapsible = req.criteria.length > 1 && !hasCriterionDiff;
  const [expanded, setExpanded] = useState(false);
  const firstCriterion = req.criteria[0];

  return (
    <article className="goalspec-req-card" data-req-id={req.id}>
      <div className="goalspec-req-head">
        <div className="goalspec-req-heading">
          <Badge>{req.id}</Badge>
          <ChangePill change={req.entry?.change} />
          {req.title ? <strong className="goalspec-req-title">{req.title}</strong> : null}
        </div>
        {req.entry && !req.entry.related ? (
          <QuietOriginButton
            pointer={req.entry.ref}
            baseline={req.entry.change === "removed"}
            entryName={req.id}
            onLocate={onLocate}
          />
        ) : null}
      </div>

      {req.entry?.previous ? (
        <div className="goalspec-diff-prev">
          <small>{t("上次批准")}</small>{" "}
          <span>{req.entry.previous.text}</span>
          <QuietOriginButton
            pointer={req.entry.previous.ref}
            baseline
            entryName={req.id}
            onLocate={onLocate}
          />
        </div>
      ) : null}

      {req.detail ? <p className="goalspec-req-desc">{req.detail}</p> : null}

      {req.criteria.length > 0 ? (
        <div className="goalspec-criteria-box" data-expanded={expanded || !collapsible ? "true" : "false"}>
          {collapsible && !expanded ? (
            <div className="goalspec-criteria-preview">
              <span className="goalspec-criteria-count">
                {t("{count} 条验收", { count: req.criteria.length })}
              </span>
              <span className="goalspec-criteria-snippet">{firstCriterion.text}</span>
              <button
                type="button"
                className="goalspec-criteria-toggle"
                aria-expanded="false"
                onClick={() => setExpanded(true)}
              >
                <span>{t("展开全部")}</span>
                <ChevronDown size={14} aria-hidden="true" />
              </button>
            </div>
          ) : (
            <>
              {collapsible ? (
                <div className="goalspec-criteria-bar">
                  <span className="goalspec-criteria-count">
                    {t("{count} 条验收", { count: req.criteria.length })}
                  </span>
                  <button
                    type="button"
                    className="goalspec-criteria-toggle"
                    aria-expanded="true"
                    onClick={() => setExpanded(false)}
                  >
                    <span>{t("收起验收")}</span>
                    <ChevronUp size={14} aria-hidden="true" />
                  </button>
                </div>
              ) : null}
              <ul className="goalspec-criteria-list">
                {req.criteria.map((criterion, index) => (
                  <CriterionRow
                    key={`${criterion.ref}-${index}`}
                    criterion={criterion}
                    index={index}
                    onLocate={onLocate}
                  />
                ))}
              </ul>
            </>
          )}
        </div>
      ) : null}
    </article>
  );
}

function UnchangedSectionList({
  sections,
  onLocate,
}: {
  sections: ReviewSection[];
  onLocate: (ref: string, baseline: boolean) => void;
}) {
  return (
    <div className="goalspec-extra-sections">
      {sections.map(({ title, entries, empty_text }, sectionIndex) => (
        <section className="goalspec-extra-section" key={`${title}-${sectionIndex}`}>
          <h4>{title}</h4>
          <ul className="spec-list">
            {entries.length ? (
              entries.map((entry, index) => (
                <li key={`${entry.ref}-${index}`} className="goalspec-extra-row">
                  <span>
                    {entry.label ? (
                      <>
                        <strong>{entry.label}</strong>{" "}
                      </>
                    ) : null}
                    {entry.text}
                  </span>
                  {entry.related ? null : (
                    <QuietOriginButton
                      pointer={entry.ref}
                      baseline={entry.change === "removed"}
                      entryName={entry.label || title}
                      onLocate={onLocate}
                    />
                  )}
                </li>
              ))
            ) : (
              <li>{empty_text}</li>
            )}
          </ul>
        </section>
      ))}
    </div>
  );
}

export function GoalSpecEditorialReview({
  workbench,
  review,
  spec,
  origin,
  projection,
  onLocate,
  onApprove,
  onRequestRevision,
  disabled = false,
}: {
  workbench?: Workbench;
  review: ApprovalReview;
  spec: GoalSpec;
  origin: ApprovalOrigin | undefined;
  projection?: RunProjection | null;
  onLocate: (ref: string, baseline: boolean) => void;
  onApprove: () => void;
  onRequestRevision: (feedback: string) => void;
  disabled?: boolean;
}) {
  const t = useT();
  const [revisionOpen, setRevisionOpen] = useState(false);
  const [revisionFeedback, setRevisionFeedback] = useState("");
  const revisionInput = useRef<HTMLTextAreaElement>(null);

  const addFeedback = (text: string) => {
    setRevisionFeedback((previous) => (previous ? `${previous}\n${text}` : text));
    setRevisionOpen(true);
    requestAnimationFrame(() => revisionInput.current?.focus());
  };

  const model = useMemo(() => groupGoalSpecReview(review, spec), [review, spec]);
  const blockers: AmbiguityItem[] = useMemo(
    () => (spec.open_ambiguities || []).filter((amb) => amb && amb.blocking && !(amb.answer || "").trim()),
    [spec],
  );
  const structuredBlockers: UnresolvedBlockerInfo[] = useMemo(() => {
    const byId = new Map<string, UnresolvedBlockerInfo>();
    for (const item of workbench?.state.specGateBlockers ?? []) {
      byId.set(item.decision_id, item);
    }
    for (const item of projection?.unresolved_blockers ?? []) {
      if (!byId.has(item.decision_id)) byId.set(item.decision_id, item);
    }
    for (const amb of blockers) {
      if (!byId.has(amb.id)) {
        byId.set(amb.id, {
          decision_id: amb.id,
          topic: amb.question,
          default_assumption: amb.default_assumption ?? amb.options?.[0] ?? null,
          impact: amb.impact || "",
        });
      }
    }
    return Array.from(byId.values());
  }, [blockers, projection?.unresolved_blockers, workbench?.state.specGateBlockers]);
  const handleAcceptRiskAndRun = () => {
    if (workbench) {
      void workbench.approveSpecAcceptRisk();
      return;
    }
    onApprove();
  };
  const nextStepCopy = useMemo(() => describeSpecNextStep(projection, t), [projection, t]);
  const showComparisonGap = !isEmptyComparisonGap(review.comparison_gap);
  const unchanged = (review.unchanged_sections || []).filter(
    (section) => section.entries.length || section.empty_text,
  );
  const baseline = review.baseline;
  const button = APPROVAL_BUTTONS.approve_spec;

  const awaitingResynthesis = Boolean(projection?.pending_resynthesis);
  const awaitingReview = waitingForFullReview(projection);
  const approveDisabled = disabled || awaitingResynthesis || awaitingReview;

  const decisionCount = blockers.length + model.highImpactAssumptions.length;
  const hasDecisionsSection =
    blockers.length > 0 || model.highImpactAssumptions.length > 0 || model.routineAssumptions.length > 0;
  const hasOutOfScope = model.outOfScope.length > 0 || Boolean(model.outOfScopeEmptyText);

  const anchors = useMemo(() => {
    const list: { id: SectionAnchorId; label: string }[] = [
      { id: "goalspec-goal", label: t("目标") },
    ];
    if (hasDecisionsSection) {
      list.push({
        id: "goalspec-decisions",
        label: decisionCount > 0 ? t("待拍板 ({count})", { count: decisionCount }) : t("假设"),
      });
    }
    if (model.requirements.length > 0) {
      list.push({
        id: "goalspec-requirements",
        label: t("需求 ({count})", { count: model.requirements.length }),
      });
    }
    if (hasOutOfScope) {
      list.push({
        id: "goalspec-out-of-scope",
        label: model.outOfScope.length
          ? t("排除项 ({count})", { count: model.outOfScope.length })
          : t("排除项"),
      });
    }
    return list;
  }, [decisionCount, hasDecisionsSection, hasOutOfScope, model.outOfScope.length, model.requirements.length, t]);

  const [activeAnchor, setActiveAnchor] = useState<SectionAnchorId>("goalspec-goal");

  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const elements = anchors
      .map((item) => document.getElementById(item.id))
      .filter((el): el is HTMLElement => el instanceof HTMLElement);
    if (!elements.length) return;
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((entry) => entry.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (visible[0]?.target.id) {
          setActiveAnchor(visible[0].target.id as SectionAnchorId);
        }
      },
      { rootMargin: "-15% 0px -65% 0px", threshold: 0.05 },
    );
    elements.forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  }, [anchors]);

  const jumpToAnchor = (id: SectionAnchorId) => {
    setActiveAnchor(id);
    document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const submitRevision = () => {
    const feedback = revisionFeedback.trim();
    if (!feedback) return;
    setRevisionOpen(false);
    setRevisionFeedback("");
    onRequestRevision(feedback);
  };

  const statusTone: Variant = awaitingResynthesis || awaitingReview
    ? "live"
    : blockers.length > 0
      ? "warn"
      : "ok";
  const statusCopy = awaitingResynthesis
    ? t("正在融合澄清并生成新版本")
    : awaitingReview
      ? t("等待多维评审完成")
      : blockers.length > 0
        ? t("有 {count} 项未决阻断项待拍板", { count: blockers.length })
        : t("无阻断项，可批准进入下一步");

  return (
    <article
      className="approval-review goalspec-editorial"
      data-review-action="approve_spec"
      aria-labelledby="review-approve_spec"
    >
      {/* Top lightweight orientation bar */}
      <header className="goalspec-guide-bar" data-goalspec-guide="true">
        <div className="goalspec-guide-primary">
          <h3 id="review-approve_spec" className="goalspec-title" tabIndex={-1}>
            {`GoalSpec${spec.version ? ` · v${spec.version}` : ""}`}
          </h3>
          <span className="goalspec-step-pill">{t("审阅需求规格")}</span>
          <Badge variant={statusTone}>{statusCopy}</Badge>
        </div>
        <p className="goalspec-next-step">
          <Sparkles size={13} aria-hidden="true" />
          <span>{nextStepCopy}</span>
        </p>
      </header>

      {showComparisonGap ? <p className="goalspec-gap-warning">{review.comparison_gap}</p> : null}

      {structuredBlockers.length > 0 && !awaitingResynthesis && !awaitingReview ? (
        <section
          className="goalspec-guardrail"
          data-testid="ariadne-blocker-guardrail"
          aria-label={t("规格门禁未决阻断项")}
        >
          <div className="goalspec-guardrail-head">
            <span className="goalspec-blockers-title">
              <TriangleAlert size={15} aria-hidden="true" />
              {t("当前卡在 {count} 项未决分歧，可先补答或直接按默认假设开跑", {
                count: structuredBlockers.length,
              })}
            </span>
            <span className="goalspec-guardrail-ids">
              {structuredBlockers.map((b) => b.decision_id).join(" · ")}
            </span>
          </div>
          <ul className="goalspec-blockers-list">
            {structuredBlockers.map((item) => (
              <li
                key={item.decision_id}
                className="goalspec-blocker-item"
                data-blocker-id={item.decision_id}
              >
                <div className="goalspec-blocker-copy">
                  <span className="goalspec-blocker-question">
                    <span className="goalspec-blocker-id-pill">{item.decision_id}</span>{" "}
                    {item.topic}
                  </span>
                  {item.default_assumption ? (
                    <span className="goalspec-blocker-impact">
                      {t("默认假设：{assumption}", { assumption: item.default_assumption })}
                    </span>
                  ) : item.impact ? (
                    <span className="goalspec-blocker-impact">{item.impact}</span>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
          <div className="goalspec-guardrail-actions">
            <button
              type="button"
              className="btn btn-primary"
              data-testid="ariadne-accept-risk-run-btn"
              disabled={approveDisabled}
              onClick={handleAcceptRiskAndRun}
            >
              {t("按当前规格与默认假设直接开跑")}
            </button>
            <button
              type="button"
              className="btn"
              data-testid="ariadne-focus-blockers-btn"
              onClick={() => scrollToFirstBlocker(structuredBlockers[0]?.decision_id)}
            >
              <span>{t("先补答这 {count} 项", { count: structuredBlockers.length })}</span>
              <ArrowRight size={14} aria-hidden="true" />
            </button>
          </div>
        </section>
      ) : null}

      {/* Compact auxiliary tools strip (no empty version diff bar) */}
      <div className="goalspec-tools-strip">
        {workbench && projection?.spec ? (
          <RequirementComparison workbench={workbench} run={projection} spec={projection.spec} />
        ) : null}
        <DiscussionReview
          key={review.target_hash}
          input={projection?.raw_input ?? ""}
          spec={spec}
          draft={revisionFeedback}
          disabled={approveDisabled}
          onAdd={addFeedback}
        />
        <RequirementQuality
          spec={spec}
          draft={revisionFeedback}
          disabled={approveDisabled}
          onAdd={addFeedback}
        />
      </div>

      {/* 1. Hero Goal */}
      {model.goalEntries.length > 0 ? (
        <section id="goalspec-goal" className="goalspec-section goalspec-hero">
          <div className="goalspec-section-head">
            <span className="goalspec-kicker">{t("核心目标")}</span>
          </div>
          {model.goalEntries.map((entry, index) => (
            <div className="goalspec-goal-item" key={`${entry.ref}-${index}`}>
              <div className="goalspec-goal-body">
                <ChangePill change={entry.change} />
                {entry.previous ? (
                  <div className="goalspec-diff-prev">
                    <small>{t("上次批准")}</small>{" "}
                    <span>{entry.previous.text}</span>
                    <QuietOriginButton
                      pointer={entry.previous.ref}
                      baseline
                      entryName={t("目标")}
                      onLocate={onLocate}
                    />
                  </div>
                ) : null}
                <p className="goalspec-goal-lead">{entry.text}</p>
              </div>
              {entry.related ? null : (
                <QuietOriginButton
                  pointer={entry.ref}
                  baseline={entry.change === "removed"}
                  entryName={t("目标")}
                  onLocate={onLocate}
                />
              )}
            </div>
          ))}
        </section>
      ) : baseline && !model.requirements.length && !model.highImpactAssumptions.length ? (
        <p className="goalspec-empty-note">{t("已核对的关键承诺一致。")}</p>
      ) : null}

      {/* 2. High-Impact Assumptions & Pending Decisions */}
      {hasDecisionsSection ? (
        <section id="goalspec-decisions" className="goalspec-section goalspec-decisions">
          <div className="goalspec-section-head">
            <span className="goalspec-kicker">
              {decisionCount > 0 ? t("待拍板与高影响假设") : t("规格假设")}
            </span>
            {decisionCount > 0 ? (
              <span className="goalspec-section-meta">
                {t("{count} 项需要重点留意", { count: decisionCount })}
              </span>
            ) : null}
          </div>

          {blockers.length > 0 ? (
            <div className="goalspec-blockers-box">
              <div className="goalspec-blockers-head">
                <span className="goalspec-blockers-title">
                  <TriangleAlert size={14} aria-hidden="true" />
                  {t("{count} 项未决阻断项", { count: blockers.length })}
                </span>
                <button
                  type="button"
                  className="goalspec-inline-jump"
                  onClick={() => scrollToFirstBlocker(blockers[0]?.id)}
                >
                  <span>{t("定位到拍板处")}</span>
                  <ArrowRight size={13} aria-hidden="true" />
                </button>
              </div>
              <ul className="goalspec-blockers-list">
                {blockers.map((amb) => (
                  <li key={amb.id} className="goalspec-blocker-item">
                    <div className="goalspec-blocker-copy">
                      <span className="goalspec-blocker-question">{amb.question}</span>
                      {amb.impact ? <span className="goalspec-blocker-impact">{amb.impact}</span> : null}
                    </div>
                    <button
                      type="button"
                      className="goalspec-inline-jump"
                      onClick={() => scrollToFirstBlocker(amb.id)}
                    >
                      {t("去拍板")}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {model.highImpactAssumptions.length > 0 ? (
            <ul className="goalspec-assumption-list">
              {model.highImpactAssumptions.map((entry, index) => (
                <li key={`${entry.ref}-${index}`} className="goalspec-assumption-card">
                  <div className="goalspec-assumption-body">
                    <div className="goalspec-assumption-tags">
                      <ChangePill change={entry.change} />
                      {entry.provenance === "agent_high_impact" ? (
                        <Badge variant="warn">{t("Agent 补充 · 高影响")}</Badge>
                      ) : null}
                    </div>
                    {entry.previous ? (
                      <div className="goalspec-diff-prev">
                        <small>{t("上次批准")}</small>{" "}
                        <span>{entry.previous.text}</span>
                        <QuietOriginButton
                          pointer={entry.previous.ref}
                          baseline
                          entryName={t("假设 {index}", { index: index + 1 })}
                          onLocate={onLocate}
                        />
                      </div>
                    ) : null}
                    <p className="goalspec-assumption-text">{entry.text}</p>
                  </div>
                  {entry.related ? null : (
                    <QuietOriginButton
                      pointer={entry.ref}
                      baseline={entry.change === "removed"}
                      entryName={t("假设 {index}", { index: index + 1 })}
                      onLocate={onLocate}
                    />
                  )}
                </li>
              ))}
            </ul>
          ) : null}

          {model.routineAssumptions.length > 0 ? (
            <details className="goalspec-routine-details">
              <summary>
                {t("展开其余 {count} 条常规假设", { count: model.routineAssumptions.length })}
              </summary>
              <ul className="goalspec-routine-list">
                {model.routineAssumptions.map((entry, index) => (
                  <li key={`${entry.ref}-${index}`} className="goalspec-routine-row">
                    <span>{entry.text}</span>
                    {entry.related ? null : (
                      <QuietOriginButton
                        pointer={entry.ref}
                        baseline={entry.change === "removed"}
                        entryName={t("常规假设 {index}", { index: index + 1 })}
                        onLocate={onLocate}
                      />
                    )}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </section>
      ) : null}

      {/* 3. Unified Requirements + Acceptance Criteria */}
      {model.requirements.length > 0 ? (
        <section id="goalspec-requirements" className="goalspec-section">
          <div className="goalspec-section-head">
            <span className="goalspec-kicker">
              {t("需求与验收 ({count})", { count: model.requirements.length })}
            </span>
            <span className="goalspec-section-meta">
              {t("每项需求已与自身验收条件合并，按需展开细则")}
            </span>
          </div>
          <div className="goalspec-req-list">
            {model.requirements.map((req) => (
              <RequirementEditorialCard key={req.key} req={req} onLocate={onLocate} />
            ))}
          </div>
        </section>
      ) : null}

      {/* 4. Lightweight 2-column Out-of-Scope */}
      {hasOutOfScope ? (
        <section id="goalspec-out-of-scope" className="goalspec-section goalspec-oos">
          <div className="goalspec-section-head">
            <span className="goalspec-kicker">
              {model.outOfScope.length
                ? t("排除项 · 本期不做 ({count})", { count: model.outOfScope.length })
                : t("排除项 · 本期不做")}
            </span>
          </div>
          {model.outOfScope.length > 0 ? (
            <ul className="goalspec-oos-grid">
              {model.outOfScope.map((entry, index) => (
                <li key={`${entry.ref}-${index}`} className="goalspec-oos-item">
                  <span className="goalspec-oos-dash" aria-hidden="true">—</span>
                  <span className="goalspec-oos-text">
                    <ChangePill change={entry.change} />
                    {entry.text}
                  </span>
                  {entry.related ? null : (
                    <QuietOriginButton
                      pointer={entry.ref}
                      baseline={entry.change === "removed"}
                      entryName={t("排除项 {index}", { index: index + 1 })}
                      onLocate={onLocate}
                    />
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="goalspec-empty-note">{model.outOfScopeEmptyText}</p>
          )}
        </section>
      ) : null}

      {/* Any extra non-standard sections (e.g. expanded legacy candidate metadata) */}
      {model.extraSections.length > 0 ? (
        <UnchangedSectionList sections={model.extraSections} onLocate={onLocate} />
      ) : null}

      {unchanged.length > 0 ? (
        <details className="goalspec-secondary-disclosure" data-review-disclosure="unchanged">
          <summary>{t("查看已确认未变的条目")}</summary>
          <UnchangedSectionList sections={unchanged} onLocate={onLocate} />
        </details>
      ) : null}

      {/* Raw JSON & origin inspector tucked cleanly below editorial content */}
      <div className="goalspec-raw-disclosures">
        <details data-review-disclosure="candidate">
          <summary>{t("查看完整 {title}", { title: "GoalSpec" })}</summary>
          <OriginPanel origin={origin?.version === "candidate" ? origin : undefined} />
          <pre tabIndex={0}>{JSON.stringify(spec, null, 2)}</pre>
        </details>
        {baseline ? (
          <details data-review-disclosure="baseline" data-review-baseline="">
            <summary>{t("查看上次批准的 {title}", { title: "GoalSpec" })}</summary>
            <OriginPanel origin={origin?.version === "baseline" ? origin : undefined} />
            <pre tabIndex={0}>{JSON.stringify(baseline, null, 2)}</pre>
          </details>
        ) : null}
      </div>

      {/* Sticky Bottom Decision Bar + Section Anchor Nav */}
      <footer className="goalspec-sticky-bar" data-goalspec-sticky-bar="true">
        {revisionOpen ? (
          <div className="approval-revise goalspec-revise-box" data-revise-panel="approve_spec">
            <textarea
              ref={revisionInput}
              className="field"
              id="revision-feedback-approve_spec"
              rows={3}
              value={revisionFeedback}
              placeholder={t("描述需要修订的需求、边界或验收标准…")}
              onChange={(event) => setRevisionFeedback(event.target.value)}
            />
            <div className="goalspec-revise-actions">
              <button
                type="button"
                className="btn"
                onClick={() => setRevisionOpen(false)}
              >
                {t("取消")}
              </button>
              <button
                type="button"
                className="btn btn-primary"
                data-revise-submit="approve_spec"
                disabled={disabled || !revisionFeedback.trim()}
                onClick={submitRevision}
              >
                {t("提交修订意见")}
              </button>
            </div>
          </div>
        ) : null}

        <nav className="goalspec-anchor-nav" aria-label={t("规格目录导航")}>
          {anchors.map((anchor) => (
            <button
              key={anchor.id}
              type="button"
              className="goalspec-anchor-pill"
              data-active={activeAnchor === anchor.id ? "true" : "false"}
              aria-current={activeAnchor === anchor.id ? "location" : undefined}
              onClick={() => jumpToAnchor(anchor.id)}
            >
              {anchor.label}
            </button>
          ))}
        </nav>

        <div className="goalspec-sticky-actions">
          <button
            type="button"
            className="btn"
            data-revise-toggle="approve_spec"
            aria-expanded={revisionOpen}
            disabled={disabled}
            onClick={() => {
              setRevisionOpen((open) => {
                const next = !open;
                if (next) requestAnimationFrame(() => revisionInput.current?.focus());
                return next;
              });
            }}
          >
            {t("提修改意见")}
          </button>

          {structuredBlockers.length > 0 && !awaitingResynthesis && !awaitingReview ? (
            <>
              <button
                type="button"
                className="btn btn-primary"
                id={button.id}
                data-approve="approve_spec"
                disabled={approveDisabled}
                onClick={handleAcceptRiskAndRun}
              >
                {t("按当前规格与默认假设直接开跑")}
              </button>
              <button
                type="button"
                className="btn"
                data-goalspec-jump-blockers="true"
                onClick={() => scrollToFirstBlocker(structuredBlockers[0]?.decision_id)}
              >
                <span>{t("先补答这 {count} 项", { count: structuredBlockers.length })}</span>
                <ArrowRight size={14} aria-hidden="true" />
              </button>
            </>
          ) : (
            <button
              type="button"
              className="btn btn-primary"
              id={button.id}
              data-approve="approve_spec"
              disabled={approveDisabled}
              onClick={onApprove}
            >
              {awaitingResynthesis
                ? t("等待需求融合完成…")
                : awaitingReview
                  ? t("多维评审完成后可批准")
                  : t("批准规格 · 进入下一步")}
            </button>
          )}
        </div>
      </footer>
    </article>
  );
}

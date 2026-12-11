import { useEffect, useState } from "react";

import type {
  AmbiguityItem, CritiqueNote, DeliberationChoice,
  DeliberationStage1View, DissentDisposition, GoalSpec,
} from "../api/types";
import { useT } from "../i18n";
import type { Workbench } from "../state/workbench";
import { CompactItemActions } from "./DeliberationActions";
import { Stage1RequirementsBoard } from "./Stage1RequirementsBoard";
import { Badge } from "./ui";

const PERSPECTIVE_META: Record<string, { label: string; cls: string }> = {
  product: { label: "产品评审 Agent", cls: "delib-role-product" },
  engineering: { label: "工程评审 Agent", cls: "delib-role-engineering" },
  qa: { label: "QA 验收 Agent", cls: "delib-role-qa" },
};

function inferChoiceMeta(choiceId: string): { label: string; cls: string } {
  const u = choiceId.toUpperCase();
  if (u.includes("SCOPE") || u.includes("PROD")) return PERSPECTIVE_META.product;
  if (u.includes("ENG") || u.includes("TECH") || u.includes("CONFLICT")) return PERSPECTIVE_META.engineering;
  if (u.includes("QA") || u.includes("TEST") || u.includes("AC")) return PERSPECTIVE_META.qa;
  return { label: "三视角汇总 Agent", cls: "delib-role-product" };
}

function normQ(text: string): string {
  return text.toLowerCase().replace(/[\s\p{P}\p{S}]+/gu, "");
}

function matchAmbiguity(choice: DeliberationChoice, ambs: AmbiguityItem[]): AmbiguityItem | undefined {
  const q = normQ(choice.question);
  if (q) {
    const hit = ambs.find((a) => normQ(a.question) === q);
    if (hit) return hit;
  }
  return ambs.find((a) => a.id === choice.choice_id);
}

function resolveClauseRefs(refs: readonly string[] | undefined, spec: GoalSpec | null | undefined) {
  if (!refs?.length || !spec) return [];
  const map = new Map<string, { label: string; text: string }>();
  for (const req of spec.requirements || []) {
    map.set(req.id.toUpperCase(), { label: req.id, text: `${req.actor ? `[${req.actor}] ` : ""}${req.description}` });
    for (const ac of req.ears_criteria || []) {
      map.set(ac.id.toUpperCase(), { label: `${ac.id} (${req.id})`, text: `${ac.condition ? `当 ${ac.condition} 时，` : ""}${ac.outcome}` });
    }
  }
  const out: { ref: string; label: string; text: string }[] = [];
  const seen = new Set<string>();
  for (const raw of refs) {
    const clean = raw.trim();
    const key = clean.toUpperCase();
    if (!clean || seen.has(key)) continue;
    seen.add(key);
    const hit = map.get(key);
    if (hit) out.push({ ref: clean, ...hit });
    else if (clean.toLowerCase() === "goal" && spec.goal) out.push({ ref: clean, label: "Goal", text: spec.goal });
    else if (clean.toLowerCase() === "constraints" && (spec.constraints || []).length)
      out.push({ ref: clean, label: "Constraints", text: (spec.constraints || []).join("；") });
    else if (clean.toLowerCase() === "out_of_scope" && (spec.out_of_scope || []).length)
      out.push({ ref: clean, label: "Out of Scope", text: (spec.out_of_scope || []).join("；") });
  }
  return out;
}

function EvidenceClauseRefs({ refs, spec }: { refs: readonly string[] | undefined; spec: GoalSpec | null | undefined }) {
  const t = useT();
  const list = refs || [];
  if (!list.length) return null;
  const matched = resolveClauseRefs(list, spec);
  if (!matched.length) return <p className="delib-mono">{list.join(" · ")}</p>;
  return (
    <details className="delib-clause-trace">
      <summary>
        <span>{t("引用条款溯源 ({count})", { count: matched.length })}</span>
        <span className="delib-mono">{list.join(" · ")}</span>
      </summary>
      <ul className="delib-list">
        {matched.map((item) => (
          <li key={item.ref}><span className="delib-mono">{item.label}</span> · {item.text}</li>
        ))}
      </ul>
    </details>
  );
}

function Stage1ChoiceCard({ choice, ambiguity, targetLabel, disabled, onConfirm }: {
  choice: DeliberationChoice; ambiguity?: AmbiguityItem; targetLabel: string;
  disabled: boolean; onConfirm: (answer: string) => Promise<void>;
}) {
  const t = useT();
  const opts = (choice.options || []).length ? choice.options || [] : ambiguity?.options || [];
  const [value, setValue] = useState(ambiguity?.answer || choice.recommended_default || "");
  useEffect(() => {
    if (ambiguity?.answer !== undefined && ambiguity.answer !== null) {
      setValue(ambiguity.answer);
    }
  }, [ambiguity?.answer]);
  const answered = Boolean(ambiguity?.answer?.trim());
  const meta = inferChoiceMeta(choice.choice_id);

  return (
    <article className={`delib-card delib-attributed ${meta.cls}`} data-choice-id={choice.choice_id}>
      <div className="delib-attr-bar">
        <Badge variant="live">{t(meta.label)}</Badge>
        <span className="delib-attr-verb">{t("提问 →")}</span>
        <span className="delib-attr-target">{targetLabel}</span>
      </div>
      <div className="delib-row">
        <Badge variant={answered ? "ok" : choice.blocking ? "warn" : "muted"}>{choice.choice_id}</Badge>
        <strong className="delib-subhead">{choice.question}</strong>
        {answered && ambiguity?.answer ? <Badge variant="ok">{t("✓ 已选定：{answer}", { answer: ambiguity.answer })}</Badge> : null}
      </div>
      {choice.why_it_matters ? <p className="card-note">{choice.why_it_matters}</p> : null}
      {opts.length ? (
        <div className="clarify-options">
          {opts.map((opt) => (
            <button key={opt} type="button" className="lane-chip clarify-chip" disabled={disabled}
              aria-pressed={value.trim() === opt ? "true" : "false"} onClick={() => setValue(opt)}>{opt}</button>
          ))}
        </div>
      ) : null}
      <div className="delib-row">
        <input type="text" className="field delib-grow" value={value} disabled={disabled}
          placeholder={t("点选上方方案或输入自定义选择…")} onChange={(e) => setValue(e.target.value)} />
        <button type="button" className="btn btn-primary delib-btn-sm" disabled={disabled || !value.trim()}
          onClick={() => void onConfirm(value.trim())}>{answered ? t("更新选择") : t("确认选择")}</button>
      </div>
    </article>
  );
}

export function Stage1DeliberationPanel({ stage1, spec, hasStage2, busy, runAction, workbench }: {
  stage1: DeliberationStage1View; spec: GoalSpec | null | undefined; hasStage2: boolean;
  busy: boolean; runAction: (fn: () => Promise<void>) => Promise<void>; workbench: Workbench;
}) {
  const t = useT();
  const openAmbs = spec?.open_ambiguities || [];
  const notes: CritiqueNote[] = stage1.merged_notes || [];
  const rawChoices = stage1.choices || [];
  const matchedIds = new Set(rawChoices.map((ch) => matchAmbiguity(ch, openAmbs)?.id).filter((id): id is string => Boolean(id)));
  const extraChoices: DeliberationChoice[] = openAmbs
    .filter((a) => a.blocking && !matchedIds.has(a.id))
    .map((a) => ({
      choice_id: a.id, question: a.question, options: a.options || [],
      why_it_matters: a.impact || "", recommended_default: a.default_assumption || null, blocking: a.blocking,
    }));
  const choices = [...rawChoices, ...extraChoices];
  const conflicts = stage1.code_conflicts || [];
  const reqOptions = stage1.requirement_options || [];
  const hasReqProposals = reqOptions.length > 0;
  const reqPhase = stage1.phase || "legacy";
  const adaptiveMode = stage1.adaptive_mode || "";
  const adaptiveReason = stage1.adaptive_reason || "";
  const reverifyResults = stage1.reverify_results || [];
  const specChangeSummary = stage1.spec_change_summary || [];
  const unresolvedCount = (stage1.unresolved_blocking_ids || []).length;
  const targetLabel = spec ? t("需求规格 GoalSpec v{ver}", { ver: spec.version }) : t("当前需求规格 GoalSpec");

  const [tab, setTab] = useState<"proposals" | "choices" | "notes" | "conflicts">(
    reqPhase === "proposal_selection" && hasReqProposals
      ? "proposals"
      : choices.length
        ? "choices"
        : notes.length
          ? "notes"
          : hasReqProposals
            ? "proposals"
            : "conflicts",
  );
  useEffect(() => {
    if (reqPhase === "proposal_selection" && hasReqProposals) {
      setTab("proposals");
    } else if (reqPhase === "selected_critique" && tab === "proposals") {
      setTab(choices.length ? "choices" : "notes");
    }
  }, [reqPhase, hasReqProposals, choices.length]);
  const [choiceFilter, setChoiceFilter] = useState<"all" | "pending" | "answered">("all");
  const [noteFilter, setNoteFilter] = useState("blocking");

  const answeredCount = choices.filter((ch) => Boolean(matchAmbiguity(ch, openAmbs)?.answer?.trim())).length;
  const unansweredChoices = choices.filter((ch) => !matchAmbiguity(ch, openAmbs)?.answer?.trim());
  const blockingNotes = notes.filter((n) => n.severity === "blocking");
  const unresolvedBlocking = blockingNotes.filter((n) => !n.resolved);
  const activeNoteFilter = noteFilter === "blocking" && !blockingNotes.length ? "all" : noteFilter;
  const filteredChoices = choices.filter((ch) => {
    const done = Boolean(matchAmbiguity(ch, openAmbs)?.answer?.trim());
    return choiceFilter === "pending" ? !done : choiceFilter === "answered" ? done : true;
  });
  const filteredNotes = notes.filter((n) =>
    activeNoteFilter === "all" ? true : activeNoteFilter === "blocking" ? n.severity === "blocking" : n.perspective === activeNoteFilter,
  );

  const acceptAllDefaults = () => {
    const answers: Record<string, string> = {};
    const extra: string[] = [];
    for (const ch of unansweredChoices) {
      const m = matchAmbiguity(ch, openAmbs);
      const val = ch.recommended_default || m?.default_assumption || ch.options?.[0] || "";
      if (!val) continue;
      if (m) answers[m.id] = val; else extra.push(`${ch.question}：${val}`);
    }
    if (!Object.keys(answers).length && !extra.length) return;
    void runAction(() => workbench.submitClarify(answers, extra.join("\n")));
  };
  const batchDispose = (disposition: DissentDisposition) => {
    if (!unresolvedBlocking.length) return;
    void runAction(() => workbench.disposeDissent(unresolvedBlocking.map((n) => ({ note_id: n.id, disposition, reason: "" }))));
  };

  const renderNoteCard = (note: CritiqueNote) => {
    const meta = PERSPECTIVE_META[note.perspective] || { label: note.perspective, cls: "delib-role-product" };
    const refHint = (note.evidence_refs || []).slice(0, 3).join(" · ");
    return (
      <article className={`delib-card delib-attributed ${meta.cls}`} key={note.id} data-note-id={note.id}>
        <div className="delib-attr-bar">
          <Badge variant="live">{t(meta.label)}</Badge>
          <span className="delib-attr-verb">{t("挑刺 →")}</span>
          <span className="delib-attr-target">{targetLabel}{refHint ? `（${refHint}）` : ""}</span>
        </div>
        <div className="delib-row">
          <Badge variant={note.severity === "blocking" ? "bad" : "warn"}>
            {note.severity === "blocking" ? t("阻断") : t("提示")}
          </Badge>
          <span className="delib-mono">{note.id}</span>
        </div>
        <p className="delib-body">{note.summary}</p>
        <EvidenceClauseRefs refs={note.evidence_refs} spec={spec} />
        <CompactItemActions resolved={note.resolved} resolutionNote={note.resolution_note}
          repairLabel={t("追问修订")} repairPlaceholder={t("输入要融合到 GoalSpec 的补充约束…")} disabled={busy}
          onDispose={(disposition, reason) => runAction(() => workbench.disposeDissent([{ note_id: note.id, disposition, reason }]))}
          onRepair={(msg) => runAction(() => workbench.askAndRepair("align_deliberation", note.id, msg))} />
      </article>
    );
  };

  const stillOpenReverify = reverifyResults.filter((r) => r.verdict === "still_open").length;
  const body = (
    <div className="delib-col">
      {reverifyResults.length || specChangeSummary.length ? (
        <section className="delib-decision-panel delib-col" id="delib-stage1-reverify">
          <div className="delib-row-between">
            <strong className="delib-subhead">
              {spec
                ? t("闭环复验与改写成效（GoalSpec v{ver}）", { ver: spec.version })
                : t("闭环复验与改写成效")}
            </strong>
            <Badge variant={stillOpenReverify > 0 ? "warn" : "ok"}>
              {stillOpenReverify > 0
                ? t("⚠ {count} 项复核仍需关注", { count: stillOpenReverify })
                : t("✓ 采纳阻断项均已复核闭合")}
            </Badge>
          </div>
          {reverifyResults.length ? (
            <ul className="delib-list">
              {reverifyResults.map((rv) => (
                <li key={rv.note_id}>
                  <span className="delib-mono">{rv.note_id}</span> [
                  {rv.verdict === "resolved" ? t("已消除") : t("仍需关注")}] {rv.explanation}
                </li>
              ))}
            </ul>
          ) : null}
          {specChangeSummary.length ? (
            <ul className="delib-list">
              {specChangeSummary.map((line, i) => (
                <li key={i}>{line}</li>
              ))}
            </ul>
          ) : null}
        </section>
      ) : null}

      <div className="delib-row" role="tablist" aria-label={t("Stage 1 分区")}>
        {hasReqProposals ? (
          <button type="button" role="tab" aria-selected={tab === "proposals"} className="lane-chip"
            aria-pressed={tab === "proposals"} onClick={() => setTab("proposals")}>
            {t("需求方案对照与融合 ({count})", { count: reqOptions.length })}
          </button>
        ) : null}
        {choices.length ? (
          <button type="button" role="tab" aria-selected={tab === "choices"} className="lane-chip"
            aria-pressed={tab === "choices"} onClick={() => setTab("choices")}>
            {t("待拍板选择题 ({done}/{total})", { done: answeredCount, total: choices.length })}
          </button>
        ) : null}
        <button type="button" role="tab" aria-selected={tab === "notes"} className="lane-chip"
          aria-pressed={tab === "notes"} onClick={() => setTab("notes")}>
          {t("三视角评审意见 ({count})", { count: notes.length })}
        </button>
        {conflicts.length ? (
          <button type="button" role="tab" aria-selected={tab === "conflicts"} className="lane-chip"
            aria-pressed={tab === "conflicts"} onClick={() => setTab("conflicts")}>
            {t("代码冲突 ({count})", { count: conflicts.length })}
          </button>
        ) : null}
      </div>

      {tab === "proposals" && hasReqProposals ? (
        <Stage1RequirementsBoard
          brief={stage1.requirement_brief || ""}
          options={reqOptions}
          divergences={stage1.requirement_divergences || []}
          consensusPoints={stage1.consensus_points || []}
          rebuttalExchanges={stage1.rebuttal_exchanges || []}
          selection={stage1.requirement_selection || null}
          busy={busy}
          onSelectAndSynthesize={(oid, hlIds, extraPts, instr) =>
            runAction(() => workbench.selectRequirementOption(oid, hlIds, extraPts, instr))
          }
          onAddRequirementOption={(c) => runAction(() => workbench.addRequirementOption(c))}
        />
      ) : null}

      {tab === "choices" && choices.length ? (
        <div className="delib-col" id="delib-stage1-choices">
          <div className="delib-row">
            {([
              ["all", t("全部 ({count})", { count: choices.length })],
              ["pending", t("待选定 ({count})", { count: choices.length - answeredCount })],
              ["answered", t("已选定 ({count})", { count: answeredCount })],
            ] as const).map(([key, label]) => (
              <button key={key} type="button" className="lane-chip delib-chip-sm"
                aria-pressed={choiceFilter === key} onClick={() => setChoiceFilter(key)}>{label}</button>
            ))}
            {unansweredChoices.length > 0 ? (
              <button type="button" className="btn btn-primary delib-btn-sm" disabled={busy} onClick={acceptAllDefaults}>
                {t("一键采用剩余 {count} 题推荐默认", { count: unansweredChoices.length })}
              </button>
            ) : null}
          </div>
          <div className="delib-grid">
            {filteredChoices.map((ch, idx) => {
              const amb = matchAmbiguity(ch, openAmbs);
              return (
                <Stage1ChoiceCard key={`${ch.choice_id}-${idx}`} choice={ch} ambiguity={amb}
                  targetLabel={targetLabel} disabled={busy}
                  onConfirm={(ans) => runAction(() => amb
                    ? workbench.submitClarify({ [amb.id]: ans }, "")
                    : workbench.submitClarify({}, `${ch.question}：${ans}`))} />
              );
            })}
          </div>
        </div>
      ) : null}

      {tab === "notes" ? (
        notes.length ? (
          <div className="delib-col">
            <div className="delib-row">
              {[
                ["blocking", t("仅看阻断 ({count})", { count: blockingNotes.length })],
                ["all", t("全部 ({count})", { count: notes.length })],
                ["product", t("产品视角")],
                ["engineering", t("工程视角")],
                ["qa", t("QA 视角")],
              ].map(([key, label]) => (
                <button key={key} type="button" className="lane-chip delib-chip-sm"
                  aria-pressed={activeNoteFilter === key} onClick={() => setNoteFilter(key)}>{label}</button>
              ))}
            </div>
            {unresolvedBlocking.length > 0 ? (
              <div className="delib-batch-bar">
                <span className="card-note">{t("还有 {count} 项阻断意见未处置，可逐条或一键批量处理：", { count: unresolvedBlocking.length })}</span>
                <div className="delib-row">
                  <button type="button" className="btn btn-primary delib-btn-sm" disabled={busy} onClick={() => batchDispose("adopt")}>
                    {t("全部采纳并修复 ({count})", { count: unresolvedBlocking.length })}
                  </button>
                  <button type="button" className="btn delib-btn-sm" disabled={busy} onClick={() => batchDispose("accept_risk")}>
                    {t("全部已知风险放行")}
                  </button>
                  <button type="button" className="btn delib-btn-sm" disabled={busy} onClick={() => batchDispose("defer_out_of_scope")}>
                    {t("全部移出本期范围")}
                  </button>
                </div>
              </div>
            ) : null}
            {activeNoteFilter === "all" && filteredNotes.some((n) => n.severity !== "blocking") ? (
              <div className="delib-col">
                {filteredNotes.some((n) => n.severity === "blocking") ? (
                  <div className="delib-grid">
                    {filteredNotes.filter((n) => n.severity === "blocking").map(renderNoteCard)}
                  </div>
                ) : null}
                <details className="delib-details" id="delib-stage1-advisory-fold">
                  <summary>
                    {t("次要优化建议 ({count}) · 默认折叠，不阻塞推进", {
                      count: filteredNotes.filter((n) => n.severity !== "blocking").length,
                    })}
                  </summary>
                  <div className="delib-grid">
                    {filteredNotes.filter((n) => n.severity !== "blocking").map(renderNoteCard)}
                  </div>
                </details>
              </div>
            ) : (
              <div className="delib-grid">{filteredNotes.map(renderNoteCard)}</div>
            )}
          </div>
        ) : <p className="card-note">{t("三视角评审未提出额外异议或代码冲突。")}</p>
      ) : null}

      {tab === "conflicts" && conflicts.length ? (
        <div className="delib-grid">
          {conflicts.map((cf) => (
            <article className="delib-card delib-attributed delib-role-engineering" key={cf.conflict_id}>
              <div className="delib-attr-bar">
                <Badge variant="warn">{t("工程评审 Agent")}</Badge>
                <span className="delib-attr-verb">{t("查仓冲突 →")}</span>
                <span className="delib-attr-target">{targetLabel}</span>
              </div>
              <div className="delib-row">
                <Badge variant={cf.blocking ? "bad" : "warn"}>{cf.conflict_id}</Badge>
                <span className="delib-body">{cf.summary}</span>
              </div>
              {cf.evidence_refs.length ? <p className="delib-mono">{cf.evidence_refs.join(" · ")}</p> : null}
            </article>
          ))}
        </div>
      ) : null}
    </div>
  );

  if (hasStage2) {
    return (
      <details className="delib-details" id="delib-stage1">
        <summary>{t("Stage 1 · 需求三视角评审已完成（选择题 {choices} · 意见 {notes}）· 点击展开回顾", { choices: choices.length, notes: notes.length })}</summary>
        {body}
      </details>
    );
  }

  return (
    <section className="delib-stage" id="delib-stage1" aria-label={t("Stage 1 · 需求多维评审")}>
      <header className="card-head">
        <div className="delib-col-xs">
          <h3 className="card-title">{t("Stage 1 · 需求三视角评审")}</h3>
          <span className="card-note">{t("产品 / 工程 / QA 冷启动只读评审 · 去重 {count} 项", { count: stage1.suppressed_duplicates || 0 })}</span>
        </div>
        <div className="stage-pills">
          {adaptiveMode === "fast_track" ? (
            <span title={adaptiveReason}><Badge variant="ok">{t("⚡ 自适应快速通道")}</Badge></span>
          ) : adaptiveMode === "full_deliberation" ? (
            <span title={adaptiveReason}><Badge variant="muted">{t("⚖ 完整三路交锋")}</Badge></span>
          ) : null}
          <Badge variant={unresolvedCount ? "warn" : "ok"}>
            {unresolvedCount ? t("⚠ {count} 项阻断未处置", { count: unresolvedCount }) : t("✓ Stage 1 无未决阻断项")}
          </Badge>
        </div>
      </header>
      {body}
    </section>
  );
}

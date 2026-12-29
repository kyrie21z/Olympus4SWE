import { useEffect, useState } from "react";

import type {
  DeliberationChallengeView, DeliberationOptionView,
  DeliberationStage2View, DeliberationStageKind, DissentDisposition,
} from "../api/types";
import { useT } from "../i18n";
import type { Workbench } from "../state/workbench";
import { CompactItemActions } from "./DeliberationActions";
import { Badge, Notice } from "./ui";

const AXIS_LABELS: Record<string, string> = {
  minimal_diff: "最小改动 (minimal_diff)",
  clean_seam: "清晰边界 (clean_seam)",
  failure_first: "故障优先 (failure_first)",
  custom: "自定义约束 (custom)",
};

function Stage2OptionCard({ option, selected, canSelect, disabled, onSelect, onRepair }: {
  option: DeliberationOptionView; selected: boolean; canSelect: boolean;
  disabled: boolean; onSelect: () => void; onRepair: (msg: string) => Promise<void>;
}) {
  const t = useT();
  const [repairOpen, setRepairOpen] = useState(false);
  const [repairMsg, setRepairMsg] = useState("");
  const revisions = option.revisions || [];
  const paths = option.target_paths || [];
  const seams = option.key_seams || [];
  const tradeoffs = option.tradeoffs || [];

  return (
    <article className="delib-card" data-option-id={option.option_id}
      data-selected={selected ? "true" : "false"} data-invalidated={option.invalidated ? "true" : "false"}>
      <header className="delib-row-between">
        <div className="delib-row">
          <span className="delib-mono">{option.option_id}</span>
          <Badge variant="muted">{t(AXIS_LABELS[option.constraint_axis] || option.constraint_axis)}</Badge>
          {option.revision_index > 0 ? <Badge variant="live">{`rev ${option.revision_index}`}</Badge> : null}
          {option.invalidated ? <Badge variant="bad">{t("已证伪")}</Badge> : null}
        </div>
        <span className="delib-row">
          {option.model ? <span className="delib-mono">{option.model}</span> : null}
          <Badge variant="muted">{option.estimated_blast_radius}</Badge>
        </span>
      </header>
      <p className="delib-body">{option.summary}</p>
      {option.invalidated_reason ? <Notice level="bad">{option.invalidated_reason}</Notice> : null}
      {option.near_duplicate_warning ? <Notice level="warn">{option.near_duplicate_warning}</Notice> : null}
      {paths.length ? (
        <div className="delib-meta" title={paths.join(" · ")}>
          <span>{t("目标路径")}</span>
          <span className="delib-mono delib-truncate">{paths.slice(0, 3).join(" · ")}{paths.length > 3 ? ` +${paths.length - 3}` : ""}</span>
        </div>
      ) : null}
      {seams.length ? (
        <div className="delib-meta" title={seams.join(" · ")}>
          <span>{t("关键接缝")}</span><span className="delib-truncate">{seams.slice(0, 2).join(" · ")}</span>
        </div>
      ) : null}
      {tradeoffs.length || revisions.length ? (
        <details className="delib-fold">
          <summary>{t("权衡与修订记录（{tradeoffs} 项代价 · {revs} 轮修订）", { tradeoffs: tradeoffs.length, revs: revisions.length })}</summary>
          {tradeoffs.length ? <ul className="delib-list">{tradeoffs.map((item) => <li key={item}>{item}</li>)}</ul> : null}
          {revisions.length ? (
            <ul className="delib-list">
              {revisions.map((rev) => (
                <li key={`rev-${rev.revision_index}`}>
                  <span className="delib-mono">{`rev ${rev.revision_index}`}</span>{" "}
                  {(rev.responses || []).map((r) => `${r.challenge_id}:${r.decision}(${r.diff_summary || r.claimed_tradeoff})`).join("；")}
                </li>
              ))}
            </ul>
          ) : null}
        </details>
      ) : null}
      <div className="delib-item-actions">
        <div className="delib-row-between">
          {canSelect && !option.invalidated ? (
            <button type="button" className={`btn delib-btn-sm${selected ? " btn-primary" : ""}`} disabled={disabled} onClick={onSelect}>
              {selected ? t("✓ 已选为主路线") : t("选为主路线")}
            </button>
          ) : null}
          <button type="button" className="btn btn-quiet delib-btn-sm" disabled={disabled} onClick={() => setRepairOpen((v) => !v)}>
            {repairOpen ? t("收起") : t("追问/微调")}
          </button>
        </div>
        {repairOpen ? (
          <div className="delib-row">
            <input type="text" className="field delib-grow" value={repairMsg} disabled={disabled}
              placeholder={t("例如：禁止新增第三方依赖，或调整目标模块边界…")} onChange={(e) => setRepairMsg(e.target.value)} />
            <button type="button" className="btn btn-primary delib-btn-sm" disabled={disabled || !repairMsg.trim()}
              onClick={async () => { const c = repairMsg.trim(); if (!c) return; await onRepair(c); setRepairMsg(""); setRepairOpen(false); }}>
              {t("提交修订")}
            </button>
          </div>
        ) : null}
      </div>
    </article>
  );
}

function Stage2ChallengeRow({ challenge, targetOptionLabel, disabled, onDispose, onRepair }: {
  challenge: DeliberationChallengeView; targetOptionLabel: string; disabled: boolean;
  onDispose: (d: DissentDisposition, reason: string) => Promise<void>; onRepair: (msg: string) => Promise<void>;
}) {
  const t = useT();
  return (
    <article className="delib-card delib-attributed" data-challenge-id={challenge.challenge_id}>
      <div className="delib-attr-bar">
        <Badge variant="live">{t("R2 独立审稿 Agent")}</Badge>
        <span className="delib-attr-verb">{t("挑刺 →")}</span>
        <span className="delib-attr-target">{targetOptionLabel}</span>
      </div>
      <div className="delib-row">
        <Badge variant={challenge.severity === "blocking" ? "bad" : "warn"}>
          {challenge.severity === "blocking" ? t("阻断") : t("风险提示")}
        </Badge>
        <span className="delib-mono">{challenge.challenge_id}</span>
        <Badge variant={challenge.fact_verified ? "live" : "muted"}>
          {challenge.kind === "fact_verification" ? t("事实核验") : t("风险评估")}
        </Badge>
      </div>
      <p className="delib-body">{challenge.summary}</p>
      {(challenge.evidence_refs || []).length ? <p className="delib-mono">{(challenge.evidence_refs || []).join(" · ")}</p> : null}
      <CompactItemActions resolved={challenge.resolved} disposition={challenge.disposition} resolutionNote={challenge.resolution_note}
        repairLabel={t("局部修补")} repairPlaceholder={t("说明如何围绕这条质疑修正对应路线…")}
        disabled={disabled} onDispose={onDispose} onRepair={onRepair} />
    </article>
  );
}

export function Stage2DeliberationPanel({ stage2, pausedNode, busy, runAction, workbench }: {
  stage2: DeliberationStage2View; pausedNode: string | null; busy: boolean;
  runAction: (fn: () => Promise<unknown>) => Promise<void>; workbench: Workbench;
}) {
  const t = useT();
  const options = stage2.options || [];
  const challenges = stage2.challenges || [];
  const divergences = stage2.divergences || [];
  const interjections = stage2.interjections || [];
  const unresolvedIds = stage2.unresolved_blocking_ids || [];
  const decision = stage2.decision;
  const firstValidId = options.find((o) => !o.invalidated)?.option_id || options[0]?.option_id || "";
  const [selectedId, setSelectedId] = useState(decision?.selected_option_id || firstValidId);
  const [absorbedText, setAbsorbedText] = useState("");
  const [instructions, setInstructions] = useState("");
  const [newConstraint, setNewConstraint] = useState("");
  const [tab, setTab] = useState<"routes" | "challenges" | "facts">(unresolvedIds.length ? "challenges" : "routes");
  const [chFilter, setChFilter] = useState(unresolvedIds.length ? "blocking" : "all");
  useEffect(() => { if (!selectedId && firstValidId) setSelectedId(firstValidId); }, [selectedId, firstValidId]);

  const activeSelection = options.some((o) => o.option_id === selectedId) ? selectedId : firstValidId;
  const canDecide = !decision && options.length > 0 && pausedNode !== "gate_spec";
  const askRepair = (stage: DeliberationStageKind, targetId: string | null, msg: string) =>
    runAction(() => workbench.askAndRepair(stage, targetId, msg));
  const filteredChallenges = challenges.filter((ch) =>
    chFilter === "all" ? true : chFilter === "blocking" ? ch.severity === "blocking" : ch.target_option_id === chFilter,
  );

  return (
    <section className="delib-stage" id="delib-stage2" aria-label={t("Stage 2 · 架构方案多体论证")}>
      <header className="card-head">
        <div className="delib-col-xs">
          <h3 className="card-title">{t("Stage 2 · 架构方案多体论证 (R0–R3 & Gate 2a)")}</h3>
          <span className="card-note">{t("{options} 条路线 · {challenges} 条质疑 · {divergences} 项核心分歧", {
            options: options.length, challenges: challenges.length, divergences: divergences.length,
          })}</span>
        </div>
        <div className="stage-pills">
          {decision ? (
            <Badge variant="ok">{t("已选定 {id} ({ref})", { id: decision.selected_option_id, ref: decision.decision_id })}</Badge>
          ) : (
            <Badge variant={unresolvedIds.length ? "warn" : "live"}>
              {unresolvedIds.length ? t("{count} 项阻断质疑未处置", { count: unresolvedIds.length }) : t("待选定主路线")}
            </Badge>
          )}
        </div>
      </header>
      <div className="delib-row" role="tablist" aria-label={t("Stage 2 分区")}>
        {([
          ["routes", t("候选路线对照 ({count})", { count: options.length })],
          ["challenges", t("对抗质疑与分歧 ({ch} / {div})", { ch: challenges.length, div: divergences.length })],
          ["facts", t("R0 代码底座 & 记录")],
        ] as const).map(([key, label]) => (
          <button key={key} type="button" role="tab" aria-selected={tab === key} className="lane-chip"
            aria-pressed={tab === key} onClick={() => setTab(key)}>{label}</button>
        ))}
      </div>

      {tab === "routes" ? (
        <div className="delib-col">
          <div className="delib-grid">
            {options.map((opt) => (
              <Stage2OptionCard key={opt.option_id} option={opt}
                selected={decision ? decision.selected_option_id === opt.option_id : activeSelection === opt.option_id}
                canSelect={canDecide} disabled={busy} onSelect={() => setSelectedId(opt.option_id)}
                onRepair={(msg) => askRepair("design_deliberation", opt.option_id, msg)} />
            ))}
          </div>
          {canDecide ? (
            <div className="delib-decision-panel" id="delib-decision-panel">
              <div className="delib-grid">
                <div className="delib-col">
                  <h4 className="delib-subhead">{t("追加新约束候选路线 (add_option)")}</h4>
                  <div className="delib-row">
                    <input type="text" className="field delib-grow" value={newConstraint} disabled={busy}
                      placeholder={t("输入新架构约束，例如：零外部框架依赖…")} onChange={(e) => setNewConstraint(e.target.value)} />
                    <button type="button" className="btn delib-btn-sm" id="btn-delib-add-option" disabled={busy || !newConstraint.trim()}
                      onClick={async () => { const c = newConstraint.trim(); if (!c) return; await runAction(() => workbench.addOption(c)); setNewConstraint(""); }}>
                      {t("生成候选路线")}
                    </button>
                  </div>
                </div>
                <div className="delib-col">
                  <h4 className="delib-subhead">{t("Gate 2a · 拍板选定方向 (select_direction)")}</h4>
                  {unresolvedIds.length ? <Notice level="warn">{t("还有 {ids} 未处置；需先在“对抗质疑”页签处置阻断项。", { ids: unresolvedIds.join("、") })}</Notice> : null}
                  <div className="delib-row">
                    <input id="delib-absorb-input" type="text" className="field delib-grow" value={absorbedText} disabled={busy}
                      placeholder={t("可选吸收要点（逗号分隔）…")} onChange={(e) => setAbsorbedText(e.target.value)} />
                    <input id="delib-instr-input" type="text" className="field delib-grow" value={instructions} disabled={busy}
                      placeholder={t("可选补充指令给 DesignSpec…")} onChange={(e) => setInstructions(e.target.value)} />
                  </div>
                  <div className="delib-row-between">
                    <span className="card-note">{t("当前选定：")}<strong className="delib-mono">{activeSelection || t("（无可选路线）")}</strong></span>
                    <button type="button" className="btn btn-primary" id="btn-select-direction"
                      disabled={busy || !activeSelection || unresolvedIds.length > 0}
                      onClick={() => void runAction(() => workbench.selectDirection(
                        activeSelection, absorbedText.split(/[,，\n]/).map((s) => s.trim()).filter(Boolean), instructions,
                      ))}>
                      {busy ? t("处理中…") : t("确认选定 {id} 并生成 DesignSpec", { id: activeSelection || "" })}
                    </button>
                  </div>
                </div>
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      {tab === "challenges" ? (
        <div className="delib-col">
          {challenges.length ? (
            <>
              <div className="delib-row">
                <button type="button" className="lane-chip delib-chip-sm" aria-pressed={chFilter === "all"} onClick={() => setChFilter("all")}>
                  {t("全部质疑 ({count})", { count: challenges.length })}
                </button>
                <button type="button" className="lane-chip delib-chip-sm" aria-pressed={chFilter === "blocking"} onClick={() => setChFilter("blocking")}>
                  {t("仅看阻断 ({count})", { count: challenges.filter((c) => c.severity === "blocking").length })}
                </button>
                {options.map((o) => (
                  <button key={o.option_id} type="button" className="lane-chip delib-chip-sm"
                    aria-pressed={chFilter === o.option_id} onClick={() => setChFilter(o.option_id)}>{o.option_id}</button>
                ))}
              </div>
              <div className="delib-grid">
                {filteredChallenges.map((ch) => {
                  const opt = options.find((o) => o.option_id === ch.target_option_id);
                  const targetLabel = opt
                    ? t("方案 {id}（{axis}）", { id: opt.option_id, axis: t(AXIS_LABELS[opt.constraint_axis] || opt.constraint_axis) })
                    : t("方案 {id}", { id: ch.target_option_id });
                  return (
                    <Stage2ChallengeRow key={ch.challenge_id} challenge={ch} targetOptionLabel={targetLabel} disabled={busy}
                      onDispose={(disposition, reason) => runAction(() => workbench.disposeDissent([{ challenge_id: ch.challenge_id, disposition, reason }]))}
                      onRepair={(msg) => askRepair("design_deliberation", ch.challenge_id, msg)} />
                  );
                })}
              </div>
            </>
          ) : <p className="card-note">{t("当前尚未生成对抗质疑。")}</p>}
          {divergences.length ? (
            <div className="delib-col">
              <h4 className="delib-subhead">{t("核心分歧矩阵")}</h4>
              <div className="delib-grid">
                {divergences.map((div) => (
                  <article className="delib-card" key={div.divergence_id}>
                    <div className="delib-row">
                      <Badge variant="muted">{div.divergence_id}</Badge><strong>{div.axis}</strong>
                      <span className="delib-mono">{div.option_ids.join(" vs ")}</span>
                    </div>
                    <p className="delib-body">{div.statement}</p>
                  </article>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      {tab === "facts" ? (
        <div className="delib-grid">
          {stage2.repo_facts ? (
            <article className="delib-card">
              <h4 className="delib-subhead">{t("R0 · 共享仓库代码事实底座")}</h4>
              <p className="delib-body">{stage2.repo_facts.summary}</p>
              {(stage2.repo_facts.relevant_paths || []).length ? <p className="delib-mono">{t("相关路径：")}{(stage2.repo_facts.relevant_paths || []).join(" · ")}</p> : null}
              {(stage2.repo_facts.key_seams || []).length ? <p className="delib-mono">{t("现有接缝：")}{(stage2.repo_facts.key_seams || []).join(" · ")}</p> : null}
            </article>
          ) : null}
          {interjections.length ? (
            <article className="delib-card">
              <h4 className="delib-subhead">{t("人工介入与定向修复记录 ({count})", { count: interjections.length })}</h4>
              <ul className="delib-list">
                {interjections.map((ij, idx) => (
                  <li key={`${ij.repair_round_id || idx}`}><span className="delib-mono">{ij.target_id || ij.stage}</span> · {ij.message}</li>
                ))}
              </ul>
            </article>
          ) : null}
          {!stage2.repo_facts && !interjections.length ? <p className="card-note">{t("暂无 R0 代码底座或介入记录。")}</p> : null}
        </div>
      ) : null}
    </section>
  );
}

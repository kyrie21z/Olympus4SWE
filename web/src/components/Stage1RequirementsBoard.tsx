import { useEffect, useState } from "react";

import type {
  ConsensusPoint,
  RebuttalExchange,
  RequirementDivergence,
  RequirementHighlight,
  RequirementOption,
  RequirementSelection,
} from "../api/types";
import { useT } from "../i18n";
import { Badge } from "./ui";

const AXIS_META: Record<string, { label: string; cls: string }> = {
  mvp_lean: { label: "最小闭环 (MVP)", cls: "delib-role-qa" },
  experience_complete: { label: "完整用户体验", cls: "delib-role-product" },
  risk_nfr_first: { label: "边界与可靠性优先", cls: "delib-role-engineering" },
  custom: { label: "自定义约束", cls: "delib-role-product" },
};

export function Stage1RequirementsBoard({
  brief,
  options,
  divergences,
  consensusPoints = [],
  rebuttalExchanges = [],
  selection,
  busy,
  onSelectAndSynthesize,
  onAddRequirementOption,
}: {
  brief: string;
  options: RequirementOption[];
  divergences: RequirementDivergence[];
  consensusPoints?: ConsensusPoint[];
  rebuttalExchanges?: RebuttalExchange[];
  selection: RequirementSelection | null;
  busy: boolean;
  onSelectAndSynthesize: (
    selectedOptionId: string,
    absorbedHighlightIds: string[],
    absorbedPoints: string[],
    instructions: string,
  ) => Promise<void>;
  onAddRequirementOption: (constraint: string) => Promise<void>;
}) {
  const t = useT();
  const [primaryId, setPrimaryId] = useState(
    selection?.selected_option_id || options[0]?.option_id || "",
  );
  const [pickedHighlights, setPickedHighlights] = useState<string[]>(
    selection?.absorbed_highlight_ids || [],
  );
  const [divChoices, setDivChoices] = useState<Record<string, string>>({});
  const [extraNote, setExtraNote] = useState(selection?.instructions || "");
  const [newConstraint, setNewConstraint] = useState("");

  useEffect(() => {
    if (selection?.selected_option_id) {
      setPrimaryId(selection.selected_option_id);
      setPickedHighlights(selection.absorbed_highlight_ids || []);
      setExtraNote(selection.instructions || "");
    } else if (!options.some((o) => o.option_id === primaryId) && options[0]?.option_id) {
      setPrimaryId(options[0].option_id);
    }
  }, [selection, options, primaryId]);

  const activePrimary = options.some((o) => o.option_id === primaryId)
    ? primaryId
    : options[0]?.option_id || "";
  const allHighlights: (RequirementHighlight & { option_id: string })[] = options.flatMap((opt) =>
    (opt.highlights || []).map((hl) => ({ ...hl, option_id: hl.option_id || opt.option_id })),
  );
  const peerHighlights = allHighlights.filter((hl) => hl.option_id !== activePrimary);
  const chosenPeerHighlights = peerHighlights.filter((hl) =>
    pickedHighlights.includes(hl.highlight_id),
  );
  const chosenOverrides = divergences
    .map((div) => {
      const picked = divChoices[div.divergence_id] || activePrimary;
      const positions = div.option_positions || {};
      if (!picked || picked === activePrimary || !positions[picked]) return null;
      return { id: div.divergence_id, dim: div.dimension, oid: picked, stance: positions[picked] };
    })
    .filter((item): item is NonNullable<typeof item> => item !== null);

  const toggleHighlight = (hid: string) =>
    setPickedHighlights((prev) =>
      prev.includes(hid) ? prev.filter((x) => x !== hid) : [...prev, hid],
    );

  const pickPrimary = (oid: string) => {
    setPrimaryId(oid);
    setDivChoices({});
    const own = new Set(
      (options.find((o) => o.option_id === oid)?.highlights || []).map((h) => h.highlight_id),
    );
    setPickedHighlights((prev) => prev.filter((id) => !own.has(id)));
  };

  return (
    <div className="delib-col" id="delib-stage1-proposals">
      {brief ? (
        <details className="delib-details" open={!selection}>
          <summary>{t("R0 · 需求摸底与问题空间锚定")}</summary>
          <p className="delib-body delib-preline">{brief}</p>
        </details>
      ) : null}

      <div className="delib-grid">
        {options.map((opt) => {
          const isPrimary = activePrimary === opt.option_id;
          const meta = AXIS_META[opt.axis] || AXIS_META.custom;
          return (
            <article
              key={opt.option_id}
              className={`delib-card delib-attributed ${meta.cls}`}
              data-req-option-id={opt.option_id}
              data-selected={isPrimary ? "true" : "false"}
            >
              <div className="delib-row">
                <Badge variant={isPrimary ? "live" : "muted"}>{opt.option_id}</Badge>
                <Badge variant="muted">{t(meta.label)}</Badge>
              </div>
              <h4 className="delib-subhead">{opt.title}</h4>
              <p className="delib-body">{opt.positioning}</p>
              <ul className="delib-list">
                {(opt.in_scope_journeys || []).map((j, i) => (
                  <li key={i}>{j}</li>
                ))}
              </ul>
              {(opt.highlights || []).length ? (
                <div className="delib-row">
                  {(opt.highlights || []).map((hl) => {
                    const active = !isPrimary && pickedHighlights.includes(hl.highlight_id);
                    return (
                      <button
                        key={hl.highlight_id}
                        type="button"
                        className="lane-chip delib-chip-sm"
                        aria-pressed={active}
                        disabled={busy || isPrimary}
                        title={hl.detail}
                        data-highlight-id={hl.highlight_id}
                        onClick={() => toggleHighlight(hl.highlight_id)}
                      >
                        {active ? "✓ " : isPrimary ? "" : "+ "}
                        {hl.title}
                      </button>
                    );
                  })}
                </div>
              ) : null}
              <div className="delib-item-actions">
                <button
                  type="button"
                  className={isPrimary ? "btn btn-primary delib-btn-sm" : "btn delib-btn-sm"}
                  disabled={busy}
                  onClick={() => pickPrimary(opt.option_id)}
                >
                  {isPrimary ? t("✓ 已选为主需求方案") : t("选为主需求方案")}
                </button>
              </div>
            </article>
          );
        })}
      </div>

      {consensusPoints.length || rebuttalExchanges.length ? (
        <section className="delib-decision-panel delib-col" id="delib-stage1-consensus">
          <div className="delib-row-between">
            <h4 className="delib-subhead">
              {t("1 轮受控交锋 · 已自动收敛的跨角色共识 ({count} 项)", {
                count: consensusPoints.length,
              })}
            </h4>
            <Badge variant="ok">{t("✓ 融合时自动纳入，无需人工重复点选")}</Badge>
          </div>
          {consensusPoints.length ? (
            <ul className="delib-list">
              {consensusPoints.map((cp) => (
                <li key={cp.consensus_id}>
                  <span className="delib-mono">{cp.consensus_id}</span> ·{" "}
                  <strong>{cp.topic}</strong>：{cp.agreed_rule}
                </li>
              ))}
            </ul>
          ) : null}
          {rebuttalExchanges.length ? (
            <details className="delib-fold">
              <summary>
                {t("查看 1 轮受控交锋记录 ({count} 条)", { count: rebuttalExchanges.length })}
              </summary>
              <ul className="delib-list">
                {rebuttalExchanges.map((ex, i) => (
                  <li key={`${ex.topic}-${i}`}>
                    <span className="delib-mono">
                      {ex.challenger_option_id} → {ex.target_option_id}
                    </span>{" "}
                    [{ex.outcome === "converged" ? t("已收敛共识") : t("交人拍板")}] {ex.topic}：
                    {ex.critique} / {ex.response}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </section>
      ) : null}

      {divergences.length ? (
        <div className="delib-col" id="delib-stage1-divergences">
          <h4 className="delib-subhead">
            {t("核心需求分歧 · 逐项点选融合 ({count})", { count: divergences.length })}
          </h4>
          <div className="delib-grid">
            {divergences.map((div) => {
              const positions = div.option_positions || {};
              const chosen = divChoices[div.divergence_id] || activePrimary;
              return (
                <article
                  className="delib-card"
                  key={div.divergence_id}
                  data-divergence-id={div.divergence_id}
                >
                  <div className="delib-row">
                    <Badge variant={chosen !== activePrimary ? "ok" : "muted"}>
                      {div.divergence_id}
                    </Badge>
                    <strong className="delib-subhead">{div.dimension}</strong>
                  </div>
                  <div className="delib-row" role="radiogroup" aria-label={div.dimension}>
                    {Object.entries(positions).map(([oid, stance]) => (
                      <button
                        key={oid}
                        type="button"
                        role="radio"
                        aria-checked={chosen === oid}
                        className="lane-chip delib-chip-sm"
                        aria-pressed={chosen === oid}
                        disabled={busy}
                        onClick={() =>
                          setDivChoices((prev) => ({ ...prev, [div.divergence_id]: oid }))
                        }
                      >
                        {oid}: {stance}
                      </button>
                    ))}
                  </div>
                  {div.why_it_matters ? <p className="card-note">{div.why_it_matters}</p> : null}
                </article>
              );
            })}
          </div>
        </div>
      ) : null}

      <div className="delib-decision-panel delib-col" id="delib-req-fusion-panel">
        <div className="delib-row">
          <input
            type="text"
            className="field delib-grow"
            value={newConstraint}
            disabled={busy}
            placeholder={t("可选：追加一条自定义需求约束方案…")}
            onChange={(e) => setNewConstraint(e.target.value)}
          />
          <button
            type="button"
            className="btn delib-btn-sm"
            id="btn-add-req-option"
            disabled={busy || !newConstraint.trim()}
            onClick={() => {
              const txt = newConstraint.trim();
              if (!txt) return;
              void onAddRequirementOption(txt).then(() => setNewConstraint(""));
            }}
          >
            {t("生成需求方案")}
          </button>
        </div>
        <div className="delib-row">
          <input
            type="text"
            className="field delib-grow"
            value={extraNote}
            disabled={busy}
            placeholder={t("可选：补充一句额外需求要求…")}
            onChange={(e) => setExtraNote(e.target.value)}
          />
          <button
            type="button"
            className="btn btn-primary delib-btn-sm"
            id="btn-select-req-option"
            disabled={busy || !activePrimary}
            onClick={() =>
              void onSelectAndSynthesize(
                activePrimary,
                chosenPeerHighlights.map((h) => h.highlight_id),
                chosenOverrides.map((o) => `[${o.dim}] 采用 ${o.oid}：${o.stance}`),
                extraNote,
              )
            }
          >
            {t("融合 {id} 生成目标需求并排雷", { id: activePrimary })}
          </button>
        </div>
      </div>
    </div>
  );
}

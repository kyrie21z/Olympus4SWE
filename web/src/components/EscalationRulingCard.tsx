import { useEffect, useRef, useState } from "react";

import { ApiError } from "../api/client";
import {
  overrideEscalation,
  resolveEscalation,
  type EscalationResolveResponse,
  type EscalationView,
  type SymmetricOptionView,
} from "../api/zeusClient";
import { useT } from "../i18n";
import { isView, type View } from "../lib/labels";

export interface EscalationRulingCardProps {
  escalation: EscalationView;
  compact?: boolean;
  onResolved: (escalation: EscalationView, result?: EscalationResolveResponse) => void;
  onConflictRefresh: () => void;
  onNavigateRun: (runId: string, view?: View) => void;
  onOpenNyxDoc: (ref: string) => void;
  onJumpToThread?: (threadId: string) => void;
}

function generateRequestId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `ruling_${crypto.randomUUID()}`;
  }
  return `ruling_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

function parseRunRef(ref: string): { runId: string; view: View } | null {
  const trimmed = ref.trim();
  const pathMatch = /^\/?runs\/([^/#?]+)(?:\/([a-z_]+))?(?:#([a-z_]+))?$/i.exec(trimmed);
  if (pathMatch) {
    const rawView = pathMatch[2] || pathMatch[3] || "topology";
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

function resolvedBadgeLabel(
  status: EscalationView["status"],
  t: (k: string) => string,
): { label: string; variant: "ok" | "warn" | "muted" } {
  if (status === "applied") return { label: t("已应用"), variant: "ok" };
  if (status === "fenced") return { label: t("已围栏阻断（下游未应用）"), variant: "warn" };
  if (status === "zeus_resolved") return { label: t("已由 Zeus 自动裁决"), variant: "ok" };
  if (status === "superseded") return { label: t("已由更晚裁决替代"), variant: "muted" };
  return { label: t("已裁决"), variant: "ok" };
}

function extractChosenLabel(escalation: EscalationView): string {
  const payload = escalation.ruling_payload || {};
  const optionId =
    typeof payload.selected_option_id === "string" ? payload.selected_option_id : null;
  if (optionId) {
    const found = (escalation.options || []).find((opt) => opt.option_id === optionId);
    if (found) return `${found.option_id}: ${found.label}`;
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
  onResolved,
  onConflictRefresh,
  onNavigateRun,
  onOpenNyxDoc,
  onJumpToThread,
}: EscalationRulingCardProps) {
  const t = useT();
  const options: SymmetricOptionView[] = escalation.options || [];
  const isActionable =
    escalation.scope === "user_inbox" && escalation.status === "awaiting_user";

  const [selectedOptionId, setSelectedOptionId] = useState<string | null>(null);
  const [rulingMessage, setRulingMessage] = useState("");
  const [saveProfileRule, setSaveProfileRule] = useState(false);
  const [profileRuleText, setProfileRuleText] = useState(
    escalation.profile_rule_suggestion || "",
  );
  const requestIdRef = useRef<{ draftKey: string; requestId: string } | null>(null);
  const [submitting, setSubmitting] = useState(false);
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
    setProfileRuleText(escalation.profile_rule_suggestion || "");
    setFencedNotice(escalation.status === "fenced");
  }, [escalation.escalation_id, escalation.profile_rule_suggestion, escalation.status]);

  const evidence = escalation.hermes_evidence || [];
  const limitations = escalation.known_limitations || [];
  const groundingRefs = escalation.grounding_refs || [];
  const hasEvidenceBlock =
    evidence.length > 0 || limitations.length > 0 || Boolean(escalation.residual_risk?.trim());

  const selectedOption = options.find((opt) => opt.option_id === selectedOptionId) || null;
  const canSubmit =
    !submitting &&
    (options.length > 0
      ? Boolean(selectedOptionId || rulingMessage.trim())
      : Boolean(rulingMessage.trim()));

  async function handleConfirm() {
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    const effectiveMessage =
      rulingMessage.trim() ||
      (selectedOption ? `${selectedOption.option_id}: ${selectedOption.label}` : "");
    const effectiveRuleText = saveProfileRule ? profileRuleText.trim() || null : null;
    const draftKey = JSON.stringify([
      escalation.escalation_id,
      selectedOptionId ?? "",
      effectiveMessage,
      saveProfileRule,
      effectiveRuleText ?? "",
    ]);
    if (!requestIdRef.current || requestIdRef.current.draftKey !== draftKey) {
      requestIdRef.current = { draftKey, requestId: generateRequestId() };
    }
    const rulingRequestId = requestIdRef.current.requestId;
    try {
      const result = await resolveEscalation(escalation.escalation_id, {
        ruling_request_id: rulingRequestId,
        selected_option_id: selectedOptionId,
        ruling_message: effectiveMessage,
        save_profile_rule: saveProfileRule,
        profile_rule_text: effectiveRuleText,
      });
      if (result.escalation.status === "fenced" || !result.downstream_applied) {
        setFencedNotice(true);
      }
      onResolved(result.escalation, result);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setError(t("该裁决状态已变化，已自动刷新最新状态。"));
        onConflictRefresh();
      } else {
        setError(err instanceof Error ? err.message : t("提交裁决失败"));
      }
    } finally {
      setSubmitting(false);
    }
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
          className="esc-ref-pill esc-ref-link"
          onClick={() => onNavigateRun(runRef.runId, runRef.view)}
        >
          {ref}
        </button>
      );
    }
    if (isContextRef(ref)) {
      return (
        <button
          key={ref}
          type="button"
          className="esc-ref-pill esc-ref-link"
          onClick={() => onOpenNyxDoc(ref)}
        >
          {ref}
        </button>
      );
    }
    return (
      <span key={ref} className="esc-ref-pill">
        {ref}
      </span>
    );
  }

  if (!isActionable) {
    const badge = resolvedBadgeLabel(escalation.status, t);
    const chosen = extractChosenLabel(escalation);
    return (
      <section
        className="esc-receipt"
        data-escalation-id={escalation.escalation_id}
        data-status={escalation.status}
        data-fenced={escalation.status === "fenced" ? "true" : "false"}
      >
        <div className="esc-receipt-row">
          <span className="esc-receipt-badge" data-variant={badge.variant}>
            {badge.label}
          </span>
          <span className="esc-receipt-question">{escalation.question_summary}</span>
          {chosen && <span className="esc-receipt-choice">{chosen}</span>}
          <button
            type="button"
            className="btn btn-quiet esc-override-toggle"
            onClick={() => setOverrideOpen((prev) => !prev)}
          >
            {overrideOpen ? t("取消") : t("覆盖裁决")}
          </button>
        </div>

        {(groundingRefs.length > 0 || escalation.run_id) && (
          <div className="esc-grounding">
            <span className="esc-grounding-label">{t("证据链：")}</span>
            {escalation.run_id && (
              <button
                type="button"
                className="esc-ref-pill esc-ref-link"
                onClick={() => onNavigateRun(escalation.run_id!, "design")}
              >
                {escalation.run_id}#design ↗
              </button>
            )}
            {groundingRefs.map((ref) => renderRefPill(ref))}
          </div>
        )}

        {(fencedNotice || escalation.status === "fenced") && (
          <p className="esc-fenced-note" role="status">
            {t("该裁决被下游围栏拦截（可能已过期或被替代），下游运行未应用此更改。")}
          </p>
        )}

        {error && (
          <p className="esc-error" role="alert">
            {error}
          </p>
        )}

        {overrideOpen && (
          <div className="esc-override-form">
            {options.length > 0 && (
              <div className="esc-override-options">
                {options.map((opt) => (
                  <button
                    key={opt.option_id}
                    type="button"
                    className="btn btn-quiet esc-override-opt"
                    data-selected={overrideOptionId === opt.option_id ? "true" : "false"}
                    onClick={() => {
                      setOverrideOptionId(opt.option_id);
                      if (!overrideMessage.trim()) {
                        setOverrideMessage(`${opt.option_id}: ${opt.label}`);
                      }
                    }}
                  >
                    {opt.option_id} · {opt.label}
                  </button>
                ))}
              </div>
            )}
            <label className="esc-field">
              <span>{t("新的裁决说明")}</span>
              <input
                type="text"
                className="esc-input"
                value={overrideMessage}
                placeholder={t("输入新的裁决结论…")}
                onChange={(e) => setOverrideMessage(e.currentTarget.value)}
              />
            </label>
            <label className="esc-field">
              <span>{t("覆盖原因")}</span>
              <input
                type="text"
                className="esc-input"
                value={overrideReason}
                placeholder={t("说明为何覆盖原裁决…")}
                onChange={(e) => setOverrideReason(e.currentTarget.value)}
              />
            </label>
            <div className="esc-override-actions">
              <button
                type="button"
                className="btn btn-quiet"
                onClick={() => setOverrideOpen(false)}
              >
                {t("取消")}
              </button>
              <button
                type="button"
                className="btn btn-primary esc-override-submit"
                disabled={overriding || !overrideMessage.trim()}
                onClick={() => void handleOverride()}
              >
                {t("提交覆盖")}
              </button>
            </div>
          </div>
        )}
      </section>
    );
  }

  return (
    <section
      className={`esc-card ${compact ? "esc-card-compact" : ""}`.trim()}
      data-escalation-id={escalation.escalation_id}
      data-status={escalation.status}
      data-risk-tier={escalation.risk_tier}
      aria-label={escalation.question_summary}
    >
      <header className="esc-card-head">
        <div className="esc-head-left">
          <span className="esc-tag-pill">
            {t("Hermes → Zeus 强上报")} · {escalation.status}
          </span>
          {escalation.project_slug && (
            <span className="esc-project-tag">{escalation.project_slug}</span>
          )}
        </div>
        <div className="esc-head-right">
          <span className="esc-meta-mono">
            {escalation.escalation_id} · {escalation.risk_tier}
          </span>
          {onJumpToThread && escalation.zeus_thread_id && (
            <button
              type="button"
              className="btn btn-quiet esc-jump-thread"
              onClick={() => onJumpToThread(escalation.zeus_thread_id)}
            >
              {t("前往对应对话")}
            </button>
          )}
        </div>
      </header>

      <h3 className="esc-question">{escalation.question_summary}</h3>

      {options.length > 0 && (
        <div className="esc-options-grid" role="radiogroup" aria-label={escalation.question_summary}>
          {options.map((opt) => {
            const isSelected = selectedOptionId === opt.option_id;
            return (
              <button
                key={opt.option_id}
                type="button"
                role="radio"
                aria-checked={isSelected}
                className="esc-option-card"
                data-option-id={opt.option_id}
                data-baseline={opt.is_do_nothing_baseline ? "true" : "false"}
                data-selected={isSelected ? "true" : "false"}
                onClick={() => setSelectedOptionId(opt.option_id)}
              >
                <div className="esc-option-head">
                  <strong className="esc-option-title">
                    {opt.option_id}. {opt.label}
                  </strong>
                  {opt.is_do_nothing_baseline && (
                    <span className="esc-baseline-tag">{t("基线")}</span>
                  )}
                </div>
                <p className="esc-option-summary">{opt.summary}</p>
                <div className="esc-failure-cost">
                  <span className="esc-failure-label">{t("失败代价")}</span>
                  <span className="esc-failure-text">{opt.failure_cost}</span>
                </div>
              </button>
            );
          })}
        </div>
      )}

      {hasEvidenceBlock && (
        <details className="esc-evidence">
          <summary>{t("证据与局限性")}</summary>
          <div className="esc-evidence-body">
            {evidence.length > 0 && (
              <div>
                <div className="esc-evidence-label">{t("Hermes 证据")}</div>
                <ul className="esc-evidence-list">
                  {evidence.map((item, idx) => (
                    <li key={idx}>{item}</li>
                  ))}
                </ul>
              </div>
            )}
            {limitations.length > 0 && (
              <div>
                <div className="esc-evidence-label">{t("已知局限")}</div>
                <ul className="esc-evidence-list">
                  {limitations.map((item, idx) => (
                    <li key={idx}>{item}</li>
                  ))}
                </ul>
              </div>
            )}
            {escalation.residual_risk && (
              <div>
                <div className="esc-evidence-label">{t("残余风险")}</div>
                <p className="esc-residual-risk">{escalation.residual_risk}</p>
              </div>
            )}
          </div>
        </details>
      )}

      <div className="esc-note-row">
        <input
          type="text"
          className="esc-input esc-note-input"
          value={rulingMessage}
          placeholder={t("补充裁决说明或约束条件…")}
          aria-label={t("补充说明（可选）")}
          onChange={(e) => setRulingMessage(e.currentTarget.value)}
        />
      </div>

      {saveProfileRule && (
        <div className="esc-profile-rule-row">
          <input
            type="text"
            className="esc-input esc-profile-rule-input"
            value={profileRuleText}
            placeholder={t("待写入 profile.md 的长期偏好规则…")}
            onChange={(e) => setProfileRuleText(e.currentTarget.value)}
          />
        </div>
      )}

      {error && (
        <p className="esc-error" role="alert">
          {error}
        </p>
      )}

      <footer className="esc-card-foot">
        <div className="esc-refs">
          {escalation.run_id && (
            <button
              type="button"
              className="esc-ref-pill esc-ref-link"
              onClick={() => onNavigateRun(escalation.run_id!, "design")}
            >
              {escalation.run_id}#design
            </button>
          )}
          {groundingRefs.map((ref) => renderRefPill(ref))}
        </div>

        <div className="esc-submit-group">
          <label className="esc-profile-check">
            <input
              type="checkbox"
              checked={saveProfileRule}
              onChange={(e) => setSaveProfileRule(e.currentTarget.checked)}
            />
            <span>{t("写入 profile.md")}</span>
          </label>
          <button
            type="button"
            className="btn btn-primary esc-confirm-btn"
            disabled={!canSubmit}
            onClick={() => void handleConfirm()}
          >
            {submitting
              ? t("正在提交裁决…")
              : selectedOptionId
                ? t("确认裁决（选 {opt}）", { opt: selectedOptionId })
                : t("确认裁决")}
          </button>
        </div>
      </footer>
    </section>
  );
}

import { useMemo, useRef, useState } from "react";

import type { RunProjection } from "../api/types";
import { useI18n, useT } from "../i18n";
import type { collaborationEvent } from "../lib/collaboration";
import { decisionLog, readTickets, recoveryTrail } from "../lib/decisionLog";
import { publicEvidenceSummary, publicId } from "../lib/evidenceId";
import { GOD_META, statusMeta, taskBlocker } from "../lib/labels";
import type { Workbench } from "../state/workbench";
import { Olympian } from "./Olympian";
import { Badge } from "./ui";
import "../styles/decisions.css";

export function focusResolution() {
  const banner = document.getElementById("hitl-banner");
  const kind = banner?.dataset.kind;
  const control = kind === "run_paused" ? document.getElementById("btn-toggle-pause") :
    kind === "run_failed" ? document.getElementById("btn-inspect-failure") :
    kind === "resynthesis_failed" ? document.getElementById("clarify-panel") : null;
  const target = control && !control.hidden ? control :
    banner?.querySelector<HTMLElement>("[data-review-action] h3") ?? banner;
  if (!target || target.hidden) return;
  if (!target.matches("button")) target.tabIndex = -1;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: "center" });
}

const guidance = new Map([
  ["task_blocked", "先核对失败证据，再决定重试、改派或接受风险。"],
  ["run_failed", "检查中断节点的日志，再决定是否从断点重试。"],
  ["run_paused", "运行已暂停，可在顶部恢复调度。"],
  ["stage_paused", "工作流阶段受阻暂停，请查看阻塞原因后重试或排障。"],
  ["budget_exhausted", "查看预算用量，确认剩余额度。"],
  ["review_delivery", "交付结果待复核，请检查验收证据。"],
  ["blueprint_completed", "蓝图已完成，可在绑定工作区后继续执行。"],
  ["ready_to_resume", "存在就绪任务，可从断点继续。"],
  ["resynthesizing", "正在更新需求规格，请等待新版本。"],
  ["resynthesis_failed", "需求融合失败，可原地重试"],
  ["spec_gate", "核对需求与未决问题，再确认规格。"],
  ["direction_gate", "比较设计路线并处理未决异议。"],
  ["design_gate", "核对模块、接口和设计约束。"],
  ["plan_gate", "核对任务依赖与交付检查，再批准计划。"],
]);

const roles = [
  ["Hermes", "汇总问题与证据，必要时补充材料。"],
  ["Zeus", "评估风险，裁决或退回补证。"],
  ["人工", "高风险或紧急事项交由用户决定。"],
];

function Escalations({ runId, active, choose, totals }: {
  runId: string; active: string; choose: (key: string) => void; totals: number[];
}) {
  const t = useT();
  const { locale } = useI18n();
  const [tickets, setTickets] = useState<ReturnType<typeof readTickets>>([]);
  const [error, setError] = useState(false);
  const [index, setIndex] = useState(0);
  const file = useRef<HTMLInputElement>(null);
  const request = useRef(0);
  const ticket = tickets[index];
  async function load(input?: File) {
    const id = ++request.current;
    setTickets([]);
    setIndex(0);
    setError(false);
    if (!input) return;
    try {
      if (input.size > 1024 * 1024) throw Error();
      const next = readTickets(await input.text(), runId);
      if (request.current === id) setTickets(next);
    } catch {
      if (request.current === id) setError(true);
    }
  }
  const owner = ticket?.status === "open" ? "Zeus" : ticket?.status === "bounced_hermes" ? "Hermes" :
    ticket?.status === "awaiting_user" ? "人工" : undefined;
  return <aside className="coop-detail escalation" aria-label={t("跨层升级")}>
    <header><h3>{t("跨层升级")}</h3><Badge variant={ticket ? "live" : "muted"}>
      {ticket ? t("本地快照 · 只读") : t("处理规则")}</Badge></header>
    <div className="escalation-roles">
      {roles.map(([role, rule], i) => <button type="button" key={role} data-active={owner === role}
        aria-pressed={active === role} onClick={() => choose(active === role ? "" : role)}>
        {role === "人工" ? <svg className="olympian" viewBox="0 0 64 64" fill="none" stroke="currentColor" aria-hidden="true">
          <circle cx="32" cy="32" r="30" /><circle cx="32" cy="32" r="27" fill="currentColor" opacity=".12" />
          <circle cx="32" cy="24" r="8" strokeWidth="2" />
          <path d="M17 47C17 32 47 32 47 47" strokeWidth="2" strokeLinecap="round" />
        </svg> : <Olympian name={role} />}
        <span><strong>{role === "人工" ? t(role) : role}</strong>
          {owner === role && <Badge variant="warn">{t("快照待办")}</Badge>}<small>{t(rule)}</small>
          <small>{t(role === "人工" ? "人工干预记录" : "署名处置记录")} · {totals[i] ?? "—"} ↗</small></span>
      </button>)}
    </div>
    {ticket ? <div className="escalation-ticket" aria-live="polite">
      {tickets.length > 1 && <select aria-label={t("选择升级工单")} value={index}
        onChange={event => setIndex(Number(event.target.value))}>
        {tickets.map((item, i) => <option key={item.id} value={i}>{item.id} · {t(item.label)}</option>)}
      </select>}
      <div className="coop-tags"><Badge variant={ticket.high ? "bad" : "muted"}>{t(ticket.risk)}</Badge>
        <strong>{t(ticket.label)}</strong></div>
      <div>{t(ticket.category)}{ticket.gate && " · " + ticket.gate} · {t("第 {n} 轮", { n: ticket.round + 1 })}</div>
      {ticket.question && <p>{ticket.question}</p>}
      {ticket.source && <div>{t("裁决来源")} · {t(ticket.source)}</div>}
      <small>{ticket.id} · {new Date(ticket.updated).toLocaleString(locale)}</small>
      <small>{t("快照仅供核对，当前操作以运行状态为准。")}</small>
    </div> : <p className="view-note">{t("运行接口未提供升级工单。审批记录中的 Zeus 署名不能证明自动裁决。")}</p>}
    <div className="coop-tags">
      <input hidden ref={file} type="file" accept=".json,application/json" aria-label={t("读取本地工单")}
        onChange={event => { const input = event.currentTarget; void load(input.files?.[0]); input.value = ""; }} />
      <button className="btn" type="button" onClick={() => file.current?.click()}>{t("读取本地工单")}</button>
      {ticket && <button className="btn" type="button" onClick={() => void load()}>{t("清除快照")}</button>}
    </div>
    {error && <p role="alert">{t("无法读取工单。请检查运行编号、文件大小和工单格式。")}</p>}
    <small>{t("仅在浏览器内读取本次运行的 EscalationPacket JSON，最多 100 条、1 MB。")}</small>
  </aside>;
}

export function DecisionCenter({ run, rows, workbench }: {
  run: RunProjection; rows?: ReturnType<typeof collaborationEvent>[]; workbench: Workbench;
}) {
  const t = useT();
  const { locale } = useI18n();
  const records = useMemo(() => rows ? decisionLog(rows) : [], [rows]);
  const [filter, setFilter] = useState("");
  const [count, setCount] = useState(8);
  const log = useRef<HTMLElement>(null);
  const banner = run.hitl_banner;
  const summary = workbench.state.allRuns.find(item => item.run_id === run.run_id &&
    item.state_revision === run.state_revision && item.status === run.status);
  const blocker = taskBlocker(run, workbench.state.selectedTaskId);
  const task = run.dag.nodes.find(node => node.task_id === blocker?.task_id && publicId(node.task_id));
  const affected = blocker?.affected_task_ids?.filter(publicId) ?? [];
  const trail = recoveryTrail(records, task?.task_id, task?.attempt);
  const reason = publicEvidenceSummary(blocker?.detail) ??
    (task ? trail[0]?.row.reason ?? trail[0]?.row.summary : undefined);
  const open = (eventSeq: number) => workbench.openOracleTab(run.run_id, { view: "events", eventSeq });
  const meta = statusMeta(run.status);
  const review = Object.keys(run.approval_reviews ?? {}).length > 0;
  const message = guidance.get(banner?.kind ?? "") ?? (review ? "候选版本待批准" :
    run.status === "completed" ? "运行已完成，可回看审批、修复和验收记录。" : "请以工作流当前节点为准。");
  const filters = ["", "任务处置", "交付复核", "审批", "运行控制"];
  if (task) filters.push("current");
  const byRole = roles.some(([role]) => role === filter);
  const active = byRole || filters.includes(filter) ? filter : "";
  function matches(key: string) {
    if (key === "current") return records.filter(item => item.current && item.row.task_id === task?.task_id);
    if (key === "人工") return records.filter(item => item.row.category === "人工干预" ||
      item.row.event_type === "deliberation.human_interjected");
    if (key === "Zeus" || key === "Hermes") {
      return records.filter(item => item.row.actor?.split(":")[0].toLowerCase() === key.toLowerCase());
    }
    return key ? records.filter(item => item.topic === key) : records;
  }
  function choose(key: string) {
    setFilter(key);
    setCount(8);
    log.current?.focus({ preventScroll: true });
    log.current?.scrollIntoView({ block: "nearest" });
  }
  const shown = matches(active);
  return <section className="decisions" aria-label={t("升级与决策")}>
    <div className="decision-now" data-blocked={Boolean(blocker) || run.status === "failed"}>
      <div>
        <div className="coop-tags"><Badge variant={meta.variant}>{meta.label}</Badge>
          {summary && summary.ball_holder !== "done" && <small>
            {t("当前负责")} · {summary.ball_holder === "human" ? t("人工") : GOD_META[summary.active_god]?.name}
          </small>}
          {task && <strong>{task.task_id} · {task.title}</strong>}
          {task?.attempt ? <small>{t("第 {n} 次尝试", { n: task.attempt })}</small> : null}
          {publicId(banner?.failed_node) && <code>{banner.failed_node}</code>}
          {affected.length > 0 && <small>{t("受影响任务")} · {affected.join(" / ")}</small>}
        </div>
        {reason && <strong>{reason}</strong>}
        <p>{t(message)}</p>
      </div>
      <div className="coop-tags">
        {task && <button className="btn" type="button" onClick={() => workbench.inspectBannerTask("artifacts")}>
          {t("查看任务产物")} ↗</button>}
        {(banner || review) && banner?.kind !== "resynthesizing" &&
          <button className="btn btn-primary" type="button" onClick={focusResolution}>
          {t("定位处理入口")} ↑</button>}
        {!banner && !review && run.delivery_acceptance?.product_verification &&
          <button className="btn" type="button" onClick={() => workbench.showProductEvidence()}>{t("查看实机验证")} ↗</button>}
      </div>
      {trail.length > 0 && <div className="decision-trail">
        <small>{t("最近异常与后续记录")}</small>
        {trail.map(({ row, label, failure }) =>
          <button key={row.event_seq} className="btn" type="button" data-failure={failure}
            onClick={() => open(row.event_seq)}>
            <small>{row.actor} · #{row.event_seq}</small>
            {t(label)}
          </button>)}
      </div>}
    </div>
    <div className="decision-grid">
      <section className="coop-detail decision-log" ref={log} tabIndex={-1}>
        <header><h3>{t("运行处置记录")}</h3>
          {byRole && <Badge variant="live">{active === "人工" ? t("人工干预记录") : active}</Badge>}
          <small>{t("最新在前，点击查看事件证据")}</small></header>
        {rows && <>
          <div className="coop-tags">{filters.map(key => <button key={key} type="button" className="btn"
            aria-pressed={active === key} onClick={() => { setFilter(key); setCount(8); }}>
            {key === "current" ? task?.task_id : t(key || "全部记录")} · {matches(key).length}
          </button>)}</div>
          {!shown.length && <p className="view-note">{t("当前范围没有处置记录。")}</p>}
          {shown.slice(0, count).map(({ row, label, failure, current }) =>
            <button key={row.event_seq} type="button" className="coop-event" data-rejected={failure}
              onClick={() => open(row.event_seq)}>
              <span><strong>{t(label)}</strong>
                <small>{[row.actor, row.task_id ?? row.target_id,
                  row.attempt && t("第 {n} 次尝试", { n: row.attempt }),
                  row.task_id && !current && t("历史计划"),
                  row.created_at && new Date(row.created_at).toLocaleTimeString(locale)].filter(Boolean).join(" · ")}</small>
                {(row.reason || row.summary) && <small>{row.reason ?? row.summary}</small>}
              </span>
              <code>#{row.event_seq} ↗</code>
            </button>)}
          {shown.length > count && <button className="btn" type="button" onClick={() => setCount(count + 8)}>{t("更多记录")}</button>}
        </>}
      </section>
      <Escalations runId={run.run_id} active={active} choose={choose}
        totals={rows ? roles.map(([key]) => matches(key).length) : []} />
    </div>
  </section>;
}

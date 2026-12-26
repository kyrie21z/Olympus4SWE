import { useEffect, useMemo, useRef, useState } from "react";

import type { RunProjection } from "../api/types";
import { useRunEventHistory } from "../api/useRunEventHistory";
import { useI18n, useT } from "../i18n";
import { collaborationEvent, collaborationMap, type Evidence, type Participant } from "../lib/collaboration";
import { buildPlayback, type Playback } from "../lib/collaborationPlayback";
import { AttemptChart, PlaybackControls, usePlayback } from "./CollaborationPlayback";
import { publicEvidenceSummary } from "../lib/evidenceId";
import { formatDurationMs, statusMeta, type Variant } from "../lib/labels";
import type { Workbench } from "../state/workbench";
import { Olympian } from "./Olympian";
import { DecisionCenter, focusResolution } from "./DecisionCenter";
import { Badge, Notice } from "./ui";
import "../styles/collaboration.css";

type MapData = ReturnType<typeof collaborationMap>;
type Work = MapData["items"][number];
type Selection = { person: string } | { item: string };
const roles = new Map([
  ["Zeus", "全局协调"], ["Hermes", "项目调度"], ["Prometheus", "需求分析"], ["Athena", "架构与编排"],
  ["Hephaestus", "代码实现"], ["Argus", "独立审查"], ["Momus", "多维评审"], ["Chronos", "调度与验收"],
  ["intake", "输入分流"],
]);

function role(name: string) {
  return roles.get(name.replace(/^Hephaestus-\d+$/, "Hephaestus")) ?? "参与者";
}

function WorkButton({ item, selected, choose }: { item: Work; selected: boolean; choose: () => void }) {
  const t = useT();
  const meta = statusMeta(item.status, item.risk);
  const extra = new Map<string, [string, Variant]>([
    ["approved", ["已批准", "ok"]], ["pending", ["待确认", "warn"]], ["passed", ["通过", "ok"]],
    ["repairing", ["修复中", "live"]], ["idle", ["已有记录", "muted"]],
    ["checking", ["待验收", "muted"]], ["unconfirmed", ["仅有起点", "muted"]],
    ["risk", ["未验证 · 人工接受", "warn"]],
  ]);
  const [label, tone] = extra.get(item.status) ?? [meta.label, meta.variant];
  const title = item.task ? item.title : t(item.title);
  return <button type="button" className="coop-work" data-tone={tone} aria-pressed={selected}
    title={title} onClick={choose}>
    <span><strong>{title}</strong>
      <small>{item.task?.task_id ?? item.subtitle ?? (item.version ? "v" + item.version : "post-dag")}
        {item.duration ? " · " + formatDurationMs(item.duration) : ""}</small>
    </span>
    <Badge variant={tone}>{t(label)}</Badge>
  </button>;
}

// Matching space-around columns keep curve endpoints centered without measuring the DOM on SSE updates.
function Links({ people, items, selected, previous, right }: {
  people: Participant[]; items: Work[]; selected: Selection; previous: number; right: boolean;
}) {
  return <svg className="coop-links" aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">
    {people.map((person, i) => items.map((item, j) => {
      const evidence = person.links.get(item.id);
      if (!evidence) return null;
      const from = (i + .5) * 100 / people.length;
      const to = (j + .5) * 100 / items.length;
      const lit = "person" in selected ? person.name === selected.person : item.id === selected.item;
      const path = right ? `M100 ${from} C45 ${from} 55 ${to} 0 ${to}` : `M0 ${from} C55 ${from} 45 ${to} 100 ${to}`;
      return <path key={person.name + ":" + item.id + ":" + evidence.event_seq}
        d={path} data-lit={lit} data-busy={person.active.has(item.id)}
        data-flow={evidence.event_seq > previous} vectorEffect="non-scaling-stroke"/>;
    }))}
  </svg>;
}

function CollaborationMap({ data, selected, choose, previous }: {
  data: MapData; selected: Selection; choose: (selection: Selection) => void; previous: number;
}) {
  const t = useT();
  const { participants, items } = data;
  const left = participants.filter(p => !p.right);
  const right = participants.filter(p => p.right);
  function column(people: Participant[]) {
    return <div className="coop-column">{people.map(person =>
      <button key={person.name} type="button" className="coop-person"
        aria-pressed={"person" in selected && selected.person === person.name}
        data-busy={person.active.size > 0} onClick={() => choose({ person: person.name })}>
        <Olympian name={person.name} />
        <strong>{person.name}</strong>
        <small>{t(role(person.name))}{person.active.size > 0 && " · " + t("运行中")}</small>
      </button>)}</div>;
  }
  const height = Math.max(items.length * 59, left.length * 124, right.length * 124, 270);
  return <div className="coop-canvas">
    <div className="coop-grid coop-labels" aria-hidden="true">
      <span>{t("参与角色")}</span><span>{t("任务与产物")}</span><span>{t("审查与调度")}</span>
    </div>
    <div className="coop-grid" style={{ height }}>
      {column(left)}
      <Links people={left} items={items} selected={selected} previous={previous} right={false} />
      <div className="coop-column">{items.map(item => <WorkButton key={item.id} item={item}
        selected={"item" in selected && selected.item === item.id} choose={() => choose({ item: item.id })} />)}
        {!items.length && <p className="view-note">{t("尚无可关联的任务或产物。")}</p>}
      </div>
      <Links people={right} items={items} selected={selected} previous={previous} right />
      {column(right)}
    </div>
  </div>;
}

function RoleList({ data, selected, choose }: {
  data: MapData; selected: Selection; choose: (selection: Selection) => void;
}) {
  const t = useT();
  return <div className="coop-roles">
    {data.participants.map(person => {
      const work = data.items.filter(item => person.links.has(item.id));
      return <div className="coop-role" key={person.name}>
        <button className="coop-person" type="button" data-busy={!!person.active.size}
          aria-pressed={"person" in selected && selected.person === person.name}
          onClick={() => choose({ person: person.name })}>
          <Olympian name={person.name} />
          <span><strong>{person.name}</strong><small>{t(role(person.name))}</small></span>
        </button>
        <div className="coop-tags">
          {work.map(item => <button className="btn" type="button" key={item.id}
            aria-pressed={"item" in selected && selected.item === item.id}
            data-busy={person.active.has(item.id)}
            title={item.task ? item.title : t(item.title)} onClick={() => choose({ item: item.id })}>
            {person.active.has(item.id) && "▶ "}{item.task?.task_id ?? t(item.title)}</button>)}
          {!work.length && <small>{t("暂无关联任务或产物")}</small>}
        </div>
        <small>{t("{n} 条记录", { n: person.events.length })}</small>
      </div>;
    })}
  </div>;
}

function Details({ data, person, item, run, workbench, choose, historical }: {
  data: MapData; person?: Participant; item?: Work; run: RunProjection; workbench: Workbench;
  choose: (selection: Selection) => void; historical: boolean;
}) {
  const { t, locale } = useI18n();
  const events = person?.events ?? item?.events ?? [];
  const tools = new Map<string, { count: number; seq: number }>();
  for (const event of events) {
    if (!event.tool) continue;
    const usage = tools.get(event.tool) ?? { count: 0, seq: event.event_seq };
    usage.count++;
    tools.set(event.tool, usage);
  }
  const openEvent = (eventSeq: number) => workbench.openOracleTab(run.run_id, { view: "events", eventSeq });
  const calls = events.filter(e => e.event_type === "budget.settled");
  const tokens = calls.length && calls.every(e => e.tokens !== undefined)
    ? calls.reduce((total, e) => total + (e.tokens ?? 0), 0).toLocaleString(locale) : "—";
  const important = events.filter(e => e.category || e.event_type === "turn.receipt" || (historical && e.time) ||
    e.event_type === "post_dag.repair_applied" || e.event_type?.endsWith(".saved"));
  const evidence = important.length ? important : events;
  const [limit, setLimit] = useState(5);
  const task = item?.task;
  const current = item && run.key_outputs.find(output => output.current && output.kind === item.id);
  const related = data.items.filter(work => person?.links.has(work.id))
    .sort((a, b) => Number(person?.active.has(b.id)) - Number(person?.active.has(a.id)));
  const actors = data.participants.filter(p => item && p.links.has(item.id));
  return <aside className="coop-detail" aria-label={t("协作详情")}>
    <header>
      {person && <Olympian name={person.name} />}
      <div><h3>{person?.name ?? (task ? task.title : t(item?.title ?? ""))}</h3>
        <small>{person ? t(role(person.name)) : task?.task_id ?? item?.subtitle ?? (item?.version ? "v" + item.version : "post-dag")}</small>
      </div>
    </header>
    {historical && <small>{t("仅统计回放时刻之前的记录，回到最新可查看产物。")}</small>}
    {!historical && task && <button type="button" className="btn" onClick={() => {
      workbench.selectTask(task.task_id);
      workbench.setTab("artifacts");
      document.getElementById("dock-title")?.focus();
    }}>{t("查看任务产物")} ↗</button>}
    {!historical && current && <button className="btn" type="button" onClick={() => void workbench.openOutput(current)}>
      {t("查看产物")} ↗</button>}
    {!historical && item?.id === "delivery" && run.delivery_acceptance?.product_verification &&
      <button type="button" className="btn" onClick={() => workbench.showProductEvidence()}>{t("查看实机验证")} ↗</button>}
    <dl>
      <div><dt>{t("已结算调用")}</dt><dd>{calls.length}</dd></div>
      <div><dt>Token</dt><dd>{tokens}</dd></div>
      <div><dt>{t("工具调用")}</dt><dd>{events.filter(e => e.event_type === "agent.tool_finished").length}</dd></div>
    </dl>
    {tools.size > 0 && <div className="coop-tags">{Array.from(tools, ([name, usage]) =>
      <button className="btn" key={name} type="button" title={t("查看事件 {n}", { n: usage.seq })}
        onClick={() => openEvent(usage.seq)}>{name} ×{usage.count} ↗</button>)}</div>}
    {related.length > 0 && <div className="coop-tags">{related.map(work =>
      <button type="button" className="btn" key={work.id} onClick={() => choose({ item: work.id })}>
        {person?.active.has(work.id) && "▶ "}{work.task?.task_id ?? t(work.title)}</button>)}</div>}
    {actors.length > 0 && <div className="coop-tags">{actors.map(actor =>
      <button type="button" className="btn" key={actor.name} onClick={() => choose({ person: actor.name })}>
        {actor.name}</button>)}</div>}
    {!historical && task?.blocker && <Notice level="warn">{publicEvidenceSummary(task.blocker.detail) ?? t("阻塞")}</Notice>}
    <h4>{t("协作记录")}</h4>
    {!evidence.length && <p className="view-note">{t("暂无相关记录。")}</p>}
    {evidence.slice(0, limit).map(e => {
      const rejected = e.passed === false || e.decision === "rejected" || e.category === "故障";
      const verdict = run.post_dag?.latest_argus_verdict;
      const sameReview = !historical && e.task_id === "post-dag" && e.event_type === "review.verdict_recorded" &&
        run.post_dag?.rounds?.filter(r => r.phase === "review").at(-1)?.event_seq === e.event_seq;
      const reason = e.reason ?? (sameReview && verdict?.passed === false ? publicEvidenceSummary(verdict.summary) : undefined);
      return <button className="coop-event" type="button" key={e.event_seq} data-rejected={rejected}
        onClick={() => openEvent(e.event_seq)}>
        <span><strong>{e.label ? t(e.label) : e.event_type === "turn.receipt" ? t("Turn receipt") : e.event_type}</strong>
          <small>{e.actor}{e.task_id && !e.actor?.endsWith(":" + e.task_id) ? " · " + e.task_id : ""}</small>
          {rejected && <small>{reason ?? (e.important ? t("{n} 项重要问题", { n: e.important }) : t("未记录具体原因"))}</small>}
        </span><code>#{e.event_seq} ↗</code>
      </button>;
    })}
    {limit < evidence.length && <button type="button" className="btn" onClick={() => setLimit(limit + 8)}>{t("更多记录")}</button>}
  </aside>;
}

export function CollaborationView({ projection: run, workbench }: { projection: RunProjection; workbench: Workbench }) {
  const t = useT();
  const { history, failed, loading, retry } = useRunEventHistory(run.run_id, run.latest_event_seq, true, collaborationEvent);
  const last = useRef<{ run: RunProjection; rows: Evidence[]; replay?: Playback } | null>(null);
  const ready = history?.through === run.latest_event_seq;
  const fresh = useMemo(() => ready && history
    ? { run, rows: history.rows, replay: buildPlayback(run, history.rows) } : null, [run, history, ready]);
  useEffect(() => { if (fresh) last.current = fresh; }, [fresh]);
  const snapshot = fresh ?? last.current;
  return <section className="view coop" data-pane="collaboration" aria-label={t("智能体协作地图")}>
    {loading && <p role="status">{t("正在读取完整历史…")}</p>}
    {failed && <Notice level="warn">{t("未能读取完整历史。")} <button type="button" className="btn" onClick={retry}>{t("重试")}</button></Notice>}
    {snapshot && <LinkedViews key={snapshot.run.plan?.content_hash} {...snapshot} workbench={workbench} ready={ready} />}
  </section>;
}

const views = { timeline: "执行时序", roles: "角色分工", map: "协作地图", decisions: "升级与决策" } as const;
type View = keyof typeof views;

function LinkedViews({ run, rows, replay, workbench, ready }: {
  run: RunProjection; rows: Evidence[]; replay?: Playback; workbench: Workbench; ready: boolean;
}) {
  const t = useT();
  const completed = run.status === "completed" && !!replay;
  const [view, setView] = useState<View>(completed ? "timeline" : "map");
  const [selection, select] = useState<Selection | null>(null);
  const control = usePlayback(replay, completed ? replay.peakAt ?? replay.first : null);
  const { cursor } = control;
  const previous = useRef({ seq: run.latest_event_seq, historical: false });
  const offset = cursor === null ? 0 : rows.findIndex(row => row.us !== undefined && row.us <= cursor);
  const historical = cursor !== null;
  // Rebuild the evidence projection only when the playhead crosses an event.
  const data = useMemo(() => collaborationMap(run, historical ? rows.slice(offset) : rows,
    historical ? replay : undefined), [run, rows, offset, historical, replay]);
  const through = rows[offset]?.event_seq ?? run.latest_event_seq;
  const before = previous.current.historical === historical ? previous.current.seq : Infinity;
  useEffect(() => { previous.current = { seq: through, historical }; }, [through, historical]);
  const { participants, items } = data;
  const missing = [...roles.keys()].filter(name => name !== "intake" &&
    !participants.some(p => p.name.replace(/^Hephaestus-\d+$/, "Hephaestus") === name));
  const quiet = selection && "person" in selection && missing.includes(selection.person) ? selection.person : undefined;
  const follow = historical && !selection ? items.find(i => i.status === "running") : undefined;
  const item = selection && "item" in selection ? items.find(i => i.id === selection.item) : follow;
  const person = item ? undefined : (selection && "person" in selection
    ? participants.find(p => p.name === selection.person) : undefined) ??
    participants.find(p => p.active.size) ?? participants.find(p => p.events.some(e => e.passed === false)) ??
    participants.at(0);
  const chosen = item ?? (!person ? items[0] : undefined);
  const selected = quiet ? { person: quiet } : person ? { person: person.name } : { item: chosen?.id ?? "" };
  const detail = useRef<HTMLDivElement>(null);
  function choose(next: Selection) {
    select(next);
    const node = detail.current;
    if (node && node.getBoundingClientRect().top > (node.previousElementSibling?.getBoundingClientRect().top ?? Infinity)) {
      node.focus({ preventScroll: true });
      node.scrollIntoView({ block: "start" });
    }
  }
  const waiting = ready && run.status === "awaiting_human" && (run.hitl_banner || Object.keys(run.approval_reviews ?? {}).length);
  const selectedId = "item" in selected ? selected.item : undefined;
  return <>
    <header className="view-head">
      <div className="coop-tags">
        <h2 className="view-title">{t("智能体协作地图")}</h2>
        <div className="architecture-switch">
          {(Object.keys(views) as View[]).map(key =>
            <button type="button" className="btn" key={key} aria-pressed={view === key} onClick={() => {
              if (key === "decisions") control.seek(cursor);
              setView(key);
            }}>{t(views[key])}</button>)}
        </div>
      </div>
      <div className="view-head-meta">
        {view !== "decisions" && !historical && waiting ? <button type="button" className="btn coop-wait"
          onClick={focusResolution}>{t("待人工处理")} ↗</button> : null}
        {view !== "decisions" && !!replay && <Badge>{t("已观测峰值并行")} {replay.peak}</Badge>}
        <Badge>{t("已读取至事件 #{n}", { n: view === "decisions" ? run.latest_event_seq : through })}</Badge>
      </div>
    </header>
    {view === "decisions" ? <DecisionCenter run={run} workbench={workbench} rows={ready ? rows : undefined} /> :
      participants.length || items.length ? <>
      {replay && <PlaybackControls replay={replay} control={control} selected={selectedId}
        select={id => select(id ? { item: id } : null)} />}
      {view !== "timeline" && <>
        <p className="view-note">{t(view === "map"
          ? "点选角色或任务查看证据。连线表示事件记录中的参与关系，同一角色的调用合并统计。"
          : "按角色汇总参与记录。同一角色可关联多个任务，实际并行请看执行时序。")}</p>
        {missing.length > 0 && <div className="coop-tags coop-quiet">
          <small>{t(historical ? "此刻尚无参与记录" : "本次未记录参与")}</small>
          {missing.map(name => <button key={name} type="button" className="btn" aria-pressed={quiet === name}
            onClick={() => choose({ person: name })}><Olympian name={name} />{name}</button>)}
        </div>}
      </>}
      <div className="coop-layout">
        {view === "timeline" ? replay ?
          <AttemptChart replay={replay} cursor={cursor} selected={selectedId} actor={quiet ? undefined : person}
            tasks={run.dag.nodes}
            choose={(id, at) => { control.seek(at); choose({ item: id }); }} />
          : <Notice>{t("当前计划缺少可核对的起止时间，暂不能回放。可查看角色分工和协作地图。")}</Notice>
          : view === "roles" ? <RoleList data={data} selected={selected} choose={choose} />
          : <CollaborationMap data={data} selected={selected} choose={choose}
            previous={before} />}
        <div ref={detail} tabIndex={-1} className="coop-info">
          {quiet ? <aside className="coop-detail" aria-label={t("协作详情")}>
            <header><Olympian name={quiet} /><div><h3>{quiet}</h3><small>{t(role(quiet))}</small></div></header>
            <p className="view-note">{t(historical ? "此刻尚无参与记录" : "本次运行未记录该角色的参与事件。")}</p>
          </aside> : <Details key={person ? "actor:" + person.name : chosen?.id} data={data}
            person={person} item={chosen} run={run} workbench={workbench} choose={choose} historical={historical} />}
        </div>
      </div>
    </> : <Notice>{t("尚无协作记录。")}</Notice>}
  </>;
}

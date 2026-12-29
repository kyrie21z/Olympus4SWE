import { AlertCircle, Check, Copy } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { RunProjection } from "../api/types";
import { useRunEventHistory } from "../api/useRunEventHistory";
import { useI18n } from "../i18n";
import { copyTextToClipboard } from "../lib/clipboard";
import { createEventEvidenceProjector } from "../lib/eventEvidence";
import {
  isEditableKeyboardTarget,
  resolveEventNavDirection,
  resolveEventNavStep,
} from "../lib/eventKeyboardNav";
import { eventLink } from "../lib/eventLink";
import type { Workbench } from "../state/workbench";
import { Notice } from "./ui";
import "../styles/event-browser.css";

const PAGE_SIZE = 12;
const COPY_FEEDBACK_MS = 1800;

const filters = [
  ["task_id", "筛选任务", "全部任务"],
  ["actor", "筛选 Agent", "全部 Agent"],
  ["stage", "筛选阶段", "全部阶段"],
  ["event_type", "筛选事件类型", "全部类型"],
] as const;
type Filter = typeof filters[number][0];
type CopyKind = "evidence" | "json" | "link";
type CopyFeedback = { key: string; state: "copied" | "failed" };

export function EventBrowser({ projection, workbench, onReplay, initialSeq }: {
  projection: RunProjection; workbench: Workbench; onReplay: (seq: number) => void; initialSeq?: number;
}) {
  const { locale, t } = useI18n();
  const projectEvidence = useMemo(
    () => createEventEvidenceProjector(),
    [projection.run_id],
  );
  const { history, failed, loading, retry } = useRunEventHistory(
    projection.run_id, projection.latest_event_seq, true, projectEvidence,
  );
  const [all, setAll] = useState(initialSeq !== undefined);
  const [search, setSearch] = useState(initialSeq === undefined ? "" : `#${initialSeq}`);
  const [selected, setSelected] = useState<Partial<Record<Filter, string>>>({});
  const [page, setPage] = useState(0);
  const [activeSeq, setActiveSeq] = useState<number | null>(initialSeq ?? null);
  const [copyFeedback, setCopyFeedback] = useState<CopyFeedback | null>(null);

  const sectionRef = useRef<HTMLElement>(null);
  const itemRefs = useRef<Map<number, HTMLLIElement>>(new Map());
  const detailsRefs = useRef<Map<number, HTMLDetailsElement>>(new Map());
  const pendingScrollSeqRef = useRef<number | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const rows = useMemo(() => {
    if (history) return history.rows;
    const project = createEventEvidenceProjector();
    return projection.events
      .filter(event => event.run_id === projection.run_id && event.event_seq <= projection.latest_event_seq)
      .map(project)
      .reverse();
  }, [history, projection.events, projection.latest_event_seq, projection.run_id]);
  const options = useMemo(() => filters.map(([field]) => {
    const values = rows.map(({ record }) => record[field]).filter(value => value !== undefined);
    return [...new Set(values)].sort((a, b) => a.localeCompare(b, locale));
  }), [rows, locale]);
  const query = search.trim().toLocaleLowerCase(locale);
  const exactSeq = /^#?\d+$/.test(query) ? Number(query.replace(/^#/, "")) : undefined;
  const visible = useMemo(() => rows.filter(({ record, keyEvent, label, category }) => {
    if ((!all && !keyEvent) || filters.some(([field]) => selected[field] && selected[field] !== record[field])) return false;
    if (exactSeq !== undefined) return record.event_seq === exactSeq;
    return !query || [record.event_type, record.stage, record.actor, record.task_id, record.node,
      record.pause_kind, record.tool, record.reason, record.summary,
      label ? t(label) : "", category ? t(category) : ""].some(value => value?.toLocaleLowerCase(locale).includes(query));
  }), [all, exactSeq, locale, query, rows, selected, t]);
  const totalPages = Math.max(1, Math.ceil(visible.length / PAGE_SIZE));
  const last = totalPages - 1;
  const current = Math.min(page, last);
  const pageItems = useMemo(
    () => visible.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE),
    [current, visible],
  );
  const dateFormat = useMemo(
    () => new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "medium" }),
    [locale],
  );
  const taskIds = useMemo(
    () => new Set(projection.dag.nodes.map(node => node.task_id)),
    [projection.dag.nodes],
  );

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (visible.length === 0) return;
      if (document.querySelector('dialog[open], [aria-modal="true"]')) return;
      if (
        event.target instanceof Element &&
        event.target !== document.body &&
        event.target !== document.documentElement &&
        !sectionRef.current?.contains(event.target)
      ) {
        return;
      }

      const direction = resolveEventNavDirection(event);
      if (direction) {
        const currentIndex =
          activeSeq === null
            ? -1
            : pageItems.findIndex(({ record }) => record.event_seq === activeSeq);
        const step = resolveEventNavStep({
          direction,
          currentIndex,
          pageItemCount: pageItems.length,
          currentPage: current,
          totalPages,
          pageSize: PAGE_SIZE,
          totalItems: visible.length,
        });
        if (!step) return;
        const targetItem = visible[step.page * PAGE_SIZE + step.indexInPage];
        if (!targetItem) return;
        event.preventDefault();
        pendingScrollSeqRef.current = targetItem.record.event_seq;
        if (step.page !== current) {
          setPage(step.page);
        }
        setActiveSeq(targetItem.record.event_seq);
        return;
      }

      if (
        event.key === "Enter" &&
        !event.defaultPrevented &&
        !event.isComposing &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.altKey &&
        !event.shiftKey &&
        activeSeq !== null &&
        !isEditableKeyboardTarget(event.target)
      ) {
        const targetEl = event.target instanceof HTMLElement ? event.target : null;
        if (targetEl?.closest("button, a, summary, pre")) return;
        const details = detailsRefs.current.get(activeSeq);
        if (details) {
          event.preventDefault();
          details.open = !details.open;
        }
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeSeq, current, pageItems, totalPages, visible]);

  useEffect(() => {
    if (activeSeq === null || pendingScrollSeqRef.current !== activeSeq) return;
    const item = itemRefs.current.get(activeSeq);
    if (!item) return;
    pendingScrollSeqRef.current = null;
    if (typeof item.scrollIntoView === "function") {
      item.scrollIntoView({ block: "nearest" });
    }
    item.querySelector<HTMLElement>("summary")?.focus({ preventScroll: true });
  }, [activeSeq, current, pageItems]);

  async function copy(text: string, kind: CopyKind, feedbackKey: string) {
    const ok = await copyTextToClipboard(text);
    setCopyFeedback({ key: feedbackKey, state: ok ? "copied" : "failed" });
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      copyTimerRef.current = null;
      setCopyFeedback(currentFeedback => (currentFeedback?.key === feedbackKey ? null : currentFeedback));
    }, COPY_FEEDBACK_MS);

    if (kind === "link") {
      workbench.toast(t(ok ? "已复制事件链接" : "无法复制事件链接"));
    } else if (kind === "json") {
      workbench.toast(t(ok ? "已复制事件 JSON" : "无法复制事件 JSON"));
    } else {
      workbench.toast(t(ok ? "已复制事件证据" : "无法复制事件证据"));
    }
  }

  function feedbackFor(key: string): "copied" | "failed" | undefined {
    return copyFeedback?.key === key ? copyFeedback.state : undefined;
  }

  function renderCopyIcon(state: "copied" | "failed" | undefined) {
    if (state === "copied") return <Check className="event-browser-icon" aria-hidden="true" />;
    if (state === "failed") return <AlertCircle className="event-browser-icon" aria-hidden="true" />;
    return <Copy className="event-browser-icon" aria-hidden="true" />;
  }

  return <section ref={sectionRef} id="view-events" className="view event-browser" aria-labelledby="events-title">
    <header className="view-head">
      <h2 className="view-title" id="events-title">{t("运行事件")}</h2>
      {history && <span className="event-browser-through">{t("已读取至事件 #{n}", { n: history.through })}</span>}
    </header>
    <div className="event-browser-tools">
      <div className="event-browser-search">
        <input className="field" type="search" aria-label={t("搜索运行事件")}
          placeholder={t("搜索事件号、任务、Agent 或关键词")} value={search} maxLength={180}
          onChange={e => { setSearch(e.target.value); if (e.target.value.trim()) setAll(true); setPage(0); }} />
        <div className="event-browser-scope" role="group" aria-label={t("事件范围")}>
          <button type="button" className="btn" aria-pressed={!all}
            onClick={() => { setAll(false); setPage(0); }}>{t("关键事件")}</button>
          <button type="button" className="btn" aria-pressed={all}
            onClick={() => { setAll(true); setPage(0); }}>{t("全部事件")}</button>
        </div>
      </div>
      <div className="event-browser-filters">
        {filters.map(([field, label, placeholder], index) => <label key={field}>
          {t(label)}
          <select className="field" value={selected[field] ?? ""} onChange={e => {
            const value = e.target.value;
            setSelected({ ...selected, [field]: value });
            if (field === "event_type" && value) setAll(true);
            setPage(0);
          }}>
            <option value="">{t(placeholder)}</option>
            {options[index].map(value => <option value={value} key={value}>{value}</option>)}
          </select>
        </label>)}
      </div>
    </div>
    {loading && <p className="card-note" role="status">{t("正在读取完整历史…")}</p>}
    {failed && <div className="event-browser-warning" role="alert">
      <span>{t("未能读取完整历史。")}</span><button type="button" className="btn" onClick={retry}>{t("重试")}</button>
    </div>}
    {!history && rows.length > 0 && <Notice level="info">{t("暂时显示快照中的最近 {n} 条事件。", { n: rows.length })}</Notice>}
    <div className="event-browser-meta-row">
      <p className="event-browser-count" role="status">{t("匹配 {found} 条 · 已读取 {total} 条", { found: visible.length, total: rows.length })}</p>
      {visible.length > 0 && (
        <span className="event-browser-kbd-hint">
          <kbd>j</kbd><kbd>k</kbd> {t("切换事件")} · <kbd>Enter</kbd> {t("展开详情")}
        </span>
      )}
    </div>
    {!visible.length && !loading && <Notice level="info">{t("当前已读取的记录中没有匹配事件。")}</Notice>}
    {visible.length > 0 && <ol className="event-browser-list" aria-label={t("运行事件")}>
      {pageItems.map(({ record, label, category }) => {
        const evidence = JSON.stringify(record, null, 2);
        const link = eventLink(projection.run_id, record.event_seq);
        const taskId = record.task_id;
        const metadata = [record.actor, taskId, record.node, record.stage, record.tool].filter(Boolean).join(" · ");
        const isSelected = activeSeq === record.event_seq;
        const summaryJsonKey = `${record.event_seq}:summary-json`;
        const detailJsonKey = `${record.event_seq}:detail-json`;
        const evidenceKey = `${record.event_seq}:evidence`;
        const linkKey = `${record.event_seq}:link`;
        const summaryJsonState = feedbackFor(summaryJsonKey);
        const detailJsonState = feedbackFor(detailJsonKey);
        const evidenceState = feedbackFor(evidenceKey);
        const linkState = feedbackFor(linkKey);

        return <li
          key={record.event_seq}
          ref={(el) => {
            if (el) itemRefs.current.set(record.event_seq, el);
            else itemRefs.current.delete(record.event_seq);
          }}
          data-event-seq={record.event_seq}
          data-selected={isSelected ? "true" : undefined}
          aria-current={isSelected ? "true" : undefined}
        >
          <details
            ref={(el) => {
              if (el) detailsRefs.current.set(record.event_seq, el);
              else detailsRefs.current.delete(record.event_seq);
            }}
            open={record.event_seq === initialSeq || undefined}
          >
            <summary onClick={() => setActiveSeq(record.event_seq)}>
              <code>#{record.event_seq}</code>
              <span className="event-browser-main"><strong>{label ? t(label) : record.event_type ?? t("事件类型未显示")}</strong>
                {metadata && <small>{metadata}</small>}
              </span>
              {category && (
                <span className="event-browser-category" data-variant={category === "故障" ? "warn" : "muted"}>
                  <span className="event-browser-category-dot" aria-hidden="true" />
                  <span>{t(category)}</span>
                </span>
              )}
              {record.created_at && <time dateTime={record.created_at}>{dateFormat.format(new Date(record.created_at))}</time>}
              <button
                type="button"
                className="btn event-browser-quick-copy"
                data-copy-action="json"
                data-copy-state={summaryJsonState}
                aria-label={t("复制事件 #{n} JSON", { n: record.event_seq })}
                title={t("复制原始事件 JSON")}
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setActiveSeq(record.event_seq);
                  void copy(evidence, "json", summaryJsonKey);
                }}
              >
                {renderCopyIcon(summaryJsonState)}
                <span>
                  {summaryJsonState === "copied"
                    ? t("已复制")
                    : summaryJsonState === "failed"
                      ? t("复制失败")
                      : t("复制 JSON")}
                </span>
              </button>
            </summary>
            <div className="event-browser-detail">
              {record.summary && <p>{record.summary}</p>}
              <div className="event-browser-json-block">
                <div className="event-browser-json-bar">
                  <span className="event-browser-json-label">JSON</span>
                  <button
                    type="button"
                    className="btn event-browser-copy-btn"
                    data-copy-action="raw-json"
                    data-copy-state={detailJsonState}
                    onClick={() => void copy(evidence, "json", detailJsonKey)}
                  >
                    {renderCopyIcon(detailJsonState)}
                    <span>
                      {detailJsonState === "copied"
                        ? t("已复制")
                        : detailJsonState === "failed"
                          ? t("复制失败")
                          : t("复制原始 JSON")}
                    </span>
                  </button>
                </div>
                <pre tabIndex={0} aria-label={t("事件证据")}>{evidence}</pre>
              </div>
              <div className="event-browser-actions">
                {taskId && taskIds.has(taskId) && <button type="button" className="btn"
                  onClick={() => { workbench.selectTask(taskId); document.getElementById("dock-title")?.focus(); }}>
                  {t("打开任务")}
                </button>}
                <button type="button" className="btn" onClick={() => onReplay(record.event_seq)}>{t("在复盘中查看")}</button>
                <button
                  type="button"
                  className="btn event-browser-copy-btn"
                  data-copy-state={evidenceState}
                  aria-label={t("复制事件证据")}
                  onClick={() => void copy(evidence, "evidence", evidenceKey)}
                >
                  {renderCopyIcon(evidenceState)}
                  <span>
                    {evidenceState === "copied"
                      ? t("已复制")
                      : evidenceState === "failed"
                        ? t("复制失败")
                        : t("复制事件证据")}
                  </span>
                </button>
                {link && <button
                  type="button"
                  className="btn event-browser-copy-btn"
                  data-copy-state={linkState}
                  aria-label={t("复制事件链接")}
                  onClick={() => void copy(link, "link", linkKey)}
                >
                  {renderCopyIcon(linkState)}
                  <span>
                    {linkState === "copied"
                      ? t("已复制")
                      : linkState === "failed"
                        ? t("复制失败")
                        : t("复制事件链接")}
                  </span>
                </button>}
              </div>
            </div>
          </details>
        </li>;
      })}
    </ol>}
    {last > 0 && <nav className="event-browser-pages" aria-label={t("事件分页")}>
      <button type="button" className="btn" disabled={current === 0} onClick={() => setPage(current - 1)}>{t("较新记录")}</button>
      <span>{current + 1} / {last + 1}</span>
      <button type="button" className="btn" disabled={current === last} onClick={() => setPage(current + 1)}>{t("较早记录")}</button>
    </nav>}
  </section>;
}

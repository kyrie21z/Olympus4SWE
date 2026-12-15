import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ApiError } from "../api/client";
import { useZeusStream } from "../api/useZeusStream";
import {
  createZeusThread,
  getZeusThread,
  getZeusTurn,
  sendZeusMessage,
  type EscalationView,
  type ZeusDelegationView,
  type ZeusMessageView,
  type ZeusProjectView,
  type ZeusStreamSnapshot,
  type ZeusThreadDetailResponse,
  type ZeusTurnStatus,
} from "../api/zeusClient";
import { LocaleToggle, useT } from "../i18n";
import type { View } from "../lib/labels";
import type { AppRoute } from "../state/routes";
import type { Theme } from "../state/workbench";
import { EngineBudgetPopover } from "./EngineBudgetPopover";
import { EscalationRulingCard } from "./EscalationRulingCard";

export interface NyxOpenRequest {
  tab?: "profile" | "projects" | "lessons" | "search";
  docRef?: string;
  searchQuery?: string;
}

export interface ZeusShellProps {
  threadId?: string;
  sse: boolean;
  theme: Theme;
  onToggleTheme: () => void;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onOpenNyx: (req?: NyxOpenRequest) => void;
}

type TimelineItem =
  | { kind: "message"; sortKey: string; rank: number; data: ZeusMessageView }
  | { kind: "delegation"; sortKey: string; rank: number; data: ZeusDelegationView }
  | { kind: "escalation"; sortKey: string; rank: number; data: EscalationView };

function extractToolName(call: Record<string, unknown>): string {
  for (const key of ["name", "tool", "tool_name"]) {
    const val = call[key];
    if (typeof val === "string" && val.trim()) return val.trim();
  }
  return "tool";
}

function summarizeToolCall(call: Record<string, unknown>): string {
  const name = extractToolName(call);
  const args = call.arguments ?? call.args ?? call.input;
  if (args && typeof args === "object") {
    const record = args as Record<string, unknown>;
    const highlight =
      record.project_slug ?? record.project ?? record.query ?? record.slug ?? record.title;
    if (typeof highlight === "string" && highlight.trim()) {
      return `${name}(${highlight.trim()})`;
    }
  }
  return name;
}

function nyxProvenanceForMessage(msg: ZeusMessageView): "recall" | "update" | null {
  const calls = msg.tool_calls || [];
  let hasRecall = false;
  let hasUpdate = false;
  for (const call of calls) {
    const name = extractToolName(call);
    if (name === "recall_memory") hasRecall = true;
    if (name === "update_global_context") hasUpdate = true;
  }
  if (hasUpdate) return "update";
  if (hasRecall) return "recall";
  return null;
}

function delegationTone(status: ZeusDelegationView["status"]): "ok" | "warn" | "bad" | "muted" {
  if (status === "awaiting_human" || status === "paused") return "warn";
  if (status === "running" || status === "dispatched" || status === "completed") return "ok";
  if (status === "failed") return "bad";
  return "muted";
}

function projectTone(project: ZeusProjectView): "warn" | "ok" | "muted" {
  if (project.pending_escalation_count > 0) return "warn";
  if (project.active_delegation_count > 0) return "ok";
  return "muted";
}

export function ZeusShell({
  threadId,
  sse,
  theme,
  onToggleTheme,
  onNavigate,
  onOpenNyx,
}: ZeusShellProps) {
  const t = useT();
  const [snapshot, setSnapshot] = useState<ZeusStreamSnapshot | null>(null);
  const [detail, setDetail] = useState<ZeusThreadDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  const [sidebarOpen, setSidebarOpen] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth >= 820 : true,
  );
  const [peekOpen, setPeekOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [localTurn, setLocalTurn] = useState<ZeusTurnStatus | null>(null);

  const composerRef = useRef<HTMLTextAreaElement>(null);
  const peekWrapRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const lastFingerprintRef = useRef<string>("");
  const loadSeqRef = useRef<number>(0);
  const trackedTurnRef = useRef<ZeusTurnStatus | null>(null);
  const lastSubmittedRef = useRef<{ threadId: string; text: string } | null>(null);

  const activeThreadId = threadId ?? null;

  const setTrackedTurn = useCallback((turn: ZeusTurnStatus | null) => {
    trackedTurnRef.current = turn;
    setLocalTurn(turn);
  }, []);

  const restoreDraftIfUnpersisted = useCallback(
    (id: string, messages: ZeusMessageView[]) => {
      const submitted = lastSubmittedRef.current;
      if (!submitted || submitted.threadId !== id) return;
      const tail = messages[messages.length - 1];
      const persistedAtTail =
        tail?.role === "user" && tail.content.trim() === submitted.text.trim();
      if (!persistedAtTail) {
        setDraft((prev) => (prev.trim() ? prev : submitted.text));
      }
    },
    [],
  );

  const loadThread = useCallback(async (id: string) => {
    const seq = ++loadSeqRef.current;
    setDetailLoading(true);
    setDetailError(null);
    try {
      const next = await getZeusThread(id);
      if (seq !== loadSeqRef.current) return;
      setDetail(next);
      if (next.active_turn) {
        setTrackedTurn(next.active_turn);
        return;
      }
      const prevTurn = trackedTurnRef.current;
      if (prevTurn && prevTurn.thread_id === id) {
        if (prevTurn.status === "failed") {
          restoreDraftIfUnpersisted(id, next.messages);
          return;
        }
        if (prevTurn.status === "running") {
          try {
            const turnRes = await getZeusTurn(prevTurn.turn_id);
            if (seq !== loadSeqRef.current) return;
            if (turnRes.turn.status === "failed") {
              setTrackedTurn(turnRes.turn);
              restoreDraftIfUnpersisted(id, next.messages);
              return;
            }
            if (turnRes.turn.status === "running") {
              setTrackedTurn(turnRes.turn);
              return;
            }
          } catch {
            // Fall through to clear stale turn reference.
          }
        }
      }
      if (lastSubmittedRef.current?.threadId === id) {
        lastSubmittedRef.current = null;
      }
      setTrackedTurn(null);
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      setDetailError(err instanceof Error ? err.message : t("加载 Zeus 对话详情失败"));
    } finally {
      if (seq === loadSeqRef.current) {
        setDetailLoading(false);
      }
    }
  }, [restoreDraftIfUnpersisted, setTrackedTurn, t]);

  useEffect(() => {
    if (!activeThreadId) {
      loadSeqRef.current += 1;
      setDetail(null);
      setTrackedTurn(null);
      setDetailError(null);
      lastFingerprintRef.current = "";
      return;
    }
    if (trackedTurnRef.current && trackedTurnRef.current.thread_id !== activeThreadId) {
      setTrackedTurn(null);
    }
    void loadThread(activeThreadId);
  }, [activeThreadId, loadThread, setTrackedTurn]);

  const handleSnapshot = useCallback(
    (next: ZeusStreamSnapshot) => {
      setSnapshot(next);
      if (!activeThreadId) return;
      const summary = next.threads.find((th) => th.thread_id === activeThreadId);
      const activeTurn = next.active_turns.find((turn) => turn.thread_id === activeThreadId);
      const pendingIds = next.pending_escalations
        .filter((esc) => esc.zeus_thread_id === activeThreadId)
        .map((esc) => `${esc.escalation_id}:${esc.status}:${esc.updated_at}`)
        .join(",");
      const fingerprint = [
        summary?.updated_at ?? "",
        summary?.message_count ?? 0,
        summary?.status ?? "",
        summary?.active_turn_id ?? "",
        summary?.pending_escalation_count ?? 0,
        activeTurn?.turn_id ?? "",
        activeTurn?.status ?? "",
        next.running_delegation_count,
        pendingIds,
      ].join("|");
      if (fingerprint !== lastFingerprintRef.current) {
        lastFingerprintRef.current = fingerprint;
        void loadThread(activeThreadId);
      }
    },
    [activeThreadId, loadThread],
  );

  useZeusStream(
    { apply: handleSnapshot },
    { enabled: true, sse },
  );

  // Track active turn directly until terminal state so fast failures never miss SSE sampling.
  useEffect(() => {
    if (!localTurn || localTurn.status !== "running" || !activeThreadId) return;
    let cancelled = false;
    const pollTurn = () => {
      void getZeusTurn(localTurn.turn_id)
        .then((res) => {
          if (cancelled) return;
          if (res.turn.status === "failed") {
            setTrackedTurn(res.turn);
            void loadThread(activeThreadId);
          } else if (res.turn.status === "completed") {
            setTrackedTurn(null);
            if (lastSubmittedRef.current?.threadId === activeThreadId) {
              lastSubmittedRef.current = null;
            }
            void loadThread(activeThreadId);
          }
        })
        .catch(() => {});
    };
    const timer = window.setInterval(pollTurn, 400);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [localTurn, activeThreadId, loadThread, setTrackedTurn]);

  // Close Peek & Reply popover on Escape or outside click.
  useEffect(() => {
    if (!peekOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (peekWrapRef.current && !peekWrapRef.current.contains(event.target as Node)) {
        setPeekOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPeekOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [peekOpen]);

  const threads = snapshot?.threads ?? [];
  const projects = snapshot?.projects ?? [];
  const pendingEscalations = snapshot?.pending_escalations ?? [];
  const pendingCount = snapshot?.pending_escalation_count ?? pendingEscalations.length;
  const runningCount = snapshot?.running_delegation_count ?? 0;

  const activeTurn: ZeusTurnStatus | null = useMemo(() => {
    if (detail?.active_turn) return detail.active_turn;
    if (activeThreadId && snapshot?.active_turns) {
      const found = snapshot.active_turns.find((turn) => turn.thread_id === activeThreadId);
      if (found) return found;
    }
    return localTurn;
  }, [detail?.active_turn, activeThreadId, snapshot?.active_turns, localTurn]);

  const isTurnRunning = activeTurn?.status === "running" || sending;

  const timeline: TimelineItem[] = useMemo(() => {
    if (!detail) return [];
    const items: TimelineItem[] = [];
    for (const msg of detail.messages) {
      items.push({
        kind: "message",
        sortKey: msg.created_at,
        rank: msg.role === "user" ? 1 : 2,
        data: msg,
      });
    }
    for (const del of detail.delegations) {
      items.push({
        kind: "delegation",
        sortKey: del.created_at,
        rank: 3,
        data: del,
      });
    }
    for (const esc of detail.escalations) {
      items.push({
        kind: "escalation",
        sortKey: esc.created_at,
        rank: 4,
        data: esc,
      });
    }
    items.sort((a, b) => {
      const cmp = a.sortKey.localeCompare(b.sortKey);
      return cmp !== 0 ? cmp : a.rank - b.rank;
    });
    return items;
  }, [detail]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [timeline.length]);

  const mentionMatch = /(?:^|\s)@([A-Za-z0-9_-]*)$/.exec(draft);
  const mentionSuggestions = useMemo(() => {
    if (!mentionMatch) return [];
    const prefix = mentionMatch[1].toLowerCase();
    return projects
      .filter((p) => !p.is_archived && p.slug.toLowerCase().startsWith(prefix))
      .slice(0, 6);
  }, [mentionMatch, projects]);

  function insertProjectMention(slug: string) {
    setDraft((prev) => {
      if (/(?:^|\s)@[A-Za-z0-9_-]*$/.test(prev)) {
        return prev.replace(/@[A-Za-z0-9_-]*$/, `@${slug} `);
      }
      const sep = prev.length === 0 || /\s$/.test(prev) ? "" : " ";
      return `${prev}${sep}@${slug} `;
    });
    composerRef.current?.focus();
  }

  async function handleNewThread() {
    setSendError(null);
    try {
      const created = await createZeusThread({});
      onNavigate({ kind: "zeus", threadId: created.thread.thread_id });
      composerRef.current?.focus();
    } catch (err) {
      setSendError(err instanceof Error ? err.message : t("创建 Zeus 对话失败"));
    }
  }

  async function submitMessage(rawText: string) {
    const text = rawText.trim();
    if (!text || isTurnRunning) return;

    // `/recall <query>` shortcut directly opens Nyx search
    if (text === "/recall" || text.startsWith("/recall ")) {
      const query = text.slice("/recall".length).trim();
      setDraft("");
      onOpenNyx({ tab: "search", searchQuery: query });
      return;
    }

    setSending(true);
    setSendError(null);
    try {
      let targetThreadId = activeThreadId;
      if (!targetThreadId) {
        const title = text.slice(0, 48);
        const created = await createZeusThread({ title });
        targetThreadId = created.thread.thread_id;
        onNavigate({ kind: "zeus", threadId: targetThreadId });
      }
      lastSubmittedRef.current = { threadId: targetThreadId, text };
      const accepted = await sendZeusMessage(targetThreadId, { message: text });
      setDraft("");
      setTrackedTurn(accepted.turn);
      await loadThread(targetThreadId);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setSendError(t("Zeus 正在思考并调用控制工具…"));
        if (activeThreadId) void loadThread(activeThreadId);
      } else {
        setSendError(err instanceof Error ? err.message : t("发送消息给 Zeus 失败"));
      }
    } finally {
      setSending(false);
    }
  }

  function handleRetryFailedTurn() {
    const submittedForThread =
      lastSubmittedRef.current?.threadId === activeThreadId
        ? lastSubmittedRef.current.text.trim()
        : "";
    const msgs = detail?.messages ?? [];
    const tailMsg = msgs[msgs.length - 1];
    const unansweredTailUser = tailMsg?.role === "user" ? tailMsg.content.trim() : "";
    const retryText = draft.trim() || submittedForThread || unansweredTailUser;
    if (retryText) {
      setTrackedTurn(null);
      void submitMessage(retryText);
    }
  }

  function handleNavigateRun(runId: string, view: View = "topology") {
    onNavigate({ kind: "run", runId, view });
  }

  function handleEscalationResolved() {
    if (activeThreadId) {
      void loadThread(activeThreadId);
    }
  }

  function handleOpenNyxRef(ref: string) {
    onOpenNyx({ docRef: ref });
  }

  return (
    <div
      id="zeus-shell"
      className="zeus-shell"
      data-sidebar={sidebarOpen ? "open" : "closed"}
    >
      <header className="zeus-topbar">
        <div className="zeus-topbar-left">
          <button
            type="button"
            id="zeus-sidebar-toggle"
            className="btn btn-quiet zeus-icon-btn"
            aria-label={t("展开或收起侧边栏")}
            aria-expanded={sidebarOpen}
            onClick={() => setSidebarOpen((prev) => !prev)}
          >
            ☰
          </button>

          <div className="zeus-brand">
            <span
              className="zeus-dot"
              data-tone={isTurnRunning ? "live" : pendingCount > 0 ? "warn" : "ok"}
              aria-hidden="true"
            />
            <h1 className="zeus-title">{t("Zeus · 主控对话")}</h1>
          </div>

          <div className="zeus-popover-wrap" ref={peekWrapRef}>
            <button
              type="button"
              id="zeus-live-capsule"
              className="zeus-live-capsule"
              data-pending={pendingCount > 0 ? "true" : "false"}
              aria-expanded={peekOpen}
              aria-haspopup="dialog"
              onClick={() => setPeekOpen((prev) => !prev)}
            >
              <span
                className="zeus-dot"
                data-tone={pendingCount > 0 ? "warn" : runningCount > 0 ? "live" : "muted"}
                aria-hidden="true"
              />
              <span>
                {t("{running} 项推进中 · {pending} 项待裁决", {
                  running: runningCount,
                  pending: pendingCount,
                })}
              </span>
            </button>

            {peekOpen && (
              <div
                id="zeus-peek-popover"
                className="zeus-popover zeus-peek-popover"
                role="dialog"
                aria-label={t("快速裁决收件箱")}
              >
                <header className="zeus-popover-head">
                  <strong>{t("快速裁决收件箱")}</strong>
                  <button
                    type="button"
                    className="btn btn-quiet zeus-popover-close"
                    aria-label={t("关闭")}
                    onClick={() => setPeekOpen(false)}
                  >
                    ×
                  </button>
                </header>
                {pendingEscalations.length === 0 ? (
                  <p className="zeus-popover-muted">{t("当前没有待拍板的强上报。")}</p>
                ) : (
                  <div className="zeus-peek-list">
                    {pendingEscalations.map((esc) => (
                      <EscalationRulingCard
                        key={esc.escalation_id}
                        escalation={esc}
                        compact
                        onResolved={handleEscalationResolved}
                        onConflictRefresh={handleEscalationResolved}
                        onNavigateRun={(runId, view) => {
                          setPeekOpen(false);
                          handleNavigateRun(runId, view);
                        }}
                        onOpenNyxDoc={(ref) => {
                          setPeekOpen(false);
                          handleOpenNyxRef(ref);
                        }}
                        onJumpToThread={(tid) => {
                          setPeekOpen(false);
                          onNavigate({ kind: "zeus", threadId: tid });
                        }}
                      />
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        <div className="zeus-topbar-right">
          <EngineBudgetPopover />

          <button
            type="button"
            id="zeus-nyx-toggle"
            className="btn btn-quiet zeus-topbar-pill"
            onClick={() => onOpenNyx()}
          >
            {t("上下文 Nyx ⌘K")}
          </button>

          <button
            type="button"
            id="zeus-all-runs"
            className="btn btn-quiet zeus-topbar-pill"
            onClick={() => onNavigate({ kind: "runs" })}
          >
            {t("全部运行")}
          </button>

          <button
            type="button"
            id="theme-toggle"
            className="btn btn-quiet zeus-icon-btn"
            aria-label={theme === "dark" ? t("切换到浅色") : t("切换到深色")}
            title={theme === "dark" ? t("切换到浅色") : t("切换到深色")}
            onClick={onToggleTheme}
          >
            {theme === "dark" ? "☀" : "☾"}
          </button>

          <LocaleToggle />
        </div>
      </header>

      <div className="zeus-body">
        <aside id="zeus-sidebar" className="zeus-sidebar" aria-label={t("近期对话")}>
          <button
            type="button"
            id="zeus-new-thread"
            className="btn zeus-new-thread-btn"
            onClick={() => void handleNewThread()}
          >
            {t("+ 新对话")}
          </button>

          <div className="zeus-sidebar-section">
            <div className="zeus-sidebar-heading">{t("注意力收件箱")}</div>
            <button
              type="button"
              id="zeus-inbox-pending"
              className="zeus-sidebar-row zeus-inbox-row"
              data-has-pending={pendingCount > 0 ? "true" : "false"}
              onClick={() => setPeekOpen(true)}
            >
              <span>{t("待我拍板")}</span>
              {pendingCount > 0 && (
                <span className="zeus-count-badge" id="zeus-pending-count">
                  {pendingCount}
                </span>
              )}
            </button>
          </div>

          <div className="zeus-sidebar-section">
            <div className="zeus-sidebar-heading">{t("项目")}</div>
            {projects.length === 0 ? (
              <p className="zeus-sidebar-empty">{t("暂无注册项目")}</p>
            ) : (
              <ul className="zeus-sidebar-list">
                {projects.map((proj) => (
                  <li key={proj.project_id} className="zeus-project-item">
                    <button
                      type="button"
                      className="zeus-sidebar-row zeus-project-btn"
                      data-project-slug={proj.slug}
                      onClick={() => insertProjectMention(proj.slug)}
                    >
                      <span
                        className="zeus-dot"
                        data-tone={projectTone(proj)}
                        aria-hidden="true"
                      />
                      <span className="zeus-sidebar-label">{proj.name || proj.slug}</span>
                    </button>
                    <button
                      type="button"
                      className="zeus-project-runs-link"
                      aria-label={`${t("查看项目运行")}: ${proj.slug}`}
                      title={t("查看项目运行")}
                      onClick={() => onNavigate({ kind: "runs", projectSlug: proj.slug })}
                    >
                      ↗
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="zeus-sidebar-section zeus-sidebar-threads">
            <div className="zeus-sidebar-heading">{t("近期对话")}</div>
            {threads.length === 0 ? (
              <p className="zeus-sidebar-empty">{t("暂无对话记录")}</p>
            ) : (
              <ul className="zeus-sidebar-list">
                {threads.map((th) => {
                  const isActive = th.thread_id === activeThreadId;
                  return (
                    <li key={th.thread_id}>
                      <button
                        type="button"
                        className="zeus-sidebar-row zeus-thread-row"
                        data-thread-id={th.thread_id}
                        data-active={isActive ? "true" : "false"}
                        onClick={() => {
                          onNavigate({ kind: "zeus", threadId: th.thread_id });
                          if (window.innerWidth < 820) setSidebarOpen(false);
                        }}
                      >
                        <span className="zeus-sidebar-label">
                          {th.title || th.thread_id}
                        </span>
                        {th.pending_escalation_count > 0 && (
                          <span className="zeus-count-badge">
                            {th.pending_escalation_count}
                          </span>
                        )}
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </aside>

        {sidebarOpen && (
          <div
            className="zeus-sidebar-scrim"
            aria-hidden="true"
            onClick={() => setSidebarOpen(false)}
          />
        )}

        <main className="zeus-main">
          <div className="zeus-stream-container">
            {detailError && (
              <div className="zeus-error-banner" role="alert">
                {detailError}
              </div>
            )}

            {timeline.length === 0 &&
            !detailLoading &&
            !isTurnRunning &&
            activeTurn?.status !== "failed" ? (
              <section className="zeus-empty-state">
                <h2 className="zeus-empty-heading">{t("今天要推进什么？")}</h2>
                <p className="zeus-empty-copy">
                  {t(
                    "向 Zeus 下达意图、使用 @项目 委派给 Hermes，或输入 /recall 检索 Nyx 上下文。",
                  )}
                </p>
                {projects.length > 0 && (
                  <div className="zeus-quick-chips">
                    {projects.slice(0, 5).map((proj) => (
                      <button
                        key={proj.project_id}
                        type="button"
                        className="zeus-chip"
                        onClick={() => insertProjectMention(proj.slug)}
                      >
                        @{proj.slug}
                      </button>
                    ))}
                  </div>
                )}
              </section>
            ) : (
              <div className="zeus-timeline" id="zeus-timeline">
                {timeline.map((item) => {
                  if (item.kind === "message") {
                    const msg = item.data;
                    if (msg.role === "user") {
                      return (
                        <article
                          key={msg.message_id}
                          className="zeus-msg zeus-msg-user"
                          data-message-id={msg.message_id}
                        >
                          <div className="zeus-user-bubble">{msg.content}</div>
                        </article>
                      );
                    }
                    const toolCalls = msg.tool_calls || [];
                    const nyxProv = nyxProvenanceForMessage(msg);
                    return (
                      <article
                        key={msg.message_id}
                        className="zeus-msg zeus-msg-assistant"
                        data-message-id={msg.message_id}
                      >
                        {toolCalls.length > 0 && (
                          <details className="zeus-tool-summary">
                            <summary>
                              <span className="zeus-tool-preview">
                                {summarizeToolCall(toolCalls[0])}
                                {toolCalls.length > 1 ? ` +${toolCalls.length - 1}` : ""}
                              </span>
                              <span className="zeus-tool-count">
                                {t("工具调用（{count}）", { count: toolCalls.length })}
                              </span>
                            </summary>
                            <ul className="zeus-tool-list">
                              {toolCalls.map((call, idx) => (
                                <li key={idx} className="zeus-tool-item">
                                  <code>{summarizeToolCall(call)}</code>
                                </li>
                              ))}
                            </ul>
                          </details>
                        )}
                        {msg.content && <div className="zeus-assistant-text">{msg.content}</div>}
                        {nyxProv && (
                          <div className="zeus-nyx-provenance">
                            <span aria-hidden="true">✦</span>
                            <span>
                              {nyxProv === "update"
                                ? t("已更新全局上下文")
                                : t("已参考 Nyx 上下文")}
                            </span>
                            <button
                              type="button"
                              className="zeus-inline-link"
                              onClick={() => onOpenNyx({ tab: "profile" })}
                            >
                              {t("查看上下文")}
                            </button>
                          </div>
                        )}
                      </article>
                    );
                  }

                  if (item.kind === "delegation") {
                    const del = item.data;
                    const runIds = del.dispatched_run_ids || [];
                    const primaryRunId = runIds[runIds.length - 1] ?? null;
                    return (
                      <section
                        key={del.delegation_id}
                        className="zeus-delegation-capsule"
                        data-delegation-id={del.delegation_id}
                        data-status={del.status}
                      >
                        <div className="zeus-delegation-info">
                          <span
                            className="zeus-dot"
                            data-tone={delegationTone(del.status)}
                            aria-hidden="true"
                          />
                          <span className="zeus-delegation-slug">
                            {del.project_slug ||
                              (del.kind === "general_scratch" ? t("临时任务") : t("项目委派"))}
                          </span>
                          {primaryRunId && (
                            <span className="zeus-meta-mono">{primaryRunId}</span>
                          )}
                          <span className="zeus-delegation-objective">
                            {del.summary || del.objective}
                          </span>
                        </div>
                        {primaryRunId && (
                          <div className="zeus-delegation-actions">
                            <button
                              type="button"
                              className="btn btn-quiet zeus-drill-btn"
                              onClick={() => handleNavigateRun(primaryRunId, "topology")}
                            >
                              {t("查看拓扑详情 ↗")}
                            </button>
                            <button
                              type="button"
                              className="btn btn-quiet zeus-drill-btn"
                              onClick={() => handleNavigateRun(primaryRunId, "design")}
                            >
                              {t("架构与评审 ↗")}
                            </button>
                          </div>
                        )}
                      </section>
                    );
                  }

                  const esc = item.data;
                  return (
                    <EscalationRulingCard
                      key={esc.escalation_id}
                      escalation={esc}
                      onResolved={handleEscalationResolved}
                      onConflictRefresh={handleEscalationResolved}
                      onNavigateRun={handleNavigateRun}
                      onOpenNyxDoc={handleOpenNyxRef}
                    />
                  );
                })}

                {isTurnRunning && (
                  <div className="zeus-turn-status" role="status" aria-live="polite">
                    <span className="zeus-dot zeus-dot-pulse" data-tone="live" aria-hidden="true" />
                    <span>{t("Zeus 正在思考并调用控制工具…")}</span>
                  </div>
                )}

                {activeTurn?.status === "failed" && (
                  <div className="zeus-error-banner" role="alert">
                    <span>
                      {t("回合执行失败")}
                      {activeTurn.error ? `: ${activeTurn.error}` : ""}
                    </span>
                    <button
                      type="button"
                      className="btn btn-quiet"
                      onClick={handleRetryFailedTurn}
                    >
                      {t("重试")}
                    </button>
                  </div>
                )}
              </div>
            )}
            <div ref={endRef} />
          </div>

          <div className="zeus-composer-dock">
            {sendError && (
              <div className="zeus-composer-error" role="alert">
                {sendError}
              </div>
            )}

            {mentionSuggestions.length > 0 && (
              <div className="zeus-mention-bar" role="listbox" aria-label={t("项目")}>
                {mentionSuggestions.map((proj) => (
                  <button
                    key={proj.project_id}
                    type="button"
                    className="zeus-chip"
                    onClick={() => insertProjectMention(proj.slug)}
                  >
                    @{proj.slug}
                  </button>
                ))}
              </div>
            )}

            <form
              id="zeus-composer"
              className="zeus-composer"
              onSubmit={(event) => {
                event.preventDefault();
                void submitMessage(draft);
              }}
            >
              <textarea
                ref={composerRef}
                id="zeus-composer-input"
                className="zeus-composer-input"
                rows={1}
                value={draft}
                placeholder={t("对 Zeus 下达意图、@项目 委派，或 /recall 检索上下文…")}
                disabled={isTurnRunning}
                onChange={(e) => setDraft(e.currentTarget.value)}
                onKeyDown={(e) => {
                  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                    e.preventDefault();
                    void submitMessage(draft);
                  }
                }}
              />
              <button
                type="submit"
                id="zeus-composer-send"
                className="btn zeus-composer-send"
                disabled={isTurnRunning || !draft.trim()}
                title="⌘↵"
              >
                {t("发送")} ⌘↵
              </button>
            </form>
          </div>
        </main>
      </div>
    </div>
  );
}

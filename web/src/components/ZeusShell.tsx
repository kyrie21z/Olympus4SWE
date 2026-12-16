/*
 * L1 Primary Surface — Zeus Command Workbench
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * application shell geometry: quiet sidebar, 52px topbar, centered 48rem timeline,
 * elevated composer card, and Base UI Popover/Sheet overlays.
 */
import {
  AlertCircle,
  ArrowUp,
  ArrowUpRight,
  BookOpen,
  ChevronRight,
  Compass,
  FolderGit2,
  Inbox,
  Layers,
  MessageSquare,
  Moon,
  PanelLeft,
  Plus,
  RotateCcw,
  Sparkles,
  Sun,
  Wrench,
  X,
} from "lucide-react";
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
import { cn } from "../lib/cn";
import type { View } from "../lib/labels";
import type { AppRoute } from "../state/routes";
import type { Theme } from "../state/workbench";
import { EngineBudgetPopover } from "./EngineBudgetPopover";
import { EscalationRulingCard } from "./EscalationRulingCard";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";
import { Kbd } from "./ui/kbd";
import { Popover, PopoverClose, PopoverPopup, PopoverTitle, PopoverTrigger } from "./ui/popover";
import { ScrollArea } from "./ui/scroll-area";
import { Separator } from "./ui/separator";
import { StatusDot } from "./ui/status-dot";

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

  const loadThread = useCallback(
    async (id: string) => {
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
    },
    [restoreDraftIfUnpersisted, setTrackedTurn, t],
  );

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

  useZeusStream({ apply: handleSnapshot }, { enabled: true, sse });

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
      className="flex h-dvh w-full overflow-hidden bg-background text-foreground"
      data-sidebar={sidebarOpen ? "open" : "closed"}
    >
      {/* Mobile sidebar backdrop */}
      {sidebarOpen && (
        <div
          className="fixed inset-x-0 top-[var(--workspace-topbar-height)] bottom-0 z-30 bg-[var(--backdrop-scrim)] backdrop-blur-[2px] md:hidden"
          aria-hidden="true"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      {/* Left Sidebar — T3 Code quiet zinc/obsidian navigation column */}
      <aside
        id="zeus-sidebar"
        aria-label={t("近期对话")}
        className={cn(
          "flex w-[264px] shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground transition-transform duration-200 ease-[var(--ease-drawer)]",
          sidebarOpen
            ? "fixed top-[var(--workspace-topbar-height)] bottom-0 left-0 z-40 translate-x-0 md:static md:z-auto md:h-full"
            : "hidden",
        )}
      >
        <div className="flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between gap-2 border-b border-sidebar-border/80 px-3">
          <div className="flex min-w-0 items-center gap-2">
            <span className="inline-flex size-6 shrink-0 items-center justify-center rounded-md border border-border bg-card text-primary shadow-2xs">
              <Compass className="size-3.5" />
            </span>
            <span className="truncate text-xs font-semibold tracking-tight text-sidebar-foreground">
              Olympus4SWE
            </span>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            className="md:hidden"
            aria-label={t("关闭")}
            onClick={() => setSidebarOpen(false)}
          >
            <X className="size-3.5" />
          </Button>
        </div>

        <div className="p-2.5">
          <Button
            type="button"
            id="zeus-new-thread"
            variant="outline"
            size="sm"
            className="w-full justify-start gap-2 border-border bg-card text-foreground shadow-2xs hover:bg-sidebar-row-hover"
            onClick={() => void handleNewThread()}
          >
            <Plus className="size-3.5 text-muted-foreground" />
            <span>{t("+ 新对话").replace(/^\+\s*/, "")}</span>
          </Button>
        </div>

        <ScrollArea className="flex-1 px-2.5 pb-3">
          <div className="flex flex-col gap-4">
            {/* Attention Inbox */}
            <section className="flex flex-col gap-1">
              <div className="px-2 text-3xs font-semibold uppercase tracking-wider text-sidebar-muted-foreground">
                {t("注意力收件箱")}
              </div>
              <button
                type="button"
                id="zeus-inbox-pending"
                data-has-pending={pendingCount > 0 ? "true" : "false"}
                onClick={() => setPeekOpen(true)}
                className={cn(
                  "flex h-8 w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  pendingCount > 0
                    ? "bg-warning-surface text-warning-foreground hover:bg-warning-surface/80"
                    : "text-sidebar-foreground/85 hover:bg-sidebar-row-hover hover:text-sidebar-foreground",
                )}
              >
                <span className="inline-flex min-w-0 items-center gap-2">
                  <Inbox className="size-3.5 shrink-0 opacity-75" />
                  <span className="truncate">{t("待我拍板")}</span>
                </span>
                {pendingCount > 0 && (
                  <UiBadge id="zeus-pending-count" variant="warning" size="sm">
                    {pendingCount}
                  </UiBadge>
                )}
              </button>
            </section>

            {/* Registered Projects */}
            <section className="flex flex-col gap-1">
              <div className="px-2 text-3xs font-semibold uppercase tracking-wider text-sidebar-muted-foreground">
                {t("项目")}
              </div>
              {projects.length === 0 ? (
                <p className="px-2 py-1 text-xs text-sidebar-muted-foreground">
                  {t("暂无注册项目")}
                </p>
              ) : (
                <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
                  {projects.map((proj) => (
                    <li
                      key={proj.project_id}
                      className="group flex items-center gap-1 rounded-lg pr-1 transition-colors hover:bg-sidebar-row-hover"
                    >
                      <button
                        type="button"
                        className="flex h-8 min-w-0 flex-1 cursor-pointer items-center gap-2 rounded-lg px-2 text-left text-xs font-medium text-sidebar-foreground/90 outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        data-project-slug={proj.slug}
                        onClick={() => insertProjectMention(proj.slug)}
                      >
                        <StatusDot tone={projectTone(proj)} className="size-1.5" />
                        <FolderGit2 className="size-3.5 shrink-0 text-sidebar-muted-foreground" />
                        <span className="truncate">{proj.name || proj.slug}</span>
                      </button>
                      <button
                        type="button"
                        className="inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md text-sidebar-muted-foreground opacity-70 transition-opacity hover:bg-accent hover:text-foreground group-hover:opacity-100"
                        aria-label={`${t("查看项目运行")}: ${proj.slug}`}
                        title={t("查看项目运行")}
                        onClick={() => onNavigate({ kind: "runs", projectSlug: proj.slug })}
                      >
                        <ArrowUpRight className="size-3.5" />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {/* Recent Threads */}
            <section className="flex flex-col gap-1">
              <div className="px-2 text-3xs font-semibold uppercase tracking-wider text-sidebar-muted-foreground">
                {t("近期对话")}
              </div>
              {threads.length === 0 ? (
                <p className="px-2 py-1 text-xs text-sidebar-muted-foreground">
                  {t("暂无对话记录")}
                </p>
              ) : (
                <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
                  {threads.map((th) => {
                    const isActive = th.thread_id === activeThreadId;
                    return (
                      <li key={th.thread_id}>
                        <button
                          type="button"
                          data-thread-id={th.thread_id}
                          data-active={isActive ? "true" : "false"}
                          onClick={() => {
                            onNavigate({ kind: "zeus", threadId: th.thread_id });
                            if (window.innerWidth < 820) setSidebarOpen(false);
                          }}
                          className={cn(
                            "flex h-8 w-full cursor-pointer items-center justify-between gap-2 rounded-lg border px-2 text-left text-xs transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                            isActive
                              ? "border-border/80 bg-sidebar-row-selected font-medium text-sidebar-foreground shadow-2xs"
                              : "border-transparent text-sidebar-foreground/80 hover:bg-sidebar-row-hover hover:text-sidebar-foreground",
                          )}
                        >
                          <span className="inline-flex min-w-0 items-center gap-2">
                            <MessageSquare className="size-3.5 shrink-0 text-sidebar-muted-foreground" />
                            <span className="truncate">{th.title || th.thread_id}</span>
                          </span>
                          {th.pending_escalation_count > 0 && (
                            <UiBadge variant="warning" size="sm">
                              {th.pending_escalation_count}
                            </UiBadge>
                          )}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          </div>
        </ScrollArea>
      </aside>

      {/* Primary Main Column */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden bg-background">
        {/* Clean 52px T3 Code Topbar */}
        <header className="relative z-50 flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between gap-2 border-b border-border bg-background/95 px-3 backdrop-blur-xs sm:px-4">
          <div className="flex min-w-0 items-center gap-2">
            <Button
              type="button"
              id="zeus-sidebar-toggle"
              variant="ghost"
              size="icon-sm"
              aria-label={t("展开或收起侧边栏")}
              aria-expanded={sidebarOpen}
              onClick={() => setSidebarOpen((prev) => !prev)}
            >
              <PanelLeft className="size-4" />
            </Button>

            <div className="flex min-w-0 items-center gap-2">
              <StatusDot
                tone={isTurnRunning ? "live" : pendingCount > 0 ? "warn" : "ok"}
                pulse={isTurnRunning}
              />
              <h1 className="zeus-title truncate text-sm font-semibold tracking-tight text-foreground">
                {t("Zeus · 主控对话")}
              </h1>
            </div>

            <Separator orientation="vertical" className="mx-0.5 hidden sm:block" />

            {/* Peek & Reply Live Capsule */}
            <Popover open={peekOpen} onOpenChange={setPeekOpen}>
              <PopoverTrigger
                render={
                  <button
                    type="button"
                    id="zeus-live-capsule"
                    data-pending={pendingCount > 0 ? "true" : "false"}
                    aria-expanded={peekOpen}
                    aria-haspopup="dialog"
                    className={cn(
                      "inline-flex h-7 shrink-0 cursor-pointer items-center gap-1.5 rounded-md border px-2 text-xs font-medium tabular-nums transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                      pendingCount > 0
                        ? "border-warning/40 bg-warning-surface text-warning-foreground hover:bg-warning-surface/85"
                        : "border-border/80 bg-card text-muted-foreground hover:border-input hover:text-foreground",
                    )}
                  />
                }
              >
                <StatusDot
                  tone={pendingCount > 0 ? "warn" : runningCount > 0 ? "live" : "muted"}
                  className="size-1.5"
                />
                <span className="truncate">
                  {t("{running} 项推进中 · {pending} 项待裁决", {
                    running: runningCount,
                    pending: pendingCount,
                  })}
                </span>
              </PopoverTrigger>

              <PopoverPopup
                id="zeus-peek-popover"
                align="start"
                side="bottom"
                sideOffset={8}
                role="dialog"
                aria-label={t("快速裁决收件箱")}
                className="flex max-h-[75vh] w-[min(600px,calc(100vw-1.5rem))] flex-col overflow-hidden p-0"
              >
                <header className="flex items-center justify-between gap-2 border-b border-border px-3.5 py-2.5">
                  <div className="flex items-center gap-2">
                    <Inbox className="size-3.5 text-muted-foreground" />
                    <PopoverTitle className="text-xs font-semibold tracking-tight">
                      {t("快速裁决收件箱")}
                    </PopoverTitle>
                    {pendingCount > 0 && (
                      <UiBadge variant="warning" size="sm">
                        {pendingCount}
                      </UiBadge>
                    )}
                  </div>
                  <PopoverClose
                    render={
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        aria-label={t("关闭")}
                      />
                    }
                  >
                    <X className="size-3.5" />
                  </PopoverClose>
                </header>

                <div className="overflow-y-auto p-3">
                  {pendingEscalations.length === 0 ? (
                    <p className="py-4 text-center text-xs text-muted-foreground">
                      {t("当前没有待拍板的强上报。")}
                    </p>
                  ) : (
                    <div className="flex flex-col gap-3">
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
              </PopoverPopup>
            </Popover>
          </div>

          <div className="flex shrink-0 items-center gap-1">
            <div className="hidden md:flex md:items-center">
              <EngineBudgetPopover />
            </div>

            <Button
              type="button"
              id="zeus-nyx-toggle"
              variant="ghost"
              size="compact"
              className="gap-1.5 text-muted-foreground hover:text-foreground"
              onClick={() => onOpenNyx()}
            >
              <BookOpen className="size-3.5" />
              <span className="hidden sm:inline">{t("上下文 Nyx")}</span>
              <Kbd className="hidden lg:inline-flex">⌘K</Kbd>
            </Button>

            <Button
              type="button"
              id="zeus-all-runs"
              variant="ghost"
              size="compact"
              className="gap-1.5 text-muted-foreground hover:text-foreground"
              onClick={() => onNavigate({ kind: "runs" })}
            >
              <Layers className="size-3.5" />
              <span className="hidden sm:inline">{t("全部运行")}</span>
            </Button>

            <Separator orientation="vertical" className="mx-0.5 hidden sm:block" />

            <Button
              type="button"
              id="theme-toggle"
              variant="ghost"
              size="icon-sm"
              aria-label={theme === "dark" ? t("切换到浅色") : t("切换到深色")}
              title={theme === "dark" ? t("切换到浅色") : t("切换到深色")}
              onClick={onToggleTheme}
            >
              {theme === "dark" ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />}
            </Button>

            <LocaleToggle />
          </div>
        </header>

        {/* Scrollable Conversation Area */}
        <main className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <div className="flex-1 overflow-y-auto">
            <div className="mx-auto flex min-h-full w-full max-w-[var(--chat-content-max-width)] flex-col px-4 sm:px-6">
              {detailError && (
                <div
                  className="zeus-error-banner mt-4 flex items-center gap-2 rounded-xl border border-error/30 bg-error-surface px-3.5 py-2.5 text-xs text-error-foreground"
                  role="alert"
                >
                  <AlertCircle className="size-4 shrink-0" />
                  <span>{detailError}</span>
                </div>
              )}

              {timeline.length === 0 &&
              !detailLoading &&
              !isTurnRunning &&
              activeTurn?.status !== "failed" ? (
                <section className="my-auto flex flex-col items-center justify-center py-12 text-center">
                  <div className="mb-4 inline-flex size-11 items-center justify-center rounded-2xl border border-border bg-card text-primary shadow-xs">
                    <Compass className="size-5" />
                  </div>
                  <h2 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
                    {t("今天要推进什么？")}
                  </h2>
                  <p className="mt-2 max-w-lg text-balance text-sm leading-relaxed text-muted-foreground">
                    {t(
                      "向 Zeus 下达意图、使用 @项目 委派给 Hermes，或输入 /recall 检索 Nyx 上下文。",
                    )}
                  </p>

                  <div className="mt-6 flex flex-wrap items-center justify-center gap-2">
                    {projects.slice(0, 5).map((proj) => (
                      <Button
                        key={proj.project_id}
                        type="button"
                        variant="outline"
                        size="sm"
                        className="rounded-lg bg-card font-mono text-xs shadow-2xs"
                        onClick={() => insertProjectMention(proj.slug)}
                      >
                        <FolderGit2 className="size-3 text-muted-foreground" />
                        <span>@{proj.slug}</span>
                      </Button>
                    ))}
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="rounded-lg bg-card text-xs text-muted-foreground shadow-2xs hover:text-foreground"
                      onClick={() => onOpenNyx({ tab: "search" })}
                    >
                      <BookOpen className="size-3" />
                      <span>/recall</span>
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="rounded-lg bg-card text-xs text-muted-foreground shadow-2xs hover:text-foreground"
                      onClick={() => onNavigate({ kind: "runs" })}
                    >
                      <Layers className="size-3" />
                      <span>{t("全部运行")}</span>
                    </Button>
                  </div>
                </section>
              ) : (
                <div className="flex flex-col gap-5 py-6" id="zeus-timeline">
                  {timeline.map((item) => {
                    if (item.kind === "message") {
                      const msg = item.data;
                      if (msg.role === "user") {
                        return (
                          <article
                            key={msg.message_id}
                            className="zeus-msg zeus-msg-user flex justify-end"
                            data-message-id={msg.message_id}
                          >
                            <div className="zeus-user-bubble max-w-[85%] rounded-2xl rounded-br-sm bg-message px-4 py-2.5 text-sm leading-relaxed text-message-foreground whitespace-pre-wrap">
                              {msg.content}
                            </div>
                          </article>
                        );
                      }
                      const toolCalls = msg.tool_calls || [];
                      const nyxProv = nyxProvenanceForMessage(msg);
                      return (
                        <article
                          key={msg.message_id}
                          className="zeus-msg zeus-msg-assistant flex flex-col gap-2.5"
                          data-message-id={msg.message_id}
                        >
                          {toolCalls.length > 0 && (
                            <details className="zeus-tool-summary group rounded-lg border border-border/80 bg-card/80">
                              <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 text-xs text-muted-foreground select-none hover:text-foreground [&::-webkit-details-marker]:hidden">
                                <span className="inline-flex min-w-0 items-center gap-2">
                                  <ChevronRight className="size-3.5 shrink-0 transition-transform duration-150 group-open:rotate-90" />
                                  <Wrench className="size-3.5 shrink-0 opacity-75" />
                                  <span className="truncate font-mono text-xs text-foreground/90">
                                    {summarizeToolCall(toolCalls[0])}
                                    {toolCalls.length > 1 ? ` +${toolCalls.length - 1}` : ""}
                                  </span>
                                </span>
                                <UiBadge size="sm" variant="secondary">
                                  {t("工具调用（{count}）", { count: toolCalls.length })}
                                </UiBadge>
                              </summary>
                              <ul className="m-0 flex list-none flex-col gap-1 border-t border-border/70 px-3 py-2">
                                {toolCalls.map((call, idx) => (
                                  <li
                                    key={idx}
                                    className="font-mono text-2xs text-muted-foreground"
                                  >
                                    <code>{summarizeToolCall(call)}</code>
                                  </li>
                                ))}
                              </ul>
                            </details>
                          )}

                          {msg.content && (
                            <div className="zeus-assistant-text text-sm leading-relaxed text-foreground whitespace-pre-wrap">
                              {msg.content}
                            </div>
                          )}

                          {nyxProv && (
                            <div className="zeus-nyx-provenance inline-flex items-center gap-1.5 text-xs text-muted-foreground">
                              <Sparkles className="size-3 text-primary" />
                              <span>
                                {nyxProv === "update"
                                  ? t("已更新全局上下文")
                                  : t("已参考 Nyx 上下文")}
                              </span>
                              <button
                                type="button"
                                className="cursor-pointer font-medium text-foreground underline decoration-border underline-offset-4 transition-colors hover:decoration-foreground"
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
                          className="zeus-delegation-capsule flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card px-3.5 py-2.5 shadow-2xs"
                          data-delegation-id={del.delegation_id}
                          data-status={del.status}
                        >
                          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                            <StatusDot tone={delegationTone(del.status)} />
                            <span className="text-xs font-semibold text-foreground">
                              {del.project_slug ||
                                (del.kind === "general_scratch" ? t("临时任务") : t("项目委派"))}
                            </span>
                            {primaryRunId && (
                              <span className="rounded bg-secondary px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">
                                {primaryRunId}
                              </span>
                            )}
                            <span className="truncate text-xs text-muted-foreground">
                              {del.summary || del.objective}
                            </span>
                          </div>
                          {primaryRunId && (
                            <div className="flex shrink-0 items-center gap-1.5">
                              <Button
                                type="button"
                                variant="outline"
                                size="xs"
                                onClick={() => handleNavigateRun(primaryRunId, "topology")}
                              >
                                {t("查看拓扑详情 ↗")}
                              </Button>
                              <Button
                                type="button"
                                variant="ghost"
                                size="xs"
                                onClick={() => handleNavigateRun(primaryRunId, "design")}
                              >
                                {t("架构与评审 ↗")}
                              </Button>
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
                    <div
                      className="inline-flex items-center gap-2 text-xs text-muted-foreground"
                      role="status"
                      aria-live="polite"
                    >
                      <StatusDot tone="live" pulse />
                      <span>{t("Zeus 正在思考并调用控制工具…")}</span>
                    </div>
                  )}

                  {activeTurn?.status === "failed" && (
                    <div
                      className="zeus-error-banner flex flex-wrap items-center justify-between gap-3 rounded-xl border border-error/30 bg-error-surface px-3.5 py-2.5 text-xs text-error-foreground"
                      role="alert"
                    >
                      <span className="inline-flex items-center gap-2">
                        <AlertCircle className="size-4 shrink-0" />
                        <span>
                          {t("回合执行失败")}
                          {activeTurn.error ? `: ${activeTurn.error}` : ""}
                        </span>
                      </span>
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        onClick={handleRetryFailedTurn}
                      >
                        <RotateCcw className="size-3" />
                        <span>{t("重试")}</span>
                      </Button>
                    </div>
                  )}
                </div>
              )}
              <div ref={endRef} />
            </div>
          </div>

          {/* Elevated T3 Code Composer Dock */}
          <div className="shrink-0 px-3 pt-1 pb-3 sm:px-6 sm:pb-5">
            <div className="mx-auto flex w-full max-w-[var(--chat-content-max-width)] flex-col gap-2">
              {sendError && (
                <div
                  className="flex items-center gap-2 rounded-lg border border-error/30 bg-error-surface px-3 py-2 text-xs text-error-foreground"
                  role="alert"
                >
                  <AlertCircle className="size-3.5 shrink-0" />
                  <span>{sendError}</span>
                </div>
              )}

              {mentionSuggestions.length > 0 && (
                <div
                  className="flex flex-wrap items-center gap-1.5"
                  role="listbox"
                  aria-label={t("项目")}
                >
                  {mentionSuggestions.map((proj) => (
                    <Button
                      key={proj.project_id}
                      type="button"
                      variant="outline"
                      size="xs"
                      className="font-mono"
                      onClick={() => insertProjectMention(proj.slug)}
                    >
                      @{proj.slug}
                    </Button>
                  ))}
                </div>
              )}

              <form
                id="zeus-composer"
                className="flex w-full min-w-0 flex-col overflow-hidden rounded-2xl border border-border bg-card shadow-composer transition-[border-color,box-shadow] duration-150 focus-within:border-ring/60 focus-within:ring-2 focus-within:ring-ring/15"
                onSubmit={(event) => {
                  event.preventDefault();
                  void submitMessage(draft);
                }}
              >
                <textarea
                  ref={composerRef}
                  id="zeus-composer-input"
                  className="block w-full min-w-0 resize-none bg-transparent px-4 pt-3 pb-2 text-sm leading-relaxed text-foreground outline-none placeholder:text-muted-foreground disabled:opacity-60"
                  rows={2}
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
                <div className="flex items-center justify-between gap-2 px-3 pt-1 pb-2.5">
                  <div className="flex min-w-0 items-center gap-1.5 text-2xs text-muted-foreground">
                    <span className="truncate font-mono">@project · /recall</span>
                  </div>
                  <Button
                    type="submit"
                    id="zeus-composer-send"
                    variant="default"
                    size="sm"
                    className="shrink-0 gap-1.5 rounded-lg"
                    disabled={isTurnRunning || !draft.trim()}
                    title="⌘↵"
                  >
                    <ArrowUp className="size-3.5" />
                    <span>{t("发送")}</span>
                    <Kbd className="bg-primary-foreground/15 text-primary-foreground">⌘↵</Kbd>
                  </Button>
                </div>
              </form>
            </div>
          </div>
        </main>
      </div>
    </div>
  );
}

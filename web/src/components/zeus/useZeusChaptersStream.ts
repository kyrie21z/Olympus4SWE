import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";

import { useZeusStream } from "../../api/useZeusStream";
import {
  getZeusThread,
  getZeusTurn,
  type ZeusMessageView,
  type ZeusQueuedMessageView,
  type ZeusStreamSnapshot,
  type ZeusThreadDetailResponse,
  type ZeusThreadSummary,
  type ZeusTurnStatus,
} from "../../api/zeusClient";
import { useT } from "../../i18n";
import { isDelegationActivelyRunning } from "../EscalationLiveProgressStrip";
import {
  buildTimeline,
  INITIAL_CONTINUOUS_CHAPTERS,
  orderContinuousChapters,
  sortChaptersByHeadPriority,
} from "./helpers";

export interface UseZeusChaptersStreamArgs {
  activeMode: "zeus" | "context" | "settings";
  threadId?: string;
  sse: boolean;
  setDraft: Dispatch<SetStateAction<string>>;
}

export function useZeusChaptersStream({
  activeMode,
  threadId,
  sse,
  setDraft,
}: UseZeusChaptersStreamArgs) {
  const t = useT();
  const [snapshot, setSnapshot] = useState<ZeusStreamSnapshot | null>(null);
  const [chaptersById, setChaptersById] = useState<Record<string, ZeusThreadDetailResponse>>({});
  const [loadedChapterLimit, setLoadedChapterLimit] = useState(INITIAL_CONTINUOUS_CHAPTERS);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [localTurn, setLocalTurn] = useState<ZeusTurnStatus | null>(null);

  const lastFingerprintRef = useRef<string>("");
  const loadSeqRef = useRef<number>(0);
  const trackedTurnRef = useRef<ZeusTurnStatus | null>(null);
  const lastSubmittedRef = useRef<{ threadId: string; text: string } | null>(null);

  const threads = useMemo(
    () => sortChaptersByHeadPriority(snapshot?.threads ?? []),
    [snapshot?.threads],
  );
  const projects = useMemo(() => snapshot?.projects ?? [], [snapshot?.projects]);
  const pendingEscalations = useMemo(
    () => snapshot?.pending_escalations ?? [],
    [snapshot?.pending_escalations],
  );
  const pendingCount = snapshot?.pending_escalation_count ?? pendingEscalations.length;

  // Continuous-agent model: default "/" always anchors to the authoritative pinned head chapter
  // and seamlessly stitches recent chapters chronologically leading into the active head.
  const headThreadId = threads[0]?.thread_id ?? null;
  const isFocusedHistorical = Boolean(threadId && headThreadId && threadId !== headThreadId);
  const targetThreadId = threadId ?? headThreadId;

  const visibleChapterIds = useMemo(() => {
    if (isFocusedHistorical && threadId) {
      return [threadId];
    }
    if (threads.length > 0) {
      return orderContinuousChapters(threads.slice(0, loadedChapterLimit), headThreadId);
    }
    if (threadId) {
      return [threadId];
    }
    return [];
  }, [headThreadId, isFocusedHistorical, loadedChapterLimit, threadId, threads]);

  const mergeThreadIntoSnapshot = useCallback(
    (incoming: ZeusThreadSummary, options?: { demoteOthers?: boolean }) => {
      setSnapshot((prev) => {
        const base: ZeusStreamSnapshot = prev ?? {
          ok: true,
          threads: [],
          projects: [],
          active_turns: [],
          queued_messages: [],
          pending_escalations: [],
          pending_escalation_count: 0,
          running_delegation_count: 0,
        };
        const existing = base.threads.filter((th) => th.thread_id !== incoming.thread_id);
        const normalizedExisting = options?.demoteOthers
          ? existing.map((th) => ({ ...th, pinned: false }))
          : existing;
        return {
          ...base,
          threads: sortChaptersByHeadPriority([incoming, ...normalizedExisting]),
        };
      });
    },
    [],
  );

  const hiddenChapterCount = isFocusedHistorical
    ? 0
    : Math.max(0, threads.length - visibleChapterIds.length);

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
    [setDraft],
  );

  const loadChapters = useCallback(
    async (ids: string[], activeId: string | null) => {
      if (ids.length === 0) {
        setChaptersById({});
        setDetailError(null);
        setDetailLoading(false);
        return;
      }
      const seq = ++loadSeqRef.current;
      setDetailLoading(true);
      setDetailError(null);
      try {
        const fetched = await Promise.all(ids.map((id) => getZeusThread(id)));
        if (seq !== loadSeqRef.current) return;
        const map: Record<string, ZeusThreadDetailResponse> = {};
        for (const item of fetched) {
          map[item.thread.thread_id] = item;
        }
        setChaptersById(map);

        const activeChapterDetail = activeId ? map[activeId] : fetched[fetched.length - 1];
        const checkId = activeChapterDetail?.thread.thread_id ?? activeId;
        if (!activeChapterDetail || !checkId) return;

        if (activeChapterDetail.active_turn) {
          setTrackedTurn(activeChapterDetail.active_turn);
          return;
        }
        const prevTurn = trackedTurnRef.current;
        const tailMsg = activeChapterDetail.messages[activeChapterDetail.messages.length - 1];
        const isSupersededByCompletedTurn = (turn: ZeusTurnStatus) =>
          Boolean(
            tailMsg &&
              tailMsg.role === "assistant" &&
              tailMsg.message_id !== turn.assistant_message_id &&
              tailMsg.created_at.localeCompare(turn.created_at) >= 0,
          );
        if (prevTurn && prevTurn.thread_id === checkId) {
          if (prevTurn.status === "failed" && !isSupersededByCompletedTurn(prevTurn)) {
            restoreDraftIfUnpersisted(checkId, activeChapterDetail.messages);
            return;
          }
          if (prevTurn.status === "cancelled" && !isSupersededByCompletedTurn(prevTurn)) {
            return;
          }
          if (prevTurn.status === "running") {
            try {
              const turnRes = await getZeusTurn(prevTurn.turn_id);
              if (seq !== loadSeqRef.current) return;
              if (
                turnRes.turn.status === "failed" &&
                !isSupersededByCompletedTurn(turnRes.turn)
              ) {
                setTrackedTurn(turnRes.turn);
                restoreDraftIfUnpersisted(checkId, activeChapterDetail.messages);
                return;
              }
              if (
                turnRes.turn.status === "cancelled" &&
                !isSupersededByCompletedTurn(turnRes.turn)
              ) {
                setTrackedTurn(turnRes.turn);
                return;
              }
              if (turnRes.turn.status === "running") {
                setTrackedTurn(turnRes.turn);
                return;
              }
            } catch {
              // Clear stale turn reference.
            }
          }
        }
        if (lastSubmittedRef.current?.threadId === checkId) {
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

  const visibleKey = visibleChapterIds.join(",");

  useEffect(() => {
    if (activeMode !== "zeus") return;
    if (
      trackedTurnRef.current &&
      targetThreadId &&
      trackedTurnRef.current.thread_id !== targetThreadId
    ) {
      setTrackedTurn(null);
    }
    void loadChapters(visibleChapterIds, targetThreadId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeMode, visibleKey, targetThreadId]);

  const handleSnapshot = useCallback(
    (next: ZeusStreamSnapshot) => {
      setSnapshot(next);
      const sorted = sortChaptersByHeadPriority(next.threads);
      const nextHead = sorted[0]?.thread_id ?? null;
      const nextIds =
        threadId && nextHead && threadId !== nextHead
          ? [threadId]
          : sorted.length > 0
            ? orderContinuousChapters(sorted.slice(0, loadedChapterLimit), nextHead)
            : threadId
              ? [threadId]
              : [];
      const nextTarget = threadId ?? nextHead;
      if (nextIds.length === 0) return;

      const summaryPart = nextIds
        .map((id) => {
          const s = next.threads.find((th) => th.thread_id === id);
          return `${id}:${s?.title ?? ""}:${s?.pinned ? "1" : "0"}:${s?.updated_at ?? ""}:${s?.message_count ?? 0}:${s?.status ?? ""}:${s?.active_turn_id ?? ""}:${s?.pending_escalation_count ?? 0}`;
        })
        .join(";");
      const turnsPart = next.active_turns
        .map(
          (turn) =>
            `${turn.thread_id}:${turn.turn_id}:${turn.status}:${turn.supports_steer ? "1" : "0"}:${turn.cancel_requested ? "1" : "0"}:${turn.steer_count ?? 0}:${turn.resolved_project_slug ?? ""}:${turn.updated_at}`,
        )
        .join(",");
      const queuedPart = (next.queued_messages ?? [])
        .map((item) => `${item.thread_id}:${item.queue_id}:${item.mode}`)
        .join(",");
      const escPart = next.pending_escalations
        .map((esc) => `${esc.escalation_id}:${esc.status}:${esc.updated_at}`)
        .join(",");
      const projectsPart = (next.projects ?? [])
        .map(
          (proj) =>
            `${proj.project_id}:${proj.active_delegation_count}:${proj.active_run_count}:${proj.latest_run_id ?? ""}:${proj.updated_at}`,
        )
        .join(",");
      const fingerprint = `${summaryPart}|${turnsPart}|${queuedPart}|${next.running_delegation_count}|${escPart}|${projectsPart}`;
      if (fingerprint !== lastFingerprintRef.current) {
        lastFingerprintRef.current = fingerprint;
        void loadChapters(nextIds, nextTarget);
      }
    },
    [loadChapters, loadedChapterLimit, threadId],
  );

  useZeusStream({ apply: handleSnapshot }, { enabled: true, sse });

  const hasActivelyRunningDelegation = useMemo(() => {
    for (const id of visibleChapterIds) {
      const detail = chaptersById[id];
      if (detail?.delegations?.some((d) => isDelegationActivelyRunning(d))) {
        return true;
      }
    }
    return false;
  }, [chaptersById, visibleChapterIds]);

  useEffect(() => {
    if (activeMode !== "zeus" || !hasActivelyRunningDelegation || visibleChapterIds.length === 0) {
      return;
    }
    const timer = window.setInterval(() => {
      void loadChapters(visibleChapterIds, targetThreadId);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [activeMode, hasActivelyRunningDelegation, loadChapters, targetThreadId, visibleChapterIds]);

  useEffect(() => {
    const pollThreadId = targetThreadId ?? localTurn?.thread_id ?? null;
    if (!localTurn || localTurn.status !== "running" || !pollThreadId) return;
    let cancelled = false;
    const refreshIds = visibleChapterIds.length > 0 ? visibleChapterIds : [pollThreadId];
    const pollTurn = () => {
      void getZeusTurn(localTurn.turn_id)
        .then((res) => {
          if (cancelled) return;
          if (res.turn.status === "failed") {
            setTrackedTurn(res.turn);
            void loadChapters(refreshIds, pollThreadId);
          } else if (res.turn.status === "cancelled") {
            setTrackedTurn(res.turn);
            void loadChapters(refreshIds, pollThreadId);
          } else if (res.turn.status === "completed") {
            setTrackedTurn(null);
            if (lastSubmittedRef.current?.threadId === pollThreadId) {
              lastSubmittedRef.current = null;
            }
            void loadChapters(refreshIds, pollThreadId);
          } else if (
            res.turn.updated_at !== localTurn.updated_at ||
            res.turn.resolved_project_slug !== localTurn.resolved_project_slug ||
            res.turn.supports_steer !== localTurn.supports_steer ||
            res.turn.cancel_requested !== localTurn.cancel_requested ||
            res.turn.steer_count !== localTurn.steer_count
          ) {
            setTrackedTurn(res.turn);
          }
        })
        .catch(() => {});
    };
    const timer = window.setInterval(pollTurn, 400);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [localTurn, targetThreadId, loadChapters, setTrackedTurn, visibleChapterIds]);

  const activeDetail = targetThreadId ? chaptersById[targetThreadId] ?? null : null;

  const activeTurn: ZeusTurnStatus | null = useMemo(() => {
    const candidates: ZeusTurnStatus[] = [];
    if (activeDetail?.active_turn) candidates.push(activeDetail.active_turn);
    if (targetThreadId && snapshot?.active_turns) {
      const found = snapshot.active_turns.find((turn) => turn.thread_id === targetThreadId);
      if (found) candidates.push(found);
    }
    if (localTurn && (!targetThreadId || localTurn.thread_id === targetThreadId)) {
      candidates.push(localTurn);
    }
    if (candidates.length === 0) return null;
    return candidates.reduce((best, cur) => {
      if (cur.turn_id !== best.turn_id) {
        if (cur.status === "running" && best.status !== "running") return cur;
        if (best.status === "running" && cur.status !== "running") return best;
        return cur.created_at.localeCompare(best.created_at) >= 0 ? cur : best;
      }
      const timeCmp = cur.updated_at.localeCompare(best.updated_at);
      if (timeCmp > 0) return cur;
      if (timeCmp < 0) return best;
      if (cur.supports_steer && !best.supports_steer) return cur;
      if (cur.cancel_requested && !best.cancel_requested) return cur;
      if ((cur.steer_count ?? 0) > (best.steer_count ?? 0)) return cur;
      if (cur.resolved_project_slug && !best.resolved_project_slug) return cur;
      return best;
    });
  }, [activeDetail?.active_turn, targetThreadId, snapshot?.active_turns, localTurn]);

  const queuedForThread: ZeusQueuedMessageView[] = useMemo(() => {
    if (!targetThreadId) return [];
    if (sse && Array.isArray(snapshot?.queued_messages)) {
      return snapshot.queued_messages.filter((item) => item.thread_id === targetThreadId);
    }
    return activeDetail?.queued_messages ?? [];
  }, [activeDetail?.queued_messages, snapshot, sse, targetThreadId]);

  const isActiveTurnRunning = activeTurn?.status === "running";

  const sentUserHistory = useMemo(() => {
    const items: string[] = [];
    for (const msg of activeDetail?.messages ?? []) {
      if (msg.role === "user" && msg.content.trim()) {
        items.push(msg.content);
      }
    }
    for (const queued of queuedForThread) {
      if (queued.message.trim()) {
        items.push(queued.message);
      }
    }
    return items;
  }, [activeDetail?.messages, queuedForThread]);

  const renderedChapters = useMemo(() => {
    const mapped = visibleChapterIds
      .map((id) => chaptersById[id])
      .filter((item): item is ZeusThreadDetailResponse => Boolean(item))
      .map((chapter) => ({
        chapter,
        items: buildTimeline(chapter),
      }));
    // Hide completely empty older chapters so they never render empty orphaned dividers.
    return mapped.filter((entry, idx) => entry.items.length > 0 || idx === mapped.length - 1);
  }, [chaptersById, visibleChapterIds]);

  const totalRenderedItems = useMemo(
    () => renderedChapters.reduce((sum, entry) => sum + entry.items.length, 0),
    [renderedChapters],
  );

  const allChronologicalMessages = useMemo(() => {
    const collected: ZeusMessageView[] = [];
    for (const entry of renderedChapters) {
      for (const item of entry.items) {
        if (item.kind === "message") collected.push(item.data);
      }
    }
    return collected;
  }, [renderedChapters]);

  return {
    snapshot,
    setSnapshot,
    chaptersById,
    loadedChapterLimit,
    setLoadedChapterLimit,
    detailLoading,
    detailError,
    lastSubmittedRef,
    threads,
    projects,
    pendingEscalations,
    pendingCount,
    headThreadId,
    isFocusedHistorical,
    targetThreadId,
    visibleChapterIds,
    mergeThreadIntoSnapshot,
    hiddenChapterCount,
    setTrackedTurn,
    loadChapters,
    hasActivelyRunningDelegation,
    activeDetail,
    activeTurn,
    queuedForThread,
    isActiveTurnRunning,
    sentUserHistory,
    renderedChapters,
    totalRenderedItems,
    allChronologicalMessages,
  };
}

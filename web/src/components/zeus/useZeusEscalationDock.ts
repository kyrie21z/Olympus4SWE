import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";

import {
  listEscalations,
  type EscalationView,
  type ZeusProjectView,
  type ZeusStreamSnapshot,
  type ZeusThreadDetailResponse,
} from "../../api/zeusClient";
import { useT } from "../../i18n";
import {
  buildLiveStageProjectEntries,
  EMPTY_LIVE_STAGE_SELECTION,
} from "../../lib/deliberationPlayback";
import { mergeEscalationDiscussionDraft } from "../../lib/escalationDisplay";
import type { ZeusTrustFlowData } from "../../lib/useZeusTrustFlow";
import type { AppRoute } from "../../state/routes";
import type { NyxOpenRequest } from "./types";

export interface UseZeusEscalationDockArgs {
  activeMode: "zeus" | "context" | "settings";
  targetThreadId: string | null;
  activeDetail: ZeusThreadDetailResponse | null;
  visibleChapterIds: string[];
  chaptersById: Record<string, ZeusThreadDetailResponse>;
  pendingCount: number;
  pendingEscalations: EscalationView[];
  projects: ZeusProjectView[];
  trustFlow: ZeusTrustFlowData;
  composerRef: RefObject<HTMLTextAreaElement | null>;
  setSnapshot: Dispatch<SetStateAction<ZeusStreamSnapshot | null>>;
  setDraft: Dispatch<SetStateAction<string>>;
  loadChapters: (ids: string[], focusId: string | null) => Promise<void>;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onOpenNyx: (req?: NyxOpenRequest) => void;
}

export function useZeusEscalationDock({
  activeMode,
  targetThreadId,
  activeDetail,
  visibleChapterIds,
  chaptersById,
  pendingCount,
  pendingEscalations,
  projects,
  trustFlow,
  composerRef,
  setSnapshot,
  setDraft,
  loadChapters,
  onNavigate,
  onOpenNyx,
}: UseZeusEscalationDockArgs) {
  const t = useT();
  const [liveStageExpanded, setLiveStageExpanded] = useState(false);
  const [selectedStageProjectKey, setSelectedStageProjectKey] = useState<string | null>(null);
  const [dockExpandedOverride, setDockExpandedOverride] = useState<boolean | null>(null);
  const [activeDockEscalationId, setActiveDockEscalationId] = useState<string | null>(null);
  const [dockHighlighted, setDockHighlighted] = useState(false);
  const dockContainerRef = useRef<HTMLDivElement>(null);
  const dockHighlightTimerRef = useRef<number | null>(null);
  const prevCurrentThreadPendingRef = useRef<number>(0);

  const refreshPendingEscalations = useCallback(async () => {
    try {
      const res = await listEscalations({ scope: "user_inbox", status: "awaiting_user" });
      setSnapshot((prev) =>
        prev
          ? {
              ...prev,
              pending_escalations: res.escalations,
              pending_escalation_count: res.pending_user_count,
            }
          : prev,
      );
    } catch {
      // Best-effort refresh; live SSE stream reconciles when connected.
    }
  }, [setSnapshot]);

  const handleEscalationResolved = useCallback(
    (resolved?: EscalationView) => {
      if (resolved && resolved.status !== "awaiting_user") {
        setSnapshot((prev) => {
          if (!prev) return prev;
          const prevList = prev.pending_escalations ?? [];
          const nextPending = prevList.filter(
            (item) => item.escalation_id !== resolved.escalation_id,
          );
          const removed = nextPending.length < prevList.length;
          return {
            ...prev,
            pending_escalations: nextPending,
            pending_escalation_count: removed
              ? Math.max(0, (prev.pending_escalation_count ?? prevList.length) - 1)
              : nextPending.length,
          };
        });
      }
      void loadChapters(visibleChapterIds, targetThreadId);
      void refreshPendingEscalations();
      trustFlow.refresh();
    },
    [
      loadChapters,
      refreshPendingEscalations,
      setSnapshot,
      targetThreadId,
      trustFlow,
      visibleChapterIds,
    ],
  );

  const handleDiscussEscalationInChat = useCallback(
    (escalation: EscalationView) => {
      setDockExpandedOverride(false);
      if (activeMode !== "zeus") {
        onNavigate({ kind: "zeus" });
      }
      const projectLabel =
        escalation.project_slug ||
        projects.find((p) => p.project_id === escalation.project_id)?.slug ||
        "";
      const prefill = projectLabel
        ? t("关于 {project} 待裁决项 {id}（当前选项都不满意），我想继续讨论：", {
            project: projectLabel,
            id: escalation.escalation_id,
          })
        : t("关于待裁决项 {id}（当前选项都不满意），我想继续讨论：", {
            id: escalation.escalation_id,
          });
      setDraft((prev) => mergeEscalationDiscussionDraft(prev, escalation.escalation_id, prefill));
      window.setTimeout(() => {
        const el = composerRef.current;
        if (!el) return;
        el.focus();
        const endPos = el.value.length;
        el.setSelectionRange(endPos, endPos);
      }, 0);
    },
    [activeMode, composerRef, onNavigate, projects, setDraft, t],
  );

  const handleOpenNyxRef = useCallback(
    (ref: string) => {
      onOpenNyx({ docRef: ref });
    },
    [onOpenNyx],
  );

  const visibleThreadIds = useMemo(() => {
    const ids = new Set<string>(visibleChapterIds);
    if (targetThreadId) ids.add(targetThreadId);
    return ids;
  }, [targetThreadId, visibleChapterIds]);

  const { dockPendingEscalations, effectivePendingCount } = useMemo(() => {
    const loadedChapters: ZeusThreadDetailResponse[] = [];
    const seenChapterIds = new Set<string>();
    for (const cid of visibleChapterIds) {
      const ch = chaptersById[cid];
      if (ch && !seenChapterIds.has(cid)) {
        seenChapterIds.add(cid);
        loadedChapters.push(ch);
      }
    }
    if (activeDetail && !seenChapterIds.has(activeDetail.thread.thread_id)) {
      loadedChapters.push(activeDetail);
    }

    const resolvedInVisible = new Set<string>();
    const byId = new Map<string, EscalationView>();
    for (const ch of loadedChapters) {
      for (const esc of ch.escalations ?? []) {
        if (esc.status !== "awaiting_user") {
          resolvedInVisible.add(esc.escalation_id);
        } else if (esc.scope === "user_inbox") {
          byId.set(esc.escalation_id, esc);
        }
      }
    }
    let filteredFromSnapshot = 0;
    for (const esc of pendingEscalations) {
      if (resolvedInVisible.has(esc.escalation_id)) {
        filteredFromSnapshot += 1;
        continue;
      }
      if (
        esc.scope === "user_inbox" &&
        esc.status === "awaiting_user" &&
        !byId.has(esc.escalation_id)
      ) {
        byId.set(esc.escalation_id, esc);
      }
    }

    const currentList: EscalationView[] = [];
    const visibleOtherList: EscalationView[] = [];
    const otherList: EscalationView[] = [];
    for (const esc of byId.values()) {
      if (targetThreadId && esc.zeus_thread_id === targetThreadId) {
        currentList.push(esc);
      } else if (esc.zeus_thread_id && visibleThreadIds.has(esc.zeus_thread_id)) {
        visibleOtherList.push(esc);
      } else {
        otherList.push(esc);
      }
    }
    const ordered = [...currentList, ...visibleOtherList, ...otherList];
    const adjustedSnapshotCount = Math.max(0, pendingCount - filteredFromSnapshot);
    const syncedCount =
      ordered.length === 0 && filteredFromSnapshot > 0
        ? 0
        : Math.max(ordered.length, adjustedSnapshotCount);
    return { dockPendingEscalations: ordered, effectivePendingCount: syncedCount };
  }, [
    activeDetail,
    chaptersById,
    pendingCount,
    pendingEscalations,
    targetThreadId,
    visibleChapterIds,
    visibleThreadIds,
  ]);

  const currentThreadPendingCount = useMemo(
    () =>
      dockPendingEscalations.filter(
        (esc) => targetThreadId && esc.zeus_thread_id === targetThreadId,
      ).length,
    [dockPendingEscalations, targetThreadId],
  );

  const dockExpanded =
    dockExpandedOverride !== null ? dockExpandedOverride : currentThreadPendingCount > 0;
  const hasVisibleDock = dockPendingEscalations.length > 0;

  const liveStageProjects = useMemo(() => {
    const orderedChapters: ZeusThreadDetailResponse[] = [];
    if (activeDetail) orderedChapters.push(activeDetail);
    for (let i = visibleChapterIds.length - 1; i >= 0; i -= 1) {
      const id = visibleChapterIds[i];
      if (!id || id === targetThreadId) continue;
      const detail = chaptersById[id];
      if (detail) orderedChapters.push(detail);
    }

    return buildLiveStageProjectEntries({
      orderedChapters,
      matchedRunIdsByDelegation: trustFlow.matchedRunIdsByDelegation,
      projectionsByRunId: trustFlow.projectionsByRunId,
      pendingEscalations: dockPendingEscalations,
      fallbackLabel: t("全局任务"),
    });
  }, [
    activeDetail,
    chaptersById,
    dockPendingEscalations,
    t,
    targetThreadId,
    trustFlow.matchedRunIdsByDelegation,
    trustFlow.projectionsByRunId,
    visibleChapterIds,
  ]);

  const activeLiveStageProject = useMemo(() => {
    if (liveStageProjects.length === 0) return null;
    if (selectedStageProjectKey) {
      const matched = liveStageProjects.find(
        (entry) => entry.projectKey === selectedStageProjectKey,
      );
      if (matched) return matched;
    }
    return liveStageProjects[0] ?? null;
  }, [liveStageProjects, selectedStageProjectKey]);

  const liveStageSelection = activeLiveStageProject?.selection ?? EMPTY_LIVE_STAGE_SELECTION;

  const activeDockEscalation = useMemo(() => {
    if (dockPendingEscalations.length === 0) return null;
    if (activeDockEscalationId) {
      const found = dockPendingEscalations.find(
        (esc) => esc.escalation_id === activeDockEscalationId,
      );
      if (found) return found;
    }
    return dockPendingEscalations[0] ?? null;
  }, [activeDockEscalationId, dockPendingEscalations]);

  useEffect(() => {
    setDockExpandedOverride(null);
    setActiveDockEscalationId(null);
    prevCurrentThreadPendingRef.current = 0;
  }, [targetThreadId]);

  useEffect(() => {
    if (currentThreadPendingCount > 0 && prevCurrentThreadPendingRef.current === 0) {
      setDockExpandedOverride(null);
    }
    prevCurrentThreadPendingRef.current = currentThreadPendingCount;
  }, [currentThreadPendingCount]);

  useEffect(() => {
    return () => {
      if (dockHighlightTimerRef.current !== null) {
        window.clearTimeout(dockHighlightTimerRef.current);
      }
    };
  }, []);

  const focusEscalationDock = useCallback(
    (escalationId?: string) => {
      if (activeMode !== "zeus") {
        onNavigate({ kind: "zeus", threadId: targetThreadId ?? undefined });
      }
      if (escalationId) {
        setActiveDockEscalationId(escalationId);
      }
      setDockExpandedOverride(true);
      setDockHighlighted(true);
      if (dockHighlightTimerRef.current !== null) {
        window.clearTimeout(dockHighlightTimerRef.current);
      }
      dockHighlightTimerRef.current = window.setTimeout(() => {
        dockHighlightTimerRef.current = null;
        setDockHighlighted(false);
      }, 1400);
      window.requestAnimationFrame(() => {
        dockContainerRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
    },
    [activeMode, onNavigate, targetThreadId],
  );

  return {
    liveStageExpanded,
    setLiveStageExpanded,
    selectedStageProjectKey,
    setSelectedStageProjectKey,
    dockExpandedOverride,
    setDockExpandedOverride,
    activeDockEscalationId,
    setActiveDockEscalationId,
    dockHighlighted,
    dockContainerRef,
    dockPendingEscalations,
    effectivePendingCount,
    dockExpanded,
    hasVisibleDock,
    liveStageProjects,
    activeLiveStageProject,
    liveStageSelection,
    activeDockEscalation,
    handleEscalationResolved,
    handleDiscussEscalationInChat,
    handleOpenNyxRef,
    focusEscalationDock,
  };
}

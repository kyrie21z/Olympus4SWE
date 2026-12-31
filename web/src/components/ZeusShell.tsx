/*
 * L1 Primary Workspace Shell — Continuous Zeus Agent, Nyx Sticky-Notes Board, and Settings
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.) shell geometry,
 * Claude-inspired editorial display pairing & calm hero composition,
 * and New Computer Dot / Meta Muse continuous-agent mental model.
 */
import { AlertCircle, Layers, Settings, StickyNote } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ApiError } from "../api/client";
import {
  cancelZeusTurn,
  createZeusThread,
  getZeusThread,
  handoffZeusThread,
  renameZeusThread,
  sendZeusMessage,
  steerZeusThread,
  type VerificationReceiptView,
  type ZeusAttachmentRef,
  type ZeusProjectView,
  type ZeusRuntimeConfig,
  type ZeusThreadSummary,
} from "../api/zeusClient";
import { useI18n } from "../i18n";
import {
  createMessageCitation,
  formatCitedMessage,
  type MessageCitation,
} from "../lib/citation";
import { cn } from "../lib/cn";
import {
  clearComposerDraft,
  composeMessageWithPastedTexts,
  filterSlashCommands,
  matchSlashCommandQuery,
  NEW_THREAD_DRAFT_KEY,
  readComposerDraft,
  resolveDraftStorageKey,
  writeComposerDraft,
  type PastedTextItem,
  type SlashCommandEntry,
} from "../lib/composerUtils";
import { downloadChapterMarkdown } from "../lib/exportTranscript";
import type { View } from "../lib/labels";
import { useZeusTrustFlow } from "../lib/useZeusTrustFlow";
import { computeUnifiedActiveCount } from "../lib/verificationTrustFlow";
import { isMacPlatform, usePreferences, useSendShortcut } from "../state/preferences";
import { markRunReadAndVisited, useUnreadRunIds } from "../state/unreadRuns";
import { publishZeusNotificationFeed } from "./BackgroundNotificationCoordinator";
import { ComposerEscalationDock } from "./ComposerEscalationDock";
import { NyxContextBoard } from "./NyxContextBoard";
import { OlympusMark } from "./OlympusMark";
import { ProjectContextRail } from "./ProjectContextRail";
import { SettingsView } from "./SettingsView";
import { ZeusLiveStagePanel } from "./ZeusLiveStagePanel";
import { Button } from "./ui/button";
import { chapterDisplayTitle } from "./zeus/helpers";
import type { TextSelectionPayload } from "./zeus/AssistantSelectionToolbar";
import type { NyxOpenRequest, ZeusShellProps } from "./zeus/types";
import { useSideChat } from "./zeus/useSideChat";
import { useZeusChaptersStream } from "./zeus/useZeusChaptersStream";
import { useZeusCommandPalette } from "./zeus/useZeusCommandPalette";
import { useZeusComposerAttachments } from "./zeus/useZeusComposerAttachments";
import { useZeusEscalationDock } from "./zeus/useZeusEscalationDock";
import { useZeusProjectRail } from "./zeus/useZeusProjectRail";
import { useZeusScrollAndNavigation } from "./zeus/useZeusScrollAndNavigation";
import { useZeusSidebarState } from "./zeus/useZeusSidebarState";
import { ZeusComposer } from "./zeus/ZeusComposer";
import { ZeusOverlays } from "./zeus/ZeusOverlays";
import { ZeusSidebar } from "./zeus/ZeusSidebar";
import { ZeusTimeline } from "./zeus/ZeusTimeline";
import { ZeusTopbar } from "./zeus/ZeusTopbar";

export type { NyxOpenRequest, ZeusShellProps };

export function ZeusShell({
  activeMode,
  threadId,
  contextDocRef,
  contextSearchQuery,
  onConsumeContextDeepLink,
  sse,
  theme,
  onToggleTheme,
  onSetTheme,
  onNavigate,
  onOpenNyx,
  pendingFocusEscalationDock,
  onConsumeFocusEscalationDock,
  onToast,
}: ZeusShellProps) {
  const { t } = useI18n();
  const prefs = usePreferences();
  const [commandPaletteOpen, setCommandPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [activeEvidenceReceipt, setActiveEvidenceReceipt] =
    useState<VerificationReceiptView | null>(null);
  const [chaptersOpen, setChaptersOpen] = useState(false);
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);

  const sidebar = useZeusSidebarState();

  const initialDraftKey = resolveDraftStorageKey(threadId);
  const initialStoredDraft = useMemo(() => readComposerDraft(initialDraftKey), []);
  const [draft, setDraft] = useState(initialStoredDraft.text);
  const [pastedTexts, setPastedTexts] = useState<PastedTextItem[]>(
    initialStoredDraft.pastedTexts,
  );
  const pastedTextsRef = useRef<PastedTextItem[]>(initialStoredDraft.pastedTexts);
  const [previewPastedText, setPreviewPastedText] = useState<PastedTextItem | null>(null);
  const [previewCopied, setPreviewCopied] = useState(false);
  const [isComposing, setIsComposing] = useState(false);
  const [slashDismissedQuery, setSlashDismissedQuery] = useState<string | null>(null);
  const [slashActiveIndex, setSlashActiveIndex] = useState(0);
  const [hydratedDraftKey, setHydratedDraftKey] = useState<string>(initialDraftKey);
  const currentDraftKeyRef = useRef<string>(initialDraftKey);
  const draftRef = useRef<string>(initialStoredDraft.text);
  const [sending, setSending] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [handingOff, setHandingOff] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const sendShortcut = useSendShortcut();
  const isMac = useMemo(() => isMacPlatform(), []);

  // Inline chapter rename state
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [expandedDigests, setExpandedDigests] = useState<Record<string, boolean>>({});
  const unreadRunIds = useUnreadRunIds();

  const composerRef = useRef<HTMLTextAreaElement>(null);
  const historyCursorRef = useRef<number | null>(null);
  const draftBeforeHistoryRef = useRef<string>("");

  const stream = useZeusChaptersStream({
    activeMode,
    threadId,
    sse,
    setDraft,
  });

  const {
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
  } = stream;

  useEffect(() => {
    publishZeusNotificationFeed(snapshot, activeDetail?.delegations);
  }, [snapshot, activeDetail?.delegations]);

  const draftStorageKey = resolveDraftStorageKey(targetThreadId);
  currentDraftKeyRef.current = draftStorageKey;

  useEffect(() => {
    draftRef.current = draft;
  }, [draft]);

  useEffect(() => {
    pastedTextsRef.current = pastedTexts;
  }, [pastedTexts]);

  // Restore per-thread draft when switching threads (and migrate initial "__new__" input
  // when the homepage first resolves its head thread id without wiping user typing).
  // Updating `hydratedDraftKey` via state batches with `setDraft` so the persistence effect
  // skips the transition frame and never writes the previous thread's draft to the new key.
  useEffect(() => {
    if (hydratedDraftKey === draftStorageKey) return;

    const restored = readComposerDraft(draftStorageKey);
    const liveDraft = draftRef.current || composerRef.current?.value || "";
    const hasCurrentInput = liveDraft.length > 0 || pastedTextsRef.current.length > 0;
    const resolvingInitialHead =
      hydratedDraftKey === NEW_THREAD_DRAFT_KEY &&
      draftStorageKey !== NEW_THREAD_DRAFT_KEY &&
      !threadId;

    if (
      resolvingInitialHead &&
      hasCurrentInput &&
      !restored.text &&
      restored.pastedTexts.length === 0
    ) {
      clearComposerDraft(NEW_THREAD_DRAFT_KEY);
      writeComposerDraft(draftStorageKey, liveDraft, pastedTextsRef.current);
      draftRef.current = liveDraft;
      setDraft((prev) => (prev.length > 0 ? prev : liveDraft));
      setHydratedDraftKey(draftStorageKey);
      return;
    }

    setHydratedDraftKey(draftStorageKey);
    draftRef.current = restored.text;
    setDraft(restored.text);
    setPastedTexts(restored.pastedTexts);
    setSlashDismissedQuery(null);
    setSlashActiveIndex(0);
  }, [draftStorageKey, hydratedDraftKey, threadId]);

  // Persist current thread draft whenever it changes after hydration settles.
  useEffect(() => {
    if (hydratedDraftKey !== draftStorageKey) return;
    writeComposerDraft(draftStorageKey, draft, pastedTexts);
  }, [draft, pastedTexts, draftStorageKey, hydratedDraftKey]);

  const isTurnRunning = isActiveTurnRunning || sending;
  const isThreadBusyForHandoff = isTurnRunning || queuedForThread.length > 0;

  useEffect(() => {
    historyCursorRef.current = null;
    draftBeforeHistoryRef.current = "";
  }, [targetThreadId]);

  const projectRail = useZeusProjectRail({
    activeMode,
    activeDetail,
    activeTurn,
    allChronologicalMessages,
    projects,
    setMoreMenuOpen,
    setShortcutsOpen,
  });

  const [citations, setCitations] = useState<MessageCitation[]>([]);
  const citationsRef = useRef<MessageCitation[]>(citations);
  citationsRef.current = citations;

  const sideChat = useSideChat({
    projectSlug: projectRail.projectRailSlug ?? projectRail.recallProjectSlug,
    runId: null,
  });

  // Global Alt+/ shortcut toggles Side Chat in the unified right drawer.
  useEffect(() => {
    if (activeMode !== "zeus") return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        !event.isComposing &&
        event.altKey &&
        !event.ctrlKey &&
        !event.metaKey &&
        (event.key === "/" || event.code === "Slash")
      ) {
        event.preventDefault();
        projectRail.handleToggleSideChat();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeMode, projectRail.handleToggleSideChat]);

  const handleQuoteToComposer = useCallback((payload: TextSelectionPayload) => {
    const nextCite = createMessageCitation(payload.messageId, payload.text, payload.role);
    if (!nextCite.excerpt) return;
    setCitations((prev) => {
      if (
        prev.some(
          (item) =>
            item.messageId === nextCite.messageId && item.excerpt === nextCite.excerpt,
        )
      ) {
        return prev;
      }
      return [...prev, nextCite];
    });
    window.setTimeout(() => composerRef.current?.focus(), 0);
  }, []);

  const handleRemoveCitation = useCallback((id: string) => {
    setCitations((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const handleAskInSideChat = useCallback(
    (payload: TextSelectionPayload) => {
      sideChat.seedQuote({ excerpt: payload.text, messageId: payload.messageId });
      projectRail.handleOpenSideChat();
    },
    [projectRail.handleOpenSideChat, sideChat.seedQuote],
  );

  const handlePromoteSideChat = useCallback((promotedText: string) => {
    const clean = promotedText.trim();
    if (!clean) return;
    setDraft((prev) => {
      const existing = prev.trim();
      return existing ? `${existing}\n\n${clean}` : clean;
    });
    window.setTimeout(() => {
      const el = composerRef.current;
      if (!el) return;
      el.focus();
      const len = el.value.length;
      el.setSelectionRange(len, len);
    }, 0);
  }, []);

  const trustFlow = useZeusTrustFlow({
    enabled: activeMode === "zeus",
    chaptersById,
    visibleChapterIds,
    activeProjectSlug: projectRail.projectRailSlug,
    hasActivelyRunningDelegation,
  });

  const runningCount = useMemo(
    () =>
      computeUnifiedActiveCount({
        snapshot,
        chaptersById,
        projectionsByRunId: trustFlow.projectionsByRunId,
      }),
    [chaptersById, snapshot, trustFlow.projectionsByRunId],
  );

  const mergeProjectIntoSnapshot = useCallback(
    (incoming: ZeusProjectView) => {
      setSnapshot((prev) => {
        if (!prev) return prev;
        const idx = prev.projects.findIndex((p) => p.project_id === incoming.project_id);
        const nextProjects =
          idx >= 0
            ? prev.projects.map((p, i) => (i === idx ? incoming : p))
            : [...prev.projects, incoming];
        return {
          ...prev,
          projects: nextProjects,
        };
      });
      if (projectRail.projectRailSlug === incoming.slug) {
        projectRail.bumpProjectRailRefresh();
      }
    },
    [projectRail.bumpProjectRailRefresh, projectRail.projectRailSlug, setSnapshot],
  );

  const escalationDock = useZeusEscalationDock({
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
  });

  useEffect(() => {
    if (!pendingFocusEscalationDock) return;
    escalationDock.focusEscalationDock();
    onConsumeFocusEscalationDock?.();
  }, [pendingFocusEscalationDock, escalationDock, onConsumeFocusEscalationDock]);

  const scrollNav = useZeusScrollAndNavigation({
    activeMode,
    targetThreadId,
    activeDetail,
    allChronologicalMessages,
    totalRenderedItems,
    isTurnRunning,
    activeTurn,
    queuedCount: queuedForThread.length,
    sendError,
    dockExpanded: escalationDock.dockExpanded,
    hasVisibleDock: escalationDock.hasVisibleDock,
    onNavigate,
  });

  const attachments = useZeusComposerAttachments({
    targetThreadId,
    composerRef,
    draftRef,
    historyCursorRef,
    pastedTextsRef,
    previewPastedText,
    setDraft,
    setPastedTexts,
    setPreviewPastedText,
    setSlashDismissedQuery,
  });

  const slashQuery = !isComposing ? matchSlashCommandQuery(draft) : null;
  const slashSuggestions = useMemo(() => {
    if (slashQuery === null) return [];
    if (slashDismissedQuery === slashQuery) return [];
    return filterSlashCommands(slashQuery);
  }, [slashQuery, slashDismissedQuery]);

  const safeSlashIndex =
    slashSuggestions.length > 0 ? Math.min(slashActiveIndex, slashSuggestions.length - 1) : 0;

  useEffect(() => {
    setSlashActiveIndex(0);
  }, [slashQuery]);

  function applySlashCommand(entry: SlashCommandEntry, mode: "execute" | "complete" = "execute") {
    if (
      mode === "execute" &&
      entry.kind === "command" &&
      !entry.argsHintKey &&
      attachments.readyComposerAttachments.length === 0 &&
      pastedTextsRef.current.length === 0
    ) {
      setSlashDismissedQuery(null);
      setSlashActiveIndex(0);
      void submitMessage(entry.command);
      return;
    }

    const nextText = entry.localizedInsertTextKey
      ? t(entry.localizedInsertTextKey)
      : (entry.insertText ?? `${entry.command} `);
    const nextSlashQuery = matchSlashCommandQuery(nextText);
    historyCursorRef.current = null;
    setSlashDismissedQuery(nextSlashQuery);
    setSlashActiveIndex(0);
    setDraft(nextText);
    window.setTimeout(() => {
      const el = composerRef.current;
      if (!el) return;
      el.focus();
      const endPos = nextText.length;
      el.setSelectionRange(endPos, endPos);
    }, 0);
  }

  const mentionMatch =
    slashSuggestions.length === 0 ? /(?:^|\s)@([A-Za-z0-9_-]*)$/.exec(draft) : null;
  const mentionSuggestions = useMemo(() => {
    if (!mentionMatch) return [];
    const prefix = mentionMatch[1].toLowerCase();
    return projects
      .filter((p) => !p.is_archived && p.slug.toLowerCase().startsWith(prefix))
      .slice(0, 6);
  }, [mentionMatch, projects]);

  function insertProjectMention(slug: string) {
    if (activeMode !== "zeus") {
      onNavigate({ kind: "zeus" });
    }
    setDraft((prev) => {
      if (/(?:^|\s)@[A-Za-z0-9_-]*$/.test(prev)) {
        return prev.replace(/@[A-Za-z0-9_-]*$/, `@${slug} `);
      }
      const sep = prev.length === 0 || /\s$/.test(prev) ? "" : " ";
      return `${prev}${sep}@${slug} `;
    });
    window.setTimeout(() => composerRef.current?.focus(), 0);
  }

  async function handleHandoffChapter() {
    if (!targetThreadId || handingOff || isThreadBusyForHandoff) return;
    setHandingOff(true);
    setSendError(null);
    try {
      const created = await handoffZeusThread(targetThreadId);
      const nextId = created.thread.thread_id;
      mergeThreadIntoSnapshot(created.thread, { demoteOthers: true });
      onNavigate({ kind: "zeus" });
      await loadChapters(
        [...visibleChapterIds.slice(-(loadedChapterLimit - 1)), nextId],
        nextId,
      );
      composerRef.current?.focus();
    } catch (err) {
      setSendError(err instanceof Error ? err.message : t("执行阶段交接失败"));
    } finally {
      setHandingOff(false);
    }
  }

  async function handleCommitRename(id: string) {
    const clean = renameDraft.trim();
    setRenamingId(null);
    if (!clean) return;
    try {
      const updated = await renameZeusThread(id, clean);
      mergeThreadIntoSnapshot(updated.thread);
      await loadChapters(visibleChapterIds, targetThreadId);
    } catch (err) {
      setSendError(err instanceof Error ? err.message : t("重命名章节失败"));
    }
  }

  async function handleCancelTurn() {
    if (!activeTurn || activeTurn.status !== "running" || cancelling) return;
    setCancelling(true);
    setSendError(null);
    try {
      const res = await cancelZeusTurn(activeTurn.turn_id);
      setTrackedTurn(res.turn);
      if (targetThreadId) {
        void loadChapters(visibleChapterIds, targetThreadId);
      }
    } catch (err) {
      setSendError(err instanceof Error ? err.message : t("中断 Zeus 回合失败"));
    } finally {
      setCancelling(false);
    }
  }

  const canSubmitComposer =
    !sending &&
    !attachments.hasUploadingAttachments &&
    !attachments.hasFailedAttachments &&
    (Boolean(draft.trim()) ||
      attachments.readyComposerAttachments.length > 0 ||
      pastedTexts.length > 0 ||
      citations.length > 0);

  async function submitMessage(rawText: string, intent?: "send" | "steer" | "queue") {
    const trimmedRaw = rawText.trim();
    if (sending) return;
    if (attachments.hasUploadingAttachments || attachments.hasFailedAttachments) {
      attachments.setAttachmentNotice(t("请等待图片上传完成或移除失败图片后再发送"));
      return;
    }
    const attachmentRefs: ZeusAttachmentRef[] = attachments.readyComposerAttachments.map(
      (att) => ({
        attachment_id: att.attachment_id,
        name: att.name,
      }),
    );
    const originDraftKey = draftStorageKey;
    const currentPastedTexts = pastedTextsRef.current;
    const clearAllDraftState = (resolvedId?: string | null) => {
      clearComposerDraft(originDraftKey);
      const resolvedKey = resolvedId ? resolveDraftStorageKey(resolvedId) : null;
      if (resolvedKey) {
        clearComposerDraft(resolvedKey);
      }
      const stillOnOrigin =
        currentDraftKeyRef.current === originDraftKey ||
        (originDraftKey === NEW_THREAD_DRAFT_KEY &&
          Boolean(resolvedKey) &&
          currentDraftKeyRef.current === resolvedKey);
      if (stillOnOrigin) {
        setDraft("");
        setPastedTexts([]);
        setCitations([]);
        setPreviewPastedText(null);
        setSlashDismissedQuery(null);
      }
      return stillOnOrigin;
    };

    if (attachmentRefs.length === 0 && currentPastedTexts.length === 0) {
      if (trimmedRaw === "/recall" || trimmedRaw.startsWith("/recall ")) {
        const query = trimmedRaw.slice("/recall".length).trim();
        historyCursorRef.current = null;
        draftBeforeHistoryRef.current = "";
        clearAllDraftState();
        onOpenNyx({ tab: "search", searchQuery: query });
        return;
      }
      if (trimmedRaw === "/context") {
        historyCursorRef.current = null;
        draftBeforeHistoryRef.current = "";
        clearAllDraftState();
        onNavigate({ kind: "context" });
        return;
      }
      if (trimmedRaw === "/runs") {
        historyCursorRef.current = null;
        draftBeforeHistoryRef.current = "";
        clearAllDraftState();
        onNavigate({ kind: "runs" });
        return;
      }
      if (trimmedRaw === "/settings") {
        historyCursorRef.current = null;
        draftBeforeHistoryRef.current = "";
        clearAllDraftState();
        onNavigate({ kind: "settings" });
        return;
      }
    }

    const expandedRaw =
      trimmedRaw === "/status"
        ? t("请汇总当前所有活跃项目、运行中委派任务和待处理升级的状态。")
        : rawText;
    const composedBody = composeMessageWithPastedTexts(expandedRaw, currentPastedTexts);
    const currentCitations = citationsRef.current;
    const text =
      currentCitations.length > 0
        ? formatCitedMessage(currentCitations, composedBody)
        : composedBody;
    if (!text && attachmentRefs.length === 0) return;

    historyCursorRef.current = null;
    draftBeforeHistoryRef.current = "";
    scrollNav.snapToBottomForSubmit(targetThreadId);

    const effectiveIntent = intent ?? (isActiveTurnRunning ? "steer" : "send");

    setSending(true);
    setSendError(null);
    attachments.setAttachmentNotice(null);
    let activeSendTargetId = targetThreadId;
    try {
      let sendTargetId = targetThreadId;
      let nextIds = visibleChapterIds;
      if (!sendTargetId) {
        const created = await createZeusThread({});
        sendTargetId = created.thread.thread_id;
        mergeThreadIntoSnapshot(created.thread);
        nextIds = [sendTargetId];
      }
      activeSendTargetId = sendTargetId;
      lastSubmittedRef.current = { threadId: sendTargetId, text };
      const modelPayload = {
        ...(prefs.defaultProvider ? { provider: prefs.defaultProvider } : {}),
        ...(prefs.defaultModel ? { model: prefs.defaultModel } : {}),
      };
      const attachmentPayload = attachmentRefs.length > 0 ? { attachments: attachmentRefs } : {};

      if (effectiveIntent === "steer" || effectiveIntent === "queue" || isActiveTurnRunning) {
        const mode = effectiveIntent === "queue" ? "queue" : "steer";
        const steered = await steerZeusThread(sendTargetId, {
          message: text,
          mode,
          ...attachmentPayload,
          ...modelPayload,
        });
        if (clearAllDraftState(sendTargetId)) {
          attachments.clearComposerAttachments();
        }
        if (steered.turn) {
          setTrackedTurn(steered.turn);
        }
        if (steered.queued_message) {
          const queuedItem = steered.queued_message;
          setSnapshot((prev) => {
            if (!prev) return prev;
            const existing = prev.queued_messages ?? [];
            if (existing.some((item) => item.queue_id === queuedItem.queue_id)) {
              return prev;
            }
            const nextQueued =
              queuedItem.mode === "steer"
                ? [queuedItem, ...existing]
                : [...existing, queuedItem];
            return { ...prev, queued_messages: nextQueued };
          });
        }
        await loadChapters(nextIds, sendTargetId);
        const refreshedHead = await getZeusThread(sendTargetId);
        mergeThreadIntoSnapshot(refreshedHead.thread);
      } else {
        const accepted = await sendZeusMessage(sendTargetId, {
          message: text,
          ...attachmentPayload,
          ...modelPayload,
        });
        if (clearAllDraftState(sendTargetId)) {
          attachments.clearComposerAttachments();
        }
        setTrackedTurn(accepted.turn);
        await loadChapters(nextIds, sendTargetId);
        const refreshedHead = await getZeusThread(sendTargetId);
        mergeThreadIntoSnapshot(refreshedHead.thread);
      }
    } catch (err) {
      const conflictThreadId = activeSendTargetId ?? targetThreadId;
      if (err instanceof ApiError && err.status === 409 && conflictThreadId) {
        try {
          const fallback = await steerZeusThread(conflictThreadId, {
            message: text,
            mode: "steer",
            ...(attachmentRefs.length > 0 ? { attachments: attachmentRefs } : {}),
            ...(prefs.defaultProvider ? { provider: prefs.defaultProvider } : {}),
            ...(prefs.defaultModel ? { model: prefs.defaultModel } : {}),
          });
          if (clearAllDraftState(conflictThreadId)) {
            attachments.clearComposerAttachments();
          }
          if (fallback.turn) setTrackedTurn(fallback.turn);
          await loadChapters(visibleChapterIds, conflictThreadId);
          return;
        } catch (fallbackErr) {
          setSendError(
            fallbackErr instanceof Error ? fallbackErr.message : t("中途插话或排队失败"),
          );
        }
      } else {
        setSendError(err instanceof Error ? err.message : t("发送消息给 Zeus 失败"));
      }
    } finally {
      setSending(false);
    }
  }

  function handleRetryFailedTurn() {
    const submittedForThread =
      lastSubmittedRef.current?.threadId === targetThreadId
        ? lastSubmittedRef.current.text.trim()
        : "";
    const msgs = activeDetail?.messages ?? [];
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

  function handleSelectChapter(th: ZeusThreadSummary) {
    if (th.thread_id === headThreadId) {
      onNavigate({ kind: "zeus" });
    } else {
      onNavigate({ kind: "zeus", threadId: th.thread_id });
    }
  }

  const headSummary = threads[0] ?? null;
  const activeChapterTitle =
    activeDetail?.thread.title ??
    threads.find((th) => th.thread_id === targetThreadId)?.title ??
    headSummary?.title ??
    "Zeus";
  const showChapterSubtitle =
    activeMode === "zeus" &&
    activeChapterTitle.trim().toLowerCase() !== "zeus" &&
    activeChapterTitle.trim().length > 0;
  const canHandoff =
    activeMode === "zeus" &&
    !isFocusedHistorical &&
    Boolean(targetThreadId) &&
    (activeDetail?.messages.length ?? 0) > 0;
  const canExportMarkdown =
    activeMode === "zeus" && Boolean(activeDetail) && (activeDetail?.messages.length ?? 0) > 0;

  const handleExportMarkdown = useCallback(() => {
    if (!activeDetail || activeDetail.messages.length === 0) return;
    downloadChapterMarkdown({
      thread_id: activeDetail.thread.thread_id,
      title: chapterDisplayTitle(activeDetail, t("对话片段")),
      created_at: activeDetail.thread.created_at,
      updated_at: activeDetail.thread.updated_at,
      messages: activeDetail.messages,
    });
  }, [activeDetail, t]);

  const isEmptyState =
    activeMode === "zeus" && !detailLoading && totalRenderedItems === 0 && !isTurnRunning;

  const handleClearComposer = useCallback(() => {
    setDraft("");
    setPastedTexts([]);
    setCitations([]);
    attachments.clearComposerAttachments();
    clearComposerDraft(draftStorageKey);
    historyCursorRef.current = null;
    setSlashDismissedQuery(null);
    setSlashActiveIndex(0);
    if (activeMode !== "zeus") {
      onNavigate({ kind: "zeus" });
    }
    window.setTimeout(() => composerRef.current?.focus(), 0);
  }, [activeMode, attachments.clearComposerAttachments, draftStorageKey, onNavigate]);

  const modKeyLabel = isMac ? "⌘" : "Ctrl";
  const commandPaletteCommands = useZeusCommandPalette({
    activeMode,
    theme,
    threadId,
    headThreadId,
    isFocusedHistorical,
    canHandoff,
    handingOff,
    isThreadBusyForHandoff,
    draftLength: draft.length,
    pastedTextsLength: pastedTexts.length,
    composerAttachmentsLength: attachments.composerAttachments.length,
    projectRailSlug: projectRail.projectRailSlug,
    projects,
    threads,
    commandPaletteOpen,
    composerRef,
    setCommandPaletteOpen,
    setShortcutsOpen,
    setMoreMenuOpen,
    onNavigate,
    onOpenNyx,
    onToggleTheme,
    onOpenProjectRail: projectRail.openProjectRail,
    onClearComposer: handleClearComposer,
    applySlashCommand,
    handleHandoffChapter,
    handleSelectChapter,
  });

  const shortcutKbdLabel = sendShortcut === "enter" ? "↵" : isMac ? "⌘↵" : "Ctrl↵";
  const sendShortcutTitle =
    sendShortcut === "enter"
      ? t("Enter 发送（Shift+Enter 换行）")
      : isMac
        ? t("⌘+Enter 发送（Enter 换行）")
        : t("Ctrl+Enter 发送（Enter 换行）");
  const composerPlaceholder = isActiveTurnRunning
    ? activeTurn?.supports_steer
      ? t("Zeus 运行中：直接补充信息将即时注入当前回合，或点击排队等待本轮结束…")
      : t("Zeus 运行中：提交将安全中断当前回合后立即续跑，或点击排队等待本轮结束…")
    : t("对 Zeus 下达意图、@项目 委派，或 /recall 检索记忆…");

  return (
    <div
      id="zeus-shell"
      data-sidebar={sidebar.sidebarPinned ? "open" : sidebar.isSidebarPeek ? "peek" : "closed"}
      data-sidebar-pinned={sidebar.sidebarPinned ? "true" : "false"}
      data-mode={activeMode}
      className="relative flex h-dvh w-full overflow-hidden bg-background text-foreground"
    >
      <ZeusSidebar
        activeMode={activeMode}
        threadId={threadId}
        isFocusedHistorical={isFocusedHistorical}
        isSidebarVisible={sidebar.isSidebarVisible}
        isSidebarPeek={sidebar.isSidebarPeek}
        sidebarPinned={sidebar.sidebarPinned}
        runningCount={runningCount}
        pendingCount={pendingCount}
        effectivePendingCount={escalationDock.effectivePendingCount}
        hasDockPendingEscalations={escalationDock.dockPendingEscalations.length > 0}
        projects={projects}
        unreadRunIds={unreadRunIds}
        threads={threads}
        chaptersOpen={chaptersOpen}
        canHandoff={canHandoff}
        handingOff={handingOff}
        renamingId={renamingId}
        renameDraft={renameDraft}
        onOpenHoverPeek={sidebar.openHoverPeek}
        onScheduleCloseHoverPeek={sidebar.scheduleCloseHoverPeek}
        onToggleSidebarPin={sidebar.handleToggleSidebarPin}
        onDismissPeekOnSelect={sidebar.dismissPeekOnSelect}
        onNavigate={onNavigate}
        onFocusEscalationDock={() => escalationDock.focusEscalationDock()}
        onInsertProjectMention={insertProjectMention}
        onOpenProjectRail={(slug) => projectRail.openProjectRail(slug, { autoPulled: false })}
        onProjectUpdated={mergeProjectIntoSnapshot}
        onMarkRunVisited={markRunReadAndVisited}
        onProjectInteractionActiveChange={sidebar.handleProjectInteractionActiveChange}
        onToggleChaptersOpen={() => setChaptersOpen((prev) => !prev)}
        onHandoffChapter={() => void handleHandoffChapter()}
        onSelectChapter={handleSelectChapter}
        onStartRename={(id, title) => {
          setRenamingId(id);
          setRenameDraft(title);
        }}
        onRenameDraftChange={setRenameDraft}
        onCommitRename={(id) => void handleCommitRename(id)}
        onCancelRename={() => setRenamingId(null)}
      />

      {/* ── Main Surface Column ── */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <ZeusTopbar
          activeMode={activeMode}
          sidebarPinned={sidebar.sidebarPinned}
          showChapterSubtitle={showChapterSubtitle}
          activeChapterTitle={activeChapterTitle}
          runningCount={runningCount}
          effectivePendingCount={escalationDock.effectivePendingCount}
          hasDockPendingEscalations={escalationDock.dockPendingEscalations.length > 0}
          dockExpanded={escalationDock.dockExpanded}
          liveStageSelection={escalationDock.liveStageSelection}
          liveStageExpanded={escalationDock.liveStageExpanded}
          isMac={isMac}
          modKeyLabel={modKeyLabel}
          moreMenuOpen={moreMenuOpen}
          canHandoff={canHandoff}
          handingOff={handingOff}
          isThreadBusyForHandoff={isThreadBusyForHandoff}
          canExportMarkdown={canExportMarkdown}
          theme={theme}
          recallProjectSlug={projectRail.recallProjectSlug}
          recallProjectTitle={projectRail.recallProjectTitle}
          isProjectRailOpen={projectRail.isProjectRailOpen}
          isSideChatOpen={projectRail.isSideChatOpen}
          projectRailEmptyOpen={projectRail.projectRailEmptyOpen}
          onFocusEscalationDock={() => escalationDock.focusEscalationDock()}
          onToggleLiveStageExpanded={() => escalationDock.setLiveStageExpanded((prev) => !prev)}
          onOpenCommandPalette={() => {
            setShortcutsOpen(false);
            setMoreMenuOpen(false);
            setCommandPaletteOpen(true);
          }}
          onMoreMenuOpenChange={setMoreMenuOpen}
          onHandoffChapter={() => void handleHandoffChapter()}
          onExportMarkdown={handleExportMarkdown}
          onSetTheme={onSetTheme}
          onOpenShortcuts={() => {
            setMoreMenuOpen(false);
            setCommandPaletteOpen(false);
            setShortcutsOpen(true);
          }}
          onNavigate={onNavigate}
          onToggleSideChat={projectRail.handleToggleSideChat}
          onToggleProjectRailFromTopbar={projectRail.handleToggleProjectRailFromTopbar}
          onProjectRailEmptyOpenChange={projectRail.setProjectRailEmptyOpen}
          onToggleSidebarPin={sidebar.handleToggleSidebarPin}
          onToast={onToast}
        />

        {/* ── Active Surface Body ── */}
        {activeMode === "context" ? (
          <main className="flex-1 overflow-y-auto">
            <NyxContextBoard
              initialDocRef={contextDocRef}
              initialSearchQuery={contextSearchQuery}
              onConsumeDeepLink={onConsumeContextDeepLink}
            />
          </main>
        ) : activeMode === "settings" ? (
          <main className="flex-1 overflow-y-auto">
            <SettingsView
              theme={theme}
              onSetTheme={onSetTheme}
              activeThreadId={targetThreadId}
              onRuntimeConfigChanged={(cfg: ZeusRuntimeConfig) =>
                projectRail.setAutoPullDrawer(Boolean(cfg.auto_pull_project_drawer))
              }
              onDistilled={() => void loadChapters(visibleChapterIds, targetThreadId)}
            />
          </main>
        ) : (
          /* ── Continuous Zeus Surface (Single Mounted Main + Stable Composer Host) + Floating Left Live Stage ── */
          <div className="relative flex min-h-0 flex-1 overflow-hidden">
            <ZeusLiveStagePanel
              selection={escalationDock.liveStageSelection}
              projectEntries={escalationDock.liveStageProjects}
              activeProjectKey={escalationDock.activeLiveStageProject?.projectKey ?? null}
              onSelectProjectKey={escalationDock.setSelectedStageProjectKey}
              expanded={escalationDock.liveStageExpanded}
              onToggleExpanded={() => escalationDock.setLiveStageExpanded((prev) => !prev)}
              onClose={() => escalationDock.setLiveStageExpanded(false)}
              onOpenRun={handleNavigateRun}
            />
            <main
              data-zeus-layout={isEmptyState ? "empty" : "timeline"}
              className={cn(
                "flex min-h-0 min-w-0 flex-1 flex-col",
                isEmptyState
                  ? "items-center justify-center overflow-y-auto px-4 py-10 sm:px-6"
                  : "overflow-hidden",
              )}
            >
              {!isEmptyState && (
                <ZeusTimeline
                  timelineScrollRef={scrollNav.timelineScrollRef}
                  endRef={scrollNav.endRef}
                  hasVisibleDock={escalationDock.hasVisibleDock}
                  isFocusedHistorical={isFocusedHistorical}
                  activeChapterTitle={activeChapterTitle}
                  hiddenChapterCount={hiddenChapterCount}
                  detailError={detailError}
                  targetThreadId={targetThreadId}
                  renderedChapters={renderedChapters}
                  trustFlow={trustFlow}
                  highlightedMessageId={scrollNav.highlightedMessageId}
                  expandedDigests={expandedDigests}
                  dockExpanded={escalationDock.dockExpanded}
                  activeDockEscalation={escalationDock.activeDockEscalation}
                  isTurnRunning={isTurnRunning}
                  isActiveTurnRunning={isActiveTurnRunning}
                  activeTurn={activeTurn}
                  queuedForThread={queuedForThread}
                  showScrollToEnd={scrollNav.showScrollToEnd}
                  hasActivePopovers={slashSuggestions.length > 0 || mentionSuggestions.length > 0}
                  onTimelineScroll={scrollNav.handleTimelineScroll}
                  onCancelScrollingToEnd={scrollNav.cancelScrollingToEnd}
                  onNavigate={onNavigate}
                  onLoadEarlierChapters={() => setLoadedChapterLimit((n) => n + 3)}
                  onOpenProjectRail={projectRail.openProjectRail}
                  onOpenLightbox={attachments.setLightboxAttachment}
                  onSetExpandedDigests={setExpandedDigests}
                  onNavigateRun={handleNavigateRun}
                  onOpenEvidenceBundle={setActiveEvidenceReceipt}
                  onFocusEscalationDock={escalationDock.focusEscalationDock}
                  onEscalationResolved={escalationDock.handleEscalationResolved}
                  onOpenNyxRef={escalationDock.handleOpenNyxRef}
                  onDiscussEscalationInChat={escalationDock.handleDiscussEscalationInChat}
                  onRetryFailedTurn={handleRetryFailedTurn}
                  onScrollToTimelineEnd={scrollNav.scrollToTimelineEnd}
                  onQuoteToComposer={handleQuoteToComposer}
                  onAskInSideChat={handleAskInSideChat}
                  onFocusMessage={(msgId) => scrollNav.handleFocusRailMessage(msgId)}
                />
              )}

              {isEmptyState && (
                /* ── Claude-Inspired Calm Centered Empty Hero ── */
                <div className="mb-7 flex w-full max-w-[var(--chat-content-max-width)] flex-col items-center text-center">
                  <div className="mb-3 flex items-center gap-3">
                    <OlympusMark size={34} className="shrink-0" />
                    <h2 className="font-display text-3xl font-normal tracking-tight text-foreground sm:text-[2.125rem]">
                      {t("今天要推进什么？")}
                    </h2>
                  </div>
                  <p className="max-w-lg text-balance text-sm leading-relaxed text-muted-foreground">
                    {t(
                      "Zeus 作为你的常驻工程中枢持续在线：直接对话、@项目 委派给 Hermes，或 /recall 检索记忆便签。",
                    )}
                  </p>
                </div>
              )}

              {/* Stable Escalation Tray + Composer Host (never unmounts across detailLoading/isEmptyState) */}
              <div
                key="zeus-composer-host"
                className={cn(
                  "w-full shrink-0",
                  isEmptyState
                    ? "max-w-[var(--chat-content-max-width)]"
                    : cn(
                        "bg-background/95 px-4 pb-4 backdrop-blur-xs sm:px-6",
                        escalationDock.hasVisibleDock ? "pt-3" : "pt-2",
                      ),
                )}
              >
                <div
                  className={cn(
                    "mx-auto flex w-full max-w-[var(--chat-content-max-width)] flex-col",
                    isEmptyState ? "items-center gap-2.5" : "gap-2",
                  )}
                >
                  {escalationDock.dockPendingEscalations.length > 0 && (
                    <div ref={escalationDock.dockContainerRef} className="w-full">
                      <ComposerEscalationDock
                        escalations={escalationDock.dockPendingEscalations}
                        activeEscalationId={
                          escalationDock.activeDockEscalation?.escalation_id ?? null
                        }
                        currentThreadId={targetThreadId}
                        expanded={escalationDock.dockExpanded}
                        highlighted={escalationDock.dockHighlighted}
                        onToggleExpanded={escalationDock.setDockExpandedOverride}
                        onSelectEscalationId={escalationDock.setActiveDockEscalationId}
                        onResolved={escalationDock.handleEscalationResolved}
                        onConflictRefresh={escalationDock.handleEscalationResolved}
                        onNavigateRun={handleNavigateRun}
                        onOpenNyxDoc={escalationDock.handleOpenNyxRef}
                        onJumpToThread={(tid) => onNavigate({ kind: "zeus", threadId: tid })}
                        onDiscussInChat={escalationDock.handleDiscussEscalationInChat}
                      />
                    </div>
                  )}
                  {!isEmptyState && sendError && (
                    <div
                      className="flex items-start gap-2 rounded-xl border border-error/30 bg-error-surface px-3 py-2 text-xs text-error-foreground"
                      role="alert"
                    >
                      <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
                      <span>{sendError}</span>
                    </div>
                  )}
                  <ZeusComposer
                    composerRef={composerRef}
                    fileInputRef={attachments.fileInputRef}
                    draftRef={draftRef}
                    historyCursorRef={historyCursorRef}
                    draftBeforeHistoryRef={draftBeforeHistoryRef}
                    draft={draft}
                    isEmptyState={isEmptyState}
                    composerPlaceholder={composerPlaceholder}
                    isComposing={isComposing}
                    isDraggingImages={attachments.isDraggingImages}
                    composerAttachments={attachments.composerAttachments}
                    pastedTexts={pastedTexts}
                    citations={citations}
                    unicodeNotice={attachments.unicodeNotice}
                    attachmentNotice={attachments.attachmentNotice}
                    slashQuery={slashQuery}
                    slashSuggestions={slashSuggestions}
                    safeSlashIndex={safeSlashIndex}
                    mentionSuggestions={mentionSuggestions}
                    sentUserHistory={sentUserHistory}
                    isActiveTurnRunning={isActiveTurnRunning}
                    activeTurn={activeTurn}
                    cancelling={cancelling}
                    canSubmitComposer={canSubmitComposer}
                    sendShortcut={sendShortcut}
                    sendShortcutTitle={sendShortcutTitle}
                    shortcutKbdLabel={shortcutKbdLabel}
                    onDraftChange={setDraft}
                    onSetIsComposing={setIsComposing}
                    onSetSlashActiveIndex={setSlashActiveIndex}
                    onSetSlashDismissedQuery={setSlashDismissedQuery}
                    onApplySlashCommand={applySlashCommand}
                    onInsertProjectMention={insertProjectMention}
                    onComposerPaste={attachments.handleComposerPaste}
                    onComposerDragEnter={attachments.handleComposerDragEnter}
                    onComposerDragOver={attachments.handleComposerDragOver}
                    onComposerDragLeave={attachments.handleComposerDragLeave}
                    onComposerDrop={attachments.handleComposerDrop}
                    onEnqueueImageFiles={attachments.enqueueImageFiles}
                    onOpenLightbox={attachments.setLightboxAttachment}
                    onRetryComposerAttachment={attachments.retryComposerAttachment}
                    onRemoveComposerAttachment={attachments.removeComposerAttachment}
                    onPreviewPastedText={(item) => {
                      setPreviewCopied(false);
                      setPreviewPastedText(item);
                    }}
                    onRemovePastedText={attachments.removePastedText}
                    onRemoveCitation={handleRemoveCitation}
                    onFocusCitedMessage={(msgId) => scrollNav.handleFocusRailMessage(msgId)}
                    onClearUnicodeNotice={() => attachments.setUnicodeNotice(null)}
                    onClearAttachmentNotice={() => attachments.setAttachmentNotice(null)}
                    onNavigateTimelineMessages={scrollNav.navigateTimelineMessages}
                    onSubmitMessage={(text, mode) => void submitMessage(text, mode)}
                    onCancelTurn={() => void handleCancelTurn()}
                    onOpenSettings={() => onNavigate({ kind: "settings" })}
                  />
                </div>
              </div>

              {isEmptyState && (
                <div className="flex w-full max-w-[var(--chat-content-max-width)] flex-col items-center">
                  <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="text-muted-foreground hover:text-foreground"
                      onClick={() => onNavigate({ kind: "context" })}
                    >
                      <StickyNote className="size-3.5 text-primary" />
                      <span>{t("打开记忆便签")}</span>
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="text-muted-foreground hover:text-foreground"
                      onClick={() => onNavigate({ kind: "runs" })}
                    >
                      <Layers className="size-3.5 text-primary" />
                      <span>{t("查看全部运行")}</span>
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="text-muted-foreground hover:text-foreground"
                      onClick={() => onNavigate({ kind: "settings" })}
                    >
                      <Settings className="size-3.5 text-primary" />
                      <span>{t("字体与模型设置")}</span>
                    </Button>
                  </div>

                  {(detailError || sendError) && (
                    <div
                      className="mt-4 flex w-full items-start gap-2 rounded-xl border border-error/30 bg-error-surface px-3.5 py-2.5 text-xs text-error-foreground"
                      role="alert"
                    >
                      <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
                      <span>{sendError || detailError}</span>
                    </div>
                  )}
                </div>
              )}
            </main>

            {(projectRail.isDrawerOpen || projectRail.projectRailSlug !== null) && (
              <ProjectContextRail
                projectSlug={projectRail.projectRailSlug}
                projects={projects}
                activeTab={projectRail.rightPanelTab}
                onTabChange={projectRail.handleSelectRightPanelTab}
                expanded={projectRail.isDrawerOpen}
                expandedWidth={projectRail.rightPanelExpandedWidth}
                onToggleExpanded={projectRail.handleToggleProjectRailExpanded}
                onToggleExpandedWidth={projectRail.handleToggleRightPanelWidth}
                activeRunId={null}
                sideChat={sideChat}
                onPromoteSideChat={handlePromoteSideChat}
                routingSource={projectRail.projectRailMeta?.source}
                routingReason={projectRail.projectRailMeta?.reason}
                autoPulled={projectRail.projectRailMeta?.autoPulled}
                refreshKey={projectRail.projectRailRefresh}
                onCollapse={projectRail.handleCollapseProjectRail}
                onClose={projectRail.handleDismissProjectRail}
                onFocusMessage={scrollNav.handleFocusRailMessage}
                onOpenRuns={(slug) => onNavigate({ kind: "runs", projectSlug: slug })}
                onContinueProject={(slug) => insertProjectMention(slug)}
                onAliasesUpdated={projectRail.bumpProjectRailRefresh}
              />
            )}
          </div>
        )}
      </div>

      <ZeusOverlays
        previewPastedText={previewPastedText}
        previewCopied={previewCopied}
        onSetPreviewCopied={setPreviewCopied}
        onClosePreviewPastedText={() => setPreviewPastedText(null)}
        lightboxAttachment={attachments.lightboxAttachment}
        onCloseLightbox={() => attachments.setLightboxAttachment(null)}
        commandPaletteOpen={commandPaletteOpen}
        onCloseCommandPalette={() => setCommandPaletteOpen(false)}
        commandPaletteCommands={commandPaletteCommands}
        shortcutsOpen={shortcutsOpen}
        onCloseShortcuts={() => setShortcutsOpen(false)}
        onOpenSettings={() => onNavigate({ kind: "settings" })}
        activeEvidenceReceipt={activeEvidenceReceipt}
        onCloseEvidenceReceipt={() => setActiveEvidenceReceipt(null)}
      />
    </div>
  );
}

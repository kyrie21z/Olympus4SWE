/*
 * L1 Primary Workspace Shell — Continuous Zeus Agent, Nyx Sticky-Notes Board, and Settings
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.) shell geometry,
 * Claude-inspired editorial display pairing & calm hero composition,
 * and New Computer Dot / Meta Muse continuous-agent mental model.
 */
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Download,
  Eraser,
  ExternalLink,
  FileText,
  FolderGit2,
  History,
  ImagePlus,
  Inbox,
  Keyboard,
  Languages,
  Layers,
  Loader2,
  MessageSquare,
  Moon,
  MoreHorizontal,
  PanelLeft,
  PanelRight,
  Pencil,
  RefreshCw,
  RotateCcw,
  Scale,
  Search,
  Settings,
  ShieldAlert,
  Sparkles,
  Square,
  StickyNote,
  Sun,
  Terminal,
  Wrench,
  X,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
} from "react";

import { ApiError } from "../api/client";
import { useZeusStream } from "../api/useZeusStream";
import {
  cancelZeusTurn,
  createZeusThread,
  getZeusRuntimeConfig,
  getZeusThread,
  getZeusTurn,
  handoffZeusThread,
  listEscalations,
  renameZeusThread,
  sendZeusMessage,
  steerZeusThread,
  uploadZeusAttachment,
  type EscalationView,
  type VerificationReceiptView,
  type ZeusAttachmentRef,
  type ZeusAttachmentView,
  type ZeusDelegationView,
  type ZeusDigestView,
  type ZeusMessageView,
  type ZeusProjectView,
  type ZeusQueuedMessageView,
  type ZeusRuntimeConfig,
  type ZeusStreamSnapshot,
  type ZeusThreadDetailResponse,
  type ZeusThreadSummary,
  type ZeusTurnStatus,
} from "../api/zeusClient";
import { LocaleToggle, useI18n, useT } from "../i18n";
import {
  copyTextToClipboard,
  extractClipboardImageFiles,
  isSupportedImageFile,
} from "../lib/clipboard";
import { cn } from "../lib/cn";
import { isStopLossEscalation, parseStopLossSummary } from "../lib/stopLossCard";
import {
  isCommandPaletteTrigger,
  isShortcutsHelpTrigger,
} from "../lib/commandPalette";
import {
  INITIAL_PROJECT_RAIL_STATE,
  collapseProjectRailState,
  dismissProjectRailState,
  openProjectRailState,
  resolveRecallProjectSlug,
  toggleProjectRailFromTopbar,
  type ProjectRailMeta,
  type ProjectRailState,
} from "../lib/projectRailState";
import {
  clearComposerDraft,
  composeMessageWithPastedTexts,
  createPastedTextItem,
  filterSlashCommands,
  formatPastedByteSize,
  LARGE_PASTE_CHAR_THRESHOLD,
  matchSlashCommandQuery,
  MAX_PASTE_TEXT_ITEMS,
  NEW_THREAD_DRAFT_KEY,
  readComposerDraft,
  resolveDraftStorageKey,
  SLASH_COMMANDS,
  stripInvisibleUnicode,
  writeComposerDraft,
  type PastedTextItem,
  type SlashCommandEntry,
} from "../lib/composerUtils";
import {
  computeTimelineScrollState,
  readZeusScrollPosition,
  resolveRestoreScrollTarget,
  writeZeusScrollPosition,
} from "../lib/zeusScrollMemory";
import {
  buildFourAgentRolePills,
  delegationStatusLabelKey,
  resolveDelegationSubtitle,
} from "../lib/delegationDisplay";
import {
  cleanEscalationDumpFromMessage,
  mergeEscalationDiscussionDraft,
  resolveEscalationDisplay,
  resolveFourAgentHeadline,
} from "../lib/escalationDisplay";
import { downloadChapterMarkdown } from "../lib/exportTranscript";
import {
  buildLiveStageProjectEntries,
  EMPTY_LIVE_STAGE_SELECTION,
} from "../lib/deliberationPlayback";
import type { View } from "../lib/labels";
import { extractToolName } from "../lib/toolCallFormat";
import { useZeusTrustFlow } from "../lib/useZeusTrustFlow";
import {
  computeUnifiedActiveCount,
  matchLatestReceiptForRunIds,
  mergeDelegationRunIds,
  planChapterReceiptOwnership,
  resolveHandoffExecutionViewModel,
  selectActiveProjectionForDelegation,
} from "../lib/verificationTrustFlow";
import { isMacPlatform, usePreferences, useSendShortcut } from "../state/preferences";
import type { AppRoute } from "../state/routes";
import type { Theme } from "../state/workbench";
import { CommandPalette, type CommandPaletteAction } from "./CommandPalette";
import { ComposerEscalationDock } from "./ComposerEscalationDock";
import { ShortcutsDialog } from "./ShortcutsDialog";
import {
  EscalationLiveProgressStrip,
  isDelegationActivelyRunning,
} from "./EscalationLiveProgressStrip";
import { EscalationRulingCard } from "./EscalationRulingCard";
import { VerificationEvidenceModal } from "./VerificationEvidenceModal";
import { VerificationReceiptCard } from "./VerificationReceiptCard";
import { ZeusHandoffExecutionCard } from "./ZeusHandoffExecutionCard";
import { ZeusLiveStagePanel } from "./ZeusLiveStagePanel";
import { InlineCodeText } from "./InlineCodeText";
import { ProjectSidebarSection } from "./ProjectSidebarSection";
import { MarkdownContent } from "./MarkdownContent";
import { ModelSwitcherPopover } from "./ModelSwitcherPopover";
import { NyxContextBoard } from "./NyxContextBoard";
import { OlympusMark } from "./OlympusMark";
import { ProjectContextRail } from "./ProjectContextRail";
import { SettingsView } from "./SettingsView";
import { ToolCallDisclosure } from "./ToolCallDisclosure";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";
import { Kbd } from "./ui/kbd";
import { Popover, PopoverPopup, PopoverTrigger } from "./ui/popover";
import { ScrollArea } from "./ui/scroll-area";
import { Separator } from "./ui/separator";
import { StatusDot } from "./ui/status-dot";

export interface NyxOpenRequest {
  tab?: "profile" | "projects" | "lessons" | "search";
  docRef?: string;
  searchQuery?: string;
}

export interface ZeusShellProps {
  activeMode: "zeus" | "context" | "settings";
  threadId?: string;
  contextDocRef?: string;
  contextSearchQuery?: string;
  onConsumeContextDeepLink?: () => void;
  sse: boolean;
  theme: Theme;
  onToggleTheme: () => void;
  onSetTheme: (theme: Theme) => void;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onOpenNyx: (req?: NyxOpenRequest) => void;
}

type TimelineItem =
  | { kind: "message"; sortKey: string; rank: number; data: ZeusMessageView }
  | { kind: "delegation"; sortKey: string; rank: number; data: ZeusDelegationView }
  | { kind: "escalation"; sortKey: string; rank: number; data: EscalationView }
  | { kind: "digest"; sortKey: string; rank: number; data: ZeusDigestView };

function isCaretOnFirstLine(el: HTMLTextAreaElement): boolean {
  if (el.selectionStart !== el.selectionEnd) return false;
  return !el.value.slice(0, el.selectionStart).includes("\n");
}

function isCaretOnLastLine(el: HTMLTextAreaElement): boolean {
  if (el.selectionStart !== el.selectionEnd) return false;
  return !el.value.slice(el.selectionEnd).includes("\n");
}

const MESSAGE_NAV_HIGHLIGHT_MS = 1200;

const INITIAL_CONTINUOUS_CHAPTERS = 3;
const PASTED_TEXT_PREVIEW_CHAR_LIMIT = 120_000;

function MessageCopyButton({
  messageId,
  text,
}: {
  messageId: string;
  text: string;
}) {
  const t = useT();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopy = useCallback(async () => {
    if (!text) return;
    const ok = await copyTextToClipboard(text);
    if (!ok) return;
    setCopied(true);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      setCopied(false);
      timerRef.current = null;
    }, 1800);
  }, [text]);

  return (
    <button
      type="button"
      data-copy-message={messageId}
      data-copied={copied ? "true" : undefined}
      onClick={() => void handleCopy()}
      aria-label={copied ? t("已复制") : t("复制消息")}
      title={copied ? t("已复制") : t("复制消息")}
      className={cn(
        "inline-flex cursor-pointer items-center gap-1 rounded-md border border-transparent px-1.5 py-0.5 text-3xs font-medium transition-[opacity,colors,transform] duration-150 active:scale-[0.97]",
        copied
          ? "border-success/25 bg-success-surface text-success-foreground opacity-100"
          : "text-muted-foreground opacity-0 hover:border-border/70 hover:bg-accent hover:text-foreground focus-visible:opacity-100 group-hover/msg:opacity-100 group-focus-within/msg:opacity-100",
      )}
    >
      {copied ? (
        <>
          <Check className="size-3" aria-hidden="true" />
          <span>{t("已复制")}</span>
        </>
      ) : (
        <>
          <Copy className="size-3" aria-hidden="true" />
          <span>{t("复制")}</span>
        </>
      )}
    </button>
  );
}

type ComposerAttachmentItem = {
  localId: string;
  file: File;
  name: string;
  previewUrl: string;
  status: "uploading" | "ready" | "error";
  attachment?: ZeusAttachmentView;
  error?: string;
};

type LightboxAttachment = {
  url: string;
  name: string;
  mimeType?: string;
  sizeBytes?: number;
};

const MAX_COMPOSER_ATTACHMENTS = 6;
const MAX_COMPOSER_ATTACHMENT_BYTES = 10 * 1024 * 1024;

function formatAttachmentBytes(bytes?: number): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function makeLocalAttachmentId(): string {
  return `att-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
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

function formatChapterDate(iso: string | undefined): string {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso.slice(0, 10);
    const m = String(dt.getMonth() + 1).padStart(2, "0");
    const d = String(dt.getDate()).padStart(2, "0");
    return `${m}-${d}`;
  } catch {
    return iso.slice(0, 10);
  }
}

function chapterDisplayTitle(
  chapter: ZeusThreadDetailResponse,
  fallbackLabel: string,
): string {
  const raw = chapter.thread.title.trim();
  if (raw && raw.toLowerCase() !== "zeus") return raw;
  const firstUser = chapter.messages.find((m) => m.role === "user");
  if (firstUser) {
    const clean = firstUser.content.trim().replace(/\s+/g, " ");
    if (clean) return clean.length > 36 ? `${clean.slice(0, 35)}…` : clean;
  }
  return fallbackLabel;
}

function sortChaptersByHeadPriority(list: ZeusThreadSummary[]): ZeusThreadSummary[] {
  return [...list].sort((a, b) => {
    const pinnedDiff = Number(Boolean(b.pinned)) - Number(Boolean(a.pinned));
    if (pinnedDiff !== 0) return pinnedDiff;
    const createdCmp = b.created_at.localeCompare(a.created_at);
    if (createdCmp !== 0) return createdCmp;
    return b.updated_at.localeCompare(a.updated_at);
  });
}

function orderContinuousChapters(picked: ZeusThreadSummary[], headId: string | null): string[] {
  const ordered = [...picked].sort((a, b) => {
    const aIsHead = headId !== null && a.thread_id === headId;
    const bIsHead = headId !== null && b.thread_id === headId;
    if (aIsHead !== bIsHead) return aIsHead ? 1 : -1;
    const createdCmp = a.created_at.localeCompare(b.created_at);
    return createdCmp !== 0 ? createdCmp : a.thread_id.localeCompare(b.thread_id);
  });
  return ordered.map((th) => th.thread_id);
}

function buildTimeline(detail: ZeusThreadDetailResponse): TimelineItem[] {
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
  for (const dig of detail.digests ?? []) {
    items.push({
      kind: "digest",
      sortKey: dig.last_message_at || dig.created_at,
      rank: 5,
      data: dig,
    });
  }
  items.sort((a, b) => {
    const cmp = a.sortKey.localeCompare(b.sortKey);
    return cmp !== 0 ? cmp : a.rank - b.rank;
  });
  return items;
}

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
}: ZeusShellProps) {
  const { t, locale, toggleLocale } = useI18n();
  const prefs = usePreferences();
  const [commandPaletteOpen, setCommandPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [activeEvidenceReceipt, setActiveEvidenceReceipt] =
    useState<VerificationReceiptView | null>(null);

  const [snapshot, setSnapshot] = useState<ZeusStreamSnapshot | null>(null);
  const [chaptersById, setChaptersById] = useState<Record<string, ZeusThreadDetailResponse>>({});
  const [loadedChapterLimit, setLoadedChapterLimit] = useState(INITIAL_CONTINUOUS_CHAPTERS);
  const [chaptersOpen, setChaptersOpen] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  const [sidebarPinned, setSidebarPinned] = useState(false);
  const [sidebarHovered, setSidebarHovered] = useState(false);
  const [liveStageExpanded, setLiveStageExpanded] = useState(false);
  const [selectedStageProjectKey, setSelectedStageProjectKey] = useState<string | null>(null);
  const suppressHoverRef = useRef(false);
  const hoverCloseTimerRef = useRef<number | null>(null);
  const projectInteractionActiveRef = useRef(false);
  const sidebarPointerInsideRef = useRef(false);
  const [dockExpandedOverride, setDockExpandedOverride] = useState<boolean | null>(null);
  const [activeDockEscalationId, setActiveDockEscalationId] = useState<string | null>(null);
  const [dockHighlighted, setDockHighlighted] = useState(false);
  const dockContainerRef = useRef<HTMLDivElement>(null);
  const dockHighlightTimerRef = useRef<number | null>(null);
  const prevCurrentThreadPendingRef = useRef<number>(0);

  const isSidebarPeek = !sidebarPinned && sidebarHovered;
  const isSidebarVisible = sidebarPinned || isSidebarPeek;

  const clearHoverCloseTimer = useCallback(() => {
    if (hoverCloseTimerRef.current !== null) {
      window.clearTimeout(hoverCloseTimerRef.current);
      hoverCloseTimerRef.current = null;
    }
  }, []);

  const openHoverPeek = useCallback(() => {
    sidebarPointerInsideRef.current = true;
    if (sidebarPinned || suppressHoverRef.current) return;
    clearHoverCloseTimer();
    setSidebarHovered(true);
  }, [clearHoverCloseTimer, sidebarPinned]);

  const scheduleCloseHoverPeek = useCallback(() => {
    sidebarPointerInsideRef.current = false;
    if (projectInteractionActiveRef.current) return;
    clearHoverCloseTimer();
    hoverCloseTimerRef.current = window.setTimeout(() => {
      hoverCloseTimerRef.current = null;
      if (projectInteractionActiveRef.current) return;
      suppressHoverRef.current = false;
      setSidebarHovered(false);
    }, 140);
  }, [clearHoverCloseTimer]);

  const handleToggleSidebarPin = useCallback(() => {
    clearHoverCloseTimer();
    if (sidebarPinned) {
      suppressHoverRef.current = true;
      setSidebarHovered(false);
      setSidebarPinned(false);
    } else {
      suppressHoverRef.current = false;
      setSidebarHovered(false);
      setSidebarPinned(true);
    }
  }, [clearHoverCloseTimer, sidebarPinned]);

  const dismissPeekOnSelect = useCallback(() => {
    if (!sidebarPinned) {
      clearHoverCloseTimer();
      setSidebarHovered(false);
    }
  }, [clearHoverCloseTimer, sidebarPinned]);

  useEffect(() => {
    return () => clearHoverCloseTimer();
  }, [clearHoverCloseTimer]);
  const initialDraftKey = resolveDraftStorageKey(threadId);
  const initialStoredDraft = useMemo(() => readComposerDraft(initialDraftKey), []);
  const [draft, setDraft] = useState(initialStoredDraft.text);
  const [pastedTexts, setPastedTexts] = useState<PastedTextItem[]>(
    initialStoredDraft.pastedTexts,
  );
  const pastedTextsRef = useRef<PastedTextItem[]>(initialStoredDraft.pastedTexts);
  const [previewPastedText, setPreviewPastedText] = useState<PastedTextItem | null>(null);
  const [previewCopied, setPreviewCopied] = useState(false);
  const [unicodeNotice, setUnicodeNotice] = useState<string | null>(null);
  const unicodeNoticeTimerRef = useRef<number | null>(null);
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
  const [localTurn, setLocalTurn] = useState<ZeusTurnStatus | null>(null);
  const sendShortcut = useSendShortcut();
  const isMac = useMemo(() => isMacPlatform(), []);

  // Inline chapter rename state
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [projectRailState, setProjectRailState] = useState<ProjectRailState>(
    INITIAL_PROJECT_RAIL_STATE,
  );
  const projectRailStateRef = useRef<ProjectRailState>(INITIAL_PROJECT_RAIL_STATE);
  const [projectRailEmptyOpen, setProjectRailEmptyOpen] = useState(false);
  const projectRailSlug = projectRailState.activeSlug;
  const projectRailExpanded = projectRailState.expanded;
  const projectRailMeta = projectRailState.meta;
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const [projectRailRefresh, setProjectRailRefresh] = useState(0);
  const commitProjectRailState = useCallback((next: ProjectRailState) => {
    projectRailStateRef.current = next;
    setProjectRailState(next);
  }, []);
  const [autoPullDrawer, setAutoPullDrawer] = useState<boolean | null>(null);
  const [highlightedMessageId, setHighlightedMessageId] = useState<string | null>(null);
  const [expandedDigests, setExpandedDigests] = useState<Record<string, boolean>>({});
  const seenAutoPullKeysRef = useRef<Set<string>>(new Set());
  const activeAutoPullTurnRef = useRef<{ turnId: string; slug: string } | null>(null);
  const pendingFocusMessageIdRef = useRef<string | null>(null);
  const highlightTimerRef = useRef<number | null>(null);

  const composerRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const dragDepthRef = useRef<number>(0);
  const [composerAttachments, setComposerAttachments] = useState<ComposerAttachmentItem[]>([]);
  const composerAttachmentsRef = useRef<ComposerAttachmentItem[]>([]);
  const [isDraggingImages, setIsDraggingImages] = useState(false);
  const [attachmentNotice, setAttachmentNotice] = useState<string | null>(null);
  const [lightboxAttachment, setLightboxAttachment] = useState<LightboxAttachment | null>(null);
  const timelineScrollRef = useRef<HTMLDivElement>(null);
  const isNearBottomRef = useRef<boolean>(true);
  const hydratedScrollKeyRef = useRef<string | null>(null);
  const restoringScrollRef = useRef<boolean>(false);
  const expectedProgrammaticScrollTopRef = useRef<number | null>(null);
  const restoringRafRef = useRef<number | null>(null);
  const scrollingToEndRef = useRef<boolean>(false);
  const scrollingToEndTimerRef = useRef<number | null>(null);
  const [showScrollToEnd, setShowScrollToEnd] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const lastFingerprintRef = useRef<string>("");
  const loadSeqRef = useRef<number>(0);
  const trackedTurnRef = useRef<ZeusTurnStatus | null>(null);
  const lastSubmittedRef = useRef<{ threadId: string; text: string } | null>(null);
  const historyCursorRef = useRef<number | null>(null);
  const draftBeforeHistoryRef = useRef<string>("");
  const navCursorRef = useRef<number | null>(null);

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
    const hasCurrentInput =
      liveDraft.length > 0 || pastedTextsRef.current.length > 0;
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

  useEffect(() => {
    return () => {
      if (unicodeNoticeTimerRef.current !== null) {
        window.clearTimeout(unicodeNoticeTimerRef.current);
      }
    };
  }, []);

  const showUnicodeNotice = useCallback((message: string) => {
    setUnicodeNotice(message);
    if (unicodeNoticeTimerRef.current !== null) {
      window.clearTimeout(unicodeNoticeTimerRef.current);
    }
    unicodeNoticeTimerRef.current = window.setTimeout(() => {
      setUnicodeNotice(null);
      unicodeNoticeTimerRef.current = null;
    }, 6000);
  }, []);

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
    [],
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
      if (projectRailSlug === incoming.slug) {
        setProjectRailRefresh((n) => n + 1);
      }
    },
    [projectRailSlug],
  );

  const handleProjectInteractionActiveChange = useCallback(
    (active: boolean) => {
      projectInteractionActiveRef.current = active;
      if (active) {
        clearHoverCloseTimer();
      } else if (!sidebarPinned && !sidebarPointerInsideRef.current) {
        scheduleCloseHoverPeek();
      }
    },
    [clearHoverCloseTimer, scheduleCloseHoverPeek, sidebarPinned],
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

        const activeDetail = activeId ? map[activeId] : fetched[fetched.length - 1];
        const checkId = activeDetail?.thread.thread_id ?? activeId;
        if (!activeDetail || !checkId) return;

        if (activeDetail.active_turn) {
          setTrackedTurn(activeDetail.active_turn);
          return;
        }
        const prevTurn = trackedTurnRef.current;
        const tailMsg = activeDetail.messages[activeDetail.messages.length - 1];
        const isSupersededByCompletedTurn = (turn: ZeusTurnStatus) =>
          Boolean(
            tailMsg &&
              tailMsg.role === "assistant" &&
              tailMsg.message_id !== turn.assistant_message_id &&
              tailMsg.created_at.localeCompare(turn.created_at) >= 0,
          );
        if (prevTurn && prevTurn.thread_id === checkId) {
          if (prevTurn.status === "failed" && !isSupersededByCompletedTurn(prevTurn)) {
            restoreDraftIfUnpersisted(checkId, activeDetail.messages);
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
                restoreDraftIfUnpersisted(checkId, activeDetail.messages);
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
    if (trackedTurnRef.current && targetThreadId && trackedTurnRef.current.thread_id !== targetThreadId) {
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

  const trustFlow = useZeusTrustFlow({
    enabled: activeMode === "zeus",
    chaptersById,
    visibleChapterIds,
    activeProjectSlug: projectRailSlug,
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
      return snapshot.queued_messages.filter(
        (item) => item.thread_id === targetThreadId,
      );
    }
    return activeDetail?.queued_messages ?? [];
  }, [activeDetail?.queued_messages, snapshot, sse, targetThreadId]);

  const isActiveTurnRunning = activeTurn?.status === "running";
  const isTurnRunning = isActiveTurnRunning || sending;
  const isThreadBusyForHandoff = isTurnRunning || queuedForThread.length > 0;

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

  useEffect(() => {
    historyCursorRef.current = null;
    draftBeforeHistoryRef.current = "";
  }, [targetThreadId]);

  const renderedChapters = useMemo(() => {
    const mapped = visibleChapterIds
      .map((id) => chaptersById[id])
      .filter((item): item is ZeusThreadDetailResponse => Boolean(item))
      .map((chapter) => ({
        chapter,
        items: buildTimeline(chapter),
      }));
    // Hide completely empty older chapters so they never render empty orphaned dividers.
    return mapped.filter(
      (entry, idx) => entry.items.length > 0 || idx === mapped.length - 1,
    );
  }, [chaptersById, visibleChapterIds]);

  const totalRenderedItems = useMemo(
    () => renderedChapters.reduce((sum, entry) => sum + entry.items.length, 0),
    [renderedChapters],
  );

  useEffect(() => {
    let active = true;
    void getZeusRuntimeConfig()
      .then((res) => {
        if (active && res.config) {
          setAutoPullDrawer(Boolean(res.config.auto_pull_project_drawer));
        }
      })
      .catch(() => {
        if (active) setAutoPullDrawer(true);
      });
    return () => {
      active = false;
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current);
      }
    };
  }, []);

  const openProjectRail = useCallback(
    (slug: string, meta?: ProjectRailMeta) => {
      commitProjectRailState(openProjectRailState(projectRailStateRef.current, slug, meta));
      setProjectRailEmptyOpen(false);
      setProjectRailRefresh((n) => n + 1);
    },
    [commitProjectRailState],
  );

  const highlightMessageInDom = useCallback(
    (messageId: string, durationMs = 2200): boolean => {
      const targetEl = document.querySelector(`[data-message-id="${CSS.escape(messageId)}"]`);
      if (!(targetEl instanceof HTMLElement)) return false;
      setHighlightedMessageId(messageId);
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current);
      }
      targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
      highlightTimerRef.current = window.setTimeout(() => {
        setHighlightedMessageId((cur) => (cur === messageId ? null : cur));
      }, durationMs);
      return true;
    },
    [],
  );

  const handleFocusRailMessage = useCallback(
    (messageId: string, msgThreadId?: string) => {
      if (highlightMessageInDom(messageId)) {
        pendingFocusMessageIdRef.current = null;
        return;
      }
      if (msgThreadId) {
        pendingFocusMessageIdRef.current = messageId;
        onNavigate({ kind: "zeus", threadId: msgThreadId });
      }
    },
    [highlightMessageInDom, onNavigate],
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

  const navigateTimelineMessages = useCallback(
    (direction: "prev" | "next"): boolean => {
      const total = allChronologicalMessages.length;
      if (total === 0) return false;
      let nextIdx: number;
      if (direction === "prev") {
        nextIdx = navCursorRef.current === null ? total - 1 : Math.max(0, navCursorRef.current - 1);
      } else {
        nextIdx =
          navCursorRef.current === null ? total - 1 : Math.min(total - 1, navCursorRef.current + 1);
      }
      navCursorRef.current = nextIdx;
      const target = allChronologicalMessages[nextIdx];
      if (!target) return false;
      return highlightMessageInDom(target.message_id, MESSAGE_NAV_HIGHLIGHT_MS);
    },
    [allChronologicalMessages, highlightMessageInDom],
  );

  useEffect(() => {
    navCursorRef.current = null;
  }, [targetThreadId, allChronologicalMessages.length]);

  useEffect(() => {
    if (activeMode !== "zeus") return;
    function onWindowKeyDown(e: KeyboardEvent) {
      if (e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
      if (!e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
      const active = document.activeElement;
      if (
        active instanceof HTMLElement &&
        (active.tagName === "INPUT" ||
          active.tagName === "TEXTAREA" ||
          active.tagName === "SELECT" ||
          active.isContentEditable)
      ) {
        return;
      }
      if (navigateTimelineMessages(e.key === "ArrowUp" ? "prev" : "next")) {
        e.preventDefault();
      }
    }
    window.addEventListener("keydown", onWindowKeyDown);
    return () => window.removeEventListener("keydown", onWindowKeyDown);
  }, [activeMode, navigateTimelineMessages]);

  // Complete deferred scroll/highlight once a cross-chapter focus navigation finishes loading
  useEffect(() => {
    const pendingId = pendingFocusMessageIdRef.current;
    if (!pendingId) return;
    if (highlightMessageInDom(pendingId) || Boolean(activeDetail)) {
      pendingFocusMessageIdRef.current = null;
    }
  }, [activeDetail, allChronologicalMessages, highlightMessageInDom]);

  const markProjectAutoPullSeen = useCallback(
    (slug: string | null) => {
      if (!slug) return;
      if (activeTurn?.turn_id) {
        seenAutoPullKeysRef.current.add(`turn:${activeTurn.turn_id}:${slug}`);
        activeAutoPullTurnRef.current = { turnId: activeTurn.turn_id, slug };
      }
      for (const msg of allChronologicalMessages.slice(-2)) {
        if (msg.project_slug === slug) {
          seenAutoPullKeysRef.current.add(`msg:${msg.message_id}:${slug}`);
        }
      }
    },
    [activeTurn?.turn_id, allChronologicalMessages],
  );

  const handleCollapseProjectRail = useCallback(() => {
    const current = projectRailStateRef.current;
    markProjectAutoPullSeen(current.activeSlug);
    commitProjectRailState(collapseProjectRailState(current));
  }, [commitProjectRailState, markProjectAutoPullSeen]);

  const handleDismissProjectRail = useCallback(() => {
    const current = projectRailStateRef.current;
    markProjectAutoPullSeen(current.activeSlug);
    commitProjectRailState(dismissProjectRailState(current));
  }, [commitProjectRailState, markProjectAutoPullSeen]);

  const handleToggleProjectRailExpanded = useCallback(() => {
    const current = projectRailStateRef.current;
    if (current.expanded) {
      markProjectAutoPullSeen(current.activeSlug);
      commitProjectRailState(collapseProjectRailState(current));
      return;
    }
    if (!current.activeSlug) return;
    commitProjectRailState({
      ...current,
      lastSlug: current.activeSlug,
      expanded: true,
    });
    setProjectRailRefresh((n) => n + 1);
  }, [commitProjectRailState, markProjectAutoPullSeen]);

  const recallProjectSlug = useMemo(
    () =>
      resolveRecallProjectSlug({
        currentRailSlug: projectRailState.activeSlug,
        lastRailSlug: projectRailState.lastSlug,
        activeTurnProjectSlug: activeTurn?.resolved_project_slug,
        messages: allChronologicalMessages,
        projects,
      }),
    [
      projectRailState.activeSlug,
      projectRailState.lastSlug,
      activeTurn?.resolved_project_slug,
      allChronologicalMessages,
      projects,
    ],
  );

  const recallProjectTitle = useMemo(() => {
    if (!recallProjectSlug) return null;
    return projects.find((p) => p.slug === recallProjectSlug)?.name ?? recallProjectSlug;
  }, [projects, recallProjectSlug]);

  const isProjectRailOpen =
    activeMode === "zeus" && projectRailSlug !== null && projectRailExpanded;

  useEffect(() => {
    if (recallProjectSlug !== null || activeMode !== "zeus") {
      setProjectRailEmptyOpen(false);
    }
  }, [recallProjectSlug, activeMode]);

  const handleToggleProjectRailFromTopbar = useCallback(() => {
    setMoreMenuOpen(false);
    setShortcutsOpen(false);
    const result = toggleProjectRailFromTopbar(projectRailStateRef.current, {
      activeTurnProjectSlug: activeTurn?.resolved_project_slug,
      messages: allChronologicalMessages,
      projects,
    });
    if (result.outcome === "no_project") {
      setProjectRailEmptyOpen((prev) => !prev);
      return;
    }
    setProjectRailEmptyOpen(false);
    if (result.outcome === "collapsed") {
      markProjectAutoPullSeen(result.targetSlug);
      commitProjectRailState(result.state);
      return;
    }
    commitProjectRailState(result.state);
    setProjectRailRefresh((n) => n + 1);
  }, [
    activeTurn?.resolved_project_slug,
    allChronologicalMessages,
    commitProjectRailState,
    markProjectAutoPullSeen,
    projects,
  ]);

  const isProjectContextBuried = useCallback(
    (slug: string, currentTurnMsgIds: Set<string> = new Set()): boolean => {
      const priorMessages = allChronologicalMessages.filter(
        (m) => !currentTurnMsgIds.has(m.message_id),
      );
      let lastSameIdx = -1;
      for (let i = priorMessages.length - 1; i >= 0; i -= 1) {
        if (priorMessages[i].project_slug === slug) {
          lastSameIdx = i;
          break;
        }
      }
      if (lastSameIdx === -1) {
        const proj = projects.find((p) => p.slug === slug);
        // Earlier Q&A exists in storage outside the currently loaded chapters
        return Boolean(proj && (proj.message_count ?? 0) >= 2);
      }
      const lastSame = priorMessages[lastSameIdx];
      // Buried if another project's or global message intervened after lastSame
      for (let i = lastSameIdx + 1; i < priorMessages.length; i += 1) {
        if (priorMessages[i].project_slug !== slug) {
          return true;
        }
      }
      // Or if lastSame belongs to an earlier generation than the active chapter
      const activeGen = activeDetail?.thread.generation ?? 0;
      if ((lastSame.generation ?? 0) < activeGen) {
        return true;
      }
      return false;
    },
    [allChronologicalMessages, projects, activeDetail?.thread.generation],
  );

  // Auto-pull right Project Q&A Drawer mid-turn as soon as Step-0 Router or Step-1 Tool binds project
  useEffect(() => {
    if (activeMode !== "zeus" || autoPullDrawer !== true) return;
    const resolvedSlug = activeTurn?.resolved_project_slug;
    if (!resolvedSlug || !activeTurn?.turn_id) return;
    const key = `turn:${activeTurn.turn_id}:${resolvedSlug}`;
    if (seenAutoPullKeysRef.current.has(key)) return;
    if (isProjectContextBuried(resolvedSlug)) {
      seenAutoPullKeysRef.current.add(key);
      activeAutoPullTurnRef.current = { turnId: activeTurn.turn_id, slug: resolvedSlug };
      openProjectRail(resolvedSlug, {
        source: activeTurn.routing_source,
        reason: activeTurn.routing_reason,
        autoPulled: true,
      });
    }
  }, [
    activeMode,
    autoPullDrawer,
    activeTurn?.turn_id,
    activeTurn?.resolved_project_slug,
    activeTurn?.routing_source,
    activeTurn?.routing_reason,
    isProjectContextBuried,
    openProjectRail,
  ]);

  // Also auto-pull right Project Q&A Drawer when a completed/loaded latest turn reveals buried context
  useEffect(() => {
    if (activeMode !== "zeus" || autoPullDrawer !== true) return;
    if (allChronologicalMessages.length === 0) return;
    const latest = allChronologicalMessages[allChronologicalMessages.length - 1];
    const slug = latest.project_slug;
    if (!slug) return;
    const key = `msg:${latest.message_id}:${slug}`;
    if (seenAutoPullKeysRef.current.has(key)) return;

    const currentTurnIds = new Set<string>([latest.message_id]);
    const relatedKeys = [key];
    if (
      latest.role === "assistant" &&
      allChronologicalMessages.length >= 2 &&
      allChronologicalMessages[allChronologicalMessages.length - 2].role === "user" &&
      allChronologicalMessages[allChronologicalMessages.length - 2].project_slug === slug
    ) {
      const pairUser = allChronologicalMessages[allChronologicalMessages.length - 2];
      currentTurnIds.add(pairUser.message_id);
      relatedKeys.push(`msg:${pairUser.message_id}:${slug}`);
    }
    // If this turn was already auto-pulled (or dismissed) mid-turn by Hook 1, don't reopen or wipe reason.
    if (
      activeAutoPullTurnRef.current?.slug === slug &&
      (activeTurn?.status === "running" ||
        relatedKeys.some((k) => seenAutoPullKeysRef.current.has(k)))
    ) {
      for (const k of relatedKeys) seenAutoPullKeysRef.current.add(k);
      if (activeTurn?.status !== "running") {
        activeAutoPullTurnRef.current = null;
      }
      return;
    }

    if (isProjectContextBuried(slug, currentTurnIds)) {
      for (const k of relatedKeys) seenAutoPullKeysRef.current.add(k);
      openProjectRail(slug, {
        source: "message_attribution",
        reason: null,
        autoPulled: true,
      });
    }
  }, [
    activeMode,
    autoPullDrawer,
    allChronologicalMessages,
    activeTurn?.status,
    isProjectContextBuried,
    openProjectRail,
  ]);

  // Keep open ProjectContextRail synced whenever new messages arrive in the main stream
  useEffect(() => {
    if (projectRailSlug && allChronologicalMessages.length > 0) {
      setProjectRailRefresh((n) => n + 1);
    }
  }, [projectRailSlug, allChronologicalMessages.length]);

  const hasTargetChapterLoaded = Boolean(activeDetail);
  const hasTimelineContent = totalRenderedItems > 0 || isTurnRunning;

  const cancelScrollingToEnd = useCallback(() => {
    scrollingToEndRef.current = false;
    if (scrollingToEndTimerRef.current !== null) {
      window.clearTimeout(scrollingToEndTimerRef.current);
      scrollingToEndTimerRef.current = null;
    }
  }, []);

  const clearRestoringGuard = useCallback(() => {
    restoringScrollRef.current = false;
    expectedProgrammaticScrollTopRef.current = null;
    if (restoringRafRef.current !== null) {
      window.cancelAnimationFrame(restoringRafRef.current);
      restoringRafRef.current = null;
    }
  }, []);

  const applyProgrammaticScrollTop = useCallback(
    (node: HTMLDivElement, targetTop: number) => {
      if (restoringRafRef.current !== null) {
        window.cancelAnimationFrame(restoringRafRef.current);
        restoringRafRef.current = null;
      }
      restoringScrollRef.current = true;
      node.scrollTop = targetTop;
      expectedProgrammaticScrollTopRef.current = node.scrollTop;
      restoringRafRef.current = window.requestAnimationFrame(() => {
        restoringScrollRef.current = false;
        expectedProgrammaticScrollTopRef.current = null;
        restoringRafRef.current = null;
      });
    },
    [],
  );

  useEffect(() => {
    return () => {
      cancelScrollingToEnd();
      clearRestoringGuard();
    };
  }, [cancelScrollingToEnd, clearRestoringGuard]);

  const handleTimelineScroll = useCallback(() => {
    const el = timelineScrollRef.current;
    if (!el) return;
    if (
      activeMode !== "zeus" ||
      !targetThreadId ||
      !hasTargetChapterLoaded ||
      hydratedScrollKeyRef.current !== targetThreadId
    ) {
      return;
    }
    if (el.clientHeight <= 0 || el.scrollHeight <= 0) return;

    if (restoringScrollRef.current) {
      const expected = expectedProgrammaticScrollTopRef.current;
      clearRestoringGuard();
      if (expected !== null && Math.abs(el.scrollTop - expected) <= 1) {
        return;
      }
    }

    const scrollState = computeTimelineScrollState(el);
    if (scrollingToEndRef.current) {
      if (scrollState.nearBottom) {
        cancelScrollingToEnd();
        isNearBottomRef.current = true;
        setShowScrollToEnd(false);
        writeZeusScrollPosition(targetThreadId, {
          scrollTop: scrollState.scrollTop,
          nearBottom: true,
        });
      }
      return;
    }

    isNearBottomRef.current = scrollState.nearBottom;
    setShowScrollToEnd(scrollState.showScrollToEnd);
    writeZeusScrollPosition(targetThreadId, {
      scrollTop: scrollState.scrollTop,
      nearBottom: scrollState.nearBottom,
    });
  }, [
    activeMode,
    cancelScrollingToEnd,
    clearRestoringGuard,
    hasTargetChapterLoaded,
    targetThreadId,
  ]);

  const scrollToTimelineEnd = useCallback(
    (behavior: ScrollBehavior = "smooth") => {
      isNearBottomRef.current = true;
      setShowScrollToEnd(false);
      const el = timelineScrollRef.current;
      if (el) {
        if (targetThreadId) {
          writeZeusScrollPosition(targetThreadId, {
            scrollTop: Math.max(0, el.scrollHeight - el.clientHeight),
            nearBottom: true,
          });
        }
        if (behavior === "smooth") {
          cancelScrollingToEnd();
          scrollingToEndRef.current = true;
          scrollingToEndTimerRef.current = window.setTimeout(() => {
            cancelScrollingToEnd();
          }, 1200);
          el.scrollTo({ top: el.scrollHeight, behavior });
        } else {
          cancelScrollingToEnd();
          applyProgrammaticScrollTop(el, el.scrollHeight);
        }
      } else {
        endRef.current?.scrollIntoView({ behavior, block: "end" });
      }
    },
    [applyProgrammaticScrollTop, cancelScrollingToEnd, targetThreadId],
  );

  // Restore saved per-chapter scroll position instantaneously before paint (no smooth replay)
  // when entering Zeus mode or switching chapters, and auto-follow new items/turns only while near bottom.
  useLayoutEffect(() => {
    if (activeMode !== "zeus") {
      cancelScrollingToEnd();
      clearRestoringGuard();
      hydratedScrollKeyRef.current = null;
      return;
    }
    if (!targetThreadId || !hasTargetChapterLoaded || !hasTimelineContent) {
      if (hydratedScrollKeyRef.current !== targetThreadId) {
        cancelScrollingToEnd();
        clearRestoringGuard();
        hydratedScrollKeyRef.current = null;
      }
      return;
    }
    const el = timelineScrollRef.current;
    if (!el) {
      cancelScrollingToEnd();
      clearRestoringGuard();
      hydratedScrollKeyRef.current = null;
      return;
    }

    const needsRestore = hydratedScrollKeyRef.current !== targetThreadId;
    if (needsRestore) {
      cancelScrollingToEnd();
      if (pendingFocusMessageIdRef.current) {
        if (el.clientHeight > 0 && el.scrollHeight > 0) {
          const focusState = computeTimelineScrollState(el);
          isNearBottomRef.current = focusState.nearBottom;
          setShowScrollToEnd(focusState.showScrollToEnd);
        }
        hydratedScrollKeyRef.current = targetThreadId;
        return;
      }
      const saved = readZeusScrollPosition(targetThreadId);
      const applyInstantRestore = (): boolean => {
        const node = timelineScrollRef.current;
        if (!node || node.clientHeight <= 0 || node.scrollHeight <= 0) return false;
        const target = resolveRestoreScrollTarget(saved, node);
        applyProgrammaticScrollTop(
          node,
          target.nearBottom ? node.scrollHeight : target.targetScrollTop,
        );
        const actual = computeTimelineScrollState(node);
        const nearBottom = target.nearBottom ? true : actual.nearBottom;
        const showButton = target.nearBottom ? false : actual.showScrollToEnd;
        isNearBottomRef.current = nearBottom;
        setShowScrollToEnd(showButton);
        hydratedScrollKeyRef.current = targetThreadId;
        return true;
      };

      if (!applyInstantRestore()) {
        const rafId = window.requestAnimationFrame(() => {
          applyInstantRestore();
        });
        return () => window.cancelAnimationFrame(rafId);
      }
      return;
    }

    if (isNearBottomRef.current) {
      cancelScrollingToEnd();
      applyProgrammaticScrollTop(el, el.scrollHeight);
      setShowScrollToEnd(false);
      if (el.clientHeight > 0 && el.scrollHeight > 0) {
        writeZeusScrollPosition(targetThreadId, {
          scrollTop: el.scrollTop,
          nearBottom: true,
        });
      }
    }
  }, [
    activeMode,
    activeTurn?.status,
    activeTurn?.steer_count,
    activeTurn?.turn_id,
    applyProgrammaticScrollTop,
    cancelScrollingToEnd,
    clearRestoringGuard,
    hasTargetChapterLoaded,
    hasTimelineContent,
    isTurnRunning,
    queuedForThread.length,
    sendError,
    targetThreadId,
    totalRenderedItems,
  ]);

  const slashQuery = !isComposing ? matchSlashCommandQuery(draft) : null;
  const slashSuggestions = useMemo(() => {
    if (slashQuery === null) return [];
    if (slashDismissedQuery === slashQuery) return [];
    return filterSlashCommands(slashQuery);
  }, [slashQuery, slashDismissedQuery]);

  const safeSlashIndex =
    slashSuggestions.length > 0
      ? Math.min(slashActiveIndex, slashSuggestions.length - 1)
      : 0;

  useEffect(() => {
    setSlashActiveIndex(0);
  }, [slashQuery]);

  function applySlashCommand(
    entry: SlashCommandEntry,
    mode: "execute" | "complete" = "execute",
  ) {
    if (
      mode === "execute" &&
      entry.kind === "command" &&
      !entry.argsHintKey &&
      readyComposerAttachments.length === 0 &&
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

  const clearComposerAttachments = useCallback(() => {
    setComposerAttachments((prev) => {
      for (const item of prev) {
        URL.revokeObjectURL(item.previewUrl);
      }
      return [];
    });
    setAttachmentNotice(null);
  }, []);

  const prevTargetThreadIdRef = useRef<string | null>(targetThreadId);
  useEffect(() => {
    const prev = prevTargetThreadIdRef.current;
    prevTargetThreadIdRef.current = targetThreadId;
    if (prev !== null && prev !== targetThreadId) {
      clearComposerAttachments();
    }
  }, [targetThreadId, clearComposerAttachments]);

  useEffect(() => {
    composerAttachmentsRef.current = composerAttachments;
  }, [composerAttachments]);

  useEffect(() => {
    return () => {
      for (const item of composerAttachmentsRef.current) {
        URL.revokeObjectURL(item.previewUrl);
      }
    };
  }, []);

  useEffect(() => {
    if (!lightboxAttachment && !previewPastedText) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setLightboxAttachment(null);
        setPreviewPastedText(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lightboxAttachment, previewPastedText]);

  const startAttachmentUpload = useCallback(
    (localId: string, file: File) => {
      void uploadZeusAttachment(file)
        .then((res) => {
          setComposerAttachments((prev) =>
            prev.map((item) =>
              item.localId === localId
                ? {
                    ...item,
                    status: "ready",
                    attachment: res.attachment,
                    name: res.attachment.name,
                    error: undefined,
                  }
                : item,
            ),
          );
        })
        .catch((err) => {
          const message = err instanceof Error ? err.message : t("上传图片失败");
          setComposerAttachments((prev) =>
            prev.map((item) =>
              item.localId === localId
                ? {
                    ...item,
                    status: "error",
                    error: message,
                  }
                : item,
            ),
          );
        });
    },
    [t],
  );

  const enqueueImageFiles = useCallback(
    (incoming: File[]) => {
      if (incoming.length === 0) return;
      const notices: string[] = [];
      const currentCount = composerAttachmentsRef.current.length;
      let remainingSlots = Math.max(0, MAX_COMPOSER_ATTACHMENTS - currentCount);
      const accepted: ComposerAttachmentItem[] = [];

      for (const file of incoming) {
        if (!isSupportedImageFile(file)) {
          notices.push(t("仅支持 PNG、JPEG、GIF、WebP 图片（不支持 SVG）"));
          continue;
        }
        if (file.size > MAX_COMPOSER_ATTACHMENT_BYTES) {
          notices.push(t("单张图片不能超过 10 MiB"));
          continue;
        }
        if (remainingSlots <= 0) {
          notices.push(t("单条消息最多附带 6 张图片"));
          break;
        }
        remainingSlots -= 1;
        const localId = makeLocalAttachmentId();
        const fallbackExt =
          file.type === "image/jpeg"
            ? "jpg"
            : file.type === "image/gif"
              ? "gif"
              : file.type === "image/webp"
                ? "webp"
                : "png";
        const displayName = file.name?.trim() || `pasted-image.${fallbackExt}`;
        accepted.push({
          localId,
          file,
          name: displayName,
          previewUrl: URL.createObjectURL(file),
          status: "uploading",
        });
      }

      if (notices.length > 0) {
        setAttachmentNotice(Array.from(new Set(notices)).join("；"));
      } else {
        setAttachmentNotice(null);
      }
      if (accepted.length === 0) return;

      setComposerAttachments((prev) => [...prev, ...accepted]);
      for (const item of accepted) {
        startAttachmentUpload(item.localId, item.file);
      }
    },
    [startAttachmentUpload, t],
  );

  const removeComposerAttachment = useCallback((localId: string) => {
    setComposerAttachments((prev) => {
      const target = prev.find((item) => item.localId === localId);
      if (target) {
        URL.revokeObjectURL(target.previewUrl);
      }
      return prev.filter((item) => item.localId !== localId);
    });
  }, []);

  const retryComposerAttachment = useCallback(
    (localId: string) => {
      const target = composerAttachmentsRef.current.find((item) => item.localId === localId);
      if (!target) return;
      setComposerAttachments((prev) =>
        prev.map((item) =>
          item.localId === localId ? { ...item, status: "uploading", error: undefined } : item,
        ),
      );
      startAttachmentUpload(localId, target.file);
    },
    [startAttachmentUpload],
  );

  const removePastedText = useCallback((pasteId: string) => {
    setPastedTexts((prev) => prev.filter((item) => item.id !== pasteId));
    setPreviewPastedText((prev) => (prev?.id === pasteId ? null : prev));
  }, []);

  const handleComposerPaste = useCallback(
    (e: ClipboardEvent<HTMLElement>) => {
      const { files, hadUnsupportedImage, readFailed } = extractClipboardImageFiles(
        e.clipboardData,
      );
      if (readFailed) {
        setAttachmentNotice(t("无法读取剪贴板中的图片，请重试或点击图片按钮选择文件"));
      } else if (hadUnsupportedImage && files.length === 0) {
        setAttachmentNotice(t("仅支持 PNG、JPEG、GIF、WebP 图片（不支持 SVG）"));
      }
      if (files.length > 0) {
        enqueueImageFiles(files);
      }

      const plainText = e.clipboardData?.getData("text/plain") ?? "";
      if (!plainText) {
        if (files.length > 0) {
          e.preventDefault();
        }
        return;
      }

      const { cleaned, removedCount } = stripInvisibleUnicode(plainText);
      if (removedCount > 0) {
        showUnicodeNotice(t("已移除 {count} 个不可见字符", { count: removedCount }));
      }

      if (cleaned.length >= LARGE_PASTE_CHAR_THRESHOLD) {
        e.preventDefault();
        if (pastedTextsRef.current.length >= MAX_PASTE_TEXT_ITEMS) {
          setAttachmentNotice(t("最多附加 8 份大段粘贴文本"));
          return;
        }
        const created = createPastedTextItem(cleaned, pastedTextsRef.current);
        setPastedTexts((prev) => [...prev, created]);
        return;
      }

      if (removedCount > 0) {
        e.preventDefault();
        const el = composerRef.current;
        const current = draftRef.current;
        const start = el ? el.selectionStart : current.length;
        const end = el ? el.selectionEnd : current.length;
        const nextDraft = `${current.slice(0, start)}${cleaned}${current.slice(end)}`;
        historyCursorRef.current = null;
        setSlashDismissedQuery(null);
        setDraft(nextDraft);
        const nextCursor = start + cleaned.length;
        window.requestAnimationFrame(() => {
          const targetEl = composerRef.current;
          if (!targetEl) return;
          targetEl.focus();
          targetEl.setSelectionRange(nextCursor, nextCursor);
        });
      }
    },
    [enqueueImageFiles, showUnicodeNotice, t],
  );

  const handleComposerDragEnter = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!Array.from(e.dataTransfer.types).includes("Files")) return;
    e.preventDefault();
    dragDepthRef.current += 1;
    setIsDraggingImages(true);
  }, []);

  const handleComposerDragOver = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!Array.from(e.dataTransfer.types).includes("Files")) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  }, []);

  const handleComposerDragLeave = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!Array.from(e.dataTransfer.types).includes("Files")) return;
    e.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) {
      setIsDraggingImages(false);
    }
  }, []);

  const handleComposerDrop = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      if (!Array.from(e.dataTransfer.types).includes("Files")) return;
      e.preventDefault();
      dragDepthRef.current = 0;
      setIsDraggingImages(false);
      const droppedFiles = Array.from(e.dataTransfer.files ?? []);
      if (droppedFiles.length > 0) {
        enqueueImageFiles(droppedFiles);
      }
    },
    [enqueueImageFiles],
  );

  const readyComposerAttachments = useMemo(
    () =>
      composerAttachments
        .filter((item) => item.status === "ready" && item.attachment)
        .map((item) => item.attachment!),
    [composerAttachments],
  );
  const hasUploadingAttachments = useMemo(
    () => composerAttachments.some((item) => item.status === "uploading"),
    [composerAttachments],
  );
  const hasFailedAttachments = useMemo(
    () => composerAttachments.some((item) => item.status === "error"),
    [composerAttachments],
  );
  const canSubmitComposer =
    !sending &&
    !hasUploadingAttachments &&
    !hasFailedAttachments &&
    (Boolean(draft.trim()) || readyComposerAttachments.length > 0 || pastedTexts.length > 0);

  async function submitMessage(
    rawText: string,
    intent?: "send" | "steer" | "queue",
  ) {
    const trimmedRaw = rawText.trim();
    if (sending) return;
    if (hasUploadingAttachments || hasFailedAttachments) {
      setAttachmentNotice(t("请等待图片上传完成或移除失败图片后再发送"));
      return;
    }
    const attachmentRefs: ZeusAttachmentRef[] = readyComposerAttachments.map((att) => ({
      attachment_id: att.attachment_id,
      name: att.name,
    }));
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
    const text = composeMessageWithPastedTexts(expandedRaw, currentPastedTexts);
    if (!text && attachmentRefs.length === 0) return;

    historyCursorRef.current = null;
    draftBeforeHistoryRef.current = "";
    cancelScrollingToEnd();
    isNearBottomRef.current = true;
    setShowScrollToEnd(false);
    if (targetThreadId) {
      const el = timelineScrollRef.current;
      if (el) {
        applyProgrammaticScrollTop(el, el.scrollHeight);
      }
      writeZeusScrollPosition(targetThreadId, {
        scrollTop: el ? el.scrollTop : 0,
        nearBottom: true,
      });
    }

    const effectiveIntent =
      intent ?? (isActiveTurnRunning ? "steer" : "send");

    setSending(true);
    setSendError(null);
    setAttachmentNotice(null);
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
      const attachmentPayload =
        attachmentRefs.length > 0 ? { attachments: attachmentRefs } : {};

      if (effectiveIntent === "steer" || effectiveIntent === "queue" || isActiveTurnRunning) {
        const mode = effectiveIntent === "queue" ? "queue" : "steer";
        const steered = await steerZeusThread(sendTargetId, {
          message: text,
          mode,
          ...attachmentPayload,
          ...modelPayload,
        });
        if (clearAllDraftState(sendTargetId)) {
          clearComposerAttachments();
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
          clearComposerAttachments();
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
            clearComposerAttachments();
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
  }, []);

  function handleEscalationResolved(resolved?: EscalationView) {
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
  }

  function handleDiscussEscalationInChat(escalation: EscalationView) {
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
    setDraft((prev) =>
      mergeEscalationDiscussionDraft(prev, escalation.escalation_id, prefill),
    );
    window.setTimeout(() => {
      const el = composerRef.current;
      if (!el) return;
      el.focus();
      const endPos = el.value.length;
      el.setSelectionRange(endPos, endPos);
    }, 0);
  }

  function handleOpenNyxRef(ref: string) {
    onOpenNyx({ docRef: ref });
  }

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
      if (esc.scope === "user_inbox" && esc.status === "awaiting_user" && !byId.has(esc.escalation_id)) {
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

  // Keep timeline anchored to bottom when Composer Dock toggles/expands while already near bottom.
  useLayoutEffect(() => {
    if (
      activeMode !== "zeus" ||
      !targetThreadId ||
      !hasTargetChapterLoaded ||
      !hasTimelineContent ||
      !isNearBottomRef.current
    ) {
      return;
    }
    const el = timelineScrollRef.current;
    if (!el || el.clientHeight <= 0 || el.scrollHeight <= 0) return;
    cancelScrollingToEnd();
    applyProgrammaticScrollTop(el, el.scrollHeight);
    setShowScrollToEnd(false);
    writeZeusScrollPosition(targetThreadId, {
      scrollTop: el.scrollTop,
      nearBottom: true,
    });
  }, [
    activeMode,
    applyProgrammaticScrollTop,
    cancelScrollingToEnd,
    dockExpanded,
    hasTargetChapterLoaded,
    hasTimelineContent,
    hasVisibleDock,
    targetThreadId,
  ]);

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
    activeMode === "zeus" &&
    Boolean(activeDetail) &&
    (activeDetail?.messages.length ?? 0) > 0;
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

  useEffect(() => {
    const onGlobalKeyDown = (event: KeyboardEvent) => {
      if (isCommandPaletteTrigger(event)) {
        event.preventDefault();
        setMoreMenuOpen(false);
        setShortcutsOpen(false);
        setCommandPaletteOpen((prev) => !prev);
        return;
      }
      if (!commandPaletteOpen && isShortcutsHelpTrigger(event, event.target as HTMLElement | null)) {
        event.preventDefault();
        setMoreMenuOpen(false);
        setShortcutsOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onGlobalKeyDown, true);
    return () => window.removeEventListener("keydown", onGlobalKeyDown, true);
  }, [commandPaletteOpen]);

  const handleClearComposer = useCallback(() => {
    setDraft("");
    setPastedTexts([]);
    clearComposerAttachments();
    clearComposerDraft(draftStorageKey);
    historyCursorRef.current = null;
    setSlashDismissedQuery(null);
    setSlashActiveIndex(0);
    if (activeMode !== "zeus") {
      onNavigate({ kind: "zeus" });
    }
    window.setTimeout(() => composerRef.current?.focus(), 0);
  }, [activeMode, clearComposerAttachments, draftStorageKey, onNavigate]);

  const modKeyLabel = isMac ? "⌘" : "Ctrl";
  const paletteHandlersRef = useRef({
    applySlashCommand,
    handleHandoffChapter,
    handleSelectChapter,
  });
  paletteHandlersRef.current = {
    applySlashCommand,
    handleHandoffChapter,
    handleSelectChapter,
  };

  const commandPaletteCommands = useMemo<CommandPaletteAction[]>(() => {
    const items: CommandPaletteAction[] = [
      {
        id: "nav-zeus",
        category: "navigation",
        title: t("Zeus · 主控对话"),
        subtitle: t("返回连续主控对话工作面"),
        keywords: ["zeus", "home", "chat", "主控", "对话", "首页"],
        active: activeMode === "zeus",
        icon: <MessageSquare className="size-3.5" />,
        onSelect: () => {
          onNavigate({ kind: "zeus" });
          window.setTimeout(() => composerRef.current?.focus(), 0);
        },
      },
      {
        id: "nav-nyx",
        category: "navigation",
        title: t("记忆与上下文 (Nyx Context)"),
        subtitle: t("查看与编辑跨项目记忆便签、用户偏好与经验规则"),
        keywords: ["nyx", "context", "memory", "notes", "记忆", "上下文", "便签"],
        active: activeMode === "context",
        icon: <StickyNote className="size-3.5" />,
        onSelect: () => onOpenNyx(),
      },
      {
        id: "nav-runs",
        category: "navigation",
        title: t("全部运行 (Runs)"),
        subtitle: t("查看并追踪全部工作流与代理运行记录"),
        keywords: ["runs", "ariadne", "tasks", "pipeline", "运行", "任务", "全部运行"],
        icon: <Layers className="size-3.5" />,
        onSelect: () => onNavigate({ kind: "runs" }),
      },
      {
        id: "nav-settings",
        category: "navigation",
        title: t("工作台设置 (Settings)"),
        subtitle: t("配置默认模型、发送快捷键与外观主题"),
        keywords: ["settings", "preferences", "model", "config", "设置", "偏好", "模型"],
        active: activeMode === "settings",
        icon: <Settings className="size-3.5" />,
        onSelect: () => onNavigate({ kind: "settings" }),
      },
      {
        id: "action-toggle-theme",
        category: "actions",
        title: theme === "dark" ? t("切换到浅色主题") : t("切换到深色主题"),
        subtitle:
          theme === "dark"
            ? t("当前为曜石深色，切换为暖石浅色外观")
            : t("当前为暖石浅色，切换为曜石深色外观"),
        keywords: ["theme", "dark", "light", "appearance", "主题", "深色", "浅色", "亮色", "暗色"],
        icon: theme === "dark" ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />,
        onSelect: () => onToggleTheme(),
      },
      {
        id: "action-toggle-locale",
        category: "actions",
        title: locale === "zh" ? t("切换为英文界面") : t("切换为简体中文"),
        subtitle: locale === "zh" ? "Switch UI language to English" : "切换工作台界面语言为简体中文",
        keywords: ["language", "locale", "english", "chinese", "en", "zh", "语言", "中英文", "英文", "中文"],
        badge: locale === "zh" ? "ZH → EN" : "EN → ZH",
        icon: <Languages className="size-3.5" />,
        onSelect: () => toggleLocale(),
      },
      {
        id: "action-new-conversation",
        category: "actions",
        title: canHandoff ? t("新建对话（阶段交接）") : t("新建对话"),
        subtitle: canHandoff
          ? t("保存当前阶段交接摘要并开启全新对话章节")
          : t("回到 Zeus 主控对话并聚焦输入框"),
        keywords: ["new", "handoff", "conversation", "chapter", "新建", "对话", "交接", "新章节"],
        disabled: canHandoff && (handingOff || isThreadBusyForHandoff),
        icon: <Sparkles className="size-3.5" />,
        onSelect: () => {
          if (canHandoff && !handingOff && !isThreadBusyForHandoff) {
            void paletteHandlersRef.current.handleHandoffChapter();
          } else {
            onNavigate({ kind: "zeus" });
            window.setTimeout(() => composerRef.current?.focus(), 0);
          }
        },
      },
      {
        id: "action-clear-composer",
        category: "actions",
        title: t("清空当前输入"),
        subtitle: t("清除草稿文本、折叠粘贴胶囊与待发图片附件"),
        keywords: ["clear", "reset", "draft", "composer", "清空", "输入", "草稿"],
        disabled:
          draft.length === 0 &&
          pastedTexts.length === 0 &&
          composerAttachments.length === 0,
        icon: <Eraser className="size-3.5" />,
        onSelect: handleClearComposer,
      },
      {
        id: "action-shortcuts",
        category: "actions",
        title: t("打开快捷键速查表"),
        subtitle: t("查看当前全部已生效的键盘快捷键与发送键设置"),
        keywords: ["shortcuts", "keyboard", "keys", "help", "hotkeys", "快捷键", "帮助", "速查"],
        shortcut: ["?"],
        icon: <Keyboard className="size-3.5" />,
        onSelect: () => setShortcutsOpen(true),
      },
    ];

    for (const proj of projects) {
      items.push({
        id: `project-${proj.slug}`,
        category: "projects",
        title: proj.name,
        subtitle: proj.is_archived
          ? t("已归档 · 打开项目运行记录 (@{slug})", { slug: proj.slug })
          : t("切换至项目上下文抽屉 (@{slug})", { slug: proj.slug }),
        keywords: [proj.slug, proj.name, "project", "项目", proj.is_archived ? "archived" : "active"],
        badge: proj.is_archived ? t("已归档") : `@${proj.slug}`,
        active: !proj.is_archived && projectRailSlug === proj.slug && activeMode === "zeus",
        icon: <FolderGit2 className="size-3.5" />,
        onSelect: () => {
          if (proj.is_archived) {
            onNavigate({ kind: "runs", projectSlug: proj.slug });
          } else {
            if (activeMode !== "zeus") onNavigate({ kind: "zeus" });
            openProjectRail(proj.slug, { autoPulled: false });
          }
        },
      });
    }

    for (const th of threads) {
      const isSelected =
        activeMode === "zeus" &&
        (isFocusedHistorical ? th.thread_id === threadId : th.thread_id === headThreadId);
      items.push({
        id: `chapter-${th.thread_id}`,
        category: "chapters",
        title: th.title,
        subtitle: formatChapterDate(th.updated_at),
        keywords: [th.title, th.thread_id, "chapter", "thread", "history", "章节", "历史"],
        active: isSelected,
        icon: <History className="size-3.5" />,
        onSelect: () => paletteHandlersRef.current.handleSelectChapter(th),
      });
    }

    for (const entry of SLASH_COMMANDS) {
      items.push({
        id: `slash-${entry.id}`,
        category: "slash",
        title: entry.argsHintKey
          ? `${entry.command} ${t(entry.argsHintKey)}`
          : entry.command,
        subtitle: t(entry.descriptionKey),
        keywords: [entry.command, entry.id, "slash", "command", "斜杠", "命令"],
        badge: entry.kind === "template" ? t("快捷模板") : t("命令"),
        icon: <Terminal className="size-3.5" />,
        onSelect: () => {
          if (entry.id === "context") {
            onOpenNyx();
            return;
          }
          if (entry.id === "runs") {
            onNavigate({ kind: "runs" });
            return;
          }
          if (entry.id === "settings") {
            onNavigate({ kind: "settings" });
            return;
          }
          if (activeMode !== "zeus") {
            onNavigate({ kind: "zeus" });
          }
          paletteHandlersRef.current.applySlashCommand(entry, "complete");
        },
      });
    }

    return items;
  }, [
    activeMode,
    canHandoff,
    composerAttachments.length,
    draft.length,
    handleClearComposer,
    handingOff,
    headThreadId,
    isFocusedHistorical,
    isThreadBusyForHandoff,
    locale,
    onNavigate,
    onOpenNyx,
    onToggleTheme,
    openProjectRail,
    pastedTexts.length,
    projectRailSlug,
    projects,
    t,
    theme,
    threadId,
    threads,
    toggleLocale,
  ]);

  const shortcutKbdLabel =
    sendShortcut === "enter" ? "↵" : isMac ? "⌘↵" : "Ctrl↵";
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

  const composerBox = (
    <div className="relative w-full min-w-0 max-w-[var(--chat-content-max-width)]">
      {slashSuggestions.length > 0 && (
        <div
          id="zeus-slash-menu"
          role="listbox"
          aria-label={t("斜杠命令")}
          className="absolute bottom-full left-3 z-30 mb-2 flex w-96 max-w-[calc(100%-1.5rem)] flex-col gap-0.5 rounded-xl border border-border bg-popover p-1 shadow-popover"
        >
          {slashSuggestions.map((entry, idx) => {
            const isSelected = idx === safeSlashIndex;
            return (
              <button
                key={entry.id}
                type="button"
                role="option"
                aria-selected={isSelected}
                data-slash-command={entry.command}
                onMouseEnter={() => setSlashActiveIndex(idx)}
                onMouseDown={(e) => {
                  e.preventDefault();
                  applySlashCommand(entry, "execute");
                }}
                className={cn(
                  "flex cursor-pointer items-center justify-between gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                  isSelected
                    ? "bg-accent text-accent-foreground"
                    : "text-popover-foreground hover:bg-accent/70",
                )}
              >
                <div className="flex min-w-0 flex-col gap-0.5">
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono font-semibold">{entry.command}</span>
                    {entry.argsHintKey && (
                      <span className="font-mono text-3xs text-muted-foreground">
                        {t(entry.argsHintKey)}
                      </span>
                    )}
                  </div>
                  <span className="truncate text-3xs text-muted-foreground">
                    {t(entry.descriptionKey)}
                  </span>
                </div>
                <span className="shrink-0 rounded-md border border-border/70 bg-secondary/70 px-1.5 py-0.5 text-3xs text-muted-foreground">
                  {entry.kind === "template" ? t("快捷模板") : t("命令")}
                </span>
              </button>
            );
          })}
        </div>
      )}

      {mentionSuggestions.length > 0 && (
        <div
          id="zeus-mention-menu"
          role="listbox"
          aria-label={t("项目")}
          className="absolute bottom-full left-3 z-30 mb-2 flex w-64 flex-col gap-0.5 rounded-xl border border-border bg-popover p-1 shadow-popover"
        >
          {mentionSuggestions.map((proj) => (
            <button
              key={proj.project_id}
              type="button"
              role="option"
              className="flex cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-popover-foreground transition-colors hover:bg-accent"
              onClick={() => insertProjectMention(proj.slug)}
            >
              <span className="font-mono font-medium">@{proj.slug}</span>
              <span className="truncate text-muted-foreground">{proj.name}</span>
            </button>
          ))}
        </div>
      )}

      <div
        id="zeus-composer"
        data-dragging={isDraggingImages ? "true" : undefined}
        onPaste={handleComposerPaste}
        onDragEnter={handleComposerDragEnter}
        onDragOver={handleComposerDragOver}
        onDragLeave={handleComposerDragLeave}
        onDrop={handleComposerDrop}
        className={cn(
          "relative w-full min-w-0 overflow-hidden rounded-2xl border border-input bg-card shadow-composer transition-colors focus-within:border-ring/70 focus-within:ring-2 focus-within:ring-ring/15",
          isDraggingImages && "border-primary bg-primary/[0.04] ring-2 ring-primary/30",
        )}
      >
      <input
        ref={fileInputRef}
        id="zeus-composer-file-input"
        type="file"
        accept="image/png,image/jpeg,image/webp,image/gif"
        multiple
        className="hidden"
        onChange={(e) => {
          const selected = Array.from(e.currentTarget.files ?? []);
          if (selected.length > 0) {
            enqueueImageFiles(selected);
          }
          e.currentTarget.value = "";
        }}
      />

      {isDraggingImages && (
        <div className="pointer-events-none absolute inset-0 z-30 flex items-center justify-center rounded-2xl bg-background/75 backdrop-blur-[1px]">
          <div className="inline-flex items-center gap-2 rounded-full border border-primary/40 bg-card px-3.5 py-1.5 text-xs font-medium text-primary shadow-sm">
            <ImagePlus className="size-3.5" />
            <span>{t("松开鼠标以添加图片")}</span>
          </div>
        </div>
      )}

      {(composerAttachments.length > 0 ||
        pastedTexts.length > 0 ||
        attachmentNotice ||
        unicodeNotice) && (
        <div
          id="zeus-composer-attachments"
          className="flex flex-col gap-2 border-b border-border/50 px-3 pt-2.5 pb-2"
        >
          {composerAttachments.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              {composerAttachments.map((item) => {
                const isReady = item.status === "ready" && Boolean(item.attachment);
                const isError = item.status === "error";
                const isUploading = item.status === "uploading";
                return (
                  <div
                    key={item.localId}
                    data-composer-attachment={item.attachment?.attachment_id ?? item.localId}
                    data-attachment-status={item.status}
                    title={isError ? `${item.name} — ${item.error ?? t("上传图片失败")}` : item.name}
                    className={cn(
                      "group relative flex size-14 shrink-0 items-center justify-center overflow-hidden rounded-xl border bg-secondary/50 transition-colors",
                      isError
                        ? "border-error/70 ring-1 ring-error/30"
                        : "border-border/80 hover:border-ring/60",
                    )}
                  >
                    <button
                      type="button"
                      disabled={!isReady}
                      aria-label={`${t("查看图片")}: ${item.name}`}
                      onClick={() => {
                        if (item.attachment) {
                          setLightboxAttachment({
                            url: item.attachment.url,
                            name: item.attachment.name,
                            mimeType: item.attachment.mime_type,
                            sizeBytes: item.attachment.size_bytes,
                          });
                        }
                      }}
                      className={cn(
                        "h-full w-full overflow-hidden p-0 focus:outline-none",
                        isReady ? "cursor-zoom-in" : "cursor-default",
                      )}
                    >
                      <img
                        src={item.attachment?.url ?? item.previewUrl}
                        alt={item.name}
                        className={cn(
                          "h-full w-full object-cover transition-opacity",
                          isUploading && "opacity-55",
                          isError && "opacity-45",
                        )}
                      />
                    </button>

                    {isUploading && (
                      <div
                        className="pointer-events-none absolute inset-0 flex items-center justify-center bg-background/45"
                        aria-label={t("正在上传图片…")}
                      >
                        <Loader2 className="size-4 animate-spin text-foreground" />
                      </div>
                    )}

                    {isError && (
                      <div className="absolute inset-0 flex items-center justify-center bg-background/60">
                        <button
                          type="button"
                          data-retry-attachment={item.localId}
                          title={item.error ? `${t("重新上传")} (${item.error})` : t("重新上传")}
                          aria-label={t("重新上传")}
                          onClick={() => retryComposerAttachment(item.localId)}
                          className="inline-flex size-7 cursor-pointer items-center justify-center rounded-full border border-error/50 bg-card text-error shadow-xs transition-colors hover:bg-error-surface"
                        >
                          <RefreshCw className="size-3.5" />
                        </button>
                      </div>
                    )}

                    <button
                      type="button"
                      data-remove-attachment={item.localId}
                      aria-label={t("移除图片")}
                      title={t("移除图片")}
                      onClick={() => removeComposerAttachment(item.localId)}
                      className="absolute top-0.5 right-0.5 inline-flex size-4.5 cursor-pointer items-center justify-center rounded-full bg-background/85 text-foreground shadow-xs ring-1 ring-border/70 transition-colors hover:bg-destructive hover:text-destructive-foreground"
                    >
                      <X className="size-2.5" />
                    </button>
                  </div>
                );
              })}
            </div>
          )}

          {pastedTexts.length > 0 && (
            <div
              id="zeus-composer-pasted-texts"
              className="flex flex-wrap items-center gap-1.5"
            >
              {pastedTexts.map((item) => (
                <div
                  key={item.id}
                  data-pasted-text-capsule={item.id}
                  data-pasted-text-name={item.name}
                  className="inline-flex max-w-full items-center gap-1.5 rounded-xl border border-border/80 bg-secondary/60 px-2.5 py-1 text-2xs text-foreground transition-colors hover:border-ring/60"
                >
                  <button
                    type="button"
                    data-preview-pasted-text={item.id}
                    onClick={() => {
                      setPreviewCopied(false);
                      setPreviewPastedText(item);
                    }}
                    title={t("查看粘贴文本")}
                    className="inline-flex min-w-0 cursor-pointer items-center gap-1.5 text-left focus:outline-none"
                  >
                    <FileText className="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                    <span className="truncate font-mono font-medium">{item.name}</span>
                    <span className="shrink-0 font-mono text-3xs text-muted-foreground">
                      {formatPastedByteSize(item.byteSize)} ·{" "}
                      {t("{chars} 字符 · {lines} 行", {
                        chars: item.charCount.toLocaleString(),
                        lines: item.lineCount.toLocaleString(),
                      })}
                    </span>
                  </button>
                  <button
                    type="button"
                    data-remove-pasted-text={item.id}
                    aria-label={`${t("移除粘贴文本")}: ${item.name}`}
                    title={t("移除粘贴文本")}
                    onClick={() => removePastedText(item.id)}
                    className="inline-flex size-4 shrink-0 cursor-pointer items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-destructive hover:text-destructive-foreground active:scale-[0.95]"
                  >
                    <X className="size-2.5" aria-hidden="true" />
                  </button>
                </div>
              ))}
            </div>
          )}

          {unicodeNotice && (
            <div
              id="zeus-composer-unicode-notice"
              data-notice-kind="unicode"
              role="status"
              className="flex items-center justify-between gap-2 rounded-lg border border-warning/35 bg-warning-surface px-2.5 py-1 text-2xs text-warning-foreground"
            >
              <div className="flex min-w-0 items-center gap-1.5">
                <ShieldAlert className="size-3 shrink-0" aria-hidden="true" />
                <span className="truncate">{unicodeNotice}</span>
              </div>
              <button
                type="button"
                onClick={() => setUnicodeNotice(null)}
                aria-label={t("关闭提示")}
                className="shrink-0 cursor-pointer rounded p-0.5 hover:bg-background/30"
              >
                <X className="size-3" />
              </button>
            </div>
          )}

          {attachmentNotice && (
            <div
              id="zeus-composer-attachment-notice"
              role="status"
              className="flex items-center justify-between gap-2 rounded-lg border border-error/30 bg-error-surface/80 px-2.5 py-1 text-2xs text-error-foreground"
            >
              <div className="flex min-w-0 items-center gap-1.5">
                <AlertCircle className="size-3 shrink-0" />
                <span className="truncate">{attachmentNotice}</span>
              </div>
              <button
                type="button"
                onClick={() => setAttachmentNotice(null)}
                aria-label={t("关闭预览")}
                className="shrink-0 cursor-pointer rounded p-0.5 hover:bg-background/30"
              >
                <X className="size-3" />
              </button>
            </div>
          )}
        </div>
      )}

      <textarea
        ref={composerRef}
        id="zeus-composer-input"
        className="block max-h-44 min-h-[60px] w-full resize-none bg-transparent px-4 pt-3.5 pb-2 text-sm leading-relaxed text-foreground outline-none placeholder:text-muted-foreground"
        rows={isEmptyState ? 3 : 2}
        placeholder={composerPlaceholder}
        value={draft}
        onCompositionStart={() => setIsComposing(true)}
        onCompositionEnd={() => setIsComposing(false)}
        onChange={(e) => {
          const nextValue = e.currentTarget.value;
          historyCursorRef.current = null;
          setSlashDismissedQuery(null);
          draftRef.current = nextValue;
          setDraft(nextValue);
        }}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing || isComposing || e.keyCode === 229) return;

          if (slashSuggestions.length > 0) {
            if (e.key === "ArrowDown" && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey) {
              e.preventDefault();
              setSlashActiveIndex((idx) => (idx + 1) % slashSuggestions.length);
              return;
            }
            if (e.key === "ArrowUp" && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey) {
              e.preventDefault();
              setSlashActiveIndex(
                (idx) => (idx - 1 + slashSuggestions.length) % slashSuggestions.length,
              );
              return;
            }
            if (
              (e.key === "Tab" || e.key === "Enter") &&
              !e.shiftKey &&
              !e.metaKey &&
              !e.ctrlKey &&
              !e.altKey
            ) {
              e.preventDefault();
              applySlashCommand(
                slashSuggestions[safeSlashIndex],
                e.key === "Tab" ? "complete" : "execute",
              );
              return;
            }
            if (e.key === "Escape") {
              e.preventDefault();
              setSlashDismissedQuery(slashQuery);
              return;
            }
          }

          if (
            (e.key === "ArrowUp" || e.key === "ArrowDown") &&
            e.shiftKey &&
            !e.metaKey &&
            !e.ctrlKey &&
            !e.altKey
          ) {
            if (navigateTimelineMessages(e.key === "ArrowUp" ? "prev" : "next")) {
              e.preventDefault();
            }
            return;
          }

          if (
            e.key === "ArrowUp" &&
            !e.shiftKey &&
            !e.metaKey &&
            !e.ctrlKey &&
            !e.altKey
          ) {
            if (sentUserHistory.length === 0) return;
            const el = e.currentTarget;
            if (el.selectionStart !== el.selectionEnd) return;
            if (el.value.length > 0 && !isCaretOnFirstLine(el)) return;
            if (historyCursorRef.current === 0) return;
            e.preventDefault();
            if (historyCursorRef.current === null) {
              draftBeforeHistoryRef.current = draft;
              historyCursorRef.current = sentUserHistory.length - 1;
            } else {
              historyCursorRef.current -= 1;
            }
            setDraft(sentUserHistory[historyCursorRef.current]);
            return;
          }

          if (
            e.key === "ArrowDown" &&
            !e.shiftKey &&
            !e.metaKey &&
            !e.ctrlKey &&
            !e.altKey
          ) {
            if (historyCursorRef.current === null) return;
            const el = e.currentTarget;
            if (el.selectionStart !== el.selectionEnd) return;
            if (el.value.length > 0 && !isCaretOnLastLine(el)) return;
            e.preventDefault();
            if (historyCursorRef.current < sentUserHistory.length - 1) {
              historyCursorRef.current += 1;
              setDraft(sentUserHistory[historyCursorRef.current]);
            } else {
              historyCursorRef.current = null;
              setDraft(draftBeforeHistoryRef.current);
            }
            return;
          }

          if (e.key === "Escape") {
            if (historyCursorRef.current !== null) {
              e.preventDefault();
              historyCursorRef.current = null;
              setDraft(draftBeforeHistoryRef.current);
            }
            return;
          }

          if (e.key === "Enter") {
            if (
              mentionSuggestions.length > 0 &&
              !e.metaKey &&
              !e.ctrlKey &&
              !e.altKey &&
              !e.shiftKey
            ) {
              e.preventDefault();
              insertProjectMention(mentionSuggestions[0].slug);
              return;
            }
            if (e.altKey && isActiveTurnRunning && !e.shiftKey && !e.metaKey && !e.ctrlKey) {
              e.preventDefault();
              void submitMessage(draft, "queue");
              return;
            }
            const shouldSubmit =
              sendShortcut === "enter"
                ? !e.shiftKey && !e.altKey
                : (e.metaKey || e.ctrlKey) && !e.altKey;
            if (shouldSubmit) {
              e.preventDefault();
              void submitMessage(draft, isActiveTurnRunning ? "steer" : "send");
            }
          }
        }}
      />

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/50 px-3 py-2">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <ModelSwitcherPopover onOpenSettings={() => onNavigate({ kind: "settings" })} />
          <button
            type="button"
            id="zeus-composer-attach-btn"
            title={t("附加图片（或直接 Ctrl+V 粘贴截图）")}
            aria-label={t("附加图片（或直接 Ctrl+V 粘贴截图）")}
            disabled={composerAttachments.length >= MAX_COMPOSER_ATTACHMENTS}
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex size-7 cursor-pointer items-center justify-center rounded-lg border border-transparent text-muted-foreground transition-colors hover:border-border/70 hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-45"
          >
            <ImagePlus className="size-3.5" />
          </button>
          <span className="hidden font-mono text-2xs text-muted-foreground/75 md:inline">
            @project · /recall · Ctrl+V
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          {isActiveTurnRunning && (
            <>
              <Button
                type="button"
                id="zeus-composer-stop"
                variant="outline"
                size="sm"
                title={t("中断当前正在运行的回合")}
                disabled={cancelling || Boolean(activeTurn?.cancel_requested)}
                onClick={() => void handleCancelTurn()}
                className="gap-1.5 text-muted-foreground hover:text-foreground"
              >
                <Square className="size-3 fill-current" />
                <span>
                  {cancelling || activeTurn?.cancel_requested ? t("停止中…") : t("停止")}
                </span>
              </Button>
              <Button
                type="button"
                id="zeus-composer-queue"
                variant="outline"
                size="sm"
                title={t("等待本轮结束后自动发送（Alt+Enter）")}
                disabled={!canSubmitComposer}
                onClick={() => void submitMessage(draft, "queue")}
                className="gap-1.5"
              >
                <Clock className="size-3.5" />
                <span>{t("排队")}</span>
              </Button>
            </>
          )}

          <Button
            type="button"
            id="zeus-composer-send"
            variant="default"
            size="sm"
            title={
              isActiveTurnRunning
                ? activeTurn?.supports_steer
                  ? t("原生即时注入当前回合")
                  : t("安全中断当前回合后立即续跑")
                : sendShortcutTitle
            }
            disabled={!canSubmitComposer}
            onClick={() => void submitMessage(draft, isActiveTurnRunning ? "steer" : "send")}
            className="gap-1.5"
          >
            <ArrowUp className="size-3.5" />
            <span>
              {isActiveTurnRunning
                ? activeTurn?.supports_steer
                  ? t("插话")
                  : t("中断续发")
                : t("发送")}
            </span>
            <Kbd className="border-primary-foreground/25 bg-primary-foreground/15 text-primary-foreground">
              {shortcutKbdLabel}
            </Kbd>
          </Button>
        </div>
      </div>
      </div>
    </div>
  );

  return (
    <div
      id="zeus-shell"
      data-sidebar={sidebarPinned ? "open" : isSidebarPeek ? "peek" : "closed"}
      data-sidebar-pinned={sidebarPinned ? "true" : "false"}
      data-mode={activeMode}
      className="relative flex h-dvh w-full overflow-hidden bg-background text-foreground"
    >
      {/* ── Always-Anchored Top-Left Sidebar Toggle (0px jump across collapsed / hover-peek / pinned) ── */}
      <Button
        type="button"
        id="zeus-sidebar-toggle"
        variant="ghost"
        size="icon-sm"
        aria-label={t("展开或收起侧边栏")}
        aria-expanded={isSidebarVisible}
        title={sidebarPinned ? t("收起侧边栏") : t("固定展开侧边栏")}
        className="absolute top-3 left-3 z-50 text-primary/85 hover:bg-accent hover:text-primary"
        onMouseEnter={openHoverPeek}
        onMouseLeave={scheduleCloseHoverPeek}
        onClick={handleToggleSidebarPin}
      >
        <PanelLeft className="size-4" />
      </Button>

      {/* ── Unified Left Sidebar (Collapsed / Hover-Peek Overlay / Docked Pinned) ── */}
      <aside
        id="zeus-sidebar"
        aria-label={t("工作台导航")}
        data-state={sidebarPinned ? "pinned" : isSidebarPeek ? "peek" : "closed"}
        onMouseEnter={openHoverPeek}
        onMouseLeave={scheduleCloseHoverPeek}
        className={cn(
          "h-full w-[clamp(248px,16.5rem,308px)] shrink-0 flex-col border-r border-sidebar-border bg-sidebar",
          sidebarPinned
            ? "relative z-30 flex"
            : isSidebarPeek
              ? "absolute inset-y-0 left-0 z-40 flex shadow-popover"
              : "hidden",
        )}
      >
        {/* Brand Header aligned right beside the anchored top-left toggle */}
        <div className="flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between gap-2 pr-3 pl-12">
          <button
            type="button"
            className="flex min-w-0 cursor-pointer items-center gap-2 rounded-lg px-1 py-1 text-left transition-colors hover:bg-sidebar-row-hover"
            onClick={() => {
              dismissPeekOnSelect();
              onNavigate({ kind: "zeus" });
            }}
          >
            <OlympusMark size={20} className="shrink-0" />
            <span className="truncate font-display text-[0.9375rem] font-medium tracking-tight text-sidebar-foreground">
              Olympus4SWE
            </span>
          </button>
        </div>

        {/* Core Navigation Stack */}
        <ScrollArea className="flex-1 px-2.5 py-1.5">
          <div className="flex flex-col gap-5 pb-4">
            <nav className="flex flex-col gap-0.5" aria-label={t("主导航")}>
              {/* 1. Persistent Continuous Zeus Agent */}
              <button
                type="button"
                id="zeus-nav-agent"
                data-active={activeMode === "zeus" && !isFocusedHistorical ? "true" : "false"}
                className={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs font-medium transition-colors",
                  activeMode === "zeus" && !isFocusedHistorical
                    ? "bg-sidebar-row-selected text-sidebar-foreground shadow-2xs"
                    : "text-sidebar-foreground hover:bg-sidebar-row-hover",
                )}
                onClick={() => {
                  dismissPeekOnSelect();
                  onNavigate({ kind: "zeus" });
                }}
              >
                <span className="inline-flex min-w-0 items-center gap-2">
                  <OlympusMark size={16} className="shrink-0" />
                  <span className="truncate font-display text-sm font-medium">Zeus</span>
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="text-3xs text-sidebar-muted-foreground">
                    {runningCount > 0 ? t("推进中") : t("常驻")}
                  </span>
                  <StatusDot
                    tone={pendingCount > 0 ? "warn" : runningCount > 0 ? "live" : "ok"}
                    pulse={runningCount > 0}
                  />
                </span>
              </button>

              {/* 2. Pending Rulings (Attention Inbox) */}
              <button
                type="button"
                id="zeus-nav-inbox"
                data-pending={effectivePendingCount > 0 ? "true" : "false"}
                className={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                  effectivePendingCount > 0
                    ? "bg-warning-surface font-medium text-warning-foreground hover:opacity-90"
                    : "text-sidebar-foreground hover:bg-sidebar-row-hover",
                )}
                onClick={() => {
                  dismissPeekOnSelect();
                  if (dockPendingEscalations.length > 0) {
                    focusEscalationDock();
                  } else if (activeMode !== "zeus") {
                    onNavigate({ kind: "zeus" });
                  }
                }}
              >
                <span className="inline-flex items-center gap-2">
                  <Inbox className="size-3.5 shrink-0 text-primary/85" />
                  <span>{t("待我拍板")}</span>
                </span>
                {effectivePendingCount > 0 && (
                  <UiBadge size="sm" variant="warning">
                    {effectivePendingCount}
                  </UiBadge>
                )}
              </button>

              {/* 3. Nyx Sticky-Notes Memory (dedicated sidebar row, moved out of header) */}
              <button
                type="button"
                id="zeus-nyx-toggle"
                data-active={activeMode === "context" ? "true" : "false"}
                className={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                  activeMode === "context"
                    ? "bg-sidebar-row-selected font-medium text-sidebar-foreground shadow-2xs"
                    : "text-sidebar-foreground hover:bg-sidebar-row-hover",
                )}
                onClick={() => {
                  dismissPeekOnSelect();
                  onNavigate({ kind: "context" });
                }}
              >
                <span className="inline-flex min-w-0 items-center gap-2">
                  <StickyNote className="size-3.5 shrink-0 text-primary" />
                  <span className="truncate">{t("记忆与上下文")}</span>
                </span>
              </button>

              {/* 4. All Runs / L2 Ariadne */}
              <button
                type="button"
                id="zeus-all-runs"
                className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-sidebar-foreground transition-colors hover:bg-sidebar-row-hover"
                onClick={() => {
                  dismissPeekOnSelect();
                  onNavigate({ kind: "runs" });
                }}
              >
                <span className="inline-flex items-center gap-2">
                  <Layers className="size-3.5 shrink-0 text-primary/85" />
                  <span>{t("全部运行")}</span>
                </span>
                {runningCount > 0 && (
                  <UiBadge size="sm" variant="info">
                    {runningCount}
                  </UiBadge>
                )}
              </button>
            </nav>

            {/* Projects */}
            <ProjectSidebarSection
              projects={projects}
              onMentionProject={(slug) => {
                dismissPeekOnSelect();
                insertProjectMention(slug);
              }}
              onOpenProjectRail={(slug) => {
                dismissPeekOnSelect();
                if (activeMode !== "zeus") onNavigate({ kind: "zeus" });
                openProjectRail(slug, { autoPulled: false });
              }}
              onOpenProjectRuns={(slug) => {
                dismissPeekOnSelect();
                onNavigate({ kind: "runs", projectSlug: slug });
              }}
              onProjectUpdated={mergeProjectIntoSnapshot}
              onInteractionActiveChange={handleProjectInteractionActiveChange}
            />

            {/* Collapsible Auto-Titled Chapter Archive */}
            <section className="flex flex-col gap-1">
              <div className="flex items-center justify-between gap-1.5 px-2">
                <button
                  type="button"
                  id="zeus-chapters-toggle"
                  className="inline-flex min-w-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded px-0.5 py-0.5 text-3xs font-semibold uppercase tracking-wide text-sidebar-muted-foreground hover:text-sidebar-foreground"
                  onClick={() => setChaptersOpen((prev) => !prev)}
                >
                  {chaptersOpen ? (
                    <ChevronDown className="size-3 shrink-0" />
                  ) : (
                    <ChevronRight className="size-3 shrink-0" />
                  )}
                  <span className="truncate">{t("过往章节")}</span>
                  {threads.length > 0 && (
                    <span className="shrink-0 font-mono text-3xs opacity-75">
                      ({threads.length})
                    </span>
                  )}
                </button>
                {canHandoff && (
                  <button
                    type="button"
                    className="inline-flex shrink-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 text-3xs font-medium text-primary hover:bg-sidebar-row-hover"
                    title={t("保存交接摘要并轻装进入下一阶段")}
                    onClick={() => void handleHandoffChapter()}
                    disabled={handingOff}
                  >
                    <RefreshCw className={cn("size-2.5 shrink-0", handingOff && "animate-spin")} />
                    <span>{t("交接")}</span>
                  </button>
                )}
              </div>

              {chaptersOpen && (
                <>
                  {threads.length === 0 ? (
                    <p className="px-2.5 py-1 text-xs text-sidebar-muted-foreground">
                      {t("尚无历史章节")}
                    </p>
                  ) : (
                    <ul className="m-0 flex list-none flex-col gap-0.5 p-0" id="zeus-chapter-list">
                      {threads.map((th, idx) => {
                        const isSelected =
                          activeMode === "zeus" &&
                          (isFocusedHistorical ? th.thread_id === threadId : idx === 0);
                        const isEditing = renamingId === th.thread_id;
                        return (
                          <li key={th.thread_id} className="group flex items-center gap-1">
                            {isEditing ? (
                              <div className="flex w-full items-center gap-1 px-1.5 py-0.5">
                                <input
                                  type="text"
                                  autoFocus
                                  className="h-7 min-w-0 flex-1 rounded-md border border-ring bg-card px-2 text-xs text-foreground outline-none"
                                  value={renameDraft}
                                  onChange={(e) => setRenameDraft(e.currentTarget.value)}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") void handleCommitRename(th.thread_id);
                                    if (e.key === "Escape") setRenamingId(null);
                                  }}
                                />
                                <button
                                  type="button"
                                  className="inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md bg-primary text-primary-foreground"
                                  aria-label={t("保存")}
                                  onClick={() => void handleCommitRename(th.thread_id)}
                                >
                                  <Check className="size-3" />
                                </button>
                              </div>
                            ) : (
                              <>
                                <button
                                  type="button"
                                  data-thread-id={th.thread_id}
                                  data-active={isSelected ? "true" : "false"}
                                  className={cn(
                                    "flex min-w-0 flex-1 cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                                    isSelected
                                      ? "bg-sidebar-row-selected font-medium text-sidebar-foreground shadow-2xs"
                                      : "text-sidebar-muted-foreground hover:bg-sidebar-row-hover hover:text-sidebar-foreground",
                                  )}
                                  onClick={() => {
                                    dismissPeekOnSelect();
                                    handleSelectChapter(th);
                                  }}
                                >
                                  <span className="inline-flex min-w-0 items-center gap-1.5">
                                    <History className="size-3 shrink-0 text-primary/75" />
                                    <span className="truncate">{th.title}</span>
                                  </span>
                                  <span className="shrink-0 font-mono text-3xs opacity-70">
                                    {formatChapterDate(th.updated_at)}
                                  </span>
                                </button>
                                <button
                                  type="button"
                                  className="mr-1 inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md text-sidebar-muted-foreground opacity-0 transition-opacity hover:bg-sidebar-row-selected hover:text-sidebar-foreground group-hover:opacity-100"
                                  title={t("重命名章节")}
                                  aria-label={t("重命名章节")}
                                  onClick={() => {
                                    setRenamingId(th.thread_id);
                                    setRenameDraft(th.title);
                                  }}
                                >
                                  <Pencil className="size-3" />
                                </button>
                              </>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </>
              )}
            </section>
          </div>
        </ScrollArea>

        {/* Bottom Pinned Settings Entry */}
        <div className="shrink-0 border-t border-sidebar-border p-2.5">
          <button
            type="button"
            id="zeus-nav-settings"
            data-active={activeMode === "settings" ? "true" : "false"}
            className={cn(
              "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors",
              activeMode === "settings"
                ? "bg-sidebar-row-selected font-medium text-sidebar-foreground shadow-2xs"
                : "text-sidebar-foreground hover:bg-sidebar-row-hover",
            )}
            onClick={() => {
              dismissPeekOnSelect();
              onNavigate({ kind: "settings" });
            }}
          >
            <span className="inline-flex items-center gap-2">
              <Settings className="size-3.5 shrink-0 text-primary/85" />
              <span>{t("设置")}</span>
            </span>
            <span
              className="inline-block size-2 rounded-full bg-primary"
              aria-hidden="true"
            />
          </button>
        </div>
      </aside>

      {/* ── Main Surface Column ── */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {/* Seamless 52px Topbar — continuous canvas with subtle downward scroll fade, zero hard horizontal border */}
        <header
          id="zeus-topbar"
          data-testid="zeus-topbar"
          data-seamless="true"
          className={cn(
            "relative z-20 flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between gap-3 bg-background pr-4 sm:pr-5",
            sidebarPinned ? "pl-5" : "pl-12",
          )}
        >
          <div className="flex min-w-0 items-center gap-2.5">

            {activeMode === "zeus" && (
              <>
                <div className="flex min-w-0 items-center gap-2">
                  {!sidebarPinned && <OlympusMark size={18} className="shrink-0" />}
                  <h1 className="zeus-title truncate font-display text-sm font-medium tracking-tight text-foreground">
                    {t("Zeus · 主控对话")}
                  </h1>
                  {showChapterSubtitle && (
                    <span className="hidden max-w-[200px] truncate text-xs text-muted-foreground/65 md:inline">
                      · {activeChapterTitle}
                    </span>
                  )}
                </div>

                {/* Live Attention Indicator — quiet metadata at rest; sole amber emphasis when decisions await */}
                <Button
                  type="button"
                  id="zeus-live-capsule"
                  variant={effectivePendingCount > 0 ? "outline" : "ghost"}
                  size="compact"
                  data-pending={effectivePendingCount > 0 ? "true" : "false"}
                  aria-expanded={dockPendingEscalations.length > 0 ? dockExpanded : undefined}
                  aria-controls={
                    dockPendingEscalations.length > 0 ? "zeus-escalation-dock" : undefined
                  }
                  title={
                    dockPendingEscalations.length > 0
                      ? t("点击展开输入框上方的裁决台")
                      : undefined
                  }
                  onClick={() => {
                    if (dockPendingEscalations.length > 0) {
                      focusEscalationDock();
                    }
                  }}
                  className={cn(
                    "tabular-nums",
                    effectivePendingCount > 0
                      ? "gap-1.5 border-warning/40 bg-warning-surface text-xs font-medium text-warning-foreground hover:bg-warning-surface"
                      : "gap-1.5 px-1.5 text-2xs font-normal text-muted-foreground/70 hover:bg-transparent hover:text-muted-foreground",
                  )}
                >
                  {(effectivePendingCount > 0 || runningCount > 0) && (
                    <StatusDot
                      tone={effectivePendingCount > 0 ? "warn" : "live"}
                      pulse={runningCount > 0}
                    />
                  )}
                  <span className="truncate">
                    {t("{running} 项推进中 · {pending} 项待裁决", {
                      running: runningCount,
                      pending: effectivePendingCount,
                    })}
                  </span>
                </Button>

                {liveStageSelection.recommendedTab !== null && (
                  <Button
                    type="button"
                    id="zeus-live-stage-drawer-trigger"
                    data-testid="live-stage-drawer-trigger"
                    variant="ghost"
                    size="compact"
                    aria-expanded={liveStageExpanded}
                    onClick={() => setLiveStageExpanded((prev) => !prev)}
                    className="inline-flex gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground xl:hidden"
                    title={t("展开实时执行舞台悬浮窗")}
                  >
                    <StatusDot
                      tone={liveStageSelection.isLiveActivity ? "live" : "ok"}
                      pulse={liveStageSelection.isLiveActivity}
                    />
                    <span>
                      {liveStageSelection.recommendedTab === "theater"
                        ? t("Olympus Council · 议事席")
                        : t("实时舞台 · 执行进度")}
                    </span>
                  </Button>
                )}
              </>
            )}

            {activeMode === "context" && (
              <div className="flex items-center gap-2">
                {!sidebarPinned && <OlympusMark size={18} className="shrink-0" />}
                <StickyNote className="size-3.5 text-muted-foreground" />
                <h1 className="font-display text-sm font-medium tracking-tight text-foreground">
                  {t("Nyx 记忆便签")}
                </h1>
              </div>
            )}

            {activeMode === "settings" && (
              <div className="flex items-center gap-2">
                {!sidebarPinned && <OlympusMark size={18} className="shrink-0" />}
                <Settings className="size-3.5 text-muted-foreground" />
                <h1 className="font-display text-sm font-medium tracking-tight text-foreground">
                  {t("工作台设置")}
                </h1>
              </div>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1">
            <Button
              type="button"
              id="zeus-command-palette-trigger"
              variant="ghost"
              size="compact"
              aria-label={t("打开全局命令面板")}
              title={t("打开全局命令面板 ({mod}+K)", { mod: modKeyLabel })}
              onClick={() => {
                setShortcutsOpen(false);
                setMoreMenuOpen(false);
                setCommandPaletteOpen(true);
              }}
              className="gap-1.5 text-xs text-muted-foreground/80 hover:text-foreground"
            >
              <Search className="size-3.5" aria-hidden="true" />
              <Kbd className="hidden sm:inline-flex">{isMac ? "⌘K" : "Ctrl+K"}</Kbd>
            </Button>

            <Popover open={moreMenuOpen} onOpenChange={setMoreMenuOpen}>
              <PopoverTrigger
                id="zeus-more-menu-trigger"
                data-testid="zeus-more-menu-trigger"
                aria-label={t("更多操作与偏好设置")}
                title={t("更多操作与偏好设置")}
                className={cn(
                  "inline-flex size-7 cursor-pointer items-center justify-center rounded-lg text-muted-foreground/80 transition-colors hover:bg-accent hover:text-foreground active:scale-[0.97] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
                  moreMenuOpen && "bg-accent text-foreground",
                )}
              >
                <MoreHorizontal className="size-4" aria-hidden="true" />
              </PopoverTrigger>
              <PopoverPopup
                align="end"
                sideOffset={8}
                data-testid="zeus-more-menu-popover"
                className="w-[260px] border-border/80 p-2"
              >
                {(canHandoff || canExportMarkdown) && (
                  <>
                    <div className="px-2.5 pt-1 pb-1.5 text-3xs font-medium tracking-wider text-muted-foreground/75">
                      {t("当前会话")}
                    </div>
                    <div className="flex flex-col gap-0.5">
                      {canHandoff && (
                        <button
                          type="button"
                          id="zeus-handoff-btn"
                          disabled={handingOff || isThreadBusyForHandoff}
                          onClick={() => {
                            setMoreMenuOpen(false);
                            void handleHandoffChapter();
                          }}
                          title={t("整理当前阶段写入 handoff.md，并在连续流中轻装继续")}
                          className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-foreground transition-colors hover:bg-accent active:scale-[0.99] disabled:pointer-events-none disabled:opacity-45"
                        >
                          <span className="inline-flex items-center gap-2.5">
                            <Sparkles className="size-3.5 text-primary/85" aria-hidden="true" />
                            <span>{handingOff ? t("交接中…") : t("阶段交接")}</span>
                          </span>
                        </button>
                      )}
                      {canExportMarkdown && (
                        <button
                          type="button"
                          id="zeus-export-markdown-btn"
                          onClick={() => {
                            setMoreMenuOpen(false);
                            handleExportMarkdown();
                          }}
                          aria-label={t("导出 Markdown")}
                          title={t("导出当前章节为 Markdown 文件")}
                          className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-foreground transition-colors hover:bg-accent active:scale-[0.99]"
                        >
                          <span className="inline-flex items-center gap-2.5">
                            <Download className="size-3.5 text-muted-foreground" aria-hidden="true" />
                            <span>{t("导出 Markdown")}</span>
                          </span>
                        </button>
                      )}
                    </div>
                    <Separator className="my-2 opacity-60" />
                  </>
                )}

                <div className="px-2.5 pt-1 pb-1.5 text-3xs font-medium tracking-wider text-muted-foreground/75">
                  {t("外观与语言")}
                </div>
                <div className="flex flex-col gap-1">
                  <div className="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5">
                    <span className="inline-flex items-center gap-2.5 text-xs text-foreground">
                      {theme === "dark" ? (
                        <Moon className="size-3.5 text-muted-foreground" aria-hidden="true" />
                      ) : (
                        <Sun className="size-3.5 text-muted-foreground" aria-hidden="true" />
                      )}
                      <span>{t("主题外观")}</span>
                    </span>
                    <div className="inline-flex items-center rounded-md border border-border/70 bg-secondary/70 p-0.5">
                      <button
                        type="button"
                        id={theme === "dark" ? "theme-toggle" : undefined}
                        aria-label={t("切换到浅色")}
                        aria-pressed={theme === "light"}
                        onClick={() => onSetTheme("light")}
                        className={cn(
                          "cursor-pointer rounded px-2 py-0.5 text-3xs font-medium transition-colors",
                          theme === "light"
                            ? "bg-card text-foreground shadow-2xs"
                            : "text-muted-foreground hover:text-foreground",
                        )}
                      >
                        {t("浅色")}
                      </button>
                      <button
                        type="button"
                        id={theme === "light" ? "theme-toggle" : undefined}
                        aria-label={t("切换到深色")}
                        aria-pressed={theme === "dark"}
                        onClick={() => onSetTheme("dark")}
                        className={cn(
                          "cursor-pointer rounded px-2 py-0.5 text-3xs font-medium transition-colors",
                          theme === "dark"
                            ? "bg-card text-foreground shadow-2xs"
                            : "text-muted-foreground hover:text-foreground",
                        )}
                      >
                        {t("深色")}
                      </button>
                    </div>
                  </div>

                  <div className="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5">
                    <span className="inline-flex items-center gap-2.5 text-xs text-foreground">
                      <Languages className="size-3.5 text-muted-foreground" aria-hidden="true" />
                      <span>{t("界面语言")}</span>
                    </span>
                    <LocaleToggle className="h-6 rounded-md border border-border/70 bg-secondary/70 px-2.5 text-3xs hover:bg-card" />
                  </div>
                </div>

                <Separator className="my-2 opacity-60" />

                <div className="px-2.5 pt-1 pb-1.5 text-3xs font-medium tracking-wider text-muted-foreground/75">
                  {t("工作台")}
                </div>
                <div className="flex flex-col gap-0.5">
                  <button
                    type="button"
                    id="zeus-shortcuts-trigger"
                    aria-label={t("打开快捷键速查表")}
                    title={t("快捷键速查表 (?)")}
                    onClick={() => {
                      setMoreMenuOpen(false);
                      setCommandPaletteOpen(false);
                      setShortcutsOpen(true);
                    }}
                    className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-foreground transition-colors hover:bg-accent active:scale-[0.99]"
                  >
                    <span className="inline-flex items-center gap-2.5">
                      <Keyboard className="size-3.5 text-muted-foreground" aria-hidden="true" />
                      <span>{t("快捷键速查表")}</span>
                    </span>
                    <Kbd>?</Kbd>
                  </button>
                  <button
                    type="button"
                    id="zeus-menu-settings-btn"
                    onClick={() => {
                      setMoreMenuOpen(false);
                      onNavigate({ kind: "settings" });
                    }}
                    className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-foreground transition-colors hover:bg-accent active:scale-[0.99]"
                  >
                    <span className="inline-flex items-center gap-2.5">
                      <Settings className="size-3.5 text-muted-foreground" aria-hidden="true" />
                      <span>{t("工作台设置")}</span>
                    </span>
                    <ArrowUpRight className="size-3 text-muted-foreground/70" aria-hidden="true" />
                  </button>
                </div>
              </PopoverPopup>
            </Popover>

            {activeMode === "zeus" &&
              (recallProjectSlug !== null ? (
                <button
                  type="button"
                  id="zeus-project-rail-topbar-toggle"
                  data-testid="zeus-project-rail-topbar-toggle"
                  aria-expanded={isProjectRailOpen}
                  aria-pressed={isProjectRailOpen}
                  aria-controls={isProjectRailOpen ? "zeus-project-context-rail" : undefined}
                  aria-label={
                    isProjectRailOpen
                      ? t("收起项目侧边栏")
                      : recallProjectTitle
                        ? t("展开项目侧边栏 ({name})", { name: recallProjectTitle })
                        : t("展开项目侧边栏")
                  }
                  title={
                    isProjectRailOpen
                      ? t("收起项目侧边栏")
                      : recallProjectTitle
                        ? t("展开项目侧边栏 ({name})", { name: recallProjectTitle })
                        : t("展开项目侧边栏")
                  }
                  onClick={handleToggleProjectRailFromTopbar}
                  className={cn(
                    "inline-flex size-7 cursor-pointer items-center justify-center rounded-lg text-muted-foreground/80 transition-colors hover:bg-accent hover:text-foreground active:scale-[0.97] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
                    isProjectRailOpen && "bg-accent text-foreground",
                  )}
                >
                  <PanelRight className="size-4" aria-hidden="true" />
                </button>
              ) : (
                <Popover open={projectRailEmptyOpen} onOpenChange={setProjectRailEmptyOpen}>
                  <PopoverTrigger
                    id="zeus-project-rail-topbar-toggle"
                    data-testid="zeus-project-rail-topbar-toggle"
                    aria-expanded={projectRailEmptyOpen}
                    aria-label={t("展开项目侧边栏")}
                    title={t("展开项目侧边栏")}
                    className={cn(
                      "inline-flex size-7 cursor-pointer items-center justify-center rounded-lg text-muted-foreground/80 transition-colors hover:bg-accent hover:text-foreground active:scale-[0.97] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
                      projectRailEmptyOpen && "bg-accent text-foreground",
                    )}
                  >
                    <PanelRight className="size-4" aria-hidden="true" />
                  </PopoverTrigger>
                  <PopoverPopup
                    align="end"
                    sideOffset={8}
                    data-testid="zeus-project-rail-empty-popover"
                    className="w-[260px] border-border/80 p-3"
                  >
                    <div className="text-xs font-medium text-foreground">
                      {t("项目侧边栏")}
                    </div>
                    <p className="mt-1.5 text-2xs leading-relaxed text-muted-foreground">
                      {t(
                        "当前工作台暂无关联项目。发送包含 @项目 的对话或在左侧绑定项目后，可在此一键展开同项目历史上下文。",
                      )}
                    </p>
                    {!sidebarPinned && (
                      <div className="mt-2.5 flex justify-end">
                        <Button
                          type="button"
                          variant="outline"
                          size="xs"
                          onClick={() => {
                            setProjectRailEmptyOpen(false);
                            handleToggleSidebarPin();
                          }}
                        >
                          {t("打开左侧项目列表")}
                        </Button>
                      </div>
                    )}
                  </PopoverPopup>
                </Popover>
              ))}
          </div>
          <div
            aria-hidden="true"
            data-testid="zeus-topbar-fade"
            className="pointer-events-none absolute inset-x-0 top-full h-5 bg-linear-to-b from-background via-background/75 to-transparent"
          />
        </header>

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
                setAutoPullDrawer(Boolean(cfg.auto_pull_project_drawer))
              }
              onDistilled={() => void loadChapters(visibleChapterIds, targetThreadId)}
            />
          </main>
        ) : (
          /* ── Continuous Zeus Surface (Single Mounted Main + Stable Composer Host) + Floating Left Live Stage ── */
          <div className="relative flex min-h-0 flex-1 overflow-hidden">
          <ZeusLiveStagePanel
            selection={liveStageSelection}
            projectEntries={liveStageProjects}
            activeProjectKey={activeLiveStageProject?.projectKey ?? null}
            onSelectProjectKey={setSelectedStageProjectKey}
            expanded={liveStageExpanded}
            onToggleExpanded={() => setLiveStageExpanded((prev) => !prev)}
            onClose={() => setLiveStageExpanded(false)}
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
            /* ── Continuous Zeus Conversation Timeline ── */
            <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
            <div
              ref={timelineScrollRef}
              id="zeus-timeline"
              onScroll={handleTimelineScroll}
              onWheel={cancelScrollingToEnd}
              onTouchMove={cancelScrollingToEnd}
              onPointerDown={cancelScrollingToEnd}
              className={cn(
                "flex-1 overflow-y-auto px-4 pt-6 sm:px-6",
                hasVisibleDock ? "pb-12" : "pb-8",
              )}
            >
              <div className="mx-auto flex w-full max-w-[var(--chat-content-max-width)] flex-col gap-5">
                {isFocusedHistorical && (
                  <div className="flex items-center justify-between gap-2 rounded-xl border border-primary/25 bg-primary/[0.06] px-3.5 py-2 text-xs text-foreground">
                    <span className="inline-flex items-center gap-2">
                      <History className="size-3.5 text-primary" />
                      <span>
                        {t("正在查看历史章节")}：<strong>{activeChapterTitle}</strong>
                      </span>
                    </span>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => onNavigate({ kind: "zeus" })}
                    >
                      {t("返回连续主流")}
                    </Button>
                  </div>
                )}

                {hiddenChapterCount > 0 && (
                  <div className="flex justify-center">
                    <Button
                      type="button"
                      id="zeus-load-earlier-chapters"
                      variant="outline"
                      size="xs"
                      className="rounded-full text-muted-foreground hover:text-foreground"
                      onClick={() => setLoadedChapterLimit((n) => n + 3)}
                    >
                      <History className="size-3" />
                      <span>
                        {t("展开更早 {count} 段记忆章节", { count: hiddenChapterCount })}
                      </span>
                    </Button>
                  </div>
                )}

                {detailError && (
                  <div
                    className="flex items-start gap-2 rounded-xl border border-error/30 bg-error-surface px-3.5 py-2.5 text-xs text-error-foreground"
                    role="alert"
                  >
                    <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
                    <span>{detailError}</span>
                  </div>
                )}

                {(() => {
                  const chapterSessionIds = new Set<string>(
                    [
                      targetThreadId,
                      ...renderedChapters.map((entry) => entry.chapter.thread.thread_id),
                    ]
                      .map((id) => (id ?? "").trim())
                      .filter(Boolean),
                  );
                  const receiptOwnership = planChapterReceiptOwnership(
                    renderedChapters.map((entry) => entry.chapter),
                    trustFlow.receiptsByProject,
                    2,
                    {
                      currentSessionId: targetThreadId,
                      matchedRunIdsByDelegation: trustFlow.matchedRunIdsByDelegation,
                    },
                  );
                  return renderedChapters.map(({ chapter, items }, chapterIdx) => {
                  const displayTitle = chapterDisplayTitle(chapter, t("对话片段"));
                  const showDivider =
                    renderedChapters.length > 1 ||
                    chapter.thread.title.trim().toLowerCase() !== "zeus";
                  const escalationOwnsHandoffCard = new Set<string>();
                  for (const esc of chapter.escalations ?? []) {
                    if (
                      esc.delegation_id &&
                      (esc.status === "user_resolved" || esc.status === "applied")
                    ) {
                      const linked = (chapter.delegations ?? []).find(
                        (d) => d.delegation_id === esc.delegation_id,
                      );
                      const hasNewerPending = (chapter.escalations ?? []).some(
                        (other) =>
                          other.delegation_id === esc.delegation_id &&
                          other.escalation_id !== esc.escalation_id &&
                          other.status === "awaiting_user",
                      );
                      if (isDelegationActivelyRunning(linked) && !hasNewerPending) {
                        escalationOwnsHandoffCard.add(esc.delegation_id);
                      }
                    }
                  }
                  const chapterDeliveryReceipts =
                    receiptOwnership.deliveryReceiptsByChapterIdx.get(chapterIdx) ?? [];
                  const chapterUnattached =
                    receiptOwnership.unattachedReceiptsByChapterIdx.get(chapterIdx) ?? [];
                  return (
                    <section
                      key={chapter.thread.thread_id}
                      data-chapter-id={chapter.thread.thread_id}
                      className="flex flex-col gap-4"
                    >
                      {showDivider && (
                        <div className="flex items-center gap-3 py-1">
                          <div className="h-px flex-1 bg-border/80" />
                          <span className="inline-flex max-w-[80%] items-center gap-1.5 rounded-full border border-border/80 bg-card px-3 py-0.5 text-2xs text-muted-foreground">
                            <span className="shrink-0 font-mono text-3xs">
                              {formatChapterDate(chapter.thread.created_at)}
                            </span>
                            <span className="shrink-0">·</span>
                            <span className="truncate font-medium text-foreground/85">
                              {displayTitle}
                            </span>
                            {chapterIdx === renderedChapters.length - 1 &&
                              renderedChapters.length > 1 && (
                                <UiBadge size="sm" variant="outline" className="ml-0.5 shrink-0 border-primary/35 text-primary">
                                  {t("当前阶段")}
                                </UiBadge>
                              )}
                          </span>
                          <div className="h-px flex-1 bg-border/80" />
                        </div>
                      )}

                      {items.length === 0 &&
                        chapterIdx === renderedChapters.length - 1 &&
                        renderedChapters.length > 1 && (
                          <div className="rounded-xl border border-dashed border-border/80 bg-card/50 px-4 py-3 text-center text-xs text-muted-foreground">
                            {t("已完成上下文交接，可直接在下方继续对话。")}
                          </div>
                        )}

                      {items.map((item) => {
                        const chapterHasEscalations = items.some(
                          (entry) => entry.kind === "escalation",
                        );
                        if (item.kind === "message") {
                          const msg = item.data;
                          const isUser = msg.role === "user";
                          const provenance = !isUser ? nyxProvenanceForMessage(msg) : null;

                          if (isUser) {
                            const isHighlighted = highlightedMessageId === msg.message_id;
                            return (
                              <article
                                key={msg.message_id}
                                data-message-id={msg.message_id}
                                data-role="user"
                                data-highlighted={isHighlighted ? "true" : undefined}
                                className="group/msg flex flex-col items-end gap-1"
                              >
                                <div className="flex items-center gap-1.5">
                                  {msg.content.trim() && (
                                    <MessageCopyButton
                                      messageId={msg.message_id}
                                      text={msg.content}
                                    />
                                  )}
                                  {msg.project_slug && (
                                    <button
                                      type="button"
                                      data-msg-project-pill={msg.project_slug}
                                      onClick={() =>
                                        openProjectRail(msg.project_slug!, { autoPulled: false })
                                      }
                                      className="inline-flex cursor-pointer items-center gap-1 rounded-full bg-secondary/70 px-2 py-0.5 font-mono text-3xs text-muted-foreground/85 transition-colors hover:bg-primary/10 hover:text-primary"
                                      title={t("在右侧查看该项目历史问答")}
                                    >
                                      <span>#{msg.project_slug}</span>
                                    </button>
                                  )}
                                </div>
                                <div
                                  className={cn(
                                    "max-w-[80%] rounded-2xl border border-border/45 bg-message px-4 py-2.5 text-sm leading-[1.7] text-message-foreground transition-all",
                                    isHighlighted && "bg-primary/[0.08] ring-2 ring-primary/65",
                                  )}
                                >
                                  {(msg.attachments?.length ?? 0) > 0 && (
                                    <div
                                      data-zeus-message-attachments={msg.message_id}
                                      className={cn(
                                        "flex flex-wrap gap-2",
                                        msg.content.trim() && "mb-2",
                                      )}
                                    >
                                      {msg.attachments!.map((att) => (
                                        <button
                                          key={att.attachment_id}
                                          type="button"
                                          data-message-attachment={att.attachment_id}
                                          title={`${att.name} (${formatAttachmentBytes(att.size_bytes)})`}
                                          aria-label={`${t("查看图片")}: ${att.name}`}
                                          onClick={() =>
                                            setLightboxAttachment({
                                              url: att.url,
                                              name: att.name,
                                              mimeType: att.mime_type,
                                              sizeBytes: att.size_bytes,
                                            })
                                          }
                                          className="group relative cursor-zoom-in overflow-hidden rounded-xl border border-border/70 bg-background/60 transition-transform hover:scale-[1.01] focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                        >
                                          <img
                                            src={att.url}
                                            alt={att.name}
                                            loading="lazy"
                                            className={cn(
                                              "block object-cover",
                                              msg.attachments!.length === 1
                                                ? "max-h-52 max-w-[260px]"
                                                : "size-24 sm:size-28",
                                            )}
                                          />
                                        </button>
                                      ))}
                                    </div>
                                  )}
                                  {msg.content.trim() && (
                                    <div className="whitespace-pre-wrap break-words">
                                      {msg.content}
                                    </div>
                                  )}
                                </div>
                              </article>
                            );
                          }

                          const modelMeta =
                            typeof msg.metadata?.model === "string" && msg.metadata.model.trim()
                              ? msg.metadata.model.trim()
                              : null;
                          const isHighlighted = highlightedMessageId === msg.message_id;
                          const renderedAssistantMarkdown = cleanEscalationDumpFromMessage(
                            msg.content,
                            chapterHasEscalations,
                          );

                          return (
                            <article
                              key={msg.message_id}
                              data-message-id={msg.message_id}
                              data-role={msg.role}
                              data-highlighted={isHighlighted ? "true" : undefined}
                              className={cn(
                                "group/msg -mx-2 flex min-w-0 flex-col gap-2 rounded-xl px-2 py-1.5 transition-all",
                                isHighlighted && "bg-primary/[0.07] ring-2 ring-primary/55",
                              )}
                            >
                              <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                                <OlympusMark size={16} />
                                <span className="font-display font-medium text-foreground">
                                  Zeus
                                </span>
                                {msg.project_slug && (
                                  <button
                                    type="button"
                                    data-msg-project-pill={msg.project_slug}
                                    onClick={() =>
                                      openProjectRail(msg.project_slug!, { autoPulled: false })
                                    }
                                    className="inline-flex cursor-pointer items-center gap-1 rounded-full bg-secondary/70 px-2 py-0.5 font-mono text-3xs text-muted-foreground/85 transition-colors hover:bg-primary/10 hover:text-primary"
                                    title={t("在右侧查看该项目历史问答")}
                                  >
                                    <span>#{msg.project_slug}</span>
                                  </button>
                                )}
                                {modelMeta && (
                                  <span className="font-mono text-2xs text-muted-foreground">
                                    {modelMeta}
                                  </span>
                                )}
                                {renderedAssistantMarkdown.trim() && (
                                  <div className="ml-auto">
                                    <MessageCopyButton
                                      messageId={msg.message_id}
                                      text={renderedAssistantMarkdown}
                                    />
                                  </div>
                                )}
                              </div>

                              <div className="zeus-assistant-text min-w-0 pl-6 text-sm leading-[1.7] break-words text-foreground">
                                <MarkdownContent content={renderedAssistantMarkdown} />
                              </div>

                              {msg.tool_calls && msg.tool_calls.length > 0 && (
                                <details className="group ml-6 rounded-xl border border-border/80 bg-card/70">
                                  <summary className="zeus-tool-summary flex cursor-pointer list-none items-center gap-1.5 px-3 py-1.5 text-xs text-muted-foreground select-none hover:text-foreground [&::-webkit-details-marker]:hidden">
                                    <ChevronRight className="size-3.5 transition-transform duration-150 group-open:rotate-90" />
                                    <Wrench className="size-3" />
                                    <span>
                                      {t("工具调用（{count}）", { count: msg.tool_calls.length })}
                                    </span>
                                  </summary>
                                  <ul className="m-0 flex list-none flex-col gap-1.5 border-t border-border/70 px-2.5 py-2">
                                    {msg.tool_calls.map((call, idx) => (
                                      <ToolCallDisclosure key={idx} call={call} index={idx} />
                                    ))}
                                  </ul>
                                </details>
                              )}

                              {provenance && (
                                <div className="zeus-nyx-provenance ml-6 inline-flex w-fit items-center gap-2 rounded-lg border border-border/80 bg-secondary/50 px-2.5 py-1 text-2xs text-muted-foreground">
                                  <Sparkles className="size-3 text-primary" />
                                  <span>
                                    {provenance === "update"
                                      ? t("已更新全局上下文")
                                      : t("已参考 Nyx 上下文")}
                                  </span>
                                  <button
                                    type="button"
                                    className="cursor-pointer font-medium text-primary hover:underline"
                                    onClick={() => onNavigate({ kind: "context" })}
                                  >
                                    {t("查看便签")}
                                  </button>
                                </div>
                              )}
                            </article>
                          );
                        }

                        if (item.kind === "digest") {
                          const dig = item.data;
                          const isExpanded = Boolean(expandedDigests[dig.digest_id]);
                          const triggerLabel =
                            dig.trigger === "idle_auto"
                              ? t("闲置自动提炼要点")
                              : dig.trigger === "gap_auto"
                                ? t("续聊前自动提炼要点")
                                : t("阶段要点归档");
                          const projectKeys = Object.keys(dig.project_highlights ?? {});
                          return (
                            <div
                              key={dig.digest_id}
                              data-digest-id={dig.digest_id}
                              className="my-2 border-y border-border/55 py-2.5 text-xs"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex items-center gap-2 text-muted-foreground">
                                  <Clock className="size-3.5 shrink-0 text-muted-foreground/75" />
                                  <span className="font-medium text-foreground/85">{triggerLabel}</span>
                                  <span className="font-mono text-3xs text-muted-foreground/75">
                                    gen#{dig.generation} · {dig.message_count} {t("条对话")}
                                  </span>
                                </div>
                                <button
                                  type="button"
                                  className="inline-flex cursor-pointer items-center gap-1 text-2xs font-medium text-muted-foreground transition-colors hover:text-primary"
                                  onClick={() =>
                                    setExpandedDigests((prev) => ({
                                      ...prev,
                                      [dig.digest_id]: !prev[dig.digest_id],
                                    }))
                                  }
                                >
                                  <span>{isExpanded ? t("收起要点") : t("展开要点")}</span>
                                  {isExpanded ? (
                                    <ChevronDown className="size-3" />
                                  ) : (
                                    <ChevronRight className="size-3" />
                                  )}
                                </button>
                              </div>
                              {isExpanded && (
                                <div className="mt-2.5 flex flex-col gap-2 border-t border-border/70 pt-2 text-2xs leading-relaxed text-muted-foreground">
                                  {(dig.decisions?.length ?? 0) > 0 && (
                                    <div>
                                      <div className="font-medium text-foreground">
                                        {t("核心结论")}
                                      </div>
                                      <ul className="m-0 mt-1 list-disc pl-4">
                                        {dig.decisions!.map((d, idx) => (
                                          <li key={idx}>{d}</li>
                                        ))}
                                      </ul>
                                    </div>
                                  )}
                                  {projectKeys.length > 0 && (
                                    <div>
                                      <div className="font-medium text-foreground">
                                        {t("分项目要点")}
                                      </div>
                                      <div className="mt-1 flex flex-col gap-1">
                                        {projectKeys.map((slug) => (
                                          <div key={slug} className="flex items-start gap-1.5">
                                            <button
                                              type="button"
                                              className="shrink-0 cursor-pointer font-mono text-primary hover:underline"
                                              onClick={() =>
                                                openProjectRail(slug, { autoPulled: false })
                                              }
                                            >
                                              #{slug}
                                            </button>
                                            <span>
                                              {(dig.project_highlights?.[slug] ?? []).join(" / ")}
                                            </span>
                                          </div>
                                        ))}
                                      </div>
                                    </div>
                                  )}
                                  {(dig.open_loops?.length ?? 0) > 0 && (
                                    <div>
                                      <div className="font-medium text-foreground">
                                        {t("待跟进事项")}
                                      </div>
                                      <ul className="m-0 mt-1 list-disc pl-4">
                                        {dig.open_loops!.map((loop, idx) => (
                                          <li key={idx}>{loop}</li>
                                        ))}
                                      </ul>
                                    </div>
                                  )}
                                  {(!dig.decisions || dig.decisions.length === 0) &&
                                    projectKeys.length === 0 &&
                                    (!dig.open_loops || dig.open_loops.length === 0) && (
                                      <MarkdownContent content={dig.summary_markdown} compact />
                                    )}
                                </div>
                              )}
                            </div>
                          );
                        }

                        if (item.kind === "delegation") {
                          const del = item.data;
                          const tone = delegationTone(del.status);
                          const primaryRunId = del.dispatched_run_ids?.[0] ?? null;
                          const progress = del.four_agent_progress ?? null;
                          const completedRoleCount = progress?.roles_completed?.length ?? 0;
                          const runningRoleCount = progress?.roles_running?.length ?? 0;
                          const pendingDecisionCount = progress?.pending_decision_count ?? 0;
                          const rolePills = progress
                            ? buildFourAgentRolePills(
                                progress.roles_completed,
                                progress.roles_running,
                              )
                            : [];
                          const subtitleMeta = resolveDelegationSubtitle(
                            {
                              summary: del.summary,
                              objective: del.objective,
                              status: del.status,
                              progress,
                              createdAt: del.created_at,
                              updatedAt: del.updated_at,
                            },
                            t,
                          );
                          const statusLabel = t(delegationStatusLabelKey(del.status));
                          const primaryDebateLabel =
                            progress &&
                            (pendingDecisionCount > 0 || progress.active_phase === "ready")
                              ? t("查看验货单")
                              : t("查看辩论");
                          const delResolvedRunIds = mergeDelegationRunIds(
                            del.dispatched_run_ids,
                            trustFlow.matchedRunIdsByDelegation[del.delegation_id],
                          );
                          const primaryProjection = selectActiveProjectionForDelegation(
                            delResolvedRunIds,
                            primaryRunId,
                            trustFlow.projectionsByRunId,
                          );
                          const delProjectReceipts = del.project_slug
                            ? trustFlow.receiptsByProject[del.project_slug] ?? []
                            : [];
                          const delLatestReceipt = matchLatestReceiptForRunIds(
                            delProjectReceipts,
                            del.dispatched_run_ids ?? [],
                            del.delegation_id,
                            {
                              heuristicRunIds: trustFlow.matchedRunIdsByDelegation[del.delegation_id],
                              minReceiptCreatedAt: del.created_at,
                              allowedSessionIds: chapterSessionIds,
                            },
                          );
                          const matchedReceipt =
                            receiptOwnership.receiptByDelegationId.get(del.delegation_id) ??
                            null;
                          const delHandoffVm = resolveHandoffExecutionViewModel({
                            delegation: del,
                            projection: primaryProjection,
                            latestReceipt: delLatestReceipt,
                            t,
                          });
                          const showDelegationHandoffCard =
                            !escalationOwnsHandoffCard.has(del.delegation_id) &&
                            isDelegationActivelyRunning(del) &&
                            delHandoffVm.isHermesFlow;
                          return (
                            <div
                              key={del.delegation_id}
                              className="ml-6 flex flex-col gap-2"
                            >
                            <div
                              className="zeus-delegation-capsule flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border/65 bg-card/75 px-3.5 py-2.5"
                              data-delegation-id={del.delegation_id}
                              data-status={del.status}
                            >
                              <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                                <div className="flex flex-wrap items-center gap-2">
                                  <StatusDot
                                    tone={tone}
                                    pulse={del.status === "running" || del.status === "dispatched"}
                                  />
                                  <span className="text-xs font-semibold text-foreground">
                                    {del.project_slug ||
                                      (del.kind === "general_scratch"
                                        ? t("临时任务")
                                        : t("项目委派"))}
                                  </span>
                                  <UiBadge
                                    size="sm"
                                    variant={
                                      tone === "ok"
                                        ? "success"
                                        : tone === "warn"
                                          ? "warning"
                                          : tone === "bad"
                                            ? "error"
                                            : "muted"
                                    }
                                  >
                                    {statusLabel}
                                  </UiBadge>
                                  {subtitleMeta.elapsed && (
                                    <span className="font-mono text-3xs text-muted-foreground tabular-nums">
                                      {subtitleMeta.elapsed}
                                    </span>
                                  )}
                                  {primaryRunId && (
                                    <span
                                      className="zeus-delegation-run-id truncate font-mono text-3xs text-muted-foreground/75"
                                      title={primaryRunId}
                                    >
                                      {primaryRunId}
                                    </span>
                                  )}
                                </div>
                                <div
                                  className="zeus-delegation-subtitle truncate text-xs text-muted-foreground"
                                  title={subtitleMeta.tooltip || subtitleMeta.subtitle}
                                >
                                  {subtitleMeta.subtitle}
                                </div>
                                {progress && (
                                  <div
                                    className="zeus-four-agent-progress mt-0.5 flex flex-wrap items-center gap-1.5"
                                    data-four-agent-progress="true"
                                    data-phase={progress.active_phase}
                                    data-run-id={progress.run_id}
                                    data-completed-count={completedRoleCount}
                                    data-running-count={runningRoleCount}
                                    aria-label={`${t("四角色对齐")} · ${t("{completed}/4 完成", { completed: completedRoleCount })}`}
                                  >
                                    {rolePills.map((pill) => (
                                      <span
                                        key={pill.role}
                                        className={cn(
                                          "zeus-role-pill inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-2xs font-medium",
                                          pill.state === "completed"
                                            ? "border-success/35 bg-success-surface/70 text-foreground"
                                            : pill.state === "running"
                                              ? "border-primary/40 bg-primary/10 text-foreground"
                                              : "border-border/75 bg-secondary/45 text-muted-foreground",
                                        )}
                                        data-four-agent-role={pill.role}
                                        data-role-status={pill.state}
                                      >
                                        {pill.state === "completed" ? (
                                          <Check
                                            className="size-2.5 shrink-0 text-success"
                                            aria-hidden="true"
                                          />
                                        ) : pill.state === "running" ? (
                                          <StatusDot tone="live" pulse className="size-1.5" />
                                        ) : (
                                          <span
                                            className="inline-block size-1.5 shrink-0 rounded-full bg-muted-foreground/45"
                                            aria-hidden="true"
                                          />
                                        )}
                                        <span>{t(pill.labelKey)}</span>
                                      </span>
                                    ))}
                                    {pendingDecisionCount > 0 && (
                                      <UiBadge
                                        variant="warning"
                                        size="sm"
                                        className="tabular-nums"
                                      >
                                        {t("{count} 项待拍板", { count: pendingDecisionCount })}
                                      </UiBadge>
                                    )}
                                  </div>
                                )}
                              </div>

                              {(progress || primaryRunId) && (
                                <div className="flex shrink-0 items-center gap-1.5">
                                  {progress ? (
                                    <>
                                      <Button
                                        type="button"
                                        variant="outline"
                                        size="xs"
                                        className="zeus-four-agent-debate-link"
                                        onClick={() => handleNavigateRun(progress.run_id, "design")}
                                      >
                                        <span>{primaryDebateLabel}</span>
                                      </Button>
                                      {primaryRunId && (
                                        <Button
                                          type="button"
                                          variant="ghost"
                                          size="xs"
                                          aria-label={t("查看拓扑详情 ↗")}
                                          title={t("查看拓扑详情 ↗")}
                                          onClick={() =>
                                            handleNavigateRun(primaryRunId, "topology")
                                          }
                                        >
                                          <span>{t("详情")}</span>
                                          <ArrowUpRight className="size-3" aria-hidden="true" />
                                        </Button>
                                      )}
                                    </>
                                  ) : (
                                    primaryRunId && (
                                      <>
                                        <Button
                                          type="button"
                                          variant="outline"
                                          size="xs"
                                          aria-label={t("查看拓扑详情 ↗")}
                                          title={t("查看拓扑详情 ↗")}
                                          onClick={() =>
                                            handleNavigateRun(primaryRunId, "topology")
                                          }
                                        >
                                          <span>{t("详情")}</span>
                                          <ArrowUpRight className="size-3" aria-hidden="true" />
                                        </Button>
                                        <Button
                                          type="button"
                                          variant="ghost"
                                          size="xs"
                                          aria-label={t("架构与评审 ↗")}
                                          title={t("架构与评审 ↗")}
                                          onClick={() => handleNavigateRun(primaryRunId, "design")}
                                        >
                                          <span>{t("评审")}</span>
                                          <ArrowUpRight className="size-3" aria-hidden="true" />
                                        </Button>
                                      </>
                                    )
                                  )}
                                </div>
                              )}
                            </div>
                            {showDelegationHandoffCard && (
                              <ZeusHandoffExecutionCard
                                delegation={del}
                                projection={primaryProjection}
                                latestReceipt={delLatestReceipt}
                                resolvedRunIds={delResolvedRunIds}
                                onOpenRun={handleNavigateRun}
                                onOpenRuns={(slug) =>
                                  onNavigate({ kind: "runs", projectSlug: slug })
                                }
                              />
                            )}
                            {matchedReceipt && (
                              <VerificationReceiptCard
                                receipt={matchedReceipt}
                                onOpenEvidenceBundle={setActiveEvidenceReceipt}
                              />
                            )}
                            </div>
                          );
                        }

                        const isActionableEsc =
                          item.data.scope === "user_inbox" &&
                          item.data.status === "awaiting_user";

                        if (isActionableEsc) {
                          const escDisplay = resolveEscalationDisplay(
                            item.data.question_summary,
                            item.data.raw_error,
                          );
                          const escStopLoss = isStopLossEscalation(item.data)
                            ? parseStopLossSummary(item.data)
                            : null;
                          const escHeadline =
                            item.data.pause_kind === "four_agent_spec_ruling" &&
                            item.data.spec_preview
                              ? resolveFourAgentHeadline(
                                  {
                                    headline: escDisplay.headline,
                                    goalSummary: item.data.spec_preview.goal_summary,
                                    projectSlug: item.data.project_slug,
                                    decisionForkCount:
                                      item.data.spec_preview.decision_forks?.length ?? 0,
                                  },
                                  t,
                                )
                              : escStopLoss
                                ? escStopLoss.failureSummary
                                  ? t("独立验货已触发 {max} 轮止损（已耗 {used}/{max} 轮）：{detail}", {
                                      used: escStopLoss.consumedRounds,
                                      max: escStopLoss.maxRounds,
                                      detail: escStopLoss.failureSummary,
                                    })
                                  : t("独立验货已触发 {max} 轮止损（已耗 {used}/{max} 轮），请裁决下一步", {
                                      used: escStopLoss.consumedRounds,
                                      max: escStopLoss.maxRounds,
                                    })
                                : escDisplay.headline;
                          const isFocusedInDock =
                            dockExpanded &&
                            activeDockEscalation?.escalation_id === item.data.escalation_id;
                          return (
                            <div
                              key={item.data.escalation_id}
                              className={cn(
                                "esc-timeline-anchor ml-0 grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2.5 gap-y-1.5 rounded-xl border px-3.5 py-2.5 text-xs transition-colors sm:ml-6 sm:flex sm:items-center sm:justify-between",
                                isFocusedInDock
                                  ? escStopLoss
                                    ? "border-error/45 bg-error-surface/45"
                                    : "border-warning/45 bg-warning-surface/45"
                                  : "border-border bg-card/90 hover:border-warning/40",
                              )}
                              data-escalation-id={item.data.escalation_id}
                              data-status={item.data.status}
                              data-dock-active={isFocusedInDock ? "true" : "false"}
                            >
                              <div className="flex min-w-0 items-center gap-1.5 sm:shrink-0">
                                <UiBadge
                                  variant={escStopLoss ? "error" : "warning"}
                                  size="sm"
                                  className="shrink-0"
                                >
                                  <Scale className="size-3" aria-hidden="true" />
                                  <span>
                                    {escStopLoss
                                      ? t("验证止损 · 已耗 {used}/{max} 轮", {
                                          used: escStopLoss.consumedRounds,
                                          max: escStopLoss.maxRounds,
                                        })
                                      : t("待裁决")}
                                  </span>
                                </UiBadge>
                                {item.data.project_slug && (
                                  <UiBadge variant="secondary" size="sm" className="shrink-0 font-mono">
                                    {item.data.project_slug}
                                  </UiBadge>
                                )}
                              </div>
                              <span className="col-span-2 min-w-0 break-words [overflow-wrap:anywhere] font-medium leading-relaxed text-foreground sm:order-2 sm:col-span-1 sm:flex-1">
                                <InlineCodeText text={escHeadline} />
                              </span>
                              <div className="col-start-2 row-start-1 shrink-0 sm:order-3">
                                {isFocusedInDock ? (
                                  <span className="text-2xs font-medium text-warning-foreground">
                                    {t("已在下方裁决台展开")}
                                  </span>
                                ) : (
                                  <Button
                                    type="button"
                                    variant="outline"
                                    size="xs"
                                    className="esc-anchor-open"
                                    onClick={() => focusEscalationDock(item.data.escalation_id)}
                                  >
                                    {t("在下方裁决台处理")}
                                  </Button>
                                )}
                              </div>
                            </div>
                          );
                        }

                        const linkedDelegation = item.data.delegation_id
                          ? (chapter.delegations ?? []).find(
                              (d) => d.delegation_id === item.data.delegation_id,
                            ) ?? null
                          : null;
                        const delegationHasNewerPending = Boolean(
                          item.data.delegation_id &&
                            (chapter.escalations ?? []).some(
                              (other) =>
                                other.delegation_id === item.data.delegation_id &&
                                other.escalation_id !== item.data.escalation_id &&
                                other.status === "awaiting_user",
                            ),
                        );
                        const latestResolvedForDelegationId = item.data.delegation_id
                          ? [...(chapter.escalations ?? [])]
                              .reverse()
                              .find(
                                (other) =>
                                  other.delegation_id === item.data.delegation_id &&
                                  (other.status === "user_resolved" ||
                                    other.status === "applied"),
                              )?.escalation_id ?? null
                          : null;
                        const showLiveProgressStrip =
                          (item.data.status === "user_resolved" ||
                            item.data.status === "applied") &&
                          item.data.escalation_id === latestResolvedForDelegationId &&
                          isDelegationActivelyRunning(linkedDelegation) &&
                          !delegationHasNewerPending;

                        const linkedResolvedRunIds = mergeDelegationRunIds(
                          linkedDelegation?.dispatched_run_ids,
                          linkedDelegation
                            ? trustFlow.matchedRunIdsByDelegation[
                                linkedDelegation.delegation_id
                              ]
                            : undefined,
                        );
                        const escProjection = selectActiveProjectionForDelegation(
                          linkedResolvedRunIds,
                          item.data.run_id,
                          trustFlow.projectionsByRunId,
                        );
                        const escProjectSlug =
                          item.data.project_slug ||
                          linkedDelegation?.project_slug ||
                          null;
                        const escProjectReceipts = escProjectSlug
                          ? trustFlow.receiptsByProject[escProjectSlug] ?? []
                          : [];
                        const escExplicitRunIds = [
                          ...(linkedDelegation?.dispatched_run_ids ?? []),
                          ...(item.data.run_id ? [item.data.run_id] : []),
                        ];
                        const escLatestReceipt = matchLatestReceiptForRunIds(
                          escProjectReceipts,
                          escExplicitRunIds,
                          linkedDelegation?.delegation_id ?? item.data.delegation_id,
                          {
                            heuristicRunIds: linkedDelegation
                              ? trustFlow.matchedRunIdsByDelegation[linkedDelegation.delegation_id]
                              : undefined,
                            minReceiptCreatedAt:
                              linkedDelegation?.created_at ?? item.data.created_at,
                            allowedSessionIds: chapterSessionIds,
                          },
                        );
                        const escOwnedReceipt =
                          receiptOwnership.receiptByEscalationId.get(
                            item.data.escalation_id,
                          ) ?? null;
                        const escHandoffVm = resolveHandoffExecutionViewModel({
                          delegation: linkedDelegation,
                          escalation: item.data,
                          projection: escProjection,
                          latestReceipt: escLatestReceipt,
                          t,
                        });
                        const showEscReceiptInline = escOwnedReceipt !== null;

                        return (
                          <div
                            key={item.data.escalation_id}
                            className="ml-0 flex flex-col gap-2 sm:ml-6"
                          >
                            <EscalationRulingCard
                              escalation={item.data}
                              onResolved={handleEscalationResolved}
                              onConflictRefresh={handleEscalationResolved}
                              onNavigateRun={handleNavigateRun}
                              onOpenNyxDoc={handleOpenNyxRef}
                              onDiscussInChat={handleDiscussEscalationInChat}
                            />
                            {showLiveProgressStrip &&
                              (escHandoffVm.isHermesFlow ? (
                                <ZeusHandoffExecutionCard
                                  delegation={linkedDelegation}
                                  escalation={item.data}
                                  projection={escProjection}
                                  latestReceipt={escLatestReceipt}
                                  resolvedRunIds={linkedResolvedRunIds}
                                  onOpenRun={handleNavigateRun}
                                  onOpenRuns={(slug) =>
                                    onNavigate({ kind: "runs", projectSlug: slug })
                                  }
                                />
                              ) : (
                                <EscalationLiveProgressStrip
                                  delegation={linkedDelegation}
                                  escalation={item.data}
                                />
                              ))}
                            {showEscReceiptInline && escOwnedReceipt && (
                              <VerificationReceiptCard
                                receipt={escOwnedReceipt}
                                onOpenEvidenceBundle={setActiveEvidenceReceipt}
                              />
                            )}
                          </div>
                        );
                      })}

                      {(chapterDeliveryReceipts.length > 0 || chapterUnattached.length > 0) && (
                        <div
                          className="ml-0 flex flex-col gap-2.5 sm:ml-6"
                          data-receipt-slot={
                            chapterDeliveryReceipts.length > 0 ? "delivery-turn" : "unattached"
                          }
                        >
                          {chapterDeliveryReceipts.map((receipt) => (
                            <VerificationReceiptCard
                              key={receipt.receipt_id}
                              receipt={receipt}
                              onOpenEvidenceBundle={setActiveEvidenceReceipt}
                            />
                          ))}
                          {chapterUnattached.map((receipt) => (
                            <VerificationReceiptCard
                              key={receipt.receipt_id}
                              receipt={receipt}
                              onOpenEvidenceBundle={setActiveEvidenceReceipt}
                            />
                          ))}
                        </div>
                      )}
                    </section>
                  );
                });
                })()}

                {isTurnRunning && (
                  <div
                    id="zeus-running-status"
                    className="ml-6 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/80 bg-card/80 px-3.5 py-2.5 text-xs text-muted-foreground"
                    role="status"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <StatusDot tone="live" pulse />
                      <span>
                        {activeTurn?.cancel_requested
                          ? t("正在安全中断当前回合…")
                          : t("Zeus 正在思考并调用控制工具…")}
                      </span>
                      {isActiveTurnRunning && !activeTurn?.cancel_requested && (
                        <span className="inline-flex items-center rounded-full border border-border/70 bg-secondary/60 px-2 py-0.5 font-mono text-3xs text-muted-foreground">
                          {activeTurn?.supports_steer ? t("即时注入") : t("可中断续发")}
                        </span>
                      )}
                      {(activeTurn?.steer_count ?? 0) > 0 && (
                        <span className="inline-flex items-center rounded-full border border-primary/30 bg-primary/[0.06] px-2 py-0.5 font-mono text-3xs text-primary">
                          {t("已插话 {count} 次", { count: activeTurn?.steer_count ?? 0 })}
                        </span>
                      )}
                    </div>
                    {activeTurn?.resolved_project_slug && (
                      <button
                        type="button"
                        onClick={() =>
                          openProjectRail(activeTurn.resolved_project_slug!, {
                            source: activeTurn.routing_source,
                            reason: activeTurn.routing_reason,
                            autoPulled: false,
                          })
                        }
                        className="inline-flex cursor-pointer items-center gap-1 rounded-full border border-primary/35 bg-primary/[0.06] px-2.5 py-0.5 font-mono text-3xs text-primary hover:bg-primary/10"
                      >
                        <FolderGit2 className="size-3" />
                        <span>
                          {t("已判定归属")} #{activeTurn.resolved_project_slug}
                        </span>
                      </button>
                    )}
                  </div>
                )}

                {queuedForThread.length > 0 && (
                  <div
                    id="zeus-queued-list"
                    className="flex flex-col items-end gap-2"
                    aria-label={t("排队待发")}
                  >
                    {queuedForThread.map((item) => (
                      <div
                        key={item.queue_id}
                        data-queued-id={item.queue_id}
                        data-queued-mode={item.mode}
                        className="zeus-queued-bubble max-w-[82%] rounded-2xl rounded-br-sm border border-dashed border-border bg-secondary/50 px-3.5 py-2.5 text-sm text-foreground/90"
                      >
                        <div className="mb-1 flex items-center justify-end gap-1.5">
                          <span
                            className={cn(
                              "inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-3xs",
                              item.mode === "steer"
                                ? "border border-primary/35 bg-primary/10 text-primary"
                                : "border border-border/80 bg-background/70 text-muted-foreground",
                            )}
                          >
                            <Clock className="size-2.5" />
                            <span>
                              {item.mode === "steer" ? t("中断续发") : t("排队待发")}
                            </span>
                          </span>
                        </div>
                        {(item.attachments?.length ?? 0) > 0 && (
                          <div className={cn("flex flex-wrap gap-1.5", item.message.trim() && "mb-1.5")}>
                            {item.attachments!.map((att) => (
                              <button
                                key={att.attachment_id}
                                type="button"
                                onClick={() =>
                                  setLightboxAttachment({
                                    url: att.url,
                                    name: att.name,
                                    mimeType: att.mime_type,
                                    sizeBytes: att.size_bytes,
                                  })
                                }
                                className="cursor-zoom-in overflow-hidden rounded-lg border border-border/70 bg-background/60"
                              >
                                <img
                                  src={att.url}
                                  alt={att.name}
                                  loading="lazy"
                                  className="size-16 object-cover"
                                />
                              </button>
                            ))}
                          </div>
                        )}
                        {item.message.trim() && (
                          <p className="whitespace-pre-wrap break-words leading-relaxed">
                            {item.message}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {activeTurn?.status === "cancelled" &&
                  !isActiveTurnRunning &&
                  queuedForThread.length === 0 && (
                    <div
                      id="zeus-cancelled-banner"
                      className="ml-6 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/80 bg-secondary/45 px-3.5 py-2.5 text-xs text-muted-foreground"
                      role="status"
                    >
                      <span>{t("当前回合已中断")}</span>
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

                {activeTurn?.status === "failed" && (
                  <div
                    className="zeus-error-banner ml-6 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-error/30 bg-error-surface px-3.5 py-2.5 text-xs text-error-foreground"
                    role="alert"
                  >
                    <div className="flex min-w-0 items-center gap-2">
                      <AlertCircle className="size-3.5 shrink-0" />
                      <span>
                        <strong>{t("回合执行失败")}：</strong>
                        {activeTurn.error || t("发送消息给 Zeus 失败")}
                      </span>
                    </div>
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

                <div ref={endRef} />
              </div>
            </div>

            {showScrollToEnd && slashSuggestions.length === 0 && mentionSuggestions.length === 0 && (
              <button
                type="button"
                id="zeus-scroll-to-end"
                data-scroll-to-end="true"
                data-dock-anchored={hasVisibleDock ? "corner" : "center"}
                aria-label={t("回到底部")}
                title={t("回到底部")}
                onClick={() => scrollToTimelineEnd("smooth")}
                className={cn(
                  "absolute z-20 inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-border/90 bg-card/95 px-3 py-1.5 text-xs font-medium text-foreground shadow-popover backdrop-blur-xs transition-[transform,background-color] duration-150 ease-[var(--ease-drawer)] hover:bg-accent active:scale-[0.97]",
                  hasVisibleDock
                    ? "right-5 bottom-4 sm:right-6"
                    : "bottom-3 left-1/2 -translate-x-1/2",
                )}
              >
                <ArrowDown className="size-3.5 text-primary" aria-hidden="true" />
                <span>{t("回到底部")}</span>
              </button>
            )}
            </div>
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
                      hasVisibleDock ? "pt-3" : "pt-2",
                    ),
              )}
            >
              <div
                className={cn(
                  "mx-auto flex w-full max-w-[var(--chat-content-max-width)] flex-col",
                  isEmptyState ? "items-center gap-2.5" : "gap-2",
                )}
              >
                {dockPendingEscalations.length > 0 && (
                  <div ref={dockContainerRef} className="w-full">
                    <ComposerEscalationDock
                      escalations={dockPendingEscalations}
                      activeEscalationId={activeDockEscalation?.escalation_id ?? null}
                      currentThreadId={targetThreadId}
                      expanded={dockExpanded}
                      highlighted={dockHighlighted}
                      onToggleExpanded={setDockExpandedOverride}
                      onSelectEscalationId={setActiveDockEscalationId}
                      onResolved={handleEscalationResolved}
                      onConflictRefresh={handleEscalationResolved}
                      onNavigateRun={handleNavigateRun}
                      onOpenNyxDoc={handleOpenNyxRef}
                      onJumpToThread={(tid) => onNavigate({ kind: "zeus", threadId: tid })}
                      onDiscussInChat={handleDiscussEscalationInChat}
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
                {composerBox}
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

          {projectRailSlug && (
            <ProjectContextRail
              projectSlug={projectRailSlug}
              expanded={projectRailExpanded}
              onToggleExpanded={handleToggleProjectRailExpanded}
              routingSource={projectRailMeta?.source}
              routingReason={projectRailMeta?.reason}
              autoPulled={projectRailMeta?.autoPulled}
              refreshKey={projectRailRefresh}
              onCollapse={handleCollapseProjectRail}
              onClose={handleDismissProjectRail}
              onFocusMessage={handleFocusRailMessage}
              onOpenRuns={(slug) => onNavigate({ kind: "runs", projectSlug: slug })}
              onContinueProject={(slug) => insertProjectMention(slug)}
              onAliasesUpdated={() => {
                setProjectRailRefresh((n) => n + 1);
              }}
            />
          )}
          </div>
        )}
      </div>

      {previewPastedText && (
        <div
          id="zeus-pasted-text-preview"
          role="dialog"
          aria-modal="true"
          aria-label={previewPastedText.name}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-xs"
          onClick={() => setPreviewPastedText(null)}
        >
          <div
            className="relative flex max-h-[86vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-border bg-card shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-3 border-b border-border/70 px-4 py-2.5 text-xs">
              <div className="flex min-w-0 items-center gap-2">
                <FileText className="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                <span className="truncate font-mono font-medium text-foreground">
                  {previewPastedText.name}
                </span>
                <span className="shrink-0 font-mono text-3xs text-muted-foreground">
                  {formatPastedByteSize(previewPastedText.byteSize)} ·{" "}
                  {t("{chars} 字符 · {lines} 行", {
                    chars: previewPastedText.charCount.toLocaleString(),
                    lines: previewPastedText.lineCount.toLocaleString(),
                  })}
                </span>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <button
                  type="button"
                  onClick={async () => {
                    const ok = await copyTextToClipboard(previewPastedText.content);
                    if (ok) {
                      setPreviewCopied(true);
                      window.setTimeout(() => setPreviewCopied(false), 1600);
                    }
                  }}
                  className="inline-flex cursor-pointer items-center gap-1 rounded-lg border border-border px-2 py-1 text-2xs font-medium text-foreground transition-colors hover:bg-accent active:scale-[0.97]"
                >
                  {previewCopied ? (
                    <>
                      <Check className="size-3 text-success-foreground" aria-hidden="true" />
                      <span>{t("已复制")}</span>
                    </>
                  ) : (
                    <>
                      <Copy className="size-3" aria-hidden="true" />
                      <span>{t("复制全部")}</span>
                    </>
                  )}
                </button>
                <button
                  type="button"
                  aria-label={t("关闭预览")}
                  onClick={() => setPreviewPastedText(null)}
                  className="inline-flex size-7 cursor-pointer items-center justify-center rounded-lg border border-border text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              </div>
            </div>
            <div className="flex-1 overflow-auto bg-background/70 p-4">
              <pre className="m-0 whitespace-pre-wrap break-all font-mono text-xs leading-relaxed text-foreground">
                {previewPastedText.content.length > PASTED_TEXT_PREVIEW_CHAR_LIMIT
                  ? `${previewPastedText.content.slice(0, PASTED_TEXT_PREVIEW_CHAR_LIMIT)}\n…`
                  : previewPastedText.content}
              </pre>
            </div>
          </div>
        </div>
      )}

      {lightboxAttachment && (
        <div
          id="zeus-image-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label={lightboxAttachment.name}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-xs"
          onClick={() => setLightboxAttachment(null)}
        >
          <div
            className="relative flex max-h-[92vh] max-w-[92vw] flex-col overflow-hidden rounded-2xl border border-border bg-card shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-4 border-b border-border/70 px-4 py-2.5 text-xs">
              <div className="flex min-w-0 items-center gap-2">
                <span className="truncate font-medium text-foreground">
                  {lightboxAttachment.name}
                </span>
                {lightboxAttachment.sizeBytes ? (
                  <span className="shrink-0 font-mono text-3xs text-muted-foreground">
                    {formatAttachmentBytes(lightboxAttachment.sizeBytes)}
                  </span>
                ) : null}
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <a
                  href={lightboxAttachment.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 rounded-lg border border-border px-2 py-1 text-2xs font-medium text-foreground transition-colors hover:bg-accent"
                >
                  <ExternalLink className="size-3" />
                  <span>{t("在新标签页打开原图")}</span>
                </a>
                <button
                  type="button"
                  aria-label={t("关闭预览")}
                  onClick={() => setLightboxAttachment(null)}
                  className="inline-flex size-7 cursor-pointer items-center justify-center rounded-lg border border-border text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              </div>
            </div>
            <div className="flex items-center justify-center overflow-auto bg-background/80 p-4">
              <img
                src={lightboxAttachment.url}
                alt={lightboxAttachment.name}
                className="max-h-[78vh] max-w-[86vw] rounded-lg object-contain"
              />
            </div>
          </div>
        </div>
      )}
      <CommandPalette
        open={commandPaletteOpen}
        onClose={() => setCommandPaletteOpen(false)}
        commands={commandPaletteCommands}
      />

      <ShortcutsDialog
        open={shortcutsOpen}
        onClose={() => setShortcutsOpen(false)}
        onOpenSettings={() => onNavigate({ kind: "settings" })}
      />

      <VerificationEvidenceModal
        receipt={activeEvidenceReceipt}
        onClose={() => setActiveEvidenceReceipt(null)}
      />
    </div>
  );
}

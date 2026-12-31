import { useCallback, useEffect, useRef, useState } from "react";

import { runZeusSideChat, type ZeusSideChatMessage } from "../../api/zeusClient";
import { useI18n } from "../../i18n";
import { buildSideChatPromoteText } from "../../lib/citation";

export interface SideChatEntry {
  id: string;
  role: "user" | "assistant";
  content: string;
  model?: string | null;
  createdAt: string;
}

export interface SideChatQuoteContext {
  excerpt: string;
  messageId?: string | null;
}

interface PersistedSideChatState {
  messages: SideChatEntry[];
  draft: string;
  quotedContext: SideChatQuoteContext | null;
  pendingIdempotencyKey: string | null;
}

export interface UseSideChatArgs {
  projectSlug: string | null;
  runId?: string | null;
}

export interface UseSideChatResult {
  messages: SideChatEntry[];
  draft: string;
  quotedContext: SideChatQuoteContext | null;
  sending: boolean;
  error: string | null;
  pendingIdempotencyKey: string | null;
  canRetry: boolean;
  setDraft: (value: string) => void;
  sendMessage: (overrideText?: string) => Promise<void>;
  retryLastTurn: () => Promise<void>;
  clearChat: () => void;
  seedQuote: (quote: SideChatQuoteContext) => void;
  clearQuote: () => void;
  abort: () => void;
  buildPromoteDraft: () => string;
}

const STORAGE_KEY = "olympus.sidechat.v1";

function createLocalId(prefix: string): string {
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

function readPersistedSideChat(): PersistedSideChatState {
  const empty: PersistedSideChatState = {
    messages: [],
    draft: "",
    quotedContext: null,
    pendingIdempotencyKey: null,
  };
  if (typeof window === "undefined") return empty;
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return empty;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return empty;
    const obj = parsed as Record<string, unknown>;
    const rawMessages = Array.isArray(obj.messages) ? obj.messages : [];
    const messages: SideChatEntry[] = rawMessages
      .filter((item): item is SideChatEntry => {
        if (!item || typeof item !== "object") return false;
        const m = item as Record<string, unknown>;
        return (
          typeof m.id === "string" &&
          (m.role === "user" || m.role === "assistant") &&
          typeof m.content === "string" &&
          typeof m.createdAt === "string"
        );
      })
      .slice(-40);
    const draft = typeof obj.draft === "string" ? obj.draft : "";
    let quotedContext: SideChatQuoteContext | null = null;
    if (obj.quotedContext && typeof obj.quotedContext === "object") {
      const q = obj.quotedContext as Record<string, unknown>;
      if (typeof q.excerpt === "string" && q.excerpt.trim()) {
        quotedContext = {
          excerpt: q.excerpt,
          messageId: typeof q.messageId === "string" ? q.messageId : null,
        };
      }
    }
    const pendingIdempotencyKey =
      typeof obj.pendingIdempotencyKey === "string" && obj.pendingIdempotencyKey.trim()
        ? obj.pendingIdempotencyKey
        : null;
    return { messages, draft, quotedContext, pendingIdempotencyKey };
  } catch {
    return empty;
  }
}

function writePersistedSideChat(state: PersistedSideChatState): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    // ignore storage quota/privacy mode failures
  }
}

export function useSideChat({ projectSlug, runId }: UseSideChatArgs): UseSideChatResult {
  const { locale, t } = useI18n();
  const initialRef = useRef<PersistedSideChatState | null>(null);
  if (initialRef.current === null) {
    initialRef.current = readPersistedSideChat();
  }

  const [messages, setMessages] = useState<SideChatEntry[]>(initialRef.current.messages);
  const [draft, setDraft] = useState<string>(initialRef.current.draft);
  const [quotedContext, setQuotedContext] = useState<SideChatQuoteContext | null>(
    initialRef.current.quotedContext,
  );
  const [pendingIdempotencyKey, setPendingIdempotencyKey] = useState<string | null>(
    initialRef.current.pendingIdempotencyKey,
  );
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const messagesRef = useRef<SideChatEntry[]>(messages);
  const draftRef = useRef<string>(draft);
  const quotedRef = useRef<SideChatQuoteContext | null>(quotedContext);
  const pendingKeyRef = useRef<string | null>(pendingIdempotencyKey);
  const abortControllerRef = useRef<AbortController | null>(null);

  messagesRef.current = messages;
  draftRef.current = draft;
  quotedRef.current = quotedContext;
  pendingKeyRef.current = pendingIdempotencyKey;

  useEffect(() => {
    writePersistedSideChat({
      messages,
      draft,
      quotedContext,
      pendingIdempotencyKey,
    });
  }, [messages, draft, quotedContext, pendingIdempotencyKey]);

  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  const abort = useCallback(() => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    setSending(false);
  }, []);

  const executeTurn = useCallback(
    async (turnMessages: SideChatEntry[], idempotencyKey: string) => {
      abortControllerRef.current?.abort();
      const controller = new AbortController();
      abortControllerRef.current = controller;

      setSending(true);
      setError(null);
      setPendingIdempotencyKey(idempotencyKey);

      const apiMessages: ZeusSideChatMessage[] = turnMessages.map((entry) => ({
        role: entry.role,
        content: entry.content,
      }));
      const activeQuote = quotedRef.current;

      try {
        const res = await runZeusSideChat(
          {
            messages: apiMessages,
            project_slug: projectSlug ?? null,
            run_id: runId ?? null,
            quoted_excerpt: activeQuote?.excerpt ?? null,
            quoted_message_id: activeQuote?.messageId ?? null,
            idempotency_key: idempotencyKey,
            locale,
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;

        const assistantEntry: SideChatEntry = {
          id: createLocalId("sc-a"),
          role: "assistant",
          content: res.reply,
          model: res.model ?? null,
          createdAt: new Date().toISOString(),
        };
        setMessages((prev) => [...prev, assistantEntry]);
        setPendingIdempotencyKey(null);
        setError(null);
      } catch (err) {
        if (controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : t("Side Chat 追问失败"));
      } finally {
        if (abortControllerRef.current === controller) {
          abortControllerRef.current = null;
        }
        setSending(false);
      }
    },
    [locale, projectSlug, runId, t],
  );

  const sendMessage = useCallback(
    async (overrideText?: string) => {
      if (sending) return;
      const raw = overrideText ?? draftRef.current;
      const text = raw.trim();
      if (!text) return;

      const currentMessages = messagesRef.current;
      const last = currentMessages[currentMessages.length - 1];
      const isRetryingSamePendingTurn =
        Boolean(pendingKeyRef.current) &&
        last?.role === "user" &&
        last.content.trim() === text;

      const nextKey = isRetryingSamePendingTurn
        ? pendingKeyRef.current!
        : createLocalId("sidechat");

      let nextMessages = currentMessages;
      if (!isRetryingSamePendingTurn) {
        const userEntry: SideChatEntry = {
          id: createLocalId("sc-u"),
          role: "user",
          content: text,
          createdAt: new Date().toISOString(),
        };
        nextMessages = [...currentMessages, userEntry];
        setMessages(nextMessages);
      }

      if (overrideText === undefined) {
        setDraft("");
      }

      await executeTurn(nextMessages, nextKey);
    },
    [executeTurn, sending],
  );

  const retryLastTurn = useCallback(async () => {
    if (sending) return;
    const currentMessages = messagesRef.current;
    if (currentMessages.length === 0) return;
    const last = currentMessages[currentMessages.length - 1];
    if (last.role !== "user") return;
    const key = pendingKeyRef.current ?? createLocalId("sidechat");
    await executeTurn(currentMessages, key);
  }, [executeTurn, sending]);

  const clearChat = useCallback(() => {
    abort();
    setMessages([]);
    setDraft("");
    setQuotedContext(null);
    setPendingIdempotencyKey(null);
    setError(null);
  }, [abort]);

  const seedQuote = useCallback((quote: SideChatQuoteContext) => {
    const cleaned = quote.excerpt.trim();
    if (!cleaned) return;
    setQuotedContext({
      excerpt: cleaned.slice(0, 600),
      messageId: quote.messageId ?? null,
    });
    setError(null);
  }, []);

  const clearQuote = useCallback(() => {
    setQuotedContext(null);
  }, []);

  const buildPromoteDraft = useCallback(() => {
    const turns = messagesRef.current.map((m) => ({ role: m.role, content: m.content }));
    const trimmedDraft = draftRef.current.trim();
    if (turns.length === 0 && trimmedDraft) {
      turns.push({ role: "user", content: trimmedDraft });
    }
    return buildSideChatPromoteText(turns, quotedRef.current?.excerpt ?? null);
  }, []);

  const canRetry =
    !sending &&
    Boolean(error) &&
    messages.length > 0 &&
    messages[messages.length - 1]?.role === "user";

  return {
    messages,
    draft,
    quotedContext,
    sending,
    error,
    pendingIdempotencyKey,
    canRetry,
    setDraft,
    sendMessage,
    retryLastTurn,
    clearChat,
    seedQuote,
    clearQuote,
    abort,
    buildPromoteDraft,
  };
}

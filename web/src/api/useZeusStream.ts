import { useEffect, useRef } from "react";

import {
  listEscalations,
  listZeusProjects,
  listZeusThreads,
  zeusStreamUrl,
  type ZeusStreamSnapshot,
} from "./zeusClient";

export interface ZeusStreamHandlers {
  apply: (snapshot: ZeusStreamSnapshot) => void;
  onStatus?: (status: "connecting" | "live" | "reconnecting") => void;
}

export interface ZeusStreamOptions {
  enabled: boolean;
  sse: boolean;
  reconnectDelayMs?: number;
}

async function fetchFallbackSnapshot(): Promise<ZeusStreamSnapshot> {
  const [threadsRes, projectsRes, escalationsRes] = await Promise.all([
    listZeusThreads(),
    listZeusProjects(),
    listEscalations({ scope: "user_inbox", status: "awaiting_user" }),
  ]);
  const runningDelegationCount = projectsRes.projects.reduce(
    (sum, p) => sum + (p.active_delegation_count || 0),
    0,
  );
  return {
    ok: true,
    threads: threadsRes.threads,
    projects: projectsRes.projects,
    pending_escalations: escalationsRes.escalations,
    pending_escalation_count: escalationsRes.pending_user_count,
    running_delegation_count: runningDelegationCount,
    active_turns: [],
  };
}

export function openZeusStream(
  handlers: ZeusStreamHandlers,
  options: Omit<ZeusStreamOptions, "enabled">,
): () => void {
  let disposed = false;
  let source: EventSource | null = null;
  let timer: number | null = null;
  const delay = options.reconnectDelayMs ?? 1500;

  const scheduleReconnect = (): void => {
    source?.close();
    source = null;
    if (timer !== null || disposed) return;
    handlers.onStatus?.("reconnecting");
    timer = window.setTimeout(() => {
      timer = null;
      if (!disposed) void syncAndConnect();
    }, delay);
  };

  const connect = (): void => {
    if (disposed || typeof EventSource === "undefined" || !options.sse) return;
    const stream = new EventSource(zeusStreamUrl());
    source = stream;
    const isCurrent = (): boolean => !disposed && source === stream;

    stream.addEventListener("zeus", (event: MessageEvent<string>) => {
      if (!isCurrent()) return;
      let parsed: unknown;
      try {
        parsed = JSON.parse(event.data);
      } catch {
        return;
      }
      if (!parsed || typeof parsed !== "object") return;
      const frame = parsed as Partial<ZeusStreamSnapshot>;
      if (!frame.ok || !Array.isArray(frame.threads) || !Array.isArray(frame.projects)) {
        return;
      }
      handlers.onStatus?.("live");
      handlers.apply(frame as ZeusStreamSnapshot);
    });

    stream.addEventListener("error", () => {
      if (isCurrent()) scheduleReconnect();
    });
  };

  async function syncAndConnect(): Promise<void> {
    try {
      const snapshot = await fetchFallbackSnapshot();
      if (disposed) return;
      handlers.apply(snapshot);
    } catch {
      if (!disposed && options.sse) scheduleReconnect();
      return;
    }
    if (options.sse) {
      connect();
    } else {
      handlers.onStatus?.("live");
    }
  }

  const onOffline = (): void => {
    if (source) scheduleReconnect();
  };

  window.addEventListener("offline", onOffline);
  handlers.onStatus?.("connecting");
  if (options.sse && typeof EventSource !== "undefined") {
    queueMicrotask(() => {
      if (!disposed) connect();
    });
  } else {
    void syncAndConnect();
  }

  return () => {
    disposed = true;
    window.removeEventListener("offline", onOffline);
    source?.close();
    source = null;
    if (timer !== null) window.clearTimeout(timer);
  };
}

export function useZeusStream(
  handlers: ZeusStreamHandlers,
  options: ZeusStreamOptions,
): void {
  const latest = useRef(handlers);
  latest.current = handlers;
  const { enabled, sse, reconnectDelayMs } = options;

  useEffect(() => {
    if (!enabled) return;
    return openZeusStream(
      {
        apply: (snapshot) => latest.current.apply(snapshot),
        onStatus: (status) => latest.current.onStatus?.(status),
      },
      { sse, reconnectDelayMs },
    );
  }, [enabled, sse, reconnectDelayMs]);
}

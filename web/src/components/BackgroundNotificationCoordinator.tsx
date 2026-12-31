/*
 * Renderless coordinator that observes Zeus stream snapshots for background
 * completion/failure/escalation transitions and delivers restrained Web
 * Notifications + subtle WebAudio chimes only while the tab is unfocused/hidden.
 *
 * Mounted at top-level in App.tsx so background notifications stay active across
 * L1 (Zeus) <-> L2 (Run Detail / Runs Index) routes without causing App re-renders
 * on every SSE frame.
 *
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * apps/web/src/components/ThreadNotificationCoordinator.tsx.
 */
import { useEffect, useRef, useState } from "react";

import { useZeusStream } from "../api/useZeusStream";
import type { ZeusDelegationView, ZeusStreamSnapshot } from "../api/zeusClient";
import { useT } from "../i18n";
import {
  classifyRunCompletionUnreadAction,
  createBackgroundNotificationTracker,
  shouldDeliverBackgroundAlert,
  type BackgroundNotificationEvent,
  type TrackedRunSnapshot,
} from "../lib/backgroundNotifications";
import { playGentleNotificationChime, unlockNotificationAudio } from "../lib/notificationAudio";
import { usePreferences } from "../state/preferences";
import type { AppRoute } from "../state/routes";

interface ZeusFeedPayload {
  readonly snapshot: ZeusStreamSnapshot | null;
  readonly extraDelegations?: readonly ZeusDelegationView[];
}

let latestFeedPayload: ZeusFeedPayload = { snapshot: null };
const feedListeners = new Set<(payload: ZeusFeedPayload) => void>();

/**
 * Push ZeusShell's live stream snapshot into the top-level BackgroundNotificationCoordinator
 * without triggering React re-renders in App.tsx.
 */
export function publishZeusNotificationFeed(
  snapshot: ZeusStreamSnapshot | null,
  extraDelegations?: readonly ZeusDelegationView[],
): void {
  if (!snapshot) return;
  latestFeedPayload = { snapshot, extraDelegations };
  for (const listener of feedListeners) {
    listener(latestFeedPayload);
  }
}

export interface BackgroundNotificationCoordinatorProps {
  /** True while ZeusShell owns the active SSE stream; false on L2 /runs routes. */
  isZeusWorkspace: boolean;
  /** Currently viewed L2 run ID when on `/runs/<runId>/topology`, else null. */
  activeRunId?: string | null;
  sse: boolean;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onFocusEscalationDock?: () => void;
  onUnreadRunDetected?: (runId: string) => void;
  onMarkRunVisited?: (runId: string, updatedAt?: string) => void;
}

export function BackgroundNotificationCoordinator({
  isZeusWorkspace,
  activeRunId = null,
  sse,
  onNavigate,
  onFocusEscalationDock,
  onUnreadRunDetected,
  onMarkRunVisited,
}: BackgroundNotificationCoordinatorProps) {
  const t = useT();
  const prefs = usePreferences();
  const [feed, setFeed] = useState<ZeusFeedPayload>(() => latestFeedPayload);
  const trackerRef = useRef(createBackgroundNotificationTracker());
  const openNotificationsRef = useRef<Set<Notification>>(new Set());
  const activeRunIdRef = useRef<string | null>(activeRunId);
  activeRunIdRef.current = activeRunId;

  const callbacksRef = useRef({
    onNavigate,
    onFocusEscalationDock,
    onUnreadRunDetected,
    onMarkRunVisited,
    t,
  });
  callbacksRef.current = {
    onNavigate,
    onFocusEscalationDock,
    onUnreadRunDetected,
    onMarkRunVisited,
    t,
  };

  const prefsRef = useRef(prefs);
  prefsRef.current = prefs;

  // Receive snapshots pushed by ZeusShell without re-rendering App.tsx.
  useEffect(() => {
    const onFeed = (payload: ZeusFeedPayload) => setFeed(payload);
    feedListeners.add(onFeed);
    if (latestFeedPayload.snapshot) {
      setFeed(latestFeedPayload);
    }
    return () => {
      feedListeners.delete(onFeed);
    };
  }, []);

  // Keep a single lightweight Zeus stream alive while viewing L2 (/runs or /runs/:id)
  // so background completions and approval requests still notify.
  useZeusStream(
    {
      apply: (snapshot) => {
        latestFeedPayload = { snapshot, extraDelegations: undefined };
        setFeed(latestFeedPayload);
      },
    },
    { enabled: !isZeusWorkspace, sse },
  );

  useEffect(() => {
    return unlockNotificationAudio();
  }, []);

  // Dismiss stale OS notifications once the user returns to this tab.
  useEffect(() => {
    if (typeof window === "undefined" || typeof document === "undefined") return;
    const clearOpenNotifications = () => {
      if (document.visibilityState === "visible" && document.hasFocus()) {
        for (const notification of openNotificationsRef.current) {
          try {
            notification.close();
          } catch {
            // Ignore closed notification handles.
          }
        }
        openNotificationsRef.current.clear();
      }
    };
    window.addEventListener("focus", clearOpenNotifications);
    document.addEventListener("visibilitychange", clearOpenNotifications);
    return () => {
      window.removeEventListener("focus", clearOpenNotifications);
      document.removeEventListener("visibilitychange", clearOpenNotifications);
      for (const notification of openNotificationsRef.current) {
        try {
          notification.close();
        } catch {
          // Ignore closed notification handles.
        }
      }
      openNotificationsRef.current.clear();
    };
  }, []);

  useEffect(() => {
    const { snapshot, extraDelegations } = feed;
    if (!snapshot) return;

    const runs: TrackedRunSnapshot[] = [];
    const projectSlugs: string[] = [];
    for (const project of snapshot.projects ?? []) {
      projectSlugs.push(project.slug);
      for (const run of project.recent_runs ?? []) {
        runs.push({
          run_id: run.run_id,
          title: run.title,
          status: run.status,
          updated_at: run.updated_at,
          created_at: run.created_at,
          project_slug: project.slug,
          project_name: project.name,
          delegation_id: run.delegation_id,
          is_archived: project.is_archived,
        });
      }
    }

    const delegationMap = new Map<string, ZeusDelegationView>();
    for (const del of snapshot.recent_delegations ?? []) {
      delegationMap.set(del.delegation_id, del);
    }
    for (const del of extraDelegations ?? []) {
      const existing = delegationMap.get(del.delegation_id);
      if (!existing || del.updated_at > existing.updated_at) {
        delegationMap.set(del.delegation_id, del);
      }
    }

    const events = trackerRef.current.observe({
      runs,
      delegations: Array.from(delegationMap.values()),
      escalations: snapshot.pending_escalations ?? [],
      projectSlugs,
    });

    if (events.length === 0) return;

    const isBackground =
      typeof document !== "undefined" &&
      shouldDeliverBackgroundAlert({
        visibilityState: document.visibilityState,
        hasFocus: typeof document.hasFocus === "function" ? document.hasFocus() : true,
      });

    for (const event of events) {
      if (event.kind === "completion" && event.runId) {
        const action = classifyRunCompletionUnreadAction({
          eventRunId: event.runId,
          activeRunId: activeRunIdRef.current,
          isBackground,
        });
        if (action === "mark_read") {
          callbacksRef.current.onMarkRunVisited?.(event.runId, event.runUpdatedAt);
        } else {
          callbacksRef.current.onUnreadRunDetected?.(event.runId);
        }
      }
    }

    if (!isBackground) return;

    const { desktopNotifications, notificationSound } = prefsRef.current;

    if (notificationSound) {
      // Play at most one chime per SSE wave, prioritizing approval > failed > completion.
      const leadKind: BackgroundNotificationEvent["kind"] = events.some(
        (item) => item.kind === "approval",
      )
        ? "approval"
        : events.some((item) => item.kind === "failed")
          ? "failed"
          : "completion";
      void playGentleNotificationChime(leadKind);
    }

    if (
      !desktopNotifications ||
      typeof Notification === "undefined" ||
      Notification.permission !== "granted"
    ) {
      return;
    }

    for (const event of events) {
      try {
        const notification = new Notification(callbacksRef.current.t(event.title), {
          body: event.body,
          tag: event.dedupeKey,
          silent: true,
        });
        openNotificationsRef.current.add(notification);
        notification.onclose = () => {
          openNotificationsRef.current.delete(notification);
        };
        notification.onclick = () => {
          try {
            window.focus();
          } catch {
            // Ignore focus restrictions.
          }
          notification.close();
          openNotificationsRef.current.delete(notification);
          if (event.runId && event.targetRoute.kind === "run") {
            callbacksRef.current.onMarkRunVisited?.(event.runId, event.runUpdatedAt);
          }
          callbacksRef.current.onNavigate(event.targetRoute);
          if (event.focusEscalationDock) {
            window.requestAnimationFrame(() => {
              callbacksRef.current.onFocusEscalationDock?.();
            });
          }
        };
      } catch {
        // Ignore browser notification construction failures.
      }
    }
  }, [feed]);

  return null;
}

/*
 * Renderless coordinator that observes Zeus stream snapshots for background
 * completion/failure/escalation transitions and delivers restrained Web
 * Notifications + subtle WebAudio chimes only while the tab is unfocused/hidden.
 *
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * apps/web/src/components/ThreadNotificationCoordinator.tsx.
 */
import { useEffect, useRef } from "react";

import type { ZeusDelegationView, ZeusStreamSnapshot } from "../api/zeusClient";
import { useT } from "../i18n";
import {
  createBackgroundNotificationTracker,
  shouldDeliverBackgroundAlert,
  type BackgroundNotificationEvent,
  type TrackedRunSnapshot,
} from "../lib/backgroundNotifications";
import { playGentleNotificationChime, unlockNotificationAudio } from "../lib/notificationAudio";
import { usePreferences } from "../state/preferences";
import type { AppRoute } from "../state/routes";

export interface BackgroundNotificationCoordinatorProps {
  snapshot: ZeusStreamSnapshot | null;
  extraDelegations?: readonly ZeusDelegationView[];
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onFocusEscalationDock?: () => void;
  onUnreadRunDetected?: (runId: string) => void;
  onMarkRunVisited?: (runId: string, updatedAt?: string) => void;
}

export function BackgroundNotificationCoordinator({
  snapshot,
  extraDelegations,
  onNavigate,
  onFocusEscalationDock,
  onUnreadRunDetected,
  onMarkRunVisited,
}: BackgroundNotificationCoordinatorProps) {
  const t = useT();
  const prefs = usePreferences();
  const trackerRef = useRef(createBackgroundNotificationTracker());
  const openNotificationsRef = useRef<Set<Notification>>(new Set());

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

    for (const event of events) {
      if (event.kind === "completion" && event.runId) {
        callbacksRef.current.onUnreadRunDetected?.(event.runId);
      }
    }

    const isBackground =
      typeof document !== "undefined" &&
      shouldDeliverBackgroundAlert({
        visibilityState: document.visibilityState,
        hasFocus: typeof document.hasFocus === "function" ? document.hasFocus() : true,
      });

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
  }, [snapshot, extraDelegations]);

  return null;
}

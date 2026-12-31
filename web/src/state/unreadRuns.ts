/*
 * React bindings for the session-persistent sidebar unread/visited run store.
 */
import { useSyncExternalStore } from "react";

import { createUnreadRunsStore } from "../lib/sidebarProjectTree";

const defaultStore = createUnreadRunsStore({
  sessionStorage: typeof window !== "undefined" ? window.sessionStorage : null,
  localStorage: typeof window !== "undefined" ? window.localStorage : null,
});

export function markRunUnread(runId: string): void {
  defaultStore.markRunUnread(runId);
}

export function markRunReadAndVisited(runId: string, updatedAtIso?: string): void {
  defaultStore.markRunReadAndVisited(runId, updatedAtIso);
}

export function useUnreadRunIds(): ReadonlySet<string> {
  return useSyncExternalStore(
    defaultStore.subscribe,
    defaultStore.getUnreadRunIds,
    defaultStore.getUnreadRunIds,
  );
}

export function useVisitedRuns(): Readonly<Record<string, string>> {
  return useSyncExternalStore(
    defaultStore.subscribe,
    defaultStore.getVisitedRuns,
    defaultStore.getVisitedRuns,
  );
}

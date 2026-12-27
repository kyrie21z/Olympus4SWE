import { useEffect, useMemo, useRef, useState } from "react";

import { fetchSnapshot, listRuns } from "../api/client";
import type { RunProjection } from "../api/types";
import {
  listProjectVerificationReceipts,
  type VerificationReceiptView,
  type ZeusThreadDetailResponse,
} from "../api/zeusClient";

export interface UseZeusTrustFlowArgs {
  enabled: boolean;
  chaptersById: Record<string, ZeusThreadDetailResponse>;
  visibleChapterIds: readonly string[];
  activeProjectSlug?: string | null;
  hasActivelyRunningDelegation: boolean;
}

export interface ZeusTrustFlowData {
  receiptsByProject: Record<string, VerificationReceiptView[]>;
  projectionsByRunId: Record<string, RunProjection>;
  refresh: () => void;
}

/**
 * Synchronize Trust-1 read-only verification receipts and live run projections
 * (`hermes_workers`, `post_dag`, `stage_pipeline`) for visible Zeus chapters.
 *
 * Guarantees zero speculative 404s: candidate `run_id`s are gated against
 * `GET /api/runs?include_archived=true&limit=100` before fetching
 * `GET /api/runs/{run_id}`, and `GET /api/projects/{slug}/verification-receipts`
 * returns 200 with an empty array when no receipts exist yet.
 */
export function useZeusTrustFlow({
  enabled,
  chaptersById,
  visibleChapterIds,
  activeProjectSlug,
  hasActivelyRunningDelegation,
}: UseZeusTrustFlowArgs): ZeusTrustFlowData {
  const [receiptsByProject, setReceiptsByProject] = useState<
    Record<string, VerificationReceiptView[]>
  >({});
  const [projectionsByRunId, setProjectionsByRunId] = useState<
    Record<string, RunProjection>
  >({});
  const [refreshNonce, setRefreshNonce] = useState(0);
  const seqRef = useRef(0);

  const { projectSlugs, candidateRunIds, chapterSig } = useMemo(() => {
    const slugSet = new Set<string>();
    const runSet = new Set<string>();
    const sigParts: string[] = [];

    if (activeProjectSlug && activeProjectSlug.trim()) {
      slugSet.add(activeProjectSlug.trim());
    }

    for (const id of visibleChapterIds) {
      const detail = chaptersById[id];
      if (!detail) continue;
      for (const del of detail.delegations ?? []) {
        if (del.project_slug) slugSet.add(del.project_slug);
        for (const runId of del.dispatched_run_ids ?? []) {
          if (runId && runId.trim()) runSet.add(runId.trim());
        }
        sigParts.push(`${del.delegation_id}:${del.status}:${del.updated_at}`);
      }
      for (const esc of detail.escalations ?? []) {
        if (esc.project_slug) slugSet.add(esc.project_slug);
        if (esc.run_id && esc.run_id.trim()) runSet.add(esc.run_id.trim());
        sigParts.push(`${esc.escalation_id}:${esc.status}:${esc.updated_at}`);
      }
      for (const msg of detail.messages ?? []) {
        if (msg.project_slug) slugSet.add(msg.project_slug);
      }
    }

    const sortedSlugs = [...slugSet].sort();
    const sortedRuns = [...runSet].sort();
    return {
      projectSlugs: sortedSlugs,
      candidateRunIds: sortedRuns,
      chapterSig: `${sortedSlugs.join(",")}|${sortedRuns.join(",")}|${sigParts.join(";")}`,
    };
  }, [activeProjectSlug, chaptersById, visibleChapterIds]);

  useEffect(() => {
    if (!enabled || (projectSlugs.length === 0 && candidateRunIds.length === 0)) {
      return;
    }

    let cancelled = false;
    const reqSeq = ++seqRef.current;

    const loadAll = async () => {
      const receiptPromise = Promise.all(
        projectSlugs.map(async (slug) => {
          try {
            const res = await listProjectVerificationReceipts(slug, { limit: 20 });
            return [slug, res.receipts ?? []] as const;
          } catch {
            return [slug, null] as const;
          }
        }),
      );

      const projectionPromise = (async (): Promise<
        readonly (readonly [string, RunProjection])[]
      > => {
        if (candidateRunIds.length === 0) return [];
        try {
          const runsRes = await listRuns({ includeArchived: true, limit: 100 });
          const existingIds = new Set((runsRes.runs ?? []).map((r) => r.run_id));
          const confirmed = candidateRunIds.filter((id) => existingIds.has(id)).slice(0, 8);
          if (confirmed.length === 0) return [];
          const settled = await Promise.all(
            confirmed.map(async (runId) => {
              try {
                const projection = await fetchSnapshot(runId);
                return [runId, projection] as const;
              } catch {
                return null;
              }
            }),
          );
          return settled.filter(
            (entry): entry is readonly [string, RunProjection] => entry !== null,
          );
        } catch {
          return [];
        }
      })();

      const [receiptEntries, projectionEntries] = await Promise.all([
        receiptPromise,
        projectionPromise,
      ]);

      if (cancelled || reqSeq !== seqRef.current) return;

      setReceiptsByProject((prev) => {
        const next: Record<string, VerificationReceiptView[]> = { ...prev };
        let changed = false;
        for (const [slug, list] of receiptEntries) {
          if (list === null) continue;
          const prevJson = JSON.stringify(prev[slug] ?? []);
          const nextJson = JSON.stringify(list);
          if (prevJson !== nextJson) {
            next[slug] = list;
            changed = true;
          }
        }
        return changed ? next : prev;
      });

      if (projectionEntries.length > 0) {
        setProjectionsByRunId((prev) => {
          const next: Record<string, RunProjection> = { ...prev };
          let changed = false;
          for (const [runId, proj] of projectionEntries) {
            const prevProj = prev[runId];
            if (
              !prevProj ||
              prevProj.state_revision !== proj.state_revision ||
              prevProj.latest_event_seq !== proj.latest_event_seq ||
              prevProj.status !== proj.status ||
              (prevProj.hermes_workers?.length ?? 0) !== (proj.hermes_workers?.length ?? 0) ||
              JSON.stringify(prevProj.hermes_workers ?? []) !==
                JSON.stringify(proj.hermes_workers ?? []) ||
              JSON.stringify(prevProj.post_dag ?? null) !==
                JSON.stringify(proj.post_dag ?? null)
            ) {
              next[runId] = proj;
              changed = true;
            }
          }
          return changed ? next : prev;
        });
      }
    };

    void loadAll();
    return () => {
      cancelled = true;
    };
  }, [candidateRunIds, chapterSig, enabled, projectSlugs, refreshNonce]);

  useEffect(() => {
    if (!enabled || !hasActivelyRunningDelegation) return;
    if (projectSlugs.length === 0 && candidateRunIds.length === 0) return;
    const timer = window.setInterval(() => {
      setRefreshNonce((n) => n + 1);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [candidateRunIds.length, enabled, hasActivelyRunningDelegation, projectSlugs.length]);

  return {
    receiptsByProject,
    projectionsByRunId,
    refresh: () => setRefreshNonce((n) => n + 1),
  };
}

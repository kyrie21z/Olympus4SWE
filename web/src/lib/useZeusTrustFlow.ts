import { useEffect, useMemo, useRef, useState } from "react";

import { fetchSnapshot, listRuns } from "../api/client";
import type { RunProjection } from "../api/types";
import {
  listProjectVerificationReceipts,
  type VerificationReceiptView,
  type ZeusThreadDetailResponse,
} from "../api/zeusClient";
import {
  findMatchingHermesOrchestratorRunIds,
  type DelegationRunMatchInput,
} from "./verificationTrustFlow";
import { isProjectionActivelyExecuting } from "./deliberationPlayback";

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
  matchedRunIdsByDelegation: Record<string, string[]>;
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
  const [matchedRunIdsByDelegation, setMatchedRunIdsByDelegation] = useState<
    Record<string, string[]>
  >({});
  const [refreshNonce, setRefreshNonce] = useState(0);
  const seqRef = useRef(0);

  const {
    projectSlugs,
    priorityRunIds,
    candidateRunIds,
    visibleDelegations,
    chapterSig,
  } = useMemo(() => {
    const slugSet = new Set<string>();
    const priorityRunSet = new Set<string>();
    const runSet = new Set<string>();
    const delegationMap = new Map<
      string,
      DelegationRunMatchInput & { delegation_id: string }
    >();
    const sigParts: string[] = [];

    if (activeProjectSlug && activeProjectSlug.trim()) {
      slugSet.add(activeProjectSlug.trim());
    }

    const activeStatuses = new Set(["running", "dispatched", "queued", "pending"]);

    for (const id of visibleChapterIds) {
      const detail = chaptersById[id];
      if (!detail) continue;
      for (const del of detail.delegations ?? []) {
        if (del.project_slug) slugSet.add(del.project_slug);
        const isActiveDel = activeStatuses.has(del.status);
        const dispatched = del.dispatched_run_ids ?? [];
        for (let i = dispatched.length - 1; i >= 0; i -= 1) {
          const runId = dispatched[i]?.trim();
          if (!runId) continue;
          runSet.add(runId);
          if (isActiveDel) priorityRunSet.add(runId);
        }
        delegationMap.set(del.delegation_id, {
          delegation_id: del.delegation_id,
          hermes_thread_id: del.hermes_thread_id,
          project_slug: del.project_slug,
          status: del.status,
          created_at: del.created_at,
          dispatched_run_ids: dispatched,
        });
        sigParts.push(
          `${del.delegation_id}:${del.status}:${del.updated_at}:${del.hermes_thread_id ?? ""}:${dispatched.join(",")}`,
        );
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
    const orderedPriorityRuns = [...priorityRunSet];
    const sortedRuns = [...runSet].sort();
    return {
      projectSlugs: sortedSlugs,
      priorityRunIds: orderedPriorityRuns,
      candidateRunIds: sortedRuns,
      visibleDelegations: [...delegationMap.values()],
      chapterSig: `${sortedSlugs.join(",")}|${sortedRuns.join(",")}|${sigParts.join(";")}`,
    };
  }, [activeProjectSlug, chaptersById, visibleChapterIds]);

  useEffect(() => {
    if (
      !enabled ||
      (projectSlugs.length === 0 &&
        candidateRunIds.length === 0 &&
        visibleDelegations.length === 0)
    ) {
      return;
    }

    let cancelled = false;
    const reqSeq = ++seqRef.current;

    const loadAll = async () => {
      const receiptPromise = Promise.all(
        projectSlugs.map(async (slug) => {
          try {
            const res = await listProjectVerificationReceipts(slug, { limit: 20 });
            const canonical =
              res.latest_by_run && res.latest_by_run.length > 0
                ? res.latest_by_run
                : res.receipts ?? [];
            return [slug, canonical] as const;
          } catch {
            return [slug, null] as const;
          }
        }),
      );

      const projectionPromise = (async (): Promise<{
        projections: readonly (readonly [string, RunProjection])[];
        matchedByDelegation: Record<string, string[]>;
      }> => {
        if (candidateRunIds.length === 0 && visibleDelegations.length === 0) {
          return { projections: [], matchedByDelegation: {} };
        }
        try {
          const runsRes = await listRuns({ includeArchived: true, limit: 100 });
          const serverRuns = runsRes.runs ?? [];
          const existingIds = new Set(serverRuns.map((r) => r.run_id));
          const candidateSet = new Set(candidateRunIds);
          const matchedByDelegation: Record<string, string[]> = {};
          const matchedPriorityRunIds: string[] = [];

          for (let i = visibleDelegations.length - 1; i >= 0; i -= 1) {
            const del = visibleDelegations[i];
            const matched = findMatchingHermesOrchestratorRunIds(del, serverRuns);
            if (matched.length > 0) {
              matchedByDelegation[del.delegation_id] = matched;
              for (const rid of matched) {
                matchedPriorityRunIds.push(rid);
              }
            }
          }

          const confirmed: string[] = [];
          const picked = new Set<string>();
          for (const id of [...matchedPriorityRunIds, ...priorityRunIds]) {
            if (existingIds.has(id) && !picked.has(id)) {
              picked.add(id);
              confirmed.push(id);
            }
          }
          for (const run of serverRuns) {
            if (
              candidateSet.has(run.run_id) &&
              !picked.has(run.run_id) &&
              confirmed.length < 8
            ) {
              picked.add(run.run_id);
              confirmed.push(run.run_id);
            }
          }
          const bounded = confirmed.slice(0, 8);
          if (bounded.length === 0) {
            return { projections: [], matchedByDelegation };
          }
          const settled = await Promise.all(
            bounded.map(async (runId) => {
              try {
                const projection = await fetchSnapshot(runId);
                return [runId, projection] as const;
              } catch {
                return null;
              }
            }),
          );
          return {
            projections: settled.filter(
              (entry): entry is readonly [string, RunProjection] => entry !== null,
            ),
            matchedByDelegation,
          };
        } catch {
          return { projections: [], matchedByDelegation: {} };
        }
      })();

      const [receiptEntries, projectionResult] = await Promise.all([
        receiptPromise,
        projectionPromise,
      ]);

      if (cancelled || reqSeq !== seqRef.current) return;

      const { projections: projectionEntries, matchedByDelegation } = projectionResult;

      setMatchedRunIdsByDelegation((prev) => {
        const prevJson = JSON.stringify(prev);
        const nextJson = JSON.stringify(matchedByDelegation);
        return prevJson === nextJson ? prev : matchedByDelegation;
      });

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
              prevProj.status_badge !== proj.status_badge ||
              (prevProj.hermes_workers?.length ?? 0) !== (proj.hermes_workers?.length ?? 0) ||
              JSON.stringify(prevProj.hermes_workers ?? []) !==
                JSON.stringify(proj.hermes_workers ?? []) ||
              JSON.stringify(prevProj.post_dag ?? null) !==
                JSON.stringify(proj.post_dag ?? null) ||
              JSON.stringify(prevProj.stage_pipeline ?? []) !==
                JSON.stringify(proj.stage_pipeline ?? []) ||
              JSON.stringify(prevProj.delivery_acceptance ?? null) !==
                JSON.stringify(proj.delivery_acceptance ?? null) ||
              JSON.stringify(prevProj.deliberation_theater ?? null) !==
                JSON.stringify(proj.deliberation_theater ?? null) ||
              JSON.stringify(prevProj.dynamic_execution_graph ?? null) !==
                JSON.stringify(proj.dynamic_execution_graph ?? null)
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
  }, [
    candidateRunIds,
    chapterSig,
    enabled,
    priorityRunIds,
    projectSlugs,
    refreshNonce,
    visibleDelegations,
  ]);

  const hasLiveTheaterOrRun = useMemo(
    () =>
      Object.values(projectionsByRunId).some(
        (proj) =>
          Boolean(proj.deliberation_theater?.is_live) ||
          isProjectionActivelyExecuting(proj),
      ),
    [projectionsByRunId],
  );

  useEffect(() => {
    if (!enabled || (!hasActivelyRunningDelegation && !hasLiveTheaterOrRun)) return;
    if (
      projectSlugs.length === 0 &&
      candidateRunIds.length === 0 &&
      visibleDelegations.length === 0
    ) {
      return;
    }
    const timer = window.setInterval(() => {
      setRefreshNonce((n) => n + 1);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [
    candidateRunIds.length,
    enabled,
    hasActivelyRunningDelegation,
    hasLiveTheaterOrRun,
    projectSlugs.length,
    visibleDelegations.length,
  ]);

  return {
    receiptsByProject,
    projectionsByRunId,
    matchedRunIdsByDelegation,
    refresh: () => setRefreshNonce((n) => n + 1),
  };
}

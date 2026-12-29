import type {
  DeliberationTheaterProjection,
  DynamicExecutionGraph,
  DynamicGraphNode,
  RunProjection,
  TheaterCritiqueEdge,
  TheaterUtterance,
} from "../api/types";

export type TheaterRole = "captain" | "researcher" | "logician" | "contrarian";
export type TheaterTargetRole = TheaterRole | "all";
export type PlaybackMode = "live_queue" | "replaying" | "paused" | "completed_static";
export type SeatPlaybackVisual =
  | "idle"
  | "thinking"
  | "queued"
  | "speaking"
  | "done"
  | "failed";

export interface PlaybackState {
  runKey: string;
  mode: PlaybackMode;
  queue: string[];
  activeUtteranceId: string | null;
  activeRemainingMs: number;
  activeDurationMs: number;
  spokenIds: string[];
  knownIds: string[];
  pausedFrom: "live_queue" | "replaying" | null;
}

export interface SeatVisualInfo {
  role: TheaterRole;
  label: string;
  visual: SeatPlaybackVisual;
  queuePosition: number | null;
  utteranceCount: number;
  durationMs: number | null;
  currentPhase: string | null;
}

export interface VisibleCritiqueEdge {
  edge: TheaterCritiqueEdge;
  isActive: boolean;
}

export type LiveStageTab = "theater" | "topology";

export interface LiveStageSelection {
  theaterRunId: string | null;
  theaterProjection: RunProjection | null;
  topologyRunId: string | null;
  topologyProjection: RunProjection | null;
  recommendedTab: LiveStageTab | null;
  hasBoth: boolean;
  isLiveActivity: boolean;
}

export interface LiveStageProjectEntry {
  projectKey: string;
  projectId: string | null;
  projectSlug: string | null;
  label: string;
  statusLabel: "讨论中" | "执行中" | "讨论回放" | "执行拓扑";
  selection: LiveStageSelection;
  latestUpdatedAtMs: number;
  hasAwaitingUser?: boolean;
  hasFailedDelegation?: boolean;
  hasCompletedDelegation?: boolean;
}

export interface LiveStageTriggerSummary {
  primaryLabel: string;
  secondaryLabel: string;
  targetRunId: string | null;
  liveProjectCount: number;
  totalProjectCount: number;
  isLiveActivity: boolean;
}

export const LIVE_STAGE_STALL_THRESHOLD_MS = 90_000;

export type LiveStageLivenessState = "healthy" | "stalled" | "awaiting" | "failed" | "idle";

export interface LiveStageProjectLiveness {
  state: LiveStageLivenessState;
  dotTone: "live" | "warn" | "bad" | "ok";
  pulse: boolean;
  stageLabel: string;
  heartbeatLabel: string;
  ageSeconds: number | null;
}

export type LiveStageMonochromeDotTone = "live" | "warn" | "bad" | "muted";

export interface LiveStageHeaderModel {
  title: string;
  subtitle: string;
  subtitleVariant: "mono" | "editorial";
  tooltip: string;
  dotTone: LiveStageMonochromeDotTone;
  dotPulse: boolean;
  targetRunId: string | null;
}

export interface LiveStageProjectRowSummary {
  state: LiveStageLivenessState;
  dotTone: LiveStageMonochromeDotTone;
  pulse: boolean;
  progressRatio: number;
  completedStages: number;
  totalStages: number;
  statusText: string;
  statusTone: "neutral" | "warn" | "bad";
  stageLabel: string;
  targetRunId: string | null;
}

export const EMPTY_LIVE_STAGE_SELECTION: LiveStageSelection = {
  theaterRunId: null,
  theaterProjection: null,
  topologyRunId: null,
  topologyProjection: null,
  recommendedTab: null,
  hasBoth: false,
  isLiveActivity: false,
};

export const THEATER_ROLES: readonly TheaterRole[] = [
  "captain",
  "researcher",
  "logician",
  "contrarian",
] as const;

export const MIN_BUBBLE_DURATION_MS = 2800;
export const MAX_BUBBLE_DURATION_MS = 4000;

export function theaterRunKey(theater: DeliberationTheaterProjection): string {
  return `${theater.run_id}:r${theater.round_index}`;
}

export function orderedTheaterUtterances(
  theater: DeliberationTheaterProjection,
): TheaterUtterance[] {
  const list = [...(theater.utterances ?? [])];
  list.sort((a, b) => {
    if (a.order_index !== b.order_index) return a.order_index - b.order_index;
    const seqA = a.event_seq ?? Number.MAX_SAFE_INTEGER;
    const seqB = b.event_seq ?? Number.MAX_SAFE_INTEGER;
    if (seqA !== seqB) return seqA - seqB;
    return a.utterance_id.localeCompare(b.utterance_id);
  });
  return list;
}

export function indexUtterancesById(
  theater: DeliberationTheaterProjection,
): Record<string, TheaterUtterance> {
  const out: Record<string, TheaterUtterance> = {};
  for (const item of theater.utterances ?? []) {
    out[item.utterance_id] = item;
  }
  return out;
}

/**
 * Adaptive display duration in [2800, 4000] ms based on readable text length.
 */
export function computeUtteranceDurationMs(
  utterance: Pick<TheaterUtterance, "speech_summary" | "key_points" | "critiques"> | undefined,
): number {
  if (!utterance) return 3200;
  const summaryChars = (utterance.speech_summary ?? "").trim().length;
  const pointsChars = (utterance.key_points ?? []).join("").trim().length;
  const critiqueWeight = (utterance.critiques ?? []).length * 18;
  const effectiveChars = summaryChars + Math.round(pointsChars * 0.45) + critiqueWeight;
  const clamped = Math.max(30, Math.min(150, effectiveChars));
  const ratio = (clamped - 30) / (150 - 30);
  const rawMs = MIN_BUBBLE_DURATION_MS + ratio * (MAX_BUBBLE_DURATION_MS - MIN_BUBBLE_DURATION_MS);
  return Math.round(rawMs / 50) * 50;
}

export function createInitialPlaybackState(
  theater: DeliberationTheaterProjection,
): PlaybackState {
  const ordered = orderedTheaterUtterances(theater);
  const allIds = ordered.map((u) => u.utterance_id);
  const runKey = theaterRunKey(theater);

  if (theater.is_completed && !theater.is_live) {
    return {
      runKey,
      mode: "completed_static",
      queue: [],
      activeUtteranceId: null,
      activeRemainingMs: 0,
      activeDurationMs: 0,
      spokenIds: allIds,
      knownIds: allIds,
      pausedFrom: null,
    };
  }

  if (ordered.length === 0) {
    return {
      runKey,
      mode: "live_queue",
      queue: [],
      activeUtteranceId: null,
      activeRemainingMs: 0,
      activeDurationMs: 0,
      spokenIds: [],
      knownIds: [],
      pausedFrom: null,
    };
  }

  const first = ordered[0]!;
  const duration = computeUtteranceDurationMs(first);
  return {
    runKey,
    mode: "live_queue",
    queue: allIds.slice(1),
    activeUtteranceId: first.utterance_id,
    activeRemainingMs: duration,
    activeDurationMs: duration,
    spokenIds: [],
    knownIds: allIds,
    pausedFrom: null,
  };
}

/**
 * Ingest new projection snapshots strictly honoring the non-interrupting FIFO queue:
 * if an agent is currently speaking, newly completed agents are appended to the tail
 * of `queue` and NEVER preempt or overlap `activeUtteranceId`.
 */
export function ingestTheaterUpdate(
  state: PlaybackState,
  theater: DeliberationTheaterProjection,
): PlaybackState {
  const nextRunKey = theaterRunKey(theater);
  if (state.runKey !== nextRunKey) {
    return createInitialPlaybackState(theater);
  }

  const ordered = orderedTheaterUtterances(theater);
  const byId = indexUtterancesById(theater);
  const knownSet = new Set(state.knownIds);
  const newlyArrived = ordered.filter((u) => !knownSet.has(u.utterance_id));

  if (newlyArrived.length === 0) {
    if (
      (state.mode === "live_queue" || state.mode === "paused") &&
      theater.is_completed &&
      !theater.is_live &&
      state.activeUtteranceId === null &&
      state.queue.length === 0
    ) {
      return {
        ...state,
        mode: "completed_static",
        pausedFrom: null,
      };
    }
    return state;
  }

  const newIds = newlyArrived.map((u) => u.utterance_id);
  const nextKnownIds = [...state.knownIds, ...newIds];

  if (state.mode === "completed_static") {
    if (!theater.is_live) {
      return {
        ...state,
        spokenIds: [...state.spokenIds, ...newIds],
        knownIds: nextKnownIds,
      };
    }
    // A new phase resumed on the same round while user was in static view.
    const first = newlyArrived[0]!;
    const duration = computeUtteranceDurationMs(first);
    return {
      ...state,
      mode: "live_queue",
      activeUtteranceId: first.utterance_id,
      activeRemainingMs: duration,
      activeDurationMs: duration,
      queue: newIds.slice(1),
      knownIds: nextKnownIds,
      pausedFrom: null,
    };
  }

  if (state.activeUtteranceId !== null || state.mode === "paused") {
    return {
      ...state,
      queue: [...state.queue, ...newIds],
      knownIds: nextKnownIds,
    };
  }

  // Idle live/replay queue with no current speaker: pop head immediately.
  const combinedQueue = [...state.queue, ...newIds];
  const nextActiveId = combinedQueue[0] ?? null;
  const remainingQueue = combinedQueue.slice(1);
  const duration = nextActiveId ? computeUtteranceDurationMs(byId[nextActiveId]) : 0;

  return {
    ...state,
    activeUtteranceId: nextActiveId,
    activeRemainingMs: duration,
    activeDurationMs: duration,
    queue: remainingQueue,
    knownIds: nextKnownIds,
  };
}

export function tickPlayback(
  state: PlaybackState,
  deltaMs: number,
  theater: DeliberationTheaterProjection,
): PlaybackState {
  if (
    deltaMs <= 0 ||
    state.mode === "paused" ||
    state.mode === "completed_static" ||
    state.activeUtteranceId === null
  ) {
    return state;
  }

  const remaining = state.activeRemainingMs - deltaMs;
  if (remaining > 0) {
    return {
      ...state,
      activeRemainingMs: remaining,
    };
  }

  return popNextSpeaker(state, theater);
}

function popNextSpeaker(
  state: PlaybackState,
  theater: DeliberationTheaterProjection,
): PlaybackState {
  const byId = indexUtterancesById(theater);
  const nextSpoken =
    state.activeUtteranceId && !state.spokenIds.includes(state.activeUtteranceId)
      ? [...state.spokenIds, state.activeUtteranceId]
      : state.spokenIds;

  if (state.queue.length > 0) {
    const nextActiveId = state.queue[0]!;
    const duration = computeUtteranceDurationMs(byId[nextActiveId]);
    return {
      ...state,
      activeUtteranceId: nextActiveId,
      activeRemainingMs: duration,
      activeDurationMs: duration,
      queue: state.queue.slice(1),
      spokenIds: nextSpoken,
    };
  }

  const shouldSettleStatic =
    state.mode === "replaying" ||
    state.pausedFrom === "replaying" ||
    (theater.is_completed && !theater.is_live);

  return {
    ...state,
    mode: shouldSettleStatic ? "completed_static" : state.mode,
    activeUtteranceId: null,
    activeRemainingMs: 0,
    activeDurationMs: 0,
    queue: [],
    spokenIds: nextSpoken,
    pausedFrom: shouldSettleStatic ? null : state.pausedFrom,
  };
}

export function advanceNextUtterance(
  state: PlaybackState,
  theater: DeliberationTheaterProjection,
): PlaybackState {
  if (state.mode === "completed_static") {
    return state;
  }
  if (state.activeUtteranceId === null && state.queue.length === 0) {
    if (theater.is_completed && !theater.is_live) {
      return { ...state, mode: "completed_static", pausedFrom: null };
    }
    return state;
  }
  return popNextSpeaker(state, theater);
}

export function togglePausePlayback(
  state: PlaybackState,
  theater?: DeliberationTheaterProjection,
): PlaybackState {
  if (state.mode === "completed_static") {
    return state;
  }
  if (state.mode === "paused") {
    const resumeMode = state.pausedFrom ?? "live_queue";
    if (state.activeUtteranceId === null) {
      if (state.queue.length > 0) {
        const byId = theater ? indexUtterancesById(theater) : {};
        const nextActiveId = state.queue[0]!;
        const duration = computeUtteranceDurationMs(byId[nextActiveId]);
        return {
          ...state,
          mode: resumeMode,
          activeUtteranceId: nextActiveId,
          activeRemainingMs: duration,
          activeDurationMs: duration,
          queue: state.queue.slice(1),
          pausedFrom: null,
        };
      }
      if (theater && theater.is_completed && !theater.is_live) {
        return {
          ...state,
          mode: "completed_static",
          pausedFrom: null,
        };
      }
    }
    return {
      ...state,
      mode: resumeMode,
      pausedFrom: null,
    };
  }
  return {
    ...state,
    mode: "paused",
    pausedFrom: state.mode,
  };
}

export function skipToAllStatic(
  state: PlaybackState,
  theater: DeliberationTheaterProjection,
): PlaybackState {
  const ordered = orderedTheaterUtterances(theater);
  const allIds = ordered.map((u) => u.utterance_id);
  return {
    ...state,
    runKey: theaterRunKey(theater),
    mode: "completed_static",
    queue: [],
    activeUtteranceId: null,
    activeRemainingMs: 0,
    activeDurationMs: 0,
    spokenIds: allIds,
    knownIds: allIds,
    pausedFrom: null,
  };
}

export function restartReplay(theater: DeliberationTheaterProjection): PlaybackState {
  const ordered = orderedTheaterUtterances(theater);
  const allIds = ordered.map((u) => u.utterance_id);
  const runKey = theaterRunKey(theater);

  if (ordered.length === 0) {
    return {
      runKey,
      mode: theater.is_live ? "live_queue" : "completed_static",
      queue: [],
      activeUtteranceId: null,
      activeRemainingMs: 0,
      activeDurationMs: 0,
      spokenIds: [],
      knownIds: [],
      pausedFrom: null,
    };
  }

  const first = ordered[0]!;
  const duration = computeUtteranceDurationMs(first);
  return {
    runKey,
    mode: "replaying",
    queue: allIds.slice(1),
    activeUtteranceId: first.utterance_id,
    activeRemainingMs: duration,
    activeDurationMs: duration,
    spokenIds: [],
    knownIds: allIds,
    pausedFrom: null,
  };
}

export function deriveSeatVisuals(
  state: PlaybackState,
  theater: DeliberationTheaterProjection,
): Record<TheaterRole, SeatVisualInfo> {
  const byId = indexUtterancesById(theater);
  const activeUtterance = state.activeUtteranceId ? byId[state.activeUtteranceId] : undefined;
  const spokenSet = new Set(state.spokenIds);
  const seatByRole = new Map((theater.seats ?? []).map((s) => [s.role, s]));

  // Map role -> 1-based earliest queue position
  const roleQueuePos = new Map<TheaterRole, number>();
  state.queue.forEach((uid, idx) => {
    const utt = byId[uid];
    if (utt && !roleQueuePos.has(utt.agent_role)) {
      roleQueuePos.set(utt.agent_role, idx + 1);
    }
  });

  const spokenRoles = new Set<TheaterRole>();
  for (const uid of spokenSet) {
    const utt = byId[uid];
    if (utt) spokenRoles.add(utt.agent_role);
  }

  const defaultLabels: Record<TheaterRole, string> = {
    captain: "Captain · 主持收口",
    researcher: "Researcher · 梳理场景",
    logician: "Logician · 核查边界",
    contrarian: "Critic · 反方挑刺",
  };

  const result = {} as Record<TheaterRole, SeatVisualInfo>;
  for (const role of THEATER_ROLES) {
    const seat = seatByRole.get(role);
    const qPos = roleQueuePos.get(role) ?? null;
    let visual: SeatPlaybackVisual = "idle";

    if (activeUtterance?.agent_role === role) {
      visual = "speaking";
    } else if (qPos !== null && state.mode !== "completed_static") {
      visual = "queued";
    } else if (seat?.status === "thinking") {
      visual = "thinking";
    } else if (seat?.status === "failed") {
      visual = "failed";
    } else if (
      spokenRoles.has(role) ||
      (state.mode === "completed_static" && seat?.status === "done")
    ) {
      visual = "done";
    } else if (seat?.status === "done") {
      visual = "done";
    }

    result[role] = {
      role,
      label: seat?.label ?? defaultLabels[role],
      visual,
      queuePosition: visual === "queued" ? qPos : null,
      utteranceCount: seat?.utterance_count ?? 0,
      durationMs: seat?.duration_ms ?? null,
      currentPhase: seat?.current_phase ?? null,
    };
  }

  return result;
}

export function resolveCritiqueTargets(
  from: TheaterRole,
  to: TheaterTargetRole,
): TheaterRole[] {
  if (to === "all") {
    return THEATER_ROLES.filter((role) => role !== from);
  }
  return to === from ? [] : [to];
}

export function deriveVisibleCritiqueEdges(
  state: PlaybackState,
  theater: DeliberationTheaterProjection,
): VisibleCritiqueEdge[] {
  const allEdges = theater.cross_critique_edges ?? [];
  if (allEdges.length === 0) return [];

  if (state.mode === "completed_static") {
    return allEdges.map((edge) => ({ edge, isActive: false }));
  }

  const byId = indexUtterancesById(theater);
  const visibleEdgeIds = new Set<string>();
  const activeEdgeIds = new Set<string>();

  for (const uid of state.spokenIds) {
    const utt = byId[uid];
    for (const c of utt?.critiques ?? []) {
      visibleEdgeIds.add(c.edge_id);
    }
  }
  if (state.activeUtteranceId) {
    const activeUtt = byId[state.activeUtteranceId];
    for (const c of activeUtt?.critiques ?? []) {
      visibleEdgeIds.add(c.edge_id);
      activeEdgeIds.add(c.edge_id);
    }
  }

  return allEdges
    .filter((edge) => visibleEdgeIds.has(edge.edge_id))
    .map((edge) => ({
      edge,
      isActive: activeEdgeIds.has(edge.edge_id),
    }));
}

const ACTIVE_WORKER_STATUSES = new Set(["running", "spawning", "queued", "pending"]);
const ACTIVE_POST_DAG_STATUSES = new Set(["running", "verifying", "repairing"]);

export function isProjectionActivelyExecuting(proj: RunProjection): boolean {
  if (proj.hermes_workers?.some((w) => ACTIVE_WORKER_STATUSES.has(w.status))) {
    return true;
  }
  if (proj.post_dag?.status && ACTIVE_POST_DAG_STATUSES.has(proj.post_dag.status)) {
    return true;
  }
  const graph = proj.dynamic_execution_graph;
  if (
    graph?.nodes?.some(
      (n) => n.status === "running" && n.kind !== "zeus" && n.kind !== "hermes",
    )
  ) {
    return true;
  }
  const isHermesContainer =
    proj.workflow_name === "hermes_orchestrator" || proj.run_id.startsWith("orch-");
  if (isHermesContainer) {
    return false;
  }
  return proj.status === "running";
}

function parseIsoMs(raw?: string | null): number {
  if (!raw) return 0;
  const ms = Date.parse(raw);
  return Number.isFinite(ms) ? ms : 0;
}

/**
 * Deterministic selector deciding which run drives the Left Live Execution Stage
 * (`DeliberationTheater` vs `DynamicExecutionGraph`) and the auto-switched default tab.
 */
export function selectLiveStageTarget(args: {
  candidateRunIds: readonly string[];
  projectionsByRunId: Record<string, RunProjection>;
}): LiveStageSelection {
  const seen = new Set<string>();
  const orderedProjs: RunProjection[] = [];
  for (const rawId of args.candidateRunIds) {
    const id = rawId.trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    const proj = args.projectionsByRunId[id];
    if (proj) orderedProjs.push(proj);
  }

  let bestTheater: RunProjection | null = null;
  let bestTopology: RunProjection | null = null;

  for (const proj of orderedProjs) {
    if (proj.deliberation_theater) {
      if (!bestTheater) {
        bestTheater = proj;
      } else {
        const curLive = Boolean(proj.deliberation_theater.is_live);
        const prevLive = Boolean(bestTheater.deliberation_theater?.is_live);
        if (
          (curLive && !prevLive) ||
          (curLive === prevLive &&
            parseIsoMs(proj.updated_at) > parseIsoMs(bestTheater.updated_at))
        ) {
          bestTheater = proj;
        }
      }
    }

    const hasTopology = Boolean(
      proj.dynamic_execution_graph && (proj.dynamic_execution_graph.nodes?.length ?? 0) > 0,
    );
    if (hasTopology) {
      if (!bestTopology) {
        bestTopology = proj;
      } else {
        const curLive = isProjectionActivelyExecuting(proj);
        const prevLive = isProjectionActivelyExecuting(bestTopology);
        if (
          (curLive && !prevLive) ||
          (curLive === prevLive &&
            parseIsoMs(proj.updated_at) > parseIsoMs(bestTopology.updated_at))
        ) {
          bestTopology = proj;
        }
      }
    }
  }

  const theaterLive = Boolean(bestTheater?.deliberation_theater?.is_live);
  const topologyLive = Boolean(bestTopology && isProjectionActivelyExecuting(bestTopology));

  let recommendedTab: LiveStageTab | null = null;
  if (topologyLive && theaterLive && bestTopology && bestTheater) {
    const topoTs = parseIsoMs(bestTopology.updated_at);
    const theaterTs = parseIsoMs(bestTheater.updated_at);
    recommendedTab = topoTs >= theaterTs ? "topology" : "theater";
  } else if (topologyLive && bestTopology) {
    recommendedTab = "topology";
  } else if (theaterLive && bestTheater) {
    recommendedTab = "theater";
  } else if (bestTopology && bestTheater) {
    const topoTs = parseIsoMs(bestTopology.updated_at);
    const theaterTs = parseIsoMs(bestTheater.updated_at);
    recommendedTab = topoTs > theaterTs ? "topology" : "theater";
  } else if (bestTheater) {
    recommendedTab = "theater";
  } else if (bestTopology) {
    recommendedTab = "topology";
  }

  return {
    theaterRunId: bestTheater?.run_id ?? null,
    theaterProjection: bestTheater,
    topologyRunId: bestTopology?.run_id ?? null,
    topologyProjection: bestTopology,
    recommendedTab,
    hasBoth: Boolean(bestTheater && bestTopology),
    isLiveActivity: theaterLive || topologyLive,
  };
}

interface StageProjectDelegationLike {
  delegation_id: string;
  project_id?: string | null;
  project_slug?: string | null;
  status?: string | null;
  dispatched_run_ids?: readonly string[] | null;
}

interface StageProjectEscalationLike {
  escalation_id?: string | null;
  delegation_id?: string | null;
  project_id?: string | null;
  project_slug?: string | null;
  run_id?: string | null;
  status?: string | null;
  scope?: string | null;
}

interface StageProjectBucket {
  projectKey: string;
  projectId: string | null;
  projectSlug: string | null;
  label: string;
  runIds: string[];
  seenRunIds: Set<string>;
  hasAwaitingUser: boolean;
  latestDelegationStatus: string | null;
}

function stageProjectKey(entity: {
  project_id?: string | null;
  project_slug?: string | null;
}): string {
  const pid = (entity.project_id ?? "").trim();
  if (pid) return pid;
  const slug = (entity.project_slug ?? "").trim();
  if (slug) return `slug:${slug}`;
  return "__unscoped__";
}

function stageProjectLabel(
  entity: { project_id?: string | null; project_slug?: string | null },
  fallbackLabel: string,
): string {
  const slug = (entity.project_slug ?? "").trim();
  if (slug) return slug;
  const pid = (entity.project_id ?? "").trim();
  if (pid) return pid;
  return fallbackLabel;
}

function ensureStageBucket(
  buckets: Map<string, StageProjectBucket>,
  entity: { project_id?: string | null; project_slug?: string | null },
  fallbackLabel: string,
): StageProjectBucket {
  const key = stageProjectKey(entity);
  let bucket = buckets.get(key);
  if (!bucket) {
    bucket = {
      projectKey: key,
      projectId: (entity.project_id ?? "").trim() || null,
      projectSlug: (entity.project_slug ?? "").trim() || null,
      label: stageProjectLabel(entity, fallbackLabel),
      runIds: [],
      seenRunIds: new Set<string>(),
      hasAwaitingUser: false,
      latestDelegationStatus: null,
    };
    buckets.set(key, bucket);
  } else if (!bucket.projectSlug && entity.project_slug?.trim()) {
    bucket.projectSlug = entity.project_slug.trim();
    bucket.label = bucket.projectSlug;
  }
  return bucket;
}

function appendStageRun(
  buckets: Map<string, StageProjectBucket>,
  entity: { project_id?: string | null; project_slug?: string | null },
  runIdRaw: string | null | undefined,
  fallbackLabel: string,
): StageProjectBucket | null {
  const runId = (runIdRaw ?? "").trim();
  if (!runId) return null;
  const bucket = ensureStageBucket(buckets, entity, fallbackLabel);
  if (!bucket.seenRunIds.has(runId)) {
    bucket.seenRunIds.add(runId);
    bucket.runIds.push(runId);
  }
  return bucket;
}

function isPendingUserInboxEscalation(esc: StageProjectEscalationLike): boolean {
  const status = (esc.status ?? "").trim().toLowerCase();
  const scope = (esc.scope ?? "user_inbox").trim().toLowerCase();
  return status === "awaiting_user" && scope === "user_inbox";
}

/**
 * Partition candidate runs per project before selecting theater vs topology so
 * concurrent projects in one Zeus dialog never bleed into each other's stage view.
 */
export function buildLiveStageProjectEntries(args: {
  orderedChapters: readonly {
    delegations?: readonly StageProjectDelegationLike[] | null;
    escalations?: readonly StageProjectEscalationLike[] | null;
  }[];
  matchedRunIdsByDelegation: Readonly<Record<string, readonly string[]>>;
  projectionsByRunId: Record<string, RunProjection>;
  pendingEscalations?: readonly StageProjectEscalationLike[];
  fallbackLabel?: string;
}): LiveStageProjectEntry[] {
  const fallbackLabel = args.fallbackLabel ?? "全局任务";
  const buckets = new Map<string, StageProjectBucket>();

  // Track delegations whose escalations are already resolved vs still awaiting user ruling
  // so resolving a Dock card immediately clears stale delegation.status === "awaiting_human".
  const pendingDelegationIds = new Set<string>();
  const resolvedDelegationIds = new Set<string>();
  const hasAuthoritativePendingList = args.pendingEscalations !== undefined;

  if (hasAuthoritativePendingList) {
    for (const esc of args.pendingEscalations ?? []) {
      if (!esc || !isPendingUserInboxEscalation(esc)) continue;
      if (esc.delegation_id) pendingDelegationIds.add(esc.delegation_id);
      const bucket = ensureStageBucket(buckets, esc, fallbackLabel);
      bucket.hasAwaitingUser = true;
      const runId = (esc.run_id ?? "").trim();
      if (runId && !bucket.seenRunIds.has(runId)) {
        bucket.seenRunIds.add(runId);
        bucket.runIds.push(runId);
      }
    }
  }

  for (const detail of args.orderedChapters) {
    for (const esc of detail.escalations ?? []) {
      if (!esc) continue;
      appendStageRun(buckets, esc, esc.run_id, fallbackLabel);
      if (isPendingUserInboxEscalation(esc)) {
        if (!hasAuthoritativePendingList) {
          if (esc.delegation_id) pendingDelegationIds.add(esc.delegation_id);
          const bucket = ensureStageBucket(buckets, esc, fallbackLabel);
          bucket.hasAwaitingUser = true;
        }
      } else if (esc.delegation_id && (esc.status ?? "").trim() !== "") {
        resolvedDelegationIds.add(esc.delegation_id);
      }
    }
  }

  for (const detail of args.orderedChapters) {
    const delegations = detail.delegations ?? [];
    for (let i = delegations.length - 1; i >= 0; i -= 1) {
      const del = delegations[i];
      if (!del) continue;
      let bucket: StageProjectBucket | null = null;
      const matched = args.matchedRunIdsByDelegation[del.delegation_id] ?? [];
      for (let j = matched.length - 1; j >= 0; j -= 1) {
        bucket = appendStageRun(buckets, del, matched[j], fallbackLabel) ?? bucket;
      }
      const dispatched = del.dispatched_run_ids ?? [];
      for (let j = dispatched.length - 1; j >= 0; j -= 1) {
        bucket = appendStageRun(buckets, del, dispatched[j], fallbackLabel) ?? bucket;
      }
      if (!bucket) {
        bucket = buckets.get(stageProjectKey(del)) ?? null;
      }
      if (!bucket) continue;

      const delStatus = (del.status ?? "").trim().toLowerCase();
      if (bucket.latestDelegationStatus === null && delStatus) {
        bucket.latestDelegationStatus = delStatus;
      }
      if (AWAITING_RUN_STATUSES.has(delStatus)) {
        const escalationCleared =
          !pendingDelegationIds.has(del.delegation_id) &&
          resolvedDelegationIds.has(del.delegation_id);
        if (!escalationCleared) {
          bucket.hasAwaitingUser = true;
        }
      }
    }
  }

  const entries: LiveStageProjectEntry[] = [];
  for (const bucket of buckets.values()) {
    const selection = selectLiveStageTarget({
      candidateRunIds: bucket.runIds,
      projectionsByRunId: args.projectionsByRunId,
    });
    if (selection.recommendedTab === null) continue;

    const theaterMs = latestHeartbeatTimestampMs(selection.theaterProjection);
    const topologyMs = latestHeartbeatTimestampMs(selection.topologyProjection);
    const latestUpdatedAtMs = Math.max(theaterMs, topologyMs);

    const theaterLive = Boolean(selection.theaterProjection?.deliberation_theater?.is_live);
    let statusLabel: LiveStageProjectEntry["statusLabel"];
    if (selection.recommendedTab === "theater") {
      statusLabel = theaterLive ? "讨论中" : "讨论回放";
    } else {
      statusLabel = selection.isLiveActivity ? "执行中" : "执行拓扑";
    }

    const hasFailedDelegation =
      bucket.latestDelegationStatus !== null &&
      FAILED_RUN_STATUSES.has(bucket.latestDelegationStatus);
    const hasCompletedDelegation =
      bucket.latestDelegationStatus !== null &&
      COMPLETED_RUN_STATUSES.has(bucket.latestDelegationStatus);

    entries.push({
      projectKey: bucket.projectKey,
      projectId: bucket.projectId,
      projectSlug: bucket.projectSlug,
      label: bucket.label,
      statusLabel,
      selection,
      latestUpdatedAtMs,
      hasAwaitingUser: bucket.hasAwaitingUser,
      hasFailedDelegation,
      hasCompletedDelegation,
    });
  }

  entries.sort((a, b) => {
    if (a.selection.isLiveActivity !== b.selection.isLiveActivity) {
      return a.selection.isLiveActivity ? -1 : 1;
    }
    if (a.latestUpdatedAtMs !== b.latestUpdatedAtMs) {
      return b.latestUpdatedAtMs - a.latestUpdatedAtMs;
    }
    return a.label.localeCompare(b.label);
  });

  return entries;
}

/**
 * Derive compact copy and L2 detail target for the collapsed left-margin floating capsule.
 */
export function deriveLiveStageTriggerSummary(args: {
  selection: LiveStageSelection;
  projectEntries: readonly LiveStageProjectEntry[];
  effectiveTab: LiveStageTab;
}): LiveStageTriggerSummary {
  const { selection, projectEntries, effectiveTab } = args;
  const totalProjectCount = projectEntries.length;
  const liveProjectCount = projectEntries.filter((entry) => entry.selection.isLiveActivity).length;
  const isLiveActivity = selection.isLiveActivity || liveProjectCount > 0;
  const modeLabel = effectiveTab === "theater" ? "多体讨论" : "执行拓扑";

  let primaryLabel: string;
  let secondaryLabel: string;

  if (totalProjectCount >= 2) {
    if (liveProjectCount >= 2) {
      primaryLabel = `${liveProjectCount} 个项目推进中`;
    } else if (liveProjectCount === 1) {
      primaryLabel = `${totalProjectCount} 个项目`;
    } else {
      primaryLabel = `${totalProjectCount} 个项目回放`;
    }
    secondaryLabel = modeLabel;
  } else {
    primaryLabel = modeLabel;
    secondaryLabel = selection.isLiveActivity ? "进行中" : "可回放";
  }

  const targetRunId =
    effectiveTab === "theater"
      ? (selection.theaterRunId ?? selection.topologyRunId)
      : (selection.topologyRunId ?? selection.theaterRunId);

  return {
    primaryLabel,
    secondaryLabel,
    targetRunId,
    liveProjectCount,
    totalProjectCount,
    isLiveActivity,
  };
}

const FAILED_RUN_STATUSES = new Set([
  "failed",
  "error",
  "cancelled",
  "canceled",
  "aborted",
  "stopped",
  "timed_out",
]);

const AWAITING_RUN_STATUSES = new Set([
  "paused",
  "awaiting_human",
  "awaiting_approval",
  "awaiting_user",
  "blocked",
  "needs_input",
]);

function latestHeartbeatTimestampMs(primaryProj: RunProjection | null): number {
  if (!primaryProj) return 0;
  let latest = 0;
  const consider = (iso: string | null | undefined) => {
    const parsed = parseIsoMs(iso);
    if (parsed > latest) latest = parsed;
  };
  consider(primaryProj.updated_at);
  const events = primaryProj.events;
  if (events && events.length > 0) {
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const parsed = parseIsoMs(events[i]?.created_at);
      if (parsed > 0) {
        if (parsed > latest) latest = parsed;
        break;
      }
    }
  }
  const workers = primaryProj.hermes_workers;
  if (workers && workers.length > 0) {
    for (const worker of workers) {
      consider(worker.last_activity_at);
      consider(worker.updated_at);
      consider(worker.started_at);
    }
  }
  return latest;
}

export function resolveProjectEntryTargetRunId(
  entry: Pick<LiveStageProjectEntry, "selection">,
  preferredTab?: LiveStageTab,
): string | null {
  const tab = preferredTab ?? entry.selection.recommendedTab;
  if (tab === "theater") {
    return entry.selection.theaterRunId ?? entry.selection.topologyRunId;
  }
  return entry.selection.topologyRunId ?? entry.selection.theaterRunId;
}

function hasProjectionFailure(proj: RunProjection | null): boolean {
  const summary = proj?.failure_summary as
    | { failure_count?: number }
    | string
    | null
    | undefined;
  if (!summary) return false;
  if (typeof summary === "object") {
    return Number(summary.failure_count ?? 0) > 0;
  }
  return Boolean(summary);
}

function hasActivePauseBlocked(proj: RunProjection | null): boolean {
  const summary = proj?.failure_summary as
    | { active_pause_blocked?: boolean }
    | string
    | null
    | undefined;
  return Boolean(summary && typeof summary === "object" && summary.active_pause_blocked);
}

/**
 * Compute calm macro-stage + 3-state external liveness signal for collapsed left-margin rows:
 * - awaiting (pending user ruling / pause) -> amber dot + "待拍板"
 * - failed (terminated failed / failed delegation) -> red dot + "已中断"
 * - healthy (< 90s heartbeat while actively executing) -> pulsing live dot + "活跃 Xs 前"
 * - stalled (>= 90s without heartbeat while actively executing) -> amber dot + "停滞 Xm"
 * - idle (completed or idle shared orch-* container) -> calm ok dot + "可回放"
 */
export function deriveLiveStageProjectLiveness(
  entry: Pick<
    LiveStageProjectEntry,
    | "selection"
    | "statusLabel"
    | "latestUpdatedAtMs"
    | "hasAwaitingUser"
    | "hasFailedDelegation"
    | "hasCompletedDelegation"
  >,
  nowMs: number = Date.now(),
  stallThresholdMs: number = LIVE_STAGE_STALL_THRESHOLD_MS,
): LiveStageProjectLiveness {
  const { selection, statusLabel } = entry;
  const primaryProj =
    selection.recommendedTab === "theater"
      ? (selection.theaterProjection ?? selection.topologyProjection)
      : (selection.topologyProjection ?? selection.theaterProjection);

  const rawStatus = (primaryProj?.status ?? "").trim().toLowerCase();
  const heartbeatMs = latestHeartbeatTimestampMs(primaryProj);
  const ageMs = heartbeatMs > 0 ? Math.max(0, nowMs - heartbeatMs) : null;
  const ageSeconds = ageMs !== null ? Math.floor(ageMs / 1000) : null;

  if (
    Boolean(entry.hasAwaitingUser) ||
    AWAITING_RUN_STATUSES.has(rawStatus) ||
    Boolean(primaryProj?.active_pause) ||
    Boolean(primaryProj?.hitl_banner)
  ) {
    return {
      state: "awaiting",
      dotTone: "warn",
      pulse: false,
      stageLabel: statusLabel,
      heartbeatLabel: "待拍板",
      ageSeconds,
    };
  }

  const isCompletedHealthy =
    !selection.isLiveActivity &&
    !Boolean(entry.hasFailedDelegation) &&
    !Boolean(entry.hasAwaitingUser) &&
    !Boolean(primaryProj?.workflow?.failed_node) &&
    !hasActivePauseBlocked(primaryProj) &&
    (COMPLETED_RUN_STATUSES.has(rawStatus) || isProjectEntryCompleted(entry));

  if (
    FAILED_RUN_STATUSES.has(rawStatus) ||
    primaryProj?.deliberation_theater?.phase === "failed" ||
    (!selection.isLiveActivity &&
      (Boolean(entry.hasFailedDelegation) ||
        (!isCompletedHealthy && hasProjectionFailure(primaryProj))))
  ) {
    return {
      state: "failed",
      dotTone: "bad",
      pulse: false,
      stageLabel: statusLabel,
      heartbeatLabel: "已中断",
      ageSeconds,
    };
  }

  if (selection.isLiveActivity) {
    if (ageMs !== null && ageMs >= stallThresholdMs) {
      const secs = ageSeconds ?? Math.floor(stallThresholdMs / 1000);
      const stallText =
        secs >= 3600
          ? `停滞 ${Math.floor(secs / 3600)}h`
          : `停滞 ${Math.max(1, Math.floor(secs / 60))}m`;
      return {
        state: "stalled",
        dotTone: "warn",
        pulse: false,
        stageLabel: statusLabel,
        heartbeatLabel: stallText,
        ageSeconds,
      };
    }

    const activeText =
      ageSeconds !== null ? `活跃 ${Math.max(1, ageSeconds)}s 前` : "活跃中";
    return {
      state: "healthy",
      dotTone: "live",
      pulse: true,
      stageLabel: statusLabel,
      heartbeatLabel: activeText,
      ageSeconds,
    };
  }

  return {
    state: "idle",
    dotTone: "ok",
    pulse: false,
    stageLabel: statusLabel,
    heartbeatLabel: "可回放",
    ageSeconds,
  };
}

const COMPLETED_RUN_STATUSES = new Set([
  "completed",
  "passed",
  "succeeded",
  "done",
  "verified",
]);

function isGraphNodePlanned(node: DynamicGraphNode): boolean {
  return (
    Boolean(node.is_planned) ||
    node.node_state === "planned" ||
    node.node_state === "fence_pending"
  );
}

function isGraphNodeDone(node: DynamicGraphNode): boolean {
  return (
    node.status === "completed" ||
    node.status === "passed" ||
    node.verdict === "pass"
  );
}

function isGraphNodeFailed(node: DynamicGraphNode): boolean {
  return (
    node.status === "failed" ||
    node.verdict === "fail" ||
    node.verdict === "stop_loss"
  );
}

function isGraphNodeWarn(node: DynamicGraphNode): boolean {
  return (
    node.status === "paused" ||
    node.status === "warning" ||
    node.status === "cancelled" ||
    node.verdict === "partial" ||
    node.verdict === "unverified_only"
  );
}

function summarizeGraphStageBuckets(graph: DynamicExecutionGraph): {
  doneStages: number;
  activeStages: number;
  warnOrBadStages: number;
} {
  const nodes = graph.nodes ?? [];
  const buckets: readonly (readonly DynamicGraphNode[])[] = [
    nodes.filter((n) => n.kind === "zeus"),
    nodes.filter((n) => n.kind === "hermes"),
    nodes.filter((n) => n.kind === "worker"),
    nodes.filter((n) => n.kind === "argus" || n.kind === "delivery"),
  ];

  let doneStages = 0;
  let activeStages = 0;
  let warnOrBadStages = 0;

  for (const bucket of buckets) {
    const actual = bucket.filter((n) => !isGraphNodePlanned(n));
    if (actual.length === 0) continue;
    if (actual.some((n) => n.status === "running")) {
      activeStages += 1;
    } else if (actual.some(isGraphNodeFailed) || actual.some(isGraphNodeWarn)) {
      warnOrBadStages += 1;
    } else if (actual.every(isGraphNodeDone)) {
      doneStages += 1;
    }
  }

  return { doneStages, activeStages, warnOrBadStages };
}

function isProjectEntryCompleted(
  entry: Pick<
    LiveStageProjectEntry,
    "selection" | "hasAwaitingUser" | "hasFailedDelegation" | "hasCompletedDelegation"
  >,
): boolean {
  if (
    entry.selection.isLiveActivity ||
    Boolean(entry.hasFailedDelegation) ||
    Boolean(entry.hasAwaitingUser)
  ) {
    return false;
  }
  if (Boolean(entry.hasCompletedDelegation)) {
    return true;
  }
  const primaryProj =
    entry.selection.recommendedTab === "theater"
      ? (entry.selection.theaterProjection ?? entry.selection.topologyProjection)
      : (entry.selection.topologyProjection ?? entry.selection.theaterProjection);
  const rawStatus = (primaryProj?.status ?? "").trim().toLowerCase();
  if (COMPLETED_RUN_STATUSES.has(rawStatus)) return true;
  if (primaryProj?.deliberation_theater?.phase === "completed") return true;
  const graph = entry.selection.topologyProjection?.dynamic_execution_graph;
  if (graph) {
    const { doneStages } = summarizeGraphStageBuckets(graph);
    if (doneStages >= 4) return true;
  }
  return false;
}

function toMonochromeDotTone(
  liveness: Pick<LiveStageProjectLiveness, "state" | "dotTone">,
): LiveStageMonochromeDotTone {
  if (liveness.state === "idle" || liveness.dotTone === "ok") return "muted";
  return liveness.dotTone;
}

/**
 * Derive unified project-identity header copy and monochrome liveness dot for
 * the expanded L0 floating Live Stage Panel (single and multi-project).
 */
export function deriveLiveStageHeaderModel(args: {
  activeProjectEntry: LiveStageProjectEntry | null;
  selection: LiveStageSelection;
  effectiveTab: LiveStageTab;
  nowMs?: number;
}): LiveStageHeaderModel {
  const { activeProjectEntry, selection, effectiveTab, nowMs = Date.now() } = args;
  const targetRunId =
    effectiveTab === "theater"
      ? (selection.theaterRunId ?? selection.topologyRunId)
      : (selection.topologyRunId ?? selection.theaterRunId);

  let dotTone: LiveStageMonochromeDotTone = selection.isLiveActivity ? "live" : "muted";
  let dotPulse = selection.isLiveActivity;
  if (activeProjectEntry) {
    const liveness = deriveLiveStageProjectLiveness(activeProjectEntry, nowMs);
    dotTone = toMonochromeDotTone(liveness);
    dotPulse = liveness.pulse;
  }

  const projectName = activeProjectEntry?.label?.trim() || "";
  const topologyProj = selection.topologyProjection;

  if (projectName) {
    if (effectiveTab === "theater") {
      return {
        title: projectName,
        subtitle: "Olympus Council · 议事席",
        subtitleVariant: "editorial",
        tooltip: targetRunId ? `${projectName} · ${targetRunId}` : projectName,
        dotTone,
        dotPulse,
        targetRunId,
      };
    }

    const runSubtitle = topologyProj?.run_id || targetRunId || "执行脉冲";
    const hasMonoRun = Boolean(topologyProj?.run_id || targetRunId);
    const detailSuffix = topologyProj?.title ? ` · ${topologyProj.title}` : "";
    return {
      title: projectName,
      subtitle: runSubtitle,
      subtitleVariant: hasMonoRun ? "mono" : "editorial",
      tooltip: hasMonoRun
        ? `${projectName} · ${runSubtitle}${detailSuffix}`
        : projectName,
      dotTone,
      dotPulse,
      targetRunId,
    };
  }

  if (effectiveTab === "theater") {
    return {
      title: "Olympus Council · 议事席",
      subtitle: targetRunId ?? "",
      subtitleVariant: targetRunId ? "mono" : "editorial",
      tooltip: targetRunId
        ? `Olympus Council · 议事席 · ${targetRunId}`
        : "Olympus Council · 议事席",
      dotTone,
      dotPulse,
      targetRunId,
    };
  }

  const fallbackTitle = topologyProj?.run_id || "执行脉冲";
  return {
    title: fallbackTitle,
    subtitle: topologyProj?.title?.trim() || "",
    subtitleVariant: "editorial",
    tooltip: topologyProj
      ? `${topologyProj.run_id}${topologyProj.title ? ` · ${topologyProj.title}` : ""}`
      : "执行脉冲",
    dotTone,
    dotPulse,
    targetRunId,
  };
}

/**
 * Derive T3 Code-style monochrome row summary (tiny semantic dot, ultra-thin
 * 4-stage macro progress ratio, and quiet tabular status/heartbeat text) for
 * the expanded multi-project concurrent list.
 */
export function deriveLiveStageProjectRowSummary(
  entry: LiveStageProjectEntry,
  nowMs: number = Date.now(),
  stallThresholdMs: number = LIVE_STAGE_STALL_THRESHOLD_MS,
): LiveStageProjectRowSummary {
  const liveness = deriveLiveStageProjectLiveness(entry, nowMs, stallThresholdMs);
  const dotTone = toMonochromeDotTone(liveness);
  const statusTone: "neutral" | "warn" | "bad" =
    liveness.state === "awaiting" || liveness.state === "stalled"
      ? "warn"
      : liveness.state === "failed"
        ? "bad"
        : "neutral";

  const completed = liveness.state === "idle" && isProjectEntryCompleted(entry);
  const statusText =
    liveness.state === "idle"
      ? completed
        ? "已完成"
        : "可回放"
      : liveness.heartbeatLabel;

  const totalStages = 4;
  let completedStages = 0;
  let progressRatio = 0.25;

  const topoProj = entry.selection.topologyProjection;
  const graph = topoProj?.dynamic_execution_graph;
  if (graph) {
    const { doneStages, activeStages, warnOrBadStages } =
      summarizeGraphStageBuckets(graph);
    completedStages = doneStages;
    if (doneStages >= totalStages || completed) {
      completedStages = totalStages;
      progressRatio = 1;
    } else if (doneStages === 0 && activeStages === 0 && warnOrBadStages === 0) {
      progressRatio = liveness.state === "idle" ? 1 : 0.15;
    } else {
      const fractional = doneStages + activeStages * 0.5 + warnOrBadStages * 0.35;
      progressRatio = Math.min(0.95, Math.max(0.15, fractional / totalStages));
    }
  } else if (entry.selection.theaterProjection?.deliberation_theater) {
    const phase = entry.selection.theaterProjection.deliberation_theater.phase;
    if (completed || (liveness.state === "idle" && phase === "completed")) {
      completedStages = 1;
      progressRatio = 1;
    } else {
      completedStages = phase === "completed" ? 1 : 0;
      progressRatio = phase === "completed" ? 0.3 : 0.22;
    }
  } else if (completed) {
    completedStages = totalStages;
    progressRatio = 1;
  }

  return {
    state: liveness.state,
    dotTone,
    pulse: liveness.pulse,
    progressRatio: Number(progressRatio.toFixed(2)),
    completedStages,
    totalStages,
    statusText,
    statusTone,
    stageLabel: liveness.stageLabel,
    targetRunId: resolveProjectEntryTargetRunId(entry),
  };
}

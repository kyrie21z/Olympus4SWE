import type {
  DynamicExecutionGraph as DynamicExecutionGraphData,
  DynamicGraphNode,
} from "../api/types";

export type WaveTone = "ok" | "live" | "warn" | "bad" | "muted" | "planned" | "fence";

export type WaveColumnKind =
  | "spec"
  | "wave"
  | "argus"
  | "fix"
  | "planned"
  | "fence";

export type WaveConnectorKind = "flow" | "retry" | "planned" | "fence";

export interface WaveConnector {
  kind: WaveConnectorKind;
  label: string;
  isPlanned: boolean;
}

export interface WaveColumn {
  id: string;
  kind: WaveColumnKind;
  title: string;
  subtitle?: string;
  waveIndex?: number;
  roundIndex?: number;
  tone: WaveTone;
  isFinalPass?: boolean;
  isRetryLoop?: boolean;
  isParallel?: boolean;
  nodes: DynamicGraphNode[];
  connectorBefore: WaveConnector | null;
}

export interface ContextBreadcrumbModel {
  zeus: DynamicGraphNode | null;
  hermes: DynamicGraphNode | null;
  nodes: DynamicGraphNode[];
}

export interface WaveExecutionPlan {
  context: ContextBreadcrumbModel;
  columns: WaveColumn[];
  hasRetryLoop: boolean;
  totalWorkerWaves: number;
  argusRoundCount: number;
  defaultFocusNodeId: string;
}

interface NodeTimeMeta {
  node: DynamicGraphNode;
  index: number;
  startMs: number | null;
  endMs: number | null;
  minSeq: number | null;
  maxSeq: number | null;
}

const CONCURRENCY_TOLERANCE_MS = 1500;
const PREFLIGHT_ROLE_RE =
  /^(spec|council|align|alignment|architect|planner|acceptance|design|explorer)$/i;
const SPEC_KEYWORD_RE =
  /acceptance.?spec|prepare_acceptance_spec|council|deliberat|规格|对齐/i;
const PREFLIGHT_KEYWORD_RE =
  /acceptance.?spec|prepare_acceptance_spec|council|deliberat|规格|对齐|前置探索/i;
const FIX_MARKER_RE = /\b(fix|rework|repair|patch|hotfix)\b|返工|修复/i;

export function isGhostNode(node: DynamicGraphNode): boolean {
  return (
    Boolean(node.is_planned) ||
    node.node_state === "planned" ||
    node.node_state === "fence_pending"
  );
}

export function nodeTone(node: DynamicGraphNode): WaveTone {
  if (node.node_state === "fence_pending") {
    return "fence";
  }
  if (isGhostNode(node)) {
    return "planned";
  }
  if (node.verdict === "pass" || node.status === "passed" || node.status === "completed") {
    return "ok";
  }
  if (node.verdict === "stop_loss" || node.verdict === "fail" || node.status === "failed") {
    return "bad";
  }
  if (
    node.verdict === "partial" ||
    node.verdict === "unverified_only" ||
    node.status === "warning" ||
    node.status === "paused" ||
    node.status === "cancelled"
  ) {
    return "warn";
  }
  if (node.status === "running") {
    return "live";
  }
  return "muted";
}

export function isArgusFailedOrPartial(node: DynamicGraphNode): boolean {
  return (
    node.verdict === "fail" ||
    node.verdict === "stop_loss" ||
    node.verdict === "partial" ||
    node.verdict === "unverified_only" ||
    node.status === "failed" ||
    node.status === "warning"
  );
}

function parseIsoMs(raw: string | null | undefined): number | null {
  if (!raw || typeof raw !== "string") return null;
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : null;
}

function extractTimeMeta(node: DynamicGraphNode, index: number): NodeTimeMeta {
  const actions = node.actions ?? [];
  let startMs = parseIsoMs(node.started_at);
  let endMs = parseIsoMs(node.finished_at);
  let minSeq: number | null = null;
  let maxSeq: number | null = null;

  for (const act of actions) {
    if (act.event_seq > 0) {
      minSeq = minSeq === null ? act.event_seq : Math.min(minSeq, act.event_seq);
      maxSeq = maxSeq === null ? act.event_seq : Math.max(maxSeq, act.event_seq);
    }
    const actMs = parseIsoMs(act.created_at);
    if (actMs !== null) {
      if (startMs === null) {
        startMs = actMs;
      }
    }
  }

  if (endMs === null && startMs !== null && (node.duration_ms ?? 0) > 0 && node.status !== "running") {
    endMs = startMs + (node.duration_ms ?? 0);
  }

  return { node, index, startMs, endMs, minSeq, maxSeq };
}

function compareChronological(a: NodeTimeMeta, b: NodeTimeMeta): number {
  if (a.startMs !== null && b.startMs !== null && a.startMs !== b.startMs) {
    return a.startMs - b.startMs;
  }
  if (a.minSeq !== null && b.minSeq !== null && a.minSeq !== b.minSeq) {
    return a.minSeq - b.minSeq;
  }
  return a.index - b.index;
}

function isSpecOrPreflightNode(node: DynamicGraphNode): boolean {
  if (node.kind !== "worker" || isGhostNode(node)) return false;
  if (node.plan_phase === "discover") return true;
  if (PREFLIGHT_ROLE_RE.test((node.role ?? "").trim())) return true;
  const hay = `${node.title} ${node.subtitle} ${node.node_id}`;
  return PREFLIGHT_KEYWORD_RE.test(hay);
}

function isWorkerAfterArgus(worker: NodeTimeMeta, argus: NodeTimeMeta): boolean {
  if (worker.startMs !== null && argus.startMs !== null) {
    if (worker.startMs > argus.startMs) {
      return true;
    }
    if (worker.startMs < argus.startMs) {
      return false;
    }
  }
  if (worker.minSeq !== null && argus.minSeq !== null) {
    if (worker.minSeq > argus.minSeq) {
      return true;
    }
    if (worker.minSeq < argus.minSeq) {
      return false;
    }
  }
  const hay = `${worker.node.node_id} ${worker.node.title} ${worker.node.role}`;
  if (FIX_MARKER_RE.test(hay) && isArgusFailedOrPartial(argus.node)) {
    return true;
  }
  return false;
}

function aggregateColumnTone(nodes: readonly DynamicGraphNode[]): WaveTone {
  if (nodes.some((n) => nodeTone(n) === "live")) return "live";
  if (nodes.some((n) => nodeTone(n) === "bad")) return "bad";
  if (nodes.some((n) => nodeTone(n) === "warn")) return "warn";
  if (nodes.some((n) => nodeTone(n) === "fence")) return "fence";
  if (nodes.some((n) => nodeTone(n) === "planned")) return "planned";
  if (nodes.some((n) => nodeTone(n) === "ok")) return "ok";
  return "muted";
}

function sortNodesWithinWave(metas: readonly NodeTimeMeta[]): DynamicGraphNode[] {
  return [...metas]
    .sort((a, b) => {
      const rank = (n: DynamicGraphNode) => {
        if (n.status === "running") return 0;
        if (n.status === "failed" || n.verdict === "fail" || n.verdict === "stop_loss") return 1;
        return 2;
      };
      const ra = rank(a.node);
      const rb = rank(b.node);
      if (ra !== rb) return ra - rb;
      return compareChronological(a, b);
    })
    .map((m) => m.node);
}

/**
 * Group actual workers in a single epoch into concurrent wave buckets.
 * Workers with overlapping execution intervals (or missing timestamps and no
 * mutual plan dependency) sit vertically in the same wave; workers that start
 * strictly after the previous wave ended or explicitly depend on a previous
 * worker open the next wave.
 */
function groupWorkersIntoWaves(metas: readonly NodeTimeMeta[]): NodeTimeMeta[][] {
  if (metas.length === 0) return [];
  const sorted = [...metas].sort(compareChronological);

  const keyToWave = new Map<string, number>();
  const waves: NodeTimeMeta[][] = [];

  const registerKey = (node: DynamicGraphNode, waveIdx: number) => {
    keyToWave.set(node.node_id, waveIdx);
    if (node.plan_step_id) {
      keyToWave.set(node.plan_step_id, waveIdx);
    }
  };

  for (const item of sorted) {
    let depFloor = 0;
    for (const dep of item.node.plan_depends_on ?? []) {
      const depWave = keyToWave.get(dep);
      if (depWave !== undefined) {
        depFloor = Math.max(depFloor, depWave + 1);
      }
    }

    let placedWave = -1;
    if (waves.length > 0 && waves.length - 1 >= depFloor) {
      const candidateIdx = waves.length - 1;
      const candidate = waves[candidateIdx];
      const canJoinConcurrently = (() => {
        if (item.startMs === null) {
          return true;
        }
        const hasOpenOrRunningPeer = candidate.some(
          (peer) => peer.node.status === "running" || peer.endMs === null,
        );
        if (hasOpenOrRunningPeer) {
          return true;
        }
        const maxEndMs = candidate.reduce(
          (acc, peer) => Math.max(acc, peer.endMs ?? -Infinity),
          -Infinity,
        );
        if (!Number.isFinite(maxEndMs)) {
          return true;
        }
        return item.startMs < maxEndMs + CONCURRENCY_TOLERANCE_MS;
      })();

      if (canJoinConcurrently) {
        placedWave = candidateIdx;
      }
    }

    if (placedWave === -1) {
      placedWave = Math.max(waves.length, depFloor);
      while (waves.length <= placedWave) {
        waves.push([]);
      }
    }
    waves[placedWave].push(item);
    registerKey(item.node, placedWave);
  }

  return waves.filter((bucket) => bucket.length > 0);
}

/**
 * Group planned soft-plan worker nodes by topological depth on `plan_depends_on`.
 * Keeps simple linear chains in one compact column; splits branching parallel
 * planned steps into at most 2 horizontal planned wave columns.
 */
function groupPlannedNodes(nodes: readonly DynamicGraphNode[]): DynamicGraphNode[][] {
  if (nodes.length === 0) return [];
  const stepToNode = new Map<string, DynamicGraphNode>();
  for (const n of nodes) {
    stepToNode.set(n.node_id, n);
    if (n.plan_step_id) {
      stepToNode.set(n.plan_step_id, n);
    }
  }

  const depthCache = new Map<string, number>();
  const computeDepth = (node: DynamicGraphNode, visiting: Set<string>): number => {
    const cached = depthCache.get(node.node_id);
    if (cached !== undefined) return cached;
    if (visiting.has(node.node_id)) return 0;
    visiting.add(node.node_id);
    let depth = 0;
    for (const dep of node.plan_depends_on ?? []) {
      const target = stepToNode.get(dep);
      if (target && target.node_id !== node.node_id) {
        depth = Math.max(depth, computeDepth(target, visiting) + 1);
      }
    }
    visiting.delete(node.node_id);
    depthCache.set(node.node_id, depth);
    return depth;
  };

  const buckets = new Map<number, DynamicGraphNode[]>();
  for (const n of nodes) {
    const d = computeDepth(n, new Set());
    const list = buckets.get(d) ?? [];
    list.push(n);
    buckets.set(d, list);
  }

  const orderedLevels = [...buckets.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([, list]) => list);

  const hasParallelBranch = orderedLevels.some((lvl) => lvl.length >= 2);
  if (orderedLevels.length <= 1 || !hasParallelBranch) {
    return [orderedLevels.flat()];
  }

  // Cap planned waves at 2 columns so ghost steps never crowd out live waves.
  if (orderedLevels.length > 2) {
    return [orderedLevels[0], orderedLevels.slice(1).flat()];
  }
  return orderedLevels;
}

export function selectDefaultFocusNodeId(nodes: readonly DynamicGraphNode[]): string {
  const actuals = nodes.filter((n) => !isGhostNode(n));
  const runningArgus = [...actuals]
    .reverse()
    .find((n) => n.kind === "argus" && n.status === "running");
  if (runningArgus) return runningArgus.node_id;

  const runningWorker = [...actuals]
    .reverse()
    .find((n) => n.kind === "worker" && n.status === "running");
  if (runningWorker) return runningWorker.node_id;

  const runningAny = [...actuals].reverse().find((n) => n.status === "running");
  if (runningAny) return runningAny.node_id;

  // Prefer the latest Argus verdict (latest red-card FAIL/stop_loss if unresolved,
  // or latest PASS if verification converged).
  const latestArgus = [...actuals].reverse().find((n) => n.kind === "argus");
  if (latestArgus) return latestArgus.node_id;

  const latestFailedWorker = [...actuals]
    .reverse()
    .find((n) => n.kind === "worker" && (n.status === "failed" || n.verdict === "fail"));
  if (latestFailedWorker) return latestFailedWorker.node_id;

  const latestWorker = [...actuals].reverse().find((n) => n.kind === "worker");
  if (latestWorker) return latestWorker.node_id;

  return (
    actuals.find((n) => n.kind === "hermes")?.node_id ??
    actuals.find((n) => n.kind === "zeus")?.node_id ??
    nodes[0]?.node_id ??
    ""
  );
}

export function buildWaveExecutionPlan(graph: DynamicExecutionGraphData): WaveExecutionPlan {
  const allNodes = graph.nodes ?? [];
  const zeus = allNodes.find((n) => n.kind === "zeus") ?? null;
  const hermes = allNodes.find((n) => n.kind === "hermes") ?? null;
  const contextNodes = [zeus, hermes].filter((n): n is DynamicGraphNode => n !== null);

  const actualWorkers = allNodes
    .map((node, index) => ({ node, index }))
    .filter(({ node }) => node.kind === "worker" && !isGhostNode(node))
    .map(({ node, index }) => extractTimeMeta(node, index));

  const plannedWorkers = allNodes.filter((n) => n.kind === "worker" && isGhostNode(n));

  const actualArgus = allNodes
    .map((node, index) => ({ node, index }))
    .filter(({ node }) => node.kind === "argus" && !isGhostNode(node))
    .map(({ node, index }) => extractTimeMeta(node, index))
    .sort((a, b) => {
      const ra = a.node.round_index ?? Number.POSITIVE_INFINITY;
      const rb = b.node.round_index ?? Number.POSITIVE_INFINITY;
      if (ra !== rb) return ra - rb;
      return compareChronological(a, b);
    });

  const fenceNodes = allNodes.filter(
    (n) => (n.kind === "argus" || n.kind === "delivery") && isGhostNode(n),
  );

  // Partition actual workers into pre-Argus vs post-Argus fix epochs.
  const preArgusWorkers: NodeTimeMeta[] = [];
  const fixWorkersByArgusIdx = new Map<number, NodeTimeMeta[]>();

  if (actualArgus.length === 0) {
    preArgusWorkers.push(...actualWorkers);
  } else {
    for (const w of actualWorkers) {
      let matchedArgusIdx = -1;
      for (let i = 0; i < actualArgus.length; i += 1) {
        if (isWorkerAfterArgus(w, actualArgus[i])) {
          matchedArgusIdx = i;
        }
      }
      if (matchedArgusIdx >= 0) {
        const list = fixWorkersByArgusIdx.get(matchedArgusIdx) ?? [];
        list.push(w);
        fixWorkersByArgusIdx.set(matchedArgusIdx, list);
      } else {
        preArgusWorkers.push(w);
      }
    }
  }

  // Separate Phase 0 (spec / council / pre-flight discover) from implementation waves.
  const implWorkerIds = new Set<string>();
  const rawSpecCandidates: NodeTimeMeta[] = [];
  const rawImplCandidates: NodeTimeMeta[] = [];

  for (const w of preArgusWorkers) {
    if (isSpecOrPreflightNode(w.node)) {
      rawSpecCandidates.push(w);
    } else {
      rawImplCandidates.push(w);
      implWorkerIds.add(w.node.node_id);
      if (w.node.plan_step_id) implWorkerIds.add(w.node.plan_step_id);
    }
  }

  const phase0Nodes: NodeTimeMeta[] = [];
  for (const cand of rawSpecCandidates) {
    const dependsOnImpl = (cand.node.plan_depends_on ?? []).some((d) => implWorkerIds.has(d));
    if (dependsOnImpl) {
      rawImplCandidates.push(cand);
    } else {
      phase0Nodes.push(cand);
    }
  }

  const columns: WaveColumn[] = [];
  let waveCounter = 0;

  // 1) Optional Phase 0: Spec / Council / Pre-flight Discover
  if (phase0Nodes.length > 0) {
    const sortedPhase0 = sortNodesWithinWave(phase0Nodes);
    const hasSpecMarker = sortedPhase0.some((n) =>
      SPEC_KEYWORD_RE.test(`${n.role} ${n.title} ${n.subtitle} ${n.node_id}`),
    );
    columns.push({
      id: "phase-0",
      kind: "spec",
      title: hasSpecMarker ? "规格前置 / Council" : "前置探索 / 规格",
      subtitle: "Phase 0",
      tone: aggregateColumnTone(sortedPhase0),
      isParallel: sortedPhase0.length >= 2,
      nodes: sortedPhase0,
      connectorBefore: null,
    });
  }

  // 2) Pre-Argus Implementation Waves (Wave 1 .. Wave K)
  const implWaves = groupWorkersIntoWaves(rawImplCandidates);
  for (const bucket of implWaves) {
    waveCounter += 1;
    const ordered = sortNodesWithinWave(bucket);
    const isFirstCol = columns.length === 0;
    const prevKind = columns[columns.length - 1]?.kind;
    columns.push({
      id: `wave-${waveCounter}`,
      kind: "wave",
      title: `施工波次 ${waveCounter}`,
      subtitle: ordered.length >= 2 ? `并发 ${ordered.length}` : undefined,
      waveIndex: waveCounter,
      tone: aggregateColumnTone(ordered),
      isParallel: ordered.length >= 2,
      nodes: ordered,
      connectorBefore: isFirstCol
        ? null
        : {
            kind: "flow",
            label: prevKind === "spec" ? "派工施工" : "下一波次",
            isPlanned: false,
          },
    });
  }

  // 3) Argus Verification Rounds interleaved with Post-Argus Fix Waves
  const hasRetryLoop =
    actualArgus.length > 1 ||
    fixWorkersByArgusIdx.size > 0 ||
    actualArgus.some((a) => isArgusFailedOrPartial(a.node));

  for (let i = 0; i < actualArgus.length; i += 1) {
    const argusMeta = actualArgus[i];
    const argusNode = argusMeta.node;
    const roundNum = argusNode.round_index ?? i + 1;
    const prevCol = columns[columns.length - 1] ?? null;

    let connectorBefore: WaveConnector | null = null;
    if (prevCol !== null) {
      if (prevCol.kind === "argus") {
        const prevFailed = prevCol.nodes.some(isArgusFailedOrPartial);
        connectorBefore = prevFailed
          ? { kind: "retry", label: "红牌返工", isPlanned: false }
          : { kind: "flow", label: "复验", isPlanned: false };
      } else if (prevCol.kind === "fix") {
        connectorBefore = { kind: "flow", label: "复验", isPlanned: false };
      } else {
        connectorBefore = { kind: "flow", label: "独立验货", isPlanned: false };
      }
    }

    const isPass = argusNode.verdict === "pass" || argusNode.status === "passed";
    const isStopLoss = argusNode.verdict === "stop_loss";
    const isFail = argusNode.verdict === "fail" || argusNode.status === "failed";
    const isPartial =
      argusNode.verdict === "partial" || argusNode.verdict === "unverified_only";

    const argusTitle =
      actualArgus.length > 1 ? `Argus · R${roundNum}` : "Argus · 独立验货";
    const argusSubtitle = isPass
      ? "PASS 收束"
      : isStopLoss
        ? "2 轮止损"
        : isFail
          ? "红牌打回"
          : isPartial
            ? "部分通过"
            : argusNode.status === "running"
              ? "验货中"
              : undefined;

    columns.push({
      id: `argus-r${roundNum}-${i}`,
      kind: "argus",
      title: argusTitle,
      subtitle: argusSubtitle,
      roundIndex: roundNum,
      tone: nodeTone(argusNode),
      isFinalPass: isPass && i === actualArgus.length - 1,
      isRetryLoop: hasRetryLoop,
      isParallel: false,
      nodes: [argusNode],
      connectorBefore,
    });

    const fixList = fixWorkersByArgusIdx.get(i) ?? [];
    if (fixList.length > 0) {
      const fixWaves = groupWorkersIntoWaves(fixList);
      const nextRound = actualArgus[i + 1]?.node.round_index ?? (i + 1 < actualArgus.length ? i + 2 : null);
      for (let fIdx = 0; fIdx < fixWaves.length; fIdx += 1) {
        waveCounter += 1;
        const orderedFix = sortNodesWithinWave(fixWaves[fIdx]);
        const fixLabel =
          nextRound !== null
            ? `返工修复 · R${roundNum}→R${nextRound}`
            : `返工修复 · R${roundNum}`;
        columns.push({
          id: `fix-r${roundNum}-${fIdx}`,
          kind: "fix",
          title: fixLabel,
          subtitle: orderedFix.length >= 2 ? `并发 ${orderedFix.length}` : "定点修复",
          waveIndex: waveCounter,
          roundIndex: roundNum,
          tone: aggregateColumnTone(orderedFix),
          isRetryLoop: true,
          isParallel: orderedFix.length >= 2,
          nodes: orderedFix,
          connectorBefore:
            fIdx === 0
              ? {
                  kind: "retry",
                  label: isArgusFailedOrPartial(argusNode) ? "红牌返工" : "后续修复",
                  isPlanned: false,
                }
              : {
                  kind: "flow",
                  label: "下一波次",
                  isPlanned: false,
                },
        });
      }
    }
  }

  // 4) Planned Soft-Plan Waves (update_plan ghosts)
  const plannedGroups = groupPlannedNodes(plannedWorkers);
  for (let pIdx = 0; pIdx < plannedGroups.length; pIdx += 1) {
    const group = plannedGroups[pIdx];
    const isFirstCol = columns.length === 0;
    columns.push({
      id: `planned-${pIdx + 1}`,
      kind: "planned",
      title:
        plannedGroups.length > 1 ? `计划波次 ${pIdx + 1}` : "待派工计划",
      subtitle: group.length >= 2 ? `${group.length} 步` : undefined,
      tone: "planned",
      isParallel: group.length >= 2,
      nodes: group,
      connectorBefore: isFirstCol
        ? null
        : {
            kind: "planned",
            label: pIdx === 0 ? "计划路线" : "计划依赖",
            isPlanned: true,
          },
    });
  }

  // 5) Deterministic Tail Physical Fences (fence:argus-verify, fence:l0-delivery)
  if (fenceNodes.length > 0) {
    const isFirstCol = columns.length === 0;
    columns.push({
      id: "tail-fences",
      kind: "fence",
      title: "必过护栏 · 验货与交付",
      subtitle: `${fenceNodes.length} 道`,
      tone: "fence",
      isParallel: false,
      nodes: fenceNodes,
      connectorBefore: isFirstCol
        ? null
        : {
            kind: "fence",
            label: "必过护栏",
            isPlanned: true,
          },
    });
  }

  return {
    context: {
      zeus,
      hermes,
      nodes: contextNodes,
    },
    columns,
    hasRetryLoop,
    totalWorkerWaves: waveCounter,
    argusRoundCount: actualArgus.length,
    defaultFocusNodeId: selectDefaultFocusNodeId(allNodes),
  };
}

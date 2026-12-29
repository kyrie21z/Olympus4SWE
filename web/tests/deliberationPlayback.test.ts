import assert from "node:assert/strict";
import test from "node:test";

import type {
  DeliberationTheaterProjection,
  RunProjection,
  TheaterUtterance,
} from "../src/api/types.ts";
import {
  LIVE_STAGE_STALL_THRESHOLD_MS,
  MAX_BUBBLE_DURATION_MS,
  MIN_BUBBLE_DURATION_MS,
  advanceNextUtterance,
  buildLiveStageProjectEntries,
  computeUtteranceDurationMs,
  createInitialPlaybackState,
  deriveLiveStageHeaderModel,
  deriveLiveStageProjectLiveness,
  deriveLiveStageProjectRowSummary,
  deriveLiveStageTriggerSummary,
  deriveSeatVisuals,
  deriveVisibleCritiqueEdges,
  ingestTheaterUpdate,
  isProjectionActivelyExecuting,
  resolveCritiqueTargets,
  resolveProjectEntryTargetRunId,
  restartReplay,
  selectLiveStageTarget,
  skipToAllStatic,
  tickPlayback,
  togglePausePlayback,
  type LiveStageProjectEntry,
} from "../src/lib/deliberationPlayback.ts";

function mkUtterance(
  id: string,
  role: TheaterUtterance["agent_role"],
  phase: TheaterUtterance["phase"],
  orderIndex: number,
  summary: string,
  critiques: TheaterUtterance["critiques"] = [],
): TheaterUtterance {
  return {
    utterance_id: id,
    round_index: 0,
    phase,
    agent_role: role,
    agent_label: role,
    speech_summary: summary,
    key_points: ["要点一"],
    critiques,
    completed_at: `2026-12-28T08:00:0${orderIndex + 1}Z`,
    duration_ms: 1200,
    event_seq: orderIndex + 1,
    order_index: orderIndex,
    status: "completed",
  };
}

function mkLiveTheater(
  utterances: TheaterUtterance[],
  overrides: Partial<DeliberationTheaterProjection> = {},
): DeliberationTheaterProjection {
  const edges = utterances.flatMap((u) => u.critiques ?? []);
  return {
    run_id: "run-delib-1",
    round_index: 0,
    total_rounds: 1,
    phase: "investigating",
    is_live: true,
    is_completed: false,
    source: "events",
    captain_assignment: {
      round_index: 0,
      problem_framing: "设计不抢话漫画剧场",
      key_tensions: ["并发计算 vs 串行阅读"],
      mandates: [],
    },
    seats: [
      { role: "captain", label: "总控队长", status: "done", utterance_count: 1 },
      { role: "researcher", label: "事实调研", status: "thinking", utterance_count: 0 },
      { role: "logician", label: "逻辑推演", status: "thinking", utterance_count: 0 },
      { role: "contrarian", label: "反共识审视", status: "done", utterance_count: 1 },
    ],
    utterances,
    cross_critique_edges: edges,
    resolved_conflict_count: 0,
    pending_decision_count: 1,
    executive_summary: null,
    ...overrides,
  };
}

test("FIFO non-interrupting rule: B and C arriving while A speaks strictly queue without overlap", () => {
  const uttA = mkUtterance("u-a", "contrarian", "investigate", 0, "反共识先完成调研并开始发言。");
  const initialTheater = mkLiveTheater([uttA]);
  let state = createInitialPlaybackState(initialTheater);

  assert.equal(state.mode, "live_queue");
  assert.equal(state.activeUtteranceId, "u-a");
  assert.deepEqual(state.queue, []);
  assert.ok(
    state.activeDurationMs >= MIN_BUBBLE_DURATION_MS &&
      state.activeDurationMs <= MAX_BUBBLE_DURATION_MS,
  );

  // Advance halfway through A's bubble, then B (researcher) and C (logician) complete!
  state = tickPlayback(state, 1000, initialTheater);
  const uttB = mkUtterance("u-b", "researcher", "investigate", 1, "调研员稍后完成并进入排队。");
  const uttC = mkUtterance("u-c", "logician", "investigate", 2, "逻辑官最后完成并排在 B 之后。");
  const updatedTheater = mkLiveTheater([uttA, uttB, uttC], {
    seats: [
      { role: "captain", label: "总控队长", status: "done", utterance_count: 1 },
      { role: "researcher", label: "事实调研", status: "done", utterance_count: 1 },
      { role: "logician", label: "逻辑推演", status: "done", utterance_count: 1 },
      { role: "contrarian", label: "反共识审视", status: "done", utterance_count: 1 },
    ],
  });

  state = ingestTheaterUpdate(state, updatedTheater);

  // A MUST stay active uninterrupted; B and C strictly wait in FIFO queue.
  assert.equal(state.activeUtteranceId, "u-a");
  assert.deepEqual(state.queue, ["u-b", "u-c"]);

  const visuals = deriveSeatVisuals(state, updatedTheater);
  const speakingSeats = Object.values(visuals).filter((s) => s.visual === "speaking");
  assert.equal(speakingSeats.length, 1);
  assert.equal(speakingSeats[0]?.role, "contrarian");
  assert.equal(visuals.researcher.visual, "queued");
  assert.equal(visuals.researcher.queuePosition, 1);
  assert.equal(visuals.logician.visual, "queued");
  assert.equal(visuals.logician.queuePosition, 2);

  // When backend omits explicit seat labels, fallback defaults use Olympus Council titles.
  const fallbackVisuals = deriveSeatVisuals(state, { ...updatedTheater, seats: [] });
  assert.equal(fallbackVisuals.captain.label, "Captain · 主持收口");
  assert.equal(fallbackVisuals.researcher.label, "Researcher · 梳理场景");
  assert.equal(fallbackVisuals.logician.label, "Logician · 核查边界");
  assert.equal(fallbackVisuals.contrarian.label, "Critic · 反方挑刺");

  // Broadcast ("all") fans out to the 3 non-sender seats; self-loops emit zero edges.
  assert.deepEqual(resolveCritiqueTargets("contrarian", "all"), [
    "captain",
    "researcher",
    "logician",
  ]);
  assert.deepEqual(resolveCritiqueTargets("captain", "all"), [
    "researcher",
    "logician",
    "contrarian",
  ]);
  assert.deepEqual(resolveCritiqueTargets("captain", "captain"), []);
  assert.deepEqual(resolveCritiqueTargets("contrarian", "researcher"), ["researcher"]);

  // Finish A -> B becomes sole speaker, C stays queued at #1
  state = tickPlayback(state, state.activeRemainingMs + 50, updatedTheater);
  assert.equal(state.activeUtteranceId, "u-b");
  assert.deepEqual(state.queue, ["u-c"]);
  assert.deepEqual(state.spokenIds, ["u-a"]);

  const visualsB = deriveSeatVisuals(state, updatedTheater);
  assert.equal(visualsB.researcher.visual, "speaking");
  assert.equal(visualsB.logician.visual, "queued");
  assert.equal(visualsB.logician.queuePosition, 1);
  assert.equal(visualsB.contrarian.visual, "done");

  // Finish B -> C becomes sole speaker
  state = tickPlayback(state, state.activeRemainingMs + 50, updatedTheater);
  assert.equal(state.activeUtteranceId, "u-c");
  assert.deepEqual(state.queue, []);
  assert.deepEqual(state.spokenIds, ["u-a", "u-b"]);
});

test("adaptive duration stays strictly within 2800-4000ms", () => {
  const shortMs = computeUtteranceDurationMs({
    speech_summary: "简短结论。",
    key_points: [],
    critiques: [],
  });
  const midMs = computeUtteranceDurationMs({
    speech_summary:
      "这是一段中等长度的架构评审结论，用于验证字数自适应时长能够平滑落在区间中段。",
    key_points: ["要点一：确保不抢话", "要点二：保持左侧舞台留白"],
    critiques: [],
  });
  const longMs = computeUtteranceDurationMs({
    speech_summary:
      "这是一段非常详细的架构评审结论，包含多个维度的边界条件、状态机不变式与回退策略说明，长度远超常规单句摘要，用于验证上限钳位。" +
      "同时还涵盖了历史 artifact 兼容回填、双主题暖石色彩对比度、宽窄屏抽屉自适应以及并发事件乱序到达时的确定性时间戳排序保障。",
    key_points: [
      "要点一：严格遵守 v0.4.1 限写域零冲突隔离",
      "要点二：队列中待发言角色明确显示排队编号且绝不覆盖当前气泡",
      "要点三：支持暂停、下一句、展开全部与一键重播控制条",
    ],
    critiques: [
      {
        edge_id: "e1",
        round_index: 0,
        from_agent: "contrarian",
        to_agent: "logician",
        topic: "并发边界",
        summary: "需要防御并发乱序到达",
        severity: "high",
      },
    ],
  });

  assert.equal(shortMs, MIN_BUBBLE_DURATION_MS);
  assert.ok(midMs > MIN_BUBBLE_DURATION_MS && midMs < MAX_BUBBLE_DURATION_MS);
  assert.equal(longMs, MAX_BUBBLE_DURATION_MS);
  assert.ok(shortMs < midMs && midMs < longMs);
});

test("pause, next, skip-to-static, and replay transitions work deterministically", () => {
  const utt1 = mkUtterance("u1", "captain", "decompose", 0, "队长派题。");
  const utt2 = mkUtterance("u2", "contrarian", "debate", 1, "反共识向逻辑官指出问题。", [
    {
      edge_id: "edge-1",
      round_index: 0,
      from_agent: "contrarian",
      to_agent: "logician",
      topic: "边界校验",
      summary: "向逻辑官指出：需防御空队列重播。",
      severity: "high",
      resolved: true,
    },
  ]);
  const completedTheater = mkLiveTheater([utt1, utt2], {
    phase: "completed",
    is_live: false,
    is_completed: true,
    executive_summary: "讨论已收敛。",
  });

  // Completed runs default directly to static full view (never forcing wait)
  let state = createInitialPlaybackState(completedTheater);
  assert.equal(state.mode, "completed_static");
  assert.deepEqual(state.spokenIds, ["u1", "u2"]);
  assert.equal(deriveVisibleCritiqueEdges(state, completedTheater).length, 1);

  // One-click replay starts cleanly at u1 with u2 queued
  state = restartReplay(completedTheater);
  assert.equal(state.mode, "replaying");
  assert.equal(state.activeUtteranceId, "u1");
  assert.deepEqual(state.queue, ["u2"]);
  assert.equal(deriveVisibleCritiqueEdges(state, completedTheater).length, 0);

  // Pause freezes remaining time
  state = togglePausePlayback(state);
  assert.equal(state.mode, "paused");
  const frozenRemaining = state.activeRemainingMs;
  state = tickPlayback(state, 1500, completedTheater);
  assert.equal(state.activeRemainingMs, frozenRemaining);

  // Next advances cleanly to u2 and highlights its cross-critique edge
  state = advanceNextUtterance(state, completedTheater);
  assert.equal(state.activeUtteranceId, "u2");
  const edgesAtU2 = deriveVisibleCritiqueEdges(state, completedTheater);
  assert.equal(edgesAtU2.length, 1);
  assert.equal(edgesAtU2[0]?.isActive, true);

  // Resume + skip expands everything immediately without blocking pending decisions
  state = togglePausePlayback(state);
  assert.equal(state.mode, "replaying");
  state = skipToAllStatic(state, completedTheater);
  assert.equal(state.mode, "completed_static");
  assert.equal(state.activeUtteranceId, null);
  assert.deepEqual(state.queue, []);
  assert.deepEqual(state.spokenIds, ["u1", "u2"]);
  assert.equal(completedTheater.pending_decision_count, 1);
});

test("selectLiveStageTarget auto-switches between DeliberationTheater and Execute topology", () => {
  const alignProj = {
    run_id: "align-01",
    status: "awaiting_human",
    updated_at: "2026-12-28T08:05:00Z",
    deliberation_theater: mkLiveTheater([], {
      run_id: "align-01",
      is_live: false,
      is_completed: true,
      phase: "completed",
    }),
    dynamic_execution_graph: null,
    hermes_workers: [],
  } as unknown as RunProjection;

  const orchProj = {
    run_id: "orch-02",
    status: "running",
    updated_at: "2026-12-28T08:10:00Z",
    deliberation_theater: null,
    dynamic_execution_graph: {
      nodes: [
        {
          node_id: "w1",
          kind: "worker",
          label: "Builder",
          status: "running",
        },
      ],
      edges: [],
    },
    hermes_workers: [],
  } as unknown as RunProjection;

  // Align only -> theater
  const alignOnly = selectLiveStageTarget({
    candidateRunIds: ["align-01"],
    projectionsByRunId: { "align-01": alignProj },
  });
  assert.equal(alignOnly.recommendedTab, "theater");
  assert.equal(alignOnly.hasBoth, false);

  // Active Execute orch-* present alongside Align -> auto-switches to topology & shows tab toggle
  const bothActive = selectLiveStageTarget({
    candidateRunIds: ["orch-02", "align-01"],
    projectionsByRunId: { "align-01": alignProj, "orch-02": orchProj },
  });
  assert.equal(bothActive.recommendedTab, "topology");
  assert.equal(bothActive.hasBoth, true);
  assert.equal(bothActive.isLiveActivity, true);
  assert.equal(bothActive.theaterRunId, "align-01");
  assert.equal(bothActive.topologyRunId, "orch-02");
});

test("completed brownfield explorer orch-* never hijacks live DeliberationTheater or triggers active polling", () => {
  const finishedExplorerOrch = {
    run_id: "orch-explorer-01",
    workflow_name: "hermes_orchestrator",
    status: "running", // shared container stays running after explorer completes
    updated_at: "2026-12-28T08:01:00Z",
    deliberation_theater: null,
    dynamic_execution_graph: {
      nodes: [
        { node_id: "zeus", kind: "zeus", label: "Zeus", status: "completed" },
        { node_id: "hermes", kind: "hermes", label: "Hermes", status: "running" },
        { node_id: "wrk-exp", kind: "worker", label: "Explorer", status: "completed" },
      ],
      edges: [],
    },
    hermes_workers: [{ worker_id: "wrk-exp", status: "completed" }],
    post_dag: null,
  } as unknown as RunProjection;

  const liveAlignProj = {
    run_id: "align-live-02",
    workflow_name: "product_blueprint",
    status: "running",
    updated_at: "2026-12-28T08:02:00Z",
    deliberation_theater: mkLiveTheater(
      [mkUtterance("u-live", "captain", "decompose", 0, "队长正在派题。")],
      { run_id: "align-live-02", is_live: true, is_completed: false },
    ),
    dynamic_execution_graph: null,
    hermes_workers: [],
    post_dag: null,
  } as unknown as RunProjection;

  assert.equal(isProjectionActivelyExecuting(finishedExplorerOrch), false);

  const selection = selectLiveStageTarget({
    candidateRunIds: ["orch-explorer-01", "align-live-02"],
    projectionsByRunId: {
      "orch-explorer-01": finishedExplorerOrch,
      "align-live-02": liveAlignProj,
    },
  });
  assert.equal(selection.recommendedTab, "theater");
  assert.equal(selection.hasBoth, true);
  assert.equal(selection.isLiveActivity, true);
});

test("live pause -> next on last speaker resumes newly arrived utterances and converges cleanly on completion", () => {
  const u1 = mkUtterance("u1", "captain", "decompose", 0, "队长派题。");
  const live1 = mkLiveTheater([u1]);
  let state = createInitialPlaybackState(live1);

  // Pause then click Next while queue is empty -> activeUtteranceId becomes null
  state = togglePausePlayback(state, live1);
  assert.equal(state.mode, "paused");
  state = advanceNextUtterance(state, live1);
  assert.equal(state.mode, "paused");
  assert.equal(state.activeUtteranceId, null);
  assert.deepEqual(state.spokenIds, ["u1"]);

  // Branch A: New utterance arrives while paused, then user resumes -> must pop u2 immediately
  const u2 = mkUtterance("u2", "researcher", "investigate", 1, "调研员完成汇报。");
  const live2 = mkLiveTheater([u1, u2]);
  const withArrival = ingestTheaterUpdate(state, live2);
  assert.deepEqual(withArrival.queue, ["u2"]);
  assert.equal(withArrival.activeUtteranceId, null);

  const resumed = togglePausePlayback(withArrival, live2);
  assert.equal(resumed.mode, "live_queue");
  assert.equal(resumed.activeUtteranceId, "u2");
  assert.deepEqual(resumed.queue, []);
  assert.ok(resumed.activeRemainingMs >= MIN_BUBBLE_DURATION_MS);

  // Branch B: Round finishes with no new utterances while paused with empty queue -> converges to completed_static
  const finished = mkLiveTheater([u1], {
    phase: "completed",
    is_live: false,
    is_completed: true,
    executive_summary: "已收敛。",
  });
  const settled = ingestTheaterUpdate(state, finished);
  assert.equal(settled.mode, "completed_static");
  assert.equal(settled.pausedFrom, null);
});

test("deriveLiveStageProjectLiveness distinguishes healthy (<90s), stalled (>=90s), awaiting, failed, and replay", () => {
  const nowMs = Date.parse("2026-12-28T10:05:00Z");

  const mkEntry = (
    projOverrides: Record<string, unknown>,
    opts: {
      recommendedTab?: "theater" | "topology";
      isLiveActivity?: boolean;
      statusLabel?: LiveStageProjectEntry["statusLabel"];
      latestUpdatedAtMs?: number;
    } = {},
  ): LiveStageProjectEntry => {
    const tab = opts.recommendedTab ?? "topology";
    const proj = {
      run_id: "orch-live-1",
      status: "running",
      updated_at: "2026-12-28T10:04:52Z",
      events: [],
      dynamic_execution_graph: { nodes: [], edges: [] },
      ...projOverrides,
    } as unknown as RunProjection;
    return {
      projectKey: "proj:blacknote-v2",
      projectId: "proj-bn",
      projectSlug: "blacknote-v2",
      label: "blacknote-v2",
      statusLabel: opts.statusLabel ?? (tab === "theater" ? "讨论中" : "执行中"),
      latestUpdatedAtMs: opts.latestUpdatedAtMs ?? Date.parse(proj.updated_at),
      selection: {
        theaterRunId: tab === "theater" ? proj.run_id : null,
        theaterProjection: tab === "theater" ? proj : null,
        topologyRunId: tab === "topology" ? proj.run_id : null,
        topologyProjection: tab === "topology" ? proj : null,
        recommendedTab: tab,
        hasBoth: false,
        isLiveActivity: opts.isLiveActivity ?? true,
      },
    };
  };

  // 1. Healthy running (< 90s heartbeat): pulsing live dot + "活跃 8s 前"
  const healthy = deriveLiveStageProjectLiveness(
    mkEntry({ updated_at: "2026-12-28T10:04:52Z" }),
    nowMs,
  );
  assert.equal(healthy.state, "healthy");
  assert.equal(healthy.dotTone, "live");
  assert.equal(healthy.pulse, true);
  assert.equal(healthy.heartbeatLabel, "活跃 8s 前");
  assert.equal(healthy.ageSeconds, 8);

  // 1b. Freshest event timestamp overrides older projection updated_at
  const eventFresh = deriveLiveStageProjectLiveness(
    mkEntry({
      updated_at: "2026-12-28T10:00:00Z",
      events: [{ event_seq: 1, event_type: "worker_tick", actor: "hermes", created_at: "2026-12-28T10:04:48Z" }],
    }),
    nowMs,
  );
  assert.equal(eventFresh.state, "healthy");
  assert.equal(eventFresh.heartbeatLabel, "活跃 12s 前");

  // 2. Stalled running (exact >= 90s boundary & multi-minute stall): amber warn dot + "停滞 Xm"
  assert.equal(LIVE_STAGE_STALL_THRESHOLD_MS, 90_000);
  const stalled90s = deriveLiveStageProjectLiveness(
    mkEntry({ updated_at: "2026-12-28T10:03:30Z" }),
    nowMs,
  );
  assert.equal(stalled90s.state, "stalled");
  assert.equal(stalled90s.dotTone, "warn");
  assert.equal(stalled90s.pulse, false);
  assert.equal(stalled90s.heartbeatLabel, "停滞 1m");

  const stalled3m = deriveLiveStageProjectLiveness(
    mkEntry({ updated_at: "2026-12-28T10:01:40Z" }),
    nowMs,
  );
  assert.equal(stalled3m.state, "stalled");
  assert.equal(stalled3m.heartbeatLabel, "停滞 3m");

  // 3a. Interrupted / failed run: red bad dot + "已中断"
  const failed = deriveLiveStageProjectLiveness(
    mkEntry({ status: "failed", updated_at: "2026-12-28T10:04:55Z" }, { isLiveActivity: false }),
    nowMs,
  );
  assert.equal(failed.state, "failed");
  assert.equal(failed.dotTone, "bad");
  assert.equal(failed.pulse, false);
  assert.equal(failed.heartbeatLabel, "已中断");

  // 3b. Paused / awaiting_human run: amber warn dot + "待拍板"
  const awaiting = deriveLiveStageProjectLiveness(
    mkEntry({ status: "awaiting_human", updated_at: "2026-12-28T10:04:50Z" }, { isLiveActivity: false }),
    nowMs,
  );
  assert.equal(awaiting.state, "awaiting");
  assert.equal(awaiting.dotTone, "warn");
  assert.equal(awaiting.pulse, false);
  assert.equal(awaiting.heartbeatLabel, "待拍板");

  // 4. Completed / replayable run: calm ok dot + "可回放"
  const replay = deriveLiveStageProjectLiveness(
    mkEntry(
      { status: "completed", updated_at: "2026-12-28T09:50:00Z" },
      { isLiveActivity: false, statusLabel: "执行拓扑" },
    ),
    nowMs,
  );
  assert.equal(replay.state, "idle");
  assert.equal(replay.dotTone, "ok");
  assert.equal(replay.pulse, false);
  assert.equal(replay.heartbeatLabel, "可回放");

  // 5. Trigger summary & L2 target run resolution for single vs multi-project
  const entryA = mkEntry({ run_id: "align-bn-1" }, { recommendedTab: "theater", isLiveActivity: true });
  const entryB = mkEntry({ run_id: "orch-api-1" }, { recommendedTab: "topology", isLiveActivity: true });
  assert.equal(resolveProjectEntryTargetRunId(entryA), "align-bn-1");
  assert.equal(resolveProjectEntryTargetRunId(entryB), "orch-api-1");

  const multiSummary = deriveLiveStageTriggerSummary({
    selection: entryB.selection,
    projectEntries: [entryA, entryB],
    effectiveTab: "topology",
  });
  assert.equal(multiSummary.primaryLabel, "2 个项目推进中");
  assert.equal(multiSummary.secondaryLabel, "执行拓扑");
  assert.equal(multiSummary.targetRunId, "orch-api-1");

  const singleSummary = deriveLiveStageTriggerSummary({
    selection: entryA.selection,
    projectEntries: [entryA],
    effectiveTab: "theater",
  });
  assert.equal(singleSummary.primaryLabel, "多体讨论");
  assert.equal(singleSummary.secondaryLabel, "进行中");
  assert.equal(singleSummary.targetRunId, "align-bn-1");
});

test("liveness handles idle shared orch-*, hermes_workers last_activity_at, sibling isolation, and pending escalations", () => {
  const nowMs = Date.parse("2026-12-28T10:05:00Z");

  // 1. Completed shared hermes_orchestrator (status stays "running" in DB, all workers completed)
  //    MUST stay "idle" ("可回放") at both 10s and 300s, never healthy or stalled.
  const finishedOrch = {
    run_id: "orch-finished-1",
    workflow_name: "hermes_orchestrator",
    status: "running",
    updated_at: "2026-12-28T10:04:50Z",
    events: [],
    dynamic_execution_graph: {
      nodes: [
        { id: "zeus", kind: "zeus", status: "running", label: "Zeus" },
        { id: "wrk-1", kind: "worker", status: "completed", label: "Done" },
      ],
      edges: [],
    },
    hermes_workers: [{ worker_id: "wrk-1", status: "completed", updated_at: "2026-12-28T10:04:50Z" }],
    post_dag: null,
  } as unknown as RunProjection;

  const finishedEntries = buildLiveStageProjectEntries({
    orderedChapters: [
      {
        delegations: [
          {
            delegation_id: "del-fin",
            project_id: "proj-fin",
            project_slug: "fin-app",
            status: "completed",
            dispatched_run_ids: ["orch-finished-1"],
          },
        ],
        escalations: [],
      },
    ],
    matchedRunIdsByDelegation: {},
    projectionsByRunId: { "orch-finished-1": finishedOrch },
    pendingEscalations: [],
  });
  assert.equal(finishedEntries.length, 1);
  assert.equal(finishedEntries[0]?.selection.isLiveActivity, false);
  const idle10s = deriveLiveStageProjectLiveness(finishedEntries[0]!, nowMs);
  assert.equal(idle10s.state, "idle");
  assert.equal(idle10s.heartbeatLabel, "可回放");
  const idle300s = deriveLiveStageProjectLiveness(finishedEntries[0]!, nowMs + 300_000);
  assert.equal(idle300s.state, "idle");
  assert.equal(idle300s.heartbeatLabel, "可回放");

  // 2. Active Hermes worker with stale runs.updated_at (100s old) but fresh last_activity_at (5s old)
  //    MUST report healthy ("活跃 5s 前"), never false-stalled.
  const activeWorkerOrch = {
    run_id: "orch-active-1",
    workflow_name: "hermes_orchestrator",
    status: "running",
    updated_at: "2026-12-28T10:03:20Z", // 100s ago
    events: [],
    dynamic_execution_graph: {
      nodes: [{ id: "wrk-2", kind: "worker", status: "running", label: "Coding" }],
      edges: [],
    },
    hermes_workers: [
      {
        worker_id: "wrk-2",
        status: "running",
        started_at: "2026-12-28T10:03:20Z",
        updated_at: "2026-12-28T10:04:55Z",
        last_activity_at: "2026-12-28T10:04:55Z", // 5s ago
      },
    ],
    post_dag: null,
  } as unknown as RunProjection;

  const activeWorkerEntries = buildLiveStageProjectEntries({
    orderedChapters: [
      {
        delegations: [
          {
            delegation_id: "del-run",
            project_id: "proj-run",
            project_slug: "run-app",
            status: "running",
            dispatched_run_ids: ["orch-active-1"],
          },
        ],
        escalations: [],
      },
    ],
    matchedRunIdsByDelegation: {},
    projectionsByRunId: { "orch-active-1": activeWorkerOrch },
    pendingEscalations: [],
  });
  const workerHealthy = deriveLiveStageProjectLiveness(activeWorkerEntries[0]!, nowMs);
  assert.equal(workerHealthy.state, "healthy");
  assert.equal(workerHealthy.heartbeatLabel, "活跃 5s 前");

  // 3. Sibling projection isolation: fresh completed theater must NOT mask a truly stalled topology
  const staleOrch = {
    run_id: "orch-stale-1",
    workflow_name: "hermes_orchestrator",
    status: "running",
    updated_at: "2026-12-28T10:03:00Z", // 120s ago
    events: [],
    dynamic_execution_graph: {
      nodes: [{ id: "wrk-3", kind: "worker", status: "running", label: "Stuck" }],
      edges: [],
    },
    hermes_workers: [
      {
        worker_id: "wrk-3",
        status: "running",
        started_at: "2026-12-28T10:03:00Z",
        updated_at: "2026-12-28T10:03:00Z",
        last_activity_at: "2026-12-28T10:03:00Z",
      },
    ],
    post_dag: null,
  } as unknown as RunProjection;
  const freshSiblingTheater = {
    run_id: "align-sibling-1",
    workflow_name: "product_blueprint",
    status: "completed",
    updated_at: "2026-12-28T10:04:58Z", // 2s ago, inactive sibling
    deliberation_theater: mkLiveTheater(
      [mkUtterance("u-sib", "captain", "decompose", 0, "done")],
      { run_id: "align-sibling-1", is_live: false, is_completed: true },
    ),
    dynamic_execution_graph: null,
  } as unknown as RunProjection;

  const siblingEntries = buildLiveStageProjectEntries({
    orderedChapters: [
      {
        delegations: [
          {
            delegation_id: "del-sib",
            project_id: "proj-sib",
            project_slug: "sib-app",
            status: "running",
            dispatched_run_ids: ["align-sibling-1", "orch-stale-1"],
          },
        ],
        escalations: [],
      },
    ],
    matchedRunIdsByDelegation: {},
    projectionsByRunId: {
      "align-sibling-1": freshSiblingTheater,
      "orch-stale-1": staleOrch,
    },
    pendingEscalations: [],
  });
  const stalledDespiteSibling = deriveLiveStageProjectLiveness(siblingEntries[0]!, nowMs);
  assert.equal(stalledDespiteSibling.state, "stalled");
  assert.equal(stalledDespiteSibling.heartbeatLabel, "停滞 2m");

  // 4. Pending user_inbox escalation marks project "awaiting" ("待拍板"), and resolving it clears "awaiting"
  const pendingEscEntries = buildLiveStageProjectEntries({
    orderedChapters: [
      {
        delegations: [
          {
            delegation_id: "del-esc",
            project_id: "proj-esc",
            project_slug: "esc-app",
            status: "awaiting_human",
            dispatched_run_ids: ["orch-active-1"],
          },
        ],
        escalations: [
          {
            escalation_id: "esc-1",
            delegation_id: "del-esc",
            project_id: "proj-esc",
            project_slug: "esc-app",
            run_id: "orch-active-1",
            status: "awaiting_user",
            scope: "user_inbox",
          },
        ],
      },
    ],
    matchedRunIdsByDelegation: {},
    projectionsByRunId: { "orch-active-1": activeWorkerOrch },
    pendingEscalations: [
      {
        escalation_id: "esc-1",
        delegation_id: "del-esc",
        project_id: "proj-esc",
        project_slug: "esc-app",
        run_id: "orch-active-1",
        status: "awaiting_user",
        scope: "user_inbox",
      },
    ],
  });
  const awaitingEsc = deriveLiveStageProjectLiveness(pendingEscEntries[0]!, nowMs);
  assert.equal(awaitingEsc.state, "awaiting");
  assert.equal(awaitingEsc.heartbeatLabel, "待拍板");

  const resolvedEscEntries = buildLiveStageProjectEntries({
    orderedChapters: [
      {
        delegations: [
          {
            delegation_id: "del-esc",
            project_id: "proj-esc",
            project_slug: "esc-app",
            status: "awaiting_human",
            dispatched_run_ids: ["orch-active-1"],
          },
        ],
        escalations: [
          {
            escalation_id: "esc-1",
            delegation_id: "del-esc",
            project_id: "proj-esc",
            project_slug: "esc-app",
            run_id: "orch-active-1",
            status: "resolved",
            scope: "user_inbox",
          },
        ],
      },
    ],
    matchedRunIdsByDelegation: {},
    projectionsByRunId: { "orch-active-1": activeWorkerOrch },
    pendingEscalations: [],
  });
  const clearedEsc = deriveLiveStageProjectLiveness(resolvedEscEntries[0]!, nowMs);
  assert.equal(clearedEsc.state, "healthy");
  assert.equal(clearedEsc.heartbeatLabel, "活跃 5s 前");
});

test("deriveLiveStageHeaderModel surfaces active project name as primary title and demotes run_id to muted subtitle", () => {
  const nowMs = Date.parse("2026-12-28T12:00:00Z");
  const topoProj: RunProjection = {
    run_id: "orch-bde3c50b17e9",
    title: "Multi-project checkout sync",
    status: "running",
    updated_at: "2026-12-28T11:59:55Z",
    hermes_workers: [
      {
        worker_id: "w-1",
        status: "running",
        last_activity_at: "2026-12-28T11:59:55Z",
      },
    ],
    dynamic_execution_graph: {
      run_id: "orch-bde3c50b17e9",
      nodes: [
        {
          id: "zeus-1",
          kind: "zeus",
          label: "Zeus",
          status: "completed",
          lane_index: 0,
          step_count: 1,
          changed_files_count: 0,
        },
        {
          id: "w-1",
          kind: "worker",
          label: "Worker 1",
          status: "running",
          lane_index: 2,
          step_count: 3,
          changed_files_count: 2,
        },
      ],
      edges: [],
      actions: [],
    },
  } as unknown as RunProjection;

  const theaterProj: RunProjection = {
    run_id: "align-9a2f0011",
    status: "running",
    updated_at: "2026-12-28T11:59:54Z",
    deliberation_theater: mkLiveTheater([], { is_live: true, phase: "investigating" }),
  } as unknown as RunProjection;

  const entries = buildLiveStageProjectEntries({
    orderedChapters: [
      {
        delegations: [
          {
            delegation_id: "del-bn",
            project_id: "proj-bn",
            project_slug: "blacknote-v2",
            status: "running",
            dispatched_run_ids: ["align-9a2f0011", "orch-bde3c50b17e9"],
          },
        ],
        escalations: [],
      },
    ],
    matchedRunIdsByDelegation: {},
    projectionsByRunId: {
      "align-9a2f0011": theaterProj,
      "orch-bde3c50b17e9": topoProj,
    },
  });

  const entry = entries[0]!;
  // Topology view: primary title is project name, subtitle is monospace run_id
  const topoHeader = deriveLiveStageHeaderModel({
    activeProjectEntry: entry,
    selection: entry.selection,
    effectiveTab: "topology",
    nowMs,
  });
  assert.equal(topoHeader.title, "blacknote-v2");
  assert.equal(topoHeader.subtitle, "orch-bde3c50b17e9");
  assert.equal(topoHeader.subtitleVariant, "mono");
  assert.equal(topoHeader.targetRunId, "orch-bde3c50b17e9");
  assert.equal(topoHeader.dotTone, "live");
  assert.equal(topoHeader.dotPulse, true);
  assert.ok(topoHeader.tooltip.includes("blacknote-v2"));
  assert.ok(topoHeader.tooltip.includes("orch-bde3c50b17e9"));

  // Theater view: primary title stays project name, subtitle demotes Council label
  const theaterHeader = deriveLiveStageHeaderModel({
    activeProjectEntry: entry,
    selection: entry.selection,
    effectiveTab: "theater",
    nowMs,
  });
  assert.equal(theaterHeader.title, "blacknote-v2");
  assert.equal(theaterHeader.subtitle, "Olympus Council · 议事席");
  assert.equal(theaterHeader.subtitleVariant, "editorial");
  assert.equal(theaterHeader.targetRunId, "align-9a2f0011");

  // Graceful fallback when no projectEntry exists
  const fallbackHeader = deriveLiveStageHeaderModel({
    activeProjectEntry: null,
    selection: entry.selection,
    effectiveTab: "topology",
    nowMs,
  });
  assert.equal(fallbackHeader.title, "orch-bde3c50b17e9");
});

test("deriveLiveStageProjectRowSummary computes monochrome tones, 4-stage progress, and status labels for 3 concurrent projects", () => {
  const nowMs = Date.parse("2026-12-28T12:00:00Z");

  const runningProj: RunProjection = {
    run_id: "orch-run-1",
    status: "running",
    updated_at: "2026-12-28T11:59:55Z",
    hermes_workers: [
      { worker_id: "w-1", status: "running", last_activity_at: "2026-12-28T11:59:55Z" },
    ],
    dynamic_execution_graph: {
      run_id: "orch-run-1",
      nodes: [
        { id: "z1", kind: "zeus", label: "Zeus", status: "completed", lane_index: 0, step_count: 1, changed_files_count: 0 },
        { id: "h1", kind: "hermes", label: "Hermes", status: "completed", lane_index: 1, step_count: 2, changed_files_count: 0 },
        { id: "w1", kind: "worker", label: "Worker 1", status: "running", lane_index: 2, step_count: 4, changed_files_count: 3 },
      ],
      edges: [],
      actions: [],
    },
  } as unknown as RunProjection;

  const awaitingTheaterProj: RunProjection = {
    run_id: "align-await-2",
    status: "awaiting_user",
    updated_at: "2026-12-28T11:59:40Z",
    deliberation_theater: mkLiveTheater([], { is_live: true, phase: "investigating" }),
  } as unknown as RunProjection;

  const stalledProj: RunProjection = {
    run_id: "orch-stall-4",
    status: "running",
    updated_at: "2026-12-28T11:57:00Z",
    hermes_workers: [
      { worker_id: "w-stall", status: "running", last_activity_at: "2026-12-28T11:57:00Z" },
    ],
    dynamic_execution_graph: {
      run_id: "orch-stall-4",
      nodes: [
        { id: "z4", kind: "zeus", label: "Zeus", status: "completed", lane_index: 0, step_count: 1, changed_files_count: 0 },
        { id: "w4", kind: "worker", label: "Worker 4", status: "running", lane_index: 2, step_count: 2, changed_files_count: 1 },
      ],
      edges: [],
      actions: [],
    },
  } as unknown as RunProjection;

  const completedProj: RunProjection = {
    run_id: "orch-done-3",
    status: "completed",
    updated_at: "2026-12-28T11:50:00Z",
    failure_summary: {
      failure_count: 0,
      human_intervention_count: 0,
      active_pause_blocked: false,
    },
    dynamic_execution_graph: {
      run_id: "orch-done-3",
      nodes: [
        { id: "z3", kind: "zeus", label: "Zeus", status: "completed", lane_index: 0, step_count: 1, changed_files_count: 0 },
        { id: "h3", kind: "hermes", label: "Hermes", status: "completed", lane_index: 1, step_count: 1, changed_files_count: 0 },
        { id: "w3", kind: "worker", label: "Worker", status: "completed", lane_index: 2, step_count: 5, changed_files_count: 4 },
        { id: "a3", kind: "argus", label: "Argus", status: "passed", verdict: "pass", lane_index: 3, step_count: 2, changed_files_count: 0 },
      ],
      edges: [],
      actions: [],
    },
  } as unknown as RunProjection;

  const entries = buildLiveStageProjectEntries({
    orderedChapters: [
      {
        delegations: [
          {
            delegation_id: "del-1",
            project_id: "proj-bn",
            project_slug: "blacknote-v2",
            status: "running",
            dispatched_run_ids: ["orch-run-1"],
          },
          {
            delegation_id: "del-2",
            project_id: "proj-api",
            project_slug: "api-service",
            status: "awaiting_human",
            dispatched_run_ids: ["align-await-2"],
          },
          {
            delegation_id: "del-3",
            project_id: "proj-pay",
            project_slug: "billing-core",
            status: "completed",
            dispatched_run_ids: ["orch-done-3"],
          },
          {
            delegation_id: "del-4",
            project_id: "proj-search",
            project_slug: "search-indexer",
            status: "running",
            dispatched_run_ids: ["orch-stall-4"],
          },
        ],
        escalations: [
          {
            escalation_id: "esc-api",
            delegation_id: "del-2",
            project_id: "proj-api",
            project_slug: "api-service",
            run_id: "align-await-2",
            status: "awaiting_user",
            scope: "user_inbox",
          },
        ],
      },
    ],
    matchedRunIdsByDelegation: {},
    projectionsByRunId: {
      "orch-run-1": runningProj,
      "align-await-2": awaitingTheaterProj,
      "orch-done-3": completedProj,
      "orch-stall-4": stalledProj,
    },
    pendingEscalations: [
      {
        escalation_id: "esc-api",
        delegation_id: "del-2",
        project_id: "proj-api",
        project_slug: "api-service",
        run_id: "align-await-2",
        status: "awaiting_user",
        scope: "user_inbox",
      },
    ],
  });

  assert.equal(entries.length, 4);
  const bySlug = new Map(entries.map((e) => [e.projectSlug, e]));

  const bnRow = deriveLiveStageProjectRowSummary(bySlug.get("blacknote-v2")!, nowMs);
  assert.equal(bnRow.state, "healthy");
  assert.equal(bnRow.dotTone, "live");
  assert.equal(bnRow.pulse, true);
  assert.equal(bnRow.statusTone, "neutral");
  assert.equal(bnRow.statusText, "活跃 5s 前");
  assert.equal(bnRow.completedStages, 2);
  assert.equal(bnRow.progressRatio, 0.63);
  assert.equal(bnRow.targetRunId, "orch-run-1");

  const apiRow = deriveLiveStageProjectRowSummary(bySlug.get("api-service")!, nowMs);
  assert.equal(apiRow.state, "awaiting");
  assert.equal(apiRow.dotTone, "warn");
  assert.equal(apiRow.pulse, false);
  assert.equal(apiRow.statusTone, "warn");
  assert.equal(apiRow.statusText, "待拍板");
  assert.equal(apiRow.targetRunId, "align-await-2");

  const payRow = deriveLiveStageProjectRowSummary(bySlug.get("billing-core")!, nowMs);
  assert.equal(payRow.state, "idle");
  assert.equal(payRow.dotTone, "muted");
  assert.equal(payRow.pulse, false);
  assert.equal(payRow.statusTone, "neutral");
  assert.equal(payRow.statusText, "已完成");
  assert.equal(payRow.completedStages, 4);
  assert.equal(payRow.progressRatio, 1);
  assert.equal(payRow.targetRunId, "orch-done-3");

  const stallRow = deriveLiveStageProjectRowSummary(bySlug.get("search-indexer")!, nowMs);
  assert.equal(stallRow.state, "stalled");
  assert.equal(stallRow.dotTone, "warn");
  assert.equal(stallRow.pulse, false);
  assert.equal(stallRow.statusTone, "warn");
  assert.equal(stallRow.statusText, "停滞 3m");
  assert.equal(stallRow.targetRunId, "orch-stall-4");
});

test("recovered completed runs with historical failure_count > 0 and idle shared orch-* completed delegations resolve as 已完成 (not 已中断 or 可回放)", () => {
  const nowMs = Date.parse("2026-12-28T12:00:00Z");

  // 1. Completed run that experienced a TDD red-test or Round-1 Argus fail before Round-2 PASS
  const recoveredCompletedProj: RunProjection = {
    run_id: "orch-recovered-1",
    status: "completed",
    updated_at: "2026-12-28T11:55:00Z",
    failure_summary: {
      failure_count: 2,
      human_intervention_count: 0,
      active_pause_blocked: false,
    },
    workflow: {
      autonomy: "gated",
      family: "sdlc",
      finished: true,
      failed_node: null,
    },
    dynamic_execution_graph: {
      run_id: "orch-recovered-1",
      nodes: [
        { id: "z1", kind: "zeus", label: "Zeus", status: "completed", lane_index: 0, step_count: 1, changed_files_count: 0 },
        { id: "h1", kind: "hermes", label: "Hermes", status: "completed", lane_index: 1, step_count: 2, changed_files_count: 0 },
        { id: "w1", kind: "worker", label: "Worker 1", status: "completed", lane_index: 2, step_count: 5, changed_files_count: 3 },
        { id: "a1", kind: "argus", label: "Argus", status: "passed", verdict: "pass", lane_index: 3, step_count: 2, changed_files_count: 0 },
      ],
      edges: [],
      actions: [],
    },
  } as unknown as RunProjection;

  // 2. Shared hermes_orchestrator orch-* container stays status="running" with hermes node "running" after delegation completes
  const idleSharedOrchProj: RunProjection = {
    run_id: "orch-shared-idle",
    workflow_name: "hermes_orchestrator",
    status: "running",
    updated_at: "2026-12-28T11:50:00Z",
    failure_summary: {
      failure_count: 1,
      human_intervention_count: 0,
      active_pause_blocked: false,
    },
    hermes_workers: [
      {
        worker_id: "w-done",
        status: "completed",
        last_activity_at: "2026-12-28T11:50:00Z",
      },
    ],
    dynamic_execution_graph: {
      run_id: "orch-shared-idle",
      nodes: [
        { id: "z2", kind: "zeus", label: "Zeus", status: "completed", lane_index: 0, step_count: 1, changed_files_count: 0 },
        { id: "h2", kind: "hermes", label: "Hermes", status: "running", lane_index: 1, step_count: 1, changed_files_count: 0 },
        { id: "w2", kind: "worker", label: "Worker 2", status: "completed", lane_index: 2, step_count: 3, changed_files_count: 2 },
      ],
      edges: [],
      actions: [],
    },
  } as unknown as RunProjection;

  const entries = buildLiveStageProjectEntries({
    orderedChapters: [
      {
        delegations: [
          {
            delegation_id: "del-rec",
            project_id: "proj-rec",
            project_slug: "recovered-app",
            status: "completed",
            dispatched_run_ids: ["orch-recovered-1"],
          },
          {
            delegation_id: "del-shared",
            project_id: "proj-shared",
            project_slug: "shared-orch-app",
            status: "completed",
            dispatched_run_ids: ["orch-shared-idle"],
          },
        ],
        escalations: [],
      },
    ],
    matchedRunIdsByDelegation: {},
    projectionsByRunId: {
      "orch-recovered-1": recoveredCompletedProj,
      "orch-shared-idle": idleSharedOrchProj,
    },
  });

  const bySlug = new Map(entries.map((e) => [e.projectSlug, e]));

  const recRow = deriveLiveStageProjectRowSummary(bySlug.get("recovered-app")!, nowMs);
  assert.equal(recRow.state, "idle");
  assert.equal(recRow.dotTone, "muted");
  assert.equal(recRow.statusTone, "neutral");
  assert.equal(recRow.statusText, "已完成");
  assert.equal(recRow.progressRatio, 1);

  const sharedRow = deriveLiveStageProjectRowSummary(bySlug.get("shared-orch-app")!, nowMs);
  assert.equal(sharedRow.state, "idle");
  assert.equal(sharedRow.dotTone, "muted");
  assert.equal(sharedRow.statusTone, "neutral");
  assert.equal(sharedRow.statusText, "已完成");
  assert.equal(sharedRow.progressRatio, 1);
  assert.equal(sharedRow.completedStages, 4);
});

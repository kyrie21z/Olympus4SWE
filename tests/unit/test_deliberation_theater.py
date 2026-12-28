"""Unit tests for v0.4.2 Deliberation Theater event enrichment and projection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from olympus.core.contracts import (
    AgentMandate,
    AgentTurnMetric,
    CaptainPlan,
    FourAgentDeliberation,
    FourAgentRound,
    GoalSpec,
    HumanDecisionFork,
    HumanDecisionOption,
    PeerDebateMessage,
    RequirementItem,
    ResolvedConflict,
    RunEvent,
    SpecialistFinding,
    SpecialistReport,
)
from olympus.core.store import RunStore
from olympus.stages.four_agent_align import (
    _CaptainSynthesisOutput,
    _debate_theater_payload,
    _plan_theater_payload,
    _report_theater_payload,
    _synthesis_theater_payload,
)
from olympus.web.deliberation_theater import build_deliberation_theater
from olympus.web.projection import build_run_projection
from olympus.web.schemas import RunProjection


def _mk_event(
    seq: int,
    event_type: str,
    payload: dict[str, object],
    *,
    offset_sec: int = 0,
    run_id: str = "run-theater-1",
) -> RunEvent:
    base = datetime(2026, 12, 28, 8, 0, 0, tzinfo=UTC) + timedelta(seconds=offset_sec)
    return RunEvent(
        event_seq=seq,
        event_id=f"ev-{seq}",
        run_id=run_id,
        stage="align",
        event_type=event_type,
        actor="align:test",
        payload=payload,
        state_revision=1,
        created_at=base,
    )


def _sample_four_agent_artifact() -> FourAgentDeliberation:
    plan = CaptainPlan(
        problem_framing="平衡左侧实时舞台密度与中央决策对话的视觉留白",
        key_tensions=[
            "并发调研结果到达无序，不能打断当前正在阅读的发言气泡",
            "窄屏与宽屏的双区自适应边界需要统一",
        ],
        mandates=[
            AgentMandate(
                role="researcher",
                mission="盘点现有投影字段与事件流结构",
                focus_questions=["旧运行记录如何兼容回填？"],
            ),
            AgentMandate(
                role="logician",
                mission="设计严格 FIFO 不抢话状态机",
                focus_questions=["如何保证同一时刻仅一位发言？"],
            ),
            AgentMandate(
                role="contrarian",
                mission="排查动画阻塞决策与合并冲突风险",
                focus_questions=["是否会改动 v0.4.1 独占文件？"],
            ),
        ],
    )
    reports = [
        SpecialistReport(
            role="researcher",
            headline="RunProjection 与 FourAgentDeliberation 已提供完整回填原料",
            findings=[
                SpecialistFinding(
                    finding_id="F1",
                    title="事件流按真实完成时间戳落盘",
                    detail="deliberation.agent_completed 已含 completed_at 与 duration_ms。",
                ),
                SpecialistFinding(
                    finding_id="F2",
                    title="历史 artifact 可直接回填",
                    detail="deliberation-align.json 存有 rounds 与 agent_runs。",
                ),
            ],
            proposed_requirements=["新增独立 deliberation_theater.py 投影模块"],
            blind_spots_flagged=["旧记录无 speech_summary 字段"],
        ),
        SpecialistReport(
            role="logician",
            headline="纯 FIFO 队列可彻底避免并发发言抢话",
            findings=[
                SpecialistFinding(
                    finding_id="F3",
                    title="单 activeUtteranceId + FIFO queue 状态机",
                    detail="新完成事件仅追加到队尾，不抢占当前气泡。",
                )
            ],
            proposed_requirements=["前端单测覆盖 A 发言期间 B/C 排队场景"],
        ),
        SpecialistReport(
            role="contrarian",
            headline="剧场动效绝不可阻塞中央待裁决操作",
            findings=[
                SpecialistFinding(
                    finding_id="F4",
                    title="已完成运行默认直接展示静态全量态",
                    detail="避免用户回看历史时被迫等待重播动画。",
                )
            ],
            blind_spots_flagged=["禁止触碰 DynamicExecutionGraph 内部源码"],
        ),
    ]
    debate_messages = [
        PeerDebateMessage(
            message_id="msg-1",
            from_role="contrarian",
            to_role="logician",
            stance="challenge",
            claim="队列过长时会拖慢用户审阅节奏",
            reasoning="若 7 条发言连续强制播放，用户可能只想直接查看结论。",
            suggested_resolution="顶部常驻『展开全部』与『下一句』控制条，且永不阻塞中央裁决卡。",
        ),
        PeerDebateMessage(
            message_id="msg-2",
            from_role="logician",
            to_role="researcher",
            stance="verify",
            claim="确认历史记录缺失 completed_at 时的排序稳定性",
            reasoning="回填模式需要确定性次序键，避免重绘抖动。",
            suggested_resolution="按 phase_rank + completed_at + event_seq + role_rank 稳定排序。",
        ),
    ]
    resolved_conflicts = [
        ResolvedConflict(
            conflict_id="CF-1",
            topic="队列过长时会拖慢用户审阅节奏",
            parties=["contrarian", "logician"],
            resolution="提供暂停/下一句/展开全部/重播控制条，且已完成运行默认静态态",
            rationale="兼顾实时观赏体验与高效决策。",
        )
    ]
    pending_decisions = [
        HumanDecisionFork(
            decision_id="HD-1",
            topic="确认默认气泡停留时长区间",
            why_human_must_decide="影响演示节奏与阅读舒适度",
            parties=["captain", "contrarian"],
            options=[
                HumanDecisionOption(
                    option_id="A",
                    label="2.8–4.0s 自适应",
                    summary="按字数动态调节停留时长",
                    supported_by=["captain", "logician"],
                    recommended=True,
                ),
                HumanDecisionOption(
                    option_id="B",
                    label="固定 3.0s",
                    summary="所有气泡统一停留 3 秒",
                    supported_by=["contrarian"],
                ),
            ],
        )
    ]
    rnd = FourAgentRound(
        round_index=0,
        trigger="initial",
        plan=plan,
        reports=reports,
        debate_messages=debate_messages,
        executive_summary="四方达成一致：采用严格 FIFO 不抢话剧场 + 左侧可折叠实时舞台双区布局。",
        resolved_conflicts=resolved_conflicts,
        pending_decisions=pending_decisions,
        adopted_insights=["不修改 DynamicExecutionGraph 源码，以外层容器复用"],
        spec_version=1,
    )
    metrics = [
        AgentTurnMetric(
            turn_id="t0",
            phase="decompose",
            role="captain",
            status="completed",
            duration_ms=900,
            completed_at="2026-12-28T08:00:01+00:00",
        ),
        # Deliberately out of canonical role order: contrarian finishes first!
        AgentTurnMetric(
            turn_id="t1",
            phase="investigate",
            role="contrarian",
            status="completed",
            duration_ms=1200,
            completed_at="2026-12-28T08:00:03+00:00",
        ),
        AgentTurnMetric(
            turn_id="t2",
            phase="investigate",
            role="researcher",
            status="completed",
            duration_ms=1800,
            completed_at="2026-12-28T08:00:05+00:00",
        ),
        AgentTurnMetric(
            turn_id="t3",
            phase="investigate",
            role="logician",
            status="completed",
            duration_ms=2100,
            completed_at="2026-12-28T08:00:07+00:00",
        ),
        AgentTurnMetric(
            turn_id="t4",
            phase="debate",
            role="contrarian",
            status="completed",
            duration_ms=1100,
            completed_at="2026-12-28T08:00:09+00:00",
        ),
        AgentTurnMetric(
            turn_id="t5",
            phase="debate",
            role="logician",
            status="completed",
            duration_ms=1400,
            completed_at="2026-12-28T08:00:11+00:00",
        ),
        AgentTurnMetric(
            turn_id="t6",
            phase="synthesize",
            role="captain",
            status="completed",
            duration_ms=1500,
            completed_at="2026-12-28T08:00:14+00:00",
        ),
    ]
    return FourAgentDeliberation(
        active_phase="ready",
        rounds=[rnd],
        agent_runs=metrics,
    )


def test_four_agent_event_payload_enrichment_helpers() -> None:
    artifact = _sample_four_agent_artifact()
    rnd = artifact.rounds[0]

    plan_payload = _plan_theater_payload(rnd.plan)
    assert "plan" in plan_payload
    assert "左侧实时舞台" in plan_payload["speech_summary"]
    assert 1 <= len(plan_payload["key_points"]) <= 3
    assert plan_payload["critiques"] == []

    report_payload = _report_theater_payload("researcher", rnd.reports[0])
    assert "report" in report_payload
    assert "RunProjection" in report_payload["speech_summary"]
    assert len(report_payload["key_points"]) == 3

    debate_payload = _debate_theater_payload("contrarian", [rnd.debate_messages[0]])
    assert "debate_messages" in debate_payload
    assert len(debate_payload["critiques"]) == 1
    critique = debate_payload["critiques"][0]
    assert critique["from_agent"] == "contrarian"
    assert critique["to_agent"] == "logician"
    assert critique["severity"] == "high"
    assert "拖慢" in critique["topic"]

    spec = GoalSpec(
        goal="Deliver deliberation theater",
        requirements=[
            RequirementItem(
                id="R1",
                description="Render FIFO theater",
                acceptance_criteria=["No overlapping bubbles"],
            )
        ],
    )
    synth = _CaptainSynthesisOutput(
        executive_summary=rnd.executive_summary,
        resolved_conflicts=rnd.resolved_conflicts,
        pending_decisions=rnd.pending_decisions,
        adopted_insights=rnd.adopted_insights,
        spec=spec,
    )
    synth_payload = _synthesis_theater_payload(synth)
    assert "严格 FIFO" in synth_payload["speech_summary"]
    assert len(synth_payload["key_points"]) == 3


def test_build_theater_orders_by_real_completed_at_and_tracks_live_seats() -> None:
    events = [
        _mk_event(
            1,
            "deliberation.round_started",
            {"stage": "align_deliberation", "round_index": 0, "mode": "four_agent"},
            offset_sec=0,
        ),
        _mk_event(
            2,
            "deliberation.agent_started",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-cap",
                "phase": "decompose",
                "role": "captain",
                "started_at": "2026-12-28T08:00:00+00:00",
            },
            offset_sec=0,
        ),
        _mk_event(
            3,
            "deliberation.agent_completed",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-cap",
                "phase": "decompose",
                "role": "captain",
                "status": "completed",
                "completed_at": "2026-12-28T08:00:02+00:00",
                "speech_summary": "已拆解核心议题并派发三位专家并行调研。",
                "key_points": ["严守限写域", "保证不抢话顺序"],
                "plan": {
                    "problem_framing": "拆解多体讨论剧场设计议题",
                    "key_tensions": ["并发到达 vs 顺序阅读"],
                    "mandates": [],
                },
            },
            offset_sec=2,
        ),
        _mk_event(
            4,
            "deliberation.agent_started",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-res",
                "phase": "investigate",
                "role": "researcher",
                "started_at": "2026-12-28T08:00:02+00:00",
            },
            offset_sec=2,
        ),
        _mk_event(
            5,
            "deliberation.agent_started",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-log",
                "phase": "investigate",
                "role": "logician",
                "started_at": "2026-12-28T08:00:02+00:00",
            },
            offset_sec=2,
        ),
        _mk_event(
            6,
            "deliberation.agent_started",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-con",
                "phase": "investigate",
                "role": "contrarian",
                "started_at": "2026-12-28T08:00:02+00:00",
            },
            offset_sec=2,
        ),
        # Event seq 7 arrives before seq 8, yet contrarian finishes earlier than researcher
        _mk_event(
            7,
            "deliberation.agent_completed",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-res",
                "phase": "investigate",
                "role": "researcher",
                "status": "completed",
                "completed_at": "2026-12-28T08:00:06+00:00",
                "speech_summary": "调研完成：确认历史 artifact 字段完备。",
                "key_points": ["历史可回填"],
            },
            offset_sec=6,
        ),
        _mk_event(
            8,
            "deliberation.agent_completed",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-con",
                "phase": "investigate",
                "role": "contrarian",
                "status": "completed",
                "completed_at": "2026-12-28T08:00:04+00:00",
                "speech_summary": "反共识审视：动画绝不能阻塞待裁决按钮。",
                "key_points": ["零阻塞原则"],
            },
            offset_sec=4,
        ),
    ]

    proj = build_deliberation_theater(run_id="run-live", events=events, four_agent=None)
    assert proj is not None
    assert proj.source == "events"
    assert proj.is_live is True
    assert proj.is_completed is False
    assert proj.phase == "investigating"
    assert proj.captain_assignment is not None
    assert [u.agent_role for u in proj.utterances] == ["captain", "contrarian", "researcher"]
    assert [u.order_index for u in proj.utterances] == [0, 1, 2]

    seat_map = {s.role: s for s in proj.seats}
    assert seat_map["logician"].status == "thinking"
    assert seat_map["contrarian"].status == "done"
    assert seat_map["researcher"].status == "done"


def test_build_theater_historical_artifact_backfill_reconstructs_utterances_and_edges() -> None:
    artifact = _sample_four_agent_artifact()
    proj = build_deliberation_theater(
        run_id="run-legacy-01",
        events=[],
        four_agent=artifact,
    )
    assert proj is not None
    assert proj.source == "artifact_backfill"
    assert proj.is_live is False
    assert proj.is_completed is True
    assert proj.phase == "completed"
    assert proj.captain_assignment is not None
    assert len(proj.captain_assignment.mandates) == 3

    # Investigate utterances must respect real completed_at timestamps from agent_runs
    investigate_roles = [u.agent_role for u in proj.utterances if u.phase == "investigate"]
    assert investigate_roles == ["contrarian", "researcher", "logician"]

    # Cross-critique edges reconstructed and matched with resolved_conflicts
    assert len(proj.cross_critique_edges) == 2
    first_edge = proj.cross_critique_edges[0]
    assert first_edge.from_agent == "contrarian"
    assert first_edge.to_agent == "logician"
    assert first_edge.severity == "high"
    assert first_edge.resolved is True
    assert first_edge.resolution_summary is not None
    assert proj.resolved_conflict_count == 1
    assert proj.pending_decision_count == 1
    assert proj.executive_summary is not None


def test_run_projection_attaches_deliberation_theater_and_defaults_none(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    workspace = tmp_path / "repo"
    workspace.mkdir()
    run_id = store.create_run(
        title="Build v0.4.2 theater",
        workspace_root=str(workspace),
        workflow_name="product_blueprint",
    )

    # Empty run -> deliberation_theater is None
    raw_empty = build_run_projection(
        store, workspace, run_id, artifacts_root=tmp_path / "artifacts"
    )
    validated_empty = RunProjection.model_validate(raw_empty)
    assert validated_empty.deliberation_theater is None

    # Emit enriched round 2 debate critique event -> RunProjection populates deliberation_theater
    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="deliberation.round_started",
        actor="align:captain",
        payload={"stage": "align_deliberation", "round_index": 0, "mode": "four_agent"},
    )
    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="deliberation.agent_completed",
        actor="align:contrarian",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "turn-debate-con",
            "phase": "debate",
            "role": "contrarian",
            "status": "completed",
            "completed_at": "2026-12-28T08:10:00+00:00",
            "speech_summary": "向逻辑推演指出队列积压风险并建议增加跳过动画按钮。",
            "key_points": ["增加展开全部控件"],
            "critiques": [
                {
                    "from_agent": "contrarian",
                    "to_agent": "logician",
                    "topic": "长队列审阅效率",
                    "summary": "向逻辑推演指出长队列可能延误人工决策，应支持一键跳过。",
                    "severity": "high",
                    "stance": "challenge",
                }
            ],
        },
    )
    raw_with_theater = build_run_projection(
        store, workspace, run_id, artifacts_root=tmp_path / "artifacts"
    )
    validated = RunProjection.model_validate(raw_with_theater)
    assert validated.deliberation_theater is not None
    assert validated.deliberation_theater.phase == "cross_critiquing"
    assert len(validated.deliberation_theater.cross_critique_edges) == 1
    edge = validated.deliberation_theater.cross_critique_edges[0]
    assert edge.from_agent == "contrarian"
    assert edge.to_agent == "logician"
    assert edge.severity == "high"


def test_human_ruling_round_preserves_prior_specialist_utterances_and_edges() -> None:
    artifact = _sample_four_agent_artifact()
    round0 = artifact.rounds[0]
    ruling_round = FourAgentRound(
        round_index=1,
        trigger="human_followup",
        plan=round0.plan,
        reports=[],
        debate_messages=[],
        executive_summary="已按人工裁决锁定 2.8-4.0s 自适应气泡时长并收口全部争议。",
        resolved_conflicts=[
            *round0.resolved_conflicts,
            ResolvedConflict(
                conflict_id="CF-2",
                topic="确认历史记录缺失 completed_at 时的排序稳定性",
                parties=["logician", "researcher"],
                resolution="固定采用 phase_rank + completed_at + event_seq + role_rank 排序键",
                rationale="人工拍板确认。",
                overridden_by_human=True,
            ),
        ],
        pending_decisions=[],
        adopted_insights=round0.adopted_insights,
        spec_version=2,
    )
    ruled_artifact = FourAgentDeliberation(
        active_phase="ready",
        rounds=[round0, ruling_round],
        agent_runs=[
            *artifact.agent_runs,
            AgentTurnMetric(
                turn_id="t7-ruling",
                phase="synthesize",
                role="captain",
                status="completed",
                duration_ms=900,
                completed_at="2026-12-28T08:05:00+00:00",
            ),
        ],
    )
    events = [
        _mk_event(
            20,
            "deliberation.round_started",
            {
                "stage": "align_deliberation",
                "round_index": 1,
                "mode": "four_agent",
                "trigger": "human_ruling",
            },
            offset_sec=300,
        ),
        _mk_event(
            21,
            "deliberation.agent_completed",
            {
                "stage": "align_deliberation",
                "round_index": 1,
                "turn_id": "t7-ruling",
                "phase": "synthesize",
                "role": "captain",
                "status": "completed",
                "completed_at": "2026-12-28T08:05:00+00:00",
                "speech_summary": ruling_round.executive_summary,
                "key_points": ["人工拍板完成"],
            },
            offset_sec=301,
        ),
        _mk_event(
            22,
            "deliberation.round_completed",
            {
                "stage": "align_deliberation",
                "round_index": 1,
                "mode": "four_agent",
                "trigger": "human_ruling",
            },
            offset_sec=302,
        ),
    ]

    proj = build_deliberation_theater(
        run_id="run-ruled-1",
        events=events,
        four_agent=ruled_artifact,
    )
    assert proj is not None
    assert proj.is_live is False
    assert proj.is_completed is True
    assert proj.round_index == 1
    assert len(proj.cross_critique_edges) == 2
    assert all(e.resolved for e in proj.cross_critique_edges)
    investigate_roles = {u.agent_role for u in proj.utterances if u.phase == "investigate"}
    assert investigate_roles == {"researcher", "logician", "contrarian"}
    seat_map = {s.role: s for s in proj.seats}
    assert seat_map["researcher"].status == "done"
    assert seat_map["logician"].status == "done"
    assert seat_map["contrarian"].status == "done"
    assert "人工裁决" in (proj.executive_summary or "")


def test_round_failed_clears_stale_active_turns_and_marks_not_live() -> None:
    events = [
        _mk_event(
            1,
            "deliberation.round_started",
            {"stage": "align_deliberation", "round_index": 0, "mode": "four_agent"},
            offset_sec=0,
        ),
        _mk_event(
            2,
            "deliberation.agent_started",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-res",
                "phase": "investigate",
                "role": "researcher",
                "started_at": "2026-12-28T08:00:01+00:00",
            },
            offset_sec=1,
        ),
        _mk_event(
            3,
            "deliberation.agent_started",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-log",
                "phase": "investigate",
                "role": "logician",
                "started_at": "2026-12-28T08:00:01+00:00",
            },
            offset_sec=1,
        ),
        _mk_event(
            4,
            "deliberation.agent_completed",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": "t-res",
                "phase": "investigate",
                "role": "researcher",
                "status": "failed",
                "completed_at": "2026-12-28T08:00:05+00:00",
                "summary": "provider timeout",
            },
            offset_sec=5,
        ),
        _mk_event(
            5,
            "deliberation.round_failed",
            {
                "stage": "align_deliberation",
                "round_index": 0,
                "mode": "four_agent",
                "error": "parallel specialist timeout",
            },
            offset_sec=6,
        ),
    ]

    proj = build_deliberation_theater(run_id="run-failed-1", events=events, four_agent=None)
    assert proj is not None
    assert proj.is_live is False
    assert proj.is_completed is False
    assert proj.phase == "failed"
    seat_map = {s.role: s for s in proj.seats}
    assert seat_map["researcher"].status == "failed"
    assert seat_map["logician"].status == "failed"


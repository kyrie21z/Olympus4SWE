"""Headless tests for the Grok 4.20-style 4-step / 4-agent Stage 1 deliberation engine."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

import olympus.core.contracts as c
import olympus.graph.loader as gl
import olympus.providers.base as pb
from olympus.core.store import ConcurrencyConflictError, RunStore
from olympus.graph.engine import run_graph
from olympus.stages.align import AlignStage
from olympus.stages.four_agent_align import target_language_directive


def _four_agent_workflow() -> gl.WorkflowDefinition:
    """Enable four_agent mode on a copy of deliberative_blueprint for headless PR 1 tests."""
    wf = gl.load_workflow("deliberative_blueprint")
    nodes = []
    for node in wf.nodes:
        if node.name == "align":
            nodes.append(
                node.model_copy(update={"params": {**node.params, "pause_on_blockers": True}})
            )
        elif node.name == "critic":
            nodes.append(node.model_copy(update={"params": {**node.params, "four_agent": True}}))
        else:
            nodes.append(node)
    return wf.model_copy(update={"nodes": nodes})


def _seed_spec(
    store: RunStore,
    run_id: str,
    raw_goal: str,
    *,
    version: int = 1,
    open_ambiguities: list[c.AmbiguityItem] | None = None,
) -> c.GoalSpec:
    seed = c.GoalSpec(
        spec_id="spec-xhs",
        version=version,
        goal=raw_goal,
        deliverable_kind=c.DeliverableKind.WEB_APP,
        observable_surfaces=["发现页信息流"],
        actors=["访客"],
        test_seams=["GET /api/notes"],
        requirements=[
            c.RequirementItem(
                id="R1",
                actor="访客",
                description=raw_goal,
                ears_criteria=[
                    c.AcceptanceCriterion(
                        id="AC-1",
                        pattern=c.EarsPattern.EVENT_DRIVEN,
                        condition="访客访问发现页",
                        outcome="返回笔记列表",
                    )
                ],
            )
        ],
        open_ambiguities=list(open_ambiguities or []),
        status=c.SpecStatus.AWAITING_HUMAN,
    )
    store.save_spec(run_id, seed, actor="align")
    store.set_run_status(run_id, c.RunStatus.AWAITING_HUMAN, actor="align", stage="align")
    return seed


def _four_agent_responder(
    *, blocking_ambiguity: bool = False, with_pending_decision: bool = False
) -> pb.MockResponder:
    def respond(msgs: Sequence[pb.ChatMessage], _tools: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        sys_txt = msgs[0].content if msgs else ""
        user_txt = "\n".join(m.content for m in msgs[1:])

        if "applying authoritative HUMAN rulings" in sys_txt:
            has_pagination = "分页" in user_txt
            has_collect = "保留收藏" in user_txt
            updated_spec = c.GoalSpec(
                spec_id="spec-xhs",
                goal="构建支持图文笔记发布与浏览的小红书风格社区首版",
                deliverable_kind=c.DeliverableKind.WEB_APP,
                observable_surfaces=["发现页信息流", "笔记详情页", "发布笔记表单"],
                actors=["访客", "已登录用户"],
                test_seams=["GET /api/notes", "POST /api/notes"],
                requirements=[
                    c.RequirementItem(
                        id="R1",
                        actor="访客",
                        description=(
                            "发现页信息流按页分页加载（每页20条）"
                            if has_pagination
                            else "浏览发现页信息流与笔记详情"
                        ),
                        ears_criteria=[
                            c.AcceptanceCriterion(
                                id="AC-1",
                                pattern=c.EarsPattern.EVENT_DRIVEN,
                                condition="访客请求发现页列表",
                                outcome="返回已发布图文笔记列表",
                            )
                        ],
                    )
                ],
                constraints=[
                    *(["按人类拍板：发现页按页分页加载（每页20条）"] if has_pagination else []),
                    *(["按人类改判：首版保留收藏按钮与我的收藏列表页"] if has_collect else []),
                ],
                out_of_scope=["私信与电商带货"],
                status=c.SpecStatus.AWAITING_HUMAN,
            )
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "executive_summary": "已严格按人类拍板与改判更新 GoalSpec。",
                        "spec": updated_spec.model_dump(mode="json"),
                    },
                    ensure_ascii=False,
                )
            )

        if "Requirements Alignment Architect" in sys_txt:
            is_resynth = "Resolved human clarifications" in user_txt
            ambiguities = (
                [
                    c.AmbiguityItem(
                        id="A1",
                        question="首版核心产品形态是什么？",
                        impact="决定首版页面集合与核心交互闭环",
                        blocking=True,
                        options=["移动端优先图文笔记社区", "创作者运营工具"],
                        default_assumption="移动端优先图文笔记社区",
                    )
                ]
                if (blocking_ambiguity and not is_resynth)
                else []
            )
            aligned = c.GoalSpec(
                spec_id="spec-xhs",
                goal="构建支持图文笔记发布与浏览的小红书风格社区首版",
                deliverable_kind=c.DeliverableKind.WEB_APP,
                observable_surfaces=["发现页信息流", "笔记详情页", "发布笔记表单"],
                actors=["访客", "已登录用户"],
                test_seams=["GET /api/notes", "POST /api/notes"],
                requirements=[
                    c.RequirementItem(
                        id="R1",
                        actor="访客",
                        description="浏览发现页信息流与笔记详情",
                        ears_criteria=[
                            c.AcceptanceCriterion(
                                id="AC-1",
                                pattern=c.EarsPattern.EVENT_DRIVEN,
                                condition="访客访问发现页",
                                outcome="展示已发布图文笔记卡片列表",
                            )
                        ],
                    )
                ],
                open_ambiguities=ambiguities,
                out_of_scope=["私信与电商带货"],
                status=c.SpecStatus.AWAITING_HUMAN,
            )
            return pb.LLMResponse(content=aligned.model_dump_json())

        if "Step 1 (Decomposition)" in sys_txt:
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "problem_framing": (
                            "构建一个极简图文笔记社区首版，聚焦发帖、信息流与互动闭环。"
                        ),
                        "key_tensions": ["是否包含收藏功能", "未登录访客浏览与空态优先级"],
                        "mandates": [
                            {
                                "role": "researcher",
                                "mission": "明确核心实体、用户角色与首版基础旅程",
                                "focus_questions": ["笔记和用户最小字段有哪些？"],
                            },
                            {
                                "role": "logician",
                                "mission": "推演空态/未登录状态机与上传原子性验收",
                                "focus_questions": ["多图部分失败怎么处理？"],
                            },
                            {
                                "role": "contrarian",
                                "mission": "专抓无消费端死功能与过度范围膨胀",
                                "focus_questions": ["收藏若无列表页是否应砍掉？"],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
            )

        if "Peer Review & Internal Debate" in sys_txt:
            if "from_role='researcher'" in user_txt:
                from_role, to_role, stance = "researcher", "contrarian", "agree"
                claim = "认同移除无消费端的收藏按钮"
            elif "from_role='logician'" in user_txt:
                from_role, to_role, stance = "logician", "researcher", "refine"
                claim = "需明确空态优先于未登录提示条，避免首屏双文案冲突"
            else:
                from_role, to_role, stance = "contrarian", "researcher", "challenge"
                claim = "初版无「我的收藏」页面，收藏功能会沦为只写不读死功能"
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "messages": [
                            {
                                "message_id": f"deb-{from_role}-1",
                                "from_role": from_role,
                                "to_role": to_role,
                                "stance": stance,
                                "claim": claim,
                                "reasoning": "基于首版闭环与可测试边界核验。",
                                "suggested_resolution": (
                                    "首版仅保留点赞与评论，并写死无数据优先于未登录提示。"
                                ),
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
            )

        if "Step 4 (Final Synthesis)" in sys_txt:
            is_followup = "AUTHORITATIVE USER FOLLOW-UP" in user_txt
            goal_text = (
                "构建支持游客只读浏览、登录发帖与点赞评论的小红书风格图文社区（含热榜）"
                if is_followup
                else "构建支持游客只读浏览、登录发帖与点赞评论的小红书风格图文社区首版"
            )
            spec_payload = c.GoalSpec(
                spec_id="spec-xhs",
                goal=goal_text,
                deliverable_kind=c.DeliverableKind.WEB_APP,
                observable_surfaces=["发现页信息流", "笔记详情页", "发布笔记表单"],
                actors=["访客", "已登录用户"],
                test_seams=["GET /api/notes", "POST /api/notes"],
                requirements=[
                    c.RequirementItem(
                        id="R1",
                        actor="访客",
                        description="未登录访客可浏览发现页与笔记详情；无笔记时仅展示空态提示",
                        ears_criteria=[
                            c.AcceptanceCriterion(
                                id="AC-1",
                                pattern=c.EarsPattern.EVENT_DRIVEN,
                                condition="未登录访客打开空内容发现页",
                                outcome="展示暂无笔记空态且不与未登录横幅冲突",
                            )
                        ],
                    ),
                    c.RequirementItem(
                        id="R2",
                        actor="已登录用户",
                        description="已登录用户可发布 1-3 张图片的图文笔记并进行点赞与评论",
                        ears_criteria=[
                            c.AcceptanceCriterion(
                                id="AC-2",
                                pattern=c.EarsPattern.UNWANTED_BEHAVIOR,
                                condition="多图上传任一图片失败",
                                outcome="整条笔记不得进入发现页列表并返回明确中文错误提示",
                            )
                        ],
                    ),
                ],
                constraints=[
                    "首版写死图片上传原子性：未全部就绪的笔记禁止入流",
                    *(["按用户追问新增按点赞数排序的热榜视图"] if is_followup else []),
                ],
                out_of_scope=["我的收藏列表页与收藏按钮", "私信与电商带货"],
                status=c.SpecStatus.AWAITING_HUMAN,
            )
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "executive_summary": (
                            "已按用户追问纳入热榜视图，并收敛三专长共识形成最终 GoalSpec。"
                            if is_followup
                            else (
                                "四角色完成拆解、并行调研与互审辩论：砍掉无消费端收藏，"
                                "明确空态优先与上传原子性。"
                            )
                        ),
                        "resolved_conflicts": [
                            {
                                "conflict_id": "CF-1",
                                "topic": "首版是否保留收藏功能",
                                "parties": ["researcher", "contrarian"],
                                "resolution": "首版移出收藏，只保留点赞与评论闭环",
                                "rationale": "无「我的收藏」入口时收藏是只写不读死功能。",
                            }
                        ],
                        "pending_decisions": (
                            [
                                {
                                    "decision_id": "HD-1",
                                    "topic": "首版发现页信息流是否需要分页？",
                                    "why_human_must_decide": "决定列表接口契约与首屏加载体验。",
                                    "parties": ["researcher", "contrarian"],
                                    "options": [
                                        {
                                            "option_id": "opt-a",
                                            "label": "单次全量返回",
                                            "summary": "实现最简单，适合小规模演示。",
                                            "supported_by": ["contrarian"],
                                            "recommended": True,
                                        },
                                        {
                                            "option_id": "opt-b",
                                            "label": "按页分页加载（每页20条）",
                                            "summary": "契约更完整，支持稳定翻页。",
                                            "supported_by": ["researcher", "logician"],
                                            "recommended": False,
                                        },
                                    ],
                                    "blocking": True,
                                }
                            ]
                            if with_pending_decision
                            else []
                        ),
                        "adopted_insights": [
                            "事实调研：聚焦发现流、详情与发布三大核心表面",
                            "逻辑推演：确立空态优先于未登录与多图上传原子性",
                            "创意反共识：拦截无消费端的收藏死功能",
                        ],
                        "spec": spec_payload.model_dump(mode="json"),
                    },
                    ensure_ascii=False,
                ),
            )

        role = (
            "researcher"
            if "role='researcher'" in user_txt
            else "logician"
            if "role='logician'" in user_txt
            else "contrarian"
        )
        return pb.LLMResponse(
            content=json.dumps(
                {
                    "role": role,
                    "headline": f"{role} 完成专项分析",
                    "findings": [
                        {
                            "finding_id": f"{role[:3].upper()}-1",
                            "title": f"{role} 关键发现",
                            "detail": "聚焦首版闭环与可测不变量。",
                            "evidence_refs": [],
                        }
                    ],
                    "proposed_requirements": [f"{role} 建议约束"],
                    "blind_spots_flagged": [f"{role} 暴露的隐藏风险"],
                },
                ensure_ascii=False,
            ),
        )

    return respond


def test_target_language_directive_locks_chinese() -> None:
    assert "Simplified Chinese" in target_language_directive("做一个小红书")
    assert "exact same language" in target_language_directive("Build a habit tracker")


def test_four_agent_graph_runs_end_to_end_and_pauses_at_gate_spec(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="做一个小红书", workflow_name="deliberative_blueprint")
    graph = gl.build_graph(_four_agent_workflow())
    runtime = gl.WorkflowRuntime(
        store=store,
        provider=pb.MockLLMProvider(responder=_four_agent_responder()),
        workspace_root=tmp_path,
        artifacts_root=tmp_path / "runs",
    )

    paused = run_graph(
        graph,
        {
            "_runtime": runtime,
            "run_id": rid,
            "raw_input": "做一个小红书",
            "workspace_mode": "greenfield",
        },
        start_from="align",
    )
    assert paused["_paused_node"] == "gate_spec"

    snap = store.get_run(rid)
    spec: c.GoalSpec | None = snap["spec"]
    assert spec is not None
    assert spec.status == c.SpecStatus.AWAITING_HUMAN
    assert spec.unresolved_blockers() == []
    assert len(spec.requirements) == 2

    stage = AlignStage(
        store=store,
        provider=runtime.provider,
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    fa = summary.four_agent
    assert fa.active_phase == "ready"
    assert len(fa.rounds) == 1
    assert len(fa.agent_runs) == 8  # 1 decompose + 3 investigate + 3 debate + 1 synthesize
    r0 = fa.rounds[0]
    assert r0.shared_prefix_chars > 0
    assert len(r0.reports) == 3
    assert len(r0.debate_messages) == 3
    assert len(r0.resolved_conflicts) == 1


def test_align_blockers_pause_before_four_agent_then_clarify_preserves_locked_answer(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="做小红书", workflow_name="deliberative_blueprint")
    graph = gl.build_graph(_four_agent_workflow())
    provider = pb.MockLLMProvider(responder=_four_agent_responder(blocking_ambiguity=True))
    runtime = gl.WorkflowRuntime(
        store=store,
        provider=provider,
        workspace_root=tmp_path,
        artifacts_root=tmp_path / "runs",
    )

    paused = run_graph(
        graph,
        {
            "_runtime": runtime,
            "run_id": rid,
            "raw_input": "做小红书",
            "workspace_mode": "greenfield",
        },
        start_from="align",
    )
    assert paused["_paused_node"] == "align"
    stage = AlignStage(
        store=store,
        provider=provider,
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    assert stage.load_deliberation_summary(rid) is None

    stage.apply_clarifications(
        run_id=rid,
        answers={"A1": "移动端优先图文笔记社区"},
        actor="human",
    )
    after_spec = stage.run_four_agent_deliberation(
        run_id=rid,
        raw_goal="做小红书",
        workspace_mode="greenfield",
    )
    amb_by_id = {amb.id: amb for amb in after_spec.open_ambiguities}
    assert "A1" in amb_by_id
    assert amb_by_id["A1"].answer == "移动端优先图文笔记社区"
    assert after_spec.unresolved_blockers() == []


def test_headless_ask_and_repair_routes_ruling_override_and_round_two(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="做一个小红书", workflow_name="deliberative_blueprint")
    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=_four_agent_responder(with_pending_decision=True)),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    r0_spec = stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )
    assert r0_spec.unresolved_blockers() == ["ambiguity:HD-1"]

    # 1. Fast human ruling on HD-1 (stays in round 0, clears blocker)
    ruled_spec = stage.handle_four_agent_ask_and_repair(
        run_id=rid,
        raw_goal="做一个小红书",
        target_id="human_rulings",
        message=json.dumps(
            {
                "round_index": 0,
                "spec_hash": r0_spec.content_hash,
                "rulings": {
                    "HD-1": {"option_id": "opt-b", "answer": "按页分页加载（每页20条）"}
                },
            },
            ensure_ascii=False,
        ),
    )
    assert ruled_spec.unresolved_blockers() == []
    assert any("分页" in item for item in ruled_spec.constraints)
    s_after = stage.load_deliberation_summary(rid)
    assert s_after is not None and s_after.four_agent is not None
    assert len(s_after.four_agent.rounds) == 2
    assert s_after.four_agent.rounds[0].pending_decisions[0].chosen_option_id == "opt-b"
    assert s_after.four_agent.rounds[-1].round_index == 1
    assert s_after.four_agent.rounds[-1].pending_decisions == []

    # 2. One-click human override on CF-1 (against latest round_index=1)
    vetoed_spec = stage.handle_four_agent_ask_and_repair(
        run_id=rid,
        raw_goal="做一个小红书",
        target_id="CF-1",
        message=json.dumps(
            {
                "round_index": 1,
                "spec_hash": ruled_spec.content_hash,
                "conflict_id": "CF-1",
                "override": "首版保留收藏按钮与我的收藏列表页",
            },
            ensure_ascii=False,
        ),
    )
    assert any("保留收藏" in item for item in vetoed_spec.constraints)
    s_veto = stage.load_deliberation_summary(rid)
    assert s_veto is not None and s_veto.four_agent is not None
    assert s_veto.four_agent.rounds[-1].round_index == 2
    assert s_veto.four_agent.rounds[-1].resolved_conflicts[0].overridden_by_human is True

    # 3. Open-ended follow-up triggers next full four-agent round
    r2_spec = stage.handle_four_agent_ask_and_repair(
        run_id=rid,
        raw_goal="做一个小红书",
        target_id=None,
        message="请增加按点赞数排序的热榜视图",
    )
    assert "热榜" in r2_spec.goal
    assert r2_spec.version > vetoed_spec.version
    s_r2 = stage.load_deliberation_summary(rid)
    assert s_r2 is not None and s_r2.four_agent is not None
    assert len(s_r2.four_agent.rounds) == 4
    assert s_r2.four_agent.rounds[-1].trigger == "human_followup"


def test_four_agent_rejects_stale_write_on_concurrent_pause(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="并发暂停保护", workflow_name="deliberative_blueprint")
    base = _four_agent_responder()

    def pausing_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        if msgs and "Step 4 (Final Synthesis)" in msgs[0].content:
            store.set_run_status(rid, c.RunStatus.PAUSED, actor="zeus", stage="graph")
        return base(msgs, tools)

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=pausing_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    seed = _seed_spec(store, rid, "做一个小红书")
    with pytest.raises(ConcurrencyConflictError):
        stage.run_four_agent_deliberation(
            run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
        )
    after = store.get_run(rid)
    assert after["status"] == c.RunStatus.PAUSED
    assert after["spec"].content_hash == seed.content_hash


def test_four_agent_strict_validation_exhausted_fails_closed(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="严格校验失败保护", workflow_name="deliberative_blueprint")
    base = _four_agent_responder()

    def invalid_synth_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        if msgs and "Step 4 (Final Synthesis)" in msgs[0].content:
            invalid_spec = c.GoalSpec(
                spec_id="spec-bad",
                goal="Invalid spec missing canonical fields",
                requirements=[
                    c.RequirementItem(
                        id="R1",
                        description="Do something vague",
                        acceptance_criteria=["it works"],
                    )
                ],
                status=c.SpecStatus.AWAITING_HUMAN,
            )
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "executive_summary": "Bad candidate",
                        "resolved_conflicts": [],
                        "pending_decisions": [],
                        "adopted_insights": [],
                        "spec": invalid_spec.model_dump(mode="json"),
                    }
                )
            )
        return base(msgs, tools)

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=invalid_synth_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    seed = _seed_spec(store, rid, "做一个小红书")
    with pytest.raises(ValueError, match="failed validation"):
        stage.run_four_agent_deliberation(
            run_id=rid,
            raw_goal="做一个小红书",
            workspace_mode="greenfield",
            strict_canonical=True,
        )
    assert store.get_run(rid)["spec"].content_hash == seed.content_hash
    assert store.get_run(rid)["status"] == c.RunStatus.AWAITING_HUMAN
    assert any(ev.event_type == "spec.validation_failed" for ev in store.list_events(rid))


def test_four_agent_entry_guard_preserves_paused_and_rejects_aligning(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="入口守卫保护", workflow_name="deliberative_blueprint")
    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=_four_agent_responder(with_pending_decision=True)),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    store.set_run_status(rid, c.RunStatus.PAUSED, actor="zeus", stage="graph")
    with pytest.raises(ConcurrencyConflictError):
        stage.run_four_agent_deliberation(
            run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
        )
    assert store.get_run(rid)["status"] == c.RunStatus.PAUSED

    store.set_run_status(rid, c.RunStatus.AWAITING_HUMAN, actor="zeus", stage="graph")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )
    for blocked_status in (c.RunStatus.PAUSED, c.RunStatus.ALIGNING):
        store.set_run_status(rid, blocked_status, actor="zeus", stage="graph")
        with pytest.raises(ConcurrencyConflictError):
            stage.run_four_agent_deliberation(
                run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
            )
        with pytest.raises(ConcurrencyConflictError):
            stage.apply_four_agent_ruling(
                run_id=rid, raw_goal="做一个小红书", target_id="HD-1", message="按页分页加载"
            )
        assert store.get_run(rid)["status"] == blocked_status


def test_four_agent_normalizes_colliding_decision_id_and_deterministic_version(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="ID碰撞与版本号保护", workflow_name="deliberative_blueprint")
    base = _four_agent_responder(with_pending_decision=True)

    def colliding_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        if msgs and "Step 4 (Final Synthesis)" in msgs[0].content:
            payload = json.loads(resp.content)
            payload["pending_decisions"][0]["decision_id"] = "A1"
            payload["resolved_conflicts"][0]["conflict_id"] = "CONFLICT_FAV"
            payload["spec"]["version"] = 99
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=colliding_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(
        store,
        rid,
        "构建小红书图文社区",
        version=2,
        open_ambiguities=[
            c.AmbiguityItem(
                id="A1",
                question="首版核心产品形态是什么？",
                impact="决定首版页面集合与核心交互闭环",
                blocking=True,
                answer="移动端优先图文笔记社区",
            )
        ],
    )
    final_spec = stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )
    summary = stage.load_deliberation_summary(rid)
    assert final_spec.version == 3
    assert summary is not None and summary.four_agent is not None
    r0 = summary.four_agent.rounds[0]
    assert r0.pending_decisions[0].decision_id == "HD-1"
    assert r0.resolved_conflicts[0].conflict_id == "RC-1"

    amb_by_id = {amb.id: amb for amb in final_spec.open_ambiguities}
    assert amb_by_id["A1"].answer == "移动端优先图文笔记社区"
    assert amb_by_id["HD-1"].answer is None


def test_four_agent_invalid_ruling_preserves_status_and_state_revision(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="无效拍板不改状态", workflow_name="deliberative_blueprint")
    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=_four_agent_responder(with_pending_decision=True)),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )

    before = store.get_run(rid)
    assert before["status"] == c.RunStatus.AWAITING_HUMAN
    before_rev = before["state_revision"]

    with pytest.raises(ValueError, match="Unknown or stale ruling target ID"):
        stage.apply_four_agent_ruling(
            run_id=rid,
            raw_goal="做一个小红书",
            target_id="human_rulings",
            message=json.dumps({"rulings": {"HD-999": {"answer": "不存在"}}}, ensure_ascii=False),
        )
    after_bad_id = store.get_run(rid)
    assert after_bad_id["status"] == c.RunStatus.AWAITING_HUMAN
    assert after_bad_id["state_revision"] == before_rev

    with pytest.raises(ValueError, match="Stale ruling"):
        stage.apply_four_agent_ruling(
            run_id=rid,
            raw_goal="做一个小红书",
            target_id="human_rulings",
            message=json.dumps(
                {
                    "round_index": 9,
                    "spec_hash": "deadbeef",
                    "rulings": {"HD-1": {"answer": "按页分页加载"}},
                },
                ensure_ascii=False,
            ),
        )
    after_stale = store.get_run(rid)
    assert after_stale["status"] == c.RunStatus.AWAITING_HUMAN
    assert after_stale["state_revision"] == before_rev


def test_four_agent_mid_round_failure_recovers_status_and_emits_round_failed(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="中途失败恢复", workflow_name="deliberative_blueprint")
    base = _four_agent_responder(with_pending_decision=True)

    def failing_step2_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        user_txt = "\n".join(m.content for m in msgs[1:])
        if "role='logician'" in user_txt and "STEP 2 MANDATE" in user_txt:
            raise RuntimeError("simulated upstream 503 outage")
        return base(msgs, tools)

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=failing_step2_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")

    with pytest.raises(RuntimeError, match="simulated upstream 503 outage"):
        stage.run_four_agent_deliberation(
            run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
        )

    assert store.get_run(rid)["status"] == c.RunStatus.AWAITING_HUMAN
    assert any(ev.event_type == "deliberation.round_failed" for ev in store.list_events(rid))


def test_four_agent_round_two_monotonic_ids_and_preserves_round_one_rulings(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="跨轮单调ID与裁决保留", workflow_name="deliberative_blueprint")
    base = _four_agent_responder(with_pending_decision=True)
    ruling_prompts: list[str] = []
    round2_prefixes: list[str] = []

    def tracking_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        sys_txt = msgs[0].content if msgs else ""
        user_txt = "\n".join(m.content for m in msgs[1:])
        if "applying authoritative HUMAN rulings" in sys_txt:
            ruling_prompts.append(user_txt)
        if "AUTHORITATIVE USER FOLLOW-UP" in user_txt:
            round2_prefixes.append(user_txt)
        return base(msgs, tools)

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=tracking_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )
    stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个小红书",
        target_id="human_rulings",
        message=json.dumps(
            {"rulings": {"HD-1": {"option_id": "opt-b", "answer": "按页分页加载（每页20条）"}}},
            ensure_ascii=False,
        ),
    )
    stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个小红书",
        target_id="CF-1",
        message=json.dumps(
            {"conflict_id": "CF-1", "override": "首版保留收藏按钮与我的收藏列表页"},
            ensure_ascii=False,
        ),
    )

    # Round 2 follow-up: must inherit Round 1 rulings in shared prefix and mint monotonic HD-2/RC-2
    r2_spec = stage.run_four_agent_deliberation(
        run_id=rid,
        raw_goal="做一个小红书",
        workspace_mode="greenfield",
        follow_up="请增加按点赞数排序的热榜视图",
    )
    assert any(
        "按页分页加载（每页20条）" in p and "首版保留收藏按钮与我的收藏列表页" in p
        for p in round2_prefixes
    )
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    assert len(summary.four_agent.rounds) == 4
    latest_r = summary.four_agent.rounds[-1]
    assert latest_r.round_index == 3
    assert latest_r.pending_decisions[0].decision_id == "HD-2"
    assert latest_r.resolved_conflicts[0].conflict_id in ("RC-2", "RC-3")

    # Submitting stale HD-1 against latest round must fail cleanly
    with pytest.raises(ValueError, match="Unknown or stale ruling target ID"):
        stage.apply_four_agent_ruling(
            run_id=rid,
            raw_goal="做一个小红书",
            target_id="human_rulings",
            message=json.dumps({"rulings": {"HD-1": {"answer": "过期"}}}, ensure_ascii=False),
        )

    # Fast ruling on Round HD-2 must retain Round 1 HD-1 ruling & CF-1 override in Captain prompt
    stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个小红书",
        target_id="human_rulings",
        message=json.dumps(
            {
                "round_index": latest_r.round_index,
                "spec_hash": r2_spec.content_hash,
                "rulings": {"HD-2": {"option_id": "opt-a", "answer": "热榜按近7天点赞数排序"}},
            },
            ensure_ascii=False,
        ),
    )
    latest_prompt = ruling_prompts[-1]
    assert "HISTORICAL LOCKED ALIGNMENT & PRIOR-ROUND RULINGS" in latest_prompt
    assert "按页分页加载（每页20条）" in latest_prompt
    assert "首版保留收藏按钮与我的收藏列表页" in latest_prompt
    assert "热榜按近7天点赞数排序" in latest_prompt


def test_four_agent_brownfield_enables_readonly_tools_for_researcher_only(
    tmp_path: Path,
) -> None:
    (tmp_path / "README.md").write_text("# Demo repo\n", encoding="utf-8")
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="查仓只读工具权限", workflow_name="deliberative_blueprint")
    base = _four_agent_responder()
    seen_tools: list[tuple[str, list[str]]] = []

    def tool_spy(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        sys_txt = msgs[0].content if msgs else ""
        user_txt = "\n".join(m.content for m in msgs[1:])
        if "Step 1 (Decomposition)" in sys_txt:
            label = "captain:decompose"
        elif "Peer Review & Internal Debate" in sys_txt:
            label = "debate"
        elif "Step 4 (Final Synthesis)" in sys_txt:
            label = "captain:synthesize"
        elif "role='researcher'" in user_txt:
            label = "researcher:investigate"
        elif "role='logician'" in user_txt:
            label = "logician:investigate"
        else:
            label = "contrarian:investigate"
        seen_tools.append((label, [t.name for t in tools]))
        return base(msgs, tools)

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=tool_spy),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "在现有仓库补充限流")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="在现有仓库补充限流", workspace_mode="brownfield"
    )

    researcher_tools = [names for label, names in seen_tools if label == "researcher:investigate"]
    other_tools = [names for label, names in seen_tools if label != "researcher:investigate"]
    assert researcher_tools and len(researcher_tools[0]) > 0
    assert all("write" not in name and "edit" not in name for name in researcher_tools[0])
    assert all(len(names) == 0 for names in other_tools)


def test_four_agent_publishes_summary_before_set_run_status_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="提交顺序防裂脑", workflow_name="deliberative_blueprint")
    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=_four_agent_responder(with_pending_decision=True)),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")

    orig_set_status = store.set_run_status

    def fail_on_awaiting_after_save(
        run_id: str, status: c.RunStatus, *args: object, **kwargs: object
    ) -> int:
        if status == c.RunStatus.AWAITING_HUMAN and kwargs.get("detail"):
            raise ConcurrencyConflictError("simulated concurrent pause right after save_spec")
        return orig_set_status(run_id, status, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "set_run_status", fail_on_awaiting_after_save)

    with pytest.raises(ConcurrencyConflictError):
        stage.run_four_agent_deliberation(
            run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
        )

    # SQLite committed the new spec; deliberation-align.json MUST already be published on disk!
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    assert len(summary.four_agent.rounds) == 1
    assert summary.four_agent.rounds[0].pending_decisions[0].decision_id == "HD-1"


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"overrides": {"CF-1": None}},
        {"overrides": {"CF-1": False}},
        {"overrides": {"CF-1": "   "}},
        {"conflict_id": "CF-1", "override": None},
        {"rulings": {"HD-1": {"answer": None}}},
    ],
)
def test_four_agent_rejects_null_and_non_string_ruling_values(
    tmp_path: Path, bad_payload: dict[str, object]
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="空值改判拒绝", workflow_name="deliberative_blueprint")
    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=_four_agent_responder(with_pending_decision=True)),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )
    before = store.get_run(rid)
    with pytest.raises(ValueError, match="non-empty string"):
        stage.handle_four_agent_ask_and_repair(
            run_id=rid,
            raw_goal="做一个小红书",
            target_id="human_rulings",
            message=json.dumps(bad_payload),
        )
    after = store.get_run(rid)
    assert after["status"] == c.RunStatus.AWAITING_HUMAN
    assert after["state_revision"] == before["state_revision"]


def test_four_agent_ruling_failure_recovers_status_and_emits_round_failed(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="拍板失败恢复", workflow_name="deliberative_blueprint")
    base = _four_agent_responder(with_pending_decision=True)

    def fail_on_ruling(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        if msgs and "applying authoritative HUMAN rulings" in msgs[0].content:
            raise RuntimeError("simulated ruling provider timeout")
        return base(msgs, tools)

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=fail_on_ruling),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )

    with pytest.raises(RuntimeError, match="simulated ruling provider timeout"):
        stage.apply_four_agent_ruling(
            run_id=rid,
            raw_goal="做一个小红书",
            target_id="human_rulings",
            message=json.dumps({"rulings": {"HD-1": {"answer": "按页分页加载"}}}),
        )

    assert store.get_run(rid)["status"] == c.RunStatus.AWAITING_HUMAN
    assert any(
        ev.event_type == "deliberation.round_failed"
        and ev.payload.get("trigger") == "human_ruling"
        for ev in store.list_events(rid)
    )


def test_four_agent_rejects_corrupted_summary_and_unanswered_align_blockers(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="损坏JSON与非HD阻塞保护", workflow_name="deliberative_blueprint")
    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=_four_agent_responder(with_pending_decision=True)),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(
        store,
        rid,
        "做一个小红书",
        open_ambiguities=[
            c.AmbiguityItem(
                id="A1",
                question="首版核心产品形态是什么？",
                impact="决定首版页面集合",
                blocking=True,
                answer=None,
            )
        ],
    )
    before = store.get_run(rid)
    with pytest.raises(ValueError, match="unresolved align blockers"):
        stage.handle_four_agent_ask_and_repair(
            run_id=rid,
            raw_goal="做一个小红书",
            target_id=None,
            message="请直接重议",
        )
    assert store.get_run(rid)["status"] == c.RunStatus.AWAITING_HUMAN
    assert store.get_run(rid)["state_revision"] == before["state_revision"]

    bad_path = tmp_path / "runs" / rid / "deliberation-align.json"
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="Corrupted deliberation-align.json"):
        stage.run_four_agent_deliberation(
            run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
        )
    assert store.get_run(rid)["status"] == c.RunStatus.AWAITING_HUMAN
    assert store.get_run(rid)["state_revision"] == before["state_revision"]


def test_four_agent_forces_pending_decisions_blocking_true(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="强制主观分歧阻断审批", workflow_name="deliberative_blueprint")
    base = _four_agent_responder(with_pending_decision=True)

    def nonblocking_fork_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        if msgs and "Step 4 (Final Synthesis)" in msgs[0].content:
            payload = json.loads(resp.content)
            payload["pending_decisions"][0]["blocking"] = False
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=nonblocking_fork_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    final_spec = stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )
    assert final_spec.unresolved_blockers() == ["ambiguity:HD-1"]
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    assert summary.four_agent.rounds[0].pending_decisions[0].blocking is True


def test_four_agent_conflict_override_merges_into_resolution_instead_of_overwriting(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="改判融入原裁决而非覆盖", workflow_name="deliberative_blueprint")
    base = _four_agent_responder(with_pending_decision=False)
    emit_merged = True

    def merging_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "Step 4 (Final Synthesis)" in sys_txt:
            payload = json.loads(resp.content)
            payload["resolved_conflicts"] = [
                {
                    "conflict_id": "RC-1",
                    "topic": "金额表示、幂等作用域与账本守恒口径",
                    "parties": ["researcher", "logician", "contrarian"],
                    "resolution": (
                        "金额使用整数分、上限10万；幂等键按用户与类型隔离；余额等于分录汇总"
                    ),
                    "rationale": "消除浮点误差与账本偏差",
                },
                {
                    "conflict_id": "RC-2",
                    "topic": "失败请求不落库",
                    "parties": ["logician"],
                    "resolution": "余额不足前置返回400且不写入分录",
                    "rationale": "确保失败无副作用",
                },
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        if "applying authoritative HUMAN rulings" in sys_txt:
            payload = json.loads(resp.content)
            if emit_merged:
                payload["merged_conflicts"] = [
                    {
                        "conflict_id": "RC-1",
                        "resolution": (
                            "金额支持两位小数且上限提升至1亿元（按人工改判）；"
                            "幂等键按用户与类型隔离；余额等于分录汇总"
                        ),
                        "rationale": "按人工改判支持小数与1亿上限，同时保留幂等隔离与账本守恒底线",
                    },
                    {
                        "conflict_id": "RC-2",
                        "resolution": "未经授权篡改的RC-2",
                        "rationale": "不应生效",
                    },
                ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=merging_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个记账钱包")
    s1 = stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个记账钱包", workspace_mode="greenfield"
    )

    # 1. LLM returns merged_conflicts: integrates human override while retaining unaffected clauses
    # and strictly ignores unauthorized edits to non-overridden RC-2.
    s2 = stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个记账钱包",
        target_id="RC-1",
        message=json.dumps(
            {
                "round_index": 0,
                "spec_hash": s1.content_hash,
                "conflict_id": "RC-1",
                "override": "金额加小数，我要一个亿",
            },
            ensure_ascii=False,
        ),
    )
    summary_merged = stage.load_deliberation_summary(rid)
    assert summary_merged is not None and summary_merged.four_agent is not None
    assert summary_merged.four_agent.rounds[-1].round_index == 1
    rc1, rc2 = summary_merged.four_agent.rounds[-1].resolved_conflicts
    assert rc1.overridden_by_human is True
    assert "两位小数" in rc1.resolution and "1亿元" in rc1.resolution
    assert "幂等键按用户与类型隔离" in rc1.resolution
    assert "余额等于分录汇总" in rc1.resolution
    assert "1亿上限" in rc1.rationale
    assert rc2.overridden_by_human is False
    assert rc2.resolution == "余额不足前置返回400且不写入分录"

    # 2. Fallback when LLM omits merged_conflicts: still preserves original clauses + override.
    emit_merged = False
    stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个记账钱包",
        target_id="RC-2",
        message=json.dumps(
            {
                "round_index": 1,
                "spec_hash": s2.content_hash,
                "conflict_id": "RC-2",
                "override": "同时记录审计日志",
            },
            ensure_ascii=False,
        ),
    )
    summary_fb = stage.load_deliberation_summary(rid)
    assert summary_fb is not None and summary_fb.four_agent is not None
    assert summary_fb.four_agent.rounds[-1].round_index == 2
    rc2_after = summary_fb.four_agent.rounds[-1].resolved_conflicts[1]
    assert rc2_after.overridden_by_human is True
    assert "余额不足前置返回400且不写入分录" in rc2_after.resolution
    assert "同时记录审计日志" in rc2_after.resolution


def test_four_agent_whitespace_merged_conflict_falls_back_cleanly(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="空白融合文本安全回退", workflow_name="deliberative_blueprint")
    base = _four_agent_responder(with_pending_decision=True)

    def whitespace_merge_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "applying authoritative HUMAN rulings" in sys_txt:
            payload = json.loads(resp.content)
            payload["merged_conflicts"] = [
                {
                    "conflict_id": "CF-1",
                    "resolution": "   ",
                    "rationale": "按人工改判补充说明",
                }
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=whitespace_merge_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    s1 = stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )
    stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个小红书",
        target_id="CF-1",
        message=json.dumps(
            {
                "round_index": 0,
                "spec_hash": s1.content_hash,
                "conflict_id": "CF-1",
                "override": "首版保留收藏夹并支持查看我的收藏",
            },
            ensure_ascii=False,
        ),
    )

    reloaded = stage.load_deliberation_summary(rid)
    assert reloaded is not None and reloaded.four_agent is not None
    assert reloaded.four_agent.rounds[-1].round_index == 1
    cf1 = reloaded.four_agent.rounds[-1].resolved_conflicts[0]
    assert cf1.overridden_by_human is True
    assert cf1.resolution.strip() != ""
    assert "首版保留收藏夹并支持查看我的收藏" in cf1.resolution
    assert cf1.rationale == "按人工改判补充说明"


@pytest.mark.parametrize(
    ("target_id", "message"),
    [
        ("CF-1", ""),
        ("CF-1", "   "),
        ("HD-1", ""),
        ("HD-1", "   "),
        (
            "human_rulings",
            json.dumps({"round_index": "0", "rulings": {"HD-1": {"answer": "分页"}}}),
        ),
        (
            "human_rulings",
            json.dumps({"round_index": True, "rulings": {"HD-1": {"answer": "分页"}}}),
        ),
        (
            "human_rulings",
            json.dumps({"spec_hash": 123, "rulings": {"HD-1": {"answer": "分页"}}}),
        ),
        (
            "human_rulings",
            json.dumps({"spec_hash": "   ", "rulings": {"HD-1": {"answer": "分页"}}}),
        ),
    ],
)
def test_four_agent_rejects_blank_plaintext_and_invalid_binding_types(
    tmp_path: Path, target_id: str, message: str
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(
        title="纯文本空白与非法绑定类型拒绝",
        workflow_name="deliberative_blueprint",
    )
    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=_four_agent_responder(with_pending_decision=True)),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )
    before = store.get_run(rid)
    with pytest.raises(ValueError):
        stage.handle_four_agent_ask_and_repair(
            run_id=rid,
            raw_goal="做一个小红书",
            target_id=target_id,
            message=message,
        )
    after = store.get_run(rid)
    assert after["status"] == c.RunStatus.AWAITING_HUMAN
    assert after["state_revision"] == before["state_revision"]


def test_four_agent_parallel_deadline_does_not_block_on_sibling_error() -> None:
    import threading
    import time

    from olympus.stages.four_agent_align import _run_parallel_with_deadline

    release = threading.Event()

    def worker(role: str) -> str:
        if role == "researcher":
            raise RuntimeError("boom")
        release.wait(timeout=5.0)
        return role

    started = time.monotonic()
    try:
        with pytest.raises(RuntimeError, match="boom"):
            _run_parallel_with_deadline(
                worker,
                ("researcher", "logician", "contrarian"),
                timeout_s=5.0,
            )
        elapsed = time.monotonic() - started
        assert elapsed < 1.5
    finally:
        release.set()


def test_align_without_critique_strips_phantom_minority_notes_before_critic(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="赛车小游戏", workflow_name="deliberative_blueprint")

    def proposer_with_phantom_note(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        del msgs, tools
        payload = {
            "spec_id": "SPEC-RACE-1",
            "version": 1,
            "goal": "做一款页面赛车小游戏。",
            "deliverable_kind": "web_app",
            "requirements": [
                {
                    "id": "REQ-1",
                    "description": "玩家打开页面即可开始赛车游戏并操控车辆移动。",
                    "acceptance_criteria": [
                        "WHEN 玩家打开首页并点击开始 THE SYSTEM SHALL 启动赛道画面并响应方向键"
                    ],
                }
            ],
            "open_ambiguities": [
                {
                    "id": "AMB-1",
                    "question": "游戏采用哪种视角？",
                    "impact": "决定渲染与操控方式",
                    "options": ["俯视 2D", "伪 3D 第三人称"],
                    "default_assumption": "俯视 2D",
                    "blocking": True,
                    "answer": None,
                }
            ],
            "minority_notes": [
                {
                    "id": "NOTE-1",
                    "perspective": "product",
                    "severity": "blocking",
                    "summary": "原始目标缺少视角与规则定义",
                    "evidence_refs": ["Raw user goal"],
                    "resolved": False,
                    "resolution_note": None,
                }
            ],
            "status": "awaiting_human",
        }
        return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=proposer_with_phantom_note),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    spec = stage.propose_spec(
        run_id=rid,
        raw_goal="做一款页面赛车小游戏",
        enable_critique=False,
        strict_canonical=False,
    )
    assert spec.minority_notes == []
    assert spec.unresolved_blockers() == ["ambiguity:AMB-1"]


def test_four_agent_ruling_advances_round_clears_ruled_and_note_resolved_forks(
    tmp_path: Path,
) -> None:
    """Reproduces blacknote-v2 P0-1: 3 Round-0 forks -> 2 clicked + 1 note -> Round 1 0 forks."""
    from olympus.core.four_agent_bridge import build_four_agent_spec_preview

    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="blacknote-v2 需求对齐", workflow_name="spec_deliberate")
    base = _four_agent_responder(with_pending_decision=True)

    def blacknote_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "Step 4 (Final Synthesis)" in sys_txt:
            payload = json.loads(resp.content)
            payload["pending_decisions"] = [
                {
                    "decision_id": "HD-1",
                    "topic": "标签体系设计",
                    "why_human_must_decide": "影响笔记组织方式",
                    "parties": ["researcher", "logician"],
                    "blocking": True,
                    "options": [
                        {
                            "option_id": "opt_hybrid_tags",
                            "label": "预设频道 + 自由标签",
                            "summary": "兼顾结构与灵活",
                            "supported_by": ["researcher"],
                            "recommended": True,
                        },
                        {
                            "option_id": "opt_free_tags",
                            "label": "纯自由标签",
                            "summary": "极简",
                            "supported_by": ["contrarian"],
                            "recommended": False,
                        },
                    ],
                },
                {
                    "decision_id": "HD-2",
                    "topic": "首页排序策略",
                    "why_human_must_decide": "决定内容分发逻辑",
                    "parties": ["logician", "contrarian"],
                    "blocking": True,
                    "options": [
                        {
                            "option_id": "opt_latest_and_hot",
                            "label": "支持最新与热榜切换",
                            "summary": "兼顾时效与热度",
                            "supported_by": ["logician"],
                            "recommended": True,
                        },
                        {
                            "option_id": "opt_latest_only",
                            "label": "仅按最新时间流",
                            "summary": "最简单",
                            "supported_by": ["contrarian"],
                            "recommended": False,
                        },
                    ],
                },
                {
                    "decision_id": "HD-3",
                    "topic": "无登录社区发布笔记时，是否允许选填简短作者笔名？",
                    "why_human_must_decide": "决定匿名发布时的署名展示",
                    "parties": ["researcher", "contrarian"],
                    "blocking": True,
                    "options": [
                        {
                            "option_id": "opt_allow_pen_name",
                            "label": "允许选填简短笔名",
                            "summary": "匿名社区增强归属感",
                            "supported_by": ["researcher"],
                            "recommended": True,
                        },
                        {
                            "option_id": "opt_pure_anon",
                            "label": "完全匿名不填笔名",
                            "summary": "发帖零门槛",
                            "supported_by": ["contrarian"],
                            "recommended": False,
                        },
                    ],
                },
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        if "applying authoritative HUMAN rulings" in sys_txt:
            payload = json.loads(resp.content)
            payload["executive_summary"] = (
                "已将全部人工拍板与补充指示落实至 GoalSpec v2：取消匿名发布与手动笔名，"
                "新增轻量账号注册、登录与会话持久化，必须登录后方可发布笔记。"
            )
            payload["resolved_decisions"] = [
                {
                    "decision_id": "HD-3",
                    "resolution": "取消匿名发布与手动笔名，改为必须注册登录后方可发布笔记",
                    "rationale": "用户明确否决无登录发布，原笔名分歧前提已失效",
                }
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=blacknote_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个黑白极简学习笔记社区 blacknote-v2")
    r0_spec = stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个黑白极简学习笔记社区 blacknote-v2", workspace_mode="greenfield"
    )
    assert set(r0_spec.unresolved_blockers()) == {
        "ambiguity:HD-1",
        "ambiguity:HD-2",
        "ambiguity:HD-3",
    }

    r1_spec = stage.handle_four_agent_ask_and_repair(
        run_id=rid,
        raw_goal="做一个黑白极简学习笔记社区 blacknote-v2",
        target_id="human_rulings",
        message=json.dumps(
            {
                "rulings": {
                    "HD-1": {"option_id": "opt_hybrid_tags", "answer": "预设频道 + 自由标签"},
                    "HD-2": {"option_id": "opt_latest_and_hot", "answer": "支持最新与热榜切换"},
                },
                "note": (
                    "无登录社区发布笔记时，是否允许选填简短作者笔名？"
                    "这个肯定不允许啊,就是一定要登录之后才能发布笔记"
                ),
            },
            ensure_ascii=False,
        ),
    )

    assert r1_spec.version == r0_spec.version + 1
    assert r1_spec.unresolved_blockers() == []
    assert all(amb.id != "HD-3" for amb in r1_spec.open_ambiguities)

    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    assert len(summary.four_agent.rounds) == 2
    latest = summary.four_agent.rounds[-1]
    assert latest.round_index == 1
    assert latest.pending_decisions == []
    assert any("必须注册登录" in cf.resolution for cf in latest.resolved_conflicts)
    assert any("预设频道" in cf.resolution for cf in latest.resolved_conflicts)

    preview = build_four_agent_spec_preview(
        run_id=rid,
        goal_spec=r1_spec,
        deliberation_summary=summary,
    )
    assert preview.round_index == 1
    assert preview.spec_version == r1_spec.version
    assert preview.decision_forks == []


def test_four_agent_custom_fork_ruling_and_new_pending_fork_monotonic_id(
    tmp_path: Path,
) -> None:
    """custom:<text> resolves old fork into resolved_conflicts; new forks get monotonic IDs."""
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="自定义分歧与新增分歧测试", workflow_name="spec_deliberate")
    base = _four_agent_responder(with_pending_decision=True)

    def custom_and_new_fork_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "applying authoritative HUMAN rulings" in sys_txt:
            payload = json.loads(resp.content)
            payload["executive_summary"] = "已落实自定义裁决，并就新增登录方式提出一条新分歧。"
            payload["new_pending_decisions"] = [
                {
                    "decision_id": "HD-1",  # intentionally colliding; engine must renumber to HD-2
                    "topic": "登录认证方式选择",
                    "why_human_must_decide": "决定账号系统复杂度",
                    "parties": ["logician", "contrarian"],
                    "blocking": True,
                    "options": [
                        {
                            "option_id": "opt_email_pw",
                            "label": "邮箱 + 密码",
                            "summary": "经典账号体系",
                            "supported_by": ["logician"],
                            "recommended": True,
                        },
                        {
                            "option_id": "opt_magic_link",
                            "label": "邮箱一次性验证码",
                            "summary": "免记密码",
                            "supported_by": ["contrarian"],
                            "recommended": False,
                        },
                    ],
                }
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=custom_and_new_fork_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )

    r1_spec = stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个小红书",
        target_id="human_rulings",
        message=json.dumps(
            {"rulings": {"HD-1": "custom:必须先登录后再加载游标分页信息流"}},
            ensure_ascii=False,
        ),
    )

    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    assert summary.four_agent.rounds[0].pending_decisions[0].chosen_option_id == "custom"
    assert (
        summary.four_agent.rounds[0].pending_decisions[0].chosen_answer
        == "必须先登录后再加载游标分页信息流"
    )
    latest = summary.four_agent.rounds[-1]
    assert latest.round_index == 1
    assert [f.decision_id for f in latest.pending_decisions] == ["HD-2"]
    assert all(f.decision_id != "HD-1" for f in latest.pending_decisions)
    assert any("游标分页信息流" in cf.resolution for cf in latest.resolved_conflicts)
    assert r1_spec.unresolved_blockers() == ["ambiguity:HD-2"]


def test_four_agent_ruling_without_note_blocks_llm_from_auto_resolving_unclicked_fork(
    tmp_path: Path,
) -> None:
    """Invariant #1: without human extra_note, LLM cannot clear unclicked blocking forks."""
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="无备注禁模型越权消解", workflow_name="spec_deliberate")
    base = _four_agent_responder(with_pending_decision=True)

    def overreaching_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "Step 4 (Final Synthesis)" in sys_txt:
            payload = json.loads(resp.content)
            payload["pending_decisions"] = [
                payload["pending_decisions"][0],
                {
                    "decision_id": "HD-2",
                    "topic": "是否允许未登录用户发布笔记",
                    "why_human_must_decide": "核心鉴权边界",
                    "parties": ["logician", "contrarian"],
                    "blocking": True,
                    "options": [
                        {
                            "option_id": "opt_login",
                            "label": "必须登录",
                            "summary": "防垃圾",
                            "supported_by": ["logician"],
                            "recommended": True,
                        },
                        {
                            "option_id": "opt_anon",
                            "label": "允许匿名",
                            "summary": "低门槛",
                            "supported_by": ["contrarian"],
                            "recommended": False,
                        },
                    ],
                },
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        if "applying authoritative HUMAN rulings" in sys_txt:
            payload = json.loads(resp.content)
            # LLM attempts to resolve unclicked HD-2 even though human gave no extra_note
            payload["resolved_decisions"] = [
                {
                    "decision_id": "HD-2",
                    "resolution": "模型擅自决定允许匿名",
                    "rationale": "unauthorized",
                }
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=overreaching_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个小红书")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
    )

    r1_spec = stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个小红书",
        target_id="human_rulings",
        message=json.dumps(
            {"rulings": {"HD-1": {"option_id": "opt-b", "answer": "按页分页加载（每页20条）"}}},
            ensure_ascii=False,
        ),
    )

    # HD-2 must remain pending and blocking because the human neither clicked it nor wrote a note
    assert r1_spec.unresolved_blockers() == ["ambiguity:HD-2"]
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    latest = summary.four_agent.rounds[-1]
    assert [f.decision_id for f in latest.pending_decisions] == ["HD-2"]
    assert all("模型擅自决定" not in cf.resolution for cf in latest.resolved_conflicts)


def test_blacknote_revise_only_premise_invalidation_clears_hd3_even_when_captain_omits_resolved(
    tmp_path: Path,
) -> None:
    """When a free-text note flips no-login to login-required, HD-3 clears deterministically
    even if the LLM Captain forgets to populate resolved_decisions, while unrelated HD-4 stays.
    """
    store = RunStore(tmp_path / "runs.db")
    rid = store.create_run(
        title="做一个黑白极简学习笔记社区 blacknote-v2", workflow_name="spec_deliberate"
    )
    base = _four_agent_responder(with_pending_decision=True)

    def premise_flip_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "Step 4 (Final Synthesis)" in sys_txt:
            payload = json.loads(resp.content)
            payload["pending_decisions"] = [
                {
                    "decision_id": "HD-1",
                    "topic": "标签策略",
                    "why_human_must_decide": "影响检索方式",
                    "parties": ["researcher", "contrarian"],
                    "blocking": True,
                    "options": [
                        {
                            "option_id": "opt_hybrid_tags",
                            "label": "预设频道 + 自由标签",
                            "summary": "兼顾导航与灵活",
                            "supported_by": ["researcher"],
                            "recommended": True,
                        }
                    ],
                },
                {
                    "decision_id": "HD-2",
                    "topic": "首页排序方式",
                    "why_human_must_decide": "影响消费效率",
                    "parties": ["logician", "contrarian"],
                    "blocking": True,
                    "options": [
                        {
                            "option_id": "opt_latest_and_hot",
                            "label": "支持最新与热榜切换",
                            "summary": "兼顾实时与精选",
                            "supported_by": ["logician"],
                            "recommended": True,
                        }
                    ],
                },
                {
                    "decision_id": "HD-3",
                    "topic": "无登录社区发布笔记时，是否允许选填简短作者笔名？",
                    "why_human_must_decide": "决定匿名发布场景下的署名方式",
                    "parties": ["researcher", "contrarian"],
                    "blocking": True,
                    "options": [
                        {
                            "option_id": "opt_penname",
                            "label": "允许选填简短笔名",
                            "summary": "无登录场景下降低归属门槛",
                            "supported_by": ["researcher"],
                            "recommended": True,
                        }
                    ],
                },
                {
                    "decision_id": "HD-4",
                    "topic": "首页卡片是否展示字数统计？",
                    "why_human_must_decide": "影响首屏视觉密度",
                    "parties": ["contrarian"],
                    "blocking": True,
                    "options": [
                        {
                            "option_id": "opt_hide_count",
                            "label": "首屏不显示字数",
                            "summary": "保持极简",
                            "supported_by": ["contrarian"],
                            "recommended": True,
                        }
                    ],
                },
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        if "applying authoritative HUMAN rulings" in sys_txt:
            payload = json.loads(resp.content)
            # Simulate real blacknote-v2 bug: Captain updates spec to login-required,
            # but omits resolved_decisions for HD-3.
            payload["spec"]["goal"] = (
                "打造黑白极简学习笔记社区，用户先登录后发布并以登录用户名作为作者"
            )
            payload["spec"]["constraints"] = [
                "必须先注册登录才可发布笔记，默认以登录用户名作为作者"
            ]
            payload["spec"]["out_of_scope"] = ["不支持匿名或无登录发布笔记"]
            payload["resolved_decisions"] = []
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=premise_flip_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个黑白极简学习笔记社区 blacknote-v2")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个黑白极简学习笔记社区 blacknote-v2", workspace_mode="greenfield"
    )

    r1_spec = stage.handle_four_agent_ask_and_repair(
        run_id=rid,
        raw_goal="做一个黑白极简学习笔记社区 blacknote-v2",
        target_id="human_rulings",
        message=json.dumps(
            {
                "rulings": {
                    "HD-1": {"option_id": "opt_hybrid_tags", "answer": "预设频道 + 自由标签"},
                    "HD-2": {"option_id": "opt_latest_and_hot", "answer": "支持最新与热榜切换"},
                },
                "note": "改成先登录后发布，以登录用户名作为作者",
            },
            ensure_ascii=False,
        ),
    )

    # HD-3 is deterministically cleared by premise invalidation; unrelated HD-4 remains pending.
    assert r1_spec.unresolved_blockers() == ["ambiguity:HD-4"]
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    archived_r0 = {f.decision_id: f for f in summary.four_agent.rounds[0].pending_decisions}
    assert archived_r0["HD-3"].chosen_option_id == "custom"
    assert archived_r0["HD-3"].chosen_answer
    assert archived_r0["HD-4"].chosen_answer is None
    latest = summary.four_agent.rounds[-1]
    assert [f.decision_id for f in latest.pending_decisions] == ["HD-4"]
    assert any(
        "前提已失效" in cf.rationale and "HD-3" in cf.rationale
        for cf in latest.resolved_conflicts
    )


def test_run_four_agent_round_followup_reconciles_prior_pending_decisions(
    tmp_path: Path,
) -> None:
    """Natural-language follow-up round reconciles prior pending_decisions and archives audit."""
    store = RunStore(tmp_path / "runs.db")
    rid = store.create_run(title="做一个学习笔记社区", workflow_name="spec_deliberate")
    base = _four_agent_responder(with_pending_decision=True)
    synth_calls = {"count": 0}

    def followup_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "Step 4 (Final Synthesis)" in sys_txt:
            synth_calls["count"] += 1
            payload = json.loads(resp.content)
            if synth_calls["count"] == 1:
                payload["pending_decisions"] = [
                    {
                        "decision_id": "HD-1",
                        "topic": "无登录社区发布笔记时，是否允许选填简短作者笔名？",
                        "why_human_must_decide": "匿名署名策略",
                        "parties": ["researcher", "contrarian"],
                        "blocking": True,
                        "options": [
                            {
                                "option_id": "opt_pen",
                                "label": "允许选填笔名",
                                "summary": "免登录发帖",
                                "supported_by": ["researcher"],
                                "recommended": True,
                            }
                        ],
                    }
                ]
            else:
                payload["spec"]["goal"] = "先登录后发布学习笔记，以登录用户名作为作者"
                payload["spec"]["out_of_scope"] = ["不支持匿名/无登录发帖"]
                payload["resolved_decisions"] = [
                    {
                        "decision_id": "HD-1",
                        "resolution": "改为先登录后发布，直接展示登录用户名",
                        "rationale": "用户追问已推翻无登录前提",
                    }
                ]
                payload["pending_decisions"] = []
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=followup_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个学习笔记社区")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个学习笔记社区", workspace_mode="greenfield"
    )
    r1_spec = stage.run_four_agent_deliberation(
        run_id=rid,
        raw_goal="做一个学习笔记社区",
        workspace_mode="greenfield",
        follow_up="改成先登录后发布，以登录用户名作为作者",
    )
    assert r1_spec.unresolved_blockers() == []
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    assert len(summary.four_agent.rounds) == 2
    assert summary.four_agent.rounds[0].pending_decisions[0].chosen_answer == (
        "改为先登录后发布，直接展示登录用户名"
    )
    assert summary.four_agent.rounds[1].pending_decisions == []
    assert any(
        "先登录后发布" in cf.resolution for cf in summary.four_agent.rounds[1].resolved_conflicts
    )


def test_run_four_agent_round_followup_drops_reconciled_zombie_from_synth_pending(
    tmp_path: Path,
) -> None:
    """P1-3: even if Captain echoes a reconciled/invalidated HD-1 back into synth.pending_decisions,
    run_four_agent_round strips it instead of renumbering it into a zombie HD-2.
    """
    store = RunStore(tmp_path / "runs.db")
    rid = store.create_run(title="防僵尸HD-2重生", workflow_name="spec_deliberate")
    base = _four_agent_responder(with_pending_decision=True)
    synth_calls = {"count": 0}
    hd1_payload = {
        "decision_id": "HD-1",
        "topic": "无登录社区发布笔记时，是否允许选填简短作者笔名？",
        "why_human_must_decide": "匿名署名策略",
        "parties": ["researcher", "contrarian"],
        "blocking": True,
        "options": [
            {
                "option_id": "opt_pen",
                "label": "允许选填笔名",
                "summary": "免登录发帖",
                "supported_by": ["researcher"],
                "recommended": True,
            }
        ],
    }

    def echoing_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "Step 4 (Final Synthesis)" in sys_txt:
            synth_calls["count"] += 1
            payload = json.loads(resp.content)
            if synth_calls["count"] == 1:
                payload["pending_decisions"] = [hd1_payload]
            else:
                payload["spec"]["goal"] = "先登录后发布学习笔记，以登录用户名作为作者"
                payload["spec"]["out_of_scope"] = ["不支持匿名/无登录发帖"]
                payload["resolved_decisions"] = []
                # Simulate model bug: forgets resolved_decisions AND echoes old HD-1 back.
                payload["pending_decisions"] = [hd1_payload]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=echoing_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个学习笔记社区")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个学习笔记社区", workspace_mode="greenfield"
    )
    r1_spec = stage.run_four_agent_deliberation(
        run_id=rid,
        raw_goal="做一个学习笔记社区",
        workspace_mode="greenfield",
        follow_up="改成先登录后发布，以登录用户名作为作者",
    )
    assert r1_spec.unresolved_blockers() == []
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    assert summary.four_agent.rounds[1].pending_decisions == []


def test_single_ledger_freeform_premise_invalidation_keeps_ledgers_synced(tmp_path: Path) -> None:
    """Freeform revision invalidating a fork premise clears it cleanly across both ledgers
    and blocks Captain from reviving the invalidated topic in new_pending_decisions.
    """
    from olympus.core.four_agent_bridge import build_four_agent_spec_preview

    store = RunStore(tmp_path / "runs.db")
    rid = store.create_run(title="自由修订推翻前提单账本测试", workflow_name="spec_deliberate")
    base = _four_agent_responder(with_pending_decision=True)

    hd_collab = {
        "decision_id": "HD-1",
        "topic": "多用户实时协作编辑冲突解决策略",
        "why_human_must_decide": "决定多人协同同步架构",
        "parties": ["logician", "contrarian"],
        "blocking": True,
        "options": [
            {
                "option_id": "opt_crdt",
                "label": "CRDT 自动合并",
                "summary": "无锁实时协作",
                "supported_by": ["logician"],
                "recommended": True,
            },
            {
                "option_id": "opt_lww",
                "label": "最后写入覆盖",
                "summary": "实现简单",
                "supported_by": ["contrarian"],
                "recommended": False,
            },
        ],
    }
    hd_export = {
        "decision_id": "HD-2",
        "topic": "默认导出文档格式",
        "why_human_must_decide": "影响离线备份体验",
        "parties": ["researcher", "logician"],
        "blocking": True,
        "options": [
            {
                "option_id": "opt_md",
                "label": "Markdown 文件",
                "summary": "通用纯文本",
                "supported_by": ["researcher"],
                "recommended": True,
            },
        ],
    }

    def premise_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "Step 4 (Final Synthesis)" in sys_txt:
            payload = json.loads(resp.content)
            payload["pending_decisions"] = [hd_collab, hd_export]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        if "applying authoritative HUMAN rulings" in sys_txt:
            payload = json.loads(resp.content)
            payload["resolved_decisions"] = []
            payload["new_pending_decisions"] = [
                {
                    **hd_collab,
                    "decision_id": "HD-99",
                    "topic": "多用户实时协作编辑冲突解决策略",
                }
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=premise_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个笔记应用")
    r0_spec = stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个笔记应用", workspace_mode="greenfield"
    )
    assert r0_spec.unresolved_blockers() == ["ambiguity:HD-1", "ambiguity:HD-2"]

    r1_spec = stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个笔记应用",
        target_id="human_rulings",
        message=json.dumps(
            {"note": "改为单人纯本地笔记工具，不需要多用户实时协作编辑功能"},
            ensure_ascii=False,
        ),
    )

    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    latest = summary.four_agent.rounds[-1]
    assert [f.decision_id for f in latest.pending_decisions] == ["HD-2"]
    assert r1_spec.unresolved_blockers() == ["ambiguity:HD-2"]
    assert any(
        cf.overridden_by_human and "多用户实时协作" in cf.topic
        for cf in latest.resolved_conflicts
    )
    preview = build_four_agent_spec_preview(
        run_id=rid, goal_spec=r1_spec, deliberation_summary=summary
    )
    assert [f.decision_id for f in preview.decision_forks] == ["HD-2"]
    assert [b.decision_id for b in preview.unresolved_blockers] == ["HD-2"]


def test_single_ledger_partial_ruling_and_option_only_projection(tmp_path: Path) -> None:
    """Partial ruling keeps remaining forks strictly aligned between pending_decisions and
    GoalSpec.open_ambiguities; option-only rulings also project as resolved without drift.
    """
    from olympus.core.contracts import HumanDecisionFork, HumanDecisionOption
    from olympus.core.four_agent_bridge import (
        build_four_agent_spec_preview,
        project_open_ambiguities_from_decisions,
    )

    store = RunStore(tmp_path / "runs.db")
    rid = store.create_run(title="部分裁决单账本测试", workflow_name="spec_deliberate")
    base = _four_agent_responder(with_pending_decision=True)

    forks = [
        {
            "decision_id": f"HD-{i}",
            "topic": topic,
            "why_human_must_decide": "影响首版范围",
            "parties": ["researcher", "contrarian"],
            "blocking": True,
            "options": [
                {
                    "option_id": f"opt_{i}",
                    "label": f"方案 {i}",
                    "summary": "推荐方案",
                    "supported_by": ["researcher"],
                    "recommended": True,
                }
            ],
        }
        for i, topic in ((1, "主题皮肤方案"), (2, "快捷键自定义方案"), (3, "离线缓存容量上限"))
    ]

    def multi_fork_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "Step 4 (Final Synthesis)" in sys_txt:
            payload = json.loads(resp.content)
            payload["pending_decisions"] = forks
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=multi_fork_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个编辑器")
    stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个编辑器", workspace_mode="greenfield"
    )

    r1_spec = stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个编辑器",
        target_id="human_rulings",
        message=json.dumps({"rulings": {"HD-1": {"option_id": "opt_1", "answer": "方案 1"}}}),
    )
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    latest = summary.four_agent.rounds[-1]
    assert [f.decision_id for f in latest.pending_decisions] == ["HD-2", "HD-3"]
    assert r1_spec.unresolved_blockers() == ["ambiguity:HD-2", "ambiguity:HD-3"]
    assert any(
        cf.overridden_by_human and "主题皮肤方案" in cf.topic
        for cf in latest.resolved_conflicts
    )
    preview = build_four_agent_spec_preview(
        run_id=rid, goal_spec=r1_spec, deliberation_summary=summary
    )
    assert [f.decision_id for f in preview.decision_forks] == ["HD-2", "HD-3"]
    assert [b.decision_id for b in preview.unresolved_blockers] == ["HD-2", "HD-3"]

    opt_only = HumanDecisionFork(
        decision_id="HD-9",
        topic="分页模式",
        why_human_must_decide="交互体验",
        options=[HumanDecisionOption(option_id="cursor", label="游标分页", recommended=True)],
        chosen_option_id="cursor",
        chosen_answer=None,
    )
    projected = project_open_ambiguities_from_decisions([opt_only])
    assert len(projected) == 1
    assert projected[0].answer == "游标分页"


def test_single_ledger_accept_risk_clears_both_ledgers_with_audit_trail(tmp_path: Path) -> None:
    """accept_risk clears all pending_decisions and open_ambiguities atomically with audit trail."""
    from olympus.core.four_agent_bridge import (
        apply_accept_risk_to_four_agent,
        build_four_agent_spec_preview,
    )

    store = RunStore(tmp_path / "runs.db")
    rid = store.create_run(title="accept_risk 单账本同步测试", workflow_name="spec_deliberate")
    base = _four_agent_responder(with_pending_decision=True)

    def stubborn_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        resp = base(msgs, tools)
        sys_txt = msgs[0].content if msgs else ""
        if "applying authoritative HUMAN rulings" in sys_txt:
            payload = json.loads(resp.content)
            payload["new_pending_decisions"] = [
                {
                    "decision_id": "HD-99",
                    "topic": "额外阻断项",
                    "why_human_must_decide": "测试防反弹",
                    "parties": ["contrarian"],
                    "blocking": True,
                    "options": [],
                }
            ]
            return pb.LLMResponse(content=json.dumps(payload, ensure_ascii=False))
        return resp

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=stubborn_responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    _seed_spec(store, rid, "做一个内部报表工具")
    r0_spec = stage.run_four_agent_deliberation(
        run_id=rid, raw_goal="做一个内部报表工具", workspace_mode="greenfield"
    )
    r0_summary = stage.load_deliberation_summary(rid)
    assert r0_summary is not None
    assert r0_spec.unresolved_blockers() == ["ambiguity:HD-1"]

    ar_spec, ar_summary = apply_accept_risk_to_four_agent(
        goal_spec=r0_spec,
        deliberation_summary=r0_summary,
        reason="首版内部试用接受默认风险",
        approver="kyrie",
    )
    assert ar_spec.unresolved_blockers() == []
    assert ar_summary.four_agent is not None
    ar_round = ar_summary.four_agent.rounds[-1]
    assert ar_round.pending_decisions[0].chosen_option_id == "accept_risk"
    assert "accept_risk:kyrie" in (ar_round.pending_decisions[0].chosen_answer or "")
    assert any(
        cf.overridden_by_human and "accept_risk" in cf.rationale
        for cf in ar_round.resolved_conflicts
    )
    ar_preview = build_four_agent_spec_preview(
        run_id=rid, goal_spec=ar_spec, deliberation_summary=ar_summary
    )
    assert ar_preview.decision_forks == []
    assert ar_preview.unresolved_blockers == []

    # Progress snapshot also zeroes pending_decision_count after spec.risk_accepted event
    from olympus.core.four_agent_bridge import project_four_agent_progress

    events = store.list_events(rid)
    max_seq = max((ev.event_seq for ev in events), default=0)
    risk_ev = events[-1].model_copy(
        update={
            "event_seq": max_seq + 1,
            "event_type": "spec.risk_accepted",
            "payload": {"reason": "manual accept_risk"},
        }
    )
    prog = project_four_agent_progress(
        run_id=rid, events=[*events, risk_ev], persisted=r0_summary.four_agent
    )
    assert prog is not None and prog.pending_decision_count == 0

    r1_spec = stage.apply_four_agent_ruling(
        run_id=rid,
        raw_goal="做一个内部报表工具",
        target_id="human_rulings",
        message=json.dumps(
            {"accept_risk": True, "reason": "按推荐方案先行落地，接受初期边界风险"},
            ensure_ascii=False,
        ),
    )
    summary = stage.load_deliberation_summary(rid)
    assert summary is not None and summary.four_agent is not None
    assert summary.four_agent.rounds[0].pending_decisions[0].chosen_option_id == "accept_risk"
    latest = summary.four_agent.rounds[-1]
    assert latest.pending_decisions == []
    assert r1_spec.unresolved_blockers() == []
    assert any(
        cf.overridden_by_human and "accept_risk" in cf.rationale
        for cf in latest.resolved_conflicts
    )

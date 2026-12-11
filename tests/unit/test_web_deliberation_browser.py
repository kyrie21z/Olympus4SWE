"""Browser regression for Stage 2 deliberation panel and Gate 2a interactions."""

from __future__ import annotations

import importlib
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from olympus.core import contracts as c
from olympus.core.store import RunStore
from olympus.providers.base import LLMResponse, MockLLMProvider
from olympus.stages.deliberation import DesignDeliberationState
from olympus.web.server import AriadneApp, create_fastapi_app
from olympus.web.supervisor import RunSupervisor

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


def _seed_stage2_run(store: RunStore, artifacts_root: Path) -> str:
    spec = c.GoalSpec(
        spec_id="spec-delib-ui",
        goal="Build a paginated catalog API",
        requirements=[
            c.RequirementItem(
                id="R1",
                description="List catalog items with cursor",
                acceptance_criteria=["GET /api/items returns cursor-paginated items"],
            )
        ],
        status=c.SpecStatus.CONFIRMED,
    )
    run_id = store.create_run(title="Catalog API", workflow_name="deliberative_blueprint")
    store.save_spec(run_id, spec, actor="align")
    store.record_approval(
        c.ApprovalRecord(
            run_id=run_id,
            target=c.ApprovalTarget.GOAL_SPEC,
            target_id=spec.spec_id,
            target_hash=spec.content_hash,
            decision=c.ApprovalDecision.APPROVED,
            approver="human",
        )
    )
    state = DesignDeliberationState(
        run_id=run_id,
        spec_id=spec.spec_id,
        spec_hash=spec.content_hash,
        repo_brief=c.RepoContextBrief(
            summary="Clean greenfield catalog module",
            relevant_paths=["src/catalog.py"],
            key_seams=["GET /api/items"],
        ),
        options=[
            c.RouteOption(
                option_id="opt-1", constraint_axis="minimal_diff",
                summary="Single-module cursor handler", target_paths=["src/catalog.py"],
                key_seams=["GET /api/items"], tradeoffs=["Tight coupling"],
                estimated_blast_radius="small",
            ),
            c.RouteOption(
                option_id="opt-2", constraint_axis="clean_seam",
                summary="Layered CatalogService and repository",
                target_paths=["src/service.py", "src/repo.py"],
                key_seams=["CatalogService.list"], tradeoffs=["Extra file"],
                estimated_blast_radius="medium",
            ),
        ],
        review=c.DeliberationReview(
            challenges=[
                c.ChallengeItem(
                    challenge_id="CH-1", target_option_id="opt-1", kind="fact_verification",
                    severity=c.CritiqueSeverity.BLOCKING,
                    summary="Handler skips cursor bounds check",
                    evidence_refs=["src/catalog.py:12"],
                )
            ],
            divergences=[
                c.DivergencePoint(
                    divergence_id="DIV-1", axis="layering", option_ids=["opt-1", "opt-2"],
                    statement="Inline handler vs dedicated CatalogService",
                )
            ],
        ),
    )
    run_dir = artifacts_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "deliberation-design.json").write_text(state.model_dump_json(), encoding="utf-8")
    store.append_event(
        run_id=run_id, stage="design_deliberation", event_type="deliberation.round_completed",
        actor="deliberate_design",
        payload={"stage": "design_deliberation", "round_index": 0, "trigger": "initial"},
    )
    store.set_run_status(run_id, c.RunStatus.AWAITING_HUMAN)
    return run_id


@pytest.fixture
def delib_server(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    store, artifacts_root = RunStore(tmp_path / "runs.db"), tmp_path / "artifacts"
    run_id = _seed_stage2_run(store, artifacts_root)
    supervisor = RunSupervisor(
        store=store, workspace_root=repo, artifacts_root=artifacts_root,
        provider_builder=lambda _cfg: MockLLMProvider(
            responder=lambda *_a, **_k: LLMResponse(content="{}")
        ),
    )
    app = AriadneApp(
        store=store, workspace_root=repo, artifacts_root=artifacts_root, supervisor=supervisor
    )
    server = uvicorn.Server(
        uvicorn.Config(create_fastapi_app(app), host="127.0.0.1", port=0, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started:
        assert time.monotonic() <= deadline, "uvicorn server did not start within 10s"
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}", run_id
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        supervisor.shutdown()


def test_stage2_panel_blocks_until_disposition_then_selects_direction(delib_server) -> None:
    url, run_id = delib_server
    expect = playwright.expect
    with playwright.sync_playwright() as runtime:
        chrome = os.environ.get("CHROME_PATH")
        browser = (
            runtime.chromium.launch(executable_path=chrome)
            if chrome
            else runtime.chromium.launch()
        )
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(f"{url}/?run={run_id}&lang=zh#topology")
            panel = page.locator("#delib-stage2")
            expect(panel).to_be_visible()
            ch_card = panel.locator("[data-challenge-id='CH-1']")
            expect(ch_card).to_contain_text("R2 独立审稿 Agent")
            expect(ch_card).to_contain_text("opt-1")
            panel.get_by_role("tab", name="候选路线对照 (2)").click()
            expect(panel.locator("#btn-select-direction")).to_be_disabled()
            panel.get_by_role("tab", name="对抗质疑与分歧 (1 / 1)").click()
            ch_card.get_by_role("button", name="采纳并修复").click()
            expect(ch_card).to_contain_text("已采纳并要求修复")
            panel.get_by_role("tab", name="候选路线对照 (2)").click()
            expect(panel.locator("#btn-select-direction")).to_be_enabled()
            opt2 = panel.locator("[data-option-id='opt-2']")
            opt2.get_by_role("button", name="选为主路线").click()
            panel.locator("#btn-select-direction").click()
            expect(panel).to_contain_text("已选定 opt-2")
        finally:
            browser.close()


def _seed_stage1_run(store: RunStore, artifacts_root: Path) -> str:
    note = c.CritiqueNote(
        id="N-SCOPE-1",
        perspective=c.CritiquePerspective.PRODUCT,
        severity=c.CritiqueSeverity.BLOCKING,
        summary="Login redirect behavior is unspecified for guests",
        evidence_refs=["R1"],
    )
    amb = c.AmbiguityItem(
        id="C-SCOPE-1",
        question="Which auth method should MVP support?",
        options=["Username + password", "Phone OTP"],
        blocking=True,
        impact="Defines registration flow",
        default_assumption="Username + password",
    )
    spec = c.GoalSpec(
        spec_id="spec-stage1-ui",
        goal="Build a note-sharing community MVP",
        requirements=[
            c.RequirementItem(
                id="R1",
                description="Guests browse notes and sign in to post",
                acceptance_criteria=["Unauthenticated write returns 401"],
            )
        ],
        open_ambiguities=[amb],
        minority_notes=[note],
        status=c.SpecStatus.AWAITING_HUMAN,
    )
    summary = c.DeliberationSummary(
        stage="align_deliberation",
        choices=[
            c.DeliberationChoice(
                choice_id="C-SCOPE-1",
                question=amb.question,
                options=list(amb.options),
                why_it_matters=amb.impact,
                recommended_default=amb.default_assumption,
                blocking=True,
            )
        ],
        blocking_notes=[note],
        merged_notes=[note],
        suppressed_duplicates=1,
    )
    run_id = store.create_run(title="Community MVP", workflow_name="deliberative_blueprint")
    store.save_spec(run_id, spec, actor="align")
    run_dir = artifacts_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "deliberation-align.json").write_text(summary.model_dump_json(), encoding="utf-8")
    store.append_event(
        run_id=run_id,
        stage="align_deliberation",
        event_type="deliberation.round_completed",
        actor="critic",
        payload={"stage": "align_deliberation", "round_index": 0, "trigger": "initial"},
    )
    store.set_run_status(run_id, c.RunStatus.AWAITING_HUMAN)
    return run_id


def test_stage1_panel_confirms_choice_and_disposes_blocking_note(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store, artifacts_root = RunStore(tmp_path / "runs.db"), tmp_path / "artifacts"
    run_id = _seed_stage1_run(store, artifacts_root)
    supervisor = RunSupervisor(
        store=store, workspace_root=repo, artifacts_root=artifacts_root,
        provider_builder=lambda _cfg: MockLLMProvider(
            responder=lambda *_a, **_k: LLMResponse(content="{}")
        ),
    )
    app = AriadneApp(
        store=store, workspace_root=repo, artifacts_root=artifacts_root, supervisor=supervisor
    )
    server = uvicorn.Server(
        uvicorn.Config(create_fastapi_app(app), host="127.0.0.1", port=0, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started:
        assert time.monotonic() <= deadline, "uvicorn server did not start within 10s"
        time.sleep(0.01)
    url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    expect = playwright.expect
    try:
        with playwright.sync_playwright() as runtime:
            chrome = os.environ.get("CHROME_PATH")
            browser = (
                runtime.chromium.launch(executable_path=chrome)
                if chrome
                else runtime.chromium.launch()
            )
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.goto(f"{url}/?run={run_id}&lang=zh#topology")
                panel = page.locator("#delib-stage1")
                expect(panel).to_be_visible()
                expect(page.locator("#clarify-panel")).to_be_hidden()

                choice = panel.locator("[data-choice-id='C-SCOPE-1']")
                expect(choice).to_contain_text("产品评审 Agent")
                choice.get_by_role("button", name="确认选择").click()
                expect(choice).to_contain_text("已选定")

                panel.get_by_role("tab", name="三视角评审意见 (1)").click()
                note_card = panel.locator("[data-note-id='N-SCOPE-1']")
                expect(note_card).to_contain_text("产品评审 Agent")
                expect(note_card).to_contain_text("R1")
                note_card.get_by_role("button", name="采纳并修复").click()
                expect(note_card).to_contain_text("已处置")
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        supervisor.shutdown()


def test_stage1_proposal_board_consensus_fusion_and_reverify(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store, artifacts_root = RunStore(tmp_path / "runs.db"), tmp_path / "artifacts"
    spec = c.GoalSpec(
        spec_id="spec-s1-prop",
        goal="图文社区 MVP",
        deliverable_kind="web_app",
        observable_surfaces=["Web UI"],
        actors=["guest", "member"],
        test_seams=["GET /"],
        requirements=[
            c.RequirementItem(
                id="R1",
                actor="member",
                description="已登录用户发布图文笔记",
                acceptance_criteria=["提交后在信息流展示"],
            )
        ],
        constraints=["未登录写操作返回 401"],
        status=c.SpecStatus.AWAITING_HUMAN,
    )
    opt1 = c.RequirementOption(
        option_id="req-1",
        axis="mvp_lean",
        title="最小闭环版",
        positioning="聚焦发帖与浏览最短路径",
        in_scope_journeys=["发帖并在首页看到卡片"],
        highlights=[
            c.RequirementHighlight(
                highlight_id="hl-1", option_id="req-1", title="极简闭环", detail="仅做核心流"
            )
        ],
    )
    opt2 = c.RequirementOption(
        option_id="req-2",
        axis="risk_nfr_first",
        title="边界风控版",
        positioning="强化权限拦截与幂等一致",
        in_scope_journeys=["未登录写操作统一 401"],
        highlights=[
            c.RequirementHighlight(
                highlight_id="hl-2", option_id="req-2", title="幂等防护", detail="点赞防重"
            )
        ],
    )
    summary = c.DeliberationSummary(
        stage="align_deliberation",
        phase="proposal_selection",
        adaptive_mode="full_deliberation",
        adaptive_reason="宽目标启用完整三路交锋",
        requirement_brief="原始目标：做一个小红书",
        requirement_options=[opt1, opt2],
        consensus_points=[
            c.ConsensusPoint(
                consensus_id="CON-1",
                topic="未登录拦截",
                agreed_rule="写操作必须登录",
                converged_from=["req-1", "req-2"],
            )
        ],
        rebuttal_exchanges=[
            c.RebuttalExchange(
                topic="未登录拦截",
                challenger_option_id="req-2",
                target_option_id="req-1",
                critique="未登录写操作需明确拦截",
                response="同意作为默认基线",
                outcome="converged",
            )
        ],
        requirement_divergences=[
            c.RequirementDivergence(
                divergence_id="DIV-1",
                dimension="互动能力",
                option_positions={"req-1": "仅点赞", "req-2": "点赞+幂等防重"},
                why_it_matters="决定首版互动边界",
            )
        ],
        reverify_results=[
            c.ReverifyItem(
                note_id="N-1",
                perspective=c.CritiquePerspective.PRODUCT,
                verdict="resolved",
                explanation="已补齐登录回跳条款",
                affected_refs=["R1"],
            )
        ],
        spec_change_summary=["修订需求 R1 及其验收标准"],
    )
    run_id = store.create_run(title="Proposal Board", workflow_name="deliberative_blueprint")
    store.save_spec(run_id, spec, actor="align")
    run_dir = artifacts_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "deliberation-align.json").write_text(summary.model_dump_json(), encoding="utf-8")
    store.set_run_status(run_id, c.RunStatus.AWAITING_HUMAN)

    def responder(msgs: list[Any], *_a: Any, **_k: Any) -> LLMResponse:
        text = "\n".join(getattr(m, "content", "") for m in msgs)
        if "CritiqueOutput" in text:
            return LLMResponse(
                content=(
                    '{"notes": [{"id": "W-1", "perspective": "qa", "severity": "warning",'
                    ' "summary": "补充空状态文案", "evidence_refs": ["R1"]}],'
                    ' "choices": [], "code_conflicts": []}'
                )
            )
        return LLMResponse(content=spec.model_dump_json())

    supervisor = RunSupervisor(
        store=store,
        workspace_root=repo,
        artifacts_root=artifacts_root,
        provider_builder=lambda **_kw: MockLLMProvider(responder=responder),
    )
    app = AriadneApp(
        store=store, workspace_root=repo, artifacts_root=artifacts_root, supervisor=supervisor
    )
    server = uvicorn.Server(
        uvicorn.Config(create_fastapi_app(app), host="127.0.0.1", port=0, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started:
        assert time.monotonic() <= deadline
        time.sleep(0.01)
    url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    expect = playwright.expect
    try:
        with playwright.sync_playwright() as runtime:
            chrome = os.environ.get("CHROME_PATH")
            browser = (
                runtime.chromium.launch(executable_path=chrome)
                if chrome
                else runtime.chromium.launch()
            )
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.goto(f"{url}/?run={run_id}&lang=zh#topology")
                panel = page.locator("#delib-stage1")
                expect(panel).to_be_visible()
                expect(panel).to_contain_text("完整三路交锋")
                expect(panel.locator("#delib-stage1-consensus")).to_contain_text("未登录拦截")
                expect(panel.locator("#delib-stage1-reverify")).to_contain_text("已补齐登录回跳条款")
                panel.locator("[data-highlight-id='hl-2']").click()
                panel.locator("#btn-select-req-option").click()
                expect(panel.locator("#delib-stage1-advisory-fold")).to_be_visible()
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        supervisor.shutdown()

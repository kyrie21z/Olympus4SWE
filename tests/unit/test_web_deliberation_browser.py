"""Browser regression for Stage 2 deliberation panel and Gate 2a interactions."""

from __future__ import annotations

import importlib
import os
import threading
import time
from pathlib import Path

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


def test_stage2_panel_blocks_until_disposition_then_selects_direction(
    delib_server, browser
) -> None:
    url, run_id = delib_server
    expect = playwright.expect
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


def test_stage1_panel_confirms_choice_and_disposes_blocking_note(
    tmp_path: Path, browser
) -> None:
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
        server.should_exit = True
        thread.join(timeout=10.0)
        supervisor.shutdown()


@pytest.mark.parametrize("workflow", ["deliberative_blueprint", "full_sdlc_tdd_review"])
def test_stage1_four_agent_panel_ruling_override_and_round_history(
    tmp_path: Path, workflow: str, browser
) -> None:
    from tests.unit.test_four_agent_deliberation import _four_agent_responder

    repo = tmp_path / "repo"
    repo.mkdir()
    store, artifacts_root = RunStore(tmp_path / "runs.db"), tmp_path / "artifacts"
    responder = _four_agent_responder(with_pending_decision=True)
    supervisor = RunSupervisor(
        store=store,
        workspace_root=repo,
        artifacts_root=artifacts_root,
        provider_builder=lambda **_kw: MockLLMProvider(responder=responder),
    )
    app = AriadneApp(
        store=store,
        workspace_root=repo,
        artifacts_root=artifacts_root,
        supervisor=supervisor,
    )
    run_id = supervisor.start_run(
        title="做一个小红书",
        raw_input="做一个小红书",
        workflow_name=workflow,
        workspace_root=repo,
        workspace_mode="greenfield",
        sync=True,
    )["run_id"]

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
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{url}/?run={run_id}&lang=zh#topology")
        panel = page.locator("[aria-label='Stage 1 四角色多体协同']")
        expect(panel).to_be_visible()
        expect(page.locator("#clarify-panel")).to_be_hidden()

        # Before human ruling: approve CTA is hidden; top banner prompts ruling
        expect(panel).to_contain_text("按当前规格与默认假设直接开跑")
        expect(panel).to_contain_text("先补答这 1 项")
        approve_btn = panel.get_by_role("button", name="批准 GoalSpec 并进入 Stage 2")
        expect(approve_btn).to_have_count(0)

        # 5-step phase rail buttons jump directly to corresponding views
        panel.get_by_role("button", name="队长拆解").click()
        expect(panel).to_contain_text("第 1 步 · 总控队长问题拆解")

        # Tab 2: Peer-review debate shows directional who -> whom attribution
        panel.get_by_role("tab", name="② 同伴互审辩论室 (3)").click()
        expect(panel).to_contain_text("创意反共识 Agent")
        expect(panel).to_contain_text("事实调研 Agent")

        # Tab 3: Select option B on HD-1 and submit fast ruling -> advances round & unlocks approval
        panel.get_by_role("tab", name="③ 待你拍板与结论 (1)").click()
        panel.get_by_role("button", name="按页分页加载（每页20条）").click()
        panel.get_by_role("button", name="提交我的拍板（1/1），更新 GoalSpec").click()
        expect(panel).to_contain_text("按页分页加载（每页20条）", timeout=10_000)
        expect(panel).to_contain_text("人工拍板（原分歧 HD-1）", timeout=10_000)
        expect(approve_btn).to_be_visible(timeout=10_000)

        # One-click veto / override on AI auto-resolved conflict CF-1
        cf1_card = panel.locator("article", has_text="首版是否保留收藏功能")
        cf1_card.get_by_role("button", name="改判", exact=True).click()
        override_input = panel.get_by_label("改判意见：首版是否保留收藏功能")
        override_input.fill("首版保留收藏按钮与我的收藏列表页")
        panel.get_by_role("button", name="确认改判", exact=True).click()
        expect(cf1_card).to_contain_text("✓ 人工改判", timeout=10_000)

        # Bottom follow-up starts next full round -> switching back to Round 1 is strictly read-only
        followup_box = panel.get_by_label("发起新一轮四角色讨论追问")
        followup_box.fill("请增加按点赞数排序的热榜视图")
        panel.get_by_role("button", name="发起新一轮 4-Agent 重议").click()
        expect(panel.get_by_role("button", name="第 4 轮 · 人工追问")).to_be_visible(
            timeout=15_000
        )
        panel.get_by_role("button", name="第 1 轮 · 初始讨论").click()
        expect(panel).to_contain_text("历史轮次只读")
        expect(panel.get_by_role("button", name="修改拍板")).to_have_count(0)
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        supervisor.shutdown()

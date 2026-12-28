"""Playwright browser tests for Issue #537:
1. Legacy persisted Hermes handoff-retry escalation cards with stale Stage-1 blocking
   decision_forks render retry options immediately above the fold (with frozen spec preview
   collapsed by default below options) and submit without deadlocking Confirm Ruling.
2. ProjectContextRail renders inline **bold** and `code` cleanly using phrasing elements
   without raw `**` asterisks.
"""

from __future__ import annotations

import importlib
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from olympus.core.contracts import DelegationRecord, ProjectRecord
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    EscalationPacket,
    EscalationRuling,
    FourAgentAcceptanceItemPreview,
    FourAgentForkOptionPreview,
    FourAgentForkPreview,
    FourAgentSpecPreview,
    SymmetricOption,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.providers.types import MockLLMProvider
from olympus.session.provisioning import ProjectProvisioner
from olympus.session.zeus import ZeusConfig, ZeusEscalationResumeResult, ZeusService
from olympus.web.server import AriadneApp, create_fastapi_app

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


def _start_server(
    tmp_path: Path,
    *,
    zeus_service_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    repo = tmp_path / "workspace"
    repo.mkdir(parents=True, exist_ok=True)
    olympus_home = tmp_path / "olympus-home"
    store = RunStore(repo / ".olympus" / "state.db")
    app = AriadneApp(
        store=store,
        workspace_root=repo,
        olympus_home=olympus_home,
        zeus_service_factory=zeus_service_factory,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            create_fastapi_app(app),
            host="127.0.0.1",
            port=0,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn server did not start within 10s")
        time.sleep(0.01)
    assert server.servers
    port = server.servers[0].sockets[0].getsockname()[1]
    return {
        "app": app,
        "store": store,
        "repo": repo,
        "olympus_home": olympus_home,
        "url": f"http://127.0.0.1:{port}",
        "server": server,
        "thread": thread,
    }


def _stop_server(ctx: dict[str, Any]) -> None:
    ctx["server"].should_exit = True
    ctx["thread"].join(timeout=10.0)


@pytest.fixture
def browser():
    with playwright.sync_playwright() as runtime:
        chrome_path = os.environ.get("CHROME_PATH")
        if chrome_path:
            launched = runtime.chromium.launch(executable_path=chrome_path)
        else:
            try:
                launched = runtime.chromium.launch()
            except playwright.Error:
                if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1":
                    raise
                existing = sorted(
                    Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux*/chrome")
                )
                if not existing:
                    raise
                launched = runtime.chromium.launch(executable_path=str(existing[-1]))
        try:
            yield launched
        finally:
            launched.close()


def _legacy_retry_spec_preview() -> FourAgentSpecPreview:
    """Build a legacy persisted spec_preview carrying stale Stage-1 blocking forks."""
    return FourAgentSpecPreview(
        run_id="run-legacy-retry-01",
        round_index=1,
        spec_version=2,
        goal_spec_hash="sha256:legacyretry123456",
        goal_summary="BlackNote 暗黑笔记本：支持笔记列表、置顶与点赞互动。",
        executive_summary="四角色已收敛核心验收条款，等待 Hermes 执行。",
        acceptance_items=[
            FourAgentAcceptanceItemPreview(
                id=f"REQ-{idx}",
                title=f"验收条款 {idx}：验证核心笔记交互链路",
                criteria=[
                    f"WHEN 用户执行第 {idx} 项操作 THEN 页面实时更新且刷新后持久化",
                    "WHEN 服务异常 THEN 返回明确错误提示",
                ],
                actor="user",
            )
            for idx in range(1, 8)
        ],
        out_of_scope=["多租户计费"],
        observable_surfaces=["http://127.0.0.1:3000/"],
        resolved_conflict_count=2,
        resolved_conflict_summaries=["已统一 API 路径为 /api/notes"],
        decision_forks=[
            FourAgentForkPreview(
                decision_id="HD-3",
                topic="发帖作者身份策略",
                why_human_must_decide="历史遗留 Stage-1 阻断分歧（已冻结但旧记录未清理）",
                blocking=True,
                options=[
                    FourAgentForkOptionPreview(
                        option_id="opt_login",
                        label="必须登录",
                        summary="所有写操作均要求登录后执行",
                        is_recommended=True,
                    ),
                    FourAgentForkOptionPreview(
                        option_id="opt_anon",
                        label="允许匿名笔名",
                        summary="支持匿名笔名发帖",
                    ),
                ],
                chosen_option_id=None,
            )
        ],
        can_handoff_to_hermes=False,
        handoff_blocked_reason="stale stage-1 block",
        ariadne_deep_link="/runs/run-legacy-retry-01?tab=spec",
    )


def test_handoff_retry_card_unblocks_legacy_stale_forks_and_collapses_spec_preview(
    tmp_path: Path,
    browser: Any,
) -> None:
    """Issue #537 DEF-001/DEF-002: retry card shows actions above fold & submits cleanly."""
    captured_rulings: list[EscalationRuling] = []
    attempt_counter = {"count": 0}

    def _resume_bridge(
        _project: ProjectRecord,
        packet: EscalationPacket,
        ruling: EscalationRuling,
    ) -> ZeusEscalationResumeResult:
        attempt_counter["count"] += 1
        captured_rulings.append(ruling)
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="running",
            handoff_status="dispatched",
            summary="Hermes retry handoff dispatched.",
            dispatched_run_ids=[packet.run_id or "run-legacy-retry-01"],
        )

    def _zeus_factory(*, olympus_home: Path, **_kw: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(responses=[]),
            config=ZeusConfig(
                olympus_home=olympus_home,
                allowed_roots=(tmp_path / "workspace",),
                wait=True,
                record_only=True,
            ),
            escalation_resume_bridge=_resume_bridge,
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_zeus_factory)
    try:
        prov = ProjectProvisioner(
            olympus_home=ctx["olympus_home"], allowed_roots=(ctx["repo"],)
        )
        project = prov.register_project(
            root_path=ctx["repo"], name="BlackNote", slug="blacknote"
        ).project
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        thread = gstore.get_or_create_zeus_thread(title="BlackNote Handoff Retry")
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="推进 @blacknote 验货单交接",
            project_id=project.project_id,
            project_slug=project.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="验货单已冻结，但唤醒 Hermes 失败，请确认重试。",
            project_id=project.project_id,
            project_slug=project.slug,
        )
        delegation = gstore.create_delegation(
            DelegationRecord(
                delegation_id="del-retry-01",
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                objective="唤醒 Hermes 实现 BlackNote",
                status="awaiting_human",
                dispatched_run_ids=["run-legacy-retry-01"],
                summary="验货单已冻结，唤醒 Hermes 失败（可重试）",
            )
        )
        esc = gstore.create_escalation(
            EscalationPacket(
                escalation_id="esc-7dd353589eaa",
                delegation_id=delegation.delegation_id,
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                run_id="run-legacy-retry-01",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                gate="spec",
                artifact_hash="sha256:legacyretry123456",
                scope="user_inbox",
                status="awaiting_user",
                category="failed",
                risk_tier="medium",
                question_summary=(
                    "验货单已冻结（sha256:legacyretry1），但唤醒 Hermes 移交失败"
                    "（可重试）：provider_error: 503"
                ),
                raw_error="provider_error: 503 Service Unavailable",
                recommended_option_id="handoff_hermes",
                options=[
                    SymmetricOption(
                        option_id="handoff_hermes",
                        label="重试移交 Hermes 开始实现",
                        summary="复用已冻结的验货单，重新唤醒项目 Hermes 编排实现与独立验货",
                        failure_cost="若 Hermes 或模型提供方故障尚未恢复，本次重试可能再次失败",
                    ),
                    SymmetricOption(
                        option_id="hold_for_now",
                        label="暂缓移交，保留已冻结验货单",
                        summary="保持当前验货单冻结状态，待排查故障后再手动继续",
                        failure_cost="项目实现暂停，需后续重新触发交接",
                        is_do_nothing_baseline=True,
                    ),
                ],
                spec_preview=_legacy_retry_spec_preview(),
            )
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        # Fail the very first POST /resolve once with 503 so we can verify that BOTH:
        # (1) clicking `handoff_hermes` attempts submit without stale-fork blocking, AND
        # (2) clicking `Confirm Ruling (handoff_hermes)` (.esc-confirm-btn) succeeds cleanly!
        intercepted = {"failed_once": False}

        def _fail_first_resolve(route: Any) -> None:
            if not intercepted["failed_once"]:
                intercepted["failed_once"] = True
                route.fulfill(
                    status=503,
                    content_type="application/json",
                    body='{"detail": "transient upstream blip"}',
                )
                return
            route.continue_()

        page.route(f"**/api/escalations/{esc.escalation_id}/resolve", _fail_first_resolve)
        page.goto(f"{ctx['url']}/")

        card = page.locator(f'.esc-card[data-escalation-id="{esc.escalation_id}"]').first
        expect(card).to_be_visible(timeout=10_000)
        expect(card).to_have_attribute("data-handoff-retry", "true")

        # 1. Error headline + retry options + Confirm Ruling are immediately visible above the fold.
        headline = card.locator(".esc-question")
        expect(headline).to_contain_text("唤醒 Hermes 移交失败")
        handoff_opt = card.locator('.esc-option-card[data-option-id="handoff_hermes"]')
        hold_opt = card.locator('.esc-option-card[data-option-id="hold_for_now"]')
        confirm_btn = card.locator(".esc-confirm-btn")
        expect(handoff_opt).to_be_visible()
        expect(hold_opt).to_be_visible()
        expect(handoff_opt).to_have_attribute("data-disabled", "false")

        options_box = card.locator(".esc-options-grid").bounding_box()
        confirm_box = confirm_btn.bounding_box()
        assert options_box is not None and confirm_box is not None
        assert options_box["y"] + options_box["height"] < 900
        assert confirm_box["y"] + confirm_box["height"] < 900

        # 2. Frozen spec preview is collapsed by default BELOW the retry options.
        frozen_details = card.locator(".esc-frozen-spec-details")
        expect(frozen_details).to_be_visible()
        assert frozen_details.evaluate("(el) => el.open") is False
        details_box = frozen_details.bounding_box()
        assert details_box is not None
        assert details_box["y"] >= options_box["y"] + options_box["height"] - 1
        assert card.locator(".four-agent-spec-preview").is_visible() is False

        # Expanding the L1 disclosure shows the sanitized frozen spec with ZERO stale fork cards.
        frozen_details.locator("summary").click()
        assert frozen_details.evaluate("(el) => el.open") is True
        expect(frozen_details.locator(".four-agent-spec-preview")).to_be_visible()
        assert frozen_details.locator(".four-agent-fork-card").count() == 0
        assert frozen_details.locator(".four-agent-handoff-guard").count() == 0
        frozen_details.locator("summary").click()
        assert frozen_details.evaluate("(el) => el.open") is False

        # 3. Click handoff_hermes -> first attempt hits mocked 503 (NOT fork validation!),
        # leaving handoff_hermes selected and Confirm Ruling (handoff_hermes) enabled.
        handoff_opt.click()
        expect(card.locator(".esc-error")).to_contain_text(
            "transient upstream blip", timeout=10_000
        )
        assert "请先为" not in card.locator(".esc-error").inner_text()
        expect(confirm_btn).to_be_enabled()
        expect(confirm_btn).to_contain_text("handoff_hermes")

        # 4. Click Confirm Ruling (handoff_hermes) -> submits cleanly without deadlock!
        confirm_btn.click()
        expect(card).to_have_count(0, timeout=10_000)
        assert len(captured_rulings) == 1
        assert captured_rulings[0].selected_option_id == "handoff_hermes"
        assert captured_rulings[0].post_approve_action == "handoff_hermes"
        assert captured_rulings[0].fork_rulings == {}
        page.close()
    finally:
        _stop_server(ctx)


def test_project_context_rail_renders_inline_bold_and_code_without_raw_asterisks(
    tmp_path: Path,
    browser: Any,
) -> None:
    """Issue #537 P2: ProjectContextRail renders **bold** and `code` via phrasing tags."""
    ctx = _start_server(tmp_path)
    try:
        repos = tmp_path / "repos"
        proj_a_dir = repos / "alpha"
        proj_b_dir = repos / "beta"
        proj_a_dir.mkdir(parents=True)
        proj_b_dir.mkdir(parents=True)
        prov = ProjectProvisioner(olympus_home=ctx["olympus_home"], allowed_roots=(repos,))
        proj_a = prov.register_project(
            root_path=proj_a_dir, name="Alpha", slug="alpha"
        ).project
        proj_b = prov.register_project(
            root_path=proj_b_dir, name="Beta", slug="beta"
        ).project
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        thread = gstore.get_or_create_zeus_thread(title="Markdown Rail Test")

        # Older Beta Q&A containing **bold** and `code`, buried by Alpha turn, then re-referenced.
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="请检查 **验货单冻结** 与 `handoff_hermes` 重试链路",
            generation=0,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="已确认 **冻结规格** 不会携带旧分歧，可通过 `EscalationRulingCard` 直接重试。",
            generation=0,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="切到 Alpha 做一次无关巡检",
            generation=0,
            project_id=proj_a.project_id,
            project_slug=proj_a.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="Alpha 巡检完成。",
            generation=0,
            project_id=proj_a.project_id,
            project_slug=proj_a.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="回到 Beta 继续看 **重试结果**",
            generation=0,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="Beta 重试结果正常。",
            generation=0,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{ctx['url']}/")

        capsule = page.locator('[data-testid="project-rail-floating-capsule"]')
        expect(capsule).to_be_visible(timeout=10_000)
        expect(capsule).to_have_attribute("data-project-slug", "beta")
        page.locator('[data-testid="project-rail-floating-trigger"]').click()

        rail = page.locator("#zeus-project-context-rail")
        expect(rail).to_be_visible(timeout=10_000)
        expect(rail).to_have_attribute("data-project-slug", "beta")

        qa_cards = rail.locator("[data-rail-qa-anchor]")
        expect(qa_cards.first).to_be_visible()
        first_card = qa_cards.first
        rendered_text = first_card.inner_text()
        assert "**" not in rendered_text
        assert "`" not in rendered_text
        assert "验货单冻结" in rendered_text
        assert "冻结规格" in rendered_text
        assert "handoff_hermes" in rendered_text
        assert "EscalationRulingCard" in rendered_text

        strong_texts = first_card.locator("strong").all_inner_texts()
        code_texts = first_card.locator("code").all_inner_texts()
        assert "验货单冻结" in strong_texts
        assert "冻结规格" in strong_texts
        assert "handoff_hermes" in code_texts
        assert "EscalationRulingCard" in code_texts
        page.close()
    finally:
        _stop_server(ctx)

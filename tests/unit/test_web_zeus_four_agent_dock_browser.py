"""API + Playwright E2E tests for PR 3 (#483): Progressive White-Box Four-Agent UI in Zeus."""

from __future__ import annotations

import importlib
import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from olympus.core.contracts import (
    DelegationRecord,
    GoalSpec,
    ProjectRecord,
    RequirementItem,
    RunStatus,
)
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


def _seed_project_four_agent_run(project_state_dir: Path, run_id: str) -> None:
    project_state_dir.mkdir(parents=True, exist_ok=True)
    proj_store = RunStore(project_state_dir / "olympus.db")
    proj_store.create_run(
        run_id=run_id,
        title="Webhook Relay Alignment",
        workflow_name="spec_deliberate",
    )
    proj_store.save_spec(
        run_id,
        GoalSpec(
            goal="Build a multi-tenant webhook relay with replay support",
            requirements=[
                RequirementItem(
                    id="R1",
                    description="Ingest signed webhooks with idempotency",
                    acceptance_criteria=["Rejects invalid HMAC signatures"],
                )
            ],
        ),
    )
    proj_store.set_run_status(run_id, RunStatus.AWAITING_HUMAN)
    proj_store.append_event(
        run_id=run_id,
        stage="align_deliberation",
        event_type="deliberation.round_started",
        actor="captain",
        payload={"mode": "four_agent", "round_index": 0},
    )
    proj_store.append_event(
        run_id=run_id,
        stage="align_deliberation",
        event_type="deliberation.agent_completed",
        actor="captain",
        payload={"turn_id": "t-cap", "phase": "decompose", "role": "captain"},
    )
    proj_store.append_event(
        run_id=run_id,
        stage="align_deliberation",
        event_type="deliberation.agent_completed",
        actor="researcher",
        payload={"turn_id": "t-res", "phase": "investigate", "role": "researcher"},
    )
    proj_store.append_event(
        run_id=run_id,
        stage="align_deliberation",
        event_type="deliberation.agent_started",
        actor="logician",
        payload={"turn_id": "t-log", "phase": "debate", "role": "logician"},
    )


def _build_spec_preview(
    run_id: str,
    *,
    can_handoff_to_hermes: bool = True,
    handoff_blocked_reason: str = "",
) -> FourAgentSpecPreview:
    return FourAgentSpecPreview(
        run_id=run_id,
        round_index=0,
        spec_version=1,
        goal_spec_hash="sha256:relay-spec-v1",
        goal_summary="构建多租户 Webhook 中继服务并支持失败重放",
        executive_summary="先交付签名校验、幂等去重与死信队列回放 CLI",
        acceptance_items=[
            FourAgentAcceptanceItemPreview(
                id="R1",
                title="签名验真与幂等去重",
                actor="Webhook API",
                criteria=["HMAC-SHA256 签名错误返回 401", "24h 内相同 Event-ID 不重复投递"],
            ),
            FourAgentAcceptanceItemPreview(
                id="R2",
                title="指数退避与死信重放",
                actor="Worker",
                criteria=["5xx 触发指数退避最多 5 次", "提供 CLI 按事件 ID 重放死信"],
            ),
            FourAgentAcceptanceItemPreview(
                id="R3",
                title="租户隔离与限流",
                actor="Gateway",
                criteria=["单租户突发流量不阻塞其他租户"],
            ),
            FourAgentAcceptanceItemPreview(
                id="R4",
                title="投递状态查询端点",
                actor="Operator",
                criteria=["支持按 delivery_id 查询最近 10 次尝试记录"],
            ),
            FourAgentAcceptanceItemPreview(
                id="R5",
                title="结构化审计日志",
                actor="Observability",
                criteria=["脱敏记录请求头与耗时指标"],
            ),
        ],
        out_of_scope=["多区域主动双活", "可视化拖拽编排器"],
        observable_surfaces=["POST /webhooks/ingest", "olympus-relay replay <id>"],
        resolved_conflict_count=2,
        resolved_conflict_summaries=[
            "统一采用 SQLite WAL 队列作为首期存储，避免首期引入外部 Redis 依赖。",
            "死信重放入口收口为 CLI 命令而非独立管理后台页面。",
        ],
        decision_forks=[
            FourAgentForkPreview(
                decision_id="fork-auth",
                topic="多租户密钥轮换策略",
                why_human_must_decide="双密钥平滑过渡会增加配置面，但单密钥轮换存在短暂中断窗口。",
                blocking=True,
                options=[
                    FourAgentForkOptionPreview(
                        option_id="dual_key",
                        label="支持双密钥平滑轮换",
                        summary="同时校验主/备密钥，零停机轮换",
                        tradeoff="需多维护一个备用密钥字段",
                        is_recommended=True,
                    ),
                    FourAgentForkOptionPreview(
                        option_id="single_key",
                        label="仅支持单密钥立即切换",
                        summary="实现最简，直接覆盖旧密钥",
                        tradeoff="轮换瞬间在途回调可能验签失败",
                    ),
                ],
            )
        ],
        can_handoff_to_hermes=can_handoff_to_hermes,
        handoff_blocked_reason=handoff_blocked_reason,
        ariadne_deep_link=f"/runs/{run_id}?tab=spec&panel=four_agent",
    )


def _four_agent_options() -> list[SymmetricOption]:
    return [
        SymmetricOption(
            option_id="handoff_hermes",
            label="确认验货单并开始实现",
            summary="冻结当前验货单并立即交由项目 Hermes 编排实现与独立验货",
            failure_cost="若需求范围仍有偏差，实现后再返工成本较高",
        ),
        SymmetricOption(
            option_id="promote_design",
            label="确认并进入详细设计",
            summary="先进入架构/接口详细设计阶段评审，再启动编码",
            failure_cost="增加一轮设计等待时间",
        ),
        SymmetricOption(
            option_id="revise_only",
            label="按意见修订验货单",
            summary="暂不启动实现，带入你的修改意见继续对齐一轮",
            failure_cost="延迟进入实现阶段",
            is_do_nothing_baseline=True,
        ),
    ]


def test_four_agent_api_projects_spec_preview_progress_and_forwards_ruling(
    tmp_path: Path,
) -> None:
    captured_rulings: list[EscalationRuling] = []

    def _factory(*, olympus_home: Path, **_kw: Any) -> ZeusService:
        def _bridge(_proj: Any, _pkt: Any, ruling: EscalationRuling) -> ZeusEscalationResumeResult:
            captured_rulings.append(ruling)
            return ZeusEscalationResumeResult(
                outcome="applied",
                status="running",
                summary="Frozen spec handed off to Hermes.",
            )

        return ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            escalation_resume_bridge=_bridge,
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        olympus_home: Path = ctx["olympus_home"]
        gstore = GlobalStore(olympus_home / "global.db")
        project_state = ctx["repo"] / ".olympus-relay"
        project = gstore.create_project(
            ProjectRecord(
                slug="relay-app",
                name="Relay App",
                root_path=str(ctx["repo"]),
                state_dir=str(project_state),
                context_path=str(olympus_home / "context" / "projects" / "relay-app.md"),
            )
        )
        empty_repo = tmp_path / "empty-repo"
        empty_repo.mkdir(parents=True, exist_ok=True)
        missing_db_project = gstore.create_project(
            ProjectRecord(
                slug="empty-app",
                name="Empty App",
                root_path=str(empty_repo),
                state_dir=str(tmp_path / "does-not-exist-state"),
                context_path=str(olympus_home / "context" / "projects" / "empty-app.md"),
            )
        )
        thread = gstore.get_or_create_zeus_thread(
            thread_id="zeus-thread-four-agent",
            title="Relay Spec Alignment",
            pinned=True,
        )
        run_id = "run_four_agent_api_1"
        _seed_project_four_agent_run(project_state, run_id)

        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Align webhook relay acceptance spec",
                status="awaiting_human",
                dispatched_run_ids=[run_id],
            )
        )
        gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=missing_db_project.project_id,
                kind="project_hermes",
                objective="Delegation with missing project DB",
                status="running",
                dispatched_run_ids=["run_missing_db"],
            )
        )
        esc = gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                run_id=run_id,
                gate="spec",
                artifact_hash="sha256:relay-spec-v1",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="四角色已完成首轮需求对齐，请确认验货单与关键分歧。",
                recommended_option_id="handoff_hermes",
                options=_four_agent_options(),
                spec_preview=_build_spec_preview(run_id),
            )
        )

        with httpx.Client(base_url=ctx["url"], timeout=10.0) as client:
            detail_res = client.get(f"/api/zeus/threads/{thread.thread_id}")
            assert detail_res.status_code == 200
            detail = detail_res.json()

            dels_by_id = {d["delegation_id"]: d for d in detail["delegations"]}
            progress = dels_by_id[delegation.delegation_id]["four_agent_progress"]
            assert progress is not None
            assert progress["run_id"] == run_id
            assert progress["active_phase"] == "debate"
            assert set(progress["roles_completed"]) == {"captain", "researcher"}
            assert progress["roles_running"] == ["logician"]
            assert progress["ariadne_deep_link"] == f"/runs/{run_id}?tab=spec&panel=four_agent"

            # Missing project DB stays strictly read-only and never fails the thread snapshot
            other_dels = [
                d for d in detail["delegations"] if d["delegation_id"] != delegation.delegation_id
            ]
            assert len(other_dels) == 1
            assert other_dels[0]["four_agent_progress"] is None

            esc_views = {e["escalation_id"]: e for e in detail["escalations"]}
            preview = esc_views[esc.escalation_id]["spec_preview"]
            assert preview is not None
            assert preview["run_id"] == run_id
            assert preview["resolved_conflict_count"] == 2
            assert len(preview["acceptance_items"]) == 5
            assert len(preview["decision_forks"]) == 1

            resolve_res = client.post(
                f"/api/escalations/{esc.escalation_id}/resolve",
                json={
                    "ruling_request_id": "rreq-four-agent-api-1",
                    "selected_option_id": "handoff_hermes",
                    "ruling_message": "确认双密钥平滑轮换并移交实现",
                    "approve_gate": True,
                    "fork_rulings": {"fork-auth": "dual_key"},
                    "post_approve_action": "handoff_hermes",
                },
            )
            assert resolve_res.status_code == 200
            resolved_body = resolve_res.json()
            assert resolved_body["ok"] is True
            assert resolved_body["downstream_applied"] is True
            assert resolved_body["escalation"]["status"] == "applied"

        assert len(captured_rulings) == 1
        assert captured_rulings[0].fork_rulings == {"fork-auth": "dual_key"}
        assert captured_rulings[0].post_approve_action == "handoff_hermes"
        assert captured_rulings[0].approve_gate is True
    finally:
        _stop_server(ctx)


def test_browser_four_agent_dock_ruling_and_progress_capsule(
    tmp_path: Path, browser
) -> None:
    captured_rulings: list[EscalationRuling] = []

    def _factory(*, olympus_home: Path, **_kw: Any) -> ZeusService:
        def _bridge(_proj: Any, _pkt: Any, ruling: EscalationRuling) -> ZeusEscalationResumeResult:
            captured_rulings.append(ruling)
            return ZeusEscalationResumeResult(
                outcome="applied",
                status="running",
                summary="Spec approved and handed off to Hermes.",
            )

        return ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            escalation_resume_bridge=_bridge,
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        olympus_home: Path = ctx["olympus_home"]
        gstore = GlobalStore(olympus_home / "global.db")
        project_state = ctx["repo"] / ".olympus-relay"
        project = gstore.create_project(
            ProjectRecord(
                slug="relay-app",
                name="Relay App",
                root_path=str(ctx["repo"]),
                state_dir=str(project_state),
                context_path=str(olympus_home / "context" / "projects" / "relay-app.md"),
            )
        )
        thread = gstore.get_or_create_zeus_thread(
            thread_id="zeus-thread-4a-ui",
            title="Relay Four-Agent UI",
            pinned=True,
        )
        run_id = "run_four_agent_ui_1"
        _seed_project_four_agent_run(project_state, run_id)
        # Seed Ariadne primary store too so navigating to the debate deep link renders cleanly
        ctx["store"].create_run(
            run_id=run_id,
            title="Webhook Relay Alignment",
            workflow_name="spec_deliberate",
        )

        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Align webhook relay acceptance spec",
                status="awaiting_human",
                dispatched_run_ids=[run_id],
            )
        )
        esc = gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                run_id=run_id,
                gate="spec",
                artifact_hash="sha256:relay-spec-v1",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="四角色已完成首轮需求对齐，请确认验货单与关键分歧。",
                recommended_option_id="handoff_hermes",
                options=_four_agent_options(),
                spec_preview=_build_spec_preview(run_id),
            )
        )

        page = browser.new_page(viewport={"width": 1366, "height": 900})
        recorded_payloads: list[dict[str, Any]] = []

        def _capture_resolve(route: Any) -> None:
            raw = route.request.post_data or "{}"
            recorded_payloads.append(json.loads(raw))
            route.continue_()

        page.route(f"**/api/escalations/{esc.escalation_id}/resolve", _capture_resolve)

        try:
            page.goto(
                f"{ctx['url']}/threads/{thread.thread_id}?nosse=1&lang=zh",
                wait_until="networkidle",
            )

            # 1. Verify delegation capsule de-robotized subtitle, 4-role pills & consolidated link
            capsule = page.locator(
                f'.zeus-delegation-capsule[data-delegation-id="{delegation.delegation_id}"]'
            )
            capsule.wait_for(state="visible", timeout=10000)
            subtitle = capsule.locator(".zeus-delegation-subtitle")
            assert "需求对齐 · 第 1 轮 · 同伴互审辩论" in (subtitle.text_content() or "")
            assert "queued" not in (capsule.text_content() or "")

            progress_row = capsule.locator('[data-four-agent-progress="true"]')
            progress_row.wait_for(state="visible", timeout=10000)
            assert progress_row.locator(".zeus-role-pill").count() == 4
            assert (
                progress_row.locator('[data-four-agent-role="captain"]').get_attribute(
                    "data-role-status"
                )
                == "completed"
            )
            assert (
                progress_row.locator('[data-four-agent-role="researcher"]').get_attribute(
                    "data-role-status"
                )
                == "completed"
            )
            assert (
                progress_row.locator('[data-four-agent-role="logician"]').get_attribute(
                    "data-role-status"
                )
                == "running"
            )
            assert (
                progress_row.locator('[data-four-agent-role="contrarian"]').get_attribute(
                    "data-role-status"
                )
                == "pending"
            )
            assert capsule.locator(".zeus-four-agent-debate-link").is_visible()
            assert capsule.locator("button").count() == 2

            # 2. Verify ComposerEscalationDock renders FourAgentSpecPreviewCard
            dock = page.locator("#zeus-escalation-dock")
            dock.wait_for(state="visible", timeout=10000)
            preview_card = dock.locator(".four-agent-spec-preview")
            preview_card.wait_for(state="visible", timeout=10000)
            assert "第 1 轮四角色验货单" in (preview_card.text_content() or "")
            assert "已内部消解 2 项争议" in (preview_card.text_content() or "")
            assert preview_card.locator(".four-agent-open-debate").is_visible()

            # Expand resolved conflicts summary toggle
            preview_card.locator(".four-agent-conflicts-toggle").click()
            conflicts_list = preview_card.locator(".four-agent-conflicts-list")
            conflicts_list.wait_for(state="visible", timeout=5000)
            assert "SQLite WAL" in (conflicts_list.text_content() or "")

            # Default shows first 4 acceptance items, toggle expands to all 5
            assert preview_card.locator(".four-agent-acceptance-item").count() == 4
            preview_card.locator(".four-agent-items-toggle").click()
            assert preview_card.locator(".four-agent-acceptance-item").count() == 5

            # 3. Click HumanDecisionFork option + 1-click "确认验货单并开始实现" (handoff_hermes)
            fork_btn = preview_card.locator(
                '.four-agent-fork-option[data-decision-id="fork-auth"][data-fork-option-id="dual_key"]'
            )
            fork_btn.click()
            assert fork_btn.get_attribute("aria-checked") == "true"

            handoff_btn = dock.locator('.esc-option-card[data-option-id="handoff_hermes"]')
            assert handoff_btn.is_enabled()
            handoff_btn.click()

            # Dock settles cleanly after 1-click sign-off
            dock.wait_for(state="detached", timeout=10000)

            assert len(recorded_payloads) == 1
            sent = recorded_payloads[0]
            assert sent["selected_option_id"] == "handoff_hermes"
            assert sent["post_approve_action"] == "handoff_hermes"
            assert sent["approve_gate"] is True
            assert sent["ruling_message"] == ""
            assert sent["fork_rulings"] == {"fork-auth": "dual_key"}

            assert len(captured_rulings) == 1
            assert captured_rulings[0].ruling_message == ""
            assert captured_rulings[0].fork_rulings == {"fork-auth": "dual_key"}
            assert captured_rulings[0].post_approve_action == "handoff_hermes"

            # 4. Clicking delegation capsule Ariadne link opens /runs/<run_id>/design
            capsule.locator(".zeus-four-agent-debate-link").click()
            page.wait_for_url(f"**/runs/{run_id}/design*#design", timeout=10000)
        finally:
            page.close()
    finally:
        _stop_server(ctx)


def test_browser_four_agent_handoff_blocked_disables_mutating_actions(
    tmp_path: Path, browser
) -> None:
    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        gstore = GlobalStore(olympus_home / "global.db")
        thread = gstore.get_or_create_zeus_thread(
            thread_id="zeus-thread-4a-blocked",
            title="Blocked Handoff Check",
            pinned=True,
        )
        run_id = "run_four_agent_blocked_1"
        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                kind="general_scratch",
                objective="Unbound spec alignment",
                status="awaiting_human",
                dispatched_run_ids=[run_id],
            )
        )
        gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                run_id=run_id,
                gate="spec",
                artifact_hash="sha256:blocked-spec-v1",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="验货单已生成，但当前尚未绑定项目工作区目录。",
                recommended_option_id="handoff_hermes",
                options=_four_agent_options(),
                spec_preview=_build_spec_preview(
                    run_id,
                    can_handoff_to_hermes=False,
                    handoff_blocked_reason="未绑定项目工作区目录，需先绑定才可启动实现",
                ),
            )
        )

        page = browser.new_page(viewport={"width": 1366, "height": 900})
        try:
            page.goto(
                f"{ctx['url']}/threads/{thread.thread_id}?nosse=1&lang=zh",
                wait_until="networkidle",
            )

            dock = page.locator("#zeus-escalation-dock")
            dock.wait_for(state="visible", timeout=10000)

            guard = dock.locator('[data-handoff-blocked="true"]')
            guard.wait_for(state="visible", timeout=5000)
            assert "未绑定项目工作区目录" in (guard.text_content() or "")

            handoff_btn = dock.locator('.esc-option-card[data-option-id="handoff_hermes"]')
            promote_btn = dock.locator('.esc-option-card[data-option-id="promote_design"]')
            revise_btn = dock.locator('.esc-option-card[data-option-id="revise_only"]')

            assert handoff_btn.is_disabled()
            assert promote_btn.is_disabled()
            assert revise_btn.is_enabled()

            # Picking revise_only without note or fork selection keeps confirm button disabled
            revise_btn.click()
            confirm_btn = dock.locator(".esc-confirm-btn")
            assert confirm_btn.is_disabled()

            # Selecting a fork option enables confirm for revise_only
            dock.locator(
                '.four-agent-fork-option[data-decision-id="fork-auth"][data-fork-option-id="single_key"]'
            ).click()
            assert confirm_btn.is_enabled()
        finally:
            page.close()
    finally:
        _stop_server(ctx)


def test_api_four_agent_progress_skips_completed_runs_and_probes_general_scratch(
    tmp_path: Path,
) -> None:
    olympus_home = tmp_path / "olympus-home"
    olympus_home.mkdir(parents=True, exist_ok=True)
    repo_root = tmp_path / "repo"
    repo_root.mkdir(parents=True, exist_ok=True)
    project_state = olympus_home / "projects" / "relay-app" / "state"

    gstore = GlobalStore(olympus_home / "global.db")
    project = gstore.create_project(
        ProjectRecord(
            slug="relay-app",
            name="Relay App",
            root_path=str(repo_root),
            state_dir=str(project_state),
            context_path=str(olympus_home / "context" / "projects" / "relay-app.md"),
        )
    )
    thread = gstore.get_or_create_zeus_thread(
        thread_id="zeus-thread-4a-filter",
        title="Progress Filter Check",
        pinned=True,
    )

    # 1. Completed Stage 1 spec_deliberate run followed by active non-four-agent impl run
    completed_spec_run = "run_spec_completed"
    impl_run = "run_impl_active"
    _seed_project_four_agent_run(project_state, completed_spec_run)
    pstore = RunStore(project_state / "olympus.db")
    pstore.set_run_status(completed_spec_run, RunStatus.COMPLETED, actor="test", stage="graph")
    pstore.create_run(
        run_id=impl_run,
        title="Hermes Implementation",
        workflow_name="pstack_craft",
    )
    pstore.set_run_status(impl_run, RunStatus.RUNNING, actor="test", stage="graph")

    handoff_del = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Implement after completed spec alignment",
            status="running",
            dispatched_run_ids=[completed_spec_run, impl_run],
        )
    )

    # 2. Active general_scratch four-agent delegation (no project_id)
    scratch_run_id = "run_scratch_4a"
    scratch_del = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=None,
            kind="general_scratch",
            objective="Scratch four-agent alignment",
            status="running",
            dispatched_run_ids=[scratch_run_id],
        )
    )
    scratch_state = olympus_home / "scratch" / scratch_del.delegation_id / "state"
    _seed_project_four_agent_run(scratch_state, scratch_run_id)

    ariadne = AriadneApp(
        store=RunStore(tmp_path / "ariadne.db"),
        workspace_root=repo_root,
        olympus_home=olympus_home,
    )
    client = TestClient(create_fastapi_app(ariadne))
    resp = client.get(f"/api/zeus/threads/{thread.thread_id}")
    assert resp.status_code == 200
    delegations = {d["delegation_id"]: d for d in resp.json()["delegations"]}

    assert delegations[handoff_del.delegation_id]["four_agent_progress"] is None
    scratch_prog = delegations[scratch_del.delegation_id]["four_agent_progress"]
    assert scratch_prog is not None
    assert scratch_prog["run_id"] == scratch_run_id
    assert scratch_prog["active_phase"] == "debate"


def test_browser_four_agent_round2_prechosen_fork_delta_and_approve_note_guard(
    tmp_path: Path, browser
) -> None:
    captured_rulings: list[EscalationRuling] = []

    def _factory(*, olympus_home: Path, **_kw: Any) -> ZeusService:
        def _stub_bridge(
            _project: ProjectRecord,
            packet: EscalationPacket,
            ruling: EscalationRuling,
        ) -> ZeusEscalationResumeResult:
            captured_rulings.append(ruling)
            return ZeusEscalationResumeResult(
                outcome="applied",
                status="completed",
                summary="Clean Round 2 sign-off without redundant Captain repair",
                dispatched_run_ids=[packet.run_id] if packet.run_id else [],
            )

        return ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            escalation_resume_bridge=_stub_bridge,
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        olympus_home: Path = ctx["olympus_home"]
        project_state = olympus_home / "projects" / "relay-app" / "state"
        gstore = GlobalStore(olympus_home / "global.db")
        project = gstore.create_project(
            ProjectRecord(
                slug="relay-app",
                name="Relay App",
                root_path=str(ctx["repo"]),
                state_dir=str(project_state),
                context_path=str(olympus_home / "context" / "projects" / "relay-app.md"),
            )
        )
        thread = gstore.get_or_create_zeus_thread(
            thread_id="zeus-thread-4a-round2",
            title="Round 2 Delta Check",
            pinned=True,
        )
        run_id = "run_four_agent_round2"
        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Round 2 sign-off",
                status="awaiting_human",
                dispatched_run_ids=[run_id],
            )
        )
        preview = _build_spec_preview(run_id)
        preview.round_index = 1
        preview.decision_forks[0].chosen_option_id = "dual_key"

        esc = gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                run_id=run_id,
                gate="spec",
                artifact_hash="sha256:relay-spec-v2",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="第 2 轮验货单已更新，请直接签收或继续修改。",
                recommended_option_id="handoff_hermes",
                options=_four_agent_options(),
                spec_preview=preview,
            )
        )

        page = browser.new_page(viewport={"width": 1366, "height": 900})
        recorded_payloads: list[dict[str, Any]] = []

        def _capture_resolve(route: Any) -> None:
            raw = route.request.post_data or "{}"
            recorded_payloads.append(json.loads(raw))
            route.continue_()

        page.route(f"**/api/escalations/{esc.escalation_id}/resolve", _capture_resolve)

        try:
            page.goto(
                f"{ctx['url']}/threads/{thread.thread_id}?nosse=1&lang=zh",
                wait_until="networkidle",
            )
            dock = page.locator("#zeus-escalation-dock")
            dock.wait_for(state="visible", timeout=10000)

            # Pre-chosen fork is displayed as selected, but does not count as a new change
            prechosen_btn = dock.locator(
                '.four-agent-fork-option[data-decision-id="fork-auth"][data-fork-option-id="dual_key"]'
            )
            assert prechosen_btn.get_attribute("aria-checked") == "true"

            revise_btn = dock.locator('.esc-option-card[data-option-id="revise_only"]')
            revise_btn.click()
            confirm_btn = dock.locator(".esc-confirm-btn")
            assert confirm_btn.is_disabled()

            # Typing bare "approve" is treated as non-substantive for revise_only
            note_input = dock.locator('input[aria-label="补充说明（可选）"]')
            note_input.fill("approve")
            assert confirm_btn.is_disabled()
            note_input.fill("")

            # Clean 1-click sign-off sends empty ruling_message and empty fork_rulings delta
            dock.locator('.esc-option-card[data-option-id="handoff_hermes"]').click()
            dock.wait_for(state="detached", timeout=10000)

            assert len(recorded_payloads) == 1
            assert recorded_payloads[0]["ruling_message"] == ""
            assert recorded_payloads[0]["fork_rulings"] == {}
            assert recorded_payloads[0]["post_approve_action"] == "handoff_hermes"
            assert len(captured_rulings) == 1
            assert captured_rulings[0].ruling_message == ""
            assert captured_rulings[0].fork_rulings == {}
        finally:
            page.close()
    finally:
        _stop_server(ctx)


def test_api_web_auto_syncs_paused_four_agent_delegation_and_materializes_escalation(
    tmp_path: Path,
) -> None:
    """Issue #505: Web GET /api/zeus/threads/{id} auto-reconciles paused spec_deliberate runs."""
    olympus_home = tmp_path / "olympus-home"
    olympus_home.mkdir(parents=True, exist_ok=True)
    repo_root = tmp_path / "blacknote-v2"
    repo_root.mkdir(parents=True, exist_ok=True)
    project_state = olympus_home / "projects" / "blacknote-v2" / "state"
    project_state.mkdir(parents=True, exist_ok=True)

    gstore = GlobalStore(olympus_home / "global.db")
    project = gstore.create_project(
        ProjectRecord(
            slug="blacknote-v2",
            name="BlackNote v2",
            root_path=str(repo_root),
            state_dir=str(project_state),
            context_path=str(olympus_home / "context" / "projects" / "blacknote-v2.md"),
        )
    )
    thread = gstore.get_or_create_zeus_thread(
        thread_id="zeus-thread-auto-sync",
        title="BlackNote v2 Auto Sync",
        pinned=True,
    )

    run_id = "run_spec_deliberate_bg"
    pstore = RunStore(project_state / "olympus.db")
    pstore.create_run(
        run_id=run_id,
        title="BlackNote v2 Spec Deliberation",
        workflow_name="spec_deliberate",
        workspace_root=str(repo_root),
        workspace_mode="greenfield",
    )
    spec = GoalSpec(
        spec_id="spec-bn-v2",
        version=1,
        goal="Minimal monochrome CS/AI study notes web community",
        requirements=[
            RequirementItem(
                id="REQ-1",
                actor="reader",
                description="Publish and browse monochrome study notes",
                acceptance_criteria=["WHEN user submits a note THE SYSTEM SHALL display it"],
            )
        ],
        out_of_scope=["Paid subscriptions"],
        observable_surfaces=["GET /", "POST /api/notes"],
    )
    pstore.save_spec(run_id, spec)
    pstore.set_run_status(run_id, RunStatus.AWAITING_HUMAN, actor="graph", stage="gate_spec")
    pstore.append_event(
        run_id=run_id,
        event_type="session.paused",
        actor="runner",
        stage="gate_spec",
        payload={
            "pause_kind": "approval",
            "gate": "spec",
            "node": "gate_spec",
            "message": "GoalSpec ready for human approval",
        },
    )

    # Delegation still marked "running" with ZERO escalations in global.db
    delegation = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Align BlackNote v2 acceptance checklist",
            status="running",
            dispatched_run_ids=[run_id],
        )
    )
    assert gstore.list_escalations(delegation_id=delegation.delegation_id) == []

    ariadne = AriadneApp(
        store=RunStore(tmp_path / "ariadne.db"),
        workspace_root=repo_root,
        olympus_home=olympus_home,
    )
    client = TestClient(create_fastapi_app(ariadne))

    resp = client.get(f"/api/zeus/threads/{thread.thread_id}")
    assert resp.status_code == 200
    body = resp.json()
    dels = {d["delegation_id"]: d for d in body["delegations"]}
    assert dels[delegation.delegation_id]["status"] == "awaiting_human"

    escs = body["escalations"]
    assert len(escs) == 1
    esc = escs[0]
    assert esc["run_id"] == run_id
    assert esc["pause_kind"] == FOUR_AGENT_SPEC_RULING_PAUSE_KIND
    assert esc["scope"] == "user_inbox"
    assert esc["status"] == "awaiting_user"
    assert esc["spec_preview"] is not None
    assert esc["spec_preview"]["run_id"] == run_id
    assert esc["spec_preview"]["can_handoff_to_hermes"] is True


def test_sync_active_delegations_nonblocking_skips_resolving_and_supersedes_completed_ghosts(
    tmp_path: Path,
) -> None:
    """Issue #505 review + E2E hardening: non-blocking read sync, ghost prevention, and cleanup."""
    olympus_home = tmp_path / "olympus-home"
    olympus_home.mkdir(parents=True, exist_ok=True)
    repo_root = tmp_path / "blacknote-v2"
    repo_root.mkdir(parents=True, exist_ok=True)
    project_state = olympus_home / "projects" / "blacknote-v2" / "state"
    project_state.mkdir(parents=True, exist_ok=True)

    gstore = GlobalStore(olympus_home / "global.db")
    project = gstore.create_project(
        ProjectRecord(
            slug="blacknote-v2",
            name="BlackNote v2",
            root_path=str(repo_root),
            state_dir=str(project_state),
            context_path=str(olympus_home / "context" / "projects" / "blacknote-v2.md"),
        )
    )
    thread = gstore.get_or_create_zeus_thread(
        thread_id="zeus-thread-race-guard",
        title="Race Guard Check",
        pinned=True,
    )
    run_id = "run_spec_race_1"
    pstore = RunStore(project_state / "olympus.db")
    pstore.create_run(
        run_id=run_id,
        title="BlackNote v2 Race Check",
        workflow_name="spec_deliberate",
        workspace_root=str(repo_root),
        workspace_mode="greenfield",
    )
    spec = GoalSpec(
        spec_id="spec-race-1",
        version=1,
        goal="Monochrome study notes",
        requirements=[
            RequirementItem(
                id="REQ-1",
                actor="reader",
                description="Publish notes",
                acceptance_criteria=["WHEN user submits note THE SYSTEM SHALL show it"],
            )
        ],
    )
    pstore.save_spec(run_id, spec)
    pstore.set_run_status(run_id, RunStatus.AWAITING_HUMAN, actor="graph", stage="gate_spec")
    pstore.append_event(
        run_id=run_id,
        event_type="session.paused",
        actor="runner",
        stage="gate_spec",
        payload={"pause_kind": "approval", "gate": "spec", "node": "gate_spec"},
    )
    delegation = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Align BlackNote v2",
            status="running",
            dispatched_run_ids=[run_id],
        )
    )
    ariadne = AriadneApp(
        store=RunStore(tmp_path / "ariadne.db"),
        workspace_root=repo_root,
        olympus_home=olympus_home,
    )
    bridge = ariadne.zeus_bridge

    # 1. Non-blocking read sync skips a busy delegation immediately without blocking
    del_lock = bridge._delegation_sync_lock_for(delegation.delegation_id)
    assert del_lock.acquire(blocking=False)
    try:
        assert bridge.sync_active_delegations(thread_id=thread.thread_id, force=False) == 0
    finally:
        del_lock.release()

    # 2. In-flight resolve_escalation prevents background sync from materializing ghost card
    with bridge._lock:
        bridge._resolving_delegations.add(delegation.delegation_id)
    try:
        assert bridge.sync_active_delegations(thread_id=thread.thread_id, force=True) == 0
        assert gstore.list_escalations(delegation_id=delegation.delegation_id) == []
    finally:
        with bridge._lock:
            bridge._resolving_delegations.discard(delegation.delegation_id)

    # 3. Once allowed, sync materializes the card; second call with unchanged DB is short-circuited
    assert bridge.sync_active_delegations(thread_id=thread.thread_id, force=True) == 1
    assert len(gstore.list_escalations(delegation_id=delegation.delegation_id)) == 1
    assert bridge.sync_active_delegations(thread_id=thread.thread_id, force=True) == 0

    # 4. Completing the run supersedes any lingering non-retry four_agent_spec_ruling ghost card
    pstore.set_run_status(run_id, RunStatus.COMPLETED, actor="graph", stage="gate_spec")
    with bridge._lock:
        bridge._delegation_db_sig.pop(delegation.delegation_id, None)
    zeus = ZeusService(
        provider=MockLLMProvider(),
        config=ZeusConfig(olympus_home=olympus_home, record_only=True),
    )
    zeus.refresh_delegation(delegation.delegation_id, allow_llm_summary=False)
    all_escs = gstore.list_escalations(delegation_id=delegation.delegation_id)
    assert len(all_escs) == 1
    assert all_escs[0].status == "superseded"


def test_browser_zeus_progress_card_dock_zoom_state_sync_and_scroll_clearance(
    tmp_path: Path, browser
) -> None:
    """Issue #509: progress card 4-role pills, zoom modal state sync, deduped headline & scroll."""
    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        project_root = tmp_path / "blacknote-v2"
        project_root.mkdir(parents=True, exist_ok=True)
        project_state = olympus_home / "projects" / "blacknote-v2" / "state"
        project_state.mkdir(parents=True, exist_ok=True)

        gstore = GlobalStore(olympus_home / "global.db")
        project = gstore.create_project(
            ProjectRecord(
                slug="blacknote-v2",
                name="BlackNote v2",
                root_path=str(project_root),
                state_dir=str(project_state),
                context_path=str(olympus_home / "context" / "projects" / "blacknote-v2.md"),
            )
        )
        thread = gstore.get_or_create_zeus_thread(
            thread_id="zeus-thread-issue-509",
            title="BlackNote v2 Alignment",
            pinned=True,
        )

        # Seed enough messages so #zeus-timeline overflows when Composer Dock is expanded
        for idx in range(8):
            gstore.append_zeus_message(
                thread_id=thread.thread_id,
                role="user" if idx % 2 == 0 else "assistant",
                content=(
                    f"[MSG {idx + 1}] "
                    + "帮我推进 blacknote-v2 极简黑白技术笔记社区的需求对齐与首版验收清单梳理。"
                    * 3
                ),
            )

        run_id = "run-f37cac33001a"
        pstore = RunStore(project_state / "olympus.db")
        pstore.create_run(
            run_id=run_id,
            title="BlackNote v2 Spec Alignment",
            workflow_name="spec_deliberate",
            workspace_root=str(project_root),
            workspace_mode="greenfield",
        )
        pstore.set_run_status(run_id, RunStatus.RUNNING)
        pstore.append_event(
            run_id=run_id,
            stage="align_deliberation",
            event_type="deliberation.round_started",
            actor="captain",
            payload={"mode": "four_agent", "round_index": 0},
        )
        for role, phase in (
            ("captain", "decompose"),
            ("researcher", "investigate"),
            ("logician", "investigate"),
        ):
            pstore.append_event(
                run_id=run_id,
                stage="align_deliberation",
                event_type="deliberation.agent_completed",
                actor=role,
                payload={"turn_id": f"t-{role}", "phase": phase, "role": role},
            )
        pstore.append_event(
            run_id=run_id,
            stage="align_deliberation",
            event_type="deliberation.agent_started",
            actor="contrarian",
            payload={"turn_id": "t-contrarian", "phase": "synthesize", "role": "contrarian"},
        )

        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="对齐 blacknote-v2 极简黑白技术笔记社区需求",
                summary=f"spec_deliberate:{run_id} (queued)",
                status="running",
                dispatched_run_ids=[run_id],
            )
        )

        goal_summary = (
            "构建 blacknote-v2：面向 AI 工程师与 CS 方向大学生的极简黑白高对比技术笔记社区"
            "（类似极简版小红书的卡片流阅读体验），在首版完整交付黑白卡片流浏览与 Markdown "
            "详情深读、技术笔记发布与发前预览、技术标签筛选、关键词组合搜索以及跨刷新和"
            "跨服务重启持久保存的无登录点赞体验。"
        )
        spec_preview = FourAgentSpecPreview(
            run_id=run_id,
            round_index=0,
            spec_version=1,
            goal_spec_hash="sha256:blacknote-spec-v1",
            goal_summary=goal_summary,
            executive_summary=(
                "团队已敲定发布校验、筛选态发文自动回全量列表、访客点赞防重等基础规则，"
                "剩余 2 项影响产品体验的取舍待你拍板后即可锁定规格进入实现。"
            ),
            acceptance_items=[
                FourAgentAcceptanceItemPreview(
                    id=f"BN-{i + 1}",
                    title=f"验收条款 {i + 1}",
                    actor="Reader",
                    criteria=[f"满足第 {i + 1} 项黑白极简卡片流与持久化标准"],
                )
                for i in range(6)
            ],
            resolved_conflict_count=4,
            resolved_conflict_summaries=["统一使用 SQLite 持久化点赞与笔记数据"],
            decision_forks=[
                FourAgentForkPreview(
                    decision_id="fork-tags",
                    topic="标签自由度",
                    blocking=True,
                    options=[
                        FourAgentForkOptionPreview(
                            option_id="preset_only",
                            label="仅预设标签",
                            summary="收敛分类，减少噪声",
                        ),
                        FourAgentForkOptionPreview(
                            option_id="preset_plus_custom",
                            label="预设 + 自定义标签",
                            summary="兼顾发现效率与自由表达",
                        ),
                    ],
                ),
                FourAgentForkPreview(
                    decision_id="fork-sort",
                    topic="是否增加热门排序",
                    blocking=False,
                    options=[
                        FourAgentForkOptionPreview(
                            option_id="latest_only",
                            label="仅按最新排序",
                            summary="首版保持极简",
                        ),
                        FourAgentForkOptionPreview(
                            option_id="latest_and_hot",
                            label="支持最新与热门切换",
                            summary="突出高赞技术笔记",
                        ),
                    ],
                ),
            ],
            can_handoff_to_hermes=True,
        )
        gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                run_id=run_id,
                gate="spec",
                artifact_hash="sha256:blacknote-spec-v1",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary=(
                    "四体需求对齐已完成（待裁决分歧 2 项），"
                    f"请审阅验货单并选择下一步：{goal_summary}"
                ),
                recommended_option_id="handoff_hermes",
                options=_four_agent_options(),
                spec_preview=spec_preview,
            )
        )

        page = browser.new_page(viewport={"width": 1366, "height": 900})
        try:
            page.goto(
                f"{ctx['url']}/threads/{thread.thread_id}?nosse=1&lang=zh",
                wait_until="networkidle",
            )

            # 1. Progress card: no machine receipt, 4 compact role pills, 2 consolidated buttons
            capsule = page.locator(
                f'.zeus-delegation-capsule[data-delegation-id="{delegation.delegation_id}"]'
            )
            capsule.wait_for(state="visible", timeout=10000)
            capsule_text = capsule.text_content() or ""
            assert "spec_deliberate:" not in capsule_text
            assert "(queued)" not in capsule_text
            assert "需求对齐 · 第 1 轮 · 队长提炼分歧" in capsule_text
            assert capsule.locator(".zeus-role-pill").count() == 4
            for role, expected_state in (
                ("captain", "completed"),
                ("researcher", "completed"),
                ("logician", "completed"),
                ("contrarian", "running"),
            ):
                pill = capsule.locator(f'[data-four-agent-role="{role}"]')
                assert pill.get_attribute("data-role-status") == expected_state
            assert capsule.locator("button").count() == 2

            # 2. Composer Dock: deduplicated headline (no verbatim goal_summary repetition)
            dock = page.locator("#zeus-escalation-dock")
            dock.wait_for(state="visible", timeout=10000)
            headline_text = dock.locator(".esc-question").text_content() or ""
            assert "blacknote-v2 需求已对齐，待你拍板 2 项取舍" in headline_text
            assert "类似极简版小红书的卡片流阅读体验" not in headline_text
            assert (dock.text_content() or "").count("类似极简版小红书的卡片流阅读体验") == 1

            # 3. Scroll timeline up -> verify scroll-to-end button does NOT overlap Composer Dock
            page.evaluate(
                """() => {
                  const el = document.getElementById("zeus-timeline");
                  if (el) {
                    el.scrollTop = 0;
                    el.dispatchEvent(new Event("scroll"));
                  }
                }"""
            )
            scroll_btn = page.locator("#zeus-scroll-to-end")
            scroll_btn.wait_for(state="visible", timeout=5000)
            assert scroll_btn.get_attribute("data-dock-anchored") == "corner"
            scroll_box = scroll_btn.bounding_box()
            dock_box = dock.bounding_box()
            assert scroll_box is not None and dock_box is not None
            assert scroll_box["y"] + scroll_box["height"] <= dock_box["y"] - 8

            # 4. Select fork option + enter draft note in Dock, then open Zoom Reader modal
            dock.locator(
                '.four-agent-fork-option[data-decision-id="fork-tags"]'
                '[data-fork-option-id="preset_plus_custom"]'
            ).click()
            note_input_dock = dock.locator('input[aria-label="补充说明（可选）"]')
            note_input_dock.fill("首版优先保证深浅主题高对比")

            zoom_btn = dock.locator(".esc-dock-zoom")
            assert zoom_btn.get_attribute("aria-label") == "放大阅读"
            zoom_btn.click()

            modal = page.locator("#zeus-escalation-zoom-modal")
            modal.wait_for(state="visible", timeout=5000)
            assert modal.get_attribute("role") == "dialog"
            # Full acceptance checklist expanded by default in modal
            assert modal.locator(".four-agent-acceptance-item").count() == 6
            # State selected in Dock is preserved in Modal
            assert (
                modal.locator(
                    '.four-agent-fork-option[data-decision-id="fork-tags"]'
                    '[data-fork-option-id="preset_plus_custom"]'
                ).get_attribute("aria-checked")
                == "true"
            )
            assert (
                modal.locator('input[aria-label="补充说明（可选）"]').input_value()
                == "首版优先保证深浅主题高对比"
            )

            # Mutate selection & note inside Modal, then close via Escape
            modal.locator(
                '.four-agent-fork-option[data-decision-id="fork-sort"]'
                '[data-fork-option-id="latest_and_hot"]'
            ).click()
            modal.locator('input[aria-label="补充说明（可选）"]').fill(
                "首版优先保证深浅主题高对比 + 支持热门排序"
            )
            page.keyboard.press("Escape")
            modal.wait_for(state="detached", timeout=5000)

            # Verify Dock immediately reflects all changes made inside Modal
            assert (
                dock.locator(
                    '.four-agent-fork-option[data-decision-id="fork-tags"]'
                    '[data-fork-option-id="preset_plus_custom"]'
                ).get_attribute("aria-checked")
                == "true"
            )
            assert (
                dock.locator(
                    '.four-agent-fork-option[data-decision-id="fork-sort"]'
                    '[data-fork-option-id="latest_and_hot"]'
                ).get_attribute("aria-checked")
                == "true"
            )
            assert (
                dock.locator('input[aria-label="补充说明（可选）"]').input_value()
                == "首版优先保证深浅主题高对比 + 支持热门排序"
            )

            # Re-open Modal and close via backdrop click
            dock.locator(".esc-dock-zoom").click()
            modal.wait_for(state="visible", timeout=5000)
            page.locator("#zeus-escalation-zoom-backdrop").click(position={"x": 12, "y": 12})
            modal.wait_for(state="detached", timeout=5000)
            assert (
                dock.locator(
                    '.four-agent-fork-option[data-decision-id="fork-sort"]'
                    '[data-fork-option-id="latest_and_hot"]'
                ).get_attribute("aria-checked")
                == "true"
            )
        finally:
            page.close()
    finally:
        _stop_server(ctx)

def test_browser_four_agent_custom_fork_blocking_guard_live_strip_and_round2_zero_forks(
    tmp_path: Path,
    browser: Any,
) -> None:
    """Browser E2E for P0-1/P0-2/Custom Fork:
    1) Blocking fork guard highlights missing fork without silent duplicate card;
    2) Custom/Other fork input + revise_only shows live progress strip immediately & on timeline;
    3) Round 2 refreshed GoalSpec (v3, 0 stale forks) dismisses live strip & unlocks handoff.
    Optionally saves light/dark screenshots when OLYMPUS_CAPTURE_SCREENSHOT_DIR is set.
    """
    capture_dir_raw = os.environ.get("OLYMPUS_CAPTURE_SCREENSHOT_DIR", "").strip()
    capture_dir = Path(capture_dir_raw) if capture_dir_raw else None
    if capture_dir is not None:
        capture_dir.mkdir(parents=True, exist_ok=True)

    run_id = "run-blacknote-v2"
    release_revise = threading.Event()
    entered_revise = threading.Event()
    captured_rulings: list[EscalationRuling] = []
    bridge_ref: dict[str, Any] = {}

    preview_r0 = FourAgentSpecPreview(
        run_id=run_id,
        round_index=0,
        spec_version=2,
        goal_spec_hash="sha256:blacknote-v2",
        goal_summary="黑白极简学习笔记社区 blacknote-v2",
        executive_summary="初版四角色讨论完成，请就标签体系、排序策略与发布署名 3 项分歧拍板。",
        acceptance_items=[
            FourAgentAcceptanceItemPreview(
                id="REQ-1",
                title="极简笔记发布与阅读流",
                actor="reader",
                criteria=["支持图文与标签展示"],
            ),
            FourAgentAcceptanceItemPreview(
                id="REQ-2",
                title="匿名快速发布草稿",
                actor="guest",
                criteria=["无需登录即可发布短笔记"],
            ),
        ],
        out_of_scope=["复杂富文本协作"],
        observable_surfaces=["/", "/notes/new"],
        resolved_conflict_count=1,
        resolved_conflict_summaries=["配色：首版纯黑白高对比度极简主题"],
        decision_forks=[
            FourAgentForkPreview(
                decision_id="HD-1",
                topic="标签体系设计",
                why_human_must_decide="影响笔记检索方式",
                blocking=True,
                options=[
                    FourAgentForkOptionPreview(
                        option_id="opt_hybrid_tags",
                        label="预设频道 + 自由标签",
                        summary="兼顾结构与灵活",
                        is_recommended=True,
                    ),
                    FourAgentForkOptionPreview(
                        option_id="opt_free_tags",
                        label="纯自由标签",
                        summary="最简单",
                    ),
                ],
            ),
            FourAgentForkPreview(
                decision_id="HD-3",
                topic="无登录社区发布笔记时，是否允许选填简短作者笔名？",
                why_human_must_decide="决定匿名发布时的署名展示",
                blocking=True,
                options=[
                    FourAgentForkOptionPreview(
                        option_id="opt_pen_name",
                        label="允许选填简短笔名",
                        summary="匿名社区带署名",
                        is_recommended=True,
                    ),
                    FourAgentForkOptionPreview(
                        option_id="opt_pure_anon",
                        label="纯匿名不填笔名",
                        summary="零门槛发帖",
                    ),
                ],
            ),
        ],
        can_handoff_to_hermes=True,
        ariadne_deep_link=f"/runs/{run_id}?tab=spec&panel=four_agent",
    )

    preview_r1 = FourAgentSpecPreview(
        run_id=run_id,
        round_index=1,
        spec_version=3,
        goal_spec_hash="sha256:blacknote-v3",
        goal_summary="黑白极简学习笔记社区 blacknote-v2（必须注册登录后发布）",
        executive_summary=(
            "已将全部人工拍板与补充指示落实至 GoalSpec v3：取消匿名发布与手动笔名，"
            "新增轻量账号注册登录并强制必须登录后方可发布笔记。"
        ),
        acceptance_items=[
            FourAgentAcceptanceItemPreview(
                id="REQ-1",
                title="预设频道 + 自由标签笔记发布",
                actor="member",
                criteria=["已登录用户可发布带频道与标签的笔记"],
            ),
            FourAgentAcceptanceItemPreview(
                id="REQ-2",
                title="轻量账号注册、登录与会话持久化",
                actor="member",
                criteria=["未登录用户尝试发布笔记时拦截并引导登录"],
            ),
        ],
        out_of_scope=["匿名发帖与手动笔名"],
        observable_surfaces=["/", "/login", "/notes/new"],
        resolved_conflict_count=3,
        resolved_conflict_summaries=[
            "配色：首版纯黑白高对比度极简主题",
            "标签体系设计：预设频道 + 自由标签",
            "无登录社区发布笔记时，是否允许选填简短作者笔名？：必须登录后才能发布笔记，取消匿名笔名",
        ],
        decision_forks=[],
        can_handoff_to_hermes=True,
        ariadne_deep_link=f"/runs/{run_id}?tab=spec&panel=four_agent",
    )

    def _resume_bridge(
        _project: ProjectRecord,
        packet: EscalationPacket,
        ruling: EscalationRuling,
    ) -> ZeusEscalationResumeResult:
        del _project
        captured_rulings.append(ruling)
        if ruling.post_approve_action == "revise_only":
            entered_revise.set()
            release_revise.wait(timeout=15.0)
            return ZeusEscalationResumeResult(
                outcome="applied",
                status="awaiting_human",
                summary="已更新 GoalSpec v3，等待用户确认开工",
                dispatched_run_ids=[run_id],
                next_escalation={
                    "run_id": run_id,
                    "pause_kind": FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                    "gate": "spec",
                    "artifact_hash": preview_r1.goal_spec_hash,
                    "hermes_thread_id": packet.hermes_thread_id,
                    "category": "approval",
                    "risk_tier": "medium",
                    "question_summary": (
                        "已按你的意见更新验货单（v3，当前无未决分歧），确认即可开工："
                        "黑白极简学习笔记社区 blacknote-v2"
                    ),
                    "recommended_option_id": "handoff_hermes",
                    "options": [o.model_dump(mode="json") for o in _four_agent_options()],
                    "spec_preview": preview_r1.model_dump(mode="json"),
                    "hermes_evidence": [preview_r1.executive_summary],
                },
            )
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="running",
            summary="已冻结验货单 v3，Hermes 正在编排实现",
            dispatched_run_ids=[run_id],
            handoff_status="dispatched",
        )

    def _factory(**kwargs: Any) -> ZeusService:
        olympus_home = Path(kwargs["olympus_home"])
        cfg = ZeusConfig(olympus_home=olympus_home, record_only=True)
        svc = ZeusService(
            provider=MockLLMProvider(model_name="mock-model"),
            config=cfg,
            escalation_resume_bridge=_resume_bridge,
        )
        bridge_ref["svc"] = svc
        return svc

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        olympus_home: Path = ctx["olympus_home"]
        proj_root = tmp_path / "blacknote-repo"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = proj_root / ".olympus"
        _seed_project_four_agent_run(proj_state_dir, run_id)

        gstore = GlobalStore(olympus_home / "global.db")
        project = gstore.create_project(
            ProjectRecord(
                slug="blacknote-v2",
                name="BlackNote v2",
                root_path=str(proj_root),
                state_dir=str(proj_state_dir),
                context_path=str(olympus_home / "context" / "projects" / "blacknote-v2.md"),
                default_workspace_mode="greenfield",
            )
        )
        thread = gstore.get_or_create_zeus_thread(title="BlackNote v2 对齐与交付")
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="帮我做 blacknote-v2 黑白极简学习笔记社区",
        )
        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="对齐 blacknote-v2 需求并产出验货单",
                status="awaiting_human",
                target_hermes_thread_id="hermes-bn-1",
                dispatched_run_ids=[run_id],
                summary="等待用户拍板 2 项阻断分歧",
            )
        )
        gstore.create_escalation(
            EscalationPacket(
                delegation_id=delegation.delegation_id,
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                hermes_thread_id="hermes-bn-1",
                run_id=run_id,
                gate="spec",
                artifact_hash=preview_r0.goal_spec_hash,
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                category="approval",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                round_index=0,
                question_summary=(
                    "四体需求对齐已完成（待裁决分歧 2 项），"
                    "请审阅验货单并选择下一步：blacknote-v2"
                ),
                recommended_option_id="handoff_hermes",
                options=_four_agent_options(),
                spec_preview=preview_r0,
            )
        )

        page = browser.new_page(viewport={"width": 1360, "height": 900}, locale="zh-CN")
        page.goto(ctx["url"], wait_until="networkidle")
        dock = page.locator("#zeus-escalation-dock")
        dock.wait_for(state="visible", timeout=10000)

        # 1. Select only HD-1, leave HD-3 unselected, click handoff -> inline guard highlights HD-3
        hd1_sel = (
            '.four-agent-fork-option[data-decision-id="HD-1"]'
            '[data-fork-option-id="opt_hybrid_tags"]'
        )
        dock.locator(hd1_sel).click()
        dock.locator('.esc-option-card[data-option-id="handoff_hermes"]').click()
        hd3_card = dock.locator('.four-agent-fork-card[data-decision-id="HD-3"]')
        assert hd3_card.get_attribute("data-missing-highlight") == "true"
        guardrail = dock.locator('[data-testid="zeus-blocker-guardrail"][data-intercepted="true"]')
        guardrail.wait_for(state="visible", timeout=5000)
        err_text = guardrail.inner_text()
        assert "无登录社区发布笔记时" in err_text
        assert guardrail.locator('[data-testid="zeus-accept-risk-run-btn"]').is_visible()
        assert len(captured_rulings) == 0

        # 2. Choose "自定义答案（Other）" for HD-3 and enter custom ruling
        dock.locator('.four-agent-fork-custom-option[data-decision-id="HD-3"]').click()
        custom_input = dock.locator('.four-agent-fork-custom-input[data-decision-id="HD-3"]')
        custom_input.wait_for(state="visible", timeout=3000)
        custom_input.fill("必须登录后才能发布笔记，取消匿名笔名")

        # 3. Click revise_only + confirm -> live progress strip appears immediately
        dock.locator('.esc-option-card[data-option-id="revise_only"]').click()
        dock.locator(".esc-confirm-btn").click()
        assert entered_revise.wait(timeout=8.0)

        in_flight_strip = dock.locator(".esc-live-progress-strip")
        in_flight_strip.wait_for(state="visible", timeout=5000)
        assert "正在重新对齐需求" in in_flight_strip.inner_text()

        # Verify backend already flipped delegation status to running while revise is in-flight
        with httpx.Client(base_url=ctx["url"], timeout=5.0) as client:
            detail_resp = client.get(f"/api/zeus/threads/{thread.thread_id}")
            assert detail_resp.status_code == 200
            dels = detail_resp.json()["delegations"]
            assert dels[0]["status"] == "running"
            assert "第 2 轮需求对齐" in (dels[0]["summary"] or "")

        set_dark = (
            "document.documentElement.classList.add('dark');"
            "document.documentElement.dataset.theme = 'dark';"
        )
        set_light = (
            "document.documentElement.classList.remove('dark');"
            "document.documentElement.dataset.theme = 'light';"
        )
        if capture_dir is not None:
            page.screenshot(
                path=str(capture_dir / "p0_live_progress_light.png"), full_page=False
            )
            page.evaluate(set_dark)
            page.wait_for_timeout(150)
            page.screenshot(
                path=str(capture_dir / "p0_live_progress_dark.png"), full_page=False
            )
            page.evaluate(set_light)

        # 4. Release backend revise_only -> Round 2 card (v3, 0 stale forks) appears
        release_revise.set()
        zero_forks_banner = dock.locator(".four-agent-zero-forks-banner")
        zero_forks_banner.wait_for(state="visible", timeout=10000)
        assert "v3" in zero_forks_banner.inner_text()
        assert "当前无未决分歧" in zero_forks_banner.inner_text()
        assert dock.locator(".four-agent-fork-card").count() == 0
        round_badge_text = dock.locator(".four-agent-round-badge").inner_text()
        assert "第 2 轮" in round_badge_text or "Round 2" in round_badge_text
        assert (
            captured_rulings[0].fork_rulings["HD-3"]
            == "custom:必须登录后才能发布笔记，取消匿名笔名"
        )

        if capture_dir is not None:
            page.screenshot(
                path=str(capture_dir / "p0_round2_zero_forks_light.png"), full_page=False
            )
            page.evaluate(set_dark)
            page.wait_for_timeout(150)
            page.screenshot(
                path=str(capture_dir / "p0_round2_zero_forks_dark.png"), full_page=False
            )
            page.evaluate(set_light)

        # 5. 1-click handoff_hermes on v3 -> dock clears, timeline shows live progress strip
        dock.locator('.esc-option-card[data-option-id="handoff_hermes"]').click()
        dock.wait_for(state="hidden", timeout=10000)
        timeline_strip = page.locator(".esc-live-progress-strip").first
        timeline_strip.wait_for(state="visible", timeout=10000)
        assert "Hermes 正在编排实现" in timeline_strip.inner_text()
        if capture_dir is not None:
            page.screenshot(
                path=str(capture_dir / "p0_timeline_live_strip_light.png"), full_page=False
            )
            page.evaluate(set_dark)
            page.wait_for_timeout(150)
            page.screenshot(
                path=str(capture_dir / "p0_timeline_live_strip_dark.png"), full_page=False
            )
            page.evaluate(set_light)
        assert len(captured_rulings) == 2
        assert captured_rulings[1].post_approve_action == "handoff_hermes"
    finally:
        release_revise.set()
        _stop_server(ctx)

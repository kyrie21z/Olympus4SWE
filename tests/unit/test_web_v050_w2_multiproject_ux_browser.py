"""Playwright end-to-end visual & interaction tests for v0.5.0 Wave 2 Multi-Project UX.

Verifies on an isolated backend + Chromium browser (light & dark themes, 1440x900):
1. Single Zeus dialog running two projects concurrently (`blacknote-v2` in Align + `api-service`
   in Execute/Verify Stop-Loss):
   - Composer Escalation Dock renders grouped project filter pills (`全部 (2)`, `blacknote-v2 (1)`,
     `api-service (1)`) and distinct stage badges (`需求拍板`, `验货止损`).
   - Switching project filter pills updates the active ruling card cleanly without cross-project
     bleed; submitting a ruling sends `expected_project_id` and leaves the other project's card
     untouched, then hides the filter bar automatically once <= 1 project remains.
2. Left Live Execution Stage (`#zeus-live-stage`) renders top project switcher pills
   (`blacknote-v2 · 讨论中` | `api-service · 执行中`) when >= 2 projects have stageable runs:
   - Clicking switches instantaneously between `blacknote-v2`'s DeliberationTheater and
     `api-service`'s DynamicExecutionGraph without interrupting the central chat or composer draft.
3. Single-project mode stays quiet (zero redundant project filter bar or stage switcher row).
4. Zero console errors, zero page errors, zero HTTP >= 400 responses.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from olympus.core.contracts import (
    BudgetPolicy,
    DelegationRecord,
    ProjectRecord,
    RunMode,
    RunStatus,
    WorkerRecord,
    utc_now,
)
from olympus.core.global_contracts import (
    EscalationPacket,
    FourAgentAcceptanceItemPreview,
    FourAgentSpecPreview,
    SymmetricOption,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    VERIFICATION_EVENT_ROUND_COMPLETED,
    VERIFICATION_EVENT_ROUND_STARTED,
)
from olympus.web.server import AriadneApp, create_fastapi_app

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


def _screenshot_dir() -> Path | None:
    raw = os.environ.get("OLYMPUS_V050_W2_SCREENSHOT_DIR", "").strip()
    if not raw:
        return None
    path = Path(raw)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _attach_error_collectors(page: Any) -> tuple[list[str], list[str], list[str]]:
    console_errors: list[str] = []
    page_errors: list[str] = []
    bad_responses: list[str] = []

    def _on_console(msg: Any) -> None:
        if msg.type == "error":
            console_errors.append(msg.text)

    def _on_pageerror(err: Any) -> None:
        page_errors.append(str(err))

    def _on_response(resp: Any) -> None:
        if resp.status >= 400:
            bad_responses.append(f"{resp.status} {resp.url}")

    page.on("console", _on_console)
    page.on("pageerror", _on_pageerror)
    page.on("response", _on_response)
    return console_errors, page_errors, bad_responses


def _start_server(tmp_path: Path, zeus_service_factory: Any = None) -> dict[str, Any]:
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


def _seed_deliberation_run(store: RunStore, repo: Path) -> str:
    run_id = store.create_run(
        title="BlackNote v2 · 离线同步与搜索架构对齐",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id="align-v050-blacknote",
        workflow_name="product_blueprint",
        workspace_root=repo,
    )
    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="deliberation.round_started",
        actor="align:captain",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "mode": "four_agent",
            "trigger": "initial",
        },
    )
    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="deliberation.agent_completed",
        actor="align:captain",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "turn-0-cap",
            "phase": "decompose",
            "role": "captain",
            "status": "completed",
            "completed_at": "2026-12-28T08:00:02+00:00",
            "duration_ms": 840,
            "speech_summary": "已拆解 BlackNote v2 离线存储、全文检索与冲突合并三条调研主线。",
            "key_points": [
                "确认本地 SQLite FTS5 与 IndexedDB 同步模型",
                "划定离线编辑冲突保留副本策略",
            ],
        },
    )
    for role in ("researcher", "logician", "contrarian"):
        store.append_event(
            run_id=run_id,
            stage="align",
            event_type="deliberation.agent_started",
            actor=f"align:{role}",
            payload={
                "stage": "align_deliberation",
                "round_index": 0,
                "turn_id": f"turn-1-{role}",
                "phase": "investigate",
                "role": role,
                "started_at": "2026-12-28T08:00:02+00:00",
            },
        )
    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="deliberation.agent_completed",
        actor="align:researcher",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "turn-1-researcher",
            "phase": "investigate",
            "role": "researcher",
            "status": "completed",
            "completed_at": "2026-12-28T08:00:04+00:00",
            "duration_ms": 1200,
            "speech_summary": (
                "现有笔记索引在 5k 文档下毫秒级响应，直接复用 Markdown AST 切块最稳妥。"
            ),
            "key_points": ["保持零外部搜索引擎依赖", "增量重索引仅扫描变更文件"],
        },
    )
    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="deliberation.agent_completed",
        actor="align:contrarian",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "turn-1-contrarian",
            "phase": "investigate",
            "role": "contrarian",
            "status": "completed",
            "completed_at": "2026-12-28T08:00:06+00:00",
            "duration_ms": 1360,
            "speech_summary": "注意多端离线并发编辑同一文档时，静默覆盖会丢数据，需生成冲突副本。",
            "key_points": ["禁止静默 Last-Write-Wins", "保留显式冲突标记供人工合并"],
        },
    )
    return run_id


def _seed_orchestration_run(store: RunStore, repo: Path) -> str:
    now = utc_now()
    run_id = store.create_run(
        title="api-service · OAuth 回调与限流并发验货",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id="orch-v050-apiservice",
        workflow_name="hermes_orchestrator",
        workspace_root=repo,
    )
    store.set_run_status(run_id, RunStatus.RUNNING)
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-oauth-1",
            thread_id="hth-v050-api",
            run_id=run_id,
            delegation_id="del-v050-api",
            title="修复 OAuth 回调 state 校验与令牌刷新",
            worker_role="builder",
            status="completed",
            driver_name="pi",
            model="gemini-4-neon",
            steps_taken=6,
            input_tokens=4100,
            output_tokens=1300,
            changed_files=["src/api/oauth.py"],
            final_summary="已完成 OAuth 回调校验修复。",
            last_action="pytest -q · passed",
            created_at=now - timedelta(seconds=120),
            updated_at=now - timedelta(seconds=45),
            finished_at=now - timedelta(seconds=45),
            last_activity_at=now - timedelta(seconds=45),
        )
    )
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-verify-2",
            thread_id="hth-v050-api",
            run_id=run_id,
            delegation_id="del-v050-api",
            title="Argus 第 2 轮独立验货 · 并发回调压测",
            worker_role="verifier",
            status="running",
            driver_name="pi",
            model="gemini-4-carbon",
            steps_taken=4,
            input_tokens=3200,
            output_tokens=920,
            changed_files=[],
            final_summary="",
            last_action="running oauth replay stress check",
            created_at=now - timedelta(seconds=40),
            updated_at=now - timedelta(seconds=2),
            last_activity_at=now - timedelta(seconds=2),
        )
    )
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_ROUND_STARTED,
        actor="hermes",
        payload={
            "round": 2,
            "max_rounds": 2,
            "isolation_level": "os_bwrap",
            "verifier_driver": "pi",
            "verifier_model": "gemini-4-carbon",
        },
    )
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_ROUND_COMPLETED,
        actor="argus",
        payload={
            "round": 2,
            "max_rounds": 2,
            "verdict": "fail",
            "blocking_count": 1,
            "advisory_count": 0,
            "unverified_count": 0,
            "acceptance_passed": 4,
            "acceptance_total": 5,
            "duration_ms": 5100,
            "summary": "并发重放 OAuth state 时返回 500 而非 409，触发 2 轮止损。",
        },
    )
    return run_id


def test_v050_w2_multiproject_dock_and_live_stage_browser(
    tmp_path: Path, browser: Any
) -> None:
    resolved_payloads: list[tuple[str, dict[str, Any]]] = []
    olympus_home_ref: dict[str, Path] = {}

    class _FakeResolveZeus:
        def resolve_user_escalation(
            self,
            escalation_id: str,
            **kwargs: Any,
        ) -> dict[str, Any]:
            resolved_payloads.append((escalation_id, dict(kwargs)))
            gstore = GlobalStore(olympus_home_ref["path"] / "global.db")
            updated, _ = gstore.record_escalation_ruling(
                escalation_id,
                status="applied",
                scope="user_inbox",
                resolution_source="user",
                ruling_request_id=kwargs.get("ruling_request_id"),
            )
            return {
                "ok": True,
                "escalation": updated.model_dump(mode="json"),
                "idempotent_replay": False,
            }

    ctx = _start_server(tmp_path, zeus_service_factory=lambda **_kw: _FakeResolveZeus())
    olympus_home_ref["path"] = ctx["olympus_home"]
    out_dir = _screenshot_dir()
    try:
        store: RunStore = ctx["store"]
        repo: Path = ctx["repo"]
        olympus_home: Path = ctx["olympus_home"]

        repo_bn = repo / "blacknote-v2"
        repo_api = repo / "api-service"
        repo_bn.mkdir(parents=True, exist_ok=True)
        repo_api.mkdir(parents=True, exist_ok=True)

        delib_run_id = _seed_deliberation_run(store, repo_bn)
        orch_run_id = _seed_orchestration_run(store, repo_api)

        bn_state = olympus_home / "projects" / "blacknote-v2"
        api_state = olympus_home / "projects" / "api-service"
        bn_state.mkdir(parents=True, exist_ok=True)
        api_state.mkdir(parents=True, exist_ok=True)

        global_store = GlobalStore(olympus_home / "global.db")
        proj_bn = global_store.create_project(
            ProjectRecord(
                project_id="proj-bn",
                slug="blacknote-v2",
                name="BlackNote v2",
                root_path=str(repo_bn),
                state_dir=str(bn_state),
                context_path=str(bn_state / "context.md"),
            )
        )
        proj_api = global_store.create_project(
            ProjectRecord(
                project_id="proj-api",
                slug="api-service",
                name="API Service",
                root_path=str(repo_api),
                state_dir=str(api_state),
                context_path=str(api_state / "context.md"),
            )
        )

        thread = global_store.get_or_create_zeus_thread(
            thread_id="zeus-v050-w2-multi",
            title="双项目并发推进 · BlackNote v2 + API Service",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content=(
                "请同步推进 blacknote-v2 离线同步规格拍板，"
                "以及 api-service OAuth 回调修复与验货。"
            ),
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content=(
                "已为两个项目并行派发独立工作线：blacknote-v2 正在进行四方多体需求对齐"
                "并生成规格拍板卡；api-service 已跑完 2 轮独立验货并触发止损裁决。"
                "你可以在下方按项目筛选裁决，或在左侧舞台随时切换实时视图。"
            ),
        )

        del_bn = global_store.create_delegation(
            DelegationRecord(
                delegation_id="del-v050-bn",
                zeus_thread_id=thread.thread_id,
                project_id=proj_bn.project_id,
                kind="project_hermes",
                objective="BlackNote v2 离线同步与搜索架构四方对齐",
                status="awaiting_human",
                dispatched_run_ids=[delib_run_id],
                summary="四方多体讨论已产出规格草案，等待拍板",
            )
        )
        del_api = global_store.create_delegation(
            DelegationRecord(
                delegation_id="del-v050-api",
                zeus_thread_id=thread.thread_id,
                project_id=proj_api.project_id,
                kind="project_hermes",
                objective="API Service OAuth 回调并发修复与独立验货",
                status="awaiting_human",
                dispatched_run_ids=[orch_run_id],
                summary="独立验货已耗尽 2/2 轮，触发止损裁决",
            )
        )

        esc_bn = global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-v050-bn-align",
                delegation_id=del_bn.delegation_id,
                zeus_thread_id=thread.thread_id,
                project_id=proj_bn.project_id,
                run_id=delib_run_id,
                gate="spec",
                pause_kind="four_agent_spec_ruling",
                category="approval",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                round_index=1,
                question_summary=(
                    "BlackNote v2 离线同步与 FTS5 检索规格已收敛，请拍板是否进入执行。"
                ),
                recommended_option_id="approve_spec",
                spec_preview=FourAgentSpecPreview(
                    run_id=delib_run_id,
                    round_index=1,
                    spec_version=1,
                    goal_summary="为 BlackNote v2 增加离线编辑冲突副本与本地 FTS5 增量全文检索",
                    executive_summary="四方讨论达成一致：零外部索引服务，冲突保存独立副本防静默覆盖。",
                    acceptance_items=[
                        FourAgentAcceptanceItemPreview(
                            id="ac-1",
                            title="5,000 篇 Markdown 文档本地检索 P95 < 80ms",
                        ),
                        FourAgentAcceptanceItemPreview(
                            id="ac-2",
                            title="离线双端编辑同一笔记时自动生成带时间戳冲突副本，不丢内容",
                        ),
                    ],
                ),
                options=[
                    SymmetricOption(
                        option_id="approve_spec",
                        label="批准规格并启动执行",
                        summary="按当前收敛规格进入 Hermes 编排执行与独立验货。",
                        failure_cost="后续若更改存储格式需追加迁移任务。",
                    ),
                    SymmetricOption(
                        option_id="revise_spec",
                        label="打回补充细节",
                        summary="保留讨论上下文，要求继续细化同步冲突 UI 提示。",
                        failure_cost="延长对齐阶段耗时。",
                    ),
                ],
            )
        )

        esc_api = global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-v050-api-stoploss",
                delegation_id=del_api.delegation_id,
                zeus_thread_id=thread.thread_id,
                project_id=proj_api.project_id,
                run_id=orch_run_id,
                gate="verify",
                pause_kind="verification_stop_loss",
                category="blocked",
                risk_tier="high",
                scope="user_inbox",
                status="awaiting_user",
                round_index=2,
                question_summary=(
                    "Verification 2-round stop-loss reached (consumed 2/2, verdict=fail): "
                    "OAuth callback concurrent state replay returns HTTP 500 instead of 409"
                ),
                recommended_option_id="unlock_extra_round",
                hermes_evidence=[
                    "rounds: 2/2, verdict=fail",
                    (
                        "blocking: Concurrent OAuth state replay returns 500 | "
                        "POST /oauth/callback twice concurrently -> 500 Internal Server Error"
                    ),
                ],
                options=[
                    SymmetricOption(
                        option_id="unlock_extra_round",
                        label="解锁再修 1 轮",
                        summary="聚焦修复 OAuth state 唯一约束冲突并复跑 Argus 并发验货。",
                        failure_cost="消耗额外 1 轮 Token 与时间预算。",
                    ),
                    SymmetricOption(
                        option_id="takeover_or_pause",
                        label="暂停并保留现场人工接管",
                        summary="冻结当前 worktree 与验货证据包，交由人工接管。",
                        failure_cost="需要人工介入排查。",
                    ),
                ],
            )
        )

        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        console_errors, page_errors, bad_responses = _attach_error_collectors(page)
        captured_resolve_bodies: list[dict[str, Any]] = []

        def _on_request(req: Any) -> None:
            if "/api/escalations/" in req.url and req.url.endswith("/resolve"):
                with contextlib.suppress(Exception):
                    captured_resolve_bodies.append(json.loads(req.post_data or "{}"))

        page.on("request", _on_request)
        try:
            page.goto(f"{ctx['url']}/?lang=zh", wait_until="domcontentloaded")
            page.wait_for_selector("#zeus-escalation-dock", timeout=10000)
            page.wait_for_selector('[data-testid="dock-project-filter-bar"]', timeout=10000)
            page.wait_for_selector('[data-testid="live-stage-floating-capsule"]', timeout=10000)

            # Default collapsed: floating Live Stage stays closed on first load and shows
            # per-project macro-stage + liveness rows.
            assert page.locator('[data-testid="zeus-live-stage"]').count() == 0
            bn_row = page.locator('[data-testid="live-stage-liveness-row-blacknote-v2"]')
            api_row = page.locator('[data-testid="live-stage-liveness-row-api-service"]')
            assert bn_row.is_visible()
            assert api_row.is_visible()
            assert bn_row.get_attribute("data-liveness") == "awaiting"
            assert bn_row.get_attribute("data-heartbeat-label") == "待拍板"
            assert api_row.get_attribute("data-liveness") == "awaiting"
            assert api_row.get_attribute("data-heartbeat-label") == "待拍板"

            # 1. Verify multi-project Dock filter pills & stage badges (Light mode)
            filter_bar = page.locator('[data-testid="dock-project-filter-bar"]')
            assert filter_bar.get_attribute("data-project-count") == "2"
            assert "全部" in page.locator('[data-testid="dock-project-filter-all"]').inner_text()
            assert "(2)" in page.locator('[data-testid="dock-project-filter-all"]').inner_text()
            assert "blacknote-v2" in page.locator(
                '[data-testid="dock-project-filter-blacknote-v2"]'
            ).inner_text()
            assert "api-service" in page.locator(
                '[data-testid="dock-project-filter-api-service"]'
            ).inner_text()

            # Click blacknote-v2 pill -> Align spec ruling card
            page.click('[data-testid="dock-project-filter-blacknote-v2"]')
            dock = page.locator("#zeus-escalation-dock")
            assert dock.get_attribute("data-active-escalation-id") == esc_bn.escalation_id
            assert dock.get_attribute("data-active-project-id") == proj_bn.project_id
            assert (
                page.locator('[data-testid="dock-active-project-badge"]').inner_text().strip()
                == "blacknote-v2"
            )
            assert (
                page.locator('[data-testid="dock-active-stage-badge"]').get_attribute(
                    "data-stage-code"
                )
                == "align"
            )

            # Click api-service pill -> Stop-Loss card
            page.click('[data-testid="dock-project-filter-api-service"]')
            assert dock.get_attribute("data-active-escalation-id") == esc_api.escalation_id
            assert dock.get_attribute("data-active-project-id") == proj_api.project_id
            assert (
                page.locator('[data-testid="dock-active-project-badge"]').inner_text().strip()
                == "api-service"
            )
            assert (
                page.locator('[data-testid="dock-active-stage-badge"]').get_attribute(
                    "data-stage-code"
                )
                == "stop_loss"
            )

            # Capture 01 (Light) showing grouped multi-project dock with collapsed liveness strips
            if out_dir:
                page.screenshot(path=str(out_dir / "01-multiproject-dock-grouped-light.png"))

            # Toggle dark theme and capture 02 (Dark) with blacknote-v2 Align card active
            page.evaluate(
                """() => {
                  document.documentElement.classList.add('dark');
                  document.documentElement.setAttribute('data-theme', 'dark');
                }"""
            )
            page.click('[data-testid="dock-project-filter-blacknote-v2"]')
            page.wait_for_timeout(150)
            if out_dir:
                page.screenshot(path=str(out_dir / "02-multiproject-dock-grouped-dark.png"))

            # Restore light mode for 03 Floating Live Stage project switcher verification
            page.evaluate(
                """() => {
                  document.documentElement.classList.remove('dark');
                  document.documentElement.setAttribute('data-theme', 'light');
                }"""
            )
            page.wait_for_timeout(120)

            # Type a central composer draft to prove floating-stage expand/switch keeps chat intact
            composer = page.locator(
                "#zeus-composer textarea, textarea[data-testid='zeus-composer-input']"
            ).first
            if composer.count() > 0:
                composer.fill("保留中的中央对话草稿：两项并行继续")

            # Measure centered chat container before expanding -> must suffer 0px shift/squeeze
            chat_col = page.locator("#zeus-timeline > div").first
            before_box = chat_col.bounding_box()
            assert before_box is not None

            # Click blacknote-v2 liveness micro-row -> expands floating overlay on blacknote-v2
            bn_row.locator(".zeus-live-stage-capsule-main").click()
            page.wait_for_selector('[data-testid="zeus-live-stage"]', timeout=10000)
            page.wait_for_selector('[data-testid="deliberation-theater"]', timeout=10000)

            after_box = chat_col.bounding_box()
            assert after_box is not None
            assert abs(after_box["x"] - before_box["x"]) < 1.0, (
                f"Central chat shifted horizontally: {before_box} -> {after_box}"
            )
            assert abs(after_box["width"] - before_box["width"]) < 1.0, (
                f"Central chat width squeezed: {before_box} -> {after_box}"
            )

            # 2. Verify Floating Live Stage multi-project list (T3 rows + project header)
            switcher = page.locator('[data-testid="live-stage-project-switcher"]')
            assert switcher.get_attribute("data-project-count") == "2"

            stage = page.locator('[data-testid="zeus-live-stage"]')
            assert stage.get_attribute("data-presentation") == "floating"
            assert stage.get_attribute("data-active-project") == "blacknote-v2"
            assert stage.get_attribute("data-active-tab") == "theater"
            assert (
                page.locator('[data-testid="live-stage-header-title"]').text_content() or ""
            ).strip() == "blacknote-v2"
            bn_l2_target = page.locator(
                '[data-testid="live-stage-open-l2-header"]'
            ).get_attribute("data-target-run-id")
            assert bn_l2_target
            assert page.locator('[data-testid="live-stage-open-l2-header"]').count() == 1
            assert page.locator('[data-testid="live-stage-trigger-open-l2"]').count() == 0

            # Switch to api-service -> VerticalPulseRail + updated header & L2 target
            page.click('[data-testid="live-stage-project-api-service"]')
            page.wait_for_selector('[data-testid="live-stage-topology-view"]', timeout=10000)
            assert stage.get_attribute("data-active-project") == "api-service"
            assert stage.get_attribute("data-active-tab") == "topology"
            assert (
                page.locator('[data-testid="live-stage-header-title"]').text_content() or ""
            ).strip() == "api-service"
            api_l2_target = page.locator(
                '[data-testid="live-stage-open-l2-header"]'
            ).get_attribute("data-target-run-id")
            assert api_l2_target and api_l2_target != bn_l2_target
            overflow = page.evaluate(
                """() => {
                    const panel = document.querySelector('[data-testid="zeus-live-stage"]');
                    const list = document.querySelector(
                        '[data-testid="live-stage-project-switcher"]'
                    );
                    if (!panel || !list) return { ok: false };
                    const ok =
                        panel.scrollWidth <= panel.clientWidth &&
                        list.scrollWidth <= list.clientWidth;
                    return {
                        ok,
                        panelScroll: panel.scrollWidth,
                        panelClient: panel.clientWidth,
                        listScroll: list.scrollWidth,
                        listClient: list.clientWidth,
                    };
                }"""
            )
            assert overflow["ok"], f"Horizontal overflow in multi-project stage: {overflow}"

            # Collapse dock briefly so screenshot 03 showcases Floating Live Stage switcher cleanly
            collapse_btn = page.locator("#zeus-escalation-dock .esc-dock-collapse")
            if collapse_btn.count() > 0:
                collapse_btn.click()
                page.wait_for_timeout(150)

            if out_dir:
                page.screenshot(path=str(out_dir / "03-multiproject-left-stage-switch-light.png"))

            # Dismiss floating overlay with Escape -> composer draft intact
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid=\"zeus-live-stage\"]').length === 0",
                timeout=5000,
            )

            if composer.count() > 0:
                assert composer.input_value() == "保留中的中央对话草稿：两项并行继续"

            # 3. Expand dock, filter blacknote-v2, submit ruling, verify strict project_id binding
            #    and automatic single-project collapse (filter bar hides when 1 project remains)
            expand_btn = page.locator("#zeus-escalation-dock .esc-dock-expand")
            if expand_btn.count() > 0:
                expand_btn.click()
                page.wait_for_selector('[data-testid="dock-project-filter-bar"]', timeout=5000)

            page.click('[data-testid="dock-project-filter-blacknote-v2"]')
            assert dock.get_attribute("data-active-escalation-id") == esc_bn.escalation_id

            # Select the recommended option on the Align card, then confirm the ruling
            dock.get_by_text("批准规格并启动执行").click()
            dock.locator(".esc-confirm-btn").click()

            # Wait until only 1 escalation remains and the project filter bar hides automatically
            page.wait_for_function(
                """() => {
                  const dock = document.querySelector('#zeus-escalation-dock');
                  return dock && dock.getAttribute('data-pending-count') === '1';
                }""",
                timeout=10000,
            )
            assert page.locator('[data-testid="dock-project-filter-bar"]').count() == 0
            assert dock.get_attribute("data-active-escalation-id") == esc_api.escalation_id
            assert dock.get_attribute("data-active-project-id") == proj_api.project_id

            # Resolved blacknote-v2 must clear "awaiting" while api-service stays "awaiting"
            assert (
                page.locator('[data-testid="live-stage-liveness-row-blacknote-v2"]').get_attribute(
                    "data-liveness"
                )
                != "awaiting"
            )
            assert (
                page.locator('[data-testid="live-stage-liveness-row-api-service"]').get_attribute(
                    "data-liveness"
                )
                == "awaiting"
            )

            assert len(captured_resolve_bodies) == 1
            assert captured_resolve_bodies[0].get("expected_project_id") == proj_bn.project_id
            assert resolved_payloads and resolved_payloads[0][0] == esc_bn.escalation_id

            # Forensics: strictly 0 console/page/HTTP errors
            assert console_errors == [], f"Console errors: {console_errors}"
            assert page_errors == [], f"Page errors: {page_errors}"
            assert bad_responses == [], f"HTTP >= 400 responses: {bad_responses}"
        finally:
            context.close()
    finally:
        ctx["server"].should_exit = True
        ctx["thread"].join(timeout=5.0)

"""Playwright end-to-end visual & interaction tests for v0.4.2 Deliberation Theater.

Verifies on an isolated backend + Chromium browser (light & dark themes, 1440x900):
1. Left Live Execution Stage (`#zeus-live-stage`) rendering Orca-style DeliberationTheater:
   - Captain dispatch + non-interrupting FIFO queue (Agent A speaking in comic bubble
     while Agent B shows queued badge `已就绪 · 排队 #1`), paired with a clean central
     Zeus decision conversation area.
2. Round 2 cross-critique directed SVG edges (`from_agent -> to_agent`) + peer handoff line
   + critique bubble.
3. Seamless auto-switch to Execute Vertical Pulse Rail (`VerticalPulseRail` inside
   `.live-stage-topology-host`, never mounting the horizontal 4-lane `DynamicExecutionGraph`
   in the narrow <=400px overlay) with a single header `L2 详情` action, zero horizontal
   overflow, and tab pill switcher.
4. One-click collapse of left stage to spacious widescreen conversation mode and reopen.
5. Zero console errors, zero page errors, zero HTTP >= 400 responses.
"""

from __future__ import annotations

import importlib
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


def _start_server(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "workspace"
    repo.mkdir(parents=True, exist_ok=True)
    olympus_home = tmp_path / "olympus-home"
    store = RunStore(repo / ".olympus" / "state.db")
    app = AriadneApp(
        store=store,
        workspace_root=repo,
        olympus_home=olympus_home,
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


def _attach_error_collectors(page: Any) -> tuple[list[str], list[str]]:
    console_errors: list[str] = []
    bad_responses: list[str] = []

    def _on_console(msg: Any) -> None:
        if msg.type == "error":
            console_errors.append(msg.text)

    def _on_pageerror(err: Any) -> None:
        console_errors.append(f"pageerror: {err}")

    def _on_response(resp: Any) -> None:
        if resp.status >= 400:
            bad_responses.append(f"{resp.status} {resp.url}")

    page.on("console", _on_console)
    page.on("pageerror", _on_pageerror)
    page.on("response", _on_response)
    return console_errors, bad_responses


def _set_theme(page: Any, theme: str) -> None:
    page.evaluate(
        """(t) => {
            document.documentElement.dataset.theme = t;
            try { localStorage.setItem('olympus.theme', t); } catch {}
        }""",
        theme,
    )


def _screenshot_dir() -> Path | None:
    raw = os.environ.get("OLYMPUS_V042_SCREENSHOT_DIR", "").strip()
    if not raw:
        return None
    out = Path(raw)
    out.mkdir(parents=True, exist_ok=True)
    return out


def _seed_deliberation_run(store: RunStore, repo: Path) -> str:
    run_id = store.create_run(
        title="多体需求讨论 · 支付幂等架构",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id="align-v042-theater",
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
            "duration_ms": 920,
            "speech_summary": (
                "已围绕『结算幂等与低延迟』拆解三大调查维度，派发三位专家并行分析。"
            ),
            "key_points": [
                "确认现有订单表锁竞争热点",
                "推导幂等键过期与重试状态机",
                "排查高峰期降级与误拦截边界",
            ],
            "plan": {
                "problem_framing": "设计高并发结算接口的强幂等保护与失败可恢复机制",
                "key_tensions": [
                    "数据库唯一索引强一致 vs 热点行锁吞吐",
                    "快速失败提示 vs 客户端无感自动重试",
                ],
                "mandates": [
                    {
                        "role": "researcher",
                        "mission": "核查现有订单表结构与支付回调重试日志",
                        "focus_questions": ["当前重复扣款集中在哪个接口？"],
                    },
                    {
                        "role": "logician",
                        "mission": "给出幂等状态机与事务边界的形式化方案",
                        "focus_questions": ["超时未知态如何安全重入？"],
                    },
                    {
                        "role": "contrarian",
                        "mission": "审视锁粒度过大与误杀正常重试的风险",
                        "focus_questions": ["极端网络抖动下是否造成死锁？"],
                    },
                ],
            },
        },
    )
    # Specialists start in parallel; contrarian finishes 1st, researcher 2nd, logician thinking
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
        actor="align:contrarian",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "turn-1-contrarian",
            "phase": "investigate",
            "role": "contrarian",
            "status": "completed",
            "completed_at": "2026-12-28T08:00:05+00:00",
            "duration_ms": 1450,
            "speech_summary": (
                "警告：若直接对整张账单表加排他锁，晚高峰 P99 延迟会翻倍，必须拆分为请求级幂等键。"
            ),
            "key_points": [
                "避免大事务持有行锁跨外部支付网关调用",
                "超时未知态需支持幂等重查而非直接报错",
            ],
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
            "completed_at": "2026-12-28T08:00:07+00:00",
            "duration_ms": 2120,
            "speech_summary": (
                "实测日志证实 92% 重复扣款来自客户端弱网 3 秒自动重试，"
                "且现有回调表尚无唯一幂等约束。"
            ),
            "key_points": [
                "已定位 checkout_service.py 第 142 行无幂等校验",
                "历史订单表支持无锁新增唯一复合索引",
            ],
        },
    )
    # Round 2 cross-critique utterance queued after investigate
    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="deliberation.agent_completed",
        actor="align:contrarian",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "turn-2-contrarian",
            "phase": "debate",
            "role": "contrarian",
            "status": "completed",
            "completed_at": "2026-12-28T08:00:10+00:00",
            "duration_ms": 1280,
            "speech_summary": (
                "向逻辑推演提出高优先挑刺：单纯依赖内存缓存做幂等会在多副本重启时击穿，"
                "必须以 SQLite/DB 唯一键为真相源。"
            ),
            "key_points": [
                "DB 唯一索引作为最终防线，内存仅作短时加速",
                "冲突响应必须原样回放首次成功回执",
            ],
            "critiques": [
                {
                    "from_agent": "contrarian",
                    "to_agent": "logician",
                    "topic": "多副本幂等键真相源",
                    "summary": (
                        "若仅把幂等键放进进程内存，滚动重启期间并发重试会穿透扣款；"
                        "建议改由数据库唯一索引兜底。"
                    ),
                    "severity": "high",
                    "stance": "challenge",
                },
                {
                    "from_agent": "contrarian",
                    "to_agent": "researcher",
                    "topic": "补充历史脏数据迁移评估",
                    "summary": "新增唯一索引前需先扫描并清理历史重复流水，避免迁移失败。",
                    "severity": "medium",
                    "stance": "verify",
                },
            ],
        },
    )
    return run_id


def _seed_orchestration_run(store: RunStore, repo: Path) -> str:
    now = utc_now()
    run_id = store.create_run(
        title="执行结算幂等改造与独立验货",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id="orch-v042-exec",
        workflow_name="hermes_orchestrator",
        workspace_root=repo,
    )
    store.set_run_status(run_id, RunStatus.RUNNING)
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-db-1",
            thread_id="hth-v042-1",
            run_id=run_id,
            delegation_id="del-v042-exec",
            title="新增幂等键唯一索引与事务守卫",
            worker_role="builder",
            status="completed",
            driver_name="pi",
            model="gemini-4-neon",
            steps_taken=7,
            input_tokens=4800,
            output_tokens=1600,
            changed_files=["src/checkout/idempotency.py"],
            final_summary="完成幂等表结构迁移与单测覆盖。",
            last_action="pytest -q · passed",
            created_at=now - timedelta(seconds=90),
            updated_at=now - timedelta(seconds=35),
            finished_at=now - timedelta(seconds=35),
            last_activity_at=now - timedelta(seconds=35),
        )
    )
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-api-2",
            thread_id="hth-v042-1",
            run_id=run_id,
            delegation_id="del-v042-exec",
            title="接入并发重放测试与独立验货",
            worker_role="verifier",
            status="running",
            driver_name="pi",
            model="gemini-4-carbon",
            steps_taken=3,
            input_tokens=2900,
            output_tokens=840,
            changed_files=[],
            final_summary="",
            last_action="running concurrency holdout check",
            created_at=now - timedelta(seconds=30),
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
            "round": 1,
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
            "round": 1,
            "max_rounds": 2,
            "verdict": "pass",
            "blocking_count": 0,
            "advisory_count": 0,
            "unverified_count": 0,
            "acceptance_passed": 3,
            "acceptance_total": 3,
            "duration_ms": 4200,
            "summary": "并发重复提交 3/3 幂等验货全绿。",
        },
    )
    return run_id


def test_v042_deliberation_theater_and_dual_zone_stage_browser(
    tmp_path: Path, browser: Any
) -> None:
    ctx = _start_server(tmp_path)
    out_dir = _screenshot_dir()
    try:
        store: RunStore = ctx["store"]
        repo: Path = ctx["repo"]
        olympus_home: Path = ctx["olympus_home"]

        delib_run_id = _seed_deliberation_run(store, repo)

        proj_state_dir = olympus_home / "projects" / "checkout-v2"
        proj_state_dir.mkdir(parents=True, exist_ok=True)
        global_store = GlobalStore(olympus_home / "global.db")
        project = ProjectRecord(
            project_id="proj-chk",
            slug="checkout-v2",
            name="Checkout Service",
            root_path=str(repo),
            state_dir=str(proj_state_dir),
            context_path=str(proj_state_dir / "context.md"),
        )
        global_store.create_project(project)

        thread = global_store.get_or_create_zeus_thread(
            thread_id="zeus-v042-theater",
            title="结算幂等改造 · 多体讨论与执行",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="请先组织四方多体讨论收敛结算幂等方案，再派发实现与独立验货。",
            project_id=project.project_id,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content=(
                "已启动四方多体讨论：左侧舞台正在按真实完成顺序播报各位专家结论，"
                "中央对话框保持清爽聚焦，收敛后我将向您呈报最终方案与待裁决项。"
            ),
            project_id=project.project_id,
        )
        del_align = DelegationRecord(
            delegation_id="del-v042-align",
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="四方多体讨论收敛结算接口幂等架构",
            status="running",
            dispatched_run_ids=[delib_run_id],
            summary="四方多体讨论进行中",
        )
        global_store.create_delegation(del_align)

        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)
        try:
            page.goto(f"{ctx['url']}/?lang=zh", wait_until="domcontentloaded")
            page.wait_for_selector('[data-testid="live-stage-floating-capsule"]', timeout=10000)
            page.wait_for_selector("#zeus-timeline", timeout=10000)

            # 1. Default collapsed: floating overlay stays closed on first load;
            # central chat stays 100% centered.
            assert page.locator('[data-testid="zeus-live-stage"]').count() == 0
            trigger = page.locator('[data-testid="live-stage-floating-trigger"]')
            assert trigger.is_visible()
            assert trigger.get_attribute("aria-expanded") == "false"
            liveness_row = page.locator('[data-testid="live-stage-liveness-row-checkout-v2"]')
            assert liveness_row.is_visible()
            assert liveness_row.get_attribute("data-liveness") == "healthy"
            assert "活跃" in (liveness_row.get_attribute("data-heartbeat-label") or "")

            chat_col = page.locator("#zeus-timeline > div").first
            before_box = chat_col.bounding_box()
            assert before_box is not None
            # Central chat sits comfortably centered in the 1440px viewport (left margin > 200px)
            assert before_box["x"] > 200, f"Expected centered chat column, got {before_box}"

            if out_dir:
                page.screenshot(
                    path=str(out_dir / "01-default-collapsed-centered-light.png")
                )

            # 2. Click left floating capsule -> opens non-layout-pushing floating overlay window
            trigger.click()
            page.wait_for_selector('[data-testid="zeus-live-stage"]', timeout=10000)
            page.wait_for_selector('[data-testid="deliberation-theater"]', timeout=10000)
            page.wait_for_selector('[data-testid="theater-active-bubble"]', timeout=10000)

            stage = page.locator('[data-testid="zeus-live-stage"]')
            assert stage.get_attribute("data-presentation") == "floating"
            assert page.locator('[data-testid="live-stage-open-l2-header"]').is_visible()

            after_box = chat_col.bounding_box()
            assert after_box is not None
            assert abs(after_box["x"] - before_box["x"]) < 1.0, (
                f"Floating overlay must not shift central chat: {before_box} -> {after_box}"
            )
            assert abs(after_box["width"] - before_box["width"]) < 1.0, (
                f"Floating overlay must not squeeze central chat: {before_box} -> {after_box}"
            )

            # Pause right away and advance once so Critic speaks while Researcher waits queued
            page.click('[data-testid="theater-toggle-pause"]')
            page.click('[data-testid="theater-next-btn"]')

            stage_title = page.locator(".zeus-live-stage-title").text_content() or ""
            assert "checkout-v2" in stage_title
            stage_subtitle = page.locator(".zeus-live-stage-subtitle").text_content() or ""
            assert "Olympus Council" in stage_subtitle

            # All 4 neoclassical medallion PNG avatars load cleanly at 256x256
            for role in ("captain", "researcher", "logician", "contrarian"):
                img_dims = page.locator(f'[data-testid="theater-avatar-{role}"]').evaluate(
                    "el => ({ complete: el.complete, w: el.naturalWidth, h: el.naturalHeight })"
                )
                assert img_dims == {"complete": True, "w": 256, "h": 256}, (
                    f"Medallion avatar for {role} failed to load: {img_dims}"
                )

            bubble = page.locator('[data-testid="theater-active-bubble"]')
            assert bubble.get_attribute("data-speaker") == "contrarian"
            assert "Critic" in (bubble.text_content() or "")
            assert "反方挑刺" in (bubble.text_content() or "")
            assert (
                page.locator('[data-testid="theater-seat-contrarian"]').get_attribute("data-visual")
                == "speaking"
            )
            assert (
                page.locator('[data-testid="theater-seat-researcher"]').get_attribute("data-visual")
                == "queued"
            )
            assert page.locator('[data-testid="theater-seat-queued-badge-researcher"]').is_visible()
            assert (
                page.locator('[data-testid="theater-seat-logician"]').get_attribute("data-visual")
                == "thinking"
            )
            assert page.locator('[data-testid="theater-seat-thinking-dots-logician"]').is_visible()
            assert page.locator('[data-testid="theater-queue-strip"]').is_visible()

            # Legacy role names must never leak into the Council seat chrome
            arena_text = page.locator(".dtheater-arena").text_content() or ""
            for legacy in ("反共识审视", "总控队长", "事实调研", "逻辑推演"):
                assert legacy not in arena_text, f"Legacy role label leaked in arena: {legacy}"
            for expected in ("Captain", "Researcher", "Logician", "Critic"):
                assert expected in arena_text, f"Missing Council seat label: {expected}"

            # Captain seat has >=22px top clearance inside .dtheater-arena for top callouts
            arena_box = page.locator(".dtheater-arena").bounding_box()
            captain_box = page.locator('[data-testid="theater-seat-captain"]').bounding_box()
            assert arena_box is not None and captain_box is not None
            assert captain_box["y"] - arena_box["y"] >= 22.0, (
                f"Captain top callout would clip: arena={arena_box}, captain={captain_box}"
            )

            if out_dir:
                page.wait_for_timeout(220)
                page.screenshot(
                    path=str(out_dir / "02-floating-deliberation-expanded-light.png")
                )

            # Switch to dark theme and capture Screenshot 3
            _set_theme(page, "dark")
            page.wait_for_timeout(150)
            if out_dir:
                page.screenshot(
                    path=str(out_dir / "03-floating-deliberation-expanded-dark.png")
                )

            # Back to light theme and advance to Round 2 cross-critique bubble + SVG directed edges
            _set_theme(page, "light")
            page.wait_for_timeout(120)
            page.click('[data-testid="theater-next-btn"]')  # researcher
            page.click('[data-testid="theater-next-btn"]')  # critic debate cross-critique
            page.wait_for_selector('[data-testid="theater-peer-handoff-line"]', timeout=5000)
            handoff_text = (
                page.locator('[data-testid="theater-peer-handoff-line"]').text_content() or ""
            )
            assert "Critic" in handoff_text and "Logician" in handoff_text
            assert page.locator('[data-testid="critique-edge-contrarian-logician"]').count() == 1
            assert page.locator('[data-testid="theater-seat-callout-logician"]').is_visible()

            # Dismiss via Esc, reopen via trigger, then toggle closed via trigger click
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid=\"zeus-live-stage\"]').length === 0",
                timeout=5000,
            )
            page.click('[data-testid="live-stage-floating-trigger"]')
            page.wait_for_selector('[data-testid="zeus-live-stage"]', timeout=5000)
            page.click('[data-testid="live-stage-floating-trigger"]')
            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid=\"zeus-live-stage\"]').length === 0",
                timeout=5000,
            )

            # 3. Seed Execute/Verify orch-* run -> reload still defaults collapsed
            # (no localStorage auto-expand).
            orch_run_id = _seed_orchestration_run(store, repo)
            del_exec = DelegationRecord(
                delegation_id="del-v042-exec",
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="执行结算幂等改造与独立验货",
                status="running",
                dispatched_run_ids=[orch_run_id],
                summary="正在执行幂等改造与并发验货",
            )
            global_store.create_delegation(del_exec)

            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector('[data-testid="live-stage-floating-capsule"]', timeout=10000)
            assert page.locator('[data-testid="zeus-live-stage"]').count() == 0

            # Click floating trigger -> auto-switches to Vertical Pulse Rail mode with single L2 CTA
            page.click('[data-testid="live-stage-floating-trigger"]')
            page.wait_for_selector('[data-testid="live-stage-topology-view"]', timeout=10000)
            page.wait_for_selector('[data-testid="vertical-pulse-rail"]', timeout=10000)
            assert (
                page.locator(
                    '[data-testid="zeus-live-stage"] [data-testid="dynamic-execution-graph"]'
                ).count()
                == 0
            )
            assert page.locator('[data-testid="vertical-pulse-stage-zeus"]').is_visible()
            assert page.locator('[data-testid="vertical-pulse-stage-hermes"]').is_visible()
            assert page.locator('[data-testid="vertical-pulse-stage-hephaestus"]').is_visible()
            assert page.locator('[data-testid="vertical-pulse-stage-argus"]').is_visible()
            assert page.locator('[data-testid="vertical-pulse-metrics"]').is_visible()
            assert page.locator('[data-testid="vertical-pulse-actions"]').is_visible()
            assert page.locator('[data-testid="live-stage-tab-theater"]').is_visible()
            assert page.locator('[data-testid="live-stage-tab-topology"]').is_visible()
            assert page.locator('[data-testid="live-stage-open-l2-header"]').is_visible()
            # Single-CTA invariant: expanded host exposes only 1 L2 detail jump button
            assert page.locator('[data-testid="live-stage-open-l2-topology"]').count() == 0
            assert page.locator('[data-testid="live-stage-topology-detail-cta"]').count() == 0
            assert page.locator('[data-testid="live-stage-trigger-open-l2"]').count() == 0
            # Zero horizontal overflow inside narrow floating carrier (DESIGN.md Invariant 2)
            overflow = page.evaluate(
                """() => {
                    const panel = document.querySelector('[data-testid="zeus-live-stage"]');
                    const rail = document.querySelector('[data-testid="vertical-pulse-rail"]');
                    if (!panel || !rail) return { ok: false, reason: "missing" };
                    const panelOk = panel.scrollWidth <= panel.clientWidth;
                    const railOk = rail.scrollWidth <= rail.clientWidth;
                    return {
                        ok: panelOk && railOk,
                        panelScroll: panel.scrollWidth,
                        panelClient: panel.clientWidth,
                        railScroll: rail.scrollWidth,
                        railClient: rail.clientWidth,
                    };
                }"""
            )
            assert overflow["ok"], f"Horizontal overflow in narrow floating rail: {overflow}"
            if out_dir:
                page.wait_for_timeout(220)
                page.screenshot(
                    path=str(out_dir / "04-floating-topology-and-detail-cta-light.png")
                )

            # Close button collapses cleanly
            page.click('[data-testid="live-stage-collapse-btn"]')
            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid=\"zeus-live-stage\"]').length === 0",
                timeout=5000,
            )

            # 4. Narrow viewport (< 1280px): desktop host hides, topbar trigger opens drawer
            page.set_viewport_size({"width": 900, "height": 800})
            page.wait_for_selector('[data-testid="live-stage-drawer-trigger"]', timeout=5000)
            assert page.locator('[data-testid="zeus-live-stage"]').count() == 0
            page.click('[data-testid="live-stage-drawer-trigger"]')
            page.wait_for_selector('[data-testid="zeus-live-stage-drawer"]', timeout=5000)
            assert page.locator('[data-testid="zeus-live-stage"]').count() == 0
            # Expanding back to >= 1280px dismisses drawer and transitions to floating card
            page.set_viewport_size({"width": 1440, "height": 900})
            page.wait_for_selector('[data-testid="zeus-live-stage"]', timeout=5000)
            assert page.locator('[data-testid="zeus-live-stage-drawer"]').count() == 0

            # 5. Click "进入详情" -> navigates directly to L2 Run Detail & auto-collapses overlay
            page.click('[data-testid="live-stage-open-l2-header"]')
            page.wait_for_selector("#stage", timeout=10000)
            assert orch_run_id in page.url
            assert page.locator('[data-testid="zeus-live-stage"]').count() == 0

            assert console_errors == [], f"Console/page errors: {console_errors}"
            assert bad_responses == [], f"HTTP >=400 responses: {bad_responses}"
        finally:
            context.close()
    finally:
        _stop_server(ctx)

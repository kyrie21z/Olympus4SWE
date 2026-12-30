"""Playwright end-to-end visual & interaction tests for v0.4.0 Wave 3B-UI.

Verifies on a real isolated backend + Chromium browser (light & dark themes):
1. L2 Dynamic Execution Graph (Zeus -> Hermes -> Hephaestus workers -> Argus rounds)
   with interactive node selection, action stream inspection, Round 3 PASS Verify stage
   alignment, and zero Unclassified / empty static panels in Execution Analysis.
2. Wave 1A 2-round stop-loss ruling card (`verification_stop_loss`) in Zeus bottom dock:
   direct stop-loss summary, red-card reproduction steps, 3 raw-ID-free option cards,
   clean confirmation CTA, and real submission persistence.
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
from olympus.core.global_contracts import (
    EscalationPacket,
    SymmetricOption,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    VERIFICATION_EVENT_ROUND_COMPLETED,
    VERIFICATION_EVENT_ROUND_STARTED,
    VERIFICATION_EVENT_SPEC_FROZEN,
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
            document.documentElement.classList.toggle("dark", t === "dark");
            localStorage.setItem("ariadne.theme", t);
        }""",
        theme,
    )
    page.wait_for_timeout(150)


def _capture_dir() -> Path | None:
    raw = os.environ.get("OLYMPUS_CAPTURE_WAVE3B_DIR", "").strip()
    if not raw:
        return None
    target = Path(raw)
    target.mkdir(parents=True, exist_ok=True)
    return target


def test_l2_dynamic_execution_graph_and_analysis_zero_unclassified(
    tmp_path: Path, browser: Any
) -> None:
    ctx = _start_server(tmp_path)
    capture_dir = _capture_dir()
    try:
        store: RunStore = ctx["store"]
        repo: Path = ctx["repo"]
        run_id = "orch-wave3b-live-001"
        now = utc_now()

        store.create_run(
            run_id=run_id,
            title="BlackNote v2 账单导出与权限隔离",
            mode=RunMode.EXECUTION,
            workflow_name="hermes_orchestrator",
            workspace_root=str(repo),
            budget_policy=BudgetPolicy(max_llm_calls=40),
        )
        store.set_run_status(run_id, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator")
        store.append_event(
            run_id=run_id,
            stage="orchestrate",
            event_type="graph.input_recorded",
            actor="zeus",
            payload={"raw_input": "为 BlackNote v2 增加 CSV 账单导出并补齐多租户权限隔离测试"},
        )
        store.append_event(
            run_id=run_id,
            stage="orchestrate",
            event_type=VERIFICATION_EVENT_SPEC_FROZEN,
            actor="hermes",
            payload={"summary": "已冻结 4 条验收准则与保底用例", "risk_tier": "standard"},
        )
        store.append_event(
            run_id=run_id,
            stage="orchestrate",
            event_type="hermes.tool_called",
            actor="hermes",
            payload={
                "tool_name": "spawn_worker",
                "ok": True,
                "duration_ms": 240,
                "summary": "派发后端 CSV 导出接口工兵 (wrk-api-1)",
            },
        )
        store.append_event(
            run_id=run_id,
            stage="orchestrate",
            event_type="hermes.tool_called",
            actor="hermes",
            payload={
                "tool_name": "independent_verify",
                "ok": True,
                "duration_ms": 310,
                "summary": "拉起冷启动 Argus 执行第 3 轮独立验货",
            },
        )

        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-api-1",
                thread_id="hth-bn-1",
                run_id=run_id,
                delegation_id="del-bn-1",
                title="后端 CSV 流式导出与租户隔离校验",
                worker_role="builder",
                status="completed",
                driver_name="pi",
                model="gemini-4-neon",
                steps_taken=9,
                input_tokens=6400,
                output_tokens=2100,
                changed_files=["src/invoices/export.py", "tests/test_export.py"],
                final_summary="完成 /api/invoices/export CSV 流式导出与租户边界校验。",
                last_action="run_pytest · 14 passed",
                created_at=now - timedelta(seconds=95),
                updated_at=now - timedelta(seconds=45),
                finished_at=now - timedelta(seconds=45),
                last_activity_at=now - timedelta(seconds=45),
            )
        )
        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-ui-2",
                thread_id="hth-bn-1",
                run_id=run_id,
                delegation_id="del-bn-1",
                title="前端导出按钮与空态提示补齐",
                worker_role="builder",
                status="completed",
                driver_name="pi",
                model="gemini-4-neon",
                steps_taken=6,
                input_tokens=4200,
                output_tokens=1500,
                changed_files=["web/src/InvoicesToolbar.tsx"],
                final_summary="补齐导出按钮加载态、错误 Toast 与空列表禁用状态。",
                last_action="pnpm typecheck · ok",
                created_at=now - timedelta(seconds=80),
                updated_at=now - timedelta(seconds=40),
                finished_at=now - timedelta(seconds=40),
                last_activity_at=now - timedelta(seconds=40),
            )
        )
        store.append_event(
            run_id=run_id,
            stage="orchestrate",
            event_type="hermes.worker_completed",
            actor="hermes_worker:builder:wrk-api-1",
            payload={
                "worker_id": "wrk-api-1",
                "worker_role": "builder",
                "steps_taken": 9,
                "final_summary": "完成 /api/invoices/export 与租户隔离单测",
            },
        )
        store.record_external_llm_usage(
            run_id, actor="hermes", purpose="orchestrate", input_tokens=1800, output_tokens=620
        )
        store.record_external_llm_usage(
            run_id,
            actor="hermes_worker:builder:wrk-api-1",
            purpose="build",
            input_tokens=6400,
            output_tokens=2100,
        )
        store.record_external_llm_usage(
            run_id,
            actor="hermes_worker:builder:wrk-ui-2",
            purpose="build",
            input_tokens=4200,
            output_tokens=1500,
        )
        store.record_external_llm_usage(
            run_id,
            actor="hermes_verifier:round_3",
            purpose="verify",
            input_tokens=3100,
            output_tokens=880,
        )

        for rnd, verdict, blocking, adv, dur_ms, summary in [
            (1, "fail", 2, 0, 8400, "缺少跨租户 403 拦截与 UTF-8 BOM"),
            (2, "partial", 0, 1, 6900, "主功能通过，建议补充空列表下载提示"),
            (3, "pass", 0, 0, 5200, "4/4 验货项实测全绿，无红黄牌遗留"),
        ]:
            store.append_event(
                run_id=run_id,
                stage="verify",
                event_type=VERIFICATION_EVENT_ROUND_STARTED,
                actor="hermes",
                payload={
                    "round": rnd,
                    "max_rounds": 3,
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
                    "round": rnd,
                    "max_rounds": 3,
                    "verdict": verdict,
                    "blocking_count": blocking,
                    "advisory_count": adv,
                    "unverified_count": 0,
                    "acceptance_passed": 4 - blocking,
                    "acceptance_total": 4,
                    "duration_ms": dur_ms,
                    "summary": summary,
                },
            )

        context = browser.new_context(viewport={"width": 1440, "height": 960})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)
        try:
            page.goto(f"{ctx['url']}/runs/{run_id}?lang=zh", wait_until="domcontentloaded")
            page.wait_for_selector('[data-testid="dynamic-execution-graph"]', timeout=10000)

            # Verify header step bar reflects Round 3 PASS (done, never waiting clock pending)
            verify_step = page.locator('#stage-pipeline [data-stage-id="hermes_verify"]')
            assert verify_step.get_attribute("data-status") == "done"

            graph = page.locator('[data-testid="dynamic-execution-graph"]')
            # Zeus & Hermes live in the compact top context breadcrumb (zero column waste)
            breadcrumb = graph.locator('[data-testid="dg-context-breadcrumb"]')
            assert breadcrumb.is_visible()
            assert breadcrumb.locator('.dg-crumb-node[data-node-id="zeus"]').is_visible()
            assert breadcrumb.locator('.dg-crumb-node[data-node-id="hermes"]').is_visible()
            assert graph.locator('[data-lane="zeus"]').count() == 0
            assert graph.locator('[data-lane="hermes"]').count() == 0

            # Dynamic wave canvas owns 100% of horizontal width: concurrent workers + Argus R1..R3
            wave_canvas = graph.locator('[data-testid="dg-wave-canvas"]')
            assert wave_canvas.is_visible()
            assert wave_canvas.locator('.dg-node[data-node-id="worker:wrk-api-1"]').is_visible()
            assert wave_canvas.locator('.dg-node[data-node-id="worker:wrk-ui-2"]').is_visible()
            assert wave_canvas.locator('.dg-node[data-node-id="argus:round-3"]').is_visible()
            assert "PASS" in graph.locator('[data-testid="dg-verdict-pill"]').inner_text()

            # Click Hermes breadcrumb -> inspector shows Hermes tool calls
            breadcrumb.locator('.dg-crumb-node[data-node-id="hermes"]').click()
            inspector = page.locator('[data-testid="dynamic-node-inspector"]')
            assert inspector.get_attribute("data-selected-node-id") == "hermes"
            assert "spawn_worker" in inspector.inner_text()

            # Click Zeus breadcrumb -> inspector shows Zeus dispatch details
            breadcrumb.locator('.dg-crumb-node[data-node-id="zeus"]').click()
            assert inspector.get_attribute("data-selected-node-id") == "zeus"

            # Click builder worker node -> inspector shows worker summary & tokens
            wave_canvas.locator('.dg-node[data-node-id="worker:wrk-api-1"]').click()
            assert inspector.get_attribute("data-selected-node-id") == "worker:wrk-api-1"
            assert "8,500" in inspector.inner_text()

            # Click Argus Round 3 node -> inspector shows PASS verdict summary & round tokens
            wave_canvas.locator('.dg-node[data-node-id="argus:round-3"]').click()
            assert inspector.get_attribute("data-selected-node-id") == "argus:round-3"
            inspector_text = inspector.inner_text()
            assert "4/4" in inspector_text
            assert "3,980" in inspector_text
            assert "gemini-4-carbon" in inspector_text

            # Role breakdown contains zero Unclassified
            role_text = graph.locator('[data-testid="dynamic-role-breakdown"]').inner_text()
            assert "Unclassified" not in role_text
            assert "未归类" not in role_text

            if capture_dir is not None:
                graph.scroll_into_view_if_needed()
                page.wait_for_timeout(120)
                _set_theme(page, "light")
                page.screenshot(
                    path=str(capture_dir / "01-l2-dynamic-graph-light.png"), full_page=False
                )
                _set_theme(page, "dark")
                page.screenshot(
                    path=str(capture_dir / "02-l2-dynamic-graph-dark.png"), full_page=False
                )

            # Switch to Execution Analysis tab -> dynamic role breakdown, zero Unclassified/empty
            page.locator('a[data-view="analysis"]').click()
            analysis = page.locator('[data-testid="dynamic-execution-analysis"]')
            analysis.wait_for(state="visible", timeout=10000)
            analysis_text = analysis.inner_text()
            assert "Unclassified" not in analysis_text
            assert "未归类" not in analysis_text
            assert "暂无可归属到任务的记录" not in analysis_text
            assert "Hephaestus" in analysis_text
            assert "Argus" in analysis_text

            if capture_dir is not None:
                _set_theme(page, "light")
                page.screenshot(
                    path=str(capture_dir / "03-l2-dynamic-analysis-light.png"), full_page=False
                )
                _set_theme(page, "dark")
                page.screenshot(
                    path=str(capture_dir / "04-l2-dynamic-analysis-dark.png"), full_page=False
                )

            assert not console_errors, f"Unexpected console/page errors: {console_errors}"
            assert not bad_responses, f"Unexpected HTTP 4xx/5xx responses: {bad_responses}"
        finally:
            context.close()
    finally:
        _stop_server(ctx)


def test_zeus_verification_stop_loss_card_repro_and_three_options_flow(
    tmp_path: Path, browser: Any
) -> None:
    ctx = _start_server(tmp_path)
    capture_dir = _capture_dir()
    try:
        olympus_home: Path = ctx["olympus_home"]
        proj_root = tmp_path / "blacknote-repo"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = olympus_home / "projects" / "blacknote-v2"
        proj_state_dir.mkdir(parents=True, exist_ok=True)

        global_store = GlobalStore(olympus_home / "global.db")
        project = ProjectRecord(
            project_id="proj-bn",
            slug="blacknote-v2",
            name="BlackNote v2",
            root_path=str(proj_root),
            state_dir=str(proj_state_dir),
            context_path=str(proj_state_dir / "context.md"),
        )
        global_store.create_project(project)

        thread = global_store.get_or_create_zeus_thread(
            thread_id="zeus-stop-loss-demo",
            title="BlackNote 验货止损裁决",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="修复结算页面并发重复扣款问题并跑完独立验货。",
            project_id=project.project_id,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content=(
                "独立验货已连续 2 轮发现红牌阻断缺陷，已触发止损上限并暂停自动重试，请在下方裁决。"
            ),
            project_id=project.project_id,
        )
        delegation = DelegationRecord(
            delegation_id="del-stop-loss-1",
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="修复结算页面并发重复扣款问题",
            status="awaiting_human",
            dispatched_run_ids=["orch-stop-loss-ui"],
            summary="独立验货 2 轮止损等待裁决",
        )
        global_store.create_delegation(delegation)

        esc = EscalationPacket(
            escalation_id="esc-stop-loss-001",
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            run_id="orch-stop-loss-ui",
            scope="user_inbox",
            category="blocked",
            risk_tier="high",
            pause_kind="verification_stop_loss",
            status="awaiting_user",
            round_index=2,
            question_summary=(
                "Independent verification hit the 2-round stop-loss cap "
                "(consumed 2/2 rounds, verdict=fail, 2 blocking, 1 unverified): "
                "并发提交仍会生成重复订单; 余额扣减未加行级锁"
            ),
            recommended_option_id="unlock_extra_round",
            options=[
                SymmetricOption(
                    option_id="unlock_extra_round",
                    label="解锁再修 1 轮 (Unlock 1 extra remediation round)",
                    summary=(
                        "Unlock one additional builder fix + independent verification round "
                        "focused strictly on the remaining blocking defects."
                    ),
                    failure_cost="Consumes additional token/time budget and may still fail.",
                    is_do_nothing_baseline=False,
                ),
                SymmetricOption(
                    option_id="takeover_or_pause",
                    label="暂停保留现场人工接管 (Pause & preserve workspace for human takeover)",
                    summary=(
                        "Freeze the current worktree and evidence bundle so a human engineer "
                        "can inspect artifacts and finish or override manually."
                    ),
                    failure_cost="Requires manual engineering time to inspect and resume.",
                    is_do_nothing_baseline=False,
                ),
                SymmetricOption(
                    option_id="abort_delivery",
                    label="终止本次交付 (Abort delivery & keep workspace unpromoted)",
                    summary=(
                        "Halt automated retries and discard/hold unverified changes without "
                        "promoting them into the main checkout."
                    ),
                    failure_cost="Task remains incomplete until manually redesigned.",
                    is_do_nothing_baseline=True,
                ),
            ],
            hermes_evidence=[
                (
                    "[BLOCKING] 并发提交仍会生成重复订单: "
                    "双请求同时命中 /api/checkout 返回两个 201 | Repro: "
                    "POST /api/checkout (Idempotency-Key: k1) x2 并发 -> "
                    "查询 orders 表出现 2 条重复单据"
                ),
                (
                    "[BLOCKING] 余额扣减未加行级锁: "
                    "高并发下出现负余额 -40.00 | Repro: "
                    "初始化余额 100 -> 并发发起 2 笔 70 扣款 -> 校验 balance >= 0 失败"
                ),
                "[UNVERIFIED] ac-4 (第三方银行回调): 沙盒内无外网回调入口",
                "Evidence artifact: verification/round-2/checkout-race.log",
            ],
            residual_risk="未修复并发幂等缺陷前合入可能导致生产重复扣款。",
        )
        global_store.create_escalation(esc)

        context = browser.new_context(viewport={"width": 1440, "height": 960})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)
        try:
            page.goto(
                f"{ctx['url']}/?lang=zh#/zeus/{thread.thread_id}",
                wait_until="domcontentloaded",
            )
            dock = page.locator("#zeus-escalation-dock")
            dock.wait_for(state="visible", timeout=10000)

            # Expand if collapsed
            if dock.get_attribute("data-dock-state") == "collapsed":
                dock.locator(".esc-dock-expand").click()

            card = dock.locator(f'.esc-card[data-escalation-id="{esc.escalation_id}"]')
            card.wait_for(state="visible", timeout=10000)
            assert card.get_attribute("data-pause-kind") == "verification_stop_loss"

            # Direct stop-loss panel & red-card repro steps visible without clicking <details>
            panel = card.locator('[data-testid="zeus-stop-loss-panel"]')
            assert panel.is_visible()
            panel_text = panel.inner_text()
            assert "2 / 2" in panel_text
            assert "复现步骤" in panel_text
            assert "并发提交仍会生成重复订单" in panel_text
            assert "Idempotency-Key: k1" in panel_text
            assert "余额扣减未加行级锁" in panel_text
            assert "第三方银行回调" in panel_text

            # Three option cards with ZERO raw option_id noise
            option_cards = card.locator(".esc-option-card")
            assert option_cards.count() == 3
            for raw_id in ("unlock_extra_round", "takeover_or_pause", "abort_delivery"):
                opt_card = card.locator(f'.esc-option-card[data-option-id="{raw_id}"]')
                assert opt_card.is_visible()
                assert raw_id not in opt_card.inner_text()

            # Select unlock_extra_round -> confirm CTA has clean label, zero raw ID
            card.locator('.esc-option-card[data-option-id="unlock_extra_round"]').click()
            confirm_btn = card.locator(".esc-confirm-btn")
            confirm_text = confirm_btn.inner_text()
            assert "解锁再修 1 轮" in confirm_text
            assert "unlock_extra_round" not in confirm_text

            if capture_dir is not None:
                # Ensure dock body scrolled to show stop-loss summary, 3 options, and confirm CTA
                confirm_btn.scroll_into_view_if_needed()
                page.wait_for_timeout(120)
                _set_theme(page, "light")
                page.screenshot(
                    path=str(capture_dir / "05-zeus-stop-loss-card-light.png"), full_page=False
                )
                _set_theme(page, "dark")
                page.screenshot(
                    path=str(capture_dir / "06-zeus-stop-loss-card-dark.png"), full_page=False
                )

            # Submit ruling -> backend persists selected_option_id="unlock_extra_round"
            confirm_btn.click()
            page.wait_for_timeout(400)
            updated = global_store.get_escalation(esc.escalation_id)
            assert updated is not None
            assert updated.status != "awaiting_user"
            assert updated.ruling_payload.get("selected_option_id") == "unlock_extra_round"

            assert not console_errors, f"Unexpected console/page errors: {console_errors}"
            assert not bad_responses, f"Unexpected HTTP 4xx/5xx responses: {bad_responses}"
        finally:
            context.close()
    finally:
        _stop_server(ctx)

"""Real FastAPI + Playwright E2E tests for Trust-2: Zeus Continuous Verification Trust Flow.

Covers:
1. Continuous handoff execution card (`ZeusHandoffExecutionCard`) across `executing`
   (with live `hermes_workers`), `verifying`, `repairing`, and empty-worker fallback.
2. L0 Delivery Verification Receipt cards (`VerificationReceiptCard`) straight from
   Trust-1 `GET /api/projects/{slug}/verification-receipts` across `pass`, `fail`,
   and `unverified_only` (zero false-green invariant).
3. L1 Verification Evidence Bundle centered `<dialog>` (`VerificationEvidenceModal`)
   with grouped items, red/yellow findings, real PNG screenshot gallery + lightbox,
   on-demand redacted `.log` viewer, and collapsed-by-default L2 audit footer.
"""

from __future__ import annotations

import importlib
import os
import struct
import threading
import time
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from olympus.core.contracts import (
    DelegationRecord,
    ProjectRecord,
    RunStatus,
    WorkerRecord,
)
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    EscalationPacket,
    SymmetricOption,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    VerificationFinding,
    VerificationItemResult,
    VerificationReceipt,
    validate_and_normalize_receipt,
)
from olympus.harness.holdout_vault import HoldoutVault
from olympus.web.server import AriadneApp, create_fastapi_app

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


def _make_valid_png(
    width: int = 320,
    height: int = 180,
    *,
    bg_rgb: tuple[int, int, int] = (24, 34, 48),
    accent_rgb: tuple[int, int, int] = (46, 178, 120),
) -> bytes:
    """Generate a real valid RGB PNG image with a top header bar for visual proof."""
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # filter type 0
        if y < 28:
            row_color = accent_rgb
        elif 52 <= y <= 128:
            row_color = (
                min(255, bg_rgb[0] + 22),
                min(255, bg_rgb[1] + 22),
                min(255, bg_rgb[2] + 22),
            )
        else:
            row_color = bg_rgb
        rows.extend(bytes(row_color) * width)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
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


def _capture_dir() -> Path | None:
    raw = os.environ.get("OLYMPUS_CAPTURE_TRUST2_DIR", "").strip()
    if not raw:
        return None
    target = Path(raw)
    target.mkdir(parents=True, exist_ok=True)
    return target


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


def test_zeus_handoff_execution_workers_and_phase_transitions(
    tmp_path: Path, browser: Any
) -> None:
    ctx = _start_server(tmp_path)
    capture_dir = _capture_dir()
    try:
        olympus_home: Path = ctx["olympus_home"]
        proj_root = tmp_path / "shop-repo"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = olympus_home / "projects" / "shop-app"
        proj_state_dir.mkdir(parents=True, exist_ok=True)

        global_store = GlobalStore(olympus_home / "global.db")
        project = ProjectRecord(
            project_id="proj-shop",
            slug="shop-app",
            name="Shop App",
            root_path=str(proj_root),
            state_dir=str(proj_state_dir),
            context_path=str(proj_state_dir / "context.md"),
        )
        global_store.create_project(project)

        proj_store = RunStore(proj_state_dir / "olympus.db")
        run_id = "run-exec-001"
        proj_store.create_run(
            run_id=run_id,
            title="Checkout Coupon Implementation",
            workflow_name="full_sdlc_tdd",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(run_id, RunStatus.RUNNING)
        proj_store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-fe-01",
                thread_id="hth-shop-1",
                run_id=run_id,
                title="前端结算与优惠券组件",
                worker_role="builder",
                status="running",
                steps_taken=4,
                last_action="Editing CheckoutCouponPanel.tsx",
            )
        )
        proj_store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-be-02",
                thread_id="hth-shop-1",
                run_id=run_id,
                title="后端幂等核销接口",
                worker_role="builder",
                status="completed",
                steps_taken=6,
                final_summary="Added atomic coupon ledger lock & unit tests",
            )
        )

        thread = global_store.get_or_create_zeus_thread(
            thread_id="zeus-trust2-exec",
            title="Shop Checkout Trust Flow",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="请为 shop-app 实现优惠券并发核销并真机验收。",
            project_id=project.project_id,
            project_slug=project.slug,
        )

        # Primary active delegation backed by real federated run + hermes_workers
        delegation = DelegationRecord(
            delegation_id="del-exec-001",
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Implement coupon redemption with real verification",
            status="running",
            dispatched_run_ids=[run_id],
            summary="已冻结验货单，Hermes 正在编排实现",
        )
        global_store.create_delegation(delegation)
        global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-handoff-001",
                delegation_id=delegation.delegation_id,
                zeus_thread_id=thread.thread_id,
                run_id=run_id,
                project_id=project.project_id,
                scope="user_inbox",
                category="approval",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                status="user_resolved",
                question_summary="确认优惠券核销验货单并交棒给 Hermes",
                ruling_payload={
                    "selected_option_id": "handoff_hermes",
                    "post_approve_action": "handoff_hermes",
                },
            )
        )

        # Secondary delegation with missing/empty workers & non-persisted run_id:
        # must gracefully degrade with zero 404/500!
        empty_delegation = DelegationRecord(
            delegation_id="del-empty-002",
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Background audit task",
            status="running",
            dispatched_run_ids=["run-missing-graceful"],
            summary="已冻结验货单，Hermes 正在编排实现",
        )
        global_store.create_delegation(empty_delegation)
        global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-handoff-002",
                delegation_id=empty_delegation.delegation_id,
                zeus_thread_id=thread.thread_id,
                run_id="run-missing-graceful",
                project_id=project.project_id,
                scope="user_inbox",
                category="approval",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                status="user_resolved",
                question_summary="确认空 worker 降级场景",
                ruling_payload={
                    "selected_option_id": "handoff_hermes",
                    "post_approve_action": "handoff_hermes",
                },
            )
        )

        context = browser.new_context(viewport={"width": 1360, "height": 900})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)

        page.goto(f"{ctx['url']}/#/zeus/{thread.thread_id}", wait_until="domcontentloaded")
        handoff_card = page.locator(
            '.zeus-handoff-execution-card[data-delegation-id="del-exec-001"]'
        )
        handoff_card.wait_for(state="visible", timeout=15000)

        # Verify executing phase, clear handoff copy, and live hermes_workers roster
        workers_box = handoff_card.locator(".zeus-handoff-workers")
        workers_box.wait_for(state="visible", timeout=15000)
        card_text = handoff_card.inner_text()
        assert "已确认验货单并交棒给 Hermes 开始实现" in card_text
        assert "独立验货员真跑验收并出具证据包" in card_text
        assert "共 2 个执行单元" in card_text
        assert "前端结算与优惠券组件" in card_text
        assert "后端幂等核销接口" in card_text
        assert handoff_card.get_attribute("data-handoff-phase") == "executing"

        # Verify graceful empty-worker card with zero 404/500
        empty_card = page.locator(
            '.zeus-handoff-execution-card[data-delegation-id="del-empty-002"]'
        )
        empty_card.wait_for(state="visible", timeout=10000)
        assert empty_card.locator(".zeus-handoff-workers-empty").is_visible()

        if capture_dir is not None:
            _set_theme(page, "light")
            handoff_card.scroll_into_view_if_needed()
            page.screenshot(path=str(capture_dir / "trust2_handoff_executing_light.png"))
            _set_theme(page, "dark")
            page.screenshot(path=str(capture_dir / "trust2_handoff_executing_dark.png"))
            _set_theme(page, "light")

        # Transition real run into `verifying` phase and verify UI updates
        proj_store.append_event(
            run_id=run_id,
            stage="post_dag",
            actor="verifier",
            event_type="post_dag.repro_rechecked",
            payload={"round": 1, "passed": False},
        )
        page.reload(wait_until="domcontentloaded")
        handoff_card = page.locator(
            '.zeus-handoff-execution-card[data-delegation-id="del-exec-001"]'
        )
        handoff_card.wait_for(state="visible", timeout=15000)
        page.wait_for_function(
            """() => {
                const el = document.querySelector(
                    '.zeus-handoff-execution-card[data-delegation-id="del-exec-001"]'
                );
                return el && el.getAttribute("data-handoff-phase") === "verifying";
            }""",
            timeout=15000,
        )
        assert "独立验货员实机验货中" in handoff_card.inner_text()

        # Transition real run into `repairing` phase and verify UI updates
        proj_store.append_event(
            run_id=run_id,
            stage="post_dag",
            actor="hermes",
            event_type="post_dag.repair_turn_completed",
            payload={
                "repair_round": 1,
                "summary": "Applied targeted fix for blocking finding",
            },
        )
        page.reload(wait_until="domcontentloaded")
        handoff_card = page.locator(
            '.zeus-handoff-execution-card[data-delegation-id="del-exec-001"]'
        )
        handoff_card.wait_for(state="visible", timeout=15000)
        page.wait_for_function(
            """() => {
                const el = document.querySelector(
                    '.zeus-handoff-execution-card[data-delegation-id="del-exec-001"]'
                );
                return el && el.getAttribute("data-handoff-phase") === "repairing";
            }""",
            timeout=15000,
        )
        assert "发现红牌问题，正在第 1/2 轮定向修复" in handoff_card.inner_text()

        assert console_errors == [], f"Unexpected console errors: {console_errors}"
        assert bad_responses == [], f"Unexpected 4xx/5xx responses: {bad_responses}"
        context.close()
    finally:
        _stop_server(ctx)


def test_zeus_l0_receipt_cards_and_l1_evidence_modal_click_flow(
    tmp_path: Path, browser: Any
) -> None:
    ctx = _start_server(tmp_path)
    capture_dir = _capture_dir()
    try:
        olympus_home: Path = ctx["olympus_home"]
        proj_root = tmp_path / "shop-repo"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = olympus_home / "projects" / "shop-app"
        proj_state_dir.mkdir(parents=True, exist_ok=True)

        global_store = GlobalStore(olympus_home / "global.db")
        project = ProjectRecord(
            project_id="proj-shop",
            slug="shop-app",
            name="Shop App",
            root_path=str(proj_root),
            state_dir=str(proj_state_dir),
            context_path=str(proj_state_dir / "context.md"),
        )
        global_store.create_project(project)

        vault = HoldoutVault("shop-app", olympus_home=olympus_home)
        vault.ensure_layout()

        # Seed real PNG screenshots & a real .log file with a secret token to prove redaction
        pass_dir = vault.run_artifacts_dir("run-pass-1") / "round_1"
        pass_dir.mkdir(parents=True, exist_ok=True)
        shot_desktop = pass_dir / "checkout_pass.png"
        shot_desktop.write_bytes(_make_valid_png(480, 270, accent_rgb=(34, 172, 114)))
        shot_mobile = pass_dir / "mobile_pass.png"
        shot_mobile.write_bytes(_make_valid_png(480, 270, accent_rgb=(54, 134, 218)))
        log_pass = pass_dir / "verifier.log"
        log_pass.write_text(
            "2026-12-27T10:00:01Z [verifier] Booted live app on 127.0.0.1:4173\n"
            "2026-12-27T10:00:02Z [verifier] Acceptance checks: 2/2 PASSED\n"
            "2026-12-27T10:00:03Z [verifier] Holdout concurrency test: 1/1 PASSED\n",
            encoding="utf-8",
        )

        fail_dir = vault.run_artifacts_dir("run-fail-1") / "round_1"
        fail_dir.mkdir(parents=True, exist_ok=True)
        shot_fail = fail_dir / "error_500.png"
        shot_fail.write_bytes(
            _make_valid_png(480, 270, bg_rgb=(44, 22, 26), accent_rgb=(216, 68, 76))
        )
        log_fail = fail_dir / "verifier_fail.log"
        log_fail.write_text(
            "2026-12-27T10:05:01Z [verifier] POST /api/checkout returned HTTP 500\n"
            "2026-12-27T10:05:02Z [verifier] Trace token=sk-1234567890abcdefghijklmnop\n"
            "2026-12-27T10:05:03Z [verifier] Zero-item cart triggered TypeError\n",
            encoding="utf-8",
        )

        # Receipt 1: clean PASS (green light)
        receipt_pass, _ = validate_and_normalize_receipt(
            VerificationReceipt(
                receipt_id="rcpt-pass-001",
                run_id="run-pass-1",
                project_slug="shop-app",
                round_index=1,
                max_rounds=2,
                risk_tier="standard",
                acceptance_spec_hash="sha256:spec_pass_aaa111",
                holdout_manifest_hash="sha256:manifest_pass_bbb222",
                isolation_level="os_bwrap",
                items=[
                    VerificationItemResult(
                        item_id="acc-1",
                        source="acceptance_spec",
                        title="优惠券满减金额计算精确到分",
                        status="passed",
                        evidence_ref=str(shot_desktop.resolve()),
                        observed="实机结算页校验 199.00 - 30.00 = 169.00",
                    ),
                    VerificationItemResult(
                        item_id="hold-1",
                        source="holdout",
                        title="隐蔽用例：并发双击仅核销一次",
                        status="passed",
                        evidence_ref=str(log_pass.resolve()),
                        observed="并发 5 路请求仅 1 次 200，余 4 次 409",
                    ),
                    VerificationItemResult(
                        item_id="exp-1",
                        source="exploratory",
                        title="探索巡检：移动端窄屏布局无溢出",
                        status="passed",
                        evidence_ref=str(shot_mobile.resolve()),
                        observed="390px 视口截图中无横向滚动条",
                    ),
                ],
                findings=[],
                artifact_paths=[
                    str(shot_desktop.resolve()),
                    str(shot_mobile.resolve()),
                    str(log_pass.resolve()),
                ],
                summary="独立验货全项实跑通过，共 3 条验货项与 2 张真机截图。",
                created_at=datetime(2026, 12, 27, 10, 10, 0, tzinfo=UTC),
                duration_ms=5400,
            ),
            existing_artifact_paths=[
                str(shot_desktop.resolve()),
                str(shot_mobile.resolve()),
                str(log_pass.resolve()),
            ],
        )
        vault.save_receipt(receipt_pass)

        # Receipt 2: FAIL with blocking + advisory findings (red light)
        receipt_fail, _ = validate_and_normalize_receipt(
            VerificationReceipt(
                receipt_id="rcpt-fail-002",
                run_id="run-fail-1",
                project_slug="shop-app",
                round_index=1,
                max_rounds=2,
                risk_tier="full",
                acceptance_spec_hash="sha256:spec_fail_ccc333",
                holdout_manifest_hash="sha256:manifest_fail_ddd444",
                isolation_level="policy_plus_integrity",
                items=[
                    VerificationItemResult(
                        item_id="acc-fail-1",
                        source="acceptance_spec",
                        title="空购物车点击结算返回友好提示",
                        status="failed",
                        evidence_ref=str(shot_fail.resolve()),
                        observed="实机点击结算触发 500 Internal Server Error",
                    ),
                    VerificationItemResult(
                        item_id="hold-fail-1",
                        source="holdout",
                        title="隐蔽用例：异常请求日志不泄露密钥",
                        status="passed",
                        evidence_ref=str(log_fail.resolve()),
                        observed="响应体无密钥字段",
                    ),
                    VerificationItemResult(
                        item_id="exp-fail-1",
                        source="exploratory",
                        title="探索巡检：错误页提供返回按钮",
                        status="passed",
                        observed="返回按钮可点击",
                    ),
                ],
                findings=[
                    VerificationFinding(
                        finding_id="find-red-1",
                        severity="blocking",
                        title="空购物车提交结算触发 HTTP 500 崩溃",
                        description="购物车为空时服务端未做守卫校验，直接抛出 TypeError。",
                        repro_steps=[
                            "清空购物车后进入 /checkout",
                            "点击立即支付按钮，观察网络请求返回 500",
                        ],
                        remediation_hint="在结算入口对空 items 返回 400 并提示用户先加购。",
                        evidence_ref=str(shot_fail.resolve()),
                    ),
                    VerificationFinding(
                        finding_id="find-yellow-1",
                        severity="advisory",
                        title="移动端优惠券输入框间距偏紧",
                        description="建议在窄屏下补充 8px 纵向间距提升可读性。",
                        repro_steps=["切换至 375px 宽度查看优惠券输入区"],
                        remediation_hint="为优惠券表单容器补充 gap-2。",
                        evidence_ref=str(log_fail.resolve()),
                    ),
                ],
                artifact_paths=[
                    str(shot_fail.resolve()),
                    str(log_fail.resolve()),
                ],
                summary="命中 1 项红牌阻塞问题，需定向修复后复验。",
                created_at=datetime(2026, 12, 27, 10, 8, 0, tzinfo=UTC),
                duration_ms=6800,
            ),
            existing_artifact_paths=[
                str(shot_fail.resolve()),
                str(log_fail.resolve()),
            ],
        )
        vault.save_receipt(receipt_fail)

        # Receipt 3: UNVERIFIED_ONLY (missing external dep — strictly zero false-green)
        receipt_unverified, _ = validate_and_normalize_receipt(
            VerificationReceipt(
                receipt_id="rcpt-unverified-003",
                run_id="run-unverified-1",
                project_slug="shop-app",
                round_index=1,
                max_rounds=2,
                risk_tier="full",
                acceptance_spec_hash="sha256:spec_unv_eee555",
                holdout_manifest_hash="sha256:manifest_unv_fff666",
                isolation_level="policy_plus_integrity",
                items=[
                    VerificationItemResult(
                        item_id="acc-unv-1",
                        source="acceptance_spec",
                        title="Stripe 沙箱真实扣款回调验证",
                        status="unverified",
                        external_dep_name="stripe_sandbox",
                        unverified_reason="缺少 STRIPE_SANDBOX_KEY，无法执行真实外部回调验货",
                    ),
                ],
                findings=[],
                artifact_paths=[],
                summary="全部验收项因缺失外部依赖未能实跑，需人工介入。",
                created_at=datetime(2026, 12, 27, 10, 6, 0, tzinfo=UTC),
                duration_ms=1200,
            ),
            existing_artifact_paths=[],
        )
        vault.save_receipt(receipt_unverified)

        thread = global_store.get_or_create_zeus_thread(
            thread_id="zeus-trust2-receipts",
            title="Shop Verification Receipts",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="查看 shop-app 三次验货交货证据包。",
            project_id=project.project_id,
            project_slug=project.slug,
        )
        for idx, (rid, obj) in enumerate(
            [
                ("run-pass-1", "Checkout discount pass delivery"),
                ("run-fail-1", "Empty cart regression delivery"),
                ("run-unverified-1", "Stripe sandbox callback delivery"),
            ],
            start=1,
        ):
            global_store.create_delegation(
                DelegationRecord(
                    delegation_id=f"del-rcpt-{idx}",
                    zeus_thread_id=thread.thread_id,
                    project_id=project.project_id,
                    kind="project_hermes",
                    objective=obj,
                    status="completed",
                    dispatched_run_ids=[rid],
                    summary=obj,
                )
            )

        context = browser.new_context(viewport={"width": 1360, "height": 900})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)

        page.goto(f"{ctx['url']}/#/zeus/{thread.thread_id}", wait_until="domcontentloaded")

        # 1. Verify all 3 L0 delivery verification cards render with strict traffic lights
        pass_card = page.locator('.zeus-verification-receipt-card[data-run-id="run-pass-1"]')
        fail_card = page.locator('.zeus-verification-receipt-card[data-run-id="run-fail-1"]')
        unv_card = page.locator('.zeus-verification-receipt-card[data-run-id="run-unverified-1"]')
        pass_card.wait_for(state="visible", timeout=15000)
        fail_card.wait_for(state="visible", timeout=15000)
        unv_card.wait_for(state="visible", timeout=15000)

        assert pass_card.get_attribute("data-verdict-light") == "pass"
        assert pass_card.get_attribute("data-verdict-tone") == "success"
        assert "绿灯通过" in pass_card.inner_text()
        assert "2 张截图" in pass_card.inner_text()

        assert fail_card.get_attribute("data-verdict-light") == "fail"
        assert fail_card.get_attribute("data-verdict-tone") == "error"
        fail_text = fail_card.inner_text()
        assert "红灯未通过" in fail_text
        assert "空购物车提交结算触发 HTTP 500 崩溃" in fail_text
        assert "购物车为空时服务端未做守卫校验" in fail_text

        # Zero false-green check on unverified_only
        assert unv_card.get_attribute("data-verdict-light") == "unverified_only"
        assert unv_card.get_attribute("data-verdict-tone") == "error"
        unv_text = unv_card.inner_text()
        assert "未完成验证 · 需人工介入" in unv_text
        assert "stripe_sandbox" in unv_text
        assert "缺少 STRIPE_SANDBOX_KEY" in unv_text
        assert "绿灯通过" not in unv_text

        if capture_dir is not None:
            _set_theme(page, "light")
            pass_card.scroll_into_view_if_needed()
            page.screenshot(path=str(capture_dir / "trust2_l0_cards_light.png"))
            _set_theme(page, "dark")
            page.screenshot(path=str(capture_dir / "trust2_l0_cards_dark.png"))
            _set_theme(page, "light")

        # 2. Click CTA on FAIL card -> L1 centered <dialog> opens
        fail_card.locator(".zeus-open-evidence-bundle-btn").click()
        dialog = page.locator("dialog#verification-evidence-dialog")
        dialog.wait_for(state="visible", timeout=10000)
        assert dialog.evaluate("el => el.open") is True

        # Verify dialog is horizontally centered inside the viewport
        box = dialog.bounding_box()
        assert box is not None
        vp_center_x = 1360 / 2
        dialog_center_x = box["x"] + box["width"] / 2
        assert abs(dialog_center_x - vp_center_x) < 40, (
            f"Dialog not centered: dialog_center_x={dialog_center_x}, vp_center_x={vp_center_x}"
        )

        # Verify grouped items (acceptance_spec / holdout / exploratory) & findings
        assert dialog.locator(
            '.verification-item-group[data-item-source="acceptance_spec"]'
        ).is_visible()
        assert dialog.locator(
            '.verification-item-group[data-item-source="holdout"]'
        ).is_visible()
        assert dialog.locator(
            '.verification-item-group[data-item-source="exploratory"]'
        ).is_visible()
        assert dialog.locator('.verification-finding-card[data-severity="blocking"]').is_visible()
        assert dialog.locator('.verification-finding-card[data-severity="advisory"]').is_visible()
        assert "清空购物车后进入 /checkout" in dialog.inner_text()

        # Verify L2 audit section is collapsed by default
        l2_details = dialog.locator('details[data-l2-audit="true"]')
        assert l2_details.evaluate("el => el.open") is False

        # 3. Click real PNG screenshot thumbnail -> verify image loaded & lightbox opens
        shot_tile = dialog.locator(".verification-screenshot-tile").first
        shot_tile.scroll_into_view_if_needed()
        assert shot_tile.locator("img").evaluate(
            "img => img.complete && img.naturalWidth > 0"
        ) is True

        if capture_dir is not None:
            _set_theme(page, "light")
            page.screenshot(path=str(capture_dir / "trust2_l1_modal_fail_light.png"))
            _set_theme(page, "dark")
            page.screenshot(path=str(capture_dir / "trust2_l1_modal_fail_dark.png"))
            _set_theme(page, "light")

        shot_tile.click()
        lightbox = dialog.locator('[data-lightbox-open="true"]')
        lightbox.wait_for(state="visible", timeout=5000)
        assert lightbox.locator("img").evaluate(
            "img => img.complete && img.naturalWidth > 0"
        ) is True

        # Press Escape -> closes lightbox first while keeping modal open
        page.keyboard.press("Escape")
        lightbox.wait_for(state="hidden", timeout=5000)
        assert dialog.evaluate("el => el.open") is True

        # 4. Click redacted `.log` artifact chip -> real fetch & secret redaction verified
        log_chip = dialog.locator(".verification-log-chip").first
        log_chip.click()
        log_viewer = dialog.locator(".verification-log-viewer pre")
        log_viewer.wait_for(state="visible", timeout=10000)
        page.wait_for_function(
            """() => {
                const pre = document.querySelector(".verification-log-viewer pre");
                return pre && pre.textContent && pre.textContent.includes("HTTP 500");
            }""",
            timeout=10000,
        )
        log_text = log_viewer.inner_text()
        assert "POST /api/checkout returned HTTP 500" in log_text
        assert "sk-1234567890abcdefghijklmnop" not in log_text

        # 5. Expand L2 audit section & verify technical metadata
        l2_details.locator("summary").click()
        assert l2_details.evaluate("el => el.open") is True
        l2_text = l2_details.inner_text()
        assert "run-fail-1" in l2_text
        assert "rcpt-fail-002" in l2_text
        assert "sha256:manifest_fail_ddd444" in l2_text
        assert "sha256:spec_fail_ccc333" in l2_text
        assert "policy_plus_integrity" in l2_text

        # 6. Close fail modal via close button -> state returns cleanly
        dialog.locator(".verification-modal-close").click()
        dialog.wait_for(state="hidden", timeout=5000)

        # 7. Open PASS modal -> switch screenshots in lightbox -> close modal via Escape
        pass_card.locator(".zeus-open-evidence-bundle-btn").click()
        dialog.wait_for(state="visible", timeout=10000)
        assert dialog.get_attribute("data-verdict-light") == "pass"

        if capture_dir is not None:
            _set_theme(page, "light")
            page.screenshot(path=str(capture_dir / "trust2_l1_modal_pass_light.png"))
            _set_theme(page, "dark")
            page.screenshot(path=str(capture_dir / "trust2_l1_modal_pass_dark.png"))
            _set_theme(page, "light")

        dialog.locator(".verification-screenshot-tile").first.click()
        lightbox = dialog.locator('[data-lightbox-open="true"]')
        lightbox.wait_for(state="visible", timeout=5000)
        assert "1/2" in lightbox.inner_text()
        lightbox.locator(".verification-lightbox-next").click()
        assert "2/2" in lightbox.inner_text()
        lightbox.locator(".verification-lightbox-close").click()
        lightbox.wait_for(state="hidden", timeout=5000)

        page.keyboard.press("Escape")
        dialog.wait_for(state="hidden", timeout=5000)

        assert console_errors == [], f"Unexpected console errors: {console_errors}"
        assert bad_responses == [], f"Unexpected 4xx/5xx responses: {bad_responses}"
        context.close()
    finally:
        _stop_server(ctx)


def test_zeus_two_run_handoff_binding_and_multi_chapter_receipt_dedup(
    tmp_path: Path, browser: Any
) -> None:
    """Regression for Carbon R1 P1-1 & P1-2 against real FastAPI + Chromium.

    1. Two-run `handoff_hermes`: `dispatched_run_ids = [run_align (completed), run_impl (running)]`
       while `escalation.run_id == run_align` must bind to `run_impl` (live workers,
       `data-handoff-phase="executing"`, never falsely `completed`) and match `run_impl`'s receipt.
    2. Multi-chapter continuous view (`chapter1` + `chapter2` both referencing `shop-app`):
       `VerificationReceiptCard` for `run_impl` renders strictly ONCE (zero duplicates)
       and stays in place beneath the resolved escalation card once completed.
    """
    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        proj_root = tmp_path / "shop-repo"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = olympus_home / "projects" / "shop-app"
        proj_state_dir.mkdir(parents=True, exist_ok=True)

        global_store = GlobalStore(olympus_home / "global.db")
        project = ProjectRecord(
            project_id="proj-shop",
            slug="shop-app",
            name="Shop App",
            root_path=str(proj_root),
            state_dir=str(proj_state_dir),
            context_path=str(proj_state_dir / "context.md"),
        )
        global_store.create_project(project)

        proj_store = RunStore(proj_state_dir / "olympus.db")
        run_align = "run-align-stage1"
        run_impl = "run-impl-stage2"
        proj_store.create_run(
            run_id=run_align,
            title="Stage 1 Alignment",
            workflow_name="spec_deliberate",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(run_align, RunStatus.COMPLETED)

        proj_store.create_run(
            run_id=run_impl,
            title="Stage 2 Hermes Implementation",
            workflow_name="full_sdlc_tdd",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(run_impl, RunStatus.RUNNING)
        proj_store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-two-run-1",
                thread_id="hth-shop-2",
                run_id=run_impl,
                title="实现双 Run 联调模块",
                worker_role="builder",
                status="running",
                steps_taken=3,
                last_action="Running integration suite",
            )
        )

        # Seed real verification receipt for run_impl
        vault = HoldoutVault("shop-app", olympus_home=olympus_home)
        vault.ensure_layout()
        art_dir = vault.run_artifacts_dir(run_impl) / "round_1"
        art_dir.mkdir(parents=True, exist_ok=True)
        shot_impl = art_dir / "impl_pass.png"
        shot_impl.write_bytes(_make_valid_png(320, 180, accent_rgb=(36, 174, 118)))
        receipt_impl, _ = validate_and_normalize_receipt(
            VerificationReceipt(
                receipt_id="rcpt-two-run-impl",
                run_id=run_impl,
                project_slug="shop-app",
                round_index=1,
                max_rounds=2,
                risk_tier="standard",
                acceptance_spec_hash="sha256:spec_two_run",
                holdout_manifest_hash="sha256:man_two_run",
                isolation_level="os_bwrap",
                items=[
                    VerificationItemResult(
                        item_id="acc-two-1",
                        source="acceptance_spec",
                        title="双 Run 交棒实现实机通过",
                        status="passed",
                        evidence_ref=str(shot_impl.resolve()),
                        observed="Verified live implementation run",
                    )
                ],
                findings=[],
                artifact_paths=[str(shot_impl.resolve())],
                summary="实现 Run 独立验货已实跑通过。",
                created_at=datetime(2026, 12, 27, 11, 0, 0, tzinfo=UTC),
                duration_ms=3200,
            ),
            existing_artifact_paths=[str(shot_impl.resolve())],
        )
        vault.save_receipt(receipt_impl)

        # Create two continuous chapters both referencing shop-app
        ch1 = global_store.get_or_create_zeus_thread(
            thread_id="zeus-ch1-earlier",
            title="Earlier Shop Context",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=ch1.thread_id,
            role="user",
            content="第一章节：讨论 shop-app 背景。",
            project_id=project.project_id,
            project_slug=project.slug,
        )

        ch2 = global_store.get_or_create_zeus_thread(
            thread_id="zeus-ch2-current",
            title="Current Shop Delivery",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=ch2.thread_id,
            role="user",
            content="第二章节：确认交棒并验收 shop-app。",
            project_id=project.project_id,
            project_slug=project.slug,
        )

        del_two_run = DelegationRecord(
            delegation_id="del-two-run-001",
            zeus_thread_id=ch2.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Two-run handoff and verification",
            status="running",
            dispatched_run_ids=[run_align, run_impl],
            summary="已冻结验货单，Hermes 正在编排实现",
        )
        global_store.create_delegation(del_two_run)
        global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-two-run-001",
                delegation_id=del_two_run.delegation_id,
                zeus_thread_id=ch2.thread_id,
                run_id=run_align,
                project_id=project.project_id,
                scope="user_inbox",
                category="approval",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                status="user_resolved",
                question_summary="确认验货单并交棒给 Hermes",
                ruling_payload={
                    "selected_option_id": "handoff_hermes",
                    "post_approve_action": "handoff_hermes",
                },
            )
        )

        context = browser.new_context(viewport={"width": 1360, "height": 900})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)

        # Open root Zeus continuous timeline (loads both ch1 and ch2)
        page.goto(f"{ctx['url']}/#/zeus", wait_until="domcontentloaded")

        # 1. Verify two-run handoff binds to run_impl (executing + live worker), NOT completed align
        handoff_card = page.locator(
            '.zeus-handoff-execution-card[data-delegation-id="del-two-run-001"]'
        )
        handoff_card.wait_for(state="visible", timeout=15000)
        handoff_card.locator(".zeus-handoff-workers").wait_for(state="visible", timeout=15000)
        assert handoff_card.get_attribute("data-handoff-phase") == "executing"
        assert "实现双 Run 联调模块" in handoff_card.inner_text()
        assert "交货阶段完成" not in handoff_card.inner_text()

        # 2. Verify receipt renders strictly ONCE across multi-chapter DOM (no dup in ch1!)
        all_rcpt_cards = page.locator(
            '.zeus-verification-receipt-card[data-receipt-id="rcpt-two-run-impl"]'
        )
        all_rcpt_cards.first.wait_for(state="visible", timeout=15000)
        assert all_rcpt_cards.count() == 1, (
            f"Expected exactly 1 receipt card across chapters, got {all_rcpt_cards.count()}"
        )

        # And verify it sits inside the resolved escalation's container in ch2, not ch1
        ch1_section = page.locator('section[data-chapter-id="zeus-ch1-earlier"]')
        assert ch1_section.locator(".zeus-verification-receipt-card").count() == 0

        ch2_section = page.locator('section[data-chapter-id="zeus-ch2-current"]')
        esc_container = ch2_section.locator(
            'div:has(> [data-escalation-id="esc-two-run-001"])'
        )
        assert (
            esc_container.locator(
                '.zeus-verification-receipt-card[data-receipt-id="rcpt-two-run-impl"]'
            ).count()
            == 1
        )

        assert console_errors == [], f"Unexpected console errors: {console_errors}"
        assert bad_responses == [], f"Unexpected 4xx/5xx responses: {bad_responses}"
        context.close()
    finally:
        _stop_server(ctx)


def test_zeus_handoff_orch_live_binding_and_one_click_detail_jump(
    tmp_path: Path, browser: Any
) -> None:
    """Real FastAPI + Chromium E2E: bind live orch-* run without global.db entry,
    render live hermes_workers, click '查看编排详情' to open Ariadne run detail,
    and verify browser Back returns cleanly to Zeus with 0 console/network errors."""
    ctx = _start_server(tmp_path)
    try:
        global_store = GlobalStore(ctx["olympus_home"] / "global.db")
        proj_root = tmp_path / "blacknote-v2"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = ctx["olympus_home"] / "projects" / "blacknote-v2" / "state"
        proj_state_dir.mkdir(parents=True, exist_ok=True)

        project = ProjectRecord(
            project_id="proj-blacknote-v2",
            slug="blacknote-v2",
            name="blacknote-v2",
            root_path=str(proj_root),
            state_dir=str(proj_state_dir),
            context_path=str(ctx["olympus_home"] / "context" / "projects" / "blacknote-v2.md"),
        )
        global_store.create_project(project)

        hermes_tid = "hermes-df79097094ab"
        stage1_run_id = "run-f37cac33001a"
        orch_run_id = "orch-bde3c50b17e9"

        proj_store = RunStore(proj_state_dir / "olympus.db")
        proj_store.create_run(
            run_id=stage1_run_id,
            title="Blacknote v2 Stage-1 Align",
            workflow_name="four_agent_deliberation",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(stage1_run_id, RunStatus.COMPLETED)

        proj_store.create_run(
            run_id=orch_run_id,
            title=f"Hermes orchestration ({hermes_tid})",
            workflow_name="hermes_orchestrator",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(orch_run_id, RunStatus.RUNNING)
        proj_store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-bn-01",
                thread_id=hermes_tid,
                run_id=orch_run_id,
                title="后端笔记索引与双向链 API",
                worker_role="builder",
                status="running",
                driver_name="pi",
                steps_taken=6,
            )
        )
        proj_store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-bn-02",
                thread_id=hermes_tid,
                run_id=orch_run_id,
                title="现有存储结构与路由盘点",
                worker_role="explorer",
                status="completed",
                driver_name="pi",
                steps_taken=3,
            )
        )

        thread = global_store.get_or_create_zeus_thread(
            thread_id="zeus-blacknote-live",
            title="Blacknote v2 Delivery",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="确认验货单，交棒给 Hermes 开始实现 blacknote-v2。",
            project_id=project.project_id,
            project_slug=project.slug,
        )

        # Intentionally persist ONLY stage1_run_id in global.db (reproducing live mid-handoff)
        delegation = DelegationRecord(
            delegation_id="del-blacknote-orch-001",
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Implement Blacknote v2",
            status="running",
            target_hermes_thread_id=hermes_tid,
            dispatched_run_ids=[stage1_run_id],
            summary="已冻结验货单，Hermes 正在编排实现",
        )
        global_store.create_delegation(delegation)
        global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-blacknote-orch-001",
                delegation_id=delegation.delegation_id,
                zeus_thread_id=thread.thread_id,
                run_id=stage1_run_id,
                project_id=project.project_id,
                hermes_thread_id=hermes_tid,
                scope="user_inbox",
                category="approval",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                status="user_resolved",
                question_summary="确认 blacknote-v2 验货单并交棒给 Hermes",
                ruling_payload={
                    "selected_option_id": "handoff_hermes",
                    "post_approve_action": "handoff_hermes",
                },
            )
        )

        context = browser.new_context(viewport={"width": 1360, "height": 900})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)

        page.goto(
            f"{ctx['url']}/threads/{thread.thread_id}?lang=zh",
            wait_until="domcontentloaded",
        )

        handoff_card = page.locator(
            '.zeus-handoff-execution-card[data-delegation-id="del-blacknote-orch-001"]'
        )
        handoff_card.wait_for(state="visible", timeout=15000)

        # 1. Live orch-* binding surfaces real hermes_workers (not empty fallback copy)
        handoff_card.locator(".zeus-handoff-workers").wait_for(state="visible", timeout=15000)
        card_text = handoff_card.inner_text()
        assert "后端笔记索引与双向链 API" in card_text
        assert "现有存储结构与路由盘点" in card_text
        assert "正在等待 Hermes 派发子执行单元" not in card_text

        # 2. One-click detail button targets orch-* run and renders cleanly without wrapping
        jump_btn = handoff_card.locator(".zeus-handoff-open-detail")
        jump_btn.wait_for(state="visible", timeout=10000)
        assert jump_btn.get_attribute("data-target-kind") == "run"
        assert jump_btn.get_attribute("data-target-run-id") == orch_run_id
        assert "查看编排详情" in jump_btn.inner_text()

        # 3. Click button -> navigates to /runs/<orch_run_id>/topology and loads Hermes workers
        jump_btn.click()
        page.wait_for_url(f"**/runs/{orch_run_id}/**", timeout=15000)
        page.locator("text=后端笔记索引与双向链 API").first.wait_for(
            state="visible", timeout=15000
        )

        # 4. Browser Back returns cleanly to Zeus conversation with handoff card visible
        page.go_back(wait_until="domcontentloaded")
        page.wait_for_url(f"**/threads/{thread.thread_id}**", timeout=15000)
        handoff_card.wait_for(state="visible", timeout=15000)

        # 5. Narrow viewport sanity check: button remains clickable and inside viewport
        page.set_viewport_size({"width": 420, "height": 840})
        jump_btn.wait_for(state="visible", timeout=10000)
        box = jump_btn.bounding_box()
        assert box is not None
        assert box["x"] >= 0 and (box["x"] + box["width"]) <= 420
        assert box["height"] <= 40

        assert console_errors == [], f"Unexpected console errors: {console_errors}"
        assert bad_responses == [], f"Unexpected 4xx/5xx responses: {bad_responses}"
        context.close()
    finally:
        _stop_server(ctx)


def test_direct_dispatch_worker_scoping_copy_and_ruling_l0_hierarchy(
    tmp_path: Path, browser: Any
) -> None:
    """Real FastAPI + Chromium E2E across light & dark themes verifying:
    1. Shared orch-* direct-dispatch card scopes out 22 earlier-round historical workers,
       displays only the 2 current-round workers with exact counts + subtle collapsed hint,
       and uses direct-dispatch copy (never frozen-spec handoff copy).
    2. True frozen-spec handoff (`handoff_hermes`) card preserves frozen-spec copy & stepper.
    3. 3-column EscalationRulingCard hides raw machine option_id badges at L0 (no
       `adjust_acceptance_and_retry` line-wrap overflow) while keeping `data-option-id`.
    """
    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        global_store = GlobalStore(olympus_home / "global.db")
        proj_root = tmp_path / "blacknote-v2"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = olympus_home / "projects" / "blacknote-v2" / "state"
        proj_state_dir.mkdir(parents=True, exist_ok=True)

        project = ProjectRecord(
            project_id="proj-blacknote-v2-qa",
            slug="blacknote-v2",
            name="blacknote-v2",
            root_path=str(proj_root),
            state_dir=str(proj_state_dir),
            context_path=str(olympus_home / "context" / "projects" / "blacknote-v2.md"),
        )
        global_store.create_project(project)
        proj_store = RunStore(proj_state_dir / "olympus.db")
        hermes_tid = "hermes-bn-shared"
        shared_orch_run_id = "orch-bn-shared-001"
        spec_stage1_run_id = "run-bn-spec-align-001"
        spec_impl_run_id = "run-bn-spec-impl-001"

        now = datetime.now(UTC)
        seven_hours_ago = now - timedelta(hours=7)

        # Shared orch-* run containing 22 historical workers + 2 current-round workers.
        proj_store.create_run(
            run_id=shared_orch_run_id,
            title=f"Hermes orchestration ({hermes_tid})",
            workflow_name="hermes_orchestrator",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(shared_orch_run_id, RunStatus.RUNNING)

        for idx in range(22):
            hist_status = (
                "completed" if idx < 17 else ("failed" if idx < 20 else "cancelled")
            )
            hist_created = seven_hours_ago + timedelta(minutes=idx)
            proj_store.create_hermes_worker(
                WorkerRecord(
                    worker_id=f"wrk-hist-{idx + 1:02d}",
                    thread_id=hermes_tid,
                    run_id=shared_orch_run_id,
                    title=f"历史轮次任务 #{idx + 1}",
                    worker_role="builder",
                    status=hist_status,  # type: ignore[arg-type]
                    driver_name="pi",
                    steps_taken=4,
                    created_at=hist_created,
                    updated_at=hist_created + timedelta(seconds=45),
                    finished_at=hist_created + timedelta(seconds=45),
                )
            )

        proj_store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-perf-cur-01",
                thread_id=hermes_tid,
                run_id=shared_orch_run_id,
                delegation_id="del-direct-perf-001",
                title="后端 SQLite 索引与慢查询剖析",
                worker_role="builder",
                status="running",
                driver_name="pi",
                steps_taken=3,
                last_action="分析 /api/notes p95 查询计划",
                created_at=now - timedelta(seconds=20),
                updated_at=now - timedelta(seconds=2),
            )
        )
        proj_store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-perf-cur-02",
                thread_id=hermes_tid,
                run_id=shared_orch_run_id,
                delegation_id="del-direct-perf-001",
                title="响应缓存与连接池基准对比",
                worker_role="explorer",
                status="completed",
                driver_name="pi",
                steps_taken=4,
                final_summary="定位 2 处 N+1 查询瓶颈",
                created_at=now - timedelta(seconds=25),
                updated_at=now - timedelta(seconds=5),
                finished_at=now - timedelta(seconds=5),
            )
        )

        # True Stage-1 spec handoff runs.
        proj_store.create_run(
            run_id=spec_stage1_run_id,
            title="Blacknote Spec Align",
            workflow_name="four_agent_deliberation",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(spec_stage1_run_id, RunStatus.COMPLETED)
        proj_store.create_run(
            run_id=spec_impl_run_id,
            title="Blacknote Spec Impl",
            workflow_name="repo_fast_patch",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(spec_impl_run_id, RunStatus.RUNNING)

        thread = global_store.get_or_create_zeus_thread(
            thread_id="zeus-issue-587-qa",
            title="Blacknote v2 Perf & Ruling QA",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="直接帮我排查并优化 blacknote-v2 后端查询性能。",
            project_id=project.project_id,
            project_slug=project.slug,
        )

        # Scenario 1: Direct dispatch sharing orch-* with 22 older historical workers.
        direct_del = DelegationRecord(
            delegation_id="del-direct-perf-001",
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="优化 blacknote-v2 后端查询性能",
            status="running",
            target_hermes_thread_id=hermes_tid,
            dispatched_run_ids=[shared_orch_run_id],
            summary="",
            created_at=now - timedelta(seconds=30),
            updated_at=now - timedelta(seconds=2),
        )
        global_store.create_delegation(direct_del)

        # Scenario 2: True frozen-spec handoff (handoff_hermes escalation).
        spec_del = DelegationRecord(
            delegation_id="del-spec-handoff-001",
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="按已冻结验货单交付导出功能",
            status="running",
            target_hermes_thread_id="hermes-spec-thread",
            dispatched_run_ids=[spec_stage1_run_id, spec_impl_run_id],
            summary="已冻结验货单，Hermes 正在编排实现",
            created_at=now - timedelta(seconds=28),
            updated_at=now - timedelta(seconds=4),
        )
        global_store.create_delegation(spec_del)
        global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-spec-handoff-001",
                delegation_id=spec_del.delegation_id,
                zeus_thread_id=thread.thread_id,
                run_id=spec_stage1_run_id,
                project_id=project.project_id,
                hermes_thread_id="hermes-spec-thread",
                scope="user_inbox",
                category="approval",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                status="user_resolved",
                question_summary="确认导出功能验货单并交棒给 Hermes",
                ruling_payload={
                    "selected_option_id": "handoff_hermes",
                    "post_approve_action": "handoff_hermes",
                },
            )
        )

        # Scenario 3: 3-column awaiting_user escalation with long machine option_ids.
        global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-ruling-3col-001",
                delegation_id=direct_del.delegation_id,
                zeus_thread_id=thread.thread_id,
                run_id=shared_orch_run_id,
                project_id=project.project_id,
                hermes_thread_id=hermes_tid,
                scope="user_inbox",
                category="decision",
                status="awaiting_user",
                question_summary="压测发现缓存穿透触发阈值告警，请选择下一步处理策略",
                recommended_option_id="investigate_and_fix",
                options=[
                    SymmetricOption(
                        option_id="investigate_and_fix",
                        label="排查根因并定向修复",
                        summary="由 Hermes 定位 SQL 热点与索引缺失并提交定点修复后复验。",
                        failure_cost="额外消耗 1 轮实现与基准验证时间。",
                    ),
                    SymmetricOption(
                        option_id="adjust_acceptance_and_retry",
                        label="调整验收阈值并重试",
                        summary="结合当前硬件吞吐上限校准延迟阈值，保留现有实现继续复跑。",
                        failure_cost="可能放宽尾延迟目标，需在发布说明中明确标注。",
                    ),
                    SymmetricOption(
                        option_id="pause_and_keep_state",
                        label="暂停并保留当前状态",
                        summary="不修改代码或阈值，保留现场日志与快照等待人工介入。",
                        failure_cost="当前优化任务保持挂起，不会自动推进交付。",
                        is_do_nothing_baseline=True,
                    ),
                ],
            )
        )

        capture_dir_raw = os.environ.get("OLYMPUS_CAPTURE_DIR", "").strip()
        capture_dir = Path(capture_dir_raw) if capture_dir_raw else None
        if capture_dir is not None:
            capture_dir.mkdir(parents=True, exist_ok=True)

        for theme in ("light", "dark"):
            context = browser.new_context(viewport={"width": 1360, "height": 960})
            page = context.new_page()
            console_errors, bad_responses = _attach_error_collectors(page)

            page.add_init_script(
                f"window.localStorage.setItem('olympus-theme', '{theme}');"
            )
            page.goto(
                f"{ctx['url']}/threads/{thread.thread_id}?lang=zh",
                wait_until="domcontentloaded",
            )

            # Assert 1: Direct dispatch card scopes to 2 current workers and uses direct copy.
            direct_card = page.locator(
                '.zeus-handoff-execution-card[data-delegation-id="del-direct-perf-001"]'
            )
            direct_card.wait_for(state="visible", timeout=15000)
            direct_card.locator(".zeus-handoff-workers").wait_for(
                state="visible", timeout=15000
            )
            assert direct_card.get_attribute("data-spec-handoff") == "false"
            assert direct_card.get_attribute("data-hidden-historical-workers") == "22"
            assert direct_card.locator(".zeus-handoff-worker-row").count() == 2
            assert direct_card.locator(".zeus-handoff-stepper").count() == 0

            direct_text = direct_card.inner_text()
            assert "共 2 个执行单元" in direct_text
            assert "1 运行中 · 1 已完成" in direct_text
            assert "后端 SQLite 索引与慢查询剖析" in direct_text
            assert "响应缓存与连接池基准对比" in direct_text
            assert "历史轮次任务 #1" not in direct_text
            assert "Hermes 正在编排执行" in direct_text
            assert "正在按当前指令拆解并派发执行单元" in direct_text
            assert "已冻结验货单" not in direct_text
            assert "已确认验货单" not in direct_text

            hist_hint = direct_card.locator(".zeus-handoff-historical-hint")
            hist_hint.wait_for(state="visible", timeout=10000)
            assert "已收起更早轮次的 22 个历史单元" in hist_hint.inner_text()

            # Assert 2: True frozen-spec handoff card retains spec copy & 3-step stepper.
            spec_card = page.locator(
                '.zeus-handoff-execution-card[data-delegation-id="del-spec-handoff-001"]'
            )
            spec_card.wait_for(state="visible", timeout=15000)
            assert spec_card.get_attribute("data-spec-handoff") == "true"
            assert spec_card.locator(".zeus-handoff-stepper").count() == 1
            spec_text = spec_card.inner_text()
            assert "已交棒 Hermes" in spec_text
            assert "已确认验货单并交棒给 Hermes 开始实现" in spec_text

            # Assert 3: 3-column EscalationRulingCard shows human labels and hides raw option_ids.
            opt_cards = page.locator(".esc-option-card")
            opt_cards.first.wait_for(state="visible", timeout=15000)
            assert opt_cards.count() == 3

            for raw_id, human_label in (
                ("investigate_and_fix", "排查根因并定向修复"),
                ("adjust_acceptance_and_retry", "调整验收阈值并重试"),
                ("pause_and_keep_state", "暂停并保留当前状态"),
            ):
                card = page.locator(f'.esc-option-card[data-option-id="{raw_id}"]')
                card.wait_for(state="visible", timeout=10000)
                text = card.inner_text()
                assert human_label in text
                assert raw_id not in text, (
                    f"Raw machine option_id {raw_id!r} must not render in L0 card: {text!r}"
                )
                overflow = card.evaluate("el => el.scrollWidth > el.clientWidth + 1")
                assert not overflow, f"Option card {raw_id} overflowed horizontally"

            if capture_dir is not None:
                page.screenshot(
                    path=str(capture_dir / f"issue-587-{theme}-full.png"),
                    full_page=True,
                )
                direct_card.scroll_into_view_if_needed()
                direct_card.screenshot(
                    path=str(capture_dir / f"issue-587-{theme}-direct-card.png"),
                )
                # Also verify narrow viewport has no overflow on the 3-column ruling card.
                page.set_viewport_size({"width": 768, "height": 900})
                for raw_id in (
                    "investigate_and_fix",
                    "adjust_acceptance_and_retry",
                    "pause_and_keep_state",
                ):
                    card = page.locator(f'.esc-option-card[data-option-id="{raw_id}"]')
                    card.wait_for(state="visible", timeout=10000)
                    assert not card.evaluate("el => el.scrollWidth > el.clientWidth + 1")

            assert console_errors == [], f"[{theme}] Unexpected console errors: {console_errors}"
            assert bad_responses == [], f"[{theme}] Unexpected 4xx/5xx responses: {bad_responses}"
            context.close()
    finally:
        _stop_server(ctx)


def test_wave1b_l0_checklist_delivery_promotion_and_three_surface_status_alignment(
    tmp_path: Path, browser: Any
) -> None:
    """Real FastAPI + Chromium E2E for Wave 1B across light & dark themes.

    1. L0 VerificationReceiptCard exposes per-criterion checklist on first screen
       (6 rows visible by default, inline expand-all to 10 rows, L1 modal opens cleanly).
    2. When a newer Zeus delivery assistant message exists after an older resolved ruling,
       the L0 receipt promotes to the chapter bottom delivery slot (`delivery-turn`)
       with strictly 1 render (never buried under the old ruling card, zero duplicates).
    3. Three-surface status unification: Zeus top bar reflects active project runs, and
       Run Detail top badge shows `运行中` (never stale `已创建`) when STAGE 04 is active.
    """
    capture_dir_raw = os.environ.get("OLYMPUS_WAVE1B_CAPTURE_DIR", "").strip()
    capture_dir = Path(capture_dir_raw) if capture_dir_raw else None
    if capture_dir is not None:
        capture_dir.mkdir(parents=True, exist_ok=True)

    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        proj_root = tmp_path / "wave1b-repo"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = olympus_home / "projects" / "wave1b-app"
        proj_state_dir.mkdir(parents=True, exist_ok=True)

        global_store = GlobalStore(olympus_home / "global.db")
        project = ProjectRecord(
            project_id="proj-wave1b",
            slug="wave1b-app",
            name="Wave1B App",
            root_path=str(proj_root),
            state_dir=str(proj_state_dir),
            context_path=str(proj_state_dir / "context.md"),
        )
        global_store.create_project(project)

        proj_store = RunStore(proj_state_dir / "olympus.db")
        # 1. Completed delivery run with 10 verification criteria (8 acceptance + 2 holdout)
        run_delivered = "run-wave1b-delivered"
        proj_store.create_run(
            run_id=run_delivered,
            title="Wave1B Checkout Delivery",
            workflow_name="full_sdlc_tdd",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(run_delivered, RunStatus.COMPLETED)

        # 2. Live STAGE 04 run whose DB row stayed `created` while `execute` node started
        run_stage04 = "run-wave1b-stage04"
        proj_store.create_run(
            run_id=run_stage04,
            title="Wave1B Live Stage 04 Run",
            workflow_name="full_sdlc_tdd",
            workspace_root=str(proj_root),
        )
        proj_store.append_event(
            run_id=run_stage04,
            stage="graph",
            event_type="graph.node_started",
            actor="workflow_engine",
            payload={"node": "execute", "kind": "orchestrate"},
        )

        # Seed verification receipt with 10 criteria + real screenshots & redacted log
        vault = HoldoutVault("wave1b-app", olympus_home=olympus_home)
        vault.ensure_layout()
        art_dir = vault.run_artifacts_dir(run_delivered) / "round_1"
        art_dir.mkdir(parents=True, exist_ok=True)
        shot_desktop = art_dir / "req-01-desktop.png"
        shot_desktop.write_bytes(_make_valid_png(480, 280, accent_rgb=(36, 174, 118)))
        shot_mobile = art_dir / "req-02-mobile.png"
        shot_mobile.write_bytes(_make_valid_png(360, 240, accent_rgb=(56, 130, 246)))
        log_file = art_dir / "verifier.log"
        log_file.write_text("REQ-01..REQ-08 PASS\nHOLD-01..HOLD-02 PASS\n", encoding="utf-8")

        criteria_items: list[VerificationItemResult] = [
            VerificationItemResult(
                item_id=f"REQ-0{i}",
                source="acceptance_spec",
                title=f"核心验收项 #{i}：业务流程闭环通过",
                status="passed",
                evidence_ref=str(shot_desktop.resolve() if i == 1 else log_file.resolve()),
                observed=f"Chromium 实测通过 · HTTP 200 (#{i})",
            )
            for i in range(1, 9)
        ] + [
            VerificationItemResult(
                item_id="HOLD-01",
                source="holdout",
                title="隐蔽保底项：刷新后数据持久不丢失",
                status="passed",
                evidence_ref=str(shot_mobile.resolve()),
                observed="Reload 持久化实测通过",
            ),
            VerificationItemResult(
                item_id="HOLD-02",
                source="holdout",
                title="隐蔽保底项：错误输入安全拦截",
                status="passed",
                evidence_ref=str(log_file.resolve()),
                observed="422 校验拦截通过",
            ),
        ]

        receipt, _ = validate_and_normalize_receipt(
            VerificationReceipt(
                receipt_id="rcpt-wave1b-10-items",
                run_id=run_delivered,
                project_slug="wave1b-app",
                round_index=1,
                max_rounds=2,
                risk_tier="full",
                acceptance_spec_hash="sha256:spec_wave1b",
                holdout_manifest_hash="sha256:man_wave1b",
                isolation_level="os_bwrap",
                items=criteria_items,
                findings=[],
                artifact_paths=[
                    str(shot_desktop.resolve()),
                    str(shot_mobile.resolve()),
                    str(log_file.resolve()),
                ],
                summary=(
                    "全部 8 条需求验收项与 2 条隐蔽保底项已实机通过，"
                    "附 2 张实机截图与脱敏日志。"
                ),
                created_at=datetime(2026, 12, 27, 14, 15, 0, tzinfo=UTC),
                duration_ms=4200,
            ),
            existing_artifact_paths=[
                str(shot_desktop.resolve()),
                str(shot_mobile.resolve()),
                str(log_file.resolve()),
            ],
        )
        vault.save_receipt(receipt)

        # Seed chapter where resolved escalation is EARLIER than Zeus's delivery reply
        thread = global_store.get_or_create_zeus_thread(
            thread_id="zeus-wave1b-main",
            title="Wave1B 验货可见性对话",
            pinned=True,
        )
        t_start = datetime.now(UTC) - timedelta(minutes=15)
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="请按冻结验货单完成 wave1b-app 交付并附实机验货证据。",
            project_id=project.project_id,
            project_slug=project.slug,
        )
        delegation = DelegationRecord(
            delegation_id="del-wave1b-001",
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Deliver wave1b-app with full verification",
            status="completed",
            dispatched_run_ids=[run_delivered],
            summary="已交付并通过独立验货",
            created_at=(t_start + timedelta(minutes=1)).isoformat(),
            updated_at=(t_start + timedelta(minutes=12)).isoformat(),
        )
        global_store.create_delegation(delegation)
        global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-wave1b-old-ruling",
                delegation_id=delegation.delegation_id,
                zeus_thread_id=thread.thread_id,
                run_id=run_delivered,
                project_id=project.project_id,
                scope="user_inbox",
                category="approval",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                status="user_resolved",
                question_summary="确认冻结验货单并交棒 Hermes 实现",
                ruling_payload={
                    "selected_option_id": "handoff_hermes",
                    "post_approve_action": "handoff_hermes",
                },
                created_at=(t_start + timedelta(minutes=1)).isoformat(),
                updated_at=(t_start + timedelta(minutes=2)).isoformat(),
            )
        )
        # Newer assistant delivery reply AFTER the older ruling
        global_store.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="已完成 wave1b-app 全部实现与独立验货，下方为本次交货验货卡与逐条实测结果。",
            project_id=project.project_id,
            project_slug=project.slug,
        )

        for theme in ("light", "dark"):
            context = browser.new_context(viewport={"width": 1440, "height": 920})
            page = context.new_page()
            page.add_init_script(
                f"window.localStorage.setItem('olympus-theme', {theme!r});"
                "window.localStorage.setItem('olympus-locale', 'zh');"
            )
            console_errors, bad_responses = _attach_error_collectors(page)
            page_errors: list[str] = []
            page.on(
                "pageerror",
                lambda err, _errs=page_errors: _errs.append(str(err)),
            )

            page.goto(f"{ctx['url']}/#/zeus", wait_until="domcontentloaded")

            # 1. Verify receipt promoted to latest delivery slot at chapter bottom (strictly once)
            all_cards = page.locator(
                '.zeus-verification-receipt-card[data-receipt-id="rcpt-wave1b-10-items"]'
            )
            all_cards.first.wait_for(state="visible", timeout=15000)
            assert all_cards.count() == 1

            old_esc_container = page.locator(
                'div:has(> [data-escalation-id="esc-wave1b-old-ruling"])'
            )
            assert old_esc_container.locator(".zeus-verification-receipt-card").count() == 0

            delivery_slot = page.locator('[data-receipt-slot="delivery-turn"]')
            delivery_slot.wait_for(state="visible", timeout=10000)
            assert (
                delivery_slot.locator(
                    '.zeus-verification-receipt-card[data-receipt-id="rcpt-wave1b-10-items"]'
                ).count()
                == 1
            )

            # 2. Verify L0 first-screen checklist (6 default -> expand to 10)
            checklist = all_cards.first.locator('[data-testid="receipt-criterion-checklist"]')
            checklist.wait_for(state="visible", timeout=10000)
            rows = checklist.locator(".zeus-receipt-criterion-row")
            assert rows.count() == 6
            assert "REQ-01" in checklist.inner_text()
            assert "REQ-06" in checklist.inner_text()
            assert "HOLD-02" not in checklist.inner_text()

            if capture_dir is not None:
                all_cards.first.scroll_into_view_if_needed()
                page.screenshot(
                    path=str(capture_dir / f"01-zeus-l0-default-{theme}.png"),
                    full_page=False,
                )

            toggle_btn = checklist.locator(".zeus-receipt-criteria-toggle")
            toggle_btn.wait_for(state="visible", timeout=10000)
            assert "展开全部 10 条" in toggle_btn.inner_text()
            toggle_btn.click()
            assert rows.count() == 10
            assert "REQ-08" in checklist.inner_text()
            assert "HOLD-02" in checklist.inner_text()
            assert "收起至前 6 条" in toggle_btn.inner_text()

            if capture_dir is not None:
                all_cards.first.scroll_into_view_if_needed()
                page.screenshot(
                    path=str(capture_dir / f"02-zeus-l0-expanded-{theme}.png"),
                    full_page=False,
                )

            # 3. Verify Zeus top bar reflects unified active count (1 active STAGE 04 run!)
            top_status_btn = page.locator("header button", has_text="项推进中").first
            top_status_btn.wait_for(state="visible", timeout=10000)
            assert "1 项推进中" in top_status_btn.inner_text()

            # 4. Verify L1 evidence modal opens cleanly with real screenshots
            all_cards.first.locator(".zeus-open-evidence-bundle-btn").click()
            modal = page.locator("dialog#verification-evidence-dialog")
            modal.wait_for(state="visible", timeout=10000)
            assert modal.evaluate("el => el.open") is True
            first_img = modal.locator("img").first
            first_img.wait_for(state="visible", timeout=10000)
            assert first_img.evaluate("img => img.complete && img.naturalWidth > 0") is True

            if capture_dir is not None:
                page.screenshot(
                    path=str(capture_dir / f"03-zeus-l1-modal-{theme}.png"),
                    full_page=False,
                )

            modal.locator(".verification-modal-close").click()
            modal.wait_for(state="hidden", timeout=10000)

            # 5. Navigate to Run Detail -> verify top badge is `运行中`, NOT `已创建`
            page.goto(f"{ctx['url']}/runs/{run_stage04}", wait_until="domcontentloaded")
            kicker = page.locator("#run-kicker")
            kicker.wait_for(state="visible", timeout=15000)
            page.wait_for_function(
                "() => (document.getElementById('run-kicker')?.textContent || '')"
                ".includes('运行中')",
                timeout=15000,
            )
            kicker_text = kicker.inner_text()
            assert "运行中" in kicker_text
            assert "已创建" not in kicker_text
            assert (
                page.locator('#stage-pipeline [data-stage-id="execute"]').get_attribute(
                    "data-status"
                )
                == "active"
            )

            if capture_dir is not None:
                page.screenshot(
                    path=str(capture_dir / f"04-run-detail-stage04-{theme}.png"),
                    full_page=False,
                )

            assert console_errors == [], f"[{theme}] Unexpected console errors: {console_errors}"
            assert page_errors == [], f"[{theme}] Unexpected page errors: {page_errors}"
            assert bad_responses == [], f"[{theme}] Unexpected 4xx/5xx responses: {bad_responses}"
            context.close()
    finally:
        _stop_server(ctx)

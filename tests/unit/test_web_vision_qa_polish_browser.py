"""Playwright E2E tests for Vision QA UI Polish (Issue #559: DEF-003, DEF-004, DEF-005).

Verifies:
1. DEF-003: Zeus handoff card reconciles Cancelled worker counts with total workers
   and highlights the Independent Verification step whenever a round receipt exists
   (including Round 2 rework after Round 1 verification).
2. DEF-004: L1 Verification Evidence Modal resets `scrollTop === 0` on tab switch
   and renders inline Markdown (`**bold**` and `` `code` ``) with zero raw `**` or
   backticks across summary, findings, reproduction steps, and fix suggestions.
3. DEF-005: Hermes orchestration detail page renders a live Hermes-native stage
   strip instead of 5 unstarted SDLC clocks, deduplicates repeated `worker_id`
   badges on worker cards, and localizes worker completion summaries cleanly in
   EN (`ops completed (11 steps)`) and ZH (`ops 已完成 (11 步)`).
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
    DelegationRecord,
    ProjectRecord,
    RunMode,
    RunStatus,
    WorkerRecord,
    utc_now,
)
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    EscalationPacket,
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
    page.wait_for_timeout(120)


def test_zeus_handoff_cancelled_reconciliation_and_l1_modal_scroll_markdown(
    tmp_path: Path, browser: Any
) -> None:
    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        proj_root = tmp_path / "blacknote-repo"
        proj_root.mkdir(parents=True, exist_ok=True)
        proj_state_dir = olympus_home / "projects" / "blacknote-v2"
        proj_state_dir.mkdir(parents=True, exist_ok=True)

        global_store = GlobalStore(olympus_home / "global.db")
        project = ProjectRecord(
            project_id="proj-blacknote",
            slug="blacknote-v2",
            name="BlackNote v2",
            root_path=str(proj_root),
            state_dir=str(proj_state_dir),
            context_path=str(proj_state_dir / "context.md"),
        )
        global_store.create_project(project)

        proj_store = RunStore(proj_state_dir / "olympus.db")
        run_id = "orch-blacknote-r2"
        proj_store.create_run(
            run_id=run_id,
            title="Hermes orchestration (hermes-blacknote-r2)",
            mode=RunMode.EXECUTION,
            workflow_name="hermes_orchestrator",
            workspace_root=str(proj_root),
        )
        proj_store.set_run_status(
            run_id,
            RunStatus.RUNNING,
            actor="hermes",
            stage="hermes_orchestrator",
        )
        now = utc_now()
        seeded_workers = [
            ("wrk-run-1", "builder", "running", "Round 2 fix editor sync", ""),
            ("wrk-done-1", "builder", "completed", "Notes API ready", ""),
            ("wrk-done-2", "ops", "completed", "Health probe passed", ""),
            ("wrk-fail-1", "ops", "failed", "Port check failed", "Port 4173 refused"),
            ("wrk-cancel-1", "builder", "cancelled", "Superseded draft 1", "Superseded by Round 2"),
            ("wrk-cancel-2", "builder", "cancelled", "Superseded draft 2", "Superseded by Round 2"),
        ]
        for wid, role, status, title, err in seeded_workers:
            proj_store.create_hermes_worker(
                WorkerRecord(
                    worker_id=wid,
                    thread_id="hermes-blacknote-r2",
                    run_id=run_id,
                    title=title,
                    worker_role=role,
                    status=status,
                    driver_name="pi",
                    model="gemini-4-neon",
                    steps_taken=3,
                    error_message=err,
                    last_action=title,
                    created_at=now - timedelta(minutes=2),
                    updated_at=now - timedelta(seconds=10),
                    finished_at=None if status == "running" else now - timedelta(seconds=15),
                )
            )

        # Persist Round 1 receipt with inline Markdown and enough content to scroll L1 modal
        vault = HoldoutVault("blacknote-v2", olympus_home=olympus_home)
        vault.ensure_layout()
        items = [
            VerificationItemResult(
                item_id=f"acc-{idx}",
                source="acceptance_spec",
                title=f"Check **feature-{idx}** via `POST /api/notes/{idx}`",
                status="failed" if idx == 1 else "passed",
                observed=f"Verified **endpoint-{idx}** with `status=200`.",
            )
            for idx in range(1, 9)
        ]
        findings = [
            VerificationFinding(
                finding_id=f"find-block-{idx}",
                severity="blocking" if idx <= 3 else "advisory",
                title=f"**Critical sync bug #{idx}** in `editorStore.ts`",
                description=(
                    f"Saving a note calls **`saveNote()`** without awaiting `flushQueue()`, "
                    f"causing **stale state** on reload (case #{idx})."
                ),
                repro_steps=[
                    "Open `/notes/new` and type **draft content**.",
                    "Run `window.location.reload()` immediately after clicking **Save**.",
                ],
                remediation_hint=(
                    "Await `flushQueue()` inside **`commitDraft()`** before resolving."
                ),
            )
            for idx in range(1, 7)
        ]
        receipt, _ = validate_and_normalize_receipt(
            VerificationReceipt(
                receipt_id="rcpt-blacknote-r1",
                run_id=run_id,
                project_slug="blacknote-v2",
                round_index=1,
                max_rounds=2,
                risk_tier="standard",
                acceptance_spec_hash="sha256:spec_bn_1",
                holdout_manifest_hash="sha256:manifest_bn_1",
                isolation_level="policy_plus_integrity",
                summary="Found **3 blocking defects** in `editorStore.ts` during **Round 1**.",
                items=items,
                findings=findings,
            )
        )
        vault.save_receipt(receipt)

        chapter = global_store.get_or_create_zeus_thread(
            thread_id="zeus-ch-polish",
            title="BlackNote Delivery",
            pinned=True,
        )
        global_store.append_zeus_message(
            thread_id=chapter.thread_id,
            role="user",
            content="Confirm handoff and verify blacknote-v2.",
            project_id=project.project_id,
            project_slug=project.slug,
        )
        delegation = DelegationRecord(
            delegation_id="del-bn-001",
            zeus_thread_id=chapter.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Deliver BlackNote v2",
            status="running",
            dispatched_run_ids=[run_id],
            summary="Round 2 rework in progress",
        )
        global_store.create_delegation(delegation)
        global_store.create_escalation(
            EscalationPacket(
                escalation_id="esc-bn-001",
                delegation_id=delegation.delegation_id,
                zeus_thread_id=chapter.thread_id,
                run_id=run_id,
                project_id=project.project_id,
                scope="user_inbox",
                category="approval",
                pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
                status="user_resolved",
                question_summary="Confirm BlackNote spec",
                ruling_payload={
                    "selected_option_id": "handoff_hermes",
                    "post_approve_action": "handoff_hermes",
                },
            )
        )

        context = browser.new_context(viewport={"width": 1280, "height": 760})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)

        # 1. Verify DEF-003 in ZH mode
        page.goto(f"{ctx['url']}/?lang=zh#/zeus", wait_until="domcontentloaded")
        handoff_card = page.locator(
            '.zeus-handoff-execution-card[data-delegation-id="del-bn-001"]'
        )
        handoff_card.wait_for(state="visible", timeout=15000)
        handoff_card.locator(".zeus-handoff-workers").wait_for(state="visible", timeout=15000)

        # Reconciled breakdown: total 6 = 1 running + 2 done + 1 failed + 2 cancelled
        assert "共 6 个执行单元" in handoff_card.inner_text()
        breakdown = handoff_card.locator(".zeus-handoff-worker-breakdown").inner_text()
        assert "1 运行中 · 2 已完成" in breakdown
        assert "1 异常" in breakdown
        assert "2 已取消" in breakdown

        # Verification step highlighted during Round 2 rework when Round 1 receipt exists
        verify_step = handoff_card.locator('[data-step-key="verify"]')
        assert verify_step.get_attribute("data-step-state") == "active"
        assert (
            handoff_card.locator('[data-step-key="exec"]').get_attribute("data-step-state")
            == "done"
        )

        # 2. Verify DEF-004: L1 modal inline Markdown rendering & scrollTop reset on tab switch
        rcpt_card = page.locator(
            '.zeus-verification-receipt-card[data-receipt-id="rcpt-blacknote-r1"]'
        )
        rcpt_card.wait_for(state="visible", timeout=15000)
        rcpt_card.locator("button.zeus-open-evidence-bundle-btn").click()

        modal = page.locator("#verification-evidence-dialog")
        modal.wait_for(state="visible", timeout=10000)

        # Inline Markdown rendered into real <strong> and <code> with zero raw ** or backticks
        modal_text = modal.inner_text()
        assert "**" not in modal_text, f"Raw ** leaked into L1 modal: {modal_text[:300]}"
        assert "`" not in modal_text, f"Raw backtick leaked into L1 modal: {modal_text[:300]}"
        summary_strong = modal.locator(
            ".verification-modal-summary strong", has_text="3 blocking defects"
        )
        assert summary_strong.count() == 1
        summary_code = modal.locator(
            ".verification-modal-summary code", has_text="editorStore.ts"
        )
        assert summary_code.count() == 1
        assert (
            modal.locator(".verification-finding-card strong", has_text="saveNote()").count() >= 1
        )
        assert (
            modal.locator(".verification-finding-card code", has_text="flushQueue()").count() >= 1
        )
        repro_code = modal.locator(
            ".verification-finding-card code", has_text="window.location.reload()"
        )
        assert repro_code.count() >= 1

        # Scroll modal body down, then switch tabs and verify scrollTop resets to 0
        body = modal.locator(".verification-modal-body")
        scroll_metrics = body.evaluate(
            """(el) => {
                el.scrollTop = 320;
                return {
                    scrollTop: el.scrollTop,
                    scrollHeight: el.scrollHeight,
                    clientHeight: el.clientHeight,
                };
            }"""
        )
        assert scroll_metrics["scrollHeight"] > scroll_metrics["clientHeight"], (
            f"Expected scrollable modal body, got {scroll_metrics}"
        )
        assert scroll_metrics["scrollTop"] > 100

        modal.locator('button.verification-modal-tab[data-tab-id="items"]').click()
        page.wait_for_timeout(80)
        assert body.evaluate("(el) => el.scrollTop") == 0

        # Scroll down in items tab, switch to findings tab, verify reset again
        body.evaluate("(el) => { el.scrollTop = 200; }")
        assert body.evaluate("(el) => el.scrollTop") > 0
        modal.locator('button.verification-modal-tab[data-tab-id="findings"]').click()
        page.wait_for_timeout(80)
        assert body.evaluate("(el) => el.scrollTop") == 0

        # Verify dark theme toggle works without console/network errors
        _set_theme(page, "dark")
        _set_theme(page, "light")

        assert not console_errors, f"Console errors: {console_errors}"
        assert not bad_responses, f"HTTP >=400 responses: {bad_responses}"
        context.close()
    finally:
        _stop_server(ctx)


def test_hermes_orchestration_detail_stage_strip_dedup_and_en_localization(
    tmp_path: Path, browser: Any
) -> None:
    ctx = _start_server(tmp_path)
    try:
        store: RunStore = ctx["store"]
        repo: Path = ctx["repo"]
        run_id = "orch-polish-001"
        store.create_run(
            title="Hermes orchestration (hermes-polish-001)",
            mode=RunMode.EXECUTION,
            run_id=run_id,
            workflow_name="hermes_orchestrator",
            workspace_root=str(repo),
        )
        store.set_run_status(
            run_id,
            RunStatus.RUNNING,
            actor="hermes",
            stage="hermes_orchestrator",
        )
        now = utc_now()
        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-ops-11",
                thread_id="hermes-polish-001",
                run_id=run_id,
                title="Verify environment and seed DB",
                worker_role="ops",
                status="completed",
                driver_name="pi",
                model="gemini-4-neon",
                workspace_isolation="worktree",
                worktree_path=str(repo / ".olympus" / "sandboxes" / "wrk-ops-11"),
                steps_taken=11,
                final_summary="Database seeded cleanly.",
                created_at=now - timedelta(minutes=4),
                updated_at=now - timedelta(minutes=1),
                finished_at=now - timedelta(minutes=1),
            )
        )
        store.create_hermes_worker(
            WorkerRecord(
                worker_id="wrk-builder-22",
                thread_id="hermes-polish-001",
                run_id=run_id,
                title="Implement sync queue",
                worker_role="builder",
                status="running",
                driver_name="pi",
                model="gemini-4-neon",
                workspace_isolation="worktree",
                worktree_path=str(repo / ".olympus" / "sandboxes" / "wrk-builder-22"),
                steps_taken=5,
                last_action="edit_file · src/sync.ts",
                last_activity_at=now - timedelta(seconds=5),
                created_at=now - timedelta(minutes=2),
                updated_at=now - timedelta(seconds=5),
            )
        )
        store.append_event(
            run_id=run_id,
            stage="hermes_orchestrator",
            event_type="hermes.worker_completed",
            actor="hermes_worker:ops:wrk-ops-11",
            payload={
                "worker_id": "wrk-ops-11",
                "worker_role": "ops",
                "steps_taken": 11,
            },
        )

        context = browser.new_context(viewport={"width": 1440, "height": 960})
        page = context.new_page()
        console_errors, bad_responses = _attach_error_collectors(page)

        # 1. EN mode: Hermes-native stage strip, non-duplicate worker IDs, clean EN summary
        page.goto(f"{ctx['url']}/runs/{run_id}?lang=en", wait_until="domcontentloaded")
        pipeline = page.locator("#stage-pipeline[data-stage-mode='hermes']")
        pipeline.wait_for(state="visible", timeout=15000)

        stage_buttons = pipeline.locator("button.stage-step")
        assert stage_buttons.count() == 3
        assert pipeline.locator('button.stage-step[data-stage-id="hermes_dispatch"]').get_attribute(
            "data-status"
        ) == "done"
        assert pipeline.locator('button.stage-step[data-stage-id="hermes_execute"]').get_attribute(
            "data-status"
        ) == "active"
        assert pipeline.locator('button.stage-step[data-stage-id="hermes_verify"]').get_attribute(
            "data-status"
        ) == "pending"

        # Worker completion summary cleanly localized in EN (no Chinese mixing)
        recent_text = page.locator("#run-recent-progress").inner_text()
        assert "ops completed (11 steps)" in recent_text, f"Got: {recent_text}"
        assert "已完成" not in recent_text
        assert "步" not in recent_text

        # Deduplicated worker_id on collapsed worker card (appears once, not twice)
        ops_card = page.locator('.wf-hermes-card[data-worker-id="wrk-ops-11"]')
        ops_card.wait_for(state="visible", timeout=10000)
        ops_card_text = ops_card.inner_text()
        ops_count = ops_card_text.count("wrk-ops-11")
        assert ops_count == 1, (
            f"Expected wrk-ops-11 once on collapsed card, found {ops_count}: {ops_card_text}"
        )
        builder_card = page.locator('.wf-hermes-card[data-worker-id="wrk-builder-22"]')
        builder_card_text = builder_card.inner_text()
        builder_count = builder_card_text.count("wrk-builder-22")
        assert builder_count == 1, (
            f"Expected wrk-builder-22 once on collapsed card, found {builder_count}"
        )

        # Light & dark smoke check
        _set_theme(page, "dark")
        _set_theme(page, "light")

        # 2. ZH mode: proper Chinese localization
        page.goto(f"{ctx['url']}/runs/{run_id}?lang=zh", wait_until="domcontentloaded")
        pipeline.wait_for(state="visible", timeout=15000)
        assert "Hermes 派工" in pipeline.inner_text()
        assert "Worker 实现" in pipeline.inner_text()
        assert "独立验货" in pipeline.inner_text()
        zh_recent = page.locator("#run-recent-progress").inner_text()
        assert "ops 已完成 (11 步)" in zh_recent, f"Got: {zh_recent}"

        assert not console_errors, f"Console errors: {console_errors}"
        assert not bad_responses, f"HTTP >=400 responses: {bad_responses}"
        context.close()
    finally:
        _stop_server(ctx)

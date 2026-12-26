"""Playwright regression test for Hermes orchestrator live visibility in Ariadne."""

from __future__ import annotations

import importlib
import os
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
import uvicorn

from olympus.core.contracts import RunMode, RunStatus, WorkerRecord, utc_now
from olympus.core.store import RunStore
from olympus.web.server import AriadneApp, create_fastapi_app

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


def _seed_hermes_run(store: RunStore, repo: Path) -> str:
    run_id = "orch-hermes-live-001"
    store.create_run(
        title="Hermes orchestration (hermes-e352e2f363e0)",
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
        detail={"worker_id": "wrk-ops-1", "worker_role": "ops"},
    )
    now = utc_now()

    workers = [
        WorkerRecord(
            worker_id="wrk-ops-1",
            thread_id="hermes-e352e2f363e0",
            run_id=run_id,
            title="Probe runtime ports & dependencies",
            worker_role="ops",
            status="failed",
            driver_name="pi",
            model="gemini-4-neon",
            workspace_isolation="shared",
            read_only=True,
            steps_taken=13,
            input_tokens=4200,
            output_tokens=1150,
            task_prompt="Verify service health and runtime dependencies on the workspace.",
            error_message="Service port 8091 refused connection during health probe",
            last_action="run_bash · error (420ms)",
            last_activity_at=now - timedelta(minutes=7),
            created_at=now - timedelta(minutes=9),
            updated_at=now - timedelta(minutes=7),
            finished_at=now - timedelta(minutes=7),
        ),
        WorkerRecord(
            worker_id="wrk-ops-2",
            thread_id="hermes-e352e2f363e0",
            run_id=run_id,
            title="Bootstrap isolated test fixtures",
            worker_role="ops",
            status="completed",
            driver_name="pi",
            model="gemini-4-neon",
            workspace_isolation="worktree",
            worktree_path=str(repo / ".olympus" / "sandboxes" / "wrk-ops-2"),
            write_scope=["scripts/**"],
            steps_taken=8,
            input_tokens=3100,
            output_tokens=980,
            changed_files=["scripts/bootstrap.py"],
            diff_stat="1 file changed (+24/-2)",
            promoted=True,
            task_prompt="Create deterministic bootstrap fixtures for RedNode integration tests.",
            final_summary="Bootstrap script verified and promoted cleanly.",
            last_action="run_bash · ok (180ms)",
            last_activity_at=now - timedelta(minutes=4),
            created_at=now - timedelta(minutes=6),
            updated_at=now - timedelta(minutes=4),
            finished_at=now - timedelta(minutes=4),
        ),
        WorkerRecord(
            worker_id="wrk-builder-1",
            thread_id="hermes-e352e2f363e0",
            run_id=run_id,
            title="Implement RedNode gateway streaming",
            worker_role="builder",
            status="running",
            driver_name="pi",
            model="gemini-4-neon",
            workspace_isolation="worktree",
            worktree_path=str(repo / ".olympus" / "sandboxes" / "wrk-builder-1"),
            write_scope=["src/rednode/**", "tests/test_gateway.py"],
            skill_refs=["pstack:tdd"],
            steps_taken=4,
            input_tokens=6400,
            output_tokens=2100,
            task_prompt=(
                "Implement WebSocket reconnect handling and streaming projection in RedNode."
            ),
            last_action="write_file · src/rednode/gateway.py",
            last_activity_at=now - timedelta(seconds=10),
            created_at=now - timedelta(minutes=3, seconds=20),
            updated_at=now - timedelta(seconds=10),
        ),
        WorkerRecord(
            worker_id="wrk-verifier-1",
            thread_id="hermes-e352e2f363e0",
            run_id=run_id,
            title="Cold-start acceptance probe",
            worker_role="verifier",
            status="running",
            driver_name="opencode",
            model="gemini-4-carbon",
            workspace_isolation="shared",
            read_only=True,
            steps_taken=1,
            task_prompt="Run cold-start verification checks after build finishes.",
            last_action="run_bash · waiting on build output",
            last_activity_at=now - timedelta(seconds=135),
            created_at=now - timedelta(minutes=4),
            updated_at=now - timedelta(seconds=135),
        ),
    ]
    for rec in workers:
        store.create_hermes_worker(rec)

    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="hermes.worker_spawned",
        actor="hermes",
        payload={
            "worker_id": "wrk-ops-1",
            "worker_role": "ops",
            "driver_name": "pi",
            "title": "Probe runtime ports",
        },
    )
    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="hermes.worker_failed",
        actor="hermes_worker:ops:wrk-ops-1",
        payload={
            "worker_id": "wrk-ops-1",
            "worker_role": "ops",
            "steps_taken": 13,
            "error_message": "Service port 8091 refused connection",
        },
    )
    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="hermes.worker_completed",
        actor="hermes_worker:ops:wrk-ops-2",
        payload={
            "worker_id": "wrk-ops-2",
            "worker_role": "ops",
            "steps_taken": 8,
            "diff_stat": "1 file changed (+24/-2)",
        },
    )
    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="hermes.worker_spawned",
        actor="hermes",
        payload={
            "worker_id": "wrk-builder-1",
            "worker_role": "builder",
            "driver_name": "pi",
            "title": "Implement RedNode gateway streaming",
        },
    )
    return run_id


@pytest.fixture
def hermes_server(tmp_path: Path):
    repo = tmp_path / "rednode-sim"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.db")
    run_id = _seed_hermes_run(store, repo)
    app = AriadneApp(store=store, workspace_root=repo)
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
    try:
        yield f"http://127.0.0.1:{port}", run_id
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)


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


def test_hermes_orchestrator_live_board_drilldown_and_key_events(hermes_server, browser) -> None:
    url, run_id = hermes_server
    expect = playwright.expect
    page = browser.new_page(viewport={"width": 1440, "height": 1240})
    page.goto(f"{url}/runs/{run_id}?lang=zh")

    # 1. Run progress and status reflect live Hermes execution instead of stuck "created".
    expect(page.locator("#run-recent-progress")).to_contain_text("builder 运行中")
    expect(page.locator("#run-current-stage")).to_contain_text("Hermes 编排执行中")
    expect(page.locator("#workflow-badge")).to_contain_text("实时 Worker 看板")

    # 2. Hermes live worker board renders in place of "当前工作流未提供拓扑描述".
    board = page.locator("#workflow-graph[data-workflow-view='hermes']")
    expect(board).to_be_visible()
    expect(board).not_to_contain_text("当前工作流未提供拓扑描述")

    cards = board.locator(".wf-hermes-card")
    expect(cards).to_have_count(4)

    # Active builder worker shows live elapsed/freshness + steps + last_action.
    builder_card = board.locator(".wf-hermes-card[data-worker-id='wrk-builder-1']")
    expect(builder_card).to_have_attribute("data-worker-stale", "false")
    expect(builder_card).to_contain_text("运行中")
    expect(builder_card).to_contain_text("刚更新")
    expect(builder_card).to_contain_text("4 步")
    expect(builder_card).to_contain_text("write_file · src/rednode/gateway.py")

    # Stale running worker (>90s idle) surfaces stale warning instead of plain green.
    verifier_card = board.locator(".wf-hermes-card[data-worker-id='wrk-verifier-1']")
    expect(verifier_card).to_have_attribute("data-worker-stale", "true")
    expect(verifier_card).to_contain_text("长时间无新输出")

    # Completed and failed workers display steps and outcomes clearly.
    ops_ok = board.locator(".wf-hermes-card[data-worker-id='wrk-ops-2']")
    expect(ops_ok).to_contain_text("8 步")
    expect(ops_ok).to_contain_text("已合入")

    ops_fail = board.locator(".wf-hermes-card[data-worker-id='wrk-ops-1']")
    expect(ops_fail).to_contain_text("13 步")
    expect(ops_fail).to_contain_text("Service port 8091 refused connection")

    # 3. Progressive Trust drill-down expands task prompt, worktree path, and event trace.
    builder_card.locator("summary.wf-hermes-details-toggle").click()
    expect(builder_card).to_contain_text("Implement WebSocket reconnect handling")
    expect(builder_card).to_contain_text("wrk-builder-1")
    expect(builder_card).to_contain_text("关联事件轨迹")

    # Optional light/dark screenshot capture for PR visual verification.
    screenshot_dir = os.environ.get("OLYMPUS_HERMES_SCREENSHOT_DIR")
    if screenshot_dir:
        out_dir = Path(screenshot_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        page.evaluate("() => { document.documentElement.dataset.theme = 'light'; }")
        page.wait_for_timeout(150)
        page.screenshot(path=str(out_dir / "hermes-board-light.png"), full_page=True)
        page.evaluate("() => { document.documentElement.dataset.theme = 'dark'; }")
        page.wait_for_timeout(150)
        page.screenshot(path=str(out_dir / "hermes-board-dark.png"), full_page=True)
        page.evaluate("() => { document.documentElement.dataset.theme = 'light'; }")

    # 4. Event Browser shows hermes.worker_* events by default under Key Events.
    page.locator("a[data-view='events']").click()
    events_view = page.locator("#view-events")
    expect(events_view).to_be_visible()
    expect(events_view.locator("button[aria-pressed='true']", has_text="关键事件")).to_be_visible()
    expect(events_view).to_contain_text("Worker 已启动")
    expect(events_view).to_contain_text("Worker 已完成")
    expect(events_view).to_contain_text("Worker 执行失败")

    # 5. Collaboration View displays Hermes and worker participation without errors.
    page.locator("a[data-view='collaboration']").click()
    collab_view = page.get_by_role("region", name="智能体协作地图")
    expect(collab_view).to_be_visible()
    expect(collab_view).to_contain_text("Hermes")
    expect(collab_view).to_contain_text("Hermes · ops")
    expect(collab_view).to_contain_text("wrk-builder-1")

    page.close()


def test_hermes_cancelled_worker_shows_interruption_banner_and_key_event(
    tmp_path: Path, browser
) -> None:
    repo = tmp_path / "rednode-cancel"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.db")
    run_id = "orch-hermes-cancel-001"
    store.create_run(
        title="Hermes orchestration (hermes-cancel)",
        mode=RunMode.EXECUTION,
        run_id=run_id,
        workflow_name="hermes_orchestrator",
        workspace_root=str(repo),
    )
    store.set_run_status(run_id, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator")
    now = utc_now()
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-builder-cancel",
            thread_id="hermes-cancel",
            run_id=run_id,
            title="Build RedNode service",
            worker_role="builder",
            status="cancelled",
            driver_name="pi",
            model="gemini-4-neon",
            steps_taken=3,
            error_message="WorkerOrchestrator shutting down",
            created_at=now - timedelta(minutes=2),
            updated_at=now - timedelta(seconds=15),
            finished_at=now - timedelta(seconds=15),
        )
    )
    store.append_event(
        run_id=run_id,
        stage="hermes_orchestrator",
        event_type="hermes.worker_cancelled",
        actor="hermes_worker:builder:wrk-builder-cancel",
        payload={
            "worker_id": "wrk-builder-cancel",
            "worker_role": "builder",
            "steps_taken": 3,
            "error_message": "WorkerOrchestrator shutting down",
        },
    )
    app = AriadneApp(store=store, workspace_root=repo)
    server = uvicorn.Server(
        uvicorn.Config(create_fastapi_app(app), host="127.0.0.1", port=0, log_level="warning")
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

    expect = playwright.expect
    page = browser.new_page(viewport={"width": 1440, "height": 960})
    try:
        page.goto(f"http://127.0.0.1:{port}/runs/{run_id}?lang=zh")
        expect(page.locator("#run-current-stage")).to_contain_text(
            "Hermes 编排已中断（已取消 · WorkerOrchestrator shutting down）"
        )
        expect(page.locator("#run-recent-progress")).to_contain_text(
            "builder 已取消（WorkerOrchestrator shutting down）"
        )
        alert = page.locator(".wf-hermes-alert[role='alert']")
        expect(alert).to_be_visible()
        expect(alert).to_contain_text("执行已中断（已取消） · builder")
        expect(alert).to_contain_text("WorkerOrchestrator shutting down")

        page.locator("a[data-view='events']").click()
        events_view = page.locator("#view-events")
        expect(events_view).to_be_visible()
        expect(events_view).to_contain_text("Worker 已取消")
        expect(events_view).to_contain_text("WorkerOrchestrator shutting down")
    finally:
        page.close()
        server.should_exit = True
        thread.join(timeout=10.0)

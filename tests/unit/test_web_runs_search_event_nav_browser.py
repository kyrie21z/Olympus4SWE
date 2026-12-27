"""Playwright browser tests for RunsIndexView search/skeleton and EventBrowser navigation.

Run with:
    TMPDIR=/tmp uv run --with playwright pytest \\
        tests/unit/test_web_runs_search_event_nav_browser.py -q
"""

from __future__ import annotations

import importlib
import json
import os
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from olympus.core.store import RunStore
from olympus.providers.base import MockLLMProvider
from olympus.web.demos import seed_demo_runs
from olympus.web.server import AriadneApp, create_fastapi_app
from olympus.web.supervisor import RunSupervisor

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


@pytest.fixture
def board_server(tmp_path: Path):
    workspace = tmp_path / "main-repo"
    workspace.mkdir()
    (workspace / "src").mkdir()
    (workspace / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")

    store = RunStore(tmp_path / "runs.db")
    seed_demo_runs(store, workspace)
    custom_run_id = store.create_run(
        title="Branch searchable checkout audit",
        workflow_name="bugfix-workflow",
    )
    store.append_event(
        run_id=custom_run_id,
        stage="verify",
        actor="worker:hephaestus",
        event_type="agent.swimlane",
        payload={"task_id": "t-audit", "status": "completed", "summary": "audit complete"},
    )
    supervisor = RunSupervisor(
        store=store,
        workspace_root=workspace,
        provider_builder=lambda **kwargs: MockLLMProvider(),
    )
    app = AriadneApp(store=store, workspace_root=workspace, supervisor=supervisor)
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
        yield store, custom_run_id, f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        supervisor.shutdown()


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


def test_runs_index_loading_skeleton_keyword_search_and_reset(board_server, browser):
    _, custom_run_id, url = board_server
    expect = playwright.expect
    page = browser.new_page(viewport={"width": 1280, "height": 860})

    held: list[tuple] = []

    def hold_runs(route):
        held.append((route, route.fetch()))

    page.route("**/api/runs?*", hold_runs, times=1)
    page.goto(f"{url}/runs?nosse=1&lang=en", wait_until="domcontentloaded")

    skeleton = page.locator('[data-testid="runs-loading-skeleton"]')
    expect(skeleton).to_be_visible()
    expect(skeleton).to_have_attribute("aria-busy", "true")

    assert held, "expected initial /api/runs request to be intercepted"
    route, response = held.pop()
    payload = response.json()
    for run in payload.get("runs", []):
        if run.get("run_id") == custom_run_id:
            run["worktree_branch"] = "feat/checkout-audit-487"
    route.fulfill(
        status=response.status,
        headers=dict(response.headers),
        body=json.dumps(payload),
    )

    expect(skeleton).to_be_hidden()
    cards = page.locator("#runs-list > li")
    expect(cards.first).to_be_visible()
    initial_count = cards.count()
    assert initial_count >= 2

    search = page.locator("#runs-search-input")
    # Search by branch
    search.fill("feat/checkout-audit-487")
    expect(cards).to_have_count(1)
    expect(cards.first).to_have_attribute("data-run-id", custom_run_id)

    # Search by workflow name
    search.fill("bugfix-workflow")
    expect(cards).to_have_count(1)
    expect(cards.first).to_have_attribute("data-run-id", custom_run_id)

    # Clear button restores full list and keeps focus on input
    page.locator("#runs-search-clear").click()
    expect(search).to_have_value("")
    expect(cards).to_have_count(initial_count)

    # No-match empty state + reset filters
    search.fill("definitely-no-matching-run-xyz")
    empty = page.locator('[data-testid="runs-empty-filtered"]')
    expect(empty).to_be_visible()
    page.locator("#btn-reset-runs-filters").click()
    expect(search).to_have_value("")
    expect(cards).to_have_count(initial_count)
    page.close()


def test_event_browser_clipboard_fallback_json_copy_and_keyboard_navigation(
    board_server, browser
):
    _, _, url = board_server
    expect = playwright.expect
    page = browser.new_page(viewport={"width": 1280, "height": 860})

    # Force clipboard API failure to exercise non-secure execCommand fallback,
    # and record scrollIntoView calls to assert { block: "nearest" }.
    page.add_init_script(
        """
        window.__copiedTexts = [];
        window.__execCopyResult = true;
        window.__scrollCalls = [];
        Object.defineProperty(navigator, 'clipboard', {
          configurable: true,
          value: {
            writeText: () => Promise.reject(
              new DOMException('Insecure context', 'NotAllowedError')
            ),
          },
        });
        document.execCommand = (cmd) => {
          if (cmd === 'copy') {
            const ta = document.querySelector('textarea[readonly]');
            if (window.__execCopyResult && ta) {
              window.__copiedTexts.push(ta.value);
            }
            return window.__execCopyResult;
          }
          return false;
        };
        const origScroll = Element.prototype.scrollIntoView;
        Element.prototype.scrollIntoView = function(arg) {
          window.__scrollCalls.push({
            seq: this.getAttribute('data-event-seq'),
            arg,
          });
          if (typeof origScroll === 'function') {
            return origScroll.call(this, arg);
          }
        };
        """
    )

    page.goto(f"{url}/?run=run-campus-waitlist&lang=en&nosse=1#events")
    panel = page.get_by_role("region", name="Run events")
    panel.get_by_role("button", name="All events").click()
    rows = panel.locator(".event-browser-list > li")
    expect(rows.first).to_be_visible()
    assert rows.count() >= 3

    first_row = rows.nth(0)
    first_seq = int(first_row.get_attribute("data-event-seq") or "0")
    second_seq = int(rows.nth(1).get_attribute("data-event-seq") or "0")

    # 1. Quick Copy JSON in summary works via execCommand fallback and does not expand <details>
    quick_copy = first_row.locator('[data-copy-action="json"]')
    quick_copy.click()
    expect(quick_copy).to_have_attribute("data-copy-state", "copied")
    expect(page.get_by_text("Event JSON copied", exact=True)).to_be_visible()
    assert first_row.locator("details").evaluate("el => el.open") is False
    copied_texts = page.evaluate("window.__copiedTexts")
    assert len(copied_texts) == 1
    assert json.loads(copied_texts[0])["event_seq"] == first_seq

    # 2. Expand details and copy raw JSON via detail panel button
    first_row.locator("summary").click()
    assert first_row.locator("details").evaluate("el => el.open") is True
    detail_copy = first_row.locator('[data-copy-action="raw-json"]')
    detail_copy.click()
    expect(detail_copy).to_have_attribute("data-copy-state", "copied")
    assert len(page.evaluate("window.__copiedTexts")) == 2

    # 3. Failure state feedback when both Clipboard API and execCommand fail
    page.evaluate("window.__execCopyResult = false")
    evidence_btn = first_row.get_by_role("button", name="Copy event evidence")
    evidence_btn.click()
    expect(evidence_btn).to_have_attribute("data-copy-state", "failed")
    expect(page.get_by_text("Could not copy event evidence", exact=True)).to_be_visible()

    # 4. j/k and ArrowDown/ArrowUp keyboard navigation + focus transfer + scrollIntoView
    # Without blurring activeElement (still on first row's button), j moves focus to row 2
    page.evaluate("window.__scrollCalls = [];")
    page.keyboard.press("j")
    expect(panel.locator('li[data-selected="true"]')).to_have_attribute(
        "data-event-seq", str(second_seq)
    )
    scroll_calls = page.evaluate("window.__scrollCalls")
    assert any(
        call["seq"] == str(second_seq) and call["arg"] == {"block": "nearest"}
        for call in scroll_calls
    )

    # Shift+ArrowDown must not hijack selection
    page.keyboard.press("Shift+ArrowDown")
    expect(panel.locator('li[data-selected="true"]')).to_have_attribute(
        "data-event-seq", str(second_seq)
    )

    page.keyboard.press("k")
    expect(panel.locator('li[data-selected="true"]')).to_have_attribute(
        "data-event-seq", str(first_seq)
    )

    page.keyboard.press("ArrowDown")
    expect(panel.locator('li[data-selected="true"]')).to_have_attribute(
        "data-event-seq", str(second_seq)
    )

    # Enter toggles <details> of currently selected event (real focus on its <summary>)
    second_details = rows.nth(1).locator("details")
    assert second_details.evaluate("el => el.open") is False
    page.keyboard.press("Enter")
    assert second_details.evaluate("el => el.open") is True

    # Real toolbar flow: click "All events" button, then j + Enter opens row 2 without resetting
    panel.get_by_role("button", name="All events").click()
    page.keyboard.press("j")
    third_seq = int(rows.nth(2).get_attribute("data-event-seq") or "0")
    expect(panel.locator('li[data-selected="true"]')).to_have_attribute(
        "data-event-seq", str(third_seq)
    )
    third_details = rows.nth(2).locator("details")
    assert third_details.evaluate("el => el.open") is False
    page.keyboard.press("Enter")
    assert third_details.evaluate("el => el.open") is True

    # Modal isolation: when replay dialog is open, j/ArrowDown must not mutate background selection
    rows.nth(2).get_by_role("button", name="View in replay").click()
    replay_dialog = page.locator("dialog#run-replay[open]")
    expect(replay_dialog).to_be_visible()
    page.keyboard.press("j")
    page.keyboard.press("ArrowDown")
    expect(panel.locator('li[data-selected="true"]')).to_have_attribute(
        "data-event-seq", str(third_seq)
    )
    replay_dialog.get_by_role("button", name="Back to live").click()
    expect(replay_dialog).to_be_hidden()

    # External focus isolation: focus outside #view-events (e.g. inspector dock) does not hijack
    dock_title = page.locator("#dock-title")
    if dock_title.count() > 0 and dock_title.is_visible():
        dock_title.focus()
        page.keyboard.press("j")
        expect(panel.locator('li[data-selected="true"]')).to_have_attribute(
            "data-event-seq", str(third_seq)
        )

    # Typing j/k inside search input does not hijack selection
    search_box = panel.get_by_role("searchbox")
    search_box.focus()
    page.keyboard.type("jk")
    expect(search_box).to_have_value("jk")
    page.close()

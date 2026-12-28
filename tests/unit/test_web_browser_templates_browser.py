"""Exercise the GoalSpec template editor and replay its actual download in Chromium."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from olympus.core.contracts import (
    ApprovalDecision,
    ApprovalRecord,
    ApprovalTarget,
    GoalSpec,
    RequirementItem,
)
from olympus.harness.verification_runner import BrowserJourney

_SAVE = {
    "input": "#title", "value": "雨后小巷", "button": "#save",
    "result": "#saved-title", "expected": "刷新后仍能看到已保存的草稿标题",
}
_SEARCH = {
    "input": "#query", "value": "桂花", "button": "#search",
    "result": "#match", "expected": "搜索桂花后显示匹配的笔记",
}


@pytest.fixture
def workbench(browser, tmp_path):
    # The shared browser fixture handles installations without the optional Playwright group.
    from tests.unit.test_web_zeus_shell_browser import _start_server, _stop_server

    ctx = _start_server(tmp_path)
    try:
        yield ctx["store"], ctx["url"]
    finally:
        _stop_server(ctx)


def _open(page, workbench, *, approved=True, kind="web_app", save=True, skipped=False):
    store, url = workbench
    requirements = [
        RequirementItem(id="R01", description="搜索笔记", acceptance_criteria=["显示匹配项"]),
    ]
    if save:
        requirements.append(RequirementItem(
            id="R02", description="保存草稿", acceptance_criteria=["刷新后仍能编辑草稿"],
        ))
    spec = GoalSpec(goal="日常笔记", deliverable_kind=kind, requirements=requirements)
    run_id = store.create_run(title=spec.goal, workflow_name="full_sdlc_tdd")
    store.save_spec(run_id, spec)
    if approved:
        store.record_approval(ApprovalRecord(
            run_id=run_id, target=ApprovalTarget.GOAL_SPEC, target_id=spec.spec_id,
            target_hash=spec.content_hash, approver="human", decision=ApprovalDecision.APPROVED,
        ))
    if skipped:
        store.append_event(
            run_id=run_id, stage="verify", actor="chronos", event_type="product.verified",
            payload={"passed": True, "checks": [{"name": "browser_suite", "status": "skipped"}]},
        )
    view = "topology" if skipped else "design"
    page.goto(f"{url}/?run={run_id}&lang=zh&nosse=1#{view}")
    panel = page.locator("#run-spec-detail details.browser-templates")
    if skipped:
        page.get_by_role("button", name="查看推荐模板").click(timeout=5000)
    else:
        panel.locator("summary").click()
    return panel, spec.content_hash


def _confirm(panel, fields):
    from playwright.sync_api import expect

    inputs = panel.locator("input[name]")
    assert set(inputs.evaluate_all("items => items.map(el => el.name)")) == set(fields)
    confirm = panel.locator("input[type=checkbox]")
    download = panel.locator("button[data-download-suite]")
    expect(confirm).not_to_be_checked()
    expect(download).to_be_disabled()
    for name, value in fields.items():
        field = panel.locator(f'input[name="{name}"]')
        expect(field).to_have_value("")
        expect(confirm).to_be_disabled()
        field.fill(value)
    expect(download).to_be_disabled()
    confirm.check()
    expect(download).to_be_enabled()
    return download


def _download(page, button, path):
    with page.expect_download() as event:
        button.click()
    event.value.save_as(path)
    return json.loads(path.read_bytes())


def test_save_priority_confirmation_and_scenario_reset(workbench, browser, tmp_path):
    from playwright.sync_api import expect

    page = browser.new_page(viewport={"width": 1440, "height": 1024})
    panel, spec_hash = _open(page, workbench)
    picker = panel.locator("select[data-template-kind]")
    expect(picker).to_have_value("save")
    expect(panel).to_contain_text("R02")
    button = _confirm(panel, _SAVE)
    if dest := os.environ.get("OLYMPUS_TEMPLATE_CAPTURE"):
        panel.evaluate("el => el.scrollIntoView({block: 'start'})")
        for theme in ("light", "dark"):
            page.evaluate("t => document.documentElement.dataset.theme = t", theme)
            panel.screenshot(path=Path(dest) / f"{theme}.png", animations="disabled")
    suite = _download(page, button, tmp_path / "save.json")
    assert suite["spec_hash"] == spec_hash
    actions = suite["before_restart"][0]["actions"]
    assert [a["op"] for a in actions] == ["fill", "click", "visible", "reload", "visible"]
    assert actions[2] == actions[4] == {"op": "visible", "selector": "#saved-title"}

    result = panel.locator("input[name=result]")
    result.fill("[broken")
    expect(panel.get_by_role("alert")).to_be_visible()
    expect(panel.locator("input[type=checkbox]")).to_be_disabled()
    result.fill("#updated")
    expect(panel.locator("input[type=checkbox]")).not_to_be_checked()
    expect(button).to_be_disabled()
    panel.locator("input[type=checkbox]").check()
    page.set_viewport_size({"width": 390, "height": 844})
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
    for kind, fields, ops in [
        ("detail", {"button": ".note", "result": "#title", "expected": "打开详情"},
         ["click", "visible"]),
        ("visible", {"result": "main h1", "expected": "标题可见"}, ["visible"]),
    ]:
        picker.select_option(kind)
        button = _confirm(panel, fields)
        suite = _download(page, button, tmp_path / f"{kind}.json")
        assert [a["op"] for a in suite["before_restart"][0]["actions"]] == ops


def test_skipped_suite_opens_suggested_template(workbench, browser):
    from playwright.sync_api import expect

    panel, _ = _open(browser.new_page(), workbench, skipped=True)
    expect(panel.locator("select[data-template-kind]")).to_be_visible()
    expect(panel.locator("summary")).to_be_focused()
    assert panel.evaluate(
        "el => el.getBoundingClientRect().top >= "
        "document.querySelector('.stage-head').getBoundingClientRect().bottom - 1"
    )
    expect(panel.locator("button[data-download-suite]")).to_be_disabled()


def test_search_download_runs_in_browser_journey(workbench, browser, tmp_path):
    page = browser.new_page()
    panel, spec_hash = _open(page, workbench, save=False)
    assert panel.locator("select[data-template-kind]").input_value() == "search"
    suite_path = tmp_path / "search.json"
    suite = _download(page, _confirm(panel, _SEARCH), suite_path)
    assert suite["before_restart"] == [{
        "expected": _SEARCH["expected"],
        "actions": [
            {"op": "fill", "selector": "#query", "value": "桂花"},
            {"op": "click", "selector": "#search"},
            {"op": "visible", "selector": "#match"},
        ],
    }]
    workspace = tmp_path / "product"
    workspace.mkdir()
    (workspace / "index.html").write_text(
        """<!doctype html><meta charset="utf-8"><input id="query">
        <button id="search">搜索</button><article id="match" hidden>桂花拿铁</article>
        <script>document.querySelector('#search').onclick = () => {
          const query = document.querySelector('#query').value;
          document.querySelector('#match').hidden = query !== '桂花';
        };</script>""", encoding="utf-8",
    )
    journey = BrowserJourney(suite_path, workspace, spec_hash)
    handler = partial(SimpleHTTPRequestHandler, directory=workspace)
    # probe() opens its own sync Playwright runtime, so keep it off the fixture's event loop.
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, ThreadPoolExecutor(2) as pool:
        pool.submit(server.serve_forever, 0.02)
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            pool.submit(journey.probe, url, 1, tmp_path / "result.png").result()
        finally:
            server.shutdown()
    assert journey.problem is None
    assert [check["status"] for check in journey.checks] == ["passed"]
    assert journey.shot_hash


@pytest.mark.parametrize(("approved", "kind"), [(False, "web_app"), (True, "cli")])
def test_download_requires_approved_web_app(workbench, browser, approved, kind):
    from playwright.sync_api import expect

    panel, _ = _open(browser.new_page(), workbench, approved=approved, kind=kind)
    expect(panel.locator("button[data-download-suite]")).to_have_count(0)
    expect(panel.locator("input")).to_have_count(0)
    expect(panel.locator("select[data-template-kind]")).to_have_count(int(kind == "web_app"))

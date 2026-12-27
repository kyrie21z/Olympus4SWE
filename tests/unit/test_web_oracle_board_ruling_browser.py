"""Playwright E2E tests for Ticket T4 (#105): Scoped Issue Oracle modal & Quick Ruling Drawer.

Run with:
    TMPDIR=/tmp uv run --with playwright pytest \\
        tests/unit/test_web_oracle_board_ruling_browser.py -q
"""

from __future__ import annotations

import importlib
import os
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from olympus.core.contracts import (
    AcceptanceCheck,
    AmbiguityItem,
    ApprovalDecision,
    ApprovalRecord,
    ApprovalTarget,
    CheckKind,
    GoalSpec,
    RequirementItem,
    RunStatus,
    TaskNode,
    TaskPlan,
    TaskStatus,
)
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
        yield store, workspace, f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        supervisor.shutdown()


def test_issue_oracle_modal_scoped_creation_and_error_resilience(
    board_server, browser, tmp_path: Path
):
    store, workspace, url = board_server
    default_ws = httpx.get(f"{url}/api/workspaces").json()["workspaces"][0]

    populated_dir = tmp_path / "already-populated"
    populated_dir.mkdir()
    (populated_dir / "README.md").write_text("existing files\n", encoding="utf-8")
    fresh_greenfield = tmp_path / "voice-cli-new"

    page = browser.new_page(viewport={"width": 1440, "height": 900})
    expect = playwright.expect
    page.goto(f"{url}/runs")

    page.locator("#workspace-switcher").select_option(default_ws["workspace_id"])
    page.locator("#btn-issue-oracle").click()
    dialog = page.locator("#new-run-dialog")
    expect(dialog).to_be_visible()

    expect(dialog.locator("[data-scope-mode='brownfield']")).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(dialog.locator("#new-run-workspace")).to_have_value(default_ws["workspace_id"])

    dialog.locator("[data-task-type='fix']").click()
    expect(dialog.locator("#new-run-workflow-meta")).to_contain_text("repo_fast_patch")

    dialog.locator("#new-run-base-ref").fill("main")
    dialog.locator("#new-run-scope-paths").fill("src/app.py")
    dialog.locator("#new-run-title").fill("Fix write_scope guard")
    dialog.locator("#new-run-input").fill("Ensure write_scope rejects path traversal cleanly.")
    with page.expect_response(
        lambda res: res.url.endswith("/api/runs") and res.request.method == "POST"
    ) as resp_info:
        dialog.locator("#new-run-submit").click()
    assert resp_info.value.status == 200
    brownfield_run_id = resp_info.value.json()["run_id"]
    expect(dialog).to_be_hidden()

    card = page.locator(f".oracle-card[data-run-id='{brownfield_run_id}']")
    expect(card).to_be_visible()
    expect(card).to_have_attribute("data-mode", "brownfield")
    expect(card).to_contain_text("Fix")
    snap = store.get_run(brownfield_run_id)
    assert snap["workspace_mode"] == "brownfield"
    assert snap["task_type"] == "fix"
    assert snap["base_ref"] == "main"
    assert snap["scope_paths"] == ["src/app.py"]
    assert snap["workflow_name"] == "repo_fast_patch"

    page.locator("#btn-issue-oracle").click()
    expect(dialog).to_be_visible()
    dialog.locator("#new-run-workspace").select_option("__custom__")
    dialog.locator("#new-run-workspace-root").fill(str(tmp_path / "missing-repo"))
    dialog.locator("#new-run-title").fill("Preserve Draft Title")
    draft_prompt = "Preserve this exact prompt across 400 validation errors."
    dialog.locator("#new-run-input").fill(draft_prompt)
    with page.expect_response(
        lambda res: res.url.endswith("/api/runs") and res.request.method == "POST"
    ) as bad_brownfield:
        dialog.locator("#new-run-submit").click()
    assert bad_brownfield.value.status == 400
    expect(dialog).to_be_visible()
    expect(dialog.locator("#new-run-error")).to_be_visible()
    expect(dialog.locator("#new-run-error")).to_contain_text("not found")
    expect(dialog.locator("#new-run-title")).to_have_value("Preserve Draft Title")
    expect(dialog.locator("#new-run-input")).to_have_value(
        "Preserve this exact prompt across 400 validation errors."
    )

    dialog.locator("[data-scope-mode='greenfield']").click()
    dialog.locator("[data-task-type='feature']").click()
    expect(dialog.locator("#new-run-workflow-meta")).to_contain_text("full_sdlc_tdd")
    dialog.locator("#new-run-greenfield-path").fill(str(populated_dir))
    with page.expect_response(
        lambda res: res.url.endswith("/api/runs") and res.request.method == "POST"
    ) as bad_greenfield:
        dialog.locator("#new-run-submit").click()
    assert bad_greenfield.value.status == 400
    expect(dialog).to_be_visible()
    expect(dialog.locator("#new-run-error")).to_contain_text("must be empty")
    expect(dialog.locator("#new-run-title")).to_have_value("Preserve Draft Title")
    expect(dialog.locator("#new-run-input")).to_have_value(
        "Preserve this exact prompt across 400 validation errors."
    )

    dialog.locator("#new-run-greenfield-path").fill(str(fresh_greenfield))
    with page.expect_response(
        lambda res: res.url.endswith("/api/runs") and res.request.method == "POST"
    ) as ok_greenfield:
        dialog.locator("#new-run-submit").click()
    assert ok_greenfield.value.status == 200
    greenfield_run_id = ok_greenfield.value.json()["run_id"]
    expect(dialog).to_be_hidden()
    assert fresh_greenfield.is_dir()

    gf_card = page.locator(f".oracle-card[data-run-id='{greenfield_run_id}']")
    expect(gf_card).to_be_visible()
    expect(gf_card).to_have_attribute("data-mode", "greenfield")
    ws_names = [ws["name"] for ws in httpx.get(f"{url}/api/workspaces").json()["workspaces"]]
    assert "voice-cli-new" in ws_names

    page.locator("#workspace-switcher").select_option("")
    page.locator("#btn-issue-oracle").click()
    expect(dialog).to_be_visible()
    dialog.locator("[data-scope-mode='spec_only']").click()
    dialog.locator("[data-task-type='blueprint']").click()
    expect(dialog.locator("#new-run-workflow-meta")).to_contain_text("product_blueprint")
    dialog.locator("#new-run-title").fill("Billing API Spec")
    dialog.locator("#new-run-input").fill("Draft a read-only billing API specification.")
    with page.expect_response(
        lambda res: res.url.endswith("/api/runs") and res.request.method == "POST"
    ) as ok_spec:
        dialog.locator("#new-run-submit").click()
    assert ok_spec.value.status == 200
    spec_run_id = ok_spec.value.json()["run_id"]
    expect(dialog).to_be_hidden()
    spec_card = page.locator(f".oracle-card[data-run-id='{spec_run_id}']")
    expect(spec_card).to_be_visible()
    expect(spec_card).to_have_attribute("data-mode", "spec_only")
    assert store.get_run(spec_run_id)["workflow_name"] == "product_blueprint"
    page.close()


def test_issue_oracle_benchmark_sample_disclosure_and_advanced_overrides(board_server, browser):
    _, _, url = board_server
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    expect = playwright.expect
    page.goto(f"{url}/runs")

    page.locator("#btn-issue-oracle").click()
    dialog = page.locator("#new-run-dialog")
    expect(dialog).to_be_visible()

    advanced = dialog.locator("#new-run-advanced")
    benchmark = dialog.locator("#new-run-benchmark-disclosure")
    expect(advanced).to_have_js_property("open", False)
    expect(benchmark).to_have_js_property("open", False)

    benchmark.locator("summary").click()
    expect(benchmark).to_have_js_property("open", True)
    dialog.locator("#new-run-demo").select_option("B-001")
    expect(dialog.locator("#new-run-demo-banner")).to_be_visible()
    expect(dialog.locator("#new-run-demo-note")).to_be_visible()
    assert dialog.locator("#new-run-title").input_value().strip() != ""
    assert dialog.locator("#new-run-input").input_value().strip() != ""

    dialog.locator("#btn-clear-demo").click()
    expect(dialog.locator("#new-run-demo-banner")).to_have_count(0)
    expect(dialog.locator("#new-run-workspace")).to_be_visible()

    advanced.locator("summary").click()
    expect(advanced).to_have_js_property("open", True)
    for control_id in (
        "#new-run-workflow",
        "#new-run-provider",
        "#new-run-model",
        "#new-run-worker-driver",
        "#new-run-reviewer-driver",
    ):
        expect(dialog.locator(control_id)).to_be_visible()
    page.close()


@pytest.mark.parametrize(
    ("override", "expected"), [("", "full_sdlc_tdd"), ("investigate", "investigate")]
)
def test_workflow_library_does_not_override_issue_oracle(board_server, browser, override, expected):
    store, _, url = board_server
    page = browser.new_page()
    expect = playwright.expect
    submissions = []
    page.on("request", lambda request: submissions.append(request.post_data_json)
            if request.method == "POST" and request.url == f"{url}/api/runs" else None)
    page.goto(f"{url}/runs?lang=zh")
    page.locator("#btn-issue-oracle").click()
    form = page.get_by_role("dialog", name="发起 Oracle", exact=True)
    form.locator("#new-run-input").fill("核对搜索逻辑和已有测试。")
    summary = form.locator("#new-run-workflow-meta")
    if override:
        form.locator("#new-run-advanced summary").click()
        form.locator("#new-run-workflow").select_option(override)
        expect(summary).to_contain_text("采用手动指定的工作流")
        expect(summary).to_contain_text("只读运行")
    else:
        expect(summary).to_contain_text("任务类型自动选择")
        expect(summary).to_contain_text("可能修改代码")

    expect(summary).to_contain_text(expected)
    form.get_by_role("button", name="打开工作流库", exact=True).click()
    library = page.get_by_role("dialog", name="工作流库", exact=True)
    preview = library.get_by_role("combobox", name="预览工作流")
    expect(preview).to_have_value(expected)
    preview.select_option("pstack_craft")
    library.get_by_role("combobox", name="定位工作流节点").select_option("architect")
    library.get_by_role("button", name="工作流对照").click()
    library.get_by_label("右侧工作流").select_option("investigate")
    library.get_by_role("button", name="交换两侧").click()
    expect(library.get_by_label("左侧工作流")).to_have_value("investigate")
    expect(library.get_by_role("table")).to_contain_text("架构草图")
    library.get_by_role("button", name="关闭工作流库", exact=True).click()

    expect(library).to_be_hidden()
    expect(form).to_be_visible()
    expect(form.locator("#new-run-input")).to_have_value("核对搜索逻辑和已有测试。")
    expect(form.locator("#new-run-workflow")).to_have_value(override)
    expect(summary).to_contain_text(expected)
    assert not submissions
    with page.expect_response(
        lambda response: response.url == f"{url}/api/runs" and response.request.method == "POST"
    ) as started:
        form.locator("#new-run-submit").click()
    assert started.value.ok, started.value.text()
    assert len(submissions) == 1
    assert submissions[0].get("workflow_name", "") == override
    assert store.get_run(started.value.json()["run_id"])["workflow_name"] == expected
    page.close()


def test_compare_workflows_requires_explicit_choice_and_submit(board_server, browser):
    store, _, url = board_server
    page = browser.new_page()
    expect = playwright.expect
    writes = []
    page.on("request", lambda req: writes.append(req.url) if req.method == "POST" else None)
    page.goto(f"{url}/runs?lang=zh")
    page.locator("#btn-issue-oracle").click()
    form = page.locator("#new-run-dialog")
    summary = form.locator("#new-run-workflow-meta")
    form.locator("#new-run-input").fill("只查搜索失败的原因，暂不改代码")
    expect(summary.locator(".workflow-choice").first).to_contain_text("investigate")
    expect(summary.locator(".oracle-workflow-name")).to_contain_text("full_sdlc_tdd")
    expect(summary.get_by_role("alert")).to_contain_text("需求限制了代码写入")
    expect(form.locator("#new-run-submit")).to_be_disabled()
    expect(summary).to_contain_text("需求确认 · 架构确认 · 计划确认")
    compare = summary.get_by_role("button", name="查看方案差异")
    library = page.locator("#workflow-library-dialog")
    compare.click()
    expect(library.get_by_label("左侧工作流")).to_have_value("investigate")
    expect(library.get_by_label("右侧工作流")).to_have_value("product_blueprint")
    expect(library.get_by_role("table")).to_contain_text("无任务 DAG")
    library.get_by_label("右侧工作流").select_option("full_sdlc_tdd")
    library.get_by_role("button", name="用于本次任务").click()
    expect(form.locator("#new-run-workflow")).to_have_value("investigate")
    expect(summary).to_contain_text("采用手动指定")
    summary.get_by_role("button", name="恢复默认").click()
    expect(form.locator("#new-run-workflow")).to_have_value("")
    form.locator("[data-scope-mode='spec_only']").click()
    compare.click()
    library.get_by_label("右侧工作流").select_option("full_sdlc_tdd")
    expect(library).to_contain_text("请先选择执行工作区")
    library.get_by_label("右侧工作流").select_option("pstack_hillclimb")
    expect(library).to_contain_text("需另行提供基准配置")
    expect(library.get_by_role("button", name="用于本次任务")).to_have_count(0)
    library.get_by_role("button", name="关闭工作流库").click()
    form.locator("[data-scope-mode='brownfield']").click()
    summary.get_by_role("button", name="采用首选").click()
    expect(form.locator("#new-run-submit")).to_be_enabled()
    assert not writes
    with page.expect_response(
        lambda res: res.url == f"{url}/api/runs" and res.request.method == "POST"
    ) as started:
        form.locator("#new-run-submit").click()
    assert started.value.ok, started.value.text()
    assert store.get_run(started.value.json()["run_id"])["workflow_name"] == "investigate"
    assert len(writes) == 1
    page.close()


def test_full_review_uses_one_workflow_for_preview_and_submit(board_server, browser):
    store, _, url = board_server
    page = browser.new_page(viewport={"width": 1440, "height": 980})
    expect = playwright.expect
    submissions = []
    page.on("request", lambda req: submissions.append(req.post_data_json)
            if req.method == "POST" and req.url == f"{url}/api/runs" else None)
    page.goto(f"{url}/runs?lang=zh")
    page.locator("#btn-issue-oracle").click()
    form = page.locator("#new-run-dialog")
    intent = form.locator("#new-run-input")
    intent.fill("小黑书需要图文发布、搜索、收藏与私有草稿。")
    current = form.locator(".oracle-workflow-name code")
    toggle = form.get_by_role("checkbox", name="完整需求评审", exact=True)
    expect(toggle).not_to_be_checked()
    expect(current).to_have_text("full_sdlc_tdd")
    toggle.check()
    expect(current).to_have_text("full_sdlc_tdd_review")
    expect(form.locator("#new-run-workflow-meta dl")).to_contain_text("需求对齐 → 多维评审")
    expect(form.locator("#new-run-workflow-meta dl")).to_contain_text("3 道关口")
    expect(form.locator("#new-run-review-note")).to_contain_text("增加模型用量")
    form.get_by_role("button", name="打开工作流库").click()
    library = page.locator("#workflow-library-dialog")
    expect(library.get_by_label("预览工作流")).to_have_value("full_sdlc_tdd_review")
    library.get_by_label("预览工作流").select_option("investigate")
    library.get_by_role("button", name="关闭工作流库").click()
    expect(toggle).to_be_checked()
    toggle.uncheck()
    expect(current).to_have_text("full_sdlc_tdd")
    form.locator("[data-scope-mode='spec_only']").click()
    expect(toggle).to_have_count(0)
    form.locator("[data-scope-mode='brownfield']").click()
    form.locator("#new-run-advanced summary").click()
    form.locator("#new-run-workflow").select_option("full_sdlc_tdd_review")
    expect(toggle).to_be_checked()
    intent.fill("只查搜索失败的原因，暂不改代码")
    expect(form.locator("#new-run-submit")).to_be_disabled()
    intent.fill("小黑书需要图文发布与收藏。")
    page.set_viewport_size({"width": 375, "height": 820})
    assert form.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert not submissions
    with page.expect_response(
        lambda res: res.url == f"{url}/api/runs" and res.request.method == "POST"
    ) as started:
        form.locator("#new-run-submit").click()
    assert started.value.ok, started.value.text()
    assert len(submissions) == 1
    assert submissions[0]["workflow_name"] == "full_sdlc_tdd_review"
    assert store.get_run(started.value.json()["run_id"])["workflow_name"] == "full_sdlc_tdd_review"
    page.close()


def test_workflow_advice_compares_candidates_and_keeps_manual_choice(board_server, browser):
    _, _, url = board_server
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    expect = playwright.expect
    writes = []
    page.on("request", lambda req: writes.append(req.url) if req.method == "POST" else None)
    page.goto(f"{url}/runs?lang=zh")
    page.locator("#btn-issue-oracle").click()
    form = page.locator("#new-run-dialog")
    summary = form.locator("#new-run-workflow-meta")
    intent = form.locator("#new-run-input")
    intent.fill("实现搜索接口，只查询已发布的文章")
    expect(summary.locator(".workflow-choice").first).to_contain_text("full_sdlc_tdd")
    expect(form.locator("#new-run-submit")).to_be_enabled()
    intent.fill("先给社区网站设计架构，暂不编写代码")
    expect(summary.locator(".workflow-choice").first).to_contain_text("product_blueprint")
    expect(form.locator("#new-run-submit")).to_be_disabled()
    intent.fill("我想开发一个支持图文发布、收藏、搜索和个人草稿的社区网站。")
    choices = summary.locator(".workflow-choice code")
    expect(choices).to_have_text(["full_sdlc_tdd", "product_blueprint"])
    expect(summary).to_contain_text("多个业务模块")
    expect(summary).to_contain_text("3 道关口")
    expect(summary).to_contain_text("可能修改代码")
    expect(summary.locator(".oracle-workflow-name")).to_contain_text("full_sdlc_tdd")
    summary.get_by_role("button", name="采用备选").click()
    expect(form.locator("#new-run-workflow")).to_have_value("product_blueprint")
    expect(summary.locator("dl")).to_contain_text("仅规划，不改代码")
    summary.get_by_role("button", name="查看方案差异").click()
    library = page.locator("#workflow-library-dialog")
    expect(library.get_by_label("左侧工作流")).to_have_value("full_sdlc_tdd")
    expect(library.get_by_label("右侧工作流")).to_have_value("product_blueprint")
    expect(library.locator("tfoot td").last).to_contain_text("当前选择")
    library.get_by_role("button", name="关闭工作流库").click()
    intent.fill("只做规划，先比较多方案的架构取舍")
    expect(choices).to_have_text(["deliberative_blueprint", "product_blueprint"])
    expect(form.locator("#new-run-workflow")).to_have_value("product_blueprint")
    intent.fill("修复搜索页的异常")
    expect(choices).to_have_text(["pstack_bugfix", "investigate"])
    intent.fill("重构已有网站")
    expect(choices).to_have_text(["pstack_craft", "product_blueprint"])
    page.set_viewport_size({"width": 375, "height": 820})
    assert form.evaluate("el => el.scrollWidth <= el.clientWidth")
    intent.fill("")
    expect(choices).to_have_count(0)
    assert not writes
    page.close()


def test_adaptive_blueprint_depth_preserves_choice_and_submits_preview(board_server, browser):
    store, _, url = board_server
    page = browser.new_page(viewport={"width": 1440, "height": 1050})
    expect = playwright.expect
    writes = []
    page.on("request", lambda req: writes.append(req) if req.method == "POST" else None)
    page.goto(f"{url}/runs?lang=zh")
    page.locator("#btn-issue-oracle").click()
    form = page.locator("#new-run-dialog")
    intent = form.locator("#new-run-input")
    depth = form.locator(".workflow-depth")
    current = form.locator(".oracle-workflow-name code")
    intent.fill("只查权限异常原因，暂不改代码")
    expect(depth).to_have_count(0)
    form.locator("[data-scope-mode='spec_only']").click()
    intent.fill("修改按钮颜色")
    expect(depth).to_contain_text("快速需求确认")
    expect(current).to_have_text("product_blueprint")
    intent.fill("增加收藏功能")
    expect(depth).to_contain_text("产品与 QA")
    expect(current).to_have_text("product_blueprint")
    intent.fill("开发图文社区")
    expect(depth).to_contain_text("三视角评审")
    expect(current).to_have_text("deliberative_blueprint")
    form.get_by_role("button", name="采用备选").click()
    intent.fill("修改按钮颜色并检查权限、并发和数据一致性")
    expect(depth).to_contain_text("风险挑战与复验")
    expect(depth).to_contain_text("权限边界 / 并发冲突 / 数据一致性")
    expect(current).to_have_text("product_blueprint")
    form.get_by_role("button", name="恢复默认").click()
    expect(current).to_have_text("deliberative_blueprint")
    intent.fill("Change button color")
    expect(current).to_have_text("product_blueprint")
    intent.fill("开发图文社区，不要多体讨论")
    expect(current).to_have_text("product_blueprint")
    intent.fill("开发图文社区，明确草稿访问权限和并发写入的数据一致性")
    expect(current).to_have_text("deliberative_blueprint")
    expect(depth).to_contain_text("模型用量")
    assert not writes
    with page.expect_response(
        lambda res: res.url.endswith("/api/runs") and res.request.method == "POST"
    ) as started:
        form.locator("#new-run-submit").click()
    assert started.value.ok, started.value.text()
    assert started.value.request.post_data_json["workflow_name"] == "deliberative_blueprint"
    saved = store.get_run(started.value.json()["run_id"])
    assert saved["workflow_name"] == "deliberative_blueprint"
    page.close()


def test_clarify_panel_hides_after_spec_approval_even_with_unanswered_non_blocking_ambiguity(
    board_server, browser
):
    store, _, url = board_server
    run_id = store.create_run(
        run_id="run-post-spec-nonblocking",
        title="BlackNote Post-Approval Delivery",
        workflow_name="full_sdlc_tdd",
    )
    spec = GoalSpec(
        spec_id="spec-blacknote-v2",
        version=2,
        goal="Deliver BlackNote web app.",
        requirements=[
            RequirementItem(
                id="R1",
                description="Web app boots cleanly",
                acceptance_criteria=["GET / returns 200"],
            )
        ],
        open_ambiguities=[
            AmbiguityItem(
                id="A1-blocking",
                question="Deliver web UI?",
                impact="Scope",
                options=["Full Web UI"],
                default_assumption="Full Web UI",
                blocking=True,
                answer="Full Web UI",
            ),
            AmbiguityItem(
                id="A2-nonblocking",
                question="Allow anonymous read?",
                impact="Auth policy",
                options=["Allow anonymous", "Require login"],
                default_assumption="Allow anonymous",
                blocking=False,
                answer=None,
            ),
        ],
    )
    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="spec.clarification_note",
        actor="human",
        payload={"feedback": "Keep browser waterfall UI"},
    )
    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="spec.resynthesized",
        actor="align",
        payload={"spec_version": 2},
    )
    store.save_spec(run_id, spec)
    store.set_run_status(run_id, RunStatus.AWAITING_HUMAN)

    page = browser.new_page(viewport={"width": 1440, "height": 900})
    expect = playwright.expect

    # Before GoalSpec approval (Stage 1): ClarifyPanel is visible for optional clarification/notes.
    page.goto(f"{url}/?run={run_id}#topology")
    expect(page.locator("#clarify-panel")).to_be_visible()
    expect(page.locator("#btn-clarify-submit")).to_be_visible()
    expect(page.locator("#clarify-notes")).to_contain_text("Keep browser waterfall UI")

    # Approve GoalSpec and advance to delivery review: ClarifyPanel must hide in Cockpit & Drawer.
    store.record_approval(
        ApprovalRecord(
            run_id=run_id,
            target=ApprovalTarget.GOAL_SPEC,
            target_id=spec.spec_id,
            target_hash=spec.content_hash,
            approver="human",
            decision=ApprovalDecision.APPROVED,
        )
    )
    plan = TaskPlan(
        spec_id=spec.spec_id,
        spec_hash=spec.content_hash,
        tasks=[
            TaskNode(
                task_id="T1",
                title="Implement BlackNote",
                objective="Deliver the web app",
                requirement_refs=["R1"],
                write_scope=["src/app.py"],
                status=TaskStatus.ACCEPTED,
                acceptance_checks=[
                    AcceptanceCheck(
                        id="T1-REV",
                        kind=CheckKind.INDEPENDENT_REVIEW,
                        description="Verify implementation",
                        passed=True,
                    )
                ],
            )
        ],
    )
    store.save_plan(run_id, plan)
    store.record_approval(
        ApprovalRecord(
            run_id=run_id,
            target=ApprovalTarget.TASK_PLAN,
            target_id=plan.plan_id,
            target_hash=plan.content_hash,
            approver="human",
            decision=ApprovalDecision.APPROVED,
        )
    )
    store.append_event(
        run_id=run_id,
        stage="execute",
        event_type="product.verified",
        actor="verify_product",
        payload={
            "passed": False,
            "summary": "Delivery check needs human review",
            "failures": ["repro check failed"],
            "checks": [],
        },
    )
    store.append_event(
        run_id=run_id,
        stage="execute",
        event_type="session.paused",
        actor="orchestrate",
        payload={"pause_kind": "blocked", "reason": "Delivery check failed"},
    )

    page.reload()
    expect(page.locator('#hitl-banner[data-kind="review_delivery"]')).to_be_visible()
    expect(page.locator("#clarify-panel")).to_be_hidden()

    page.close()


def test_pstack_craft_paused_clarify_form_visible_and_submits_in_browser(
    board_server, browser, monkeypatch
):
    """Non-GoalSpec pstack_craft paused for clarification renders and submits the clarify form."""
    store, _, url = board_server

    def _seed_paused_craft(run_id: str, title: str) -> str:
        store.create_run(run_id=run_id, title=title, workflow_name="pstack_craft")
        store.append_event(
            run_id=run_id,
            stage="graph",
            event_type="graph.paused",
            actor="workflow_engine",
            payload={
                "node": "explore",
                "reason": "Clarify whether integers or floats are supported",
                "pause_kind": "clarify",
            },
        )
        store.set_run_status(
            run_id,
            RunStatus.AWAITING_HUMAN,
            detail={"paused_node": "explore", "reason": "Clarify input types"},
        )
        return run_id

    cockpit_run_id = _seed_paused_craft("run-pstack-craft-cockpit", "Pstack Craft Cockpit Clarify")

    resumed = []

    def advance_fixture(supervisor, run_id, *, sync=False):
        # Exercise the command and projection with deterministic worker timing.
        resumed.append(run_id)
        return {"run_id": run_id}

    monkeypatch.setattr(RunSupervisor, "resume_run", advance_fixture)
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    expect = playwright.expect

    # 1. Main Cockpit detail view must render the clarify form and persist submitted note.
    page.goto(f"{url}/?run={cockpit_run_id}#topology")
    expect(page.locator("#clarify-panel")).to_be_visible()
    page.locator("#clarify-note-input").fill("Support integers only")
    with page.expect_response(f"{url}/api/runs/{cockpit_run_id}/command") as cockpit_command:
        page.locator("#btn-clarify-submit").click()
    assert cockpit_command.value.status == 200
    expect(page.locator("#clarify-notes")).to_contain_text("Support integers only")
    assert resumed == [cockpit_run_id]

    cockpit_events = [
        ev
        for ev in store.list_events(cockpit_run_id)
        if ev.event_type == "craft.clarification_recorded"
    ]
    assert len(cockpit_events) == 1
    assert cockpit_events[0].payload["note"] == "Support integers only"

    # 3. Once explore emits craft.evidence_recorded, earlier notes project as consumed.
    store.append_event(
        run_id=cockpit_run_id,
        stage="craft",
        event_type="craft.evidence_recorded",
        actor="prometheus",
        payload={"summary": "Explored after clarification"},
    )
    page.reload()
    expect(page.locator(".clarify-note-pill[data-consumed='true']")).to_have_count(1)
    page.close()


def test_pstack_hillclimb_blocked_pause_renders_reason_card_and_surfaces_in_review_and_events(
    board_server, browser
):
    """Issue #578: non-clarification hillclimb pause hides clarify form and shows reason."""
    store, _, url = board_server
    run_id = "run-pstack-hillclimb-blocked"
    reason = "Failed to freeze harness before iteration 1: missing scripts/eval_metric.py"
    store.create_run(
        run_id=run_id,
        title="Hillclimb freeze blocker",
        workflow_name="pstack_hillclimb",
    )
    store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.node_started",
        actor="workflow_engine",
        payload={"node": "hillclimb", "kind": "hillclimb_loop"},
    )
    store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.node_paused",
        actor="workflow_engine",
        payload={"node": "hillclimb", "reason": reason},
    )
    paused_ev = store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.paused",
        actor="workflow_engine",
        payload={"node": "hillclimb", "reason": reason},
    )
    store.set_run_status(
        run_id,
        RunStatus.AWAITING_HUMAN,
        actor="supervisor",
        stage="graph",
        detail={"paused_node": "hillclimb", "pause_reason": reason},
    )

    page = browser.new_page(viewport={"width": 1440, "height": 900})
    expect = playwright.expect

    page.goto(f"{url}/?run={run_id}&lang=en#topology")
    expect(page.locator("#clarify-panel")).to_be_hidden()
    expect(page.locator("#pause-reason-card")).to_be_visible()
    expect(page.locator("#pause-reason-stage")).to_contain_text("hillclimb")
    expect(page.locator("#pause-reason-kind")).to_contain_text("Blocked")
    expect(page.locator("#pause-reason-message")).to_contain_text(reason)
    expect(page.locator("#pause-reason-event-ref")).to_contain_text(f"#{paused_ev.event_seq}")

    # Failure review counts the blocked pause instead of 0 failures / 0 human intervention.
    page.get_by_role("button", name="Failure review").click()
    replay = page.get_by_role("dialog", name="Failure review")
    expect(replay).to_be_visible()
    expect(replay.get_by_role("button", name="Failures 1")).to_be_visible()
    expect(replay.get_by_role("button", name="Human intervention 1")).to_be_visible()
    expect(replay.locator(".incident-card")).to_have_count(1)
    expect(replay.locator(".incident-card")).to_contain_text("hillclimb")
    expect(replay.locator(".incident-card")).to_contain_text(reason)
    replay.get_by_role("button", name="Back to live").click()

    # Clicking the event reference opens Event browser with the pause payload reason preserved.
    page.locator("#pause-reason-event-ref").click()
    panel = page.get_by_role("region", name="Run events")
    expect(panel).to_be_visible()
    row = panel.locator(f'.event-browser-list > li[data-event-seq="{paused_ev.event_seq}"]')
    expect(row).to_have_count(1)
    expect(row).to_contain_text(reason)
    page.close()

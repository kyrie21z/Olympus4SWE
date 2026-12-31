"""Playwright E2E & visual QA for unified right drawer (Side Chat + Diff Tree) & Quote Citation."""

from __future__ import annotations

import importlib
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from olympus.core.contracts import ProjectRecord
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.providers.types import LLMResponse, MockLLMProvider, UsageStats
from olympus.session.zeus import ZeusConfig, ZeusService
from olympus.web.server import AriadneApp, create_fastapi_app

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _seed_dirty_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "qa@olympus.local")
    _git(repo, "config", "user.name", "Olympus QA")

    (repo / "src" / "olympus" / "web").mkdir(parents=True, exist_ok=True)
    (repo / "web" / "src" / "components").mkdir(parents=True, exist_ok=True)

    (repo / "src" / "olympus" / "web" / "server.py").write_text(
        "def create_app():\n    routes = ['/api/zeus/threads']\n    return routes\n",
        encoding="utf-8",
    )
    (repo / "web" / "src" / "components" / "DiffPanel.tsx").write_text(
        "export function DiffPanel() {\n  return <div>clean</div>;\n}\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: initial snapshot")

    # Staged + unstaged modifications + untracked file across nested folders
    (repo / "src" / "olympus" / "web" / "server.py").write_text(
        "def create_app():\n"
        "    routes = [\n"
        "        '/api/zeus/threads',\n"
        "        '/api/zeus/side-chat',\n"
        "        '/api/projects/{slug}/git/diff',\n"
        "    ]\n"
        "    return routes\n",
        encoding="utf-8",
    )
    _git(repo, "add", "src/olympus/web/server.py")

    (repo / "web" / "src" / "components" / "DiffPanel.tsx").write_text(
        "export function DiffPanel({ slug }: { slug: string }) {\n"
        "  return <section data-slug={slug}>Unified Diff File Tree</section>;\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "olympus" / "web" / "project_git_diff.py").write_text(
        '"""Read-only git diff collector."""\n\n'
        "def collect_diff(root: str) -> dict[str, object]:\n"
        "    return {'root': root, 'clean': False}\n",
        encoding="utf-8",
    )


def _start_server(
    tmp_path: Path,
    *,
    zeus_service_factory: Callable[..., Any],
) -> dict[str, Any]:
    repo = tmp_path / "olympus-demo"
    _seed_dirty_git_repo(repo)
    olympus_home = tmp_path / "olympus-home"
    olympus_home.mkdir(parents=True, exist_ok=True)
    store = RunStore(repo / ".olympus" / "state.db")

    # Seed project + initial Zeus thread messages so timeline has rich selectable text
    gstore = GlobalStore(olympus_home / "global.db", read_only=False)
    state_dir = olympus_home / "projects" / "olympus-demo" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    context_path = olympus_home / "context" / "projects" / "olympus-demo.md"
    context_path.parent.mkdir(parents=True, exist_ok=True)
    context_path.write_text("# Olympus Demo\n", encoding="utf-8")
    project = gstore.create_project(
        ProjectRecord(
            project_id="proj-olympus-demo",
            slug="olympus-demo",
            name="Olympus Demo",
            root_path=str(repo.resolve()),
            state_dir=str(state_dir.resolve()),
            context_path=str(context_path.resolve()),
            is_git_repo=True,
            default_branch="main",
        )
    )
    thread = gstore.get_or_create_zeus_thread(title="架构对齐与变更审查")
    gstore.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="请帮我确认右侧抽屉只读 Side Chat 与 Git Diff 文件树的架构边界。",
        project_id=project.project_id,
    )
    first_assistant_msg = gstore.append_zeus_message(
        thread_id=thread.thread_id,
        role="assistant",
        content=(
            "已核对架构边界：只读 Side Chat 复走外部 AgentDriver 的无工具单步回合，"
            "绝不向主线程消息库或 Nyx 记忆写入任何状态；"
            "Git Diff 接口严格限定在已注册项目根目录下只读采集。"
        ),
        project_id=project.project_id,
    )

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
    thread_srv = threading.Thread(target=server.run, daemon=True)
    thread_srv.start()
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
        "thread_id": thread.thread_id,
        "first_assistant_msg_id": first_assistant_msg.message_id,
        "url": f"http://127.0.0.1:{port}",
        "server": server,
        "thread": thread_srv,
    }


def _stop_server(ctx: dict[str, Any]) -> None:
    ctx["server"].should_exit = True
    ctx["thread"].join(timeout=10.0)


def _select_text_in_message(page: Any, message_id: str, needle: str) -> None:
    ok = page.evaluate(
        """([msgId, needle]) => {
            const article = document.querySelector(`[data-message-id="${msgId}"]`);
            if (!article) return false;
            const walker = document.createTreeWalker(article, NodeFilter.SHOW_TEXT);
            let node = walker.nextNode();
            while (node) {
                const text = node.textContent || "";
                const idx = text.indexOf(needle);
                if (idx !== -1) {
                    const range = document.createRange();
                    range.setStart(node, idx);
                    range.setEnd(node, idx + needle.length);
                    const sel = window.getSelection();
                    if (!sel) return false;
                    sel.removeAllRanges();
                    sel.addRange(range);
                    document.dispatchEvent(new Event("selectionchange"));
                    article.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
                    return true;
                }
                node = walker.nextNode();
            }
            return false;
        }""",
        [message_id, needle],
    )
    assert ok, f"Failed to select {needle!r} in message {message_id}"


def _assert_zero_horizontal_overflow(page: Any, selector: str) -> None:
    metrics = page.evaluate(
        """(sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            return {
                scrollWidth: el.scrollWidth,
                clientWidth: el.clientWidth,
                docScrollWidth: document.documentElement.scrollWidth,
                docClientWidth: document.documentElement.clientWidth,
            };
        }""",
        selector,
    )
    assert metrics is not None, f"Element {selector} not found"
    assert metrics["scrollWidth"] <= metrics["clientWidth"] + 1, (
        f"Horizontal overflow on {selector}: {metrics}"
    )
    assert metrics["docScrollWidth"] <= metrics["docClientWidth"] + 1, (
        f"Document horizontal overflow: {metrics}"
    )


def _set_theme(page: Any, theme: str) -> None:
    page.evaluate(
        """(mode) => {
            document.documentElement.dataset.theme = mode;
            localStorage.setItem("ariadne.theme", mode);
        }""",
        theme,
    )
    page.wait_for_timeout(150)


def test_sidechat_diff_tree_and_quote_citation_full_flow(tmp_path: Path, browser: Any) -> None:
    """Verify Quote Citation, Side Chat zero-DB-write, Diff Tree, and light/dark visual QA."""
    provider = MockLLMProvider(
        responses=[
            LLMResponse(
                content="收到引用，我已按只读围栏与路径安全策略记录跟进方案。",
                usage=UsageStats(input_tokens=40, output_tokens=20),
            ),
            LLMResponse(
                content=(
                    "只读追问结论：\n"
                    "- `disable_tools=True` 与 `mcp_servers=[]` 会在驱动层阻断任何工具调用；\n"
                    "- 会话采用 `session_dir=None` 无状态执行，主线程消息库与 Nyx 记忆零变更。"
                ),
                usage=UsageStats(input_tokens=55, output_tokens=32),
            ),
        ]
    )

    def _factory(**kwargs: Any) -> ZeusService:
        olympus_home = kwargs.get("olympus_home") or (tmp_path / "olympus-home")
        return ZeusService(
            provider=provider,
            config=ZeusConfig(
                olympus_home=olympus_home,
                use_external_host_driver=False,
            ),
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    screenshot_dir_env = os.environ.get("OLYMPUS_SIDECHAT_QA_SCREENSHOT_DIR", "").strip()
    screenshot_dir = Path(screenshot_dir_env) if screenshot_dir_env else None
    if screenshot_dir is not None:
        screenshot_dir.mkdir(parents=True, exist_ok=True)

    console_errors: list[str] = []
    page_errors: list[str] = []
    http_errors: list[str] = []

    try:
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "response",
            lambda res: http_errors.append(f"{res.status} {res.url}")
            if res.status >= 400
            else None,
        )

        page.goto(f"{ctx['url']}/")
        first_msg_id = ctx["first_assistant_msg_id"]
        expect(page.locator(f'[data-message-id="{first_msg_id}"]')).to_be_visible()
        expect(page.locator("#zeus-project-context-rail")).to_have_count(0)

        # 1. Text selection -> Portal toolbar -> Quote -> Send -> Highlight source
        _select_text_in_message(
            page,
            first_msg_id,
            "只读 Side Chat 复走外部 AgentDriver 的无工具单步回合",
        )
        toolbar = page.locator('[data-testid="zeus-selection-toolbar"]')
        expect(toolbar).to_be_visible()
        page.locator('[data-testid="zeus-selection-quote-btn"]').click()
        expect(toolbar).to_have_count(0)

        composer_chip = page.locator('[data-testid="zeus-composer-citation-chip"]')
        expect(composer_chip).to_have_count(1)
        expect(composer_chip).to_contain_text("只读 Side Chat")

        page.locator("#zeus-composer-input").fill("请基于这段约束补充单测边界。")
        page.locator("#zeus-composer-send").click()

        msg_citation_chip = page.locator('[data-testid="zeus-message-citation-chip"]').first
        expect(msg_citation_chip).to_be_visible()
        expect(msg_citation_chip).to_have_attribute("data-citation-target", first_msg_id)
        msg_citation_chip.click()
        expect(page.locator(f'[data-message-id="{first_msg_id}"]')).to_have_attribute(
            "data-highlighted", "true"
        )

        # Record main DB message count before Side Chat
        ro_store = GlobalStore(ctx["olympus_home"] / "global.db", read_only=True)
        before_msg_count = len(ro_store.list_zeus_messages(ctx["thread_id"]))

        # 2. Text selection -> Ask in Side Chat -> Send read-only question -> Zero DB writes
        _select_text_in_message(page, first_msg_id, "绝不向主线程消息库或 Nyx 记忆写入任何状态")
        expect(toolbar).to_be_visible()
        page.locator('[data-testid="zeus-selection-sidechat-btn"]').click()

        rail = page.locator("#zeus-project-context-rail")
        expect(rail).to_be_visible()
        expect(page.locator('[data-testid="sidechat-pane"]')).to_be_visible()
        expect(page.locator('[data-testid="sidechat-quote-strip"]')).to_contain_text(
            "绝不向主线程消息库"
        )

        page.locator('[data-testid="sidechat-input"]').fill("无工具只读围栏具体由哪些参数保证？")
        page.locator('[data-testid="sidechat-send-btn"]').click()
        expect(page.locator('[data-testid="sidechat-pane"]')).to_contain_text("disable_tools=True")

        # Verify zero writes to main Zeus thread DB
        after_msg_count = len(ro_store.list_zeus_messages(ctx["thread_id"]))
        assert after_msg_count == before_msg_count, (
            f"Side Chat polluted main thread DB: {before_msg_count} -> {after_msg_count}"
        )

        # Verify zero horizontal overflow in narrow drawer (default 380px)
        _assert_zero_horizontal_overflow(page, "#zeus-project-context-rail")

        # Capture light & dark Side Chat screenshots
        if screenshot_dir is not None:
            _set_theme(page, "light")
            page.screenshot(path=str(screenshot_dir / "sidechat-light.png"))
            _set_theme(page, "dark")
            page.screenshot(path=str(screenshot_dir / "sidechat-dark.png"))
            _set_theme(page, "light")

        # Verify promote to main composer
        page.locator('[data-testid="sidechat-promote-btn"]').click()
        expect(page.locator("#zeus-composer-input")).to_contain_text("disable_tools=True")

        # 3. Switch to Diff File Tree tab -> verify tree, stats, collapse, copy, zero overflow
        page.locator('[data-testid="right-panel-tab-diff"]').click()
        diff_panel = page.locator('[data-testid="diff-panel"]')
        expect(diff_panel).to_be_visible()
        diff_tree = page.locator('[data-testid="diff-file-tree"]')
        expect(diff_tree).to_be_visible()
        expect(diff_tree).to_contain_text("server.py")
        expect(diff_tree).to_contain_text("DiffPanel.tsx")
        expect(diff_tree).to_contain_text("project_git_diff.py")
        expect(diff_panel).to_contain_text("/api/zeus/side-chat")

        # Narrow drawer (380px) must have zero horizontal overflow on Diff tab too
        _assert_zero_horizontal_overflow(page, "#zeus-project-context-rail")

        # Toggle expanded split-pane view for rich Diff File Tree + Diff side-by-side inspection
        page.locator('[data-testid="right-panel-width-toggle"]').click()
        page.wait_for_timeout(150)
        _assert_zero_horizontal_overflow(page, "#zeus-project-context-rail")

        if screenshot_dir is not None:
            _set_theme(page, "light")
            page.screenshot(path=str(screenshot_dir / "diff-tree-light.png"))
            _set_theme(page, "dark")
            page.screenshot(path=str(screenshot_dir / "diff-tree-dark.png"))
            _set_theme(page, "light")

        # Test folder collapse/expand in DiffFileTree
        folder_btn = diff_tree.locator('button[aria-expanded="true"]').first
        expect(folder_btn).to_be_visible()
        folder_btn.click()
        expect(diff_tree.locator('button[aria-expanded="false"]').first).to_be_visible()
        diff_tree.locator('button[aria-expanded="false"]').first.click()

        # Test copy path button exists and is clickable
        copy_btn = diff_tree.locator('[data-diff-copy-path]').first
        expect(copy_btn).to_be_visible()

        # 4. Alt+/ shortcut -> switch to Project Q&A tab -> topbar toggle closes drawer on 1st click
        page.keyboard.press("Alt+Slash")
        expect(page.locator('[data-testid="sidechat-pane"]')).to_be_visible()
        page.locator('[data-testid="right-panel-tab-project-qa"]').click()
        expect(page.locator("#zeus-project-context-rail")).to_have_attribute(
            "data-active-tab", "project_qa"
        )
        page.locator("#zeus-project-rail-topbar-toggle").click()
        expect(page.locator("#zeus-project-context-rail")).to_have_count(0)

        # Alt+/ opens Side Chat again and closes symmetrically
        page.keyboard.press("Alt+Slash")
        expect(page.locator('[data-testid="sidechat-pane"]')).to_be_visible()
        page.keyboard.press("Alt+Slash")
        expect(page.locator("#zeus-project-context-rail")).to_have_count(0)

        # Narrow desktop viewport check (1024px) with drawer open
        page.set_viewport_size({"width": 1024, "height": 768})
        page.locator('[data-testid="zeus-sidechat-topbar-toggle"]').click()
        expect(page.locator("#zeus-project-context-rail")).to_be_visible()
        _assert_zero_horizontal_overflow(page, "#zeus-project-context-rail")

        assert not console_errors, f"Console errors: {console_errors}"
        assert not page_errors, f"Page errors: {page_errors}"
        assert not http_errors, f"HTTP >= 400 errors: {http_errors}"
    finally:
        _stop_server(ctx)

"""Playwright E2E tests for sidebar hierarchy indentation, fonts, and custom project icons."""

from __future__ import annotations

import importlib
import os
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from olympus.core.contracts import ProjectRecord, RunStatus
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.web.server import AriadneApp, create_fastapi_app

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)

_PNG_ICON = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x02\x00\x00\x00\x02\x08\x02\x00\x00\x00\xfd\xd4\x9as"
    b"\x00\x00\x00\x14IDATx\x9cc\xf8\xcf\xc0\xc0\xc0\xc0\xc0\xc0\xc0\x00\x00\x00\x13\x00\x05"
    b"\x00\x01\xde\x1d\x96\x9d"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
_SVG_ICON = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
    b'<rect width="24" height="24" rx="6" fill="#0f766e"/>'
    b'<path d="M6 12h12M12 6v12" stroke="#ffffff" stroke-width="2.5" stroke-linecap="round"/>'
    b"</svg>"
)


def _start_server(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "workspace"
    repo.mkdir(parents=True, exist_ok=True)
    olympus_home = tmp_path / "olympus-home"
    olympus_home.mkdir(parents=True, exist_ok=True)
    store = RunStore(repo / ".olympus" / "state.db")

    gstore = GlobalStore(olympus_home / "global.db")
    now = datetime.now(UTC)
    seventeen_hours_ago = now - timedelta(hours=17)

    seeded_projects = [
        (
            "hermes-core",
            "Hermes Core",
            [
                (
                    "run-hermes-wait",
                    "API 契约拍板与路由冻结",
                    RunStatus.AWAITING_HUMAN,
                    now - timedelta(minutes=8),
                ),
                (
                    "run-hermes-done",
                    "上下文压缩回归验收",
                    RunStatus.COMPLETED,
                    seventeen_hours_ago,
                ),
            ],
        ),
        (
            "blacknote-v2",
            "Blacknote",
            [
                (
                    "run-bn-fail",
                    "双栏编辑器同步冲突修复",
                    RunStatus.FAILED,
                    now - timedelta(minutes=20),
                ),
                (
                    "run-bn-live",
                    "离线搜索索引构建",
                    RunStatus.RUNNING,
                    now - timedelta(minutes=2),
                ),
                (
                    "run-bn-done",
                    "夜间主题对比度调优",
                    RunStatus.COMPLETED,
                    seventeen_hours_ago,
                ),
            ],
        ),
        (
            "olympus-web",
            "Olympus Web",
            [
                (
                    "run-web-wait",
                    "侧栏树状缩进与图标方案",
                    RunStatus.AWAITING_HUMAN,
                    now - timedelta(minutes=5),
                ),
                (
                    "run-web-done",
                    "OpenAPI 契约同步检查",
                    RunStatus.COMPLETED,
                    seventeen_hours_ago,
                ),
            ],
        ),
    ]

    for slug, name, runs in seeded_projects:
        proj_root = tmp_path / slug
        proj_root.mkdir(parents=True, exist_ok=True)
        state_dir = olympus_home / "projects" / slug / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        ctx_path = olympus_home / "projects" / slug / "context.md"
        ctx_path.write_text(f"# {name}\n", encoding="utf-8")
        gstore.create_project(
            ProjectRecord(
                slug=slug,
                name=name,
                root_path=str(proj_root.resolve()),
                state_dir=str(state_dir.resolve()),
                context_path=str(ctx_path.resolve()),
            )
        )
        pstore = RunStore(state_dir / "olympus.db")
        for run_id, title, status, updated_at in runs:
            pstore.create_run(
                run_id=run_id,
                workflow_name="full_sdlc",
                workspace_root=str(proj_root.resolve()),
                title=title,
            )
            pstore.set_run_status(run_id, status)
            with pstore._connect() as conn:
                conn.execute(
                    "UPDATE runs SET created_at = ?, updated_at = ? WHERE run_id = ?",
                    (updated_at.isoformat(), updated_at.isoformat(), run_id),
                )
                conn.commit()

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
        "url": f"http://127.0.0.1:{port}",
        "server": server,
        "thread": thread,
        "tmp_path": tmp_path,
    }


def _stop_server(ctx: dict[str, Any]) -> None:
    ctx["server"].should_exit = True
    ctx["thread"].join(timeout=10.0)


def test_sidebar_hierarchy_indentation_chinese_font_and_custom_icons(tmp_path: Path) -> None:
    ctx = _start_server(tmp_path)
    png_file = tmp_path / "custom-logo.png"
    png_file.write_bytes(_PNG_ICON)
    svg_file = tmp_path / "custom-logo.svg"
    svg_file.write_bytes(_SVG_ICON)

    console_errors: list[str] = []
    page_errors: list[str] = []
    bad_responses: list[str] = []

    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch()
            context = browser.new_context(viewport={"width": 1360, "height": 860})
            page = context.new_page()
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "response",
                lambda resp: bad_responses.append(f"{resp.status} {resp.url}")
                if resp.status >= 400 and "/icon/upload" not in resp.url
                else None,
            )

            page.goto(f"{ctx['url']}/?lang=zh", wait_until="networkidle")
            expect = playwright.expect
            if not page.locator("#zeus-active-project-list").is_visible():
                page.locator("#zeus-sidebar-toggle").click()
            expect(page.locator("#zeus-active-project-list")).to_be_visible(timeout=10_000)

            # 1. Default project icons are deterministic initial badges (not generic FolderGit2)
            expect(page.locator('[data-project-icon="hermes-core"]')).to_have_attribute(
                "data-project-icon-kind", "default"
            )
            expect(page.locator('[data-project-icon="hermes-core"]')).to_have_text("H")

            # 2. Expanded project rows have NO redundant left-side StatusDot
            expanded_dots = page.locator('[data-project-row="blacknote-v2"] [data-tone]').count()
            assert expanded_dots == 0, (
                f"Expanded project row must not render StatusDot, got {expanded_dots}"
            )

            # 3. Staircase indentation: child StatusDot X is shifted >= 16px right of parent icon
            for slug in ("hermes-core", "blacknote-v2", "olympus-web"):
                parent_icon_box = page.locator(f'[data-project-icon="{slug}"]').bounding_box()
                child_dot_box = page.locator(
                    f'[data-project-run-list="{slug}"] [data-tone]'
                ).first.bounding_box()
                assert parent_icon_box is not None and child_dot_box is not None
                delta_x = child_dot_box["x"] - parent_icon_box["x"]
                assert delta_x >= 16.0, (
                    f"Expected child run dot >= 16px right of parent icon for {slug}, "
                    f"parent={parent_icon_box['x']:.1f}, child={child_dot_box['x']:.1f}, "
                    f"delta={delta_x:.1f}"
                )

            # 4. Chinese status labels must NOT use monospace font (prevents Songti fallback)
            status_fonts = page.eval_on_selector_all(
                '[data-run-right-slot="status"]',
                """(els) => els.map((el) => ({
                    text: (el.textContent || "").trim(),
                    fontFamily: getComputedStyle(el).fontFamily,
                }))""",
            )
            assert len(status_fonts) >= 3
            for item in status_fonts:
                assert "mono" not in item["fontFamily"].lower(), (
                    f"Chinese status label {item['text']!r} used monospace: "
                    f"{item['fontFamily']}"
                )

            # 5. Sidebar has zero horizontal overflow
            overflow = page.eval_on_selector(
                "#zeus-projects-section",
                "(el) => ({ scrollWidth: el.scrollWidth, clientWidth: el.clientWidth })",
            )
            assert overflow["scrollWidth"] <= overflow["clientWidth"]

            # 6. Collapsing a project reveals compact right-side status dot in resting state
            page.locator('[data-project-toggle="blacknote-v2"]').click()
            page.mouse.move(720, 420)
            page.evaluate("() => document.activeElement?.blur?.()")
            expect(page.locator('[data-project-collapsed-dot="blacknote-v2"]')).to_be_visible()
            page.locator('[data-project-toggle="blacknote-v2"]').click()
            expect(page.locator('[data-project-collapsed-dot="blacknote-v2"]')).to_have_count(0)

            # 7. Switch preset SVG icon + color via direct icon click (must not trigger @mention)
            page.locator('[data-project-icon-trigger="blacknote-v2"]').click()
            picker = page.locator('[data-project-icon-picker="blacknote-v2"]')
            expect(picker).to_be_visible()
            picker.locator('[data-project-icon-color-option="amber"]').click()
            picker.locator('[data-project-icon-preset-option="rocket"]').click()
            expect(page.locator('[data-project-icon="blacknote-v2"]')).to_have_attribute(
                "data-project-icon-kind", "preset"
            )
            expect(page.locator('[data-project-icon="blacknote-v2"]')).to_have_attribute(
                "data-project-icon-preset", "rocket"
            )
            expect(page.locator('[data-project-icon="blacknote-v2"]')).to_have_attribute(
                "data-project-icon-color", "amber"
            )
            page.keyboard.press("Escape")
            expect(picker).to_have_count(0)

            # 8. Upload custom PNG via context menu "更改图标..." -> ProjectIconPicker
            page.locator('[data-project-row="olympus-web"]').hover()
            page.locator('[data-project-menu-trigger="olympus-web"]').click()
            page.locator(
                '[data-project-context-menu="olympus-web"] [data-project-action="change-icon"]'
            ).click()
            web_picker = page.locator('[data-project-icon-picker="olympus-web"]')
            expect(web_picker).to_be_visible()
            web_picker.locator('[data-project-icon-file-input="olympus-web"]').set_input_files(
                str(png_file)
            )
            expect(page.locator('[data-project-icon="olympus-web"]')).to_have_attribute(
                "data-project-icon-kind", "custom"
            )
            expect(web_picker).to_have_count(0)

            # Reload and verify preset + custom PNG persist and load cleanly
            page.reload(wait_until="networkidle")
            if not page.locator("#zeus-active-project-list").is_visible():
                page.locator("#zeus-sidebar-toggle").click()
            expect(page.locator('[data-project-icon="blacknote-v2"]')).to_have_attribute(
                "data-project-icon-preset", "rocket"
            )
            expect(page.locator('[data-project-icon="olympus-web"]')).to_have_attribute(
                "data-project-icon-kind", "custom"
            )
            img_loaded = page.eval_on_selector(
                '[data-project-icon="olympus-web"] img',
                "(img) => img.complete && img.naturalWidth > 0",
            )
            assert img_loaded is True

            # 9. Upload custom SVG icon, verify reload persistence, then reset to default
            page.locator('[data-project-icon-trigger="olympus-web"]').click()
            expect(web_picker).to_be_visible()
            web_picker.locator('[data-project-icon-file-input="olympus-web"]').set_input_files(str(svg_file))
            expect(web_picker).to_have_count(0)
            page.reload(wait_until="networkidle")
            if not page.locator("#zeus-active-project-list").is_visible():
                page.locator("#zeus-sidebar-toggle").click()
            expect(page.locator('[data-project-icon="olympus-web"]')).to_have_attribute(
                "data-project-icon-kind", "custom"
            )
            svg_img_loaded = page.eval_on_selector(
                '[data-project-icon="olympus-web"] img',
                "(img) => img.complete && img.naturalWidth > 0",
            )
            assert svg_img_loaded is True

            # Reset to default
            page.locator('[data-project-icon-trigger="olympus-web"]').click()
            expect(web_picker).to_be_visible()
            web_picker.locator('[data-project-icon-reset="olympus-web"]').click()
            expect(page.locator('[data-project-icon="olympus-web"]')).to_have_attribute(
                "data-project-icon-kind", "default"
            )

            browser.close()
    finally:
        _stop_server(ctx)

    assert not console_errors, f"Unexpected console errors: {console_errors}"
    assert not page_errors, f"Unexpected page errors: {page_errors}"
    assert not bad_responses, f"Unexpected HTTP >= 400 responses: {bad_responses}"

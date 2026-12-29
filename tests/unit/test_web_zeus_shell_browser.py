"""Playwright E2E tests for Phase 2 Zeus-first L1 Workspace, Escalations, Nyx Drawer, and /runs."""

from __future__ import annotations

import importlib
import json
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from olympus.core.contracts import (
    AcceptanceCheck,
    CheckKind,
    DelegationRecord,
    GoalSpec,
    ProjectRecord,
    RequirementItem,
    RunStatus,
    TaskNode,
    TaskPlan,
    TaskStatus,
)
from olympus.core.global_contracts import EscalationPacket, SymmetricOption
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.memory.contracts import DreamReport, MemoryVerificationReport
from olympus.memory.dream import persist_dream_report
from olympus.memory.vault import NyxVault
from olympus.providers.types import LLMResponse, MockLLMProvider, UsageStats
from olympus.session.zeus import ZeusConfig, ZeusEscalationResumeResult, ZeusService
from olympus.web.server import AriadneApp, create_fastapi_app

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


def _start_server(
    tmp_path: Path,
    *,
    zeus_service_factory: Callable[..., Any] | None = None,
):
    repo = tmp_path / "workspace"
    repo.mkdir(parents=True, exist_ok=True)
    olympus_home = tmp_path / "olympus-home"
    store = RunStore(repo / ".olympus" / "state.db")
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


def _seed_ariadne_run(store: RunStore, run_id: str, title: str) -> str:
    store.create_run(run_id=run_id, title=title, workflow_name="full_sdlc_tdd")
    goal = GoalSpec(
        goal=title,
        requirements=[
            RequirementItem(
                id="R1",
                description="Expose typed Zeus stream and Ariadne L2 drilldown",
                acceptance_criteria=["Topology renders cleanly"],
            )
        ],
    )
    store.save_spec(run_id, goal)
    plan = TaskPlan(
        spec_id=goal.spec_id,
        spec_hash=goal.content_hash,
        tasks=[
            TaskNode(
                task_id="T01",
                title="Implement Zeus Web Shell",
                objective="Wire L1 Zeus workspace and L2 Ariadne drilldown",
                requirement_refs=["R1"],
                write_scope=["web/src/App.tsx"],
                status=TaskStatus.RUNNING,
                acceptance_checks=[
                    AcceptanceCheck(
                        id="CHK-1",
                        kind=CheckKind.INDEPENDENT_REVIEW,
                        description="Verify topology link",
                    )
                ],
            )
        ],
    )
    store.save_plan(run_id, plan)
    store.set_run_status(run_id, RunStatus.RUNNING)
    return run_id


def test_zeus_l1_minimal_workspace_engine_pill_and_stream_isolation(
    tmp_path: Path, browser
) -> None:
    ctx = _start_server(tmp_path)
    try:
        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        seen_urls: list[str] = []
        page.on("request", lambda req: seen_urls.append(req.url))

        page.goto(f"{url}/")

        expect(page.locator("body")).to_have_attribute("data-surface", "zeus")
        expect(page.locator("#zeus-shell")).to_be_visible()
        expect(page.locator(".zeus-title")).to_have_text("Zeus · Command")
        expect(page.locator("#zeus-live-capsule")).to_contain_text("0 running · 0 awaiting ruling")
        expect(page.locator("#zeus-composer-input")).to_be_visible()

        # Claude-style 3-state sidebar: default collapsed with anchored top-left toggle,
        # hover peeks without shifting main canvas, mouse leave dismisses, click pins open.
        expect(page.locator("#zeus-shell")).to_have_attribute("data-sidebar", "closed")
        expect(page.locator("#zeus-sidebar-toggle")).to_be_visible()
        toggle_box_closed = page.locator("#zeus-sidebar-toggle").bounding_box()
        page.locator("#zeus-sidebar-toggle").hover()
        expect(page.locator("#zeus-shell")).to_have_attribute("data-sidebar", "peek")
        expect(page.locator("#zeus-sidebar")).to_be_visible()
        expect(page.locator("[data-slot='olympus-mark']").first).to_be_visible()
        page.mouse.move(700, 400)
        expect(page.locator("#zeus-shell")).to_have_attribute("data-sidebar", "closed")

        # Click pins sidebar open while toggle stays anchored at the exact same top-left spot.
        page.locator("#zeus-sidebar-toggle").click()
        expect(page.locator("#zeus-shell")).to_have_attribute("data-sidebar", "open")
        expect(page.locator("#zeus-sidebar")).to_be_visible()
        toggle_box_open = page.locator("#zeus-sidebar-toggle").bounding_box()
        assert toggle_box_closed and toggle_box_open
        assert abs(toggle_box_closed["x"] - toggle_box_open["x"]) <= 1
        assert abs(toggle_box_closed["y"] - toggle_box_open["y"]) <= 1

        # Zero legacy PantheonDock or 3-column OracleBoard on L1 home.
        expect(page.locator("#pantheon-dock")).to_have_count(0)
        expect(page.locator("#oracle-board")).to_have_count(0)
        expect(page.locator("#oracle-board-columns")).to_have_count(0)

        # Inline Composer Model Switcher opens and renders providers, drivers, and budget telemetry.
        page.locator("#zeus-engine-pill").click()
        popover = page.locator("#zeus-engine-popover")
        expect(popover).to_be_visible()
        expect(popover).to_contain_text("pi", timeout=10_000)
        expect(popover).to_contain_text("opencode")
        expect(popover).to_contain_text("$0.00")
        page.keyboard.press("Escape")
        expect(popover).to_have_count(0)

        # L1 Zeus must never connect /api/board/stream or /api/runs/<id>/stream.
        assert not any("/api/board/stream" in u for u in seen_urls)
        assert not any("/api/runs/" in u and "/stream" in u for u in seen_urls)

        # Mobile 375px viewport: clicking pinned toggle collapses cleanly without bounce.
        page.set_viewport_size({"width": 375, "height": 812})
        page.locator("#zeus-sidebar-toggle").click()
        expect(page.locator("#zeus-shell")).to_have_attribute("data-sidebar", "closed")
        assert page.locator("#zeus-composer").evaluate("el => el.scrollWidth <= el.clientWidth + 1")

        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_message_sse_delegation_capsule_l2_drilldown_and_back(
    tmp_path: Path, browser
) -> None:
    run_id = "run-zeus-drill-01"

    def factory(*, olympus_home: Path, record_only: bool = False, **_kwargs: Any) -> ZeusService:
        provider = MockLLMProvider(
            responses=[
                LLMResponse(
                    content="Dispatched Olympus4SWE delegation to Hermes.",
                    usage=UsageStats(input_tokens=12, output_tokens=8),
                )
            ]
        )
        svc = ZeusService(
            provider=provider,
            config=ZeusConfig(olympus_home=olympus_home, record_only=record_only),
        )
        orig_send = svc.send_message

        def wrapped_send(user_message: str, *, thread_id: str | None = None, **send_kwargs: Any):
            result = orig_send(user_message, thread_id=thread_id, **send_kwargs)
            gstore = GlobalStore(olympus_home / "global.db")
            target_tid = result.thread.thread_id
            proj = gstore.find_project("olympus4swe")
            msg = gstore.append_zeus_message(
                thread_id=target_tid,
                role="assistant",
                content="Delegated to Olympus4SWE after recalling Nyx preferences.",
                tool_trace=[
                    {"name": "recall_memory", "arguments": {"query": "zeus frontend"}},
                    {"name": "delegate_to_project", "arguments": {"project_slug": "olympus4swe"}},
                ],
            )
            gstore.create_delegation(
                DelegationRecord(
                    zeus_thread_id=target_tid,
                    zeus_message_id=msg.message_id,
                    project_id=proj.project_id if proj else None,
                    kind="project_hermes",
                    objective="Wire L1 Zeus minimal workspace",
                    status="running",
                    dispatched_run_ids=[run_id],
                    summary="Hermes dispatched Ariadne run",
                )
            )
            return result

        svc.send_message = wrapped_send  # type: ignore[method-assign]
        return svc

    ctx = _start_server(tmp_path, zeus_service_factory=factory)
    try:
        _seed_ariadne_run(ctx["store"], run_id, "Zeus Web Drilldown Run")
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        gstore.create_project(
            ProjectRecord(
                slug="olympus4swe",
                name="Olympus4SWE",
                root_path=str(ctx["repo"]),
                state_dir=str(ctx["repo"] / ".olympus"),
                context_path=str(ctx["olympus_home"] / "context" / "projects" / "olympus4swe.md"),
            )
        )

        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{url}/")

        # Pin sidebar open and click project to insert @olympus4swe mention, then send message.
        page.locator("#zeus-sidebar-toggle").click()
        page.locator("[data-project-slug='olympus4swe']").click()
        composer = page.locator("#zeus-composer-input")
        expect(composer).to_have_value("@olympus4swe ")
        composer.fill("@olympus4swe Wire the Zeus frontend workspace")
        page.locator("#zeus-composer-send").click()

        # Assistant reply + tool summary + Nyx provenance + Delegation capsule stream via SSE.
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Delegated to Olympus4SWE after recalling Nyx preferences.",
            timeout=10_000,
        )
        expect(page.locator(".zeus-tool-summary").first).to_be_visible()
        expect(page.locator(".zeus-nyx-provenance").first).to_be_visible()
        capsule = page.locator(".zeus-delegation-capsule").first
        expect(capsule).to_be_visible()
        expect(capsule).to_contain_text(run_id)

        # Drill down to L2 Ariadne Topology view.
        capsule.get_by_role("button", name="Inspect Topology ↗").click()
        expect(page.locator("body")).to_have_attribute("data-surface", "oracle")
        expect(page.locator("#ariadne-run-detail")).to_be_visible()
        expect(page.locator("#view-topology")).to_be_visible()
        assert f"/runs/{run_id}/topology" in page.url

        # Return cleanly to L1 Zeus via breadcrumb button.
        page.locator("#btn-back-zeus").click()
        expect(page.locator("body")).to_have_attribute("data-surface", "zeus")
        expect(page.locator("#zeus-shell")).to_be_visible()
        page.close()
    finally:
        _stop_server(ctx)


def test_symmetric_escalation_card_profile_save_override_and_peek_reply(
    tmp_path: Path, browser
) -> None:
    def _resume_factory(*, olympus_home: Path, **_kw: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            escalation_resume_bridge=lambda _proj, _pkt, _ruling: ZeusEscalationResumeResult(
                outcome="applied",
                status="running",
                summary="Downstream run resumed with user ruling.",
            ),
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_resume_factory)
    try:
        olympus_home: Path = ctx["olympus_home"]
        gstore = GlobalStore(olympus_home / "global.db")
        project = gstore.create_project(
            ProjectRecord(
                slug="olympus4swe",
                name="Olympus4SWE",
                root_path=str(ctx["repo"]),
                state_dir=str(ctx["repo"] / ".olympus"),
                context_path=str(olympus_home / "context" / "projects" / "olympus4swe.md"),
            )
        )
        thread_main = gstore.get_or_create_zeus_thread(
            thread_id="zeus-thread-main", title="Frontend Redesign", pinned=True
        )
        thread_bg = gstore.get_or_create_zeus_thread(
            thread_id="zeus-thread-bg", title="Billing Migration", pinned=False
        )

        del_main = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread_main.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Frontend Redesign",
                status="awaiting_human",
            )
        )
        del_bg = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread_bg.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Billing Migration",
                status="awaiting_human",
            )
        )

        esc_main = gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread_main.thread_id,
                delegation_id=del_main.delegation_id,
                project_id=project.project_id,
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="How should Zeus stream turn output to Web?",
                options=[
                    SymmetricOption(
                        option_id="A",
                        label="Async job + global SSE",
                        summary="Return turn_id immediately and stream snapshots.",
                        failure_cost="Reconnect needs snapshot resync.",
                        is_do_nothing_baseline=False,
                    ),
                    SymmetricOption(
                        option_id="B",
                        label="Synchronous HTTP wait",
                        summary="Hold POST open until Zeus finishes.",
                        failure_cost="Long tool chains time out.",
                        is_do_nothing_baseline=False,
                    ),
                    SymmetricOption(
                        option_id="C",
                        label="Defer Web integration",
                        summary="Keep CLI-only flow for now.",
                        failure_cost="Contract drift surfaces later.",
                        is_do_nothing_baseline=True,
                    ),
                ],
                hermes_evidence=["Measured 15s turn duration on multi-tool loops"],
                known_limitations=["Requires SSE reconnect handler"],
                residual_risk="Low if snapshot fingerprint is deterministic",
                grounding_refs=["context/profile.md"],
                profile_rule_suggestion="Prefer async turn jobs with global SSE streams.",
            )
        )

        esc_bg = gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread_bg.thread_id,
                delegation_id=del_bg.delegation_id,
                project_id=project.project_id,
                category="decision",
                risk_tier="low",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="Keep legacy CSV billing export?",
                options=[
                    SymmetricOption(
                        option_id="A",
                        label="Keep CSV export",
                        summary="Retain backward-compatible CSV endpoint.",
                        failure_cost="Extra maintenance surface.",
                        is_do_nothing_baseline=True,
                    ),
                    SymmetricOption(
                        option_id="B",
                        label="Drop CSV export",
                        summary="Serve JSON only.",
                        failure_cost="Breaks existing finance scripts.",
                        is_do_nothing_baseline=False,
                    ),
                ],
            )
        )

        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{url}/threads/{thread_main.thread_id}")

        # Topbar live capsule shows 2 awaiting ruling with warn styling.
        capsule = page.locator("#zeus-live-capsule")
        expect(capsule).to_have_attribute("data-pending", "true")
        expect(capsule).to_contain_text("2 awaiting ruling")

        # Symmetric Escalation Ruling Card renders all 3 options with Baseline & Failure cost.
        card = page.locator(f".esc-card[data-escalation-id='{esc_main.escalation_id}']")
        expect(card).to_be_visible()
        expect(card.locator(".esc-option-card")).to_have_count(3)
        expect(card.locator("[data-option-id='C'] .esc-baseline-tag")).to_have_text("Baseline")
        for opt_id in ("A", "B", "C"):
            expect(card.locator(f"[data-option-id='{opt_id}'] .esc-failure-cost")).to_contain_text(
                "Failure cost"
            )

        # Select option A + check Save to profile.md + confirm.
        card.locator("[data-option-id='A']").click()
        card.locator(".esc-profile-check input[type='checkbox']").check()
        card.locator(".esc-confirm-btn").click()

        # Collapses to resolved receipt and writes rule to context/profile.md.
        receipt = page.locator(f".esc-receipt[data-escalation-id='{esc_main.escalation_id}']")
        expect(receipt).to_be_visible(timeout=10_000)
        profile_text = (olympus_home / "context" / "profile.md").read_text(encoding="utf-8")
        assert "Prefer async turn jobs with global SSE streams." in profile_text

        # Override ruling from resolved receipt.
        receipt.locator(".esc-override-toggle").click()
        receipt.locator(".esc-override-form input").nth(0).fill("Use Option B for debugging")
        receipt.locator(".esc-override-form input").nth(1).fill("Simpler local trace")
        receipt.locator(".esc-override-submit").click()
        expect(receipt.locator(".esc-override-form")).to_have_count(0)
        overrides = httpx.get(f"{url}/api/context/overrides").json()["overrides"]
        assert any(o["escalation_id"] == esc_main.escalation_id for o in overrides)

        # After resolving thread_main's escalation, only other-thread esc_bg remains:
        # Composer Dock collapses to a 1-line cross-thread bar (no narrow topbar popover).
        expect(capsule).to_contain_text("1 awaiting ruling", timeout=10_000)
        dock = page.locator("#zeus-escalation-dock")
        expect(dock).to_be_visible()
        expect(dock).to_have_attribute("data-dock-state", "collapsed")
        expect(dock).to_have_attribute("data-dock-scope", "other")
        expect(page.locator("#zeus-peek-popover")).to_have_count(0)

        # Clicking the minimalist topbar status capsule expands the Composer Dock in place
        # so esc_bg can be resolved without leaving thread_main.
        capsule.click()
        expect(dock).to_have_attribute("data-dock-state", "expanded")
        expect(page.locator("#zeus-peek-popover")).to_have_count(0)
        bg_card = dock.locator(f".esc-card[data-escalation-id='{esc_bg.escalation_id}']")
        expect(bg_card).to_be_visible()
        bg_card.locator("[data-option-id='A']").click()
        bg_card.locator(".esc-confirm-btn").click()

        expect(capsule).to_contain_text("0 awaiting ruling", timeout=10_000)
        expect(dock).to_have_count(0, timeout=10_000)
        assert f"/threads/{thread_main.thread_id}" in page.url
        page.close()
    finally:
        _stop_server(ctx)


def test_nyx_context_drawer_profile_edit_projects_lessons_and_hybrid_search(
    tmp_path: Path, browser
) -> None:
    ctx = _start_server(tmp_path)
    try:
        vault = NyxVault(ctx["olympus_home"])
        vault.write_profile("# User Profile\n- Keep primary UI calm.\n")
        vault.write_handoff("# Handoff\n- Phase 2 frontend in progress.\n")
        vault.write_project(
            "olympus4swe",
            "# Olympus4SWE\nWarm Editorial Stone design system with quartztoken42.\n",
        )
        active_lesson, _ = vault.upsert_lesson(
            title="Verify CSS tokens",
            trigger="When editing frontend styles",
            rule="Never hardcode hex colors outside tokens.css.",
            tags=["ui"],
        )
        retired_lesson, _ = vault.upsert_lesson(
            title="Legacy Pantheon layout",
            trigger="When opening home page",
            rule="Retired 3-column board rule.",
            tags=["legacy"],
        )
        vault.retire_lesson(retired_lesson.lesson_id, reason="Replaced by Zeus L1")
        persist_dream_report(
            vault,
            DreamReport(
                dream_id="dream-0412",
                summary="Consolidated 2 overrides into CSS token lesson.",
                status="applied",
                mode="deterministic",
                upserted_lesson_ids=[active_lesson.lesson_id],
                verification=MemoryVerificationReport(passed=True),
            ),
        )

        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{url}/")
        expect(page.locator("#zeus-shell")).to_be_visible()

        # Open full-page Nyx Sticky-Notes Board via Cmd/Ctrl+K Command Palette -> Nyx.
        page.keyboard.press("Control+k")
        expect(page.locator("#command-palette")).to_be_visible()
        page.locator("#command-palette-input").fill("nyx")
        page.locator("#command-palette-input").press("Enter")
        board = page.locator("#nyx-context-board")
        expect(board).to_be_visible()
        expect(board.locator("#nyx-verify-badge")).to_contain_text("verify ok")
        expect(board.locator("#nyx-vault-root")).to_contain_text(str(vault.context_dir))
        expect(board.locator("#nyx-profile-content")).to_contain_text("Keep primary UI calm.")

        # Edit and save profile.md inline on the pinned gold sticky note.
        board.locator("#nyx-profile-edit").click()
        board.locator("#nyx-profile-editor").fill("# User Profile\n- Verified Nyx edit.\n")
        board.locator("#nyx-profile-save").click()
        expect(board.locator("#nyx-profile-content")).to_contain_text("Verified Nyx edit.")
        assert "Verified Nyx edit." in vault.read_profile()

        # Filter to Projects and click project sticky note to inspect full content.
        board.locator("[data-nyx-tab='projects']").click()
        board.locator("[data-project-doc='olympus4swe']").click()
        expect(page.locator("#nyx-project-content")).to_contain_text("quartztoken42")
        page.keyboard.press("Escape")

        # Filter to Lessons and confirm active/retired sticky notes + create new sticky note.
        board.locator("[data-nyx-tab='lessons']").click()
        expect(board.locator(f"[data-lesson-doc='{active_lesson.lesson_id}']")).to_contain_text(
            "active"
        )
        expect(board.locator(f"[data-lesson-doc='{retired_lesson.lesson_id}']")).to_contain_text(
            "retired"
        )
        board.locator("#nyx-new-note-btn").click()
        page.locator("#nyx-note-title").fill("Sticky note from UI")
        page.locator("#nyx-note-body").fill("Always preserve gold brand identity.")
        page.locator("#nyx-note-save-btn").click()
        expect(page.locator("#nyx-lesson-content")).to_contain_text(
            "Always preserve gold brand identity."
        )
        page.keyboard.press("Escape")

        # Inspect History / Dream tab.
        board.locator("[data-nyx-tab='history']").click()
        expect(board).to_contain_text("dream-0412")

        # Run hybrid search for both project and lesson hits; clicking lesson hit strips lesson:.
        board.locator("#nyx-search-input").fill("quartztoken42")
        board.locator("#nyx-search-submit").click()
        hit = board.locator("#nyx-search-hits .nyx-hit-card").first
        expect(hit).to_be_visible()
        hit.click()
        expect(page.locator("#nyx-project-content")).to_contain_text("quartztoken42")
        page.keyboard.press("Escape")

        board.locator("#nyx-search-input").fill("tokens.css")
        board.locator("#nyx-search-submit").click()
        lesson_hit = board.locator("#nyx-search-hits .nyx-hit-card").first
        expect(lesson_hit).to_be_visible()
        lesson_hit.click()
        expect(page.locator("#nyx-lesson-content")).to_contain_text("Never hardcode hex colors")
        expect(board.locator("[role='alert']")).to_have_count(0)
        page.keyboard.press("Escape")

        # Return to Zeus via sidebar row (hover-peek or pinned) and verify /recall shortcut.
        page.locator("#zeus-sidebar-toggle").click()
        page.locator("#zeus-nav-agent").click()
        page.locator("#zeus-composer-input").fill("/recall quartztoken42")
        page.locator("#zeus-composer-send").click()
        expect(board).to_be_visible()
        expect(board.locator("#nyx-search-hits .nyx-hit-card").first).to_be_visible()
        page.close()
    finally:
        _stop_server(ctx)


def test_secondary_runs_index_lists_runs_and_dialogs(tmp_path: Path, browser) -> None:
    ctx = _start_server(tmp_path)
    try:
        run_id = _seed_ariadne_run(ctx["store"], "run-index-01", "Indexed Secondary Run")
        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        page.goto(f"{url}/")
        page.locator("#zeus-sidebar-toggle").click()
        page.locator("#zeus-all-runs").click()
        expect(page.locator("#runs-index-page")).to_be_visible()
        expect(page.locator(f".oracle-card[data-run-id='{run_id}']")).to_be_visible()

        # Workspaces and New Advanced Run dialogs open cleanly from /runs.
        page.locator("#nav-workspaces").click()
        expect(page.locator("#workspace-manager-dialog")).to_be_visible()
        page.locator("#workspace-manager-dialog").get_by_role("button", name="Done").click()
        expect(page.locator("#workspace-manager-dialog")).to_be_hidden()

        page.locator("#btn-issue-oracle").click()
        expect(page.locator("#new-run-dialog")).to_be_visible()
        page.keyboard.press("Escape")

        # Clicking a run enters L2 Ariadne topology detail page.
        page.locator(f".oracle-card[data-run-id='{run_id}'] .oracle-card-trigger").click()
        expect(page.locator("#ariadne-run-detail")).to_be_visible()
        expect(page.locator("#view-topology")).to_be_visible()
        page.close()
    finally:
        _stop_server(ctx)


def test_failed_turn_shows_alert_preserves_draft_and_grounding_refs_open_nyx(
    tmp_path: Path, browser
) -> None:
    """Regression: P1 #2 (failed turn alert + draft recovery) & P1 #3 (canonical grounding_refs)."""
    call_state = {"calls": 0}
    seen_prompts: list[str] = []

    def _flaky_factory(**kwargs: Any) -> ZeusService:
        if not kwargs.get("control_plane"):
            call_state["calls"] += 1
            # Turn 1 fails once (empty thread); Turn 3 fails once (non-empty thread turn 2).
            if call_state["calls"] in (1, 3):
                raise RuntimeError("Missing provider API key")

        class _RecordingMockProvider(MockLLMProvider):
            def complete(self, *, messages: Any, **complete_kw: Any) -> LLMResponse:
                for msg in reversed(messages):
                    if getattr(msg, "role", None) == "user":
                        seen_prompts.append(str(getattr(msg, "content", "")))
                        break
                return super().complete(messages=messages, **complete_kw)

        reply = (
            "Recovered reply after retry."
            if call_state["calls"] <= 2
            else "Second turn recovered."
        )
        return ZeusService(
            provider=_RecordingMockProvider(
                responses=[
                    LLMResponse(
                        content=reply,
                        usage=UsageStats(input_tokens=5, output_tokens=5),
                    )
                ]
            ),
            config=ZeusConfig(olympus_home=kwargs["olympus_home"]),
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_flaky_factory)
    try:
        olympus_home: Path = ctx["olympus_home"]
        vault = NyxVault(olympus_home)
        vault.write_profile("# Profile\n\n## rules\n- Always verify CSS tokens.\n", mode="replace")
        vault.write_project(
            "olympus4swe",
            "# Olympus4SWE\n\n## ui\n- Keep L1 minimal.\n",
            mode="replace",
        )
        lesson, _ = vault.upsert_lesson(
            lesson_id="L-20261215-verify-css",
            title="Verify CSS tokens",
            trigger="Adding new CSS rules",
            rule="Use only tokens.css custom properties.",
            tags=["css"],
        )

        gstore = GlobalStore(olympus_home / "global.db")
        proj_state = ctx["repo"] / ".olympus"
        proj_state.mkdir(exist_ok=True)
        project = gstore.create_project(
            ProjectRecord(
                slug="olympus4swe",
                name="Olympus4SWE",
                root_path=str(ctx["repo"]),
                state_dir=str(proj_state),
                context_path=str(vault.project_path("olympus4swe")),
            )
        )
        thread = gstore.get_or_create_zeus_thread(title="Grounding Ref Thread")
        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                objective="Verify grounding refs",
                status="completed",
            )
        )
        esc_resolved = gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                category="decision",
                risk_tier="low",
                scope="zeus_internal",
                status="zeus_resolved",
                question_summary="Auto-resolved with canonical grounding refs",
                resolution_source="zeus_auto",
                grounding_refs=[
                    f"lesson:{lesson.lesson_id}",
                    "profile.md#rules",
                    "projects/olympus4swe.md#ui",
                ],
                ruling_payload={"ruling_message": "Followed local lessons."},
            )
        )

        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        # 1. Failed async turn on fresh thread shows error banner, restores draft, and retries.
        page.goto(f"{url}/")
        page.locator("#zeus-composer-input").fill("Hello without API key")
        page.locator("#zeus-composer-send").click()
        alert = page.locator(".zeus-error-banner[role='alert']")
        expect(alert).to_be_visible(timeout=10_000)
        expect(alert).to_contain_text("Missing provider API key")
        expect(page.locator("#zeus-composer-input")).to_have_value("Hello without API key")

        # Clicking retry succeeds on second attempt.
        alert.get_by_role("button", name="Retry").click()
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "Recovered reply after retry.", timeout=10_000
        )

        # 1b. On a non-empty thread, Turn 2 failing before persist restores Turn 2 draft and
        #     clicking Retry sends Turn 2 (never re-sending Turn 1).
        page.locator("#zeus-composer-input").fill("Second turn prompt")
        page.locator("#zeus-composer-send").click()
        expect(alert).to_be_visible(timeout=10_000)
        expect(page.locator("#zeus-composer-input")).to_have_value("Second turn prompt")
        alert.get_by_role("button", name="Retry").click()
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "Second turn recovered.", timeout=10_000
        )
        assert seen_prompts[-1] == "Second turn prompt"

        # 2. Resolved receipt renders clickable canonical grounding_refs opening Nyx board.
        page.goto(f"{url}/threads/{thread.thread_id}")
        receipt = page.locator(f".esc-receipt[data-escalation-id='{esc_resolved.escalation_id}']")
        expect(receipt).to_be_visible()

        lesson_chip = receipt.locator(
            "button.esc-ref-pill", has_text=f"lesson:{lesson.lesson_id}"
        )
        expect(lesson_chip).to_be_visible()
        lesson_chip.click()
        board = page.locator("#nyx-context-board")
        expect(board).to_be_visible()
        expect(page.locator("#nyx-lesson-content")).to_contain_text("Verify CSS tokens")
        expect(board.locator("[role='alert']")).to_have_count(0)
        page.keyboard.press("Escape")

        page.goto(f"{url}/threads/{thread.thread_id}")
        proj_chip = receipt.locator("button.esc-ref-pill", has_text="projects/olympus4swe.md#ui")
        expect(proj_chip).to_be_visible()
        proj_chip.click()
        expect(board).to_be_visible()
        expect(page.locator("#nyx-project-content")).to_contain_text("Keep L1 minimal.")
        expect(board.locator("[role='alert']")).to_have_count(0)
        page.keyboard.press("Escape")

        page.goto(f"{url}/threads/{thread.thread_id}")
        profile_chip = receipt.locator("button.esc-ref-pill", has_text="profile.md#rules")
        expect(profile_chip).to_be_visible()
        profile_chip.click()
        expect(board).to_be_visible()
        expect(board.locator("#nyx-profile-content")).to_contain_text("Always verify CSS tokens.")
        expect(board.locator("[role='alert']")).to_have_count(0)
        page.close()
    finally:
        _stop_server(ctx)


def test_settings_gold_default_model_switcher_and_continuous_zeus_handoff(
    tmp_path: Path, browser
) -> None:
    """Issue #381: OlympusMark, Gold default accent, Settings persistence, Model Switcher,
    auto-titling, and seamless multi-chapter continuous Zeus handoff."""
    seen_models: list[tuple[str | None, str | None]] = []

    def _factory(**kwargs: Any) -> ZeusService:
        if not kwargs.get("control_plane"):
            seen_models.append((kwargs.get("provider"), kwargs.get("model")))
        return ZeusService(
            provider=MockLLMProvider(
                responses=[
                    LLMResponse(
                        content="Continuous Zeus reply ready.",
                        usage=UsageStats(input_tokens=10, output_tokens=8),
                    )
                ]
            ),
            config=ZeusConfig(olympus_home=kwargs["olympus_home"]),
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{url}/")

        # Default appearance: Olympus Gold + Editorial (Claude-style) font pairing + md size.
        expect(page.locator("html")).to_have_attribute("data-accent", "gold")
        expect(page.locator("html")).to_have_attribute("data-font", "editorial")
        expect(page.locator("html")).to_have_attribute("data-font-size", "md")

        # Pin sidebar open: Nyx is in sidebar, NOT in top header.
        page.locator("#zeus-sidebar-toggle").click()
        expect(page.locator("#zeus-sidebar #zeus-nyx-toggle")).to_be_visible()
        expect(page.locator("header #zeus-nyx-toggle")).to_have_count(0)

        # Open Settings from sidebar footer, customize accent/font/size, reload to verify.
        gold_stroke = page.locator("[data-slot='olympus-mark'] path").first.evaluate(
            "el => getComputedStyle(el).stroke"
        )
        page.locator("#zeus-nav-settings").click()
        expect(page.locator("#settings-page")).to_be_visible()
        page.locator("[data-settings-accent='indigo']").click()
        page.locator("[data-settings-font='serif']").click()
        page.locator("[data-settings-size='lg']").click()
        expect(page.locator("html")).to_have_attribute("data-accent", "indigo")
        expect(page.locator("html")).to_have_attribute("data-font", "serif")
        expect(page.locator("html")).to_have_attribute("data-font-size", "lg")
        indigo_stroke = page.locator("[data-slot='olympus-mark'] path").first.evaluate(
            "el => getComputedStyle(el).stroke"
        )
        assert indigo_stroke != gold_stroke

        page.reload()
        expect(page.locator("html")).to_have_attribute("data-accent", "indigo")
        expect(page.locator("html")).to_have_attribute("data-font", "serif")
        expect(page.locator("html")).to_have_attribute("data-font-size", "lg")

        # Reset back to default Olympus Gold + Editorial.
        page.locator("#settings-reset-appearance").click()
        expect(page.locator("html")).to_have_attribute("data-accent", "gold")
        expect(page.locator("html")).to_have_attribute("data-font", "editorial")

        # Return to Zeus via sidebar, switch model inline in Composer, send message.
        page.locator("#zeus-sidebar-toggle").click()
        page.locator("#zeus-nav-agent").click()
        page.locator("#zeus-engine-pill").click()
        page.locator("#model-picker-custom-toggle").click()
        page.locator("#model-picker-custom").fill("custom-gold-model")
        page.locator("#zeus-engine-popover").get_by_role("button", name="Apply").click()
        expect(page.locator("#zeus-engine-pill")).to_contain_text("custom-gold-model")

        page.locator("#zeus-composer-input").fill("Design Olympus continuous workspace")
        page.locator("#zeus-composer-send").click()
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "Continuous Zeus reply ready.", timeout=10_000
        )
        assert any(model == "custom-gold-model" for _, model in seen_models)

        # Auto-titled chapter appears in collapsible Past Chapters (never stuck at "Zeus").
        page.locator("#zeus-chapters-toggle").click()
        expect(page.locator("#zeus-chapter-list")).to_contain_text(
            "Design Olympus continuous workspace"
        )

        # Trigger Handoff from the topbar overflow menu (keeps 2 stitched chapters).
        page.locator('[data-testid="zeus-more-menu-trigger"]').click()
        page.locator("#zeus-handoff-btn").click()
        expect(page.locator("#zeus-timeline [data-chapter-id]")).to_have_count(2, timeout=10_000)
        assert (ctx["olympus_home"] / "context" / "handoff.md").is_file()

        # Verify Carbon P1 #3 under ?nosse=1: fresh message in handed-off chapter completes cleanly.
        page.goto(f"{url}/?nosse=1")
        page.locator("#zeus-composer-input").fill("Post-handoff directive under nosse")
        page.locator("#zeus-composer-send").click()
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Post-handoff directive under nosse", timeout=10_000
        )
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "Continuous Zeus reply ready.", timeout=10_000
        )
        page.close()
    finally:
        _stop_server(ctx)


def test_right_project_qa_drawer_auto_pull_digest_divider_and_routing_settings(
    tmp_path: Path, browser
) -> None:
    """Issue #383: Buried project Q&A auto-pulls on the right without hiding main stream,
    idle digest divider expands cleanly, aliases save, and runtime settings persist."""
    from olympus.session.provisioning import ProjectProvisioner

    ctx = _start_server(tmp_path)
    try:
        home = ctx["olympus_home"]
        repos = tmp_path / "browser-repos"
        proj_a_dir = repos / "olympus4swe"
        proj_b_dir = repos / "shipreid"
        proj_a_dir.mkdir(parents=True)
        proj_b_dir.mkdir(parents=True)

        prov = ProjectProvisioner(olympus_home=home, allowed_roots=(repos,))
        proj_a = prov.register_project(
            root_path=proj_a_dir, name="Olympus4SWE", slug="olympus4swe"
        ).project
        proj_b = prov.register_project(
            root_path=proj_b_dir, name="ShipReID", slug="shipreid"
        ).project

        gstore = GlobalStore(home / "global.db")
        thread = gstore.get_or_create_zeus_thread(title="Multi-project session")
        # Seed B1 -> A1 -> [idle digest gen#0] -> B2 (so ShipReID B1 is buried by Olympus4SWE A1)
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="Fix ShipReID random seed and measure baseline mAP",
            generation=0,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="ShipReID baseline mAP verified at 74.2%.",
            generation=0,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="Make Olympus4SWE sidebar 3-state hover-peek",
            generation=0,
            project_id=proj_a.project_id,
            project_slug=proj_a.slug,
        )
        m_a1 = gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="Olympus4SWE 3-state sidebar merged into main.",
            generation=0,
            project_id=proj_a.project_id,
            project_slug=proj_a.slug,
        )
        digest = gstore.record_zeus_digest(
            thread_id=thread.thread_id,
            generation=0,
            trigger="idle_auto",
            summary_markdown="ShipReID baseline 74.2%; Olympus4SWE sidebar merged.",
            decisions=["Locked ShipReID baseline at 74.2% mAP"],
            project_highlights={"shipreid": ["Baseline 74.2% mAP"]},
            open_loops=["Add multi-scale augmentation"],
            message_count=4,
            last_message_at=m_a1.created_at,
        )
        gstore.increment_zeus_generation(thread.thread_id)
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="Add multi-scale augmentation on top of that baseline",
            generation=1,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="Continuing ShipReID baseline with multi-scale augmentation.",
            generation=1,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )

        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{url}/")

        # 1. Right Session Recall stays collapsed on auto-pull; click expands floating panel.
        capsule = page.locator('[data-testid="project-rail-floating-capsule"]')
        expect(capsule).to_be_visible(timeout=10_000)
        expect(capsule).to_have_attribute("data-project-slug", "shipreid")
        expect(capsule).to_have_attribute("data-auto-pulled", "true")
        expect(page.locator("#zeus-project-context-rail")).to_have_count(0)
        page.locator('[data-testid="project-rail-floating-trigger"]').click()

        rail = page.locator("#zeus-project-context-rail")
        expect(rail).to_be_visible(timeout=10_000)
        expect(rail).to_have_attribute("data-project-slug", "shipreid")
        expect(rail).to_contain_text("ShipReID baseline mAP verified at 74.2%.")
        expect(rail).to_contain_text("Add multi-scale augmentation on top of that baseline")

        # Main chronological stream still keeps Olympus4SWE A1 intact (never hidden).
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Make Olympus4SWE sidebar 3-state hover-peek"
        )

        # 2. Idle auto-distill divider renders inline and expands structured keypoints.
        digest_el = page.locator(f"[data-digest-id='{digest.digest_id}']")
        expect(digest_el).to_be_visible()
        digest_el.get_by_role("button").click()
        expect(digest_el).to_contain_text("Locked ShipReID baseline at 74.2% mAP")

        # 3. Edit voice aliases inside right rail & verify persistence.
        page.locator("#zeus-project-rail-aliases-btn").click()
        page.locator("#zeus-project-aliases-input").fill("ship exp, vessel model")
        page.locator("#zeus-project-aliases-save").click()
        expect(rail).to_contain_text("vessel model", timeout=10_000)

        # 4. Clicking Olympus4SWE project badge in main stream switches right rail to olympus4swe.
        page.locator("[data-msg-project-pill='olympus4swe']").first.click()
        expect(rail).to_have_attribute("data-project-slug", "olympus4swe")
        expect(rail).to_contain_text("Olympus4SWE 3-state sidebar merged into main.")

        # Closing right rail hides it cleanly.
        page.locator("#zeus-project-rail-close").click()
        expect(rail).to_have_count(0)

        # 5. Settings page shows Smart Context & Project Routing section and persists idle=15.
        def _is_runtime_cfg_get(res) -> bool:
            return (
                res.url.endswith("/api/zeus/runtime-config")
                and res.request.method == "GET"
                and res.status == 200
            )

        with page.expect_response(_is_runtime_cfg_get, timeout=10_000):
            page.goto(f"{url}/settings")
        expect(page.locator("#settings-context-routing-section")).to_be_visible(timeout=10_000)
        page.locator("[data-settings-idle-minutes='15']").click()
        expect(page.locator("[data-settings-idle-minutes='15']")).to_have_attribute(
            "aria-checked", "true", timeout=10_000
        )
        with page.expect_response(_is_runtime_cfg_get, timeout=10_000):
            page.reload()
        expect(page.locator("[data-settings-idle-minutes='15']")).to_have_attribute(
            "aria-checked", "true", timeout=10_000
        )

        # Carbon P1-5 regression: disabling auto_pull_project_drawer prevents first-paint auto-open.
        page.locator("#settings-auto-pull-drawer").click()
        expect(page.locator("#settings-auto-pull-drawer")).to_have_attribute(
            "aria-checked", "false", timeout=10_000
        )
        page.goto(f"{url}/")
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Add multi-scale augmentation on top of that baseline", timeout=10_000
        )
        expect(page.locator('[data-testid="project-rail-floating-capsule"]')).to_have_count(0)
        expect(page.locator("#zeus-project-context-rail")).to_have_count(0)
        page.close()
    finally:
        _stop_server(ctx)


def test_typography_single_track_scale_and_hierarchy_monotonicity(
    tmp_path: Path, browser
) -> None:
    """Issue #427: fontSize presets (sm/md/lg/xl) scale all typography tokens monotonically
    with zero fixed-px overrides, strict Markdown heading hierarchy, and zero xl overflow."""
    markdown_reply = "\n".join(
        [
            "# Heading One",
            "",
            "Body paragraph explaining unified typography scale.",
            "",
            "## Heading Two",
            "",
            "### Heading Three",
            "",
            "| Col A | Col B |",
            "| --- | --- |",
            "| alpha | beta |",
            "",
            "```python",
            "print('olympus')",
            "```",
        ]
    )

    def _factory(**kwargs: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(
                responses=[
                    LLMResponse(
                        content=markdown_reply,
                        usage=UsageStats(input_tokens=20, output_tokens=30),
                    )
                ]
            ),
            config=ZeusConfig(olympus_home=kwargs["olympus_home"]),
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.goto(f"{url}/")
        page.locator("#zeus-sidebar-toggle").click()
        expect(page.locator("#zeus-sidebar")).to_have_attribute("data-state", "pinned")

        page.locator("#zeus-composer-input").fill("Verify typography presets")
        page.locator("#zeus-composer-send").click()
        expect(page.locator(".zeus-assistant-text table")).to_be_visible(timeout=10_000)

        measured: dict[str, dict[str, float]] = {}
        for preset in ("sm", "md", "lg", "xl"):
            page.evaluate(
                "preset => { document.documentElement.dataset.fontSize = preset; }",
                preset,
            )
            measured[preset] = page.evaluate(
                """() => {
                    const fs = (sel) => {
                        const el = document.querySelector(sel);
                        return parseFloat(getComputedStyle(el).fontSize);
                    };
                    return {
                        root: fs("html"),
                        prose: fs(".zeus-assistant-text p"),
                        composer: fs("#zeus-composer-input"),
                        sidebarBrand: fs("#zeus-sidebar span.font-display"),
                        sidebarZeus: fs("#zeus-nav-agent span.font-display"),
                        section3xs: fs("#zeus-sidebar .uppercase"),
                        h1: fs(".zeus-assistant-text h1"),
                        h2: fs(".zeus-assistant-text h2"),
                        h3: fs(".zeus-assistant-text h3"),
                        codePre: fs(".zeus-assistant-text [data-md-code-block] pre"),
                        codeHeader: fs(".zeus-assistant-text [data-md-code-block] span"),
                        tableCell: fs(".zeus-assistant-text table td"),
                        overflow: document.documentElement.scrollWidth
                            > document.documentElement.clientWidth + 1 ? 1 : 0,
                    };
                }"""
            )

        # Every measured element must strictly scale across sm < md < lg < xl.
        for key in (
            "root",
            "prose",
            "composer",
            "sidebarBrand",
            "sidebarZeus",
            "section3xs",
            "h1",
            "h2",
            "h3",
            "codePre",
            "codeHeader",
            "tableCell",
        ):
            values = [measured[p][key] for p in ("sm", "md", "lg", "xl")]
            assert values[0] < values[1] < values[2] < values[3], (
                f"{key} failed monotonic scaling: {values}"
            )

        # Strict hierarchy and readability floor at both default md and max xl.
        for preset in ("md", "xl"):
            m = measured[preset]
            assert (
                m["h1"]
                > m["h2"]
                > m["h3"]
                > m["prose"]
                > m["codePre"]
                > m["codeHeader"]
                > m["section3xs"]
            ), f"Hierarchy inversion at {preset}: {m}"
            assert m["codePre"] == m["tableCell"]
            assert m["overflow"] == 0, f"Horizontal overflow at 1280x800 in {preset}"

        assert measured["md"]["prose"] >= 14.0
        assert measured["md"]["codePre"] >= 13.0
        assert measured["xl"]["prose"] >= 17.0
        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_running_steer_queue_cancel_and_composer_shortcuts(
    tmp_path: Path, browser
) -> None:
    """E2E: running-turn Steer/Queue/Stop UI, send-shortcut toggle, and Shift+Up history recall."""
    from olympus.harness.driver import DriverTurnRequest, TurnOutcome

    turn_events = {
        "soft_ready": threading.Event(),
        "soft_cancel": threading.Event(),
        "native_ready": threading.Event(),
        "native_release": threading.Event(),
    }
    native_steers: list[str] = []
    mode_ref = {"driver_mode": "fast"}

    class _BrowserHandle:
        def __init__(self, *, supports_steer: bool, release_event: threading.Event) -> None:
            self._supports_steer = supports_steer
            self._release_event = release_event

        @property
        def supports_steer(self) -> bool:
            return self._supports_steer

        def steer(self, guidance: str, *, source: str) -> bool:
            del source
            if not self._supports_steer:
                return False
            native_steers.append(guidance)
            return True

        def cancel(self, *, reason: str) -> None:
            del reason
            self._release_event.set()

    class _BrowserDriver:
        name = "pi"

        def run_turn(
            self,
            request: DriverTurnRequest,
            *,
            on_event: Any = None,
            on_handle: Any = None,
        ) -> TurnOutcome:
            del on_event
            prompt = request.user_prompt
            if "LONG_SOFT_TURN" in prompt and not turn_events["soft_cancel"].is_set():
                if on_handle is not None:
                    on_handle(
                        _BrowserHandle(
                            supports_steer=False,
                            release_event=turn_events["soft_cancel"],
                        )
                    )
                turn_events["soft_ready"].set()
                turn_events["soft_cancel"].wait(timeout=10.0)
                return TurnOutcome(
                    completed=False,
                    stop_reason="cancelled",
                    final_content="",
                    steps_taken=1,
                    native_session_persisted=False,
                )
            if "LONG_NATIVE_TURN" in prompt:
                if on_handle is not None:
                    on_handle(
                        _BrowserHandle(
                            supports_steer=True,
                            release_event=turn_events["native_release"],
                        )
                    )
                turn_events["native_ready"].set()
                turn_events["native_release"].wait(timeout=10.0)
                return TurnOutcome(
                    completed=True,
                    stop_reason="completed",
                    final_content=f"Native reply with steers: {', '.join(native_steers)}",
                    steps_taken=1,
                    native_session_persisted=True,
                )
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content=f"Echo: {prompt.splitlines()[-1]}",
                steps_taken=1,
                native_session_persisted=True,
            )

    def _factory(**kwargs: Any) -> ZeusService:
        del mode_ref["driver_mode"]
        mode_ref["driver_mode"] = "driver"
        svc = ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=kwargs["olympus_home"]),
        )
        svc._resolve_host_driver = lambda: (_BrowserDriver(), {})  # type: ignore[method-assign]
        return svc

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1280, "height": 840})
        page.goto(f"{url}/")

        composer = page.locator("#zeus-composer-input")

        # 0. Main composer footer stays clean: no inline send-shortcut toggle button.
        expect(page.locator("#zeus-send-shortcut-toggle")).to_have_count(0)
        expect(page.locator("#zeus-composer")).not_to_contain_text("⇧↑")

        # 1. Default Enter sends; Shift+Enter inserts newline.
        composer.click()
        composer.type("Line 1")
        composer.press("Shift+Enter")
        composer.type("Line 2")
        expect(composer).to_have_value("Line 1\nLine 2")
        composer.press("Enter")
        expect(page.locator("#zeus-timeline")).to_contain_text("Echo: Line 2", timeout=10_000)

        # 2. Switch send shortcut to mod_enter in Settings -> persisted in localStorage across
        #    reload; back in Zeus, Enter inserts newline and Ctrl+Enter sends.
        page.goto(f"{url}/settings")
        enter_opt = page.locator('[data-settings-send-shortcut="enter"]')
        mod_opt = page.locator('[data-settings-send-shortcut="mod_enter"]')
        expect(enter_opt).to_have_attribute("aria-checked", "true")
        expect(mod_opt).to_have_attribute("aria-checked", "false")
        mod_opt.click()
        expect(mod_opt).to_have_attribute("aria-checked", "true")
        stored_shortcut = page.evaluate(
            "() => localStorage.getItem('olympus.zeus.sendShortcut')"
        )
        assert stored_shortcut == "mod_enter"
        page.reload()
        expect(page.locator('[data-settings-send-shortcut="mod_enter"]')).to_have_attribute(
            "aria-checked", "true"
        )

        page.goto(f"{url}/")
        expect(page.locator("#zeus-send-shortcut-toggle")).to_have_count(0)
        composer.click()
        composer.type("Second prompt")
        composer.press("Enter")
        expect(composer).to_have_value("Second prompt\n")
        composer.fill("Second prompt")
        composer.press("Control+Enter")
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Echo: Second prompt", timeout=10_000
        )

        # 3a. Bare ArrowUp / ArrowDown does NOT hijack multiline editing on middle line.
        multiline_draft = "Draft line 1\nDraft line 2\nDraft line 3"
        composer.fill(multiline_draft)
        page.evaluate(
            """() => {
                const el = document.querySelector('#zeus-composer-input');
                const pos = 'Draft line 1\\nDraft'.length;
                el.focus();
                el.setSelectionRange(pos, pos);
            }"""
        )
        composer.press("ArrowUp")
        expect(composer).to_have_value(multiline_draft)
        composer.press("ArrowDown")
        expect(composer).to_have_value(multiline_draft)

        # 3b. Bare ArrowUp / ArrowDown recalls user history from first/last line and Esc restores.
        #     Recalling a multiline history entry keeps ArrowUp moving caret to line 1 first
        #     instead of hijacking or locking multiline editing.
        composer.fill("Unsent WIP draft")
        composer.press("ArrowUp")
        expect(composer).to_have_value("Second prompt")
        composer.press("ArrowUp")
        expect(composer).to_have_value("Line 1\nLine 2")
        # Caret starts on line 2 of the recalled multiline entry; ArrowUp moves to line 1.
        composer.press("ArrowUp")
        expect(composer).to_have_value("Line 1\nLine 2")
        caret_line_1 = page.evaluate(
            """() => {
                const el = document.querySelector('#zeus-composer-input');
                return !el.value.slice(0, el.selectionStart).includes('\\n');
            }"""
        )
        assert caret_line_1 is True
        # Move back to line 2 so ArrowDown steps forward through history.
        composer.press("ArrowDown")
        expect(composer).to_have_value("Line 1\nLine 2")
        composer.press("ArrowDown")
        expect(composer).to_have_value("Second prompt")
        composer.press("ArrowDown")
        expect(composer).to_have_value("Unsent WIP draft")
        composer.press("ArrowUp")
        expect(composer).to_have_value("Second prompt")
        composer.press("Escape")
        expect(composer).to_have_value("Unsent WIP draft")

        # 3c. Shift+ArrowUp / Shift+ArrowDown navigates messages with brief highlight.
        composer.fill("")
        msg_ids = page.evaluate(
            """() => Array.from(
                document.querySelectorAll('#zeus-timeline article[data-message-id]')
            ).map((el) => el.getAttribute('data-message-id'))"""
        )
        assert len(msg_ids) >= 4
        page.evaluate(
            """() => {
                window.__scrolledTargets = [];
                const orig = Element.prototype.scrollIntoView;
                Element.prototype.scrollIntoView = function(opts) {
                    const id = this.getAttribute && this.getAttribute('data-message-id');
                    if (id) window.__scrolledTargets.push({ id, opts });
                    return orig.call(this, opts);
                };
            }"""
        )
        composer.press("Shift+ArrowUp")
        expect(
            page.locator(f'article[data-message-id="{msg_ids[-1]}"]')
        ).to_have_attribute("data-highlighted", "true")
        composer.press("Shift+ArrowUp")
        expect(
            page.locator(f'article[data-message-id="{msg_ids[-2]}"]')
        ).to_have_attribute("data-highlighted", "true")
        composer.press("Shift+ArrowDown")
        expect(
            page.locator(f'article[data-message-id="{msg_ids[-1]}"]')
        ).to_have_attribute("data-highlighted", "true")
        scrolled = page.evaluate("() => window.__scrolledTargets")
        assert [item["id"] for item in scrolled] == [msg_ids[-1], msg_ids[-2], msg_ids[-1]]
        assert all(
            item["opts"] == {"behavior": "smooth", "block": "center"} for item in scrolled
        )
        # Highlight fades automatically after ~1.2s.
        expect(
            page.locator('article[data-highlighted="true"]')
        ).to_have_count(0, timeout=3_000)

        # Switch back to default Enter mode in Settings for steer/queue test.
        page.goto(f"{url}/settings")
        page.locator('[data-settings-send-shortcut="enter"]').click()
        expect(page.locator('[data-settings-send-shortcut="enter"]')).to_have_attribute(
            "aria-checked", "true"
        )
        assert (
            page.evaluate("() => localStorage.getItem('olympus.zeus.sendShortcut')")
            == "enter"
        )
        page.goto(f"{url}/")
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Echo: Second prompt", timeout=10_000
        )

        # 4. Running turn (supports_steer=False): Queue bubble + Soft Steer interrupt & continue.
        composer.fill("LONG_SOFT_TURN")
        composer.press("Enter")
        assert turn_events["soft_ready"].wait(timeout=5.0)

        expect(page.locator("#zeus-composer-stop")).to_be_visible(timeout=5_000)
        expect(page.locator("#zeus-composer-queue")).to_be_visible(timeout=5_000)
        expect(page.locator("#zeus-composer-send")).to_contain_text("Interrupt & Send")

        # Queue a follow-up while running and verify queued bubble renders cleanly.
        composer.fill("Queued follow-up after interrupt")
        page.locator("#zeus-composer-queue").click()
        queued_bubble = page.locator("#zeus-queued-list .zeus-queued-bubble")
        expect(queued_bubble).to_be_visible(timeout=5_000)
        expect(queued_bubble).to_contain_text("Queued follow-up after interrupt")

        # Submit soft steer via Enter -> interrupts turn 1 and drains steer + queued follow-up.
        composer.fill("Urgent soft steer directive")
        composer.press("Enter")
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Echo: Urgent soft steer directive", timeout=10_000
        )
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Echo: Queued follow-up after interrupt", timeout=10_000
        )
        expect(page.locator("#zeus-queued-list")).to_have_count(0)
        expect(page.locator("#zeus-cancelled-banner")).to_have_count(0)

        # 5. Running turn (supports_steer=True): Live steer injects into active turn without abort.
        composer.fill("LONG_NATIVE_TURN")
        composer.press("Enter")
        assert turn_events["native_ready"].wait(timeout=5.0)

        expect(page.locator("#zeus-composer-send")).to_contain_text("Steer", timeout=5_000)
        expect(page.locator("#zeus-running-status")).to_contain_text("Live steer")
        composer.fill("Live injected constraint")
        composer.press("Enter")
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Live injected constraint", timeout=5_000
        )

        turn_events["native_release"].set()
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Native reply with steers: Live injected constraint", timeout=10_000
        )

        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_sidebar_project_rename_archive_unarchive_and_ime_guard(
    tmp_path: Path, browser
) -> None:
    """Sidebar actions: hover ..., right-click, Shift+F10, inline rename, and archive/restore."""
    expect = playwright.expect
    ctx = _start_server(tmp_path)
    try:
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        url = ctx["url"]

        def _reg(pid: str, slug: str, name: str, *, status: str = "active") -> Path:
            root = tmp_path / "repos" / slug
            root.mkdir(parents=True, exist_ok=True)
            (root / "README.md").write_text(f"# {name}\n", encoding="utf-8")
            state_dir = ctx["olympus_home"] / "projects" / slug
            state_dir.mkdir(parents=True, exist_ok=True)
            gstore.create_project(
                ProjectRecord(
                    project_id=pid,
                    slug=slug,
                    name=name,
                    root_path=str(root),
                    state_dir=str(state_dir),
                    context_path=str(ctx["olympus_home"] / "context" / "projects" / f"{slug}.md"),
                    status=status,
                )
            )
            return root

        _reg("proj_bn_a", "blacknote-alpha", "Blacknote")
        _reg("proj_bn_b", "blacknote-beta", "Blacknote")
        live_root = _reg("proj_live", "hermes-live", "Hermes Live")
        _reg("proj_old", "legacy-kit", "Legacy Kit", status="archived")

        ctx["store"].create_run(
            run_id="run-sidebar-live-1",
            title="Live run for archive guard",
            workspace_root=str(live_root),
        )
        ctx["store"].set_run_status("run-sidebar-live-1", RunStatus.RUNNING)

        page = browser.new_page(viewport={"width": 1360, "height": 860})
        page.goto(f"{url}/?lang=zh")

        # Pin sidebar open and verify active vs default-collapsed archived section.
        page.locator("#zeus-sidebar-toggle").click()
        expect(page.locator("#zeus-active-project-list")).to_be_visible(timeout=10_000)
        expect(page.locator('#zeus-active-project-list [data-project-row]')).to_have_count(3)
        archived_toggle = page.locator("#zeus-archived-projects-toggle")
        expect(archived_toggle).to_be_visible()
        expect(archived_toggle).to_contain_text("(1)")
        expect(page.locator("#zeus-archived-project-list")).to_have_count(0)

        # 1. Hover ... menu trigger opens menu with @slug disambiguation and Escape closes it.
        row_a = page.locator('[data-project-row="blacknote-alpha"]')
        row_a.hover()
        page.locator('[data-project-menu-trigger="blacknote-alpha"]').click()
        menu_a = page.locator('[data-project-context-menu="blacknote-alpha"]')
        expect(menu_a).to_be_visible()
        expect(menu_a).to_contain_text("@blacknote-alpha")
        page.keyboard.press("Escape")
        expect(menu_a).to_have_count(0)

        # 2. Right-click context menu -> inline rename with IME guard + empty validation + commit.
        row_b = page.locator('[data-project-row="blacknote-beta"]')
        row_b.click(button="right")
        menu_b = page.locator('[data-project-context-menu="blacknote-beta"]')
        expect(menu_b).to_be_visible()
        menu_b.locator('[data-project-action="rename"]').click()

        rename_input = page.locator('[data-project-rename-input="blacknote-beta"]')
        expect(rename_input).to_be_visible()

        # IME composing Enter must NOT submit.
        rename_input.fill("Blacknote 草稿")
        rename_input.evaluate(
            """(el) => {
                el.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
                el.dispatchEvent(
                    new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })
                );
                el.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }));
            }"""
        )
        expect(rename_input).to_be_visible()

        # Blank name shows inline validation error and keeps edit open.
        rename_input.fill("   ")
        rename_input.press("Enter")
        expect(page.locator('#zeus-projects-section [role="alert"]')).to_be_visible()
        expect(rename_input).to_be_visible()

        # Commit valid rename.
        rename_input.fill("Blacknote Studio")
        rename_input.press("Enter")
        expect(rename_input).to_have_count(0, timeout=5_000)
        expect(page.locator('[data-project-slug="blacknote-beta"]')).to_contain_text(
            "Blacknote Studio"
        )
        persisted = {
            p["slug"]: p["name"]
            for p in httpx.get(f"{url}/api/zeus/projects").json()["projects"]
        }
        assert persisted["blacknote-beta"] == "Blacknote Studio"

        # 3. Shift+F10 keyboard menu -> archive idle project -> moves to archived section (2).
        page.locator('[data-project-slug="blacknote-beta"]').focus()
        page.keyboard.press("Shift+F10")
        expect(menu_b).to_be_visible()
        menu_b.locator('[data-project-action="archive"]').click()
        expect(archived_toggle).to_contain_text("(2)", timeout=5_000)
        expect(
            page.locator('#zeus-active-project-list [data-project-row="blacknote-beta"]')
        ).to_have_count(0)

        # 4. Active-run project shows inline archive confirmation before archiving.
        page.locator('[data-project-row="hermes-live"]').click(button="right")
        page.locator(
            '[data-project-context-menu="hermes-live"] [data-project-action="archive"]'
        ).click()
        confirm_card = page.locator('[data-project-archive-confirm="hermes-live"]')
        expect(confirm_card).to_be_visible()
        expect(confirm_card).to_contain_text("1")
        # Still active until confirmed.
        assert (
            next(
                p["is_archived"]
                for p in httpx.get(f"{url}/api/zeus/projects").json()["projects"]
                if p["slug"] == "hermes-live"
            )
            is False
        )
        page.locator('[data-project-archive-force="hermes-live"]').click()
        expect(archived_toggle).to_contain_text("(3)", timeout=5_000)
        assert (live_root / "README.md").is_file()

        # 5. Expand archived section and one-click restore blacknote-beta.
        archived_toggle.click()
        archived_list = page.locator("#zeus-archived-project-list")
        expect(archived_list).to_be_visible()
        expect(archived_list.locator('[data-project-row="blacknote-beta"]')).to_be_visible()
        page.locator('[data-unarchive-project="blacknote-beta"]').click()
        expect(archived_toggle).to_contain_text("(2)", timeout=5_000)
        expect(
            page.locator('#zeus-active-project-list [data-project-row="blacknote-beta"]')
        ).to_be_visible()

        # 6. Unpinned hover-peek sidebar retains open while using portaled ... menu
        #    outside <aside>, then closes cleanly once dismissed outside the sidebar.
        page.locator("#zeus-sidebar-toggle").click()
        page.mouse.move(900, 420)
        page.wait_for_timeout(200)
        expect(page.locator("#zeus-sidebar")).to_have_attribute("data-state", "closed")
        page.locator("#zeus-sidebar-toggle").hover()
        expect(page.locator("#zeus-sidebar")).to_have_attribute("data-state", "peek")
        page.locator('[data-project-row="blacknote-alpha"]').hover()
        page.locator('[data-project-menu-trigger="blacknote-alpha"]').click()
        expect(menu_a).to_be_visible()
        # Move pointer onto portaled menu outside <aside>: hover-peek stays open.
        menu_box = menu_a.bounding_box()
        assert menu_box is not None
        page.mouse.move(menu_box["x"] + 20, menu_box["y"] + 20)
        page.wait_for_timeout(220)
        expect(page.locator("#zeus-sidebar")).to_have_attribute("data-state", "peek")
        # Dismiss menu by clicking empty canvas outside sidebar -> hover-peek closes.
        page.mouse.click(960, 420)
        expect(menu_a).to_have_count(0)
        expect(page.locator("#zeus-sidebar")).to_have_attribute(
            "data-state", "closed", timeout=3_000
        )

        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_composer_paste_image_upload_and_message_echo(
    browser, tmp_path: Path
) -> None:
    """Ctrl+V paste image uploads, previews in composer, echoes in bubble, and opens lightbox."""
    expect = playwright.expect
    received_attachments: list[list[dict[str, Any]]] = []

    def _factory(
        *,
        olympus_home: Path,
        provider: Any = None,
        model: str | None = None,
        base_url: str | None = None,
        record_only: bool = False,
        control_plane: bool = False,
        **_: Any,
    ) -> ZeusService:
        mock_provider = MockLLMProvider(
            [
                LLMResponse(
                    content="Got your screenshot and inspected the layout.",
                    usage=UsageStats(input_tokens=12, output_tokens=10),
                )
            ]
        )
        svc = ZeusService(
            provider=mock_provider,
            config=ZeusConfig(
                olympus_home=olympus_home,
                use_external_host_driver=False,
            ),
        )
        orig_send = svc.send_message

        def _wrapped_send(message: str, **kwargs: Any):
            atts = kwargs.get("attachments") or ()
            received_attachments.append([a.model_dump(mode="json") for a in atts])
            return orig_send(message, **kwargs)

        svc.send_message = _wrapped_send  # type: ignore[method-assign]
        return svc

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        page = browser.new_page(viewport={"width": 1280, "height": 860})
        url = ctx["url"]
        page.goto(f"{url}/")
        composer = page.locator("#zeus-composer-input")
        expect(composer).to_be_visible(timeout=10_000)

        # Simulate Ctrl+V pasting a PNG screenshot into #zeus-composer-input.
        png_b64 = (
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwC"
            "AAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        )
        page.evaluate(
            """(b64) => {
              const bin = atob(b64);
              const bytes = new Uint8Array(bin.length);
              for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
              const file = new File([bytes], "clipboard-capture.png", { type: "image/png" });
              const dt = new DataTransfer();
              dt.items.add(file);
              const ev = new ClipboardEvent("paste", {
                bubbles: true,
                cancelable: true,
                clipboardData: dt,
              });
              document.getElementById("zeus-composer-input").dispatchEvent(ev);
            }""",
            png_b64,
        )

        # Compact thumbnail strip appears and reaches ready state.
        thumb = page.locator('#zeus-composer-attachments [data-attachment-status="ready"]')
        expect(thumb).to_have_count(1, timeout=10_000)

        # Send with text + pasted image.
        composer.fill("Inspect this pasted screenshot")
        page.locator("#zeus-composer-send").click()

        # Composer strip clears and message bubble echoes the claimed image thumbnail.
        expect(page.locator("#zeus-composer-attachments")).to_have_count(0, timeout=10_000)
        msg_att = page.locator('[data-role="user"] [data-message-attachment]')
        expect(msg_att).to_have_count(1, timeout=10_000)
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Got your screenshot and inspected the layout.", timeout=10_000
        )
        assert len(received_attachments) == 1
        assert len(received_attachments[0]) == 1
        assert received_attachments[0][0]["name"] == "clipboard-capture.png"
        assert not received_attachments[0][0]["attachment_id"].startswith("pending-")

        # Clicking the thumbnail opens the lightweight preview modal; Escape closes it.
        msg_att.first.click()
        lightbox = page.locator("#zeus-image-lightbox")
        expect(lightbox).to_be_visible(timeout=5_000)
        page.keyboard.press("Escape")
        expect(lightbox).to_have_count(0, timeout=5_000)

        page.close()
    finally:
        _stop_server(ctx)


def test_browser_escalation_raw_error_folded_and_legacy_defensive_folding(
    tmp_path: Path, browser
) -> None:
    """EscalationRulingCard renders crisp summary, gentle suggestion, and collapsed raw_error."""
    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        repo: Path = ctx["repo"]
        gstore = GlobalStore(olympus_home / "global.db")
        project = gstore.create_project(
            ProjectRecord(
                slug="notes-app",
                name="Notes App",
                root_path=str(repo),
                state_dir=str(repo / ".olympus"),
                context_path=str(olympus_home / "context" / "projects" / "notes-app.md"),
            )
        )
        thread = gstore.get_or_create_zeus_thread(title="Blocked Slice Review")
        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Ship note detail slice",
                status="awaiting_human",
            )
        )
        raw_stack = (
            "Task execution blocked: slice-2-note-detail: Command check slice-2-build-and-test "
            "(npm test -- --test-name-pattern=slice-2) failed with code 1: 13 ✖ failing tests:\n"
            "AssertionError [ERR_ASSERTION]: Expected values to be strictly equal:\n"
            "200 !== 404\n"
            "    at TestContext.<anonymous> "
            "(/home/kyrie/cxprojects/notes-app/test/detail.test.mjs:42:10)\n"
            "    at process.processTicksAndRejections "
            "(node:internal/process/task_queues:95:5)"
        )

        esc_new = gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                pause_kind="blocked",
                category="blocked",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary=(
                    "任务 slice-2-note-detail 的检查 slice-2-build-and-test 未通过"
                    "（退出码 1，共 13 项测试失败）。请决定下一步处理方式。"
                ),
                raw_error=raw_stack,
                recommended_option_id="investigate_and_fix",
                options=[
                    SymmetricOption(
                        option_id="investigate_and_fix",
                        label="继续排查并修复",
                        summary="让 Hermes 根据原始报错定位根因、修复代码并重跑失败检查。",
                        failure_cost="会继续消耗执行步数与时间。",
                        is_do_nothing_baseline=False,
                    ),
                    SymmetricOption(
                        option_id="adjust_acceptance_and_retry",
                        label="放宽或调整验收后重跑",
                        summary="指定需调整的检查条件或范围后重新验证。",
                        failure_cost="可能缩小自动化验收覆盖面。",
                        is_do_nothing_baseline=False,
                    ),
                    SymmetricOption(
                        option_id="pause_and_keep_state",
                        label="暂缓并保留现场",
                        summary="保持当前暂停状态与工作区现场不动，留待人工排查。",
                        failure_cost="当前交付将保持等待。",
                        is_do_nothing_baseline=True,
                    ),
                ],
                hermes_evidence=["受阻任务: slice-2-note-detail", "失败测试数: 13"],
            )
        )

        # Legacy record with raw_error="" and stacktrace directly inside question_summary
        esc_legacy = gstore.create_escalation(
            EscalationPacket(
                escalation_id="esc-f377b52dee2e",
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                pause_kind="blocked",
                category="blocked",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary=raw_stack,
                raw_error="",
                options=[],
            )
        )

        # Legacy Zeus chat bubble containing raw [Escalation esc-3cb535a7e292] dump + card with
        # duplicate label==summary and default English placeholder failure_cost
        dup_label = "统一使用 detail.ts 的 { active, count } 返回结构"
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content=(
                "[Escalation esc-3cb535a7e292] category=decision risk=medium\n"
                "Question: 两个路由字段不一致，请确定统一口径。\n"
                "Observed evidence:\n"
                "  - server/app.ts:88-99\n"
                "Symmetric options (compare downsides explicitly):\n"
                f"  - [opt-1] {dup_label}: {dup_label} | Failure/downside cost: "
                "Not explicitly analyzed; confirm downside before approving.\n"
                "  - [defer] Keep paused / do nothing for now [do-nothing baseline]: "
                "Leave paused | Failure/downside cost: Delivery waits."
            ),
            project_id=project.project_id,
            project_slug=project.slug,
        )
        esc_dup = gstore.create_escalation(
            EscalationPacket(
                escalation_id="esc-3cb535a7e292",
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                pause_kind="clarify",
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="两个路由字段不一致，请确定统一口径。",
                options=[
                    SymmetricOption(
                        option_id="opt-1",
                        label=dup_label,
                        summary=dup_label,
                        failure_cost="Not explicitly analyzed; confirm downside before approving.",
                        is_do_nothing_baseline=False,
                    ),
                    SymmetricOption(
                        option_id="opt-2",
                        label="保持现状暂缓处理",
                        summary="暂不改动现有接口，等待人工确认。",
                        failure_cost="当前交付保持等待。",
                        is_do_nothing_baseline=True,
                    ),
                ],
            )
        )

        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{url}/threads/{thread.thread_id}")

        # 0. Zeus chat bubble must strip legacy mechanical [Escalation esc-...] dump
        assistant_bubble = page.locator(".zeus-assistant-text").last
        expect(assistant_bubble).to_be_visible(timeout=10_000)
        expect(assistant_bubble).not_to_contain_text("[Escalation esc-3cb535a7e292]")
        expect(assistant_bubble).not_to_contain_text("Observed evidence:")
        expect(assistant_bubble).not_to_contain_text("Not explicitly analyzed")

        # Composer Dock holds the single authoritative ruling form (3 queued, no duplicate cards).
        dock = page.locator("#zeus-escalation-dock")
        expect(dock).to_be_visible(timeout=10_000)
        expect(dock).to_have_attribute("data-dock-state", "expanded")
        expect(dock.locator(".esc-dock-counter")).to_have_text("1 / 3")
        expect(page.locator(".esc-card")).to_have_count(1)
        expect(page.locator(".esc-timeline-anchor")).to_have_count(3)

        def _focus_in_dock(esc_id: str):
            anchor = page.locator(f".esc-timeline-anchor[data-escalation-id='{esc_id}']")
            expect(anchor).to_be_visible()
            open_btn = anchor.locator(".esc-anchor-open")
            if open_btn.count() > 0:
                open_btn.click()
            card = dock.locator(f".esc-card[data-escalation-id='{esc_id}']")
            expect(card).to_be_visible(timeout=10_000)
            return card

        # 0b. Card esc-3cb535a7e292 omits duplicate summary==label and English placeholder cost
        card_dup = _focus_in_dock(esc_dup.escalation_id)
        opt1 = card_dup.locator("[data-option-id='opt-1']")
        expect(opt1.locator("strong")).to_have_text(dup_label)
        expect(opt1.locator("p")).to_have_count(0)
        expect(opt1.locator(".esc-failure-cost")).to_have_count(0)
        expect(card_dup.locator("[data-option-id='opt-2'] .esc-failure-cost")).to_be_visible()

        # 1. New Hermes-summarized escalation: clean h3, recommended tag, collapsed raw_error
        card_new = _focus_in_dock(esc_new.escalation_id)
        expect(card_new.locator(".esc-question")).to_contain_text("slice-2-note-detail")
        expect(card_new.locator(".esc-question")).not_to_contain_text("AssertionError")
        expect(card_new.locator(".esc-option-card")).to_have_count(3)
        expect(
            card_new.locator("[data-option-id='investigate_and_fix'] .esc-recommended-tag")
        ).to_be_visible()
        # Symmetric anti-deference: no option is pre-selected on load
        expect(card_new.locator(".esc-option-card[data-selected='true']")).to_have_count(0)

        details_new = card_new.locator("details.esc-evidence")
        expect(details_new).to_be_visible()
        expect(details_new).not_to_have_attribute("open", "")
        expect(details_new.locator("summary")).to_contain_text("raw error")
        expect(details_new.locator(".esc-raw-error")).not_to_be_visible()

        details_new.locator("summary").click()
        expect(details_new).to_have_attribute("open", "")
        expect(details_new.locator(".esc-raw-error")).to_be_visible()
        expect(details_new.locator(".esc-raw-error")).to_contain_text(
            "processTicksAndRejections"
        )

        # 2. Legacy record (esc-f377b52dee2e): defensively folded into <details> + 3 default options
        card_legacy = _focus_in_dock(esc_legacy.escalation_id)
        expect(card_legacy.locator(".esc-question")).to_contain_text("slice-2-note-detail")
        expect(card_legacy.locator(".esc-question")).not_to_contain_text("AssertionError")
        expect(card_legacy.locator(".esc-question")).not_to_contain_text(
            "processTicksAndRejections"
        )
        expect(card_legacy.locator(".esc-option-card")).to_have_count(3)
        expect(card_legacy.locator("[data-option-id='investigate_and_fix']")).to_be_visible()
        expect(
            card_legacy.locator("[data-option-id='adjust_acceptance_and_retry']")
        ).to_be_visible()
        expect(card_legacy.locator("[data-option-id='pause_and_keep_state']")).to_be_visible()
        details_legacy = card_legacy.locator("details.esc-evidence")
        expect(details_legacy).to_have_attribute("data-legacy-folded", "true")
        expect(details_legacy).not_to_have_attribute("open", "")
        details_legacy.locator("summary").click()
        expect(details_legacy.locator(".esc-raw-error")).to_be_visible()
        expect(details_legacy.locator(".esc-raw-error")).to_contain_text("AssertionError")

        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_ux_polish_draft_persistence_scroll_to_end_and_message_copy(
    browser, tmp_path: Path
) -> None:
    """Verify per-thread/reload draft persistence, scroll-to-end button, and message/path copy."""
    expect = playwright.expect

    def _factory(
        *,
        olympus_home: Path,
        provider: Any = None,
        model: str | None = None,
        base_url: str | None = None,
        record_only: bool = False,
        control_plane: bool = False,
        **_: Any,
    ) -> ZeusService:
        mock_provider = MockLLMProvider(
            [
                LLMResponse(
                    content="Acknowledged draft message.",
                    usage=UsageStats(input_tokens=10, output_tokens=8),
                )
            ]
        )
        return ZeusService(
            provider=mock_provider,
            config=ZeusConfig(
                olympus_home=olympus_home,
                use_external_host_driver=False,
            ),
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        thread_a = gstore.get_or_create_zeus_thread(
            thread_id="zt-ux-polish-a", title="UX Polish Thread A"
        )
        thread_b = gstore.get_or_create_zeus_thread(
            thread_id="zt-ux-polish-b", title="UX Polish Thread B"
        )

        assistant_markdown = (
            "Please inspect `web/src/components/ZeusShell.tsx` and confirm:\n\n"
            "- **Draft persistence** survives reloads\n"
            "- Scroll pill appears when scrolled up"
        )
        for idx in range(10):
            gstore.append_zeus_message(
                thread_id=thread_a.thread_id,
                role="user",
                content=f"User prompt #{idx} for scroll depth validation",
            )
            gstore.append_zeus_message(
                thread_id=thread_a.thread_id,
                role="assistant",
                content=(
                    assistant_markdown
                    if idx == 9
                    else f"Detailed assistant reply #{idx}\n\n" + ("Line of output\n" * 6)
                ),
            )
        gstore.append_zeus_message(
            thread_id=thread_b.thread_id,
            role="user",
            content="Thread B opener",
        )

        page = browser.new_page(viewport={"width": 1280, "height": 760})
        page.add_init_script(
            """(() => {
              window.__copiedTexts = [];
              const clip = {
                writeText: async (text) => {
                  window.__copiedTexts.push(String(text));
                },
              };
              try {
                Object.defineProperty(navigator, "clipboard", {
                  value: clip,
                  configurable: true,
                });
              } catch {
                // fallback if non-configurable
              }
            })();"""
        )

        url = ctx["url"]
        page.goto(f"{url}/threads/{thread_a.thread_id}")
        composer = page.locator("#zeus-composer-input")
        expect(composer).to_be_visible(timeout=10_000)

        # 1. Per-thread & reload draft persistence.
        composer.fill("Draft persisted for thread A")
        page.goto(f"{url}/threads/{thread_b.thread_id}")
        expect(composer).to_have_value("", timeout=10_000)
        composer.fill("Draft persisted for thread B")

        # Return to thread A -> thread A draft restored, thread B draft kept separately.
        page.goto(f"{url}/threads/{thread_a.thread_id}")
        expect(composer).to_have_value("Draft persisted for thread A", timeout=10_000)

        # Reload page -> draft still survives.
        page.reload()
        expect(composer).to_have_value("Draft persisted for thread A", timeout=10_000)

        # 2. Scroll-to-end button: hidden at bottom, visible scrolled up, scrolls down on click.
        timeline = page.locator("#zeus-timeline")
        expect(timeline).to_be_visible(timeout=10_000)
        expect(page.locator('article[data-role="assistant"]').last).to_be_visible(timeout=10_000)
        scroll_btn = page.locator('[data-scroll-to-end="true"]')
        page.evaluate(
            """() => {
              const el = document.getElementById("zeus-timeline");
              if (el) {
                el.scrollTop = el.scrollHeight;
                el.dispatchEvent(new Event("scroll"));
              }
            }"""
        )
        expect(scroll_btn).to_have_count(0, timeout=5_000)

        page.evaluate(
            """() => {
              const el = document.getElementById("zeus-timeline");
              if (el) {
                el.scrollTop = 0;
                el.dispatchEvent(new Event("scroll"));
              }
            }"""
        )
        expect(scroll_btn).to_be_visible(timeout=5_000)
        scroll_btn.click()
        expect(scroll_btn).to_have_count(0, timeout=5_000)
        page.wait_for_function(
            """() => {
              const el = document.getElementById("zeus-timeline");
              return el && (el.scrollHeight - el.scrollTop - el.clientHeight) < 160;
            }""",
            timeout=5_000,
        )

        # 3. Whole-message copy (user + assistant) & inline file-path copy.
        last_user = page.locator('article[data-role="user"]').last
        last_user.hover()
        user_copy = last_user.locator("[data-copy-message]")
        user_copy.click()
        expect(user_copy).to_have_attribute("data-copied", "true", timeout=5_000)

        last_assistant = page.locator('article[data-role="assistant"]').last
        last_assistant.hover()
        assistant_copy = last_assistant.locator("[data-copy-message]")
        assistant_copy.click()
        expect(assistant_copy).to_have_attribute("data-copied", "true", timeout=5_000)

        path_copy = last_assistant.locator(
            '[data-copy-path="web/src/components/ZeusShell.tsx"]'
        )
        path_copy.click(force=True)

        copied = page.evaluate("() => window.__copiedTexts")
        assert copied[0] == "User prompt #9 for scroll depth validation"
        assert copied[1] == assistant_markdown
        assert copied[2] == "web/src/components/ZeusShell.tsx"

        # Submitting clears persisted draft for thread A, while thread B draft remains intact.
        page.locator("#zeus-composer-send").click()
        expect(composer).to_have_value("", timeout=10_000)
        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Acknowledged draft message.", timeout=10_000
        )
        page.reload()
        expect(composer).to_have_value("", timeout=10_000)

        page.goto(f"{url}/threads/{thread_b.thread_id}")
        expect(composer).to_have_value("Draft persisted for thread B", timeout=10_000)

        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_ux_polish_large_paste_slash_menu_and_unicode_strip(
    browser, tmp_path: Path
) -> None:
    """Verify large paste capsules, slash command autocomplete, and invisible Unicode strip."""
    expect = playwright.expect
    received_messages: list[str] = []

    def _factory(
        *,
        olympus_home: Path,
        provider: Any = None,
        model: str | None = None,
        base_url: str | None = None,
        record_only: bool = False,
        control_plane: bool = False,
        **_: Any,
    ) -> ZeusService:
        mock_provider = MockLLMProvider(
            [
                LLMResponse(
                    content="Received stitched large paste payload.",
                    usage=UsageStats(input_tokens=20, output_tokens=10),
                )
            ]
        )
        svc = ZeusService(
            provider=mock_provider,
            config=ZeusConfig(
                olympus_home=olympus_home,
                use_external_host_driver=False,
            ),
        )
        orig_send = svc.send_message

        def _wrapped_send(message: str, **kwargs: Any):
            received_messages.append(message)
            return orig_send(message, **kwargs)

        svc.send_message = _wrapped_send  # type: ignore[method-assign]
        return svc

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        page = browser.new_page(viewport={"width": 1280, "height": 820})
        url = ctx["url"]
        page.goto(f"{url}/")
        composer = page.locator("#zeus-composer-input")
        expect(composer).to_be_visible(timeout=10_000)

        # 5. Slash command autocomplete: keyboard nav, Enter/Tab selection, Esc dismiss, IME guard.
        composer.click()
        composer.fill("/")
        slash_menu = page.locator("#zeus-slash-menu")
        expect(slash_menu).to_be_visible(timeout=5_000)
        expect(slash_menu.locator('[data-slash-command="/recall"]')).to_be_visible()
        expect(slash_menu.locator('[data-slash-command="/status"]')).to_be_visible()

        # ArrowDown selects /status (2nd entry), Enter prefills concrete status prompt.
        composer.press("ArrowDown")
        expect(slash_menu.locator('[data-slash-command="/status"]')).to_have_attribute(
            "aria-selected", "true"
        )
        composer.press("Enter")
        expect(slash_menu).to_have_count(0, timeout=5_000)
        status_val = composer.input_value()
        assert status_val and not status_val.startswith("/")

        # Filter to /recall and accept with Tab.
        composer.fill("/re")
        expect(slash_menu).to_be_visible(timeout=5_000)
        expect(slash_menu.locator('[role="option"]')).to_have_count(1)
        composer.press("Tab")
        expect(composer).to_have_value("/recall ")
        expect(slash_menu).to_have_count(0)

        # Argless command /settings via Tab must dismiss menu, then Enter executes navigation.
        composer.fill("/set")
        expect(slash_menu).to_be_visible(timeout=5_000)
        composer.press("Tab")
        expect(composer).to_have_value("/settings")
        expect(slash_menu).to_have_count(0, timeout=5_000)
        composer.press("Enter")
        page.wait_for_url("**/settings", timeout=5_000)

        # Return to Zeus and verify typing /runs + Enter executes directly without looping.
        page.goto(f"{url}/")
        expect(composer).to_be_visible(timeout=10_000)
        composer.fill("/runs")
        expect(slash_menu).to_be_visible(timeout=5_000)
        composer.press("Enter")
        page.wait_for_url("**/runs", timeout=5_000)

        # Return to Zeus to continue remaining checks.
        page.goto(f"{url}/")
        expect(composer).to_be_visible(timeout=10_000)

        # Esc closes menu without changing input.
        composer.fill("/")
        expect(slash_menu).to_be_visible(timeout=5_000)
        composer.press("Escape")
        expect(slash_menu).to_have_count(0, timeout=5_000)
        expect(composer).to_have_value("/")

        # IME composition state must not pop up slash menu.
        composer.fill("")
        page.evaluate(
            """() => {
              const el = document.getElementById("zeus-composer-input");
              el.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
            }"""
        )
        composer.fill("/")
        expect(slash_menu).to_have_count(0)
        page.evaluate(
            """() => {
              const el = document.getElementById("zeus-composer-input");
              el.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
            }"""
        )
        expect(slash_menu).to_be_visible(timeout=5_000)
        composer.fill("")

        # 6. Invisible Unicode stripping on paste (preserves CJK, newlines, and emoji ZWJ).
        dirty_text = "安全检查\u200b第二行\n\u202e控制符\u2066结束\ufeff 👨‍👩‍👧‍👦"
        page.evaluate(
            """(txt) => {
              const dt = new DataTransfer();
              dt.setData("text/plain", txt);
              const ev = new ClipboardEvent("paste", {
                bubbles: true,
                cancelable: true,
                clipboardData: dt,
              });
              document.getElementById("zeus-composer-input").dispatchEvent(ev);
            }""",
            dirty_text,
        )
        unicode_notice = page.locator("#zeus-composer-unicode-notice")
        expect(unicode_notice).to_be_visible(timeout=5_000)
        expect(unicode_notice).to_contain_text("4")
        cleaned_val = composer.input_value()
        assert cleaned_val == "安全检查第二行\n控制符结束 👨‍👩‍👧‍👦"
        for ch in ("\u200b", "\u202e", "\u2066", "\ufeff"):
            assert ch not in cleaned_val

        # 4. Large text paste (>= 32768 chars) collapses into pasted-text.txt / -2.txt capsules.
        composer.fill("")
        large_payload_1 = "HEADER_ONE\n" + ("A" * 33_000) + "\nTAIL_ONE"
        large_payload_2 = "HEADER_TWO\n" + ("B" * 33_000) + "\nTAIL_TWO"
        for payload in (large_payload_1, large_payload_2):
            page.evaluate(
                """(txt) => {
                  const dt = new DataTransfer();
                  dt.setData("text/plain", txt);
                  const ev = new ClipboardEvent("paste", {
                    bubbles: true,
                    cancelable: true,
                    clipboardData: dt,
                  });
                  document.getElementById("zeus-composer-input").dispatchEvent(ev);
                }""",
                payload,
            )

        expect(composer).to_have_value("")
        capsule_1 = page.locator('[data-pasted-text-name="pasted-text.txt"]')
        capsule_2 = page.locator('[data-pasted-text-name="pasted-text-2.txt"]')
        expect(capsule_1).to_be_visible(timeout=5_000)
        expect(capsule_2).to_be_visible(timeout=5_000)

        # Open preview modal and close with Escape.
        capsule_1.locator("[data-preview-pasted-text]").click()
        preview_modal = page.locator("#zeus-pasted-text-preview")
        expect(preview_modal).to_be_visible(timeout=5_000)
        expect(preview_modal).to_contain_text("HEADER_ONE")
        page.keyboard.press("Escape")
        expect(preview_modal).to_have_count(0, timeout=5_000)

        # Remove second capsule, keep first, add note, and submit -> full text stitched back.
        capsule_2.locator("[data-remove-pasted-text]").click()
        expect(capsule_2).to_have_count(0, timeout=5_000)
        composer.fill("Review attached log")
        page.locator("#zeus-composer-send").click()

        expect(page.locator("#zeus-timeline")).to_contain_text(
            "Received stitched large paste payload.", timeout=10_000
        )
        expect(page.locator("[data-pasted-text-capsule]")).to_have_count(0, timeout=5_000)
        assert len(received_messages) == 1
        sent = received_messages[0]
        assert "Review attached log" in sent
        assert "--- pasted-text.txt ---" in sent
        assert "HEADER_ONE" in sent and "TAIL_ONE" in sent
        assert len(sent) >= len(large_payload_1)

        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_ux_polish_spa_thread_switch_no_draft_leak_and_inflight_send_isolation(
    browser, tmp_path: Path
) -> None:
    """SPA thread switches never cross-write drafts, and in-flight sends keep target draft safe."""
    expect = playwright.expect

    send_started = threading.Event()
    release_send = threading.Event()
    hold_next_send = {"active": False}

    def _factory(
        *,
        olympus_home: Path,
        provider: Any = None,
        model: str | None = None,
        base_url: str | None = None,
        record_only: bool = False,
        control_plane: bool = False,
        **_: Any,
    ) -> ZeusService:
        mock_provider = MockLLMProvider(
            [
                LLMResponse(
                    content="Done with thread A send.",
                    usage=UsageStats(input_tokens=8, output_tokens=6),
                )
            ]
        )
        svc = ZeusService(
            provider=mock_provider,
            config=ZeusConfig(
                olympus_home=olympus_home,
                use_external_host_driver=False,
            ),
        )
        orig_send = svc.send_message

        def _wrapped_send(message: str, **kwargs: Any):
            if hold_next_send["active"]:
                send_started.set()
                release_send.wait(timeout=10.0)
            return orig_send(message, **kwargs)

        svc.send_message = _wrapped_send  # type: ignore[method-assign]
        return svc

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        thread_a = gstore.get_or_create_zeus_thread(
            thread_id="zt-spa-draft-a", title="SPA Draft Alpha"
        )
        thread_b = gstore.get_or_create_zeus_thread(
            thread_id="zt-spa-draft-b", title="SPA Draft Beta"
        )
        gstore.append_zeus_message(
            thread_id=thread_a.thread_id,
            role="user",
            content="Alpha seed message",
        )
        gstore.append_zeus_message(
            thread_id=thread_b.thread_id,
            role="user",
            content="Beta seed message",
        )
        gstore.promote_zeus_thread_head(thread_a.thread_id)

        page = browser.new_page(viewport={"width": 1360, "height": 820})
        page.add_init_script(
            """(() => {
              window.__draftWrites = [];
              const origSet = Storage.prototype.setItem;
              Storage.prototype.setItem = function(key, value) {
                if (typeof key === "string" && key.startsWith("olympus.zeus.draft.v1:")) {
                  window.__draftWrites.push({ key, value: String(value) });
                }
                return origSet.call(this, key, value);
              };
            })();"""
        )

        url = ctx["url"]
        page.goto(f"{url}/threads/{thread_a.thread_id}")
        composer = page.locator("#zeus-composer-input")
        expect(composer).to_be_visible(timeout=10_000)

        # Ensure sidebar is pinned open and expand Past Chapters for SPA thread switching.
        toggle_btn = page.locator("#zeus-sidebar-toggle")
        if toggle_btn.is_visible():
            toggle_btn.click()
        chapters_toggle = page.locator('button:has-text("Past Chapters")').first
        expect(chapters_toggle).to_be_visible(timeout=5_000)
        chapters_toggle.click()

        composer.fill("Alpha private draft")
        expect(composer).to_have_value("Alpha private draft")

        # SPA switch to Beta via sidebar button (no page reload).
        beta_nav = page.locator('button:has-text("SPA Draft Beta")').first
        expect(beta_nav).to_be_visible(timeout=5_000)
        beta_nav.click()
        page.wait_for_url(f"**/threads/{thread_b.thread_id}", timeout=5_000)
        expect(composer).to_have_value("", timeout=5_000)

        # Verify Alpha's draft was never written under Beta's storage key during transition.
        writes_after_b = page.evaluate("() => window.__draftWrites")
        beta_key = f"olympus.zeus.draft.v1:{thread_b.thread_id}"
        assert not any(
            entry["key"] == beta_key and "Alpha private draft" in entry["value"]
            for entry in writes_after_b
        ), f"Cross-thread draft leak detected: {writes_after_b}"

        composer.fill("Beta private draft")

        # SPA switch back to Alpha and verify Beta never leaked into Alpha.
        alpha_nav = page.locator('button:has-text("SPA Draft Alpha")').first
        alpha_nav.click()
        expect(composer).to_have_value("Alpha private draft", timeout=5_000)
        writes_after_a = page.evaluate("() => window.__draftWrites")
        alpha_key = f"olympus.zeus.draft.v1:{thread_a.thread_id}"
        assert not any(
            entry["key"] == alpha_key and "Beta private draft" in entry["value"]
            for entry in writes_after_a
        ), f"Cross-thread draft leak detected: {writes_after_a}"

        # Hold Alpha's server-side POST /messages while switching to Beta mid-flight.
        hold_next_send["active"] = True

        page.locator("#zeus-composer-send").click()
        assert send_started.wait(timeout=5.0)

        # Switch to Beta while Alpha send is still in flight and edit Beta's draft.
        beta_nav.click()
        page.wait_for_url(f"**/threads/{thread_b.thread_id}", timeout=5_000)
        expect(composer).to_have_value("Beta private draft", timeout=5_000)
        composer.fill("Beta edited mid-flight")

        # Release Alpha's send response and wait for it to finish.
        release_send.set()
        page.wait_for_function(
            """(k) => window.localStorage.getItem(k) === null""",
            arg=alpha_key,
            timeout=10_000,
        )

        # Beta's in-memory and persisted draft must remain untouched.
        expect(composer).to_have_value("Beta edited mid-flight", timeout=5_000)
        beta_stored = page.evaluate("(k) => window.localStorage.getItem(k)", beta_key)
        assert beta_stored is not None and "Beta edited mid-flight" in beta_stored

        # Switching back to Alpha shows its draft was properly cleared.
        alpha_nav.click()
        expect(composer).to_have_value("", timeout=5_000)

        page.close()
    finally:
        _stop_server(ctx)


def test_composer_escalation_dock_collapse_inline_code_and_no_clipping(
    tmp_path: Path, browser
) -> None:
    """Composer Dock sits above composer, renders inline code, collapses cleanly, no clip."""
    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        repo: Path = ctx["repo"]
        gstore = GlobalStore(olympus_home / "global.db")
        project = gstore.create_project(
            ProjectRecord(
                slug="blacknote",
                name="BlackNote",
                root_path=str(repo),
                state_dir=str(repo / ".olympus"),
                context_path=str(olympus_home / "context" / "projects" / "blacknote.md"),
            )
        )
        thread = gstore.get_or_create_zeus_thread(title="BlackNote API Alignment")
        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Align like/collect interaction contract",
                status="awaiting_human",
            )
        )
        esc = gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                pause_kind="clarify",
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary=(
                    "点赞与收藏接口对外返回结构存在历史分歧（`{ active, count }` 与 "
                    "`{ liked, likeCount }`），请决定是否统一对外契约。"
                ),
                recommended_option_id="opt-1",
                options=[
                    SymmetricOption(
                        option_id="opt-1",
                        label="统一新契约 `{ active, count }`",
                        summary=(
                            "全部交互接口统一返回 `{ active, count }` 并下线旧路由 "
                            "`POST /api/notes/:id/like-legacy`。"
                        ),
                        failure_cost="需同步更新 2 处旧前端调用方并回归验证。",
                        is_do_nothing_baseline=False,
                    ),
                    SymmetricOption(
                        option_id="opt-2",
                        label="双字段兼容过渡",
                        summary=(
                            "响应同时返回 `{ active, count }` 与 `{ liked, likeCount }`，"
                            "保障旧客户端无缝过渡且避免接口突发破坏。"
                        ),
                        failure_cost="响应体积略增，需在下个迭代清理兼容字段。",
                        is_do_nothing_baseline=False,
                    ),
                    SymmetricOption(
                        option_id="opt-3",
                        label="保持现状暂缓",
                        summary="暂停本次契约重构，维持现有两套字段与路由行为不变。",
                        failure_cost="两套命名继续并存，后续维护成本更高。",
                        is_do_nothing_baseline=True,
                    ),
                ],
                hermes_evidence=[
                    "路由冲突：`server/routes/detail.ts:48` 与 `server/routes/interactions.ts:112`",
                    "当前受影响单元测试：`test/interactions.test.mjs` 共 24 项通过",
                ],
            )
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{ctx['url']}/threads/{thread.thread_id}")

        dock = page.locator("#zeus-escalation-dock")
        composer = page.locator("#zeus-composer")
        expect(dock).to_be_visible(timeout=10_000)
        expect(dock).to_have_attribute("data-dock-state", "expanded")
        expect(composer).to_be_visible()

        # 1. Dock sits directly above #zeus-composer.
        dock_box = dock.bounding_box()
        comp_box = composer.bounding_box()
        assert dock_box is not None and comp_box is not None
        assert dock_box["y"] + dock_box["height"] <= comp_box["y"] + 4

        # 2. Inline backticks are rendered as <code> elements with zero raw backticks leaked.
        card = dock.locator(f".esc-card[data-escalation-id='{esc.escalation_id}']")
        expect(card.locator(".esc-question code")).to_have_count(2)
        expect(card.locator("[data-option-id='opt-1'] code")).to_have_count(3)
        expect(card.locator("[data-option-id='opt-2'] code")).to_have_count(2)
        assert "`" not in card.inner_text()

        # 3. Zero horizontal clipping across all 3 option cards on desktop and narrow mobile.
        for vp in ({"width": 1440, "height": 900}, {"width": 390, "height": 844}):
            page.set_viewport_size(vp)
            page.wait_for_timeout(150)
            overflow_report = card.evaluate(
                """(root) => {
                  const cards = Array.from(root.querySelectorAll('.esc-option-card'));
                  return cards.map((el) => ({
                    id: el.getAttribute('data-option-id'),
                    scrollW: el.scrollWidth,
                    clientW: el.clientWidth,
                    rectW: Math.round(el.getBoundingClientRect().width),
                  }));
                }"""
            )
            assert len(overflow_report) == 3
            for item in overflow_report:
                assert item["scrollW"] <= item["clientW"] + 1, f"Clipped option at {vp}: {item}"

        # 4. Collapse to 1-line compact bar and expand back cleanly.
        page.set_viewport_size({"width": 1440, "height": 900})
        dock.locator(".esc-dock-collapse").click()
        expect(dock).to_have_attribute("data-dock-state", "collapsed")
        collapsed_box = dock.bounding_box()
        assert collapsed_box is not None and collapsed_box["height"] <= 64
        expect(dock.locator(".esc-card")).to_have_count(0)

        dock.locator(".esc-dock-expand").click()
        expect(dock).to_have_attribute("data-dock-state", "expanded")
        expect(card).to_be_visible()

        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_composer_paste_dedupes_items_and_files_with_different_metadata(
    tmp_path: Path, browser
) -> None:
    """Ctrl+V with duplicate clipboardData.items and files attaches once."""
    ctx = _start_server(tmp_path)
    try:
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1280, "height": 860})
        page.goto(f"{ctx['url']}/")
        composer = page.locator("#zeus-composer-input")
        expect(composer).to_be_visible(timeout=10_000)

        png_b64 = (
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwC"
            "AAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        )
        page.evaluate(
            """(b64) => {
              const bin = atob(b64);
              const bytes = new Uint8Array(bin.length);
              for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
              const fromItems = new File([bytes], "image.png", {
                type: "image/png",
                lastModified: 1700000000100,
              });
              const fromFiles = new File([bytes], "screenshot-dup.png", {
                type: "image/png",
                lastModified: 1700000000999,
              });
              const ev = new Event("paste", { bubbles: true, cancelable: true });
              Object.defineProperty(ev, "clipboardData", {
                value: {
                  items: [{ kind: "file", type: "image/png", getAsFile: () => fromItems }],
                  files: [fromFiles],
                  getData: () => "",
                },
              });
              document.getElementById("zeus-composer-input").dispatchEvent(ev);
            }""",
            png_b64,
        )

        thumbs = page.locator('#zeus-composer-attachments [data-attachment-status="ready"]')
        expect(thumbs).to_have_count(1, timeout=10_000)
        page.wait_for_timeout(300)
        expect(page.locator("#zeus-composer-attachments [data-composer-attachment]")).to_have_count(
            1
        )
        page.close()
    finally:
        _stop_server(ctx)


def test_composer_dock_nosse_cross_thread_ruling_syncs_topbar_and_removes_card(
    tmp_path: Path, browser
) -> None:
    """In ?nosse=1 mode, resolving a cross-thread ruling clears Dock and topbar count."""
    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        repo: Path = ctx["repo"]
        gstore = GlobalStore(olympus_home / "global.db")
        project = gstore.create_project(
            ProjectRecord(
                slug="blacknote",
                name="BlackNote",
                root_path=str(repo),
                state_dir=str(repo / ".olympus"),
                context_path=str(olympus_home / "context" / "projects" / "blacknote.md"),
            )
        )
        th_other = gstore.get_or_create_zeus_thread(
            thread_id="zth-nosse-other",
            title="Other Thread",
        )
        th_current = gstore.get_or_create_zeus_thread(
            thread_id="zth-nosse-current",
            title="Current Clean Thread",
        )
        gstore.append_zeus_message(
            thread_id=th_current.thread_id,
            role="user",
            content="Status check",
        )
        del_other = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=th_other.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Cross-thread ruling",
                status="awaiting_human",
            )
        )
        esc_other = gstore.create_escalation(
            EscalationPacket(
                zeus_thread_id=th_other.thread_id,
                delegation_id=del_other.delegation_id,
                project_id=project.project_id,
                pause_kind="clarify",
                category="decision",
                risk_tier="low",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="是否保留旧版导出接口？",
                options=[
                    SymmetricOption(
                        option_id="keep",
                        label="保留旧版导出",
                        summary="维持兼容行为。",
                        failure_cost="需额外维护。",
                        is_do_nothing_baseline=True,
                    ),
                    SymmetricOption(
                        option_id="drop",
                        label="移除旧版导出",
                        summary="统一使用新版接口。",
                        failure_cost="旧调用方需更新。",
                        is_do_nothing_baseline=False,
                    ),
                ],
            )
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1280, "height": 860})
        page.goto(f"{ctx['url']}/threads/{th_current.thread_id}?nosse=1")

        capsule = page.locator("#zeus-live-capsule")
        dock = page.locator("#zeus-escalation-dock")
        expect(capsule).to_have_attribute("data-pending", "true", timeout=10_000)
        expect(capsule).to_contain_text("1 awaiting ruling")
        expect(dock).to_be_visible()
        expect(dock).to_have_attribute("data-dock-state", "collapsed")
        expect(dock).to_have_attribute("data-dock-scope", "other")

        # Expand and resolve in place without SSE.
        dock.locator(".esc-dock-expand").click()
        card = dock.locator(f".esc-card[data-escalation-id='{esc_other.escalation_id}']")
        expect(card).to_be_visible()
        card.locator("[data-option-id='keep']").click()
        card.locator(".esc-confirm-btn").click()

        # Dock must unmount and topbar badge must drop to 0 without waiting for SSE.
        expect(dock).to_have_count(0, timeout=10_000)
        expect(capsule).to_have_attribute("data-pending", "false", timeout=10_000)
        expect(capsule).to_contain_text("0 awaiting ruling")
        assert capsule.get_attribute("aria-controls") is None
        page.close()
    finally:
        _stop_server(ctx)


def test_command_palette_shortcuts_and_sidebar_project_filter(
    tmp_path: Path, browser
) -> None:
    """Verify Ctrl+K Command Palette, ? Shortcuts Dialog, IME guard, and sidebar project filter."""
    ctx = _start_server(tmp_path)
    try:
        olympus_home: Path = ctx["olympus_home"]
        repo: Path = ctx["repo"]
        gstore = GlobalStore(olympus_home / "global.db")

        gstore.create_project(
            ProjectRecord(
                slug="olympus4swe",
                name="Olympus Core",
                root_path=str(repo),
                state_dir=str(repo / ".olympus"),
                context_path=str(olympus_home / "context" / "projects" / "olympus4swe.md"),
            )
        )
        gstore.create_project(
            ProjectRecord(
                slug="blacknote-beta",
                name="BlackNote Studio",
                root_path=str(repo / "blacknote"),
                state_dir=str(repo / "blacknote" / ".olympus"),
                context_path=str(olympus_home / "context" / "projects" / "blacknote-beta.md"),
            )
        )
        gstore.create_project(
            ProjectRecord(
                slug="legacy-archive",
                name="Legacy Archive",
                root_path=str(repo / "legacy"),
                state_dir=str(repo / "legacy" / ".olympus"),
                context_path=str(olympus_home / "context" / "projects" / "legacy-archive.md"),
                status="archived",
            )
        )

        ch_old = gstore.get_or_create_zeus_thread(
            thread_id="zth-palette-old",
            title="Design Review Chapter",
        )
        gstore.append_zeus_message(
            thread_id=ch_old.thread_id,
            role="user",
            content="Old chapter marker message",
        )
        ch_head = gstore.get_or_create_zeus_thread(
            thread_id="zth-palette-head",
            title="Current Active Chapter",
        )
        gstore.append_zeus_message(
            thread_id=ch_head.thread_id,
            role="user",
            content="Current active marker message",
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{ctx['url']}/")
        expect(page.locator("#zeus-shell")).to_be_visible()

        # Pin sidebar so the project filter is visible and interactive.
        page.locator("#zeus-sidebar-toggle").click()
        expect(page.locator("#zeus-active-project-list [data-project-row]")).to_have_count(
            2, timeout=10_000
        )

        # 1. Sidebar live project filter: active match, archived auto-reveal, empty state, clear.
        filter_input = page.locator("#zeus-project-filter-input")
        filter_input.fill("blacknote")
        expect(page.locator("#zeus-active-project-list [data-project-row]")).to_have_count(1)
        expect(
            page.locator('#zeus-active-project-list [data-project-row="blacknote-beta"]')
        ).to_be_visible()

        filter_input.fill("legacy")
        expect(page.locator("#zeus-active-project-list")).to_have_count(0)
        expect(
            page.locator('#zeus-archived-project-list [data-project-row="legacy-archive"]')
        ).to_be_visible()

        filter_input.fill("no-such-project-999")
        expect(page.locator("#zeus-project-filter-empty")).to_be_visible()
        page.locator("#zeus-project-filter-clear").click()
        expect(page.locator("#zeus-active-project-list [data-project-row]")).to_have_count(2)

        # 2. IME composition guard: Ctrl+K with isComposing=true must NOT open Command Palette.
        page.evaluate(
            """() => {
                window.dispatchEvent(new KeyboardEvent('keydown', {
                    key: 'k', ctrlKey: true, isComposing: true, bubbles: true, cancelable: true
                }));
            }"""
        )
        expect(page.locator("#command-palette")).to_have_count(0)

        # 3. Ctrl+K opens Command Palette; ArrowDown/Up + Enter navigates and toggles theme.
        page.keyboard.press("Control+k")
        palette = page.locator("#command-palette")
        expect(palette).to_be_visible()
        palette_input = page.locator("#command-palette-input")
        expect(palette_input).to_be_focused()

        # Escape closes Command Palette.
        page.keyboard.press("Escape")
        expect(palette).to_have_count(0)

        # Toggle theme via Command Palette and verify both light and dark modes.
        initial_theme = page.evaluate("() => document.documentElement.dataset.theme")
        page.keyboard.press("Control+k")
        palette_input.fill("theme")
        expect(page.locator('[data-command-id="action-toggle-theme"]')).to_be_visible()
        palette_input.press("Enter")
        expect(palette).to_have_count(0)
        toggled_theme = page.evaluate("() => document.documentElement.dataset.theme")
        assert toggled_theme != initial_theme

        # Jump to Settings via Command Palette.
        page.keyboard.press("Control+k")
        palette_input.fill("settings")
        palette_input.press("Enter")
        expect(page.locator("#settings-page")).to_be_visible(timeout=10_000)

        # Jump back to Zeus via Command Palette.
        page.keyboard.press("Control+k")
        palette_input.fill("zeus")
        palette_input.press("Enter")
        expect(page.locator("#zeus-composer-input")).to_be_visible(timeout=10_000)

        # Jump to Runs via Command Palette, and confirm Ctrl+K works on Runs route too.
        page.keyboard.press("Control+k")
        palette_input.fill("runs")
        palette_input.press("Enter")
        expect(page.locator("#runs-index-page")).to_be_visible(timeout=10_000)
        page.keyboard.press("Control+k")
        expect(palette).to_be_visible()
        palette_input.fill("zeus")
        palette_input.press("Enter")
        expect(page.locator("#zeus-composer-input")).to_be_visible(timeout=10_000)

        # 4. '?' inside composer input must NOT open Shortcuts Dialog (types '?' normally).
        composer = page.locator("#zeus-composer-input")
        composer.click()
        composer.type("keep draft?")
        expect(page.locator("#shortcuts-dialog")).to_have_count(0)
        expect(composer).to_have_value("keep draft?")

        # Executing /runs from Command Palette preserves unsent composer draft.
        page.keyboard.press("Control+k")
        palette_input.fill("/runs")
        palette_input.press("Enter")
        expect(page.locator("#runs-index-page")).to_be_visible(timeout=10_000)
        page.keyboard.press("Control+k")
        palette_input.fill("zeus")
        palette_input.press("Enter")
        expect(composer).to_have_value("keep draft?", timeout=10_000)

        # Clear composer via Command Palette.
        page.keyboard.press("Control+k")
        palette_input.fill("clear")
        palette_input.press("Enter")
        expect(composer).to_have_value("")

        # Filtering out an actively renaming project resets rename state so sidebar stays clean.
        page.locator("#zeus-sidebar-toggle").click()
        page.locator('[data-project-row="olympus4swe"]').hover()
        page.locator('[data-project-menu-trigger="olympus4swe"]').click()
        page.locator(
            '[data-project-context-menu="olympus4swe"] [data-project-action="rename"]'
        ).click()
        expect(page.locator('[data-project-rename-input="olympus4swe"]')).to_be_visible()
        filter_input.fill("blacknote")
        expect(page.locator('[data-project-rename-input="olympus4swe"]')).to_have_count(0)
        page.locator("#zeus-project-filter-clear").click()
        expect(page.locator('[data-project-rename-input="olympus4swe"]')).to_have_count(0)

        # 5. '?' outside editable inputs opens Shortcuts Dialog with real shortcuts; Esc closes it.
        page.locator("#zeus-shell header").click()
        page.keyboard.press("?")
        shortcuts = page.locator("#shortcuts-dialog")
        expect(shortcuts).to_be_visible()
        expect(shortcuts.locator('[data-shortcut-id="command-palette"]')).to_be_visible()
        expect(shortcuts.locator('[data-shortcut-id="composer-send"]')).to_be_visible()
        expect(shortcuts.locator('[data-shortcut-id="timeline-jump"]')).to_be_visible()
        page.keyboard.press("Escape")
        expect(shortcuts).to_have_count(0)

        page.close()
    finally:
        _stop_server(ctx)


def test_composer_keeps_dom_node_and_focus_across_detail_loading_and_empty_transition(
    tmp_path: Path, browser
) -> None:
    """Issue #414: detailLoading and empty->timeline flips never remount #zeus-composer-input."""

    def factory(*, olympus_home: Path, record_only: bool = False, **_kwargs: Any) -> ZeusService:
        provider = MockLLMProvider(
            responses=[
                LLMResponse(
                    content="Confirmed composer stayed mounted.",
                    usage=UsageStats(input_tokens=10, output_tokens=6),
                )
            ]
        )
        return ZeusService(
            provider=provider,
            config=ZeusConfig(olympus_home=olympus_home, record_only=record_only),
        )

    ctx = _start_server(tmp_path, zeus_service_factory=factory)
    try:
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        thread = gstore.get_or_create_zeus_thread(title="Zeus")

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1280, "height": 860})
        page.add_init_script(
            f"""(() => {{
              const origFetch = window.fetch.bind(window);
              window.__detailPending = false;
              let released = false;
              const waiters = [];
              window.__releaseDetail = () => {{
                released = true;
                window.__detailPending = false;
                while (waiters.length > 0) {{
                  const fn = waiters.shift();
                  if (fn) fn();
                }}
              }};
              window.fetch = (...args) => {{
                const url = typeof args[0] === 'string' ? args[0] : (args[0]?.url || '');
                if (!released && url.includes('/api/zeus/threads/{thread.thread_id}')) {{
                  window.__detailPending = true;
                  return new Promise((resolve, reject) => {{
                    waiters.push(() => origFetch(...args).then(resolve, reject));
                  }});
                }}
                return origFetch(...args);
              }};
            }})();"""
        )
        page.goto(f"{ctx['url']}/threads/{thread.thread_id}?nosse=1")

        # Wait until detailLoading=true is active (thread detail request is in flight).
        page.wait_for_function("() => window.__detailPending === true", timeout=10_000)
        composer = page.locator("#zeus-composer-input")
        expect(composer).to_be_visible(timeout=10_000)
        expect(page.locator("main[data-zeus-layout='timeline']")).to_be_visible(timeout=10_000)

        # Capture the exact DOM node and focus/type while detailLoading is true.
        page.evaluate(
            """() => {
              const el = document.getElementById('zeus-composer-input');
              window.__composerRef = el;
              el?.focus();
            }"""
        )
        composer.type("Draft typed mid detailLoading")
        expect(composer).to_have_value("Draft typed mid detailLoading")

        # Release the thread detail fetch so detailLoading flips true -> false (empty state).
        page.evaluate("() => window.__releaseDetail && window.__releaseDetail()")
        expect(page.locator("main[data-zeus-layout='empty']")).to_be_visible(timeout=10_000)

        # Same DOM node, focus retained, draft intact, send button enabled.
        after_detail = page.evaluate(
            """() => {
              const el = document.getElementById('zeus-composer-input');
              return {
                sameNode: el !== null && el === window.__composerRef,
                isFocused: document.activeElement === el,
                value: el ? el.value : null,
              };
            }"""
        )
        assert after_detail["sameNode"] is True
        assert after_detail["isFocused"] is True
        assert after_detail["value"] == "Draft typed mid detailLoading"
        expect(page.locator("#zeus-composer-send")).to_be_enabled()

        # Sending transitions empty -> timeline without unmounting #zeus-composer-input.
        page.locator("#zeus-composer-send").click()
        expect(page.locator("main[data-zeus-layout='timeline']")).to_be_visible(timeout=10_000)
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "Confirmed composer stayed mounted.", timeout=10_000
        )
        still_same = page.evaluate(
            "() => document.getElementById('zeus-composer-input') === window.__composerRef"
        )
        assert still_same is True
        page.close()
    finally:
        _stop_server(ctx)


def test_tool_call_disclosure_copy_and_chapter_markdown_export(
    tmp_path: Path, browser
) -> None:
    """Tool calls expand cleanly with JSON details + copy, and chapter exports to .md."""
    ctx = _start_server(tmp_path)
    try:
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        thread = gstore.get_or_create_zeus_thread(title="Sprint Tool Audit & Export")
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="Please inspect the memory notes and verify build status.",
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="Checked memory notes and ran verification checks.",
            tool_trace=[
                {
                    "tool": "recall_memory",
                    "arguments": {"query": "composer focus #414", "limit": 3},
                    "ok": True,
                    "summary": "Found 2 matching lessons for composer stability.",
                    "duration_ms": 38,
                },
                {
                    "tool": "run_check",
                    "arguments": {"command": "pnpm --dir web typecheck"},
                    "ok": False,
                    "summary": "Typecheck reported 1 warning",
                    "error": "Exit code 1",
                },
            ],
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1280, "height": 860})
        page.add_init_script(
            """(() => {
              window.__copiedTexts = [];
              Object.defineProperty(navigator, 'clipboard', {
                configurable: true,
                value: {
                  writeText: async (text) => {
                    window.__copiedTexts.push(String(text));
                  },
                },
              });
            })();"""
        )
        page.goto(f"{ctx['url']}/threads/{thread.thread_id}?nosse=1")

        expect(page.locator(".zeus-assistant-text").first).to_contain_text(
            "Checked memory notes and ran verification checks.", timeout=10_000
        )

        # Open outer tool calls disclosure group.
        page.locator(".zeus-tool-summary").first.click()
        first_item = page.locator(".zeus-tool-call-item").nth(0)
        expect(first_item).to_be_visible()
        expect(first_item).to_have_attribute("data-tool-call-expanded", "false")

        # Expand first tool call item and inspect formatted JSON args + result summary.
        first_item.locator(".zeus-tool-call-toggle").click()
        expect(first_item).to_have_attribute("data-tool-call-expanded", "true")
        args_pre = first_item.locator("[data-tool-call-section='args']")
        result_pre = first_item.locator("[data-tool-call-section='result']")
        expect(args_pre).to_contain_text('"query": "composer focus #414"')
        expect(result_pre).to_contain_text("Found 2 matching lessons for composer stability.")

        # One-click copy writes structured JSON and flips button into copied feedback state.
        copy_btn = first_item.locator("[data-tool-call-copy='0']")
        copy_btn.click()
        expect(copy_btn).to_have_attribute("data-copied", "true", timeout=5_000)
        copied_texts = page.evaluate("() => window.__copiedTexts")
        assert len(copied_texts) == 1
        copied_payload = json.loads(copied_texts[0])
        assert copied_payload["tool"] == "recall_memory"
        assert copied_payload["ok"] is True
        assert copied_payload["arguments"] == {"query": "composer focus #414", "limit": 3}

        # Export current chapter to Markdown file via topbar overflow menu.
        page.locator('[data-testid="zeus-more-menu-trigger"]').click()
        export_btn = page.locator("#zeus-export-markdown-btn")
        expect(export_btn).to_be_visible()
        with page.expect_download(timeout=10_000) as download_info:
            export_btn.click()
        download = download_info.value
        assert download.suggested_filename.endswith(".md")
        assert "Sprint-Tool-Audit" in download.suggested_filename
        exported_path = tmp_path / download.suggested_filename
        download.save_as(str(exported_path))
        exported_md = exported_path.read_text(encoding="utf-8")
        assert "# Sprint Tool Audit & Export" in exported_md
        assert "Please inspect the memory notes and verify build status." in exported_md
        assert "Checked memory notes and ran verification checks." in exported_md
        assert "`recall_memory` [ok]" in exported_md
        assert '"query": "composer focus #414"' in exported_md
        page.close()
    finally:
        _stop_server(ctx)


def _seed_long_zeus_chapter(
    gstore: GlobalStore,
    *,
    thread_id: str,
    title: str,
    marker: str,
    turns: int = 18,
) -> str:
    thread = gstore.get_or_create_zeus_thread(thread_id=thread_id, title=title)
    for idx in range(turns):
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content=(
                f"[{marker} U{idx}] Detailed directive paragraph for scroll verification.\n\n"
                f"Line 2 of user turn {idx} to ensure realistic vertical height in the timeline."
            ),
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content=(
                f"[{marker} A{idx}] Detailed assistant response covering architecture, "
                f"verification evidence, and follow-up milestones for turn {idx}.\n\n"
                f"- Checkpoint {idx}.1: verified scroll container geometry\n"
                f"- Checkpoint {idx}.2: preserved reading position across navigation"
            ),
        )
    return thread.thread_id


def test_zeus_scroll_restores_mid_position_across_settings_and_runs(
    tmp_path: Path, browser
) -> None:
    """Mid-timeline scroll position survives Settings mode switches and Runs unmounts."""
    ctx = _start_server(tmp_path)
    try:
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        _seed_long_zeus_chapter(
            gstore,
            thread_id="zth-scroll-mid",
            title="Long Architecture Review",
            marker="MID",
            turns=18,
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        page.goto(f"{ctx['url']}/?nosse=1")

        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "[MID A17]", timeout=10_000
        )
        page.locator("#zeus-sidebar-toggle").click()
        expect(page.locator("#zeus-nav-settings")).to_be_visible()

        initial = page.evaluate(
            """() => {
              const el = document.getElementById('zeus-timeline');
              return {
                scrollTop: el.scrollTop,
                scrollHeight: el.scrollHeight,
                clientHeight: el.clientHeight,
              };
            }"""
        )
        max_scroll = initial["scrollHeight"] - initial["clientHeight"]
        assert max_scroll > 800
        assert (max_scroll - initial["scrollTop"]) <= 24
        expect(page.locator("#zeus-scroll-to-end")).to_have_count(0)

        # Scroll to the middle of the timeline and confirm scroll-to-end button appears.
        target_top = round(max_scroll * 0.42)
        page.evaluate(
            """(top) => {
              const el = document.getElementById('zeus-timeline');
              el.scrollTop = top;
              el.dispatchEvent(new Event('scroll'));
            }""",
            target_top,
        )
        expect(page.locator("#zeus-scroll-to-end")).to_be_visible(timeout=5_000)

        # 1) Switch to Settings (keeps ZeusShell mounted, unmounts #zeus-timeline) and back.
        page.locator("#zeus-nav-settings").click()
        expect(page.locator("#settings-page")).to_be_visible(timeout=5_000)
        expect(page.locator("#zeus-timeline")).to_have_count(0)

        page.locator("#zeus-nav-agent").click()
        expect(page.locator("#zeus-timeline")).to_be_visible(timeout=5_000)
        expect(page.locator("#zeus-scroll-to-end")).to_be_visible(timeout=5_000)
        after_settings = page.evaluate(
            """() => {
              const el = document.getElementById('zeus-timeline');
              return {
                scrollTop: el.scrollTop,
                scrollHeight: el.scrollHeight,
                clientHeight: el.clientHeight,
              };
            }"""
        )
        assert abs(after_settings["scrollTop"] - target_top) <= 12
        assert (
            after_settings["scrollHeight"]
            - after_settings["scrollTop"]
            - after_settings["clientHeight"]
        ) > 250

        # 2) Switch to Runs (fully unmounts ZeusShell) and return to Zeus.
        page.locator("#zeus-all-runs").click()
        expect(page.locator("#runs-index-page")).to_be_visible(timeout=10_000)
        expect(page.locator("#zeus-shell")).to_have_count(0)

        page.locator("#btn-back-zeus").click()
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "[MID A17]", timeout=10_000
        )
        expect(page.locator("#zeus-scroll-to-end")).to_be_visible(timeout=5_000)
        after_runs = page.evaluate(
            """() => {
              const el = document.getElementById('zeus-timeline');
              return {
                scrollTop: el.scrollTop,
                scrollHeight: el.scrollHeight,
                clientHeight: el.clientHeight,
              };
            }"""
        )
        assert abs(after_runs["scrollTop"] - target_top) <= 12
        assert (
            after_runs["scrollHeight"]
            - after_runs["scrollTop"]
            - after_runs["clientHeight"]
        ) > 250
        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_scroll_snaps_instantaneously_to_bottom_without_smooth_animation(
    tmp_path: Path, browser
) -> None:
    """Returning to Zeus while anchored at bottom snaps on frame 1 with zero smooth animation."""
    ctx = _start_server(tmp_path)
    try:
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        _seed_long_zeus_chapter(
            gstore,
            thread_id="zth-scroll-bottom",
            title="Bottom Anchored Session",
            marker="BOT",
            turns=18,
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        page.add_init_script(
            """(() => {
              window.__smoothScrollCalls = [];
              const origScrollIntoView = Element.prototype.scrollIntoView;
              Element.prototype.scrollIntoView = function(arg) {
                if (arg && typeof arg === 'object' && arg.behavior === 'smooth') {
                  window.__smoothScrollCalls.push({ kind: 'scrollIntoView', id: this.id || '' });
                }
                return origScrollIntoView.apply(this, arguments);
              };
              const origScrollTo = Element.prototype.scrollTo;
              Element.prototype.scrollTo = function(arg) {
                if (arg && typeof arg === 'object' && arg.behavior === 'smooth') {
                  window.__smoothScrollCalls.push({ kind: 'scrollTo', id: this.id || '' });
                }
                return origScrollTo.apply(this, arguments);
              };
            })();"""
        )
        page.goto(f"{ctx['url']}/?nosse=1")
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "[BOT A17]", timeout=10_000
        )

        # Initial load snaps to bottom without smooth scrolling.
        initial = page.evaluate(
            """() => {
              const el = document.getElementById('zeus-timeline');
              return {
                distanceFromBottom: el.scrollHeight - el.scrollTop - el.clientHeight,
                smoothCalls: window.__smoothScrollCalls.slice(),
              };
            }"""
        )
        assert initial["distanceFromBottom"] <= 20
        assert initial["smoothCalls"] == []

        page.locator("#zeus-sidebar-toggle").click()
        page.locator("#zeus-nav-settings").click()
        expect(page.locator("#settings-page")).to_be_visible(timeout=5_000)

        # Reset spy and capture the very first animation frame when #zeus-timeline reappears.
        page.evaluate(
            """() => {
              window.__smoothScrollCalls = [];
              window.__firstFrameMetrics = null;
              const obs = new MutationObserver(() => {
                const el = document.getElementById('zeus-timeline');
                if (!el) return;
                obs.disconnect();
                window.requestAnimationFrame(() => {
                  window.__firstFrameMetrics = {
                    scrollTop: el.scrollTop,
                    scrollHeight: el.scrollHeight,
                    clientHeight: el.clientHeight,
                    distanceFromBottom: el.scrollHeight - el.scrollTop - el.clientHeight,
                  };
                });
              });
              obs.observe(document.body, { childList: true, subtree: true });
            }"""
        )

        page.locator("#zeus-nav-agent").click()
        expect(page.locator("#zeus-timeline")).to_be_visible(timeout=5_000)
        page.wait_for_function("() => window.__firstFrameMetrics !== null", timeout=5_000)

        result = page.evaluate(
            """() => ({
              firstFrame: window.__firstFrameMetrics,
              smoothCalls: window.__smoothScrollCalls.slice(),
            })"""
        )
        assert result["firstFrame"]["scrollHeight"] - result["firstFrame"]["clientHeight"] > 800
        assert result["firstFrame"]["distanceFromBottom"] <= 20
        assert result["smoothCalls"] == []
        expect(page.locator("#zeus-scroll-to-end")).to_have_count(0)

        # Explicit click on the floating "scroll to end" button still uses smooth scrolling.
        page.evaluate(
            """() => {
              const el = document.getElementById('zeus-timeline');
              el.scrollTop = 300;
              el.dispatchEvent(new Event('scroll'));
            }"""
        )
        expect(page.locator("#zeus-scroll-to-end")).to_be_visible(timeout=5_000)
        page.evaluate("() => { window.__smoothScrollCalls = []; }")
        page.locator("#zeus-scroll-to-end").click()
        smooth_after_click = page.evaluate("() => window.__smoothScrollCalls.slice()")
        assert len(smooth_after_click) == 1
        assert smooth_after_click[0]["kind"] == "scrollTo"
        assert smooth_after_click[0]["id"] == "zeus-timeline"

        # Carbon P1-1: button stays hidden while smooth scrolling and persists nearBottom=true
        # even if navigating to Settings immediately before the animation completes.
        expect(page.locator("#zeus-scroll-to-end")).to_have_count(0, timeout=5_000)
        page.locator("#zeus-nav-settings").click()
        expect(page.locator("#settings-page")).to_be_visible(timeout=5_000)
        page.locator("#zeus-nav-agent").click()
        expect(page.locator("#zeus-timeline")).to_be_visible(timeout=5_000)
        after_smooth_return = page.evaluate(
            """() => {
              const el = document.getElementById('zeus-timeline');
              return el.scrollHeight - el.scrollTop - el.clientHeight;
            }"""
        )
        assert after_smooth_return <= 20
        expect(page.locator("#zeus-scroll-to-end")).to_have_count(0)
        page.close()
    finally:
        _stop_server(ctx)


def test_zeus_scroll_memory_isolates_chapters_independently(
    tmp_path: Path, browser
) -> None:
    """Switching between different Zeus chapters restores each chapter's own scroll position."""
    ctx = _start_server(tmp_path)
    try:
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        ch_alpha = _seed_long_zeus_chapter(
            gstore,
            thread_id="zth-scroll-alpha",
            title="Alpha Chapter",
            marker="ALPHA",
            turns=18,
        )
        ch_beta = _seed_long_zeus_chapter(
            gstore,
            thread_id="zth-scroll-beta",
            title="Beta Chapter",
            marker="BETA",
            turns=20,
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        page.goto(f"{ctx['url']}/threads/{ch_alpha}?nosse=1")

        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "[ALPHA A17]", timeout=10_000
        )
        page.locator("#zeus-sidebar-toggle").click()
        page.locator("#zeus-chapters-toggle").click()
        expect(
            page.locator(f'#zeus-chapter-list [data-thread-id="{ch_beta}"]')
        ).to_be_visible(timeout=5_000)

        # Scroll Alpha to ~28% and record position.
        alpha_metrics = page.evaluate(
            """() => {
              const el = document.getElementById('zeus-timeline');
              return { scrollHeight: el.scrollHeight, clientHeight: el.clientHeight };
            }"""
        )
        alpha_target = round(
            (alpha_metrics["scrollHeight"] - alpha_metrics["clientHeight"]) * 0.28
        )
        page.evaluate(
            """(top) => {
              const el = document.getElementById('zeus-timeline');
              el.scrollTop = top;
              el.dispatchEvent(new Event('scroll'));
            }""",
            alpha_target,
        )
        expect(page.locator("#zeus-scroll-to-end")).to_be_visible(timeout=5_000)

        # Switch to Beta for the first time: must snap to bottom (not bleed Alpha's position).
        page.locator(f'#zeus-chapter-list [data-thread-id="{ch_beta}"]').click()
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "[BETA A19]", timeout=10_000
        )
        beta_initial = page.evaluate(
            """() => {
              const el = document.getElementById('zeus-timeline');
              return {
                scrollTop: el.scrollTop,
                scrollHeight: el.scrollHeight,
                clientHeight: el.clientHeight,
                distanceFromBottom: el.scrollHeight - el.scrollTop - el.clientHeight,
              };
            }"""
        )
        assert beta_initial["distanceFromBottom"] <= 20
        expect(page.locator("#zeus-scroll-to-end")).to_have_count(0)

        # Scroll Beta to ~66% (distinct from Alpha's target by > 400px).
        beta_target = round(
            (beta_initial["scrollHeight"] - beta_initial["clientHeight"]) * 0.66
        )
        assert abs(beta_target - alpha_target) > 400
        page.evaluate(
            """(top) => {
              const el = document.getElementById('zeus-timeline');
              el.scrollTop = top;
              el.dispatchEvent(new Event('scroll'));
            }""",
            beta_target,
        )
        expect(page.locator("#zeus-scroll-to-end")).to_be_visible(timeout=5_000)

        # Switch back to Alpha -> restores alpha_target.
        page.locator(f'#zeus-chapter-list [data-thread-id="{ch_alpha}"]').click()
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "[ALPHA A17]", timeout=10_000
        )
        expect(page.locator("#zeus-scroll-to-end")).to_be_visible(timeout=5_000)
        alpha_restored = page.evaluate(
            "() => document.getElementById('zeus-timeline').scrollTop"
        )
        assert abs(alpha_restored - alpha_target) <= 12

        # Switch back to Beta -> restores beta_target.
        page.locator(f'#zeus-chapter-list [data-thread-id="{ch_beta}"]').click()
        expect(page.locator(".zeus-assistant-text").last).to_contain_text(
            "[BETA A19]", timeout=10_000
        )
        expect(page.locator("#zeus-scroll-to-end")).to_be_visible(timeout=5_000)
        beta_restored = page.evaluate(
            "() => document.getElementById('zeus-timeline').scrollTop"
        )
        assert abs(beta_restored - beta_target) <= 12
        page.close()
    finally:
        _stop_server(ctx)


def test_browser_escalation_four_option_2x2_grid_and_legacy_blocked_fallback(
    tmp_path: Path, browser
) -> None:
    """4-option cards use a 2x2 grid (light/dark) and legacy blocked tickets get 3 options."""

    def _factory(*, olympus_home: Path, **_kw: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            escalation_resume_bridge=lambda _proj, _pkt, _ruling: ZeusEscalationResumeResult(
                outcome="applied",
                status="running",
                summary="Resumed after selecting fallback blocked option.",
            ),
        )

    ctx = _start_server(tmp_path, zeus_service_factory=_factory)
    try:
        olympus_home: Path = ctx["olympus_home"]
        repo: Path = ctx["repo"]
        gstore = GlobalStore(olympus_home / "global.db")
        project = gstore.create_project(
            ProjectRecord(
                slug="grid-demo",
                name="Grid Demo",
                root_path=str(repo),
                state_dir=str(repo / ".olympus"),
                context_path=str(olympus_home / "context" / "projects" / "grid-demo.md"),
            )
        )
        thread = gstore.get_or_create_zeus_thread(title="Escalation Grid & Fallback")
        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Verify 2x2 grid and legacy fallback",
                status="awaiting_human",
            )
        )

        esc_four = gstore.create_escalation(
            EscalationPacket(
                escalation_id="esc-four-grid-01",
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                pause_kind="clarify",
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="部署缓存层有四种候选方案，请选择目标策略。",
                options=[
                    SymmetricOption(
                        option_id="opt_redis",
                        label="独立 Redis 集群",
                        summary="高吞吐低延迟，支持多实例共享缓存。",
                        failure_cost="增加外部运维与连接池配置复杂度。",
                    ),
                    SymmetricOption(
                        option_id="opt_sqlite",
                        label="本地 SQLite WAL 缓存",
                        summary="零外部依赖，单机部署即开即用。",
                        failure_cost="多节点水平扩展时无法共享热缓存。",
                    ),
                    SymmetricOption(
                        option_id="opt_lru",
                        label="进程内 LRU 缓存",
                        summary="实现最轻，延迟最低且无磁盘 IO。",
                        failure_cost="重启后缓存清空，受单进程内存上限约束。",
                    ),
                    SymmetricOption(
                        option_id="opt_defer",
                        label="暂不引入缓存层",
                        summary="维持当前直连查询路径，先观测真实负载。",
                        failure_cost="高峰期查询延迟可能持续偏高。",
                        is_do_nothing_baseline=True,
                    ),
                ],
            )
        )

        esc_three = gstore.create_escalation(
            EscalationPacket(
                escalation_id="esc-three-grid-01",
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                pause_kind="clarify",
                category="decision",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="三选项卡片应保持三列横排。",
                options=[
                    SymmetricOption(
                        option_id="tri_a",
                        label="方案 A",
                        summary="标准路径。",
                        failure_cost="中等改动量。",
                    ),
                    SymmetricOption(
                        option_id="tri_b",
                        label="方案 B",
                        summary="保守路径。",
                        failure_cost="覆盖面较小。",
                    ),
                    SymmetricOption(
                        option_id="tri_c",
                        label="暂缓",
                        summary="保持现状。",
                        failure_cost="等待下一步指示。",
                        is_do_nothing_baseline=True,
                    ),
                ],
            )
        )

        esc_legacy = gstore.create_escalation(
            EscalationPacket(
                escalation_id="esc-f377b52dee2e",
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                pause_kind="blocked",
                category="blocked",
                risk_tier="medium",
                scope="user_inbox",
                status="awaiting_user",
                question_summary=(
                    "Task execution blocked: slice-2-note-detail failed with code 1:\n"
                    "AssertionError [ERR_ASSERTION]: 200 !== 404\n"
                    "    at TestContext.<anonymous> (/repo/test/detail.test.mjs:42:10)"
                ),
                raw_error="",
                options=[],
            )
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{ctx['url']}/threads/{thread.thread_id}?nosse=1")

        dock = page.locator("#zeus-escalation-dock")
        expect(dock).to_be_visible(timeout=10_000)

        def _focus(esc_id: str):
            anchor = page.locator(f".esc-timeline-anchor[data-escalation-id='{esc_id}']")
            expect(anchor).to_be_visible(timeout=10_000)
            open_btn = anchor.locator(".esc-anchor-open")
            if open_btn.count() > 0:
                open_btn.click()
            card = dock.locator(f".esc-card[data-escalation-id='{esc_id}']")
            expect(card).to_be_visible(timeout=10_000)
            return card

        def _assert_2x2(card) -> None:
            grid = card.locator(".esc-options-grid")
            col_count = grid.evaluate(
                "el => getComputedStyle(el).gridTemplateColumns.trim().split(/\\s+/).length"
            )
            assert col_count == 2, f"Expected 2 columns for 4-option grid, got {col_count}"
            boxes = [card.locator(".esc-option-card").nth(i).bounding_box() for i in range(4)]
            assert all(b is not None for b in boxes)
            b0, b1, b2, b3 = boxes[0], boxes[1], boxes[2], boxes[3]
            assert b0 and b1 and b2 and b3
            assert abs(b0["y"] - b1["y"]) <= 2.0 and b0["x"] < b1["x"]
            assert abs(b2["y"] - b3["y"]) <= 2.0 and b2["x"] < b3["x"]
            assert b2["y"] > b0["y"] + 20.0

        # 1. Verify 4-option 2x2 grid in both light and dark themes.
        card_four = _focus(esc_four.escalation_id)
        expect(card_four.locator(".esc-option-card")).to_have_count(4)
        page.evaluate("() => { document.documentElement.dataset.theme = 'light'; }")
        _assert_2x2(card_four)

        page.evaluate("() => { document.documentElement.dataset.theme = 'dark'; }")
        _assert_2x2(card_four)

        # 2. Verify 3-option card still renders 3 columns on desktop.
        card_three = _focus(esc_three.escalation_id)
        expect(card_three.locator(".esc-option-card")).to_have_count(3)
        three_cols = card_three.locator(".esc-options-grid").evaluate(
            "el => getComputedStyle(el).gridTemplateColumns.trim().split(/\\s+/).length"
        )
        assert three_cols == 3, f"Expected 3 columns for 3-option grid, got {three_cols}"

        # 3. Legacy empty-option blocked card renders 3 clickable options and submits cleanly.
        card_legacy = _focus(esc_legacy.escalation_id)
        expect(card_legacy.locator(".esc-option-card")).to_have_count(3)
        first_opt = card_legacy.locator("[data-option-id='investigate_and_fix']")
        expect(first_opt).to_be_visible()
        first_opt.click()
        expect(first_opt).to_have_attribute("data-selected", "true")
        submit_btn = card_legacy.get_by_role(
            "button", name=re.compile(r"(Confirm Ruling|确认裁决).*investigate_and_fix")
        )
        expect(submit_btn).to_be_enabled()
        submit_btn.click()

        # Legacy card resolves to applied and DB options_json remains intact on disk.
        expect(
            dock.locator(f".esc-card[data-escalation-id='{esc_legacy.escalation_id}']")
        ).to_have_count(0, timeout=10_000)
        resolved_pkt = gstore.get_escalation(esc_legacy.escalation_id)
        assert resolved_pkt.status == "applied"
        assert resolved_pkt.ruling_payload.get("selected_option_id") == "investigate_and_fix"
        assert resolved_pkt.options == []

        page.close()
    finally:
        _stop_server(ctx)


def test_escalation_discuss_in_chat_button_and_in_place_reframe(
    tmp_path: Path,
    browser,
) -> None:
    """Discuss button collapses dock, focuses composer, keeps draft, and shows reframed options."""
    from olympus.core.global_contracts import EscalationRuling

    ctx = _start_server(tmp_path)
    try:
        gstore = GlobalStore(ctx["olympus_home"] / "global.db")
        repo = tmp_path / "discuss-repo"
        repo.mkdir(parents=True, exist_ok=True)
        project = gstore.create_project(
            ProjectRecord(
                slug="demo-app",
                name="Demo App",
                root_path=str(repo),
                state_dir=str(repo / ".olympus"),
                context_path=str(ctx["olympus_home"] / "context" / "projects" / "demo-app.md"),
            )
        )
        thread = gstore.get_or_create_zeus_thread(title="Discuss Escalation")
        delegation = gstore.create_delegation(
            DelegationRecord(
                zeus_thread_id=thread.thread_id,
                project_id=project.project_id,
                kind="project_hermes",
                objective="Choose deployment rollout",
            )
        )
        esc = gstore.create_escalation(
            EscalationPacket(
                escalation_id="esc-discuss-01",
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                scope="user_inbox",
                status="awaiting_user",
                ruling_request_id="rreq-browser-v1",
                question_summary="请选择初始部署策略",
                recommended_option_id="opt_all",
                options=[
                    SymmetricOption(
                        option_id="opt_all",
                        label="全量直发",
                        summary="立即全量切换。",
                        failure_cost="回滚影响面较大。",
                    ),
                    SymmetricOption(
                        option_id="opt_defer",
                        label="暂缓部署",
                        summary="维持旧版本不动。",
                        failure_cost="新功能延迟交付。",
                        is_do_nothing_baseline=True,
                    ),
                ],
            )
        )

        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{ctx['url']}/threads/{thread.thread_id}?nosse=1")

        dock = page.locator("#zeus-escalation-dock")
        expect(dock).to_be_visible(timeout=10_000)
        expect(dock).to_have_attribute("data-dock-state", "expanded")

        card = dock.locator(f".esc-card[data-escalation-id='{esc.escalation_id}']")
        discuss_btn = card.locator(".esc-discuss-btn")
        expect(discuss_btn).to_be_visible()

        # 1. Empty composer: collapses dock, focuses input, prefills project + esc-id, caret at end
        discuss_btn.click()
        expect(dock).to_have_attribute("data-dock-state", "collapsed")
        composer = page.locator("#zeus-composer-input")
        expect(composer).to_be_focused()
        prefilled = composer.input_value()
        assert "demo-app" in prefilled
        assert esc.escalation_id in prefilled
        caret = composer.evaluate("el => [el.selectionStart, el.selectionEnd, el.value.length]")
        assert caret == [len(prefilled), len(prefilled), len(prefilled)]

        # 2. Existing user draft is preserved (appended on a new line, never overwritten)
        composer.fill("我倾向于先在测试租户试跑")
        expand_re = re.compile(r"(展开裁决|Expand|展开处理|Review)")
        discuss_sel = f".esc-card[data-escalation-id='{esc.escalation_id}'] .esc-discuss-btn"
        dock.get_by_role("button", name=expand_re).click()
        expect(dock).to_have_attribute("data-dock-state", "expanded")
        dock.locator(discuss_sel).click()
        expect(dock).to_have_attribute("data-dock-state", "collapsed")
        expect(composer).to_be_focused()
        merged = composer.input_value()
        assert merged.startswith("我倾向于先在测试租户试跑\n")
        assert esc.escalation_id in merged

        # 3. Clicking again when esc-id is already present keeps draft untouched (no duplicate)
        dock.get_by_role("button", name=expand_re).click()
        expect(dock).to_have_attribute("data-dock-state", "expanded")
        dock.locator(discuss_sel).click()
        assert composer.input_value() == merged

        # 4. After Zeus reframes the escalation in place, UI shows refreshed headline & options
        zeus = ZeusService(
            config=ZeusConfig(olympus_home=ctx["olympus_home"]),
            provider=MockLLMProvider(),
        )
        reframe_res = zeus.apply_zeus_escalation_ruling(
            EscalationRuling(
                escalation_id=esc.escalation_id,
                action="escalate_user",
                ruling_request_id="rreq-browser-v2",
                ruling_message="讨论后重出方案：是否采用测试租户灰度？",
                recommended_option_id="opt_tenant_canary",
                symmetric_options=[
                    SymmetricOption(
                        option_id="opt_tenant_canary",
                        label="测试租户灰度",
                        summary="先向测试租户开放 24 小时。",
                        failure_cost="全量时间延后 1 天。",
                    ),
                    SymmetricOption(
                        option_id="opt_shadow_replay",
                        label="影子流量回放",
                        summary="旁路对比核心接口响应。",
                        failure_cost="需要额外配置旁路规则。",
                        is_do_nothing_baseline=True,
                    ),
                ],
            )
        )
        assert reframe_res["ok"] is True

        page.reload()
        expect(dock).to_be_visible(timeout=10_000)
        refreshed_card = dock.locator(f".esc-card[data-escalation-id='{esc.escalation_id}']")
        expect(refreshed_card).to_contain_text("讨论后重出方案：是否采用测试租户灰度？")
        expect(refreshed_card.locator("[data-option-id='opt_tenant_canary']")).to_be_visible()
        expect(refreshed_card.locator("[data-option-id='opt_shadow_replay']")).to_be_visible()

        # 5. Hash-locked host_exec_approval card does NOT render the discuss button
        from olympus.core.global_contracts import HOST_EXEC_APPROVAL_PAUSE_KIND

        host_esc = gstore.create_escalation(
            EscalationPacket(
                escalation_id="esc-host-locked-01",
                zeus_thread_id=thread.thread_id,
                delegation_id=delegation.delegation_id,
                project_id=project.project_id,
                pause_kind=HOST_EXEC_APPROVAL_PAUSE_KIND,
                gate="host_exec",
                artifact_hash="sha256:locked-host",
                scope="user_inbox",
                status="awaiting_user",
                question_summary="Confirm high-risk host action: rm -rf dist/",
                options=[
                    SymmetricOption(
                        option_id="approve",
                        label="Approve",
                        summary="Run once",
                        failure_cost="Mutates host",
                    ),
                    SymmetricOption(
                        option_id="reject",
                        label="Reject",
                        summary="Skip action",
                        failure_cost="Action cancelled",
                        is_do_nothing_baseline=True,
                    ),
                ],
            )
        )
        page.reload()
        host_anchor = page.locator(
            f".esc-timeline-anchor[data-escalation-id='{host_esc.escalation_id}']"
        )
        expect(host_anchor).to_be_visible(timeout=10_000)
        open_btn = host_anchor.locator(".esc-anchor-open")
        if open_btn.count() > 0:
            open_btn.click()
        host_card = dock.locator(f".esc-card[data-escalation-id='{host_esc.escalation_id}']")
        expect(host_card).to_be_visible(timeout=10_000)
        expect(host_card.locator(".esc-discuss-btn")).to_have_count(0)

        page.close()
    finally:
        _stop_server(ctx)


def test_seamless_l0_topbar_and_right_rail_close_recall_flow(
    tmp_path: Path, browser
) -> None:
    """Issue #664: Seamless borderless L0 topbar matches canvas across light/dark themes
    and closing or dismissing ProjectContextRail remains recallable via topbar PanelRight."""
    from olympus.session.provisioning import ProjectProvisioner

    ctx = _start_server(tmp_path)
    try:
        home = ctx["olympus_home"]
        repos = tmp_path / "seamless-repos"
        proj_a_dir = repos / "olympus4swe"
        proj_b_dir = repos / "shipreid"
        proj_a_dir.mkdir(parents=True)
        proj_b_dir.mkdir(parents=True)

        prov = ProjectProvisioner(olympus_home=home, allowed_roots=(repos,))
        proj_a = prov.register_project(
            root_path=proj_a_dir, name="Olympus4SWE", slug="olympus4swe"
        ).project
        proj_b = prov.register_project(
            root_path=proj_b_dir, name="ShipReID", slug="shipreid"
        ).project

        gstore = GlobalStore(home / "global.db")
        thread = gstore.get_or_create_zeus_thread(title="Seamless topbar verification")
        for idx in range(6):
            gstore.append_zeus_message(
                thread_id=thread.thread_id,
                role="user",
                content=f"ShipReID checkpoint #{idx + 1}: inspect multi-scale augmentation loss",
                generation=0,
                project_id=proj_b.project_id,
                project_slug=proj_b.slug,
            )
            gstore.append_zeus_message(
                thread_id=thread.thread_id,
                role="assistant",
                content=f"ShipReID checkpoint #{idx + 1} verified at mAP 74.{idx + 2}%.",
                generation=0,
                project_id=proj_b.project_id,
                project_slug=proj_b.slug,
            )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="Check Olympus4SWE L0 topbar spacing",
            generation=0,
            project_id=proj_a.project_id,
            project_slug=proj_a.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="Olympus4SWE L0 topbar is aligned.",
            generation=0,
            project_id=proj_a.project_id,
            project_slug=proj_a.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="Resume ShipReID final verification run",
            generation=0,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )
        gstore.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content="ShipReID verification run queued.",
            generation=0,
            project_id=proj_b.project_id,
            project_slug=proj_b.slug,
        )

        url = ctx["url"]
        expect = playwright.expect
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        console_errors: list[str] = []
        page_errors: list[str] = []
        bad_responses: list[str] = []
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "response",
            lambda res: bad_responses.append(f"{res.status} {res.url}")
            if res.status >= 400
            else None,
        )

        page.goto(f"{url}/")

        topbar = page.locator("#zeus-topbar")
        expect(topbar).to_be_visible(timeout=10_000)
        expect(topbar).to_have_attribute("data-seamless", "true")

        def _assert_seamless_topbar_contract() -> None:
            metrics = page.evaluate(
                """() => {
                    const header = document.querySelector('#zeus-topbar');
                    const fade = document.querySelector('[data-testid="zeus-topbar-fade"]');
                    const hs = header ? getComputedStyle(header) : null;
                    const fs = fade ? getComputedStyle(fade) : null;
                    const bs = getComputedStyle(document.body);
                    return {
                        borderBottomWidth: hs?.borderBottomWidth ?? null,
                        headerBg: hs?.backgroundColor ?? null,
                        bodyBg: bs.backgroundColor,
                        fadePointerEvents: fs?.pointerEvents ?? null,
                        fadeBgImage: fs?.backgroundImage ?? null,
                    };
                }"""
            )
            assert metrics["borderBottomWidth"] == "0px", metrics
            assert metrics["headerBg"] == metrics["bodyBg"], metrics
            assert metrics["fadePointerEvents"] == "none", metrics
            assert "linear-gradient" in (metrics["fadeBgImage"] or ""), metrics

        _assert_seamless_topbar_contract()

        # Verify dark theme preserves seamless contract as well.
        page.locator('[data-testid="zeus-more-menu-trigger"]').click()
        page.locator("#theme-toggle").click()
        page.keyboard.press("Escape")
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        _assert_seamless_topbar_contract()

        # Switch back to light theme for click-flow checks.
        page.locator('[data-testid="zeus-more-menu-trigger"]').click()
        page.locator("#theme-toggle").click()
        page.keyboard.press("Escape")
        expect(page.locator("html")).to_have_attribute("data-theme", "light")

        # 1. Auto-pulled right rail starts collapsed; topbar PanelRight toggle is visible & synced.
        topbar_toggle = page.locator("#zeus-project-rail-topbar-toggle")
        capsule = page.locator('[data-testid="project-rail-floating-capsule"]')
        rail = page.locator("#zeus-project-context-rail")
        expect(topbar_toggle).to_be_visible(timeout=10_000)
        expect(capsule).to_be_visible(timeout=10_000)
        expect(rail).to_have_count(0)
        expect(topbar_toggle).to_have_attribute("aria-expanded", "false")
        expect(topbar_toggle).to_have_attribute("aria-pressed", "false")

        # 2. Expand via topbar toggle -> panel opens and ARIA states flip to true.
        topbar_toggle.click()
        expect(rail).to_be_visible(timeout=10_000)
        expect(rail).to_have_attribute("data-project-slug", "shipreid")
        expect(topbar_toggle).to_have_attribute("aria-expanded", "true")
        expect(topbar_toggle).to_have_attribute("aria-pressed", "true")

        # 3. Click 'x' inside expanded panel -> symmetric collapse (capsule stays + recallable).
        page.locator("#zeus-project-rail-close").click()
        expect(rail).to_have_count(0)
        expect(capsule).to_be_visible()
        expect(topbar_toggle).to_have_attribute("aria-expanded", "false")
        expect(topbar_toggle).to_have_attribute("aria-pressed", "false")

        # 4. Recall via topbar toggle -> re-expands same project cleanly.
        topbar_toggle.click()
        expect(rail).to_be_visible(timeout=10_000)
        expect(rail).to_have_attribute("data-project-slug", "shipreid")
        expect(topbar_toggle).to_have_attribute("aria-expanded", "true")

        # 5. Collapse then dismiss floating capsule -> both hidden, yet topbar toggle still recalls.
        page.locator("#zeus-project-rail-close").click()
        expect(rail).to_have_count(0)
        page.locator('[data-testid="project-rail-capsule-dismiss"]').click()
        expect(capsule).to_have_count(0)
        expect(rail).to_have_count(0)

        topbar_toggle.click()
        expect(rail).to_be_visible(timeout=10_000)
        expect(rail).to_have_attribute("data-project-slug", "shipreid")
        expect(topbar_toggle).to_have_attribute("aria-expanded", "true")
        expect(topbar_toggle).to_have_attribute("aria-pressed", "true")

        # 6. Keyboard Enter toggles symmetrically.
        topbar_toggle.focus()
        page.keyboard.press("Enter")
        expect(rail).to_have_count(0)
        expect(topbar_toggle).to_have_attribute("aria-expanded", "false")
        page.keyboard.press("Enter")
        expect(rail).to_be_visible(timeout=10_000)
        expect(topbar_toggle).to_have_attribute("aria-expanded", "true")

        assert console_errors == [], f"console errors: {console_errors}"
        assert page_errors == [], f"page errors: {page_errors}"
        assert bad_responses == [], f"HTTP>=400 responses: {bad_responses}"
        page.close()
    finally:
        _stop_server(ctx)


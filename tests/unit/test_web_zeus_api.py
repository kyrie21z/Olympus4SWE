"""Unit and HTTP/SSE tests for Zeus, Escalations, and Nyx Context Web APIs (Issue #377)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from olympus.core.contracts import DelegationRecord, ProjectRecord, RunStatus
from olympus.core.global_contracts import (
    EscalationPacket,
    SymmetricOption,
    build_effective_ruling_message,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.memory.contracts import DreamReport, MemoryVerificationReport
from olympus.memory.dream import persist_dream_report
from olympus.memory.vault import NyxVault
from olympus.providers.types import LLMResponse, MockLLMProvider, UsageStats
from olympus.session.provisioning import ProjectProvisioner
from olympus.session.zeus import ZeusConfig, ZeusEscalationResumeResult, ZeusService
from olympus.web.server import AriadneApp, create_fastapi_app


def _make_client(
    tmp_path: Path,
    *,
    olympus_home: Path | None = None,
    zeus_service_factory: Callable[..., Any] | None = None,
) -> tuple[AriadneApp, TestClient]:
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    store = RunStore(ws / ".olympus" / "state.db")
    app = AriadneApp(
        store=store,
        workspace_root=ws,
        olympus_home=olympus_home,
        zeus_service_factory=zeus_service_factory,
    )
    client = TestClient(create_fastapi_app(app))
    return app, client


def _wait_turn_terminal(
    client: TestClient,
    turn_id: str,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/zeus/turns/{turn_id}")
        assert resp.status_code == 200
        turn = resp.json()["turn"]
        if turn["status"] in ("completed", "failed"):
            return turn
        time.sleep(0.02)
    raise AssertionError(f"Turn {turn_id} did not finish within {timeout}s")


def test_olympus_home_isolation_and_empty_home_read_safety(tmp_path: Path) -> None:
    app, client = _make_client(tmp_path)
    expected_home = (tmp_path / "workspace" / ".olympus" / "home").resolve()
    assert app.olympus_home == expected_home
    assert not expected_home.exists()

    assert client.get("/api/zeus/threads").json() == {"ok": True, "threads": []}
    assert client.get("/api/zeus/projects").json() == {"ok": True, "projects": []}

    engine = client.get("/api/zeus/engine")
    assert engine.status_code == 200
    engine_body = engine.json()
    assert engine_body["ok"] is True
    assert engine_body["olympus_home"] == str(expected_home)
    assert {d["name"] for d in engine_body["drivers"]} >= {
        "pi",
        "opencode",
        "codebuddy",
        "codex",
        "zcode",
        "antigravity",
    }
    assert engine_body["budget"] == {
        "total_runs": 0,
        "active_runs": 0,
        "total_cost_usd": 0.0,
        "total_tokens": 0,
        "total_cache_read_tokens": 0,
    }

    escs = client.get("/api/escalations")
    assert escs.status_code == 200
    assert escs.json() == {"ok": True, "escalations": [], "pending_user_count": 0}

    ctx_status = client.get("/api/context/status")
    assert ctx_status.status_code == 200
    ctx_body = ctx_status.json()
    assert ctx_body["ok"] is True
    assert ctx_body["profile_exists"] is False
    assert ctx_body["handoff_exists"] is False
    assert ctx_body["project_count"] == 0
    assert ctx_body["active_lesson_count"] == 0
    assert ctx_body["retired_lesson_count"] == 0
    assert ctx_body["override_count"] == 0
    assert ctx_body["unprocessed_override_count"] == 0
    assert ctx_body["verify"]["ok"] is True
    assert ctx_body["recent_dreams"] == []

    profile = client.get("/api/context/docs/profile")
    assert profile.status_code == 200
    profile_body = profile.json()
    assert profile_body["doc"]["exists"] is False
    assert profile_body["content"] == ""

    handoff = client.get("/api/context/docs/handoff")
    assert handoff.status_code == 200
    assert handoff.json()["doc"]["exists"] is False
    assert handoff.json()["content"] == ""

    docs = client.get("/api/context/docs")
    assert docs.status_code == 200
    assert [d["kind"] for d in docs.json()["docs"]] == ["profile", "handoff"]

    overrides = client.get("/api/context/overrides")
    assert overrides.status_code == 200
    assert overrides.json() == {"ok": True, "overrides": []}

    search = client.post("/api/context/search", json={"query": "anything"})
    assert search.status_code == 200
    assert search.json() == {"ok": True, "query": "anything", "hits": [], "total": 0}

    stream = client.get("/api/zeus/stream?once=1")
    assert stream.status_code == 200
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert "event: zeus\n" in stream.text
    data_line = next(line for line in stream.text.splitlines() if line.startswith("data: "))
    snap = json.loads(data_line.removeprefix("data: "))
    assert snap["ok"] is True
    assert snap["threads"] == []
    assert snap["projects"] == []
    assert snap["active_turns"] == []
    assert snap["pending_escalation_count"] == 0
    assert snap["running_delegation_count"] == 0

    # Read endpoints must not materialize global.db or context files on an empty home.
    assert not expected_home.exists()


def test_zeus_threads_and_async_turn_lifecycle(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"

    def _factory(*, olympus_home: Path, record_only: bool = False, **_kw: Any) -> ZeusService:
        provider = MockLLMProvider(
            responses=[
                LLMResponse(
                    content="Acknowledged by Zeus.",
                    usage=UsageStats(input_tokens=12, output_tokens=8),
                )
            ]
        )
        return ZeusService(
            provider=provider,
            config=ZeusConfig(olympus_home=olympus_home, record_only=record_only),
        )

    _app, client = _make_client(tmp_path, olympus_home=home, zeus_service_factory=_factory)

    # Create two distinct threads (one with explicit title, one with default body).
    r1 = client.post("/api/zeus/threads", json={"title": "Release Plan"})
    assert r1.status_code == 200
    t1 = r1.json()["thread"]
    assert t1["title"] == "Release Plan"
    assert t1["status"] == "idle"
    assert t1["message_count"] == 0

    r2 = client.post("/api/zeus/threads")
    assert r2.status_code == 200
    t2 = r2.json()["thread"]
    assert t2["thread_id"] != t1["thread_id"]
    assert t2["title"] == "Zeus"

    listed = client.get("/api/zeus/threads").json()["threads"]
    assert {t["thread_id"] for t in listed} == {t1["thread_id"], t2["thread_id"]}

    # Validation and 404 checks.
    assert client.get("/api/zeus/threads/zeus-missing").status_code == 404
    assert client.get("/api/zeus/turns/zturn-missing").status_code == 404
    assert (
        client.post(
            "/api/zeus/threads/zeus-missing/messages",
            json={"message": "hello"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/zeus/threads/{t1['thread_id']}/messages",
            json={"message": "   "},
        ).status_code
        == 400
    )

    # Send message -> immediate running turn -> completes cleanly with persisted messages.
    accepted = client.post(
        f"/api/zeus/threads/{t1['thread_id']}/messages",
        json={"message": "Summarize current release readiness."},
    )
    assert accepted.status_code == 200
    turn = accepted.json()["turn"]
    assert turn["thread_id"] == t1["thread_id"]
    assert turn["status"] == "running"

    done = _wait_turn_terminal(client, turn["turn_id"])
    assert done["status"] == "completed"
    assert done["error"] is None
    assert done["assistant_message_id"] is not None

    detail = client.get(f"/api/zeus/threads/{t1['thread_id']}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["thread"]["message_count"] == 2
    assert body["active_turn"] is None
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["messages"][0]["content"] == "Summarize current release readiness."
    assert body["messages"][1]["content"] == "Acknowledged by Zeus."


def test_zeus_turn_failure_surfaces_error_and_concurrent_send_conflicts(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    gate = threading.Event()
    started = threading.Event()

    class _BlockingThenFailingService:
        def send_message(self, message: str, *, thread_id: str | None = None) -> Any:
            del message, thread_id
            started.set()
            gate.wait(timeout=3.0)
            raise RuntimeError("Missing API key for provider 'openai'")

    _app, client = _make_client(
        tmp_path,
        olympus_home=home,
        zeus_service_factory=lambda **_kw: _BlockingThenFailingService(),
    )
    tid = client.post("/api/zeus/threads", json={"title": "Err Test"}).json()["thread"][
        "thread_id"
    ]

    first = client.post(f"/api/zeus/threads/{tid}/messages", json={"message": "ping"})
    assert first.status_code == 200
    turn_id = first.json()["turn"]["turn_id"]
    assert started.wait(timeout=2.0)

    # While turn is active, thread summary shows running + active_turn_id and SSE lists active_turn.
    detail = client.get(f"/api/zeus/threads/{tid}").json()
    assert detail["thread"]["status"] == "running"
    assert detail["thread"]["active_turn_id"] == turn_id
    assert detail["active_turn"]["turn_id"] == turn_id

    # A second concurrent message on the same thread is rejected with 409 Conflict.
    second = client.post(f"/api/zeus/threads/{tid}/messages", json={"message": "second"})
    assert second.status_code == 409

    gate.set()
    failed = _wait_turn_terminal(client, turn_id)
    assert failed["status"] == "failed"
    assert "Missing API key" in (failed["error"] or "")

    # Thread recovers to idle after failure.
    after = client.get(f"/api/zeus/threads/{tid}").json()
    assert after["thread"]["status"] == "idle"
    assert after["active_turn"] is None


def test_escalations_ack_resolve_idempotency_conflict_and_override(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    proj_root = tmp_path / "demo-repo"
    proj_root.mkdir()
    proj_state = proj_root / ".olympus"
    proj_state.mkdir()

    # Seed GlobalStore directly with project, thread, delegation, and two escalations.
    gstore = GlobalStore(home / "global.db")
    vault = NyxVault(home)
    vault.write_project("demo-repo", "# Demo Repo\nPrimary billing service for tests.\n")

    project = gstore.create_project(
        ProjectRecord(
            slug="demo-repo",
            name="Demo Repo",
            root_path=str(proj_root),
            state_dir=str(proj_state),
            context_path=str(vault.project_path("demo-repo")),
        )
    )
    thread = gstore.get_or_create_zeus_thread(title="Escalation Thread")
    delegation = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Migrate billing schema",
            status="awaiting_human",
            dispatched_run_ids=["run-billing-01"],
            summary="Waiting on user ruling",
        )
    )
    esc1 = gstore.create_escalation(
        EscalationPacket(
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            run_id="run-billing-01",
            scope="user_inbox",
            status="awaiting_user",
            category="decision",
            risk_tier="high",
            question_summary="Should billing migration run online or offline?",
            options=[
                SymmetricOption(
                    option_id="opt_online",
                    label="Online dual-write",
                    summary="Zero downtime migration",
                    failure_cost="Extra dual-write complexity",
                ),
                SymmetricOption(
                    option_id="opt_noop",
                    label="Defer migration",
                    summary="Keep current schema",
                    failure_cost="Blocks v2 billing launch",
                    is_do_nothing_baseline=True,
                ),
            ],
            profile_rule_suggestion="Prefer zero-downtime migrations for billing tables.",
        )
    )
    esc2 = gstore.create_escalation(
        EscalationPacket(
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            scope="zeus_internal",
            status="zeus_resolved",
            category="clarification",
            risk_tier="low",
            question_summary="Which formatter config to use?",
            ruling_payload={"ruling_message": "Use ruff default settings."},
        )
    )

    # Factory injects deterministic downstream resume bridge (no live LLM needed).
    def _factory(*, olympus_home: Path, **_kw: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            escalation_resume_bridge=lambda _proj, _pkt, _ruling: ZeusEscalationResumeResult(
                outcome="applied",
                status="running",
                summary="Downstream run resumed with user ruling.",
                dispatched_run_ids=["run-billing-01"],
            ),
        )

    app, client = _make_client(tmp_path, olympus_home=home, zeus_service_factory=_factory)

    # Seed one run in RunStore to verify engine budget aggregation.
    run_id = app.store.create_run(title="Budget Test Run", workflow_name="full_sdlc_tdd")
    app.store.reserve_llm_call(run_id, actor="test", purpose="unit")
    app.store.settle_llm_call(
        run_id,
        actor="test",
        input_tokens=100,
        output_tokens=50,
        cache_read_tokens=40,
    )
    budget = client.get("/api/zeus/engine").json()["budget"]
    assert budget["total_runs"] == 1
    assert budget["active_runs"] == 1
    assert budget["total_tokens"] == 190
    assert budget["total_cache_read_tokens"] == 40

    # Projects endpoint reflects project description, active delegation, pending escalation, run_id.
    projects = client.get("/api/zeus/projects").json()["projects"]
    assert len(projects) == 1
    assert projects[0]["slug"] == "demo-repo"
    assert projects[0]["description"] == "Primary billing service for tests."
    assert projects[0]["active_delegation_count"] == 1
    assert projects[0]["pending_escalation_count"] == 1
    assert projects[0]["latest_run_id"] == "run-billing-01"

    # List escalations with filters.
    all_escs = client.get("/api/escalations").json()
    assert len(all_escs["escalations"]) == 2
    assert all_escs["pending_user_count"] == 1
    inbox_only = client.get(
        f"/api/escalations?scope=user_inbox&project_id={project.project_id}&thread_id={thread.thread_id}"
    ).json()
    assert [e["escalation_id"] for e in inbox_only["escalations"]] == [esc1.escalation_id]
    assert inbox_only["escalations"][0]["project_slug"] == "demo-repo"

    # Ack escalation.
    assert client.post("/api/escalations/esc-missing/ack").status_code == 404
    acked = client.post(f"/api/escalations/{esc1.escalation_id}/ack")
    assert acked.status_code == 200
    assert acked.json()["escalation"]["ack_at"] is not None

    # Invalid empty resolve payload -> 400.
    bad_resolve = client.post(
        f"/api/escalations/{esc1.escalation_id}/resolve",
        json={"ruling_request_id": "req-bad-1", "ruling_message": "   "},
    )
    assert bad_resolve.status_code == 400

    # Resolve with profile rule persistence.
    resolved = client.post(
        f"/api/escalations/{esc1.escalation_id}/resolve",
        json={
            "ruling_request_id": "req-billing-001",
            "selected_option_id": "opt_online",
            "ruling_message": "Use online dual-write.",
            "save_profile_rule": True,
        },
    )
    assert resolved.status_code == 200
    res_body = resolved.json()
    assert res_body["ok"] is True
    assert res_body["idempotent_replay"] is False
    assert res_body["profile_updated"] is True
    assert res_body["downstream_applied"] is True
    assert res_body["escalation"]["status"] == "applied"
    assert "zero-downtime" in vault.read_profile()

    # Idempotent replay with same ruling_request_id.
    replay = client.post(
        f"/api/escalations/{esc1.escalation_id}/resolve",
        json={
            "ruling_request_id": "req-billing-001",
            "selected_option_id": "opt_online",
            "ruling_message": "Use online dual-write.",
        },
    )
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["profile_updated"] is False

    # Conflicting ruling_request_id on another escalation -> 409 Conflict.
    conflict_req = client.post(
        f"/api/escalations/{esc2.escalation_id}/resolve",
        json={
            "ruling_request_id": "req-billing-001",
            "ruling_message": "Reuse request id on another ticket",
        },
    )
    assert conflict_req.status_code == 409

    # Re-resolving already-applied escalation with a brand new ruling_request_id -> 409 Conflict.
    terminal_conflict = client.post(
        f"/api/escalations/{esc1.escalation_id}/resolve",
        json={
            "ruling_request_id": "req-billing-002",
            "ruling_message": "Change mind after applied",
        },
    )
    assert terminal_conflict.status_code == 409

    # Override Zeus internal ruling and verify it appears in /api/context/overrides.
    assert (
        client.post(
            "/api/escalations/esc-missing/override",
            json={"ruling_message": "nope"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/escalations/{esc2.escalation_id}/override",
            json={"ruling_message": "  ", "override_reason": ""},
        ).status_code
        == 400
    )
    ovr = client.post(
        f"/api/escalations/{esc2.escalation_id}/override",
        json={
            "ruling_message": "Always enforce line-length 100.",
            "override_reason": "Project style guide requires 100 chars.",
        },
    )
    assert ovr.status_code == 200
    ovr_body = ovr.json()
    assert ovr_body["ok"] is True
    assert ovr_body["override_id"].startswith("ovr-")

    ovr_list = client.get("/api/context/overrides").json()["overrides"]
    assert len(ovr_list) == 1
    assert ovr_list[0]["override_id"] == ovr_body["override_id"]
    assert ovr_list[0]["escalation_id"] == esc2.escalation_id
    assert ovr_list[0]["project_slug"] == "demo-repo"
    assert ovr_list[0]["processed"] is True
    assert "Always enforce line-length 100." in vault.read_project("demo-repo")


def test_control_plane_works_without_factory_or_api_key(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Control-plane endpoints must not require a live LLM API key."""
    for env_key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(env_key, raising=False)

    home = tmp_path / "offline-home"
    gstore = GlobalStore(home / "global.db")
    thread = gstore.get_or_create_zeus_thread(title="Offline Thread")
    delegation = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=None,
            kind="general_scratch",
            objective="Offline check",
            status="awaiting_human",
        )
    )
    esc = gstore.create_escalation(
        EscalationPacket(
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=None,
            scope="user_inbox",
            status="awaiting_user",
            question_summary="Confirm offline control plane",
        )
    )

    _app, client = _make_client(tmp_path, olympus_home=home)
    assert client.post(f"/api/escalations/{esc.escalation_id}/ack").status_code == 200

    # Resolving an unbound escalation fences cleanly without needing any LLM key.
    res = client.post(
        f"/api/escalations/{esc.escalation_id}/resolve",
        json={"ruling_request_id": "req-offline-1", "ruling_message": "Proceed"},
    )
    assert res.status_code == 200
    assert res.json()["escalation"]["status"] == "fenced"
    assert res.json()["downstream_applied"] is False

    # Override also succeeds offline.
    ovr = client.post(
        f"/api/escalations/{esc.escalation_id}/override",
        json={"ruling_message": "Use strict check", "override_reason": "Offline override"},
    )
    assert ovr.status_code == 200
    assert ovr.json()["override_id"].startswith("ovr-")


def test_nyx_context_docs_profile_search_status_and_spa_fallbacks(tmp_path: Path) -> None:
    home = tmp_path / "nyx-home"
    vault = NyxVault(home)
    vault.write_handoff("# Handoff\nCurrent focus: Phase 1 Zeus API.\n")
    vault.write_project("alpha-app", "# Alpha App\nFastAPI backend with strict OpenAPI.\n")
    lesson, _lesson_path = vault.upsert_lesson(
        title="Always isolate olympus_home in web tests",
        trigger="When instantiating AriadneApp in tests",
        rule="Default olympus_home under workspace_root/.olympus/home.",
        project_slug="alpha-app",
        tags=["testing", "isolation"],
        date_str="2026-12-15",
    )
    persist_dream_report(
        vault,
        DreamReport(
            dream_id="dream-20261215a",
            status="applied",
            mode="deterministic",
            summary="Consolidated 1 lesson.",
            upserted_lesson_ids=[lesson.lesson_id],
            verification=MemoryVerificationReport(passed=True),
        ),
    )

    _app, client = _make_client(tmp_path, olympus_home=home)

    # PUT profile replace & append, plus secret leak rejection.
    put1 = client.put(
        "/api/context/docs/profile",
        json={"content": "# Profile\n- Prefer concise diffs.", "mode": "replace"},
    )
    assert put1.status_code == 200
    assert put1.json()["doc"]["exists"] is True
    assert "concise diffs" in put1.json()["content"]

    put2 = client.put(
        "/api/context/docs/profile",
        json={"content": "- Never skip mypy.", "mode": "append"},
    )
    assert put2.status_code == 200
    assert "Never skip mypy." in put2.json()["content"]

    leak = client.put(
        "/api/context/docs/profile",
        json={"content": "api_key = sk-1234567890abcdefghijklmnop", "mode": "replace"},
    )
    assert leak.status_code == 400

    # List & read docs across all kinds.
    docs = client.get("/api/context/docs").json()["docs"]
    kinds_slugs = {(d["kind"], d["slug"]) for d in docs}
    assert ("profile", "profile") in kinds_slugs
    assert ("handoff", "handoff") in kinds_slugs
    assert ("project", "alpha-app") in kinds_slugs
    assert ("lesson", lesson.lesson_id) in kinds_slugs

    proj_doc = client.get("/api/context/docs/project/alpha-app")
    assert proj_doc.status_code == 200
    assert "strict OpenAPI" in proj_doc.json()["content"]

    lesson_doc = client.get(f"/api/context/docs/lesson/{lesson.lesson_id}")
    assert lesson_doc.status_code == 200
    assert lesson_doc.json()["doc"]["tags"] == ["testing", "isolation"]
    assert "olympus_home" in lesson_doc.json()["content"]

    # Unknown kind or missing slug -> 404.
    assert client.get("/api/context/docs/unknown").status_code == 404
    assert client.get("/api/context/docs/project/missing-proj").status_code == 404
    assert client.get("/api/context/docs/lesson/missing-lesson").status_code == 404
    assert client.get("/api/context/docs/unknown/foo").status_code == 404

    # Context status reflects vault counts + dream report.
    status = client.get("/api/context/status").json()
    assert status["profile_exists"] is True
    assert status["handoff_exists"] is True
    assert status["project_count"] == 1
    assert status["active_lesson_count"] == 1
    assert status["verify"]["ok"] is True
    assert len(status["recent_dreams"]) == 1
    assert status["recent_dreams"][0]["dream_id"] == "dream-20261215a"
    assert status["recent_dreams"][0]["lessons_created"] == 1

    # Hybrid search finds lesson and project docs.
    search = client.post(
        "/api/context/search",
        json={"query": "olympus_home", "sources": ["memory"], "modes": ["fts5", "grep"]},
    )
    assert search.status_code == 200
    search_body = search.json()
    assert search_body["total"] >= 1
    assert any(h["doc_id"] == f"lesson:{lesson.lesson_id}" for h in search_body["hits"])

    # SPA history fallback routes serve HTML index.
    for spa_path in ("/threads/zeus-123", "/runs", "/runs/run-abc", "/projects/alpha-app"):
        resp = client.get(spa_path)
        assert resp.status_code == 200, f"Expected 200 for SPA route {spa_path}"
        assert resp.headers["content-type"].startswith("text/html")


def test_escalation_resolve_enforces_user_inbox_gate_mutex_and_wal_change_token(
    tmp_path: Path,
) -> None:
    """Regression: P1 #1 (resolve mutex + awaiting_user/user_inbox gate) & P1 #4 (WAL token)."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    home = tmp_path / "home"
    vault = NyxVault(home)
    gstore = GlobalStore(home / "global.db")
    project_root = tmp_path / "repo-mutex"
    project_root.mkdir()
    proj_state = project_root / ".olympus"
    proj_state.mkdir()
    project = gstore.create_project(
        ProjectRecord(
            slug="mutex-repo",
            name="Mutex Repo",
            root_path=str(project_root),
            state_dir=str(proj_state),
            context_path=str(vault.project_path("mutex-repo")),
        )
    )
    thread = gstore.get_or_create_zeus_thread(title="Mutex thread")
    delegation = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            objective="Test mutex",
            status="awaiting_human",
        )
    )
    esc_user = gstore.create_escalation(
        EscalationPacket(
            zeus_thread_id=thread.thread_id,
            delegation_id=delegation.delegation_id,
            project_id=project.project_id,
            category="decision",
            risk_tier="medium",
            scope="user_inbox",
            status="awaiting_user",
            question_summary="Pick one option.",
            options=[
                SymmetricOption(
                    option_id="A",
                    label="Option A",
                    summary="Take A",
                    failure_cost="Low",
                    is_do_nothing_baseline=False,
                ),
                SymmetricOption(
                    option_id="B",
                    label="Baseline",
                    summary="Keep as-is",
                    failure_cost="Delay",
                    is_do_nothing_baseline=True,
                ),
            ],
        )
    )
    esc_internal = gstore.create_escalation(
        EscalationPacket(
            zeus_thread_id=thread.thread_id,
            delegation_id=delegation.delegation_id,
            project_id=project.project_id,
            category="decision",
            risk_tier="low",
            scope="zeus_internal",
            status="zeus_resolved",
            question_summary="Internal resolved item.",
            resolution_source="zeus_auto",
            ruling_payload={"ruling_message": "Auto-resolved."},
        )
    )

    bridge_calls = 0
    bridge_entered = threading.Event()
    bridge_release = threading.Event()

    def _slow_resume_bridge(_proj: Any, _pkt: Any, _ruling: Any) -> ZeusEscalationResumeResult:
        nonlocal bridge_calls
        bridge_calls += 1
        bridge_entered.set()
        bridge_release.wait(timeout=5.0)
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="running",
            summary="Applied once.",
        )

    def _factory(**kwargs: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=home),
            escalation_resume_bridge=_slow_resume_bridge,
        )

    app, client = _make_client(tmp_path, olympus_home=home, zeus_service_factory=_factory)

    # 1. Non-awaiting_user / zeus_internal escalation MUST be rejected with 409.
    internal_resp = client.post(
        f"/api/escalations/{esc_internal.escalation_id}/resolve",
        json={"ruling_request_id": "req-internal-1", "ruling_message": "Tamper"},
    )
    assert internal_resp.status_code == 409
    assert gstore.find_escalation(esc_internal.escalation_id).status == "zeus_resolved"  # type: ignore[union-attr]

    # 2. Concurrent resolves with distinct ruling_request_id serialize via per-id mutex;
    #    exactly one succeeds (200) and the second sees 409 without double-invoking bridge.
    def _post_resolve(req_id: str) -> int:
        return client.post(
            f"/api/escalations/{esc_user.escalation_id}/resolve",
            json={
                "ruling_request_id": req_id,
                "selected_option_id": "A",
                "ruling_message": f"Pick A ({req_id})",
            },
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_post_resolve, "req-race-1")
        assert bridge_entered.wait(timeout=5.0)
        f2 = pool.submit(_post_resolve, "req-race-2")
        # Give f2 a moment to block on the escalation mutex before releasing f1.
        time.sleep(0.08)
        bridge_release.set()
        statuses = sorted([f1.result(timeout=5.0), f2.result(timeout=5.0)])

    assert statuses == [200, 409]
    assert bridge_calls == 1

    # 3. WAL change_token detects SQLite writes even while a read-only connection pins WAL.
    ro_store = GlobalStore(home / "global.db", read_only=True)
    with ro_store._connect() as ro_conn:  # noqa: SLF001
        ro_conn.execute("SELECT COUNT(*) FROM zeus_threads").fetchone()
        token_before = app.zeus_bridge.change_token()
        gstore.get_or_create_zeus_thread(thread_id="zt-wal-pinned", title="WAL-pinned write")
        token_after = app.zeus_bridge.change_token()
    assert token_after != token_before


def test_thread_auto_titling_rename_handoff_and_nyx_sticky_note_writes(tmp_path: Path) -> None:
    """Issue #381: auto-titling, manual rename, chapter handoff, Nyx note writes & SPA fallbacks."""
    home = tmp_path / "olympus-home"

    def _mock_factory(**kwargs: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(
                responses=[
                    LLMResponse(
                        content="Acknowledged continuous directive.",
                        usage=UsageStats(input_tokens=12, output_tokens=8),
                    )
                ]
            ),
            config=ZeusConfig(olympus_home=home),
        )

    _app, client = _make_client(tmp_path, olympus_home=home, zeus_service_factory=_mock_factory)

    # 1. Create a default-titled thread ("Zeus") and send a directive with @project prefix.
    created = client.post("/api/zeus/threads", json={}).json()["thread"]
    assert created["title"] == "Zeus"
    tid = created["thread_id"]

    sent = client.post(
        f"/api/zeus/threads/{tid}/messages",
        json={
            "message": (
                "@olympus4swe Switch default theme to Olympus Gold. Keep tokens single-source."
            )
        },
    )
    assert sent.status_code == 200
    turn_id = sent.json()["turn"]["turn_id"]
    for _ in range(50):
        status = client.get(f"/api/zeus/turns/{turn_id}").json()["turn"]["status"]
        if status != "running":
            break
        time.sleep(0.05)

    detail = client.get(f"/api/zeus/threads/{tid}").json()
    assert detail["thread"]["title"] == "Switch default theme to Olympus Gold"

    # 2. Manual rename via PATCH /api/zeus/threads/{id}.
    renamed = client.patch(
        f"/api/zeus/threads/{tid}",
        json={"title": "Olympus Gold & Continuous UX"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["thread"]["title"] == "Olympus Gold & Continuous UX"

    # Empty title fails 400; missing thread fails 404.
    assert client.patch(f"/api/zeus/threads/{tid}", json={"title": "   "}).status_code == 400
    assert (
        client.patch("/api/zeus/threads/zeus-nonexistent", json={"title": "Test"}).status_code
        == 404
    )

    # 3. Chapter handoff redacts secrets in auto-summary, writes handoff.md, and promotes head.
    gstore = GlobalStore(home / "global.db")
    gstore.append_zeus_message(
        thread_id=tid,
        role="user",
        content="Debug token sk-testsecretvalue1234567890abcdef in log output",
    )
    # Explicit summary containing a secret is still rejected by assert_no_secrets.
    leak_resp = client.post(
        f"/api/zeus/threads/{tid}/handoff",
        json={"summary": "Leaked sk-testsecretvalue1234567890abcdef"},
    )
    assert leak_resp.status_code == 400

    handed = client.post(f"/api/zeus/threads/{tid}/handoff", json={})
    assert handed.status_code == 200
    next_tid = handed.json()["thread"]["thread_id"]
    assert next_tid != tid
    assert handed.json()["thread"]["pinned"] is True

    threads = client.get("/api/zeus/threads").json()["threads"]
    assert threads[0]["thread_id"] == next_tid
    assert threads[0]["pinned"] is True
    assert threads[1]["thread_id"] == tid
    assert threads[1]["pinned"] is False
    handoff_doc = client.get("/api/context/docs/handoff").json()
    assert handoff_doc["doc"]["exists"] is True
    assert "Olympus Gold & Continuous UX" in handoff_doc["content"]
    assert "sk-testsecretvalue1234567890abcdef" not in handoff_doc["content"]

    # 4. Nyx sticky-note writes: upsert lesson + update project doc + list previews.
    lesson_resp = client.post(
        "/api/context/docs/lessons",
        json={
            "title": "Keep OlympusMark SVG native",
            "trigger": "When refactoring L1 sidebar",
            "rule": "Use OlympusMark component instead of generic icon placeholders.",
            "body": "Preserves brand continuity with favicon.svg.",
            "tags": ["brand", "ui"],
        },
    )
    assert lesson_resp.status_code == 200
    lesson_id = lesson_resp.json()["doc"]["slug"]
    assert lesson_resp.json()["doc"]["trigger"] == "When refactoring L1 sidebar"
    assert "brand" in lesson_resp.json()["doc"]["tags"]

    # Update the same lesson in-place.
    updated_lesson = client.post(
        "/api/context/docs/lessons",
        json={
            "lesson_id": lesson_id,
            "title": "Keep OlympusMark SVG native",
            "body": "Updated sticky note details.",
            "tags": ["brand", "ui", "gold"],
        },
    )
    assert updated_lesson.status_code == 200
    assert updated_lesson.json()["doc"]["slug"] == lesson_id
    assert "Updated sticky note details." in updated_lesson.json()["content"]

    # Project doc write via PUT /api/context/docs/project/{slug}.
    proj_resp = client.put(
        "/api/context/docs/project/olympus4swe",
        json={"content": "# Olympus4SWE\n- Default Gold accent.\n", "mode": "replace"},
    )
    assert proj_resp.status_code == 200
    assert "Default Gold accent." in proj_resp.json()["content"]

    # List docs returns previews for all cards.
    docs = client.get("/api/context/docs").json()["docs"]
    by_key = {(d["kind"], d["slug"]): d for d in docs}
    assert "Default Gold accent." in by_key[("project", "olympus4swe")]["preview"]
    assert by_key[("lesson", lesson_id)]["preview"] != ""

    # 5. SPA fallbacks for /context and /settings return 200 HTML.
    for path in ("/context", "/settings"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert "text/html" in resp.headers.get("content-type", "")


def test_zeus_project_qa_aliases_runtime_config_and_distill_api(tmp_path: Path) -> None:
    """Issue #383: project Q&A endpoint, spoken aliases, runtime config, manual & idle distill."""
    from datetime import timedelta

    from olympus.core.contracts import utc_now
    from olympus.session.provisioning import ProjectProvisioner

    home = tmp_path / "olympus-home"
    app, client = _make_client(tmp_path, olympus_home=home)
    proj_a_dir = tmp_path / "repos" / "olympus4swe"
    proj_b_dir = tmp_path / "repos" / "shipreid"
    proj_a_dir.mkdir(parents=True)
    proj_b_dir.mkdir(parents=True)

    prov = ProjectProvisioner(olympus_home=home, allowed_roots=(tmp_path / "repos",))
    proj_a = prov.register_project(
        root_path=proj_a_dir, name="Olympus4SWE", slug="olympus4swe"
    ).project
    proj_b = prov.register_project(
        root_path=proj_b_dir, name="ShipReID", slug="shipreid"
    ).project

    # 1. Update spoken aliases via PATCH /api/zeus/projects/{slug}/aliases.
    alias_resp = client.patch(
        "/api/zeus/projects/shipreid/aliases",
        json={"aliases": ["船只识别", "船舶实验", "船只识别"]},
    )
    assert alias_resp.status_code == 200
    assert alias_resp.json()["project"]["aliases"] == ["船只识别", "船舶实验"]

    # 2. Seed interleaved B1 -> A1 -> B2 messages and verify project-scoped Q&A query.
    tid = client.post("/api/zeus/threads", json={"title": "Interleaved"}).json()["thread"][
        "thread_id"
    ]
    gstore = GlobalStore(home / "global.db")
    gstore.append_zeus_message(
        thread_id=tid,
        role="user",
        content="固定随机种子测 baseline",
        project_id=proj_b.project_id,
        project_slug=proj_b.slug,
    )
    gstore.append_zeus_message(
        thread_id=tid,
        role="assistant",
        content="ShipReID baseline mAP = 74.2%.",
        project_id=proj_b.project_id,
        project_slug=proj_b.slug,
    )
    gstore.append_zeus_message(
        thread_id=tid,
        role="user",
        content="侧边栏改成三态",
        project_id=proj_a.project_id,
        project_slug=proj_a.slug,
    )
    gstore.append_zeus_message(
        thread_id=tid,
        role="assistant",
        content="已完成 Olympus4SWE 三态侧边栏。",
        project_id=proj_a.project_id,
        project_slug=proj_a.slug,
    )
    gstore.append_zeus_message(
        thread_id=tid,
        role="user",
        content="在 baseline 上加多尺度增强",
        project_id=proj_b.project_id,
        project_slug=proj_b.slug,
    )
    gstore.append_zeus_message(
        thread_id=tid,
        role="assistant",
        content="已接续 74.2% 基线启动多尺度实验。",
        project_id=proj_b.project_id,
        project_slug=proj_b.slug,
    )

    qa_resp = client.get("/api/zeus/projects/shipreid/messages")
    assert qa_resp.status_code == 200
    qa_body = qa_resp.json()
    assert qa_body["total_count"] == 4
    assert [m["content"] for m in qa_body["messages"]] == [
        "固定随机种子测 baseline",
        "ShipReID baseline mAP = 74.2%.",
        "在 baseline 上加多尺度增强",
        "已接续 74.2% 基线启动多尺度实验。",
    ]

    # 3. Runtime config GET / PATCH round-trip.
    rt0 = client.get("/api/zeus/runtime-config")
    assert rt0.status_code == 200
    assert rt0.json()["config"]["idle_distill_minutes"] == 20
    assert rt0.json()["config"]["auto_pull_project_drawer"] is True

    rt1 = client.patch(
        "/api/zeus/runtime-config",
        json={
            "idle_distill_minutes": 15,
            "router_provider": "mock",
            "router_model": "mock-fast",
            "auto_pull_project_drawer": False,
        },
    )
    assert rt1.status_code == 200
    cfg = rt1.json()["config"]
    assert cfg["idle_distill_minutes"] == 15
    assert cfg["router_provider"] == "mock"
    assert cfg["router_model"] == "mock-fast"
    assert cfg["auto_pull_project_drawer"] is False

    rt2 = client.patch("/api/zeus/runtime-config", json={"clear_router": True})
    assert rt2.status_code == 200
    assert rt2.json()["config"]["router_provider"] is None

    # Carbon P1-6 regression: explicit null clears router_model & concurrent PATCH never errors.
    rt_set = client.patch(
        "/api/zeus/runtime-config",
        json={"router_provider": "mock", "router_model": "mock-fast"},
    )
    assert rt_set.json()["config"]["router_model"] == "mock-fast"
    rt_null = client.patch("/api/zeus/runtime-config", json={"router_model": None})
    assert rt_null.status_code == 200
    assert rt_null.json()["config"]["router_model"] is None
    assert rt_null.json()["config"]["router_provider"] == "mock"

    from concurrent.futures import ThreadPoolExecutor

    def _patch_idle(mins: int) -> int:
        return client.patch(
            "/api/zeus/runtime-config", json={"idle_distill_minutes": mins}
        ).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(_patch_idle, [15, 20, 30, 15, 20, 30]))
    assert all(code == 200 for code in statuses)
    client.patch(
        "/api/zeus/runtime-config",
        json={"clear_router": True, "idle_distill_minutes": 15},
    )

    # Carbon P1-2 regression: heterogeneous router_provider never inherits main base_url.
    seen_provider_calls: list[tuple[str | None, str | None, str | None]] = []
    orig_resolve = app.zeus_bridge._resolve_live_provider

    def _spy_resolve(
        *,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
    ) -> Any:
        seen_provider_calls.append((provider, model, base_url))
        return MockLLMProvider(model_name=model or "spy-model")

    app.zeus_bridge._resolve_live_provider = _spy_resolve  # type: ignore[method-assign]
    try:
        app.zeus_bridge._build_zeus_service(
            provider="openai",
            model="gpt-4o",
            base_url="http://127.0.0.1:11434/v1",
            router_provider_name="anthropic",
            router_model="claude-haiku",
        )
    finally:
        app.zeus_bridge._resolve_live_provider = orig_resolve  # type: ignore[method-assign]
    assert seen_provider_calls[0] == ("openai", "gpt-4o", "http://127.0.0.1:11434/v1")
    assert seen_provider_calls[1] == ("anthropic", "claude-haiku", None)

    # 4. Manual distill API + thread detail digests projection.
    distill_resp = client.post(f"/api/zeus/threads/{tid}/distill")
    assert distill_resp.status_code == 200
    dig = distill_resp.json()["digest"]
    assert dig is not None
    assert dig["generation"] == 0
    assert dig["message_count"] == 6
    assert "shipreid" in dig["project_highlights"]
    assert distill_resp.json()["thread"]["generation"] == 1

    detail = client.get(f"/api/zeus/threads/{tid}").json()
    assert len(detail["digests"]) == 1
    assert detail["digests"][0]["digest_id"] == dig["digest_id"]

    # 5. Idle sweeper distills gen#1 after threshold elapses.
    gstore.append_zeus_message(
        thread_id=tid,
        role="user",
        content="确认第二轮实验指标",
        project_id=proj_b.project_id,
        project_slug=proj_b.slug,
    )
    swept_early = app.zeus_bridge.sweep_idle_threads(
        now=utc_now() + timedelta(minutes=5), use_llm=False
    )
    assert swept_early == []
    swept_idle = app.zeus_bridge.sweep_idle_threads(
        now=utc_now() + timedelta(minutes=25), use_llm=False
    )
    assert len(swept_idle) == 1
    assert swept_idle[0].generation == 1
    assert swept_idle[0].trigger == "idle_auto"
    assert len(client.get(f"/api/zeus/digests?thread_id={tid}").json()["digests"]) == 2


def _wait_turn_any_terminal(
    client: TestClient,
    turn_id: str,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/zeus/turns/{turn_id}")
        assert resp.status_code == 200
        turn = resp.json()["turn"]
        if turn["status"] in ("completed", "failed", "cancelled"):
            return turn
        time.sleep(0.02)
    raise AssertionError(f"Turn {turn_id} did not finish within {timeout}s")


def _wait_thread_idle(
    client: TestClient,
    thread_id: str,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/zeus/threads/{thread_id}").json()
        if detail["active_turn"] is None and not detail["queued_messages"]:
            return detail
        time.sleep(0.02)
    raise AssertionError(f"Thread {thread_id} did not settle to idle within {timeout}s")


def test_zeus_native_steer_persists_user_message_and_increments_steer_count(
    tmp_path: Path,
) -> None:
    from olympus.harness.driver import DriverTurnRequest, TurnOutcome

    home = tmp_path / "olympus-home"
    handle_ready = threading.Event()
    release_turn = threading.Event()
    steered_payloads: list[tuple[str, str]] = []

    class _SteerableHandle:
        @property
        def supports_steer(self) -> bool:
            return True

        def steer(self, guidance: str, *, source: str) -> bool:
            steered_payloads.append((guidance, source))
            return True

        def cancel(self, *, reason: str) -> None:
            del reason
            release_turn.set()

    class _SteerableDriver:
        name = "pi"

        def run_turn(
            self,
            request: DriverTurnRequest,
            *,
            on_event: Any = None,
            on_handle: Any = None,
        ) -> TurnOutcome:
            del on_event
            if on_handle is not None:
                on_handle(_SteerableHandle())
            handle_ready.set()
            release_turn.wait(timeout=5.0)
            combined = ", ".join(g for g, _ in steered_payloads)
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content=f"Handled '{request.user_prompt}' with steer [{combined}]",
                steps_taken=2,
                native_session_persisted=True,
            )

    def _factory(**kwargs: Any) -> ZeusService:
        svc = ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=kwargs["olympus_home"]),
        )
        svc._resolve_host_driver = lambda: (_SteerableDriver(), {})  # type: ignore[method-assign]
        return svc

    app, client = _make_client(tmp_path, olympus_home=home, zeus_service_factory=_factory)
    tid = client.post("/api/zeus/threads", json={"title": "Native Steer"}).json()["thread"][
        "thread_id"
    ]

    first = client.post(f"/api/zeus/threads/{tid}/messages", json={"message": "Initial task"})
    assert first.status_code == 200
    turn_id = first.json()["turn"]["turn_id"]
    assert handle_ready.wait(timeout=3.0)

    # Active turn exposes supports_steer=True on detail + SSE snapshot.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        detail = client.get(f"/api/zeus/threads/{tid}").json()
        if detail["active_turn"] and detail["active_turn"]["supports_steer"]:
            break
        time.sleep(0.02)
    assert detail["active_turn"]["supports_steer"] is True
    snap = app.zeus_bridge.build_stream_snapshot()
    assert any(t.turn_id == turn_id and t.supports_steer for t in snap.active_turns)

    # Native steer injects live, persists user message, and bumps steer_count.
    steered = client.post(
        f"/api/zeus/threads/{tid}/steer",
        json={"message": "Focus on harness layer", "mode": "steer"},
    )
    assert steered.status_code == 200
    steered_body = steered.json()
    assert steered_body["action"] == "steered"
    assert steered_body["message_id"] is not None
    assert steered_body["turn"]["steer_count"] == 1
    assert steered_payloads == [("Focus on harness layer", "user_web")]

    release_turn.set()
    done = _wait_turn_any_terminal(client, turn_id)
    assert done["status"] == "completed"

    final_detail = _wait_thread_idle(client, tid)
    contents = [(m["role"], m["content"]) for m in final_detail["messages"]]
    assert contents[0] == ("user", "Initial task")
    assert contents[1] == ("user", "Focus on harness layer")
    assert contents[2][0] == "assistant"
    assert "Focus on harness layer" in contents[2][1]
    from olympus.session.mcp_bridge import NATIVE_SESSION_META_FILE, resolve_native_session_key

    session_key = resolve_native_session_key(
        base_root=home / "zeus_sessions",
        thread_id=tid,
        generation=0,
        driver_name="pi",
        model=None,
        pi_provider=None,
    )
    assert (session_key.session_dir / NATIVE_SESSION_META_FILE).is_file()


def test_zeus_soft_steer_fallback_cancels_clears_session_ready_and_continues(
    tmp_path: Path,
) -> None:
    from olympus.harness.driver import DriverTurnRequest, TurnOutcome

    home = tmp_path / "olympus-home"
    turn1_ready = threading.Event()
    turn1_cancel = threading.Event()
    cancel_reasons: list[str] = []
    seen_prompts: list[str] = []
    call_count = 0

    class _CancelOnlyHandle:
        @property
        def supports_steer(self) -> bool:
            return False

        def steer(self, guidance: str, *, source: str) -> bool:
            del guidance, source
            return False

        def cancel(self, *, reason: str) -> None:
            cancel_reasons.append(reason)
            turn1_cancel.set()

    class _CancelOnlyDriver:
        name = "opencode"

        def run_turn(
            self,
            request: DriverTurnRequest,
            *,
            on_event: Any = None,
            on_handle: Any = None,
        ) -> TurnOutcome:
            nonlocal call_count
            del on_event
            call_count += 1
            seen_prompts.append(request.user_prompt)
            if call_count == 1:
                if on_handle is not None:
                    on_handle(_CancelOnlyHandle())
                turn1_ready.set()
                turn1_cancel.wait(timeout=5.0)
                return TurnOutcome(
                    completed=False,
                    stop_reason="cancelled",
                    final_content="",
                    steps_taken=1,
                    native_session_persisted=False,
                )
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content=f"Continued after soft steer ({call_count})",
                steps_taken=1,
                native_session_persisted=True,
            )

    def _factory(**kwargs: Any) -> ZeusService:
        svc = ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=kwargs["olympus_home"]),
        )
        svc._resolve_host_driver = lambda: (_CancelOnlyDriver(), {})  # type: ignore[method-assign]
        return svc

    _, client = _make_client(tmp_path, olympus_home=home, zeus_service_factory=_factory)
    tid = client.post("/api/zeus/threads", json={"title": "Soft Steer"}).json()["thread"][
        "thread_id"
    ]

    from olympus.session.mcp_bridge import (
        NATIVE_SESSION_META_FILE,
        resolve_native_session_key,
        write_native_session_meta,
    )

    # Seed an existing session_dir (.session_meta.json + native session_id.txt) to verify cancel
    # wipes the stale native session directory before turn 2 reconstructs history.
    session_key = resolve_native_session_key(
        base_root=home / "zeus_sessions",
        thread_id=tid,
        generation=0,
        driver_name="opencode",
        model=None,
        pi_provider=None,
    )
    session_dir = session_key.session_dir
    marker = session_dir / NATIVE_SESSION_META_FILE
    stale_native = session_dir / "session_id.txt"
    session_dir.mkdir(parents=True, exist_ok=True)
    stale_native.write_text("ses_stale_123\n", encoding="utf-8")
    write_native_session_meta(session_key)

    first = client.post(f"/api/zeus/threads/{tid}/messages", json={"message": "Analyze repo A"})
    assert first.status_code == 200
    turn1_id = first.json()["turn"]["turn_id"]
    assert turn1_ready.wait(timeout=3.0)

    # Steer on supports_steer=False driver degrades to soft_steered.
    steered = client.post(
        f"/api/zeus/threads/{tid}/steer",
        json={"message": "Switch to repo B instead", "mode": "steer"},
    )
    assert steered.status_code == 200
    body = steered.json()
    assert body["action"] == "soft_steered"
    assert body["queued_message"]["mode"] == "steer"
    assert body["queued_message"]["message"] == "Switch to repo B instead"

    turn1 = _wait_turn_any_terminal(client, turn1_id)
    assert turn1["status"] == "cancelled"
    assert turn1["assistant_message_id"] is None
    assert cancel_reasons == ["soft_steer"]

    # Turn 2 drains automatically, receives full reconstructed history, and finishes cleanly.
    final_detail = _wait_thread_idle(client, tid)
    assert call_count == 2
    assert not stale_native.exists()
    assert "[USER]\nAnalyze repo A" in seen_prompts[1]
    assert "Switch to repo B instead" in seen_prompts[1]

    roles_and_contents = [(m["role"], m["content"]) for m in final_detail["messages"]]
    assert roles_and_contents == [
        ("user", "Analyze repo A"),
        ("user", "Switch to repo B instead"),
        ("assistant", "Continued after soft steer (2)"),
    ]
    assert marker.is_file()


def test_zeus_queue_drains_after_failure_and_idle_steer_starts_turn(
    tmp_path: Path,
) -> None:
    started = threading.Event()
    release_first = threading.Event()
    calls: list[str] = []

    class _ScriptedZeus:
        def __init__(self, olympus_home: Path) -> None:
            self._svc = ZeusService(
                provider=MockLLMProvider(
                    responses=[
                        LLMResponse(content="Reply idle", usage=UsageStats()),
                        LLMResponse(content="Reply queued B", usage=UsageStats()),
                        LLMResponse(content="Reply queued C", usage=UsageStats()),
                    ]
                ),
                config=ZeusConfig(olympus_home=olympus_home),
            )

        def send_message(
            self,
            message: str,
            *,
            thread_id: str | None = None,
            **kwargs: Any,
        ) -> Any:
            del kwargs
            calls.append(message)
            if message == "failing turn 1":
                started.set()
                release_first.wait(timeout=5.0)
                raise RuntimeError("transient backend failure")
            return self._svc.send_message(message, thread_id=thread_id)

    home = tmp_path / "olympus-home"
    shared = _ScriptedZeus(home)
    app, client = _make_client(
        tmp_path,
        olympus_home=home,
        zeus_service_factory=lambda **_: shared,
    )
    tid = client.post("/api/zeus/threads", json={"title": "Queue Drain"}).json()["thread"][
        "thread_id"
    ]

    # 1. Calling /steer on an idle thread starts a turn immediately (zero race drop).
    idle_resp = client.post(
        f"/api/zeus/threads/{tid}/steer",
        json={"message": "idle start", "mode": "queue"},
    )
    assert idle_resp.status_code == 200
    assert idle_resp.json()["action"] == "started"
    _wait_turn_any_terminal(client, idle_resp.json()["turn"]["turn_id"])
    _wait_thread_idle(client, tid)

    # 2. Start a turn that will fail, enqueue two follow-ups while running, verify both drain.
    failing = client.post(f"/api/zeus/threads/{tid}/messages", json={"message": "failing turn 1"})
    assert failing.status_code == 200
    failing_tid = failing.json()["turn"]["turn_id"]
    assert started.wait(timeout=3.0)

    q1 = client.post(
        f"/api/zeus/threads/{tid}/steer",
        json={"message": "queued follow-up 1", "mode": "queue"},
    )
    q2 = client.post(
        f"/api/zeus/threads/{tid}/steer",
        json={"message": "queued follow-up 2", "mode": "queue"},
    )
    assert q1.status_code == 200 and q1.json()["action"] == "queued"
    assert q2.status_code == 200 and q2.json()["action"] == "queued"

    detail_busy = client.get(f"/api/zeus/threads/{tid}").json()
    assert [m["message"] for m in detail_busy["queued_messages"]] == [
        "queued follow-up 1",
        "queued follow-up 2",
    ]
    snap_busy = app.zeus_bridge.build_stream_snapshot()
    assert [m.message for m in snap_busy.queued_messages] == [
        "queued follow-up 1",
        "queued follow-up 2",
    ]

    release_first.set()
    failed_turn = _wait_turn_any_terminal(client, failing_tid)
    assert failed_turn["status"] == "failed"

    final_detail = _wait_thread_idle(client, tid)
    assert calls == ["idle start", "failing turn 1", "queued follow-up 1", "queued follow-up 2"]
    assistant_replies = [
        m["content"] for m in final_detail["messages"] if m["role"] == "assistant"
    ]
    assert assistant_replies == ["Reply idle", "Reply queued B", "Reply queued C"]


def test_zeus_cancel_turn_before_handle_idempotent_and_clear_queue(tmp_path: Path) -> None:
    entered = threading.Event()
    allow_publish = threading.Event()
    cancelled_via_handle = threading.Event()

    class _LateHandle:
        @property
        def supports_steer(self) -> bool:
            return False

        def steer(self, guidance: str, *, source: str) -> bool:
            del guidance, source
            return False

        def cancel(self, *, reason: str) -> None:
            del reason
            cancelled_via_handle.set()

    class _LateHandleZeus:
        def send_message(
            self,
            message: str,
            *,
            thread_id: str | None = None,
            on_handle: Any = None,
            cancel_event: threading.Event | None = None,
            **kwargs: Any,
        ) -> Any:
            del message, thread_id, kwargs
            entered.set()
            allow_publish.wait(timeout=5.0)
            if on_handle is not None:
                on_handle(_LateHandle())
            assert cancel_event is not None and cancel_event.is_set()
            assert cancelled_via_handle.wait(timeout=2.0)
            from olympus.session.zeus import ZeusTurnCancelledError

            raise ZeusTurnCancelledError(stop_reason="cancelled")

    _, client = _make_client(
        tmp_path,
        zeus_service_factory=lambda **_: _LateHandleZeus(),
    )
    assert client.post("/api/zeus/turns/zturn-missing/cancel").status_code == 404

    tid = client.post("/api/zeus/threads", json={"title": "Cancel Race"}).json()["thread"][
        "thread_id"
    ]
    started = client.post(f"/api/zeus/threads/{tid}/messages", json={"message": "slow work"})
    turn_id = started.json()["turn"]["turn_id"]
    assert entered.wait(timeout=3.0)

    # Enqueue one follow-up, then cancel with clear_queue=True before handle is published.
    queued = client.post(
        f"/api/zeus/threads/{tid}/steer",
        json={"message": "should be cleared", "mode": "queue"},
    )
    assert queued.status_code == 200

    cancel_resp = client.post(
        f"/api/zeus/turns/{turn_id}/cancel",
        json={"reason": "user_stop", "clear_queue": True},
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["turn"]["cancel_requested"] is True

    allow_publish.set()
    done = _wait_turn_any_terminal(client, turn_id)
    assert done["status"] == "cancelled"

    # Idempotent second cancel returns 200 with terminal cancelled status.
    replay = client.post(f"/api/zeus/turns/{turn_id}/cancel")
    assert replay.status_code == 200
    assert replay.json()["turn"]["status"] == "cancelled"

    settled = _wait_thread_idle(client, tid)
    assert settled["queued_messages"] == []


def test_patch_zeus_project_rename_syncs_workspaces_and_handles_errors(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    allowed = tmp_path / "projects"
    allowed.mkdir()

    from olympus.session.provisioning import ProjectProvisioner

    provisioner = ProjectProvisioner(olympus_home=home, allowed_roots=[allowed])
    created = provisioner.create_project(name="RedNode", slug="rednode", init_git=False)

    app, client = _make_client(tmp_path, olympus_home=home)
    # Also register the same workspace root in the web server's primary RunStore
    app.store.register_workspace(
        name="RedNode",
        root_path=created.project.root_path,
        is_git_repo=False,
    )

    resp = client.patch(
        "/api/zeus/projects/rednode",
        json={"name": "  RedNode Platform  ", "keep_old_alias": True},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["project"]["slug"] == "rednode"
    assert body["project"]["name"] == "RedNode Platform"
    assert body["project"]["root_path"] == created.project.root_path
    assert body["project"]["aliases"] == ["RedNode"]

    # /api/workspaces reflects the renamed display name (both sub-DB and main store synced)
    ws_resp = client.get("/api/workspaces")
    assert ws_resp.status_code == 200
    matched = [
        ws
        for ws in ws_resp.json()["workspaces"]
        if ws["root_path"] == created.project.root_path
    ]
    assert len(matched) == 1
    assert matched[0]["name"] == "RedNode Platform"

    # keep_old_alias=False preserves existing aliases without adding the previous name
    resp2 = client.patch(
        "/api/zeus/projects/rednode",
        json={"name": "RedNode Studio", "keep_old_alias": False},
    )
    assert resp2.status_code == 200
    assert resp2.json()["project"]["name"] == "RedNode Studio"
    assert resp2.json()["project"]["aliases"] == ["RedNode"]

    # 400 on invalid names (whitespace-only, control characters, >120 chars)
    for bad_name in ("   ", "Bad\nName", "x" * 121):
        bad_resp = client.patch("/api/zeus/projects/rednode", json={"name": bad_name})
        assert bad_resp.status_code == 400, bad_resp.text

    # 404 on unknown slug
    missing_resp = client.patch("/api/zeus/projects/no-such-project", json={"name": "Valid Name"})
    assert missing_resp.status_code == 404


def test_zeus_chat_and_bridge_project_rename_sync_primary_run_store(tmp_path: Path) -> None:
    from olympus.providers.types import LLMResponse, ToolCall
    from olympus.session.provisioning import ProjectProvisioner
    from olympus.session.zeus import ZeusConfig, ZeusService
    from olympus.web.zeus_schemas import RenameProjectRequest

    home = tmp_path / "olympus-home"
    allowed = tmp_path / "projects"
    allowed.mkdir()

    provisioner = ProjectProvisioner(olympus_home=home, allowed_roots=[allowed])
    created = provisioner.create_project(name="RedNode", slug="rednode", init_git=False)

    class _RenameScriptProvider:
        provider_name = "fake"
        model_name = "fake-zeus"

        def __init__(self) -> None:
            self.calls = 0

        def complete(self, *args: Any, **kwargs: Any) -> LLMResponse:
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call_rename_1",
                            name="manage_project",
                            arguments={
                                "action": "rename",
                                "project_ref": "rednode",
                                "name": "Blacknote",
                            },
                        )
                    ],
                )
            return LLMResponse(content="Renamed RedNode to Blacknote.")

    def _factory(olympus_home: Path, **_: Any) -> ZeusService:
        return ZeusService(
            provider=_RenameScriptProvider(),  # type: ignore[arg-type]
            config=ZeusConfig(olympus_home=olympus_home, use_external_host_driver=False),
        )

    app, client = _make_client(tmp_path, olympus_home=home, zeus_service_factory=_factory)
    app.store.register_workspace(
        name="RedNode",
        root_path=created.project.root_path,
        is_git_repo=False,
    )

    tid = client.post("/api/zeus/threads", json={"title": "Rename"}).json()["thread"]["thread_id"]
    send = client.post(
        f"/api/zeus/threads/{tid}/messages",
        json={"message": "Rename RedNode to Blacknote"},
    )
    assert send.status_code == 200, send.text
    done = _wait_turn_terminal(client, send.json()["turn"]["turn_id"])
    assert done["status"] == "completed", done

    ws_after_chat = [
        ws
        for ws in client.get("/api/workspaces").json()["workspaces"]
        if ws["root_path"] == created.project.root_path
    ]
    assert len(ws_after_chat) == 1
    assert ws_after_chat[0]["name"] == "Blacknote"

    bridge_resp = app.zeus_bridge.rename_project(
        "rednode",
        RenameProjectRequest(name="Blacknote Studio", keep_old_alias=False),
    )
    assert bridge_resp.project.name == "Blacknote Studio"
    ws_after_bridge = [
        ws
        for ws in client.get("/api/workspaces").json()["workspaces"]
        if ws["root_path"] == created.project.root_path
    ]
    assert len(ws_after_bridge) == 1
    assert ws_after_bridge[0]["name"] == "Blacknote Studio"


def test_zeus_project_archive_unarchive_and_include_archived_filters(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    allowed = tmp_path / "projects"
    allowed.mkdir()
    provisioner = ProjectProvisioner(olympus_home=home, allowed_roots=[allowed])
    proj_a = provisioner.create_project(
        name="Blacknote", slug="blacknote-a", init_git=False
    ).project
    proj_b = provisioner.create_project(
        name="Blacknote", slug="blacknote-b", init_git=False
    ).project
    keep_file = Path(proj_b.root_path) / "README.md"
    original_readme = keep_file.read_text(encoding="utf-8")

    app, client = _make_client(tmp_path, olympus_home=home)
    app.store.register_workspace(name=proj_a.name, root_path=proj_a.root_path, is_git_repo=False)
    app.store.register_workspace(name=proj_b.name, root_path=proj_b.root_path, is_git_repo=False)

    # Archive proj_b without touching files on disk.
    arch = client.post("/api/zeus/projects/blacknote-b/archive", json={})
    assert arch.status_code == 200, arch.text
    assert arch.json()["project"]["is_archived"] is True
    assert keep_file.read_text(encoding="utf-8") == original_readme

    # Idempotent repeat archive succeeds.
    arch_again = client.post("/api/zeus/projects/blacknote-b/archive")
    assert arch_again.status_code == 200
    assert arch_again.json()["project"]["is_archived"] is True

    # GET /api/zeus/projects supports include_archived filtering (default True).
    all_projects = client.get("/api/zeus/projects").json()["projects"]
    assert {p["slug"]: p["is_archived"] for p in all_projects} == {
        "blacknote-a": False,
        "blacknote-b": True,
    }
    active_only = client.get("/api/zeus/projects?include_archived=false").json()["projects"]
    assert [p["slug"] for p in active_only] == ["blacknote-a"]

    # GET /api/workspaces exposes is_archived and supports include_archived=false.
    all_ws = client.get("/api/workspaces").json()["workspaces"]
    by_root = {ws["root_path"]: ws for ws in all_ws}
    assert by_root[proj_a.root_path]["is_archived"] is False
    assert by_root[proj_b.root_path]["is_archived"] is True
    active_ws = client.get("/api/workspaces?include_archived=false").json()["workspaces"]
    active_roots = {ws["root_path"] for ws in active_ws}
    assert proj_a.root_path in active_roots
    assert proj_b.root_path not in active_roots

    # Unarchive restores active status idempotently.
    unarch = client.post("/api/zeus/projects/blacknote-b/unarchive")
    assert unarch.status_code == 200, unarch.text
    assert unarch.json()["project"]["is_archived"] is False
    unarch_again = client.post("/api/zeus/projects/blacknote-b/unarchive")
    assert unarch_again.status_code == 200
    assert unarch_again.json()["project"]["is_archived"] is False

    # Unknown slug -> 404.
    assert client.post("/api/zeus/projects/no-such-slug/archive").status_code == 404
    assert client.post("/api/zeus/projects/no-such-slug/unarchive").status_code == 404


def test_zeus_project_archive_guards_active_runs_and_delegations(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    allowed = tmp_path / "projects"
    allowed.mkdir()
    provisioner = ProjectProvisioner(olympus_home=home, allowed_roots=[allowed])
    proj = provisioner.create_project(
        name="Active Service", slug="active-svc", init_git=False
    ).project

    app, client = _make_client(tmp_path, olympus_home=home)
    app.store.create_run(
        run_id="run-active-archive-guard",
        title="Live execution",
        workspace_root=proj.root_path,
    )
    app.store.set_run_status("run-active-archive-guard", RunStatus.RUNNING)

    listed = client.get("/api/zeus/projects").json()["projects"]
    assert len(listed) == 1
    assert listed[0]["active_run_count"] == 1

    # Archiving without force=true is blocked with 409 Conflict.
    blocked = client.post("/api/zeus/projects/active-svc/archive", json={"force": False})
    assert blocked.status_code == 409, blocked.text
    assert "force=true" in blocked.json()["error"]
    assert client.get("/api/zeus/projects").json()["projects"][0]["is_archived"] is False

    # Explicit force=true archives without deleting files on disk.
    forced = client.post("/api/zeus/projects/active-svc/archive", json={"force": True})
    assert forced.status_code == 200, forced.text
    assert forced.json()["project"]["is_archived"] is True
    assert Path(proj.root_path).is_dir()


def test_legacy_empty_blocked_escalation_read_fallback_and_resolve(tmp_path: Path) -> None:
    """GET /api/escalations projects default options for legacy empty blocked tickets read-only."""
    home = tmp_path / "olympus-home"
    proj_root = tmp_path / "legacy-repo"
    proj_root.mkdir()
    proj_state = proj_root / ".olympus"
    proj_state.mkdir()

    db_path = home / "global.db"
    gstore = GlobalStore(db_path)
    vault = NyxVault(home)
    vault.write_project("legacy-repo", "# Legacy Repo\n")

    project = gstore.create_project(
        ProjectRecord(
            slug="legacy-repo",
            name="Legacy Repo",
            root_path=str(proj_root),
            state_dir=str(proj_state),
            context_path=str(vault.project_path("legacy-repo")),
        )
    )
    thread = gstore.get_or_create_zeus_thread(title="Legacy Blocked Thread")
    delegation = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Recover blocked slice",
            status="awaiting_human",
            dispatched_run_ids=["run-legacy-01"],
            summary="Waiting on user ruling",
        )
    )

    legacy_blocked = gstore.create_escalation(
        EscalationPacket(
            escalation_id="esc-f377b52dee2e",
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            run_id="run-legacy-01",
            pause_kind="blocked",
            category="blocked",
            risk_tier="medium",
            scope="user_inbox",
            status="awaiting_user",
            question_summary="Task execution blocked: failing unit test check.",
            options=[],
        )
    )
    legacy_pause_blocked = gstore.create_escalation(
        EscalationPacket(
            escalation_id="esc-legacy-pause-blocked",
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            run_id="run-legacy-01",
            pause_kind="blocked",
            category="clarification",
            risk_tier="medium",
            scope="user_inbox",
            status="awaiting_user",
            question_summary="Execution paused on blocked verifier check.",
            options=[],
        )
    )
    non_blocked_approval = gstore.create_escalation(
        EscalationPacket(
            escalation_id="esc-approval-empty",
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            pause_kind="approval",
            category="approval",
            risk_tier="high",
            scope="user_inbox",
            status="awaiting_user",
            question_summary="Approve production schema change?",
            options=[],
        )
    )
    resolved_blocked = gstore.create_escalation(
        EscalationPacket(
            escalation_id="esc-blocked-applied",
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            pause_kind="blocked",
            category="blocked",
            risk_tier="medium",
            scope="user_inbox",
            status="applied",
            question_summary="Already applied blocked ticket.",
            options=[],
        )
    )

    captured_directives: list[tuple[str, str | None, str]] = []

    def _factory(*, olympus_home: Path, **_kw: Any) -> ZeusService:
        def _bridge(_proj: Any, pkt: EscalationPacket, ruling: Any) -> ZeusEscalationResumeResult:
            captured_directives.append(
                (
                    pkt.escalation_id,
                    ruling.selected_option_id,
                    build_effective_ruling_message(pkt, ruling),
                )
            )
            return ZeusEscalationResumeResult(
                outcome="applied",
                status="running",
                summary="Downstream resumed after legacy blocked ruling.",
                dispatched_run_ids=["run-legacy-01"],
            )

        return ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            escalation_resume_bridge=_bridge,
        )

    _app, client = _make_client(tmp_path, olympus_home=home, zeus_service_factory=_factory)

    # Read-time projection fills 3 default options for awaiting_user blocked tickets only.
    listed = client.get("/api/escalations")
    assert listed.status_code == 200, listed.text
    by_id = {e["escalation_id"]: e for e in listed.json()["escalations"]}

    expected_ids = [
        "investigate_and_fix",
        "adjust_acceptance_and_retry",
        "pause_and_keep_state",
    ]
    for esc_id in (legacy_blocked.escalation_id, legacy_pause_blocked.escalation_id):
        opts = by_id[esc_id]["options"]
        assert [o["option_id"] for o in opts] == expected_ids
        assert all(o["label"] and o["summary"] and o["failure_cost"] for o in opts)
        assert opts[-1]["is_do_nothing_baseline"] is True

    # Non-blocked awaiting_user and already-applied blocked tickets remain untouched.
    assert by_id[non_blocked_approval.escalation_id]["options"] == []
    assert by_id[resolved_blocked.escalation_id]["options"] == []

    # Thread detail endpoint uses the same read-only projection.
    thread_resp = client.get(f"/api/zeus/threads/{thread.thread_id}")
    assert thread_resp.status_code == 200, thread_resp.text
    thread_escs = {e["escalation_id"]: e for e in thread_resp.json()["escalations"]}
    assert [o["option_id"] for o in thread_escs[legacy_blocked.escalation_id]["options"]] == (
        expected_ids
    )

    # Strict read-only guarantee: DB options_json must remain untouched "[]".
    assert gstore.get_escalation(legacy_blocked.escalation_id).options == []
    with sqlite3.connect(db_path) as conn:
        raw_json = conn.execute(
            "SELECT options_json FROM escalations WHERE escalation_id = ?",
            (legacy_blocked.escalation_id,),
        ).fetchone()[0]
    assert raw_json == "[]"

    # Submitting one of the default options succeeds without invalid-option errors.
    resolved = client.post(
        f"/api/escalations/{legacy_blocked.escalation_id}/resolve",
        json={
            "ruling_request_id": "req-legacy-blocked-01",
            "selected_option_id": "investigate_and_fix",
            "ruling_message": "",
        },
    )
    assert resolved.status_code == 200, resolved.text
    body = resolved.json()
    assert body["downstream_applied"] is True
    assert body["escalation"]["status"] == "applied"
    assert body["escalation"]["ruling_payload"]["selected_option_id"] == "investigate_and_fix"

    # Submitting the pause_and_keep_state default option also succeeds cleanly.
    resolved_pause = client.post(
        f"/api/escalations/{legacy_pause_blocked.escalation_id}/resolve",
        json={
            "ruling_request_id": "req-legacy-blocked-02",
            "selected_option_id": "pause_and_keep_state",
            "ruling_message": "",
        },
    )
    assert resolved_pause.status_code == 200, resolved_pause.text
    assert resolved_pause.json()["downstream_applied"] is True

    # Downstream effective ruling directive expands default option label/summary.
    assert len(captured_directives) == 2
    assert captured_directives[0][1] == "investigate_and_fix"
    assert "继续排查并修复" in captured_directives[0][2]
    assert captured_directives[1][1] == "pause_and_keep_state"
    assert "暂缓并保留现场" in captured_directives[1][2]


def test_active_delegations_bind_live_hermes_orchestrator_orch_run(tmp_path: Path) -> None:
    """Active delegations dynamically expose live orch-* runs matching hermes_thread_id."""
    from datetime import UTC, datetime, timedelta

    from olympus.core.contracts import BudgetPolicy, DelegationRecord, RunMode, RunStatus
    from olympus.core.global_store import GlobalStore
    from olympus.core.store import RunStore
    from olympus.providers.types import MockLLMProvider
    from olympus.session.provisioning import ProjectProvisioner
    from olympus.session.zeus import ZeusConfig, ZeusService

    olympus_home = tmp_path / "olympus-home"
    provisioner = ProjectProvisioner(olympus_home=olympus_home)
    ws_dir = tmp_path / "blacknote-v2"
    ws_dir.mkdir(parents=True, exist_ok=True)
    proj = provisioner.register_project(
        name="blacknote-v2",
        slug="blacknote-v2",
        root_path=ws_dir,
    ).project

    gstore = GlobalStore(olympus_home / "global.db")
    thread = gstore.get_or_create_zeus_thread(title="Zeus")
    hermes_tid = "hermes-df79097094ab"

    # Seed project RunStore: Stage-1 run (completed) + live orch-* (running) + stale orch-* (old)
    pstore = RunStore(Path(proj.state_dir) / "olympus.db")
    stage1_run_id = "run-f37cac33001a"
    pstore.create_run(
        title="Stage-1 Align",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id=stage1_run_id,
        workflow_name="four_agent_deliberation",
        workspace_root=str(ws_dir),
    )
    pstore.set_run_status(stage1_run_id, RunStatus.COMPLETED, actor="align", stage="align")

    stale_orch_id = "orch-stale000001"
    pstore.create_run(
        title=f"Hermes orchestration ({hermes_tid})",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id=stale_orch_id,
        workflow_name="hermes_orchestrator",
        workspace_root=str(ws_dir),
    )
    pstore.set_run_status(
        stale_orch_id, RunStatus.COMPLETED, actor="hermes", stage="hermes_orchestrator"
    )
    # Backdate stale orch-* well before delegation creation
    old_ts = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    with sqlite3.connect(Path(proj.state_dir) / "olympus.db") as conn:
        conn.execute(
            "UPDATE runs SET created_at = ?, updated_at = ? WHERE run_id = ?",
            (old_ts, old_ts, stale_orch_id),
        )
        conn.commit()

    # Completed historical delegation must NOT pick up newer running orch-*
    completed_del = gstore.create_delegation(
        DelegationRecord(
            delegation_id="del-completed-old",
            zeus_thread_id=thread.thread_id,
            project_id=proj.project_id,
            kind="project_hermes",
            objective="Old finished work",
            status="completed",
            target_hermes_thread_id=hermes_tid,
            dispatched_run_ids=[stale_orch_id],
        )
    )

    # Active delegation only has Stage-1 run persisted so far (mid-handoff state)
    active_del = gstore.create_delegation(
        DelegationRecord(
            delegation_id="del-active-mid-handoff",
            zeus_thread_id=thread.thread_id,
            project_id=proj.project_id,
            kind="project_hermes",
            objective="Build Blacknote v2",
            status="running",
            target_hermes_thread_id=hermes_tid,
            dispatched_run_ids=[stage1_run_id],
        )
    )

    live_orch_id = "orch-bde3c50b17e9"
    pstore.create_run(
        title=f"Hermes orchestration ({hermes_tid})",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id=live_orch_id,
        workflow_name="hermes_orchestrator",
        workspace_root=str(ws_dir),
    )
    pstore.set_run_status(
        live_orch_id, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator"
    )

    # Different Hermes thread's running orch-* must never bleed into this delegation
    other_orch_id = "orch-otherthread99"
    pstore.create_run(
        title="Hermes orchestration (hermes-other999999)",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id=other_orch_id,
        workflow_name="hermes_orchestrator",
        workspace_root=str(ws_dir),
    )
    pstore.set_run_status(
        other_orch_id, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator"
    )

    _, client = _make_client(tmp_path, olympus_home=olympus_home)

    # 1. /api/zeus/projects/{slug}/messages exposes live orch-* in active_delegations immediately
    proj_resp = client.get(f"/api/zeus/projects/{proj.slug}/messages")
    assert proj_resp.status_code == 200, proj_resp.text
    active_dels = proj_resp.json()["active_delegations"]
    assert len(active_dels) == 1
    assert active_dels[0]["delegation_id"] == active_del.delegation_id
    assert active_dels[0]["dispatched_run_ids"] == [stage1_run_id, live_orch_id]

    # 2. /api/zeus/threads/{id} enriches active delegation without polluting completed delegation
    thread_resp = client.get(f"/api/zeus/threads/{thread.thread_id}")
    assert thread_resp.status_code == 200, thread_resp.text
    dels_by_id = {d["delegation_id"]: d for d in thread_resp.json()["delegations"]}
    assert dels_by_id[active_del.delegation_id]["dispatched_run_ids"] == [
        stage1_run_id,
        live_orch_id,
    ]
    assert dels_by_id[completed_del.delegation_id]["dispatched_run_ids"] == [stale_orch_id]

    # 3. ZeusService.refresh_delegation persists the discovered orch-* ID to GlobalStore
    zeus = ZeusService(
        provider=MockLLMProvider(),
        config=ZeusConfig(olympus_home=olympus_home, record_only=True),
    )
    refreshed = zeus.refresh_delegation(active_del.delegation_id, allow_llm_summary=False)
    assert refreshed["delegation"]["dispatched_run_ids"] == [stage1_run_id, live_orch_id]
    assert refreshed["delegation"]["status"] == "running"
    assert gstore.get_delegation(active_del.delegation_id).dispatched_run_ids == [
        stage1_run_id,
        live_orch_id,
    ]


def test_orch_backing_run_with_terminal_workers_never_regresses_or_pollutes(
    tmp_path: Path,
) -> None:
    """Realistic orch-* runs stay status='running' in SQLite across waves; worker-level
    liveness prevents terminal regression, awaiting_human clobber, and cross-delegation leaks."""
    from datetime import UTC, datetime, timedelta

    from olympus.core.contracts import (
        BudgetPolicy,
        DelegationRecord,
        RunMode,
        RunStatus,
        WorkerRecord,
    )
    from olympus.core.global_contracts import EscalationPacket
    from olympus.core.global_store import GlobalStore
    from olympus.core.store import RunStore
    from olympus.providers.types import MockLLMProvider
    from olympus.session.provisioning import ProjectProvisioner
    from olympus.session.zeus import ZeusConfig, ZeusService

    olympus_home = tmp_path / "olympus-home"
    provisioner = ProjectProvisioner(olympus_home=olympus_home)
    ws_dir = tmp_path / "demo-orch"
    ws_dir.mkdir(parents=True, exist_ok=True)
    proj = provisioner.register_project(
        name="demo-orch",
        slug="demo-orch",
        root_path=ws_dir,
    ).project

    gstore = GlobalStore(olympus_home / "global.db")
    thread = gstore.get_or_create_zeus_thread(title="Zeus")
    hermes_tid = "hermes-shared-thread"

    pstore = RunStore(Path(proj.state_dir) / "olympus.db")
    old_orch_id = "orch-idle-running-db"
    pstore.create_run(
        title=f"Hermes orchestration ({hermes_tid})",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id=old_orch_id,
        workflow_name="hermes_orchestrator",
        workspace_root=str(ws_dir),
    )
    # Realistic production state: backing orch-* stays RUNNING in SQLite after workers finish
    pstore.set_run_status(
        old_orch_id, RunStatus.RUNNING, actor="hermes", stage="hermes_orchestrator"
    )
    pstore.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-old-1",
            thread_id=hermes_tid,
            run_id=old_orch_id,
            title="Old completed worker",
            worker_role="explorer",
            status="completed",
            driver_name="pi",
        )
    )
    old_ts = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with sqlite3.connect(Path(proj.state_dir) / "olympus.db") as conn:
        conn.execute(
            "UPDATE runs SET created_at = ?, updated_at = ? WHERE run_id = ?",
            (old_ts, old_ts, old_orch_id),
        )
        conn.execute(
            "UPDATE hermes_workers SET created_at = ?, updated_at = ?, finished_at = ? "
            "WHERE worker_id = ?",
            (old_ts, old_ts, old_ts, "wrk-old-1"),
        )
        conn.commit()

    # 1. Completed delegation with orch-* stays completed on refresh (no regression to running)
    done_with_orch = gstore.create_delegation(
        DelegationRecord(
            delegation_id="del-done-orch",
            zeus_thread_id=thread.thread_id,
            project_id=proj.project_id,
            kind="project_hermes",
            objective="Prior task",
            status="completed",
            target_hermes_thread_id=hermes_tid,
            dispatched_run_ids=[old_orch_id],
        )
    )
    # 2. Completed Q&A delegation with empty dispatched_run_ids must NOT absorb future orch-*
    done_empty = gstore.create_delegation(
        DelegationRecord(
            delegation_id="del-done-empty",
            zeus_thread_id=thread.thread_id,
            project_id=proj.project_id,
            kind="project_hermes",
            objective="Quick question",
            status="completed",
            target_hermes_thread_id=hermes_tid,
            dispatched_run_ids=[],
        )
    )
    # 3. New active Stage-1 delegation must NOT absorb idle historical orch-*
    stage1_id = "run-new-stage1"
    pstore.create_run(
        title="New Stage-1",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        run_id=stage1_id,
        workflow_name="four_agent_deliberation",
        workspace_root=str(ws_dir),
    )
    pstore.set_run_status(stage1_id, RunStatus.RUNNING, actor="align", stage="align")
    new_stage1_del = gstore.create_delegation(
        DelegationRecord(
            delegation_id="del-new-stage1",
            zeus_thread_id=thread.thread_id,
            project_id=proj.project_id,
            kind="project_hermes",
            objective="Fresh task in Stage-1",
            status="running",
            target_hermes_thread_id=hermes_tid,
            dispatched_run_ids=[stage1_id],
        )
    )
    # 4. Escalated awaiting_human delegation with open ticket must stay awaiting_human
    awaiting_del = gstore.create_delegation(
        DelegationRecord(
            delegation_id="del-awaiting-stoploss",
            zeus_thread_id=thread.thread_id,
            project_id=proj.project_id,
            kind="project_hermes",
            objective="Stopped on 2-round verification",
            status="awaiting_human",
            target_hermes_thread_id=hermes_tid,
            dispatched_run_ids=[old_orch_id],
        )
    )
    gstore.create_escalation(
        EscalationPacket(
            escalation_id="esc-stoploss-1",
            delegation_id=awaiting_del.delegation_id,
            zeus_thread_id=thread.thread_id,
            run_id=old_orch_id,
            project_id=proj.project_id,
            hermes_thread_id=hermes_tid,
            scope="user_inbox",
            category="blocked",
            status="awaiting_user",
            question_summary="Verification stop-loss requires human decision",
        )
    )

    zeus = ZeusService(
        provider=MockLLMProvider(),
        config=ZeusConfig(olympus_home=olympus_home, record_only=True),
    )

    r_done = zeus.refresh_delegation(done_with_orch.delegation_id, allow_llm_summary=False)
    assert r_done["delegation"]["status"] == "completed"
    assert gstore.get_delegation(done_with_orch.delegation_id).status == "completed"

    r_empty = zeus.refresh_delegation(done_empty.delegation_id, allow_llm_summary=False)
    assert r_empty["delegation"]["status"] == "completed"
    assert r_empty["delegation"]["dispatched_run_ids"] == []

    r_new = zeus.refresh_delegation(new_stage1_del.delegation_id, allow_llm_summary=False)
    assert r_new["delegation"]["dispatched_run_ids"] == [stage1_id]

    r_await = zeus.refresh_delegation(awaiting_del.delegation_id, allow_llm_summary=False)
    assert r_await["delegation"]["status"] == "awaiting_human"
    assert gstore.get_delegation(awaiting_del.delegation_id).status == "awaiting_human"


def test_project_view_exposes_recent_runs_and_stream_recent_delegations(tmp_path: Path) -> None:
    """Issue #738: ZeusProjectView.recent_runs & ZeusStreamSnapshot.recent_delegations."""
    olympus_home = tmp_path / "olympus-home"
    repo_root = tmp_path / "proj-sidebar"
    repo_root.mkdir(parents=True)
    run_store = RunStore(olympus_home / "runs.db")
    app = AriadneApp(store=run_store, workspace_root=repo_root, olympus_home=olympus_home)

    gstore = GlobalStore(olympus_home / "global.db")
    thread = gstore.get_or_create_zeus_thread(thread_id="zt-sidebar-1", title="Zeus", pinned=True)
    proj = gstore.create_project(
        ProjectRecord(
            slug="sidebar-alpha",
            name="Sidebar Alpha",
            root_path=str(repo_root),
            state_dir=str(repo_root / ".olympus"),
            context_path=str(olympus_home / "context" / "projects" / "sidebar-alpha.md"),
        )
    )

    token_before = app.zeus_bridge.change_token()
    run_running = run_store.create_run(
        title="Implement flat tree",
        workspace_root=repo_root,
        workflow_name="full_sdlc_tdd",
    )
    run_store.set_run_status(run_running, RunStatus.RUNNING, actor="hermes", stage="execute")
    run_waiting = run_store.create_run(
        title="Approve spec ruling",
        workspace_root=repo_root,
        workflow_name="full_sdlc_tdd",
    )
    run_store.set_run_status(
        run_waiting, RunStatus.AWAITING_HUMAN, actor="council", stage="align"
    )
    token_after = app.zeus_bridge.change_token()
    assert token_after != token_before

    delegation = gstore.create_delegation(
        DelegationRecord(
            delegation_id="del-sidebar-1",
            zeus_thread_id=thread.thread_id,
            project_id=proj.project_id,
            kind="project_hermes",
            objective="Implement flat tree",
            status="running",
            dispatched_run_ids=[run_running],
        )
    )
    gstore.create_escalation(
        EscalationPacket(
            escalation_id="esc-sidebar-1",
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            run_id=run_waiting,
            project_id=proj.project_id,
            scope="user_inbox",
            category="approval",
            status="awaiting_user",
            question_summary="Approve flat tree contract?",
        )
    )

    snap = app.zeus_bridge.build_stream_snapshot()
    proj_view = next(p for p in snap.projects if p.slug == "sidebar-alpha")
    by_id = {r.run_id: r for r in proj_view.recent_runs}
    assert set(by_id.keys()) == {run_running, run_waiting}
    assert by_id[run_running].status == "running"
    assert by_id[run_running].delegation_id == delegation.delegation_id
    assert by_id[run_waiting].status == "awaiting_human"
    assert by_id[run_waiting].has_pending_escalation is True
    assert any(d.delegation_id == delegation.delegation_id for d in snap.recent_delegations)


def test_change_token_tracks_federated_project_sub_db_writes(tmp_path: Path) -> None:
    """PR #740 P1 #1: federated project state_dir/olympus.db writes mutate change_token()."""
    olympus_home = tmp_path / "olympus-home"
    root_workspace = tmp_path / "root-ws"
    sub_repo = tmp_path / "federated-project"
    root_workspace.mkdir(parents=True)
    sub_repo.mkdir(parents=True)

    root_store = RunStore(olympus_home / "runs.db")
    app = AriadneApp(store=root_store, workspace_root=root_workspace, olympus_home=olympus_home)

    gstore = GlobalStore(olympus_home / "global.db")
    sub_state_dir = sub_repo / ".olympus"
    gstore.create_project(
        ProjectRecord(
            slug="federated-alpha",
            name="Federated Alpha",
            root_path=str(sub_repo),
            state_dir=str(sub_state_dir),
            context_path=str(olympus_home / "context" / "projects" / "federated-alpha.md"),
        )
    )

    sub_store = RunStore(sub_state_dir / "olympus.db")
    sub_run_id = sub_store.create_run(
        title="Federated sub-project run",
        workspace_root=sub_repo,
        workflow_name="full_sdlc_tdd",
    )
    sub_store.set_run_status(sub_run_id, RunStatus.RUNNING, actor="hermes", stage="execute")

    token_idle_1 = app.zeus_bridge.change_token()
    token_idle_2 = app.zeus_bridge.change_token()
    assert token_idle_1 == token_idle_2

    # Transition the run inside the federated project's own olympus.db (global.db untouched).
    sub_store.set_run_status(sub_run_id, RunStatus.COMPLETED, actor="hermes", stage="deliver")
    token_after = app.zeus_bridge.change_token()
    assert token_after != token_idle_2

    snap = app.zeus_bridge.build_stream_snapshot()
    proj_view = next(p for p in snap.projects if p.slug == "federated-alpha")
    assert any(
        r.run_id == sub_run_id and r.status == "completed" for r in proj_view.recent_runs
    )

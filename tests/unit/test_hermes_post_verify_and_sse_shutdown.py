"""Regression tests for Hermes post-PASS inspect guardrails and FastAPI SSE graceful shutdown."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.requests import Request
from typer.testing import CliRunner

from olympus.cli.app import app as cli_app
from olympus.core.contracts import RunStatus
from olympus.core.store import RunStore
from olympus.core.verification_contracts import LaunchCard
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
)
from olympus.session.hermes_prompts import (
    _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM,
    build_hermes_orchestrator_specs,
)
from olympus.session.hermes_toolkit import HermesToolkit
from olympus.session.worker_orchestrator import WorkerOrchestrator, WorkerOrchestratorConfig
from olympus.web.projection import build_run_projection
from olympus.web.server import (
    DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S,
    AriadneApp,
    _board_sse_stream,
    _sse_stream,
    _zeus_sse_stream,
    create_fastapi_app,
    serve_ariadne,
)


class _RecordingDriver:
    """Fake external AgentDriver recording requests and executing scripted behavior."""

    def __init__(
        self,
        name: str,
        handler: Callable[[DriverTurnRequest], TurnOutcome],
    ) -> None:
        self.name = name
        self._handler = handler
        self.requests: list[DriverTurnRequest] = []

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: Any = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        self.requests.append(request)
        return self._handler(request)


def _init_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "test@olympus.local"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, check=True)
    (path / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return path


def _make_fake_request(*, disconnected: bool = False) -> Request:
    async def _receive() -> dict[str, Any]:
        return {"type": "http.disconnect" if disconnected else "http.request"}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/zeus/stream",
        "raw_path": b"/api/zeus/stream",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8765),
    }
    return Request(scope, receive=_receive)


def test_hermes_prompts_and_verify_skill_forbid_post_pass_inspect_workers() -> None:
    assert "verdict == \"pass\"" in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM
    assert "verification/receipts" in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM
    assert "NEVER" in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM

    specs = build_hermes_orchestrator_specs()
    assert "verification/receipts" in specs["spawn_worker"].description
    assert "verdict='pass'" in specs["spawn_worker"].description
    assert "verdict='pass'" in specs["run_independent_verification"].description
    assert "artifact_paths" in specs["run_independent_verification"].description

    verify_skill = Path("src/olympus/skills/pstack/verify.md").read_text(encoding="utf-8")
    assert 'verdict == "pass"' in verify_skill
    assert "verification/receipts" in verify_skill
    assert "spawn_worker" in verify_skill


def test_hermes_post_pass_deflects_redundant_inspect_worker_and_keeps_l2_graph_clean(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path / "blacknote-demo")
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")

    builder_driver = _RecordingDriver(
        "builder_ext",
        lambda req: (
            (req.workspace_path / "app.py").write_text(
                "def greet():\n    return 'hello olympus'\n",
                encoding="utf-8",
            ),
            TurnOutcome(
                completed=True,
                stop_reason="end_turn",
                final_content="Updated greeting.",
                steps_taken=1,
                total_input_tokens=80,
                total_output_tokens=30,
                driver_name="builder_ext",
            ),
        )[1],
    )

    def _verifier_handler(req: DriverTurnRequest) -> TurnOutcome:
        marker = "--- Verification Context (JSON) ---\n"
        end_marker = "\n\n--- Required Final Output JSON Shape ---"
        ctx = json.loads(req.user_prompt.split(marker, 1)[1].split(end_marker, 1)[0])
        art_dir = Path(ctx["artifacts_dir"])
        art_dir.mkdir(parents=True, exist_ok=True)
        evidence_file = art_dir / "pytest.log"
        evidence_file.write_text("1 passed\n", encoding="utf-8")
        receipt_json = {
            "summary": "All acceptance checks passed cleanly.",
            "items": [
                {
                    "item_id": "ac-1",
                    "source": "acceptance_spec",
                    "title": "Greeting returns hello olympus",
                    "status": "passed",
                    "evidence_ref": str(evidence_file.resolve()),
                    "observed": "1 passed",
                }
            ],
            "findings": [],
            "artifact_paths": [str(evidence_file.resolve())],
            "unverified_dependencies": [],
        }
        return TurnOutcome(
            completed=True,
            stop_reason="end_turn",
            final_content=f"```json\n{json.dumps(receipt_json)}\n```",
            steps_taken=1,
            total_input_tokens=90,
            total_output_tokens=50,
            driver_name="verifier_ext",
        )

    verifier_driver = _RecordingDriver("verifier_ext", _verifier_handler)
    registry = DriverRegistry(
        factories={
            "builder_ext": lambda: builder_driver,
            "verifier_ext": lambda: verifier_driver,
        }
    )
    exec_drivers = ExecutionDriversConfig(
        stage_driver="builder_ext",
        worker_driver="builder_ext",
        reviewer_driver="verifier_ext",
    )

    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        execution_drivers=exec_drivers,
        driver_registry=registry,
        project_slug="blacknote-demo",
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
        olympus_home=olympus_home,
    )
    orch.holdout_vault.ensure_layout()
    orch.holdout_vault.save_launch_card(
        LaunchCard(
            project_slug=orch.project_slug,
            app_kind="cli",
            require_os_holdout_isolation_for_full=False,
        )
    )

    thread_id = "hermes-post-pass-thread"
    toolkit = HermesToolkit(
        store=store,
        catalog={},
        run_dispatcher=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unused")),
        workspace_root=repo,
        thread_id=thread_id,
        worker_orchestrator=orch,
    )

    try:
        # 1. Normal builder worker + promote
        spawn_out = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "Update greeting",
                    "prompt": "Change greet() to return 'hello olympus'.",
                    "worker_role": "builder",
                    "write_scope": ["app.py"],
                },
            )
        )
        worker_id = spawn_out["worker_id"]
        run_id = spawn_out["run_id"]
        orch.check_workers(thread_id=thread_id, wait=True, wait_timeout_s=10)
        promo = orch.promote_worker_changes(worker_id)
        assert promo.promoted is True

        # 2. Independent verification returns PASS with clear top-level summary + artifact_paths
        verify_out = json.loads(
            toolkit.execute(
                "run_independent_verification",
                {"driver": "verifier_ext"},
            )
        )
        assert verify_out["verdict"] == "pass"
        assert verify_out["verification_complete"] is True
        assert verify_out["needs_rework"] is False
        assert verify_out["receipt_summary"] == "All acceptance checks passed cleanly."
        assert verify_out["receipt_path"]
        assert verify_out["receipt_hash"]
        assert verify_out["artifact_paths"] == verify_out["receipt"]["artifact_paths"]
        assert len(verify_out["artifact_paths"]) == 1

        workers_before = store.list_hermes_workers(thread_id=thread_id)
        assert len(workers_before) == 1

        # 3a. Redundant read-only inspect worker targeting masked verification/receipts is deflected
        masked_inspect = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "Inspect verification receipts",
                    "prompt": f"Read {orch.holdout_vault.receipts_dir} to verify Argus output.",
                    "worker_role": "explorer",
                    "workspace_isolation": "shared",
                    "read_only": True,
                },
            )
        )
        assert masked_inspect["skipped"] is True
        assert masked_inspect["spawned"] is False
        assert masked_inspect["reason"] == "masked_verification_receipts"
        assert masked_inspect["latest_verification"]["verdict"] == "pass"
        assert (
            masked_inspect["latest_verification"]["receipt_summary"]
            == "All acceptance checks passed cleanly."
        )
        assert (
            masked_inspect["latest_verification"]["artifact_paths"]
            == verify_out["artifact_paths"]
        )

        # 3b. Even an ops worker with empty write_scope targeting verification/receipts is deflected
        ops_masked = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "List host receipts",
                    "prompt": "Run ls on verification/receipts to inspect evidence files.",
                    "worker_role": "ops",
                    "workspace_isolation": "shared",
                    "read_only": False,
                    "write_scope": [],
                },
            )
        )
        assert ops_masked["skipped"] is True
        assert ops_masked["spawned"] is False
        assert ops_masked["reason"] == "masked_verification_receipts"

        # 3c. Post-PASS read-only worker re-checking Argus/receipts without literal path
        post_pass_recheck = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "Double-check Argus receipt",
                    "prompt": (
                        "Inspect the Argus verification receipt and artifacts before closing."
                    ),
                    "worker_role": "explorer",
                    "workspace_isolation": "shared",
                    "read_only": True,
                },
            )
        )
        assert post_pass_recheck["skipped"] is True
        assert post_pass_recheck["spawned"] is False
        assert post_pass_recheck["reason"] == "redundant_post_pass_inspect"

        # Zero extra WorkerRecords were persisted
        assert len(store.list_hermes_workers(thread_id=thread_id)) == 1

        # 4. L2 dynamic execution graph has NO spurious post-PASS worker / Fix Wave or fence node
        snapshot = build_run_projection(store, repo, run_id)
        graph = snapshot["dynamic_execution_graph"]
        assert graph is not None
        assert graph["latest_verdict"] == "pass"
        worker_nodes = [n for n in graph["nodes"] if n["kind"] == "worker"]
        argus_nodes = [n for n in graph["nodes"] if n["kind"] == "argus"]
        fence_nodes = [n for n in graph["nodes"] if n["node_id"].startswith("fence:")]
        assert len(worker_nodes) == 1
        assert len(argus_nodes) == 1
        assert argus_nodes[0]["verdict"] == "pass"
        assert fence_nodes == []

        # 5. Negative control: a legitimate follow-up mutating builder worker is NOT blocked
        followup = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "Add farewell helper",
                    "prompt": "Add a farewell() function to app.py.",
                    "worker_role": "builder",
                    "write_scope": ["app.py"],
                },
            )
        )
        assert "worker_id" in followup
        assert followup.get("skipped") is not True
        orch.check_workers(thread_id=thread_id, wait=True, wait_timeout_s=10)
        assert len(store.list_hermes_workers(thread_id=thread_id)) == 2
    finally:
        orch.shutdown()


def test_sse_streams_exit_cleanly_on_lifespan_shutdown_under_one_second(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    store = RunStore(root / ".olympus" / "olympus.db")
    run_id = store.create_run(title="SSE Shutdown Run")
    store.set_run_status(run_id, RunStatus.RUNNING, actor="supervisor", stage="run")
    app = AriadneApp(store=store, workspace_root=root, olympus_home=tmp_path / "home")
    api = create_fastapi_app(app, reconcile_on_startup=False)

    async def _exercise() -> float:
        async with api.router.lifespan_context(api):
            shutdown_event: asyncio.Event = api.state.shutdown_event
            assert shutdown_event is not None
            assert not shutdown_event.is_set()
            req = _make_fake_request()
            initial = app.get_events_payload(run_id, after_seq=0)
            streams = [
                _sse_stream(
                    app,
                    req,
                    run_id,
                    initial=initial,
                    after_seq=0,
                    once=False,
                    shutdown_event=shutdown_event,
                ),
                _board_sse_stream(
                    app,
                    req,
                    workspace_id=None,
                    once=False,
                    shutdown_event=shutdown_event,
                ),
                _zeus_sse_stream(
                    app,
                    req,
                    once=False,
                    shutdown_event=shutdown_event,
                ),
            ]
            # Read the initial SSE frame from each generator so all 3 are active.
            first_frames = await asyncio.gather(*(anext(gen) for gen in streams))
            assert first_frames[0].startswith("event: state\n")
            assert first_frames[1].startswith("event: board\n")
            assert first_frames[2].startswith("event: zeus\n")

            async def _drain_until_eof(gen: Any) -> list[str]:
                extra: list[str] = []
                async for chunk in gen:
                    extra.append(chunk)
                return extra

            drain_tasks = [asyncio.create_task(_drain_until_eof(gen)) for gen in streams]
            # Let all 3 generators park on shutdown_event.wait().
            await asyncio.sleep(0.05)
            assert all(not task.done() for task in drain_tasks)
            t0 = time.monotonic()

        # Exiting lifespan_context triggered shutdown_event.set(); all streams must end fast.
        await asyncio.wait_for(asyncio.gather(*drain_tasks), timeout=1.0)
        elapsed = time.monotonic() - t0
        assert shutdown_event.is_set()
        return elapsed

    try:
        elapsed_s = asyncio.run(_exercise())
        assert elapsed_s < 0.5, f"SSE streams took too long to exit on shutdown: {elapsed_s:.3f}s"
    finally:
        app.supervisor.shutdown()


def test_live_uvicorn_zeus_sse_stream_exits_fast_on_shutdown(tmp_path: Path) -> None:
    root = tmp_path / "ws-live"
    root.mkdir()
    store = RunStore(root / ".olympus" / "olympus.db")
    app = AriadneApp(store=store, workspace_root=root, olympus_home=tmp_path / "home")
    api = create_fastapi_app(app, reconcile_on_startup=False)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server = uvicorn.Server(
        uvicorn.Config(
            api,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            timeout_graceful_shutdown=DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S,
        )
    )
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    try:
        deadline = time.monotonic() + 10.0
        while not server.started:
            assert time.monotonic() < deadline, "uvicorn server did not start"
            time.sleep(0.02)

        stream_done = threading.Event()
        got_first_event = threading.Event()
        stream_error: list[BaseException] = []

        def _client_reader() -> None:
            try:
                with (
                    httpx.Client(timeout=httpx.Timeout(10.0, read=10.0)) as client,
                    client.stream("GET", f"http://127.0.0.1:{port}/api/zeus/stream") as resp,
                ):
                    assert resp.status_code == 200
                    for line in resp.iter_lines():
                        if line.startswith("event: zeus"):
                            got_first_event.set()
            except BaseException as exc:  # pragma: no cover - surfaced via assertion below
                stream_error.append(exc)
            finally:
                stream_done.set()

        reader_thread = threading.Thread(target=_client_reader, daemon=True)
        reader_thread.start()
        assert got_first_event.wait(timeout=5.0), "did not receive initial zeus SSE event"

        t0 = time.monotonic()
        # Signal shutdown_event thread-safely (mirroring SIGTERM hook) and uvicorn should_exit.
        api.state.trigger_shutdown()
        server.should_exit = True

        assert stream_done.wait(timeout=1.5), "active SSE client did not receive EOF on shutdown"
        server_thread.join(timeout=2.0)
        elapsed = time.monotonic() - t0
        assert not server_thread.is_alive(), "uvicorn server hung during shutdown"
        assert stream_error == []
        assert elapsed < 1.0, f"uvicorn graceful shutdown with active SSE took {elapsed:.3f}s"
    finally:
        server.should_exit = True
        server_thread.join(timeout=5.0)
        app.supervisor.shutdown()


def test_serve_ariadne_and_cli_configure_graceful_shutdown_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = RunStore(tmp_path / "server.db")
    captured: list[dict[str, Any]] = []

    def _fake_uvicorn_run(asgi_app: Any, **kwargs: Any) -> None:
        captured.append({"app": asgi_app, "kwargs": kwargs})

    monkeypatch.setattr("olympus.web.server.uvicorn.run", _fake_uvicorn_run)

    serve_ariadne(
        store=store,
        workspace_root=tmp_path,
        olympus_home=tmp_path / "home",
    )
    assert len(captured) == 1
    assert captured[0]["kwargs"]["timeout_graceful_shutdown"] == DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S
    assert captured[0]["kwargs"]["timeout_graceful_shutdown"] == 5

    cli_captured: list[dict[str, Any]] = []

    def _fake_serve_ariadne(**kwargs: Any) -> None:
        cli_captured.append(kwargs)

    monkeypatch.setattr("olympus.web.server.serve_ariadne", _fake_serve_ariadne)
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "serve",
            "--workspace",
            str(tmp_path),
            "--timeout-graceful-shutdown",
            "8",
        ],
    )
    assert res.exit_code == 0, res.output
    assert len(cli_captured) == 1
    assert cli_captured[0]["timeout_graceful_shutdown"] == 8


@pytest.mark.skipif(not hasattr(signal, "SIGTERM"), reason="SIGTERM unavailable on platform")
def test_serve_ariadne_real_sigterm_exits_cleanly_with_active_sse(tmp_path: Path) -> None:
    """Real SIGTERM against serve_ariadne with an open /api/zeus/stream exits in < 2s."""
    ws = tmp_path / "sigterm-ws"
    ws.mkdir()
    olympus_home = tmp_path / "sigterm-home"
    db_path = ws / ".olympus" / "olympus.db"

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    code = (
        "from pathlib import Path; "
        "from olympus.core.store import RunStore; "
        "from olympus.web.server import serve_ariadne; "
        f"serve_ariadne(store=RunStore(Path({str(db_path)!r})), "
        f"workspace_root=Path({str(ws)!r}), host='127.0.0.1', port={port}, "
        f"seed_demo=False, olympus_home=Path({str(olympus_home)!r}))"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait until /api/zeus/stream accepts connections and emits initial frame.
        # Allow generous cold-import headroom under parallel CI load; the shutdown
        # assertion below measures only SIGTERM-to-exit latency.
        deadline = time.monotonic() + 25.0
        got_first = threading.Event()
        stream_done = threading.Event()

        def _hold_sse() -> None:
            while time.monotonic() < deadline and not got_first.is_set():
                if proc.poll() is not None:
                    break
                try:
                    with (
                        httpx.Client(timeout=httpx.Timeout(10.0, connect=2.0, read=20.0)) as client,
                        client.stream("GET", f"http://127.0.0.1:{port}/api/zeus/stream") as resp,
                    ):
                        if resp.status_code != 200:
                            time.sleep(0.05)
                            continue
                        for line in resp.iter_lines():
                            if line.startswith("event: zeus"):
                                got_first.set()
                        break
                except httpx.HTTPError:
                    time.sleep(0.05)
            stream_done.set()

        reader = threading.Thread(target=_hold_sse, daemon=True)
        reader.start()
        if not got_first.wait(timeout=25.0):
            proc.kill()
            out, err = proc.communicate(timeout=5.0)
            pytest.fail(
                f"serve_ariadne did not emit initial zeus SSE frame (rc={proc.returncode})\n"
                f"stdout={out}\nstderr={err}"
            )

        t0 = time.monotonic()
        os.kill(proc.pid, signal.SIGTERM)
        proc.wait(timeout=3.0)
        elapsed = time.monotonic() - t0
        assert stream_done.wait(timeout=2.0), "SSE stream did not close on SIGTERM"
        assert elapsed < 2.0, f"serve_ariadne took {elapsed:.3f}s to exit on SIGTERM"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)


def test_same_fastapi_app_survives_consecutive_lifespans_across_event_loops(
    tmp_path: Path,
) -> None:
    """Reusing one FastAPI app across two distinct event loops must not raise cross-loop errors."""
    root = tmp_path / "ws-reuse"
    root.mkdir()
    store = RunStore(root / ".olympus" / "olympus.db")
    app = AriadneApp(store=store, workspace_root=root, olympus_home=tmp_path / "home")
    api = create_fastapi_app(app, reconcile_on_startup=False)
    seen_events: list[asyncio.Event] = []

    async def _run_cycle() -> None:
        async with api.router.lifespan_context(api):
            ev = api.state.shutdown_event
            assert isinstance(ev, asyncio.Event)
            assert not ev.is_set()
            seen_events.append(ev)

            # Exercise the actual /api/zeus/stream ASGI route so dynamic lookup is verified.
            transport = httpx.ASGITransport(app=api)
            async with (
                httpx.AsyncClient(
                    transport=transport,
                    base_url="http://testserver",
                ) as client,
                client.stream("GET", "/api/zeus/stream?once=1") as resp,
            ):
                assert resp.status_code == 200
                body = (await resp.aread()).decode("utf-8")
                assert "event: zeus" in body

            # Also park a live SSE generator on this cycle's shutdown_event.
            gen = _zeus_sse_stream(
                app,
                _make_fake_request(),
                once=False,
                shutdown_event=ev,
            )
            first = await anext(gen)
            assert first.startswith("event: zeus\n")
            drain = asyncio.create_task(_drain_async_gen(gen))
            await asyncio.sleep(0.05)
            assert not drain.done()
        await asyncio.wait_for(drain, timeout=1.0)
        assert ev.is_set()

    async def _drain_async_gen(gen: Any) -> None:
        async for _ in gen:
            pass

    try:
        asyncio.run(_run_cycle())
        asyncio.run(_run_cycle())
        assert len(seen_events) == 2
        assert seen_events[0] is not seen_events[1]
        assert seen_events[0].is_set()
        assert seen_events[1].is_set()
    finally:
        app.supervisor.shutdown()


@pytest.mark.skipif(not hasattr(signal, "SIGTERM"), reason="SIGTERM unavailable on platform")
def test_overlapping_non_lifo_lifespans_preserve_active_handlers_and_restore_original(
    tmp_path: Path,
) -> None:
    """Non-LIFO teardown (api1 enter -> api2 enter -> api1 exit -> api2 exit) must not leak."""
    import olympus.web.server as web_server

    root1 = tmp_path / "ws-sig-1"
    root2 = tmp_path / "ws-sig-2"
    root1.mkdir()
    root2.mkdir()
    store1 = RunStore(root1 / ".olympus" / "olympus.db")
    store2 = RunStore(root2 / ".olympus" / "olympus.db")
    app1 = AriadneApp(store=store1, workspace_root=root1, olympus_home=tmp_path / "home1")
    app2 = AriadneApp(store=store2, workspace_root=root2, olympus_home=tmp_path / "home2")
    api1 = create_fastapi_app(app1, reconcile_on_startup=False)
    api2 = create_fastapi_app(app2, reconcile_on_startup=False)

    orig_calls: list[int] = []

    def _sentinel_sigterm(signum: int, _frame: Any) -> None:
        orig_calls.append(signum)

    saved_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, _sentinel_sigterm)

    async def _exercise_non_lifo() -> None:
        cm1 = api1.router.lifespan_context(api1)
        cm2 = api2.router.lifespan_context(api2)
        await cm1.__aenter__()
        assert signal.getsignal(signal.SIGTERM) is web_server._dispatch_registered_shutdown_signal
        assert len(web_server._SHUTDOWN_CALLBACKS) == 1

        await cm2.__aenter__()
        assert signal.getsignal(signal.SIGTERM) is web_server._dispatch_registered_shutdown_signal
        assert len(web_server._SHUTDOWN_CALLBACKS) == 2

        # Exit api1 FIRST (non-LIFO): api2 must keep its active shutdown callback.
        await cm1.__aexit__(None, None, None)
        assert api1.state.shutdown_event.is_set()
        assert not api2.state.shutdown_event.is_set()
        assert signal.getsignal(signal.SIGTERM) is web_server._dispatch_registered_shutdown_signal
        assert len(web_server._SHUTDOWN_CALLBACKS) == 1

        # Simulate SIGTERM while api2 is still active: api2 wakes and sentinel chains.
        current_handler = signal.getsignal(signal.SIGTERM)
        assert callable(current_handler)
        current_handler(signal.SIGTERM, None)
        await asyncio.sleep(0)
        assert api2.state.shutdown_event.is_set()
        assert orig_calls == [int(signal.SIGTERM)]

        # Exit api2 LAST: original sentinel handler is restored cleanly with zero leaks.
        await cm2.__aexit__(None, None, None)
        assert signal.getsignal(signal.SIGTERM) is _sentinel_sigterm
        assert not web_server._SHUTDOWN_CALLBACKS
        assert not web_server._ORIGINAL_SIGNAL_HANDLERS

    try:
        asyncio.run(_exercise_non_lifo())
    finally:
        signal.signal(signal.SIGTERM, saved_sigterm)
        app1.supervisor.shutdown()
        app2.supervisor.shutdown()


def test_guardrail_exempts_pre_pass_and_in_repo_paths_and_resets_on_writable_ops(
    tmp_path: Path,
) -> None:
    """Verify no false-positive deflection pre-PASS, for in-repo paths, or after writable ops."""
    repo = _init_git_repo(tmp_path / "biz-repo")
    # Create genuine in-repo files including a business 'verification/receipts' module.
    (repo / "verification" / "receipts").mkdir(parents=True)
    (repo / "verification" / "receipts" / "parser.py").write_text(
        "def parse_order_receipt(raw: str) -> str:\n    return raw.strip()\n",
        encoding="utf-8",
    )
    (repo / "billing.py").write_text("TOTAL = 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add business receipts"], cwd=repo, check=True)

    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")
    worker_driver = _RecordingDriver(
        "worker_ext",
        lambda _req: TurnOutcome(
            completed=True,
            stop_reason="end_turn",
            final_content="Done.",
            steps_taken=1,
            total_input_tokens=40,
            total_output_tokens=20,
            driver_name="worker_ext",
        ),
    )

    def _verifier_pass(req: DriverTurnRequest) -> TurnOutcome:
        marker = "--- Verification Context (JSON) ---\n"
        end_marker = "\n\n--- Required Final Output JSON Shape ---"
        ctx = json.loads(req.user_prompt.split(marker, 1)[1].split(end_marker, 1)[0])
        art_dir = Path(ctx["artifacts_dir"])
        art_dir.mkdir(parents=True, exist_ok=True)
        ev = art_dir / "check.log"
        ev.write_text("ok\n", encoding="utf-8")
        payload = {
            "summary": "Verified cleanly.",
            "items": [
                {
                    "item_id": "ac-1",
                    "source": "acceptance_spec",
                    "title": "Parser works",
                    "status": "passed",
                    "evidence_ref": str(ev.resolve()),
                    "observed": "ok",
                }
            ],
            "findings": [],
            "artifact_paths": [str(ev.resolve())],
            "unverified_dependencies": [],
        }
        return TurnOutcome(
            completed=True,
            stop_reason="end_turn",
            final_content=f"```json\n{json.dumps(payload)}\n```",
            steps_taken=1,
            total_input_tokens=40,
            total_output_tokens=20,
            driver_name="verifier_ext",
        )

    verifier_driver = _RecordingDriver("verifier_ext", _verifier_pass)
    registry = DriverRegistry(
        factories={
            "worker_ext": lambda: worker_driver,
            "verifier_ext": lambda: verifier_driver,
        }
    )
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        execution_drivers=ExecutionDriversConfig(
            stage_driver="worker_ext",
            worker_driver="worker_ext",
            reviewer_driver="verifier_ext",
        ),
        driver_registry=registry,
        project_slug="biz-repo",
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
        olympus_home=olympus_home,
    )
    orch.holdout_vault.ensure_layout()
    orch.holdout_vault.save_launch_card(
        LaunchCard(
            project_slug=orch.project_slug,
            app_kind="cli",
            require_os_holdout_isolation_for_full=False,
        )
    )
    thread_id = "hermes-p1-regression-thread"
    toolkit = HermesToolkit(
        store=store,
        catalog={},
        run_dispatcher=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unused")),
        workspace_root=repo,
        thread_id=thread_id,
        worker_orchestrator=orch,
    )

    try:
        # (a) Before PASS: mentioning verification/receipts in-repo source is NEVER deflected.
        pre_pass = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "Inspect verification/receipts parser",
                    "prompt": "Read verification/receipts/parser.py to understand parsing.",
                    "worker_role": "explorer",
                    "workspace_isolation": "shared",
                    "read_only": True,
                },
            )
        )
        assert "worker_id" in pre_pass
        assert pre_pass.get("skipped") is not True
        orch.check_workers(thread_id=thread_id, wait=True, wait_timeout_s=10)

        # Run Argus independent verification -> PASS
        verify_out = json.loads(
            toolkit.execute("run_independent_verification", {"driver": "verifier_ext"})
        )
        assert verify_out["verdict"] == "pass"
        assert toolkit._last_passed_verification is not None

        # (b1) Post-PASS: genuine in-repo file/dir (even named verification/receipts) is EXEMPT.
        in_repo_after_pass = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "Inspect business parser",
                    "prompt": "Read verification/receipts/parser.py for edge cases.",
                    "worker_role": "explorer",
                    "workspace_isolation": "shared",
                    "read_only": True,
                },
            )
        )
        assert "worker_id" in in_repo_after_pass
        assert in_repo_after_pass.get("skipped") is not True
        orch.check_workers(thread_id=thread_id, wait=True, wait_timeout_s=10)

        # (b2) Post-PASS: broad business words like 'receipt' / '收据' / '复核' are NOT deflected.
        biz_words = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "复核订单收据金额",
                    "prompt": "Inspect order receipt totals in billing module.",
                    "worker_role": "explorer",
                    "workspace_isolation": "shared",
                    "read_only": True,
                },
            )
        )
        assert "worker_id" in biz_words
        assert biz_words.get("skipped") is not True
        orch.check_workers(thread_id=thread_id, wait=True, wait_timeout_s=10)

        # (b3) Post-PASS: explicit literal host vault path IS still deflected!
        host_vault_hit = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "Inspect host vault receipts",
                    "prompt": f"Read {orch.holdout_vault.receipts_dir} to verify Argus output.",
                    "worker_role": "explorer",
                    "workspace_isolation": "shared",
                    "read_only": True,
                },
            )
        )
        assert host_vault_hit["skipped"] is True
        assert host_vault_hit["reason"] == "masked_verification_receipts"

        # (c) Writable ops worker (not read_only) succeeds AND resets _last_passed_verification.
        ops_write = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "Run post-delivery git commit",
                    "prompt": "Run git status and commit billing.py changes.",
                    "worker_role": "ops",
                    "workspace_isolation": "shared",
                    "read_only": False,
                    "write_scope": [],
                },
            )
        )
        assert "worker_id" in ops_write
        assert ops_write.get("skipped") is not True
        assert toolkit._last_passed_verification is None
        orch.check_workers(thread_id=thread_id, wait=True, wait_timeout_s=10)

        # After writable ops reset, a subsequent explorer is no longer treated as stale post-PASS.
        post_ops = json.loads(
            toolkit.execute(
                "spawn_worker",
                {
                    "title": "Check Argus holdout fixture docs",
                    "prompt": "Inspect Argus integration notes before next feature.",
                    "worker_role": "explorer",
                    "workspace_isolation": "shared",
                    "read_only": True,
                },
            )
        )
        assert "worker_id" in post_ops
        assert post_ops.get("skipped") is not True
        orch.check_workers(thread_id=thread_id, wait=True, wait_timeout_s=10)
    finally:
        orch.shutdown()

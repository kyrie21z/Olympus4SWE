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
        shutdown_event: asyncio.Event = api.state.shutdown_event
        async with api.router.lifespan_context(api):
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


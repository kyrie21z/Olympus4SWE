"""Offline ZCodeDriver protocol tests against a deterministic fake CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest

from olympus.core.contracts import BudgetPolicy, RunMode
from olympus.core.store import RunStore
from olympus.harness import zcode
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    default_driver_factories,
    resolve_driver_spec,
)
from olympus.harness.zcode import (
    ZCodeDriver,
    ZCodeNotAvailableError,
    _reset_zcode_availability_cache,
    _safe_argv,
    zcode_available,
)

_FAKE_ZCODE_SOURCE = r'''
"""Deterministic fake ZCode CLI for offline Olympus unit tests."""
from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import time


def _emit(record):
    sys.stdout.write(json.dumps(record, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _leak_text():
    path = os.environ.get("FAKE_ZCODE_LEAK_FILE")
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _usage(tin=150, tout=35, *, cache_read=70, cache_write=10, reasoning=5, calls=1):
    return {
        "source": "provider",
        "modelRequestCount": calls,
        "inputTokens": tin,
        "outputTokens": tout,
        "totalTokens": tin + tout,
        "cacheReadTokens": cache_read,
        "cacheWriteTokens": cache_write,
        "reasoningTokens": reasoning,
        "webFetchRequests": 0,
        "webSearchRequests": 0,
    }


def _happy_events(session_id="sess_1", response="Final answer OK", usage=None):
    return [
        {"type": "session.created", "sessionId": session_id, "traceId": "trace_1", "payload": {}},
        {"type": "turn.started", "sessionId": session_id, "payload": {}},
        {
            "type": "model.streaming",
            "sessionId": session_id,
            "payload": {"kind": "text_delta", "delta": "Checking "},
        },
        {
            "type": "model.streaming",
            "sessionId": session_id,
            "payload": {"kind": "text_delta", "delta": "file..."},
        },
        {
            "type": "tool.updated",
            "sessionId": session_id,
            "payload": {
                "kind": "scheduled",
                "toolCallId": "call_1",
                "toolName": "Read",
                "input": {"path": "README.md"},
            },
        },
        {
            "type": "tool.updated",
            "sessionId": session_id,
            "payload": {"kind": "started", "toolCallId": "call_1", "toolName": "Read"},
        },
        {
            "type": "tool.updated",
            "sessionId": session_id,
            "payload": {
                "kind": "result",
                "toolCallId": "call_1",
                "result": {"success": True, "content": "hello world"},
                "duration": 12,
            },
        },
        {
            "type": "turn.completed",
            "sessionId": session_id,
            "payload": {"resultType": "success", "response": response},
        },
        {
            "type": "result",
            "sessionId": session_id,
            "traceId": "trace_1",
            "turnId": "turn_1",
            "response": response,
            "usage": usage if usage is not None else _usage(),
            "eventCount": 8,
            "projection": {"status": "idle", "turnCount": 1},
        },
    ]


def _tool_payload(kind, tool, call_id, **extra):
    payload = {"kind": kind, "toolCallId": call_id, "toolName": tool}
    payload.update(extra)
    return {"type": "tool.updated", "sessionId": "sess_deny", "payload": payload}


def main():
    argv = sys.argv[1:]
    if "--help" in argv:
        if os.environ.get("FAKE_ZCODE_NO_STRUCTURED_HELP") == "1":
            sys.stdout.write("Usage: zcode [options]\n")
        elif os.environ.get("FAKE_ZCODE_JSON_ONLY_HELP") == "1":
            sys.stdout.write(
                "Usage: zcode [options]\n"
                "  -p, --prompt <text>\n"
                "  --cwd <path>\n"
                "  --mode <mode>\n"
                "  --json\n"
                "  --resume <sessionId>\n"
            )
        else:
            sys.stdout.write(
                "Usage: zcode [options]\n"
                "  -p, --prompt <text>\n"
                "  --cwd <path>\n"
                "  --mode <mode>\n"
                "  --json\n"
                "  --output-format text|json|stream-json\n"
                "  --resume <sessionId>\n"
                "  --no-color\n"
            )
        return 0

    home = os.environ.get("HOME", "")
    config_path = os.path.join(home, ".zcode", "cli", "config.json")
    config_content = None
    config_mode = None
    if os.path.isfile(config_path):
        with open(config_path, encoding="utf-8") as handle:
            config_content = json.load(handle)
        config_mode = stat.S_IMODE(os.stat(config_path).st_mode)
    capture_path = os.environ.get("FAKE_ZCODE_CAPTURE_PATH")
    if capture_path:
        secret_keys = sorted(
            key
            for key in os.environ
            if any(token in key.upper() for token in ("SECRET", "API_KEY", "TOKEN"))
        )
        with open(capture_path, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "argv": argv,
                    "cwd": os.getcwd(),
                    "env": {
                        "HOME": os.environ.get("HOME"),
                        "USERPROFILE": os.environ.get("USERPROFILE"),
                        "ZCODE_DATA_BASE_DIR": os.environ.get("ZCODE_DATA_BASE_DIR"),
                        "ZCODE_STORAGE_DIR": os.environ.get("ZCODE_STORAGE_DIR"),
                        "XDG_CONFIG_HOME": os.environ.get("XDG_CONFIG_HOME"),
                    },
                    "config_path": config_path,
                    "config_exists": os.path.isfile(config_path),
                    "config": config_content,
                    "config_mode": config_mode,
                    "secret_keys": secret_keys,
                    "olympus_zcode_bin_present": "OLYMPUS_ZCODE_BIN" in os.environ,
                },
                handle,
            )

    scenario = os.environ.get("FAKE_ZCODE_SCENARIO", "happy")

    if scenario == "happy":
        for record in _happy_events():
            _emit(record)
        return 0

    if scenario == "json_summary_only":
        with open(capture_path, "w", encoding="utf-8") as handle:
            json.dump({"argv": argv}, handle)
        sys.stdout.write(
            json.dumps(
                {
                    "sessionId": "sess_json",
                    "response": "JSON only answer",
                    "usage": _usage(cache_read=0, cache_write=0, reasoning=0),
                    "projection": {"status": "idle", "turnCount": 1},
                }
            )
            + "\n"
        )
        return 0

    if scenario == "permission_denied":
        _emit({"type": "turn.started", "sessionId": "sess_deny", "payload": {}})
        _emit(_tool_payload("started", "Edit", "call_deny"))
        _emit(
            _tool_payload(
                "result",
                "Edit",
                "call_deny",
                result={
                    "success": False,
                    "content": "Permission denied: Edit",
                    "error": {"type": "permission", "message": "Permission denied: Edit"},
                },
                duration=3,
            )
        )
        _emit(
            {
                "type": "turn.completed",
                "sessionId": "sess_deny",
                "payload": {"resultType": "success", "response": "Blocked by policy."},
            }
        )
        _emit(
            {
                "type": "result",
                "sessionId": "sess_deny",
                "response": "Blocked by policy.",
                "usage": _usage(cache_read=0, cache_write=0, reasoning=0),
            }
        )
        return 0

    if scenario == "budget_and_steps":
        _emit({"type": "turn.started", "sessionId": "sess_big", "payload": {}})
        _emit(
            {
                "type": "result",
                "sessionId": "sess_big",
                "response": "Too expensive",
                "usage": _usage(tin=500, tout=10, cache_read=0, cache_write=0, calls=2),
            }
        )
        return 0

    if scenario == "hang_with_grandchild":
        grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        pid_file = os.environ.get("FAKE_ZCODE_GRANDCHILD_PID_FILE")
        if pid_file:
            with open(pid_file, "w", encoding="utf-8") as handle:
                handle.write(str(grandchild.pid))
        _emit({"type": "turn.started", "sessionId": "sess_hang", "payload": {}})
        if os.name != "nt":
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(60)
        return 0

    if scenario == "error_result":
        leak = _leak_text()
        _emit({"type": "turn.started", "sessionId": "sess_err", "payload": {}})
        _emit(
            {
                "type": "turn.failed",
                "sessionId": "sess_err",
                "payload": {
                    "error": {"type": "provider_error", "message": "Model failed " + leak}
                },
            }
        )
        return 1

    if scenario == "stderr_fail":
        leak = _leak_text()
        sys.stderr.write("fatal crash leaking " + leak + "\n")
        sys.stderr.flush()
        return 2

    if scenario == "noisy_then_ok":
        sys.stdout.write("not json\n")
        sys.stdout.flush()
        for record in _happy_events(session_id="sess_noise", response="Recovered"):
            _emit(record)
        return 0

    if scenario == "multi_turn_started":
        for index in range(4):
            _emit({"type": "turn.started", "sessionId": "sess_loop", "payload": {}})
            _emit(
                {
                    "type": "model.streaming",
                    "sessionId": "sess_loop",
                    "payload": {"kind": "text_delta", "delta": "step%d " % index},
                }
            )
            time.sleep(0.2)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _install_fake_zcode(tmp_path: Path, name: str = "fake-zcode") -> Path:
    script = tmp_path / f"{name}.py"
    script.write_text(f"#!{sys.executable}\n{_FAKE_ZCODE_SOURCE}", encoding="utf-8")
    _reset_zcode_availability_cache()
    if os.name == "nt":
        wrapper = tmp_path / f"{name}.cmd"
        wrapper.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
        return wrapper
    script.chmod(0o755)
    return script


def _new_store_and_run(
    tmp_path: Path,
    *,
    max_tokens: int | None = None,
    max_llm_calls: int | None = None,
) -> tuple[RunStore, str]:
    store = RunStore(tmp_path / "olympus.db")
    policy_kwargs: dict[str, Any] = {}
    if max_tokens is not None:
        policy_kwargs["max_total_tokens"] = max_tokens
    if max_llm_calls is not None:
        policy_kwargs["max_llm_calls"] = max_llm_calls
    run_id = store.create_run(
        title="zcode test goal",
        mode=RunMode.SIMULATION,
        budget_policy=BudgetPolicy(**policy_kwargs),
    )
    return store, run_id


def _request(workspace: Path, **overrides: Any) -> DriverTurnRequest:
    values: dict[str, Any] = {
        "workspace_path": workspace,
        "env_root": workspace,
        "system_prompt": "",
        "user_prompt": "do work",
        "actor": "hephaestus",
        "task_id": "T1",
    }
    values.update(overrides)
    return DriverTurnRequest(**values)


class _StubExternalProvider:
    model_name = "demo-model"
    provider_name = "demo"
    supports_external_driver = True


def _wait_for(condition: Any, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("condition was not met before the timeout")


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            check=False,
        )
        output = (result.stdout or b"").decode("mbcs", errors="replace")
        return str(pid) in output
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_zcode_driver_streams_events_usage_receipt_and_isolates_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = _install_fake_zcode(tmp_path)
    capture_path = tmp_path / "capture.json"
    trace_path = tmp_path / "trace.jsonl"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    secret = "sk-zcode-secret-abcdef123456"
    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "happy")
    monkeypatch.setenv("FAKE_ZCODE_CAPTURE_PATH", str(capture_path))
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    monkeypatch.setenv("ZCODE_API_KEY", secret)
    monkeypatch.setenv("ZCODE_DATA_BASE_DIR", str(tmp_path / "host-zcode-data"))
    monkeypatch.setenv("HOME", str(tmp_path / "host-home"))

    store, run_id = _new_store_and_run(tmp_path)
    events: list[tuple[str, dict[str, Any]]] = []
    handles: list[ActiveTurnHandle] = []

    driver = ZCodeDriver(binary=str(fake_bin), store=store, run_id=run_id)
    outcome = driver.run_turn(
        _request(
            workspace,
            system_prompt="You are Hephaestus.",
            user_prompt="--implement feature safely",
            model="glm-5",
            write_scope=["src/app.py"],
            trace_path=trace_path,
        ),
        on_event=lambda kind, payload: events.append((kind, payload)),
        on_handle=handles.append,
    )

    assert outcome.completed is True
    assert outcome.stop_reason == "final_response"
    assert outcome.final_content == "Final answer OK"
    assert outcome.steps_taken == 1
    assert outcome.total_input_tokens == 70
    assert outcome.total_output_tokens == 35
    assert outcome.total_cache_read_tokens == 70
    assert outcome.total_cache_write_tokens == 10
    assert outcome.total_reasoning_tokens == 5
    assert outcome.driver_name == "zcode"

    assert len(handles) == 1
    assert handles[0].supports_steer is False
    assert handles[0].steer("try harder", source="user") is False

    kinds = [kind for kind, _ in events]
    assert "agent.tool_started" in kinds
    assert "agent.tool_finished" in kinds
    assert kinds.count("text_delta") == 2
    assert kinds.count("llm") == 1
    assert kinds[-1] == "receipt"

    text_delta = next(payload for kind, payload in events if kind == "text_delta")
    assert text_delta == {"text": "Checking ", "replace": False}
    tool_finished = next(payload for kind, payload in events if kind == "agent.tool_finished")
    assert tool_finished["tool"] == "Read"
    assert tool_finished["status"] == "ok"
    assert tool_finished["duration_ms"] == 12
    assert tool_finished["error_signature"] == ""

    ledger = store.get_run(run_id)["budget_ledger"]
    assert ledger.input_tokens == 70
    assert ledger.output_tokens == 35
    assert ledger.cache_read_tokens == 70
    assert ledger.cache_write_tokens == 10
    assert ledger.reasoning_tokens == 5
    assert ledger.total_tokens == 185
    assert ledger.llm_calls_used == 1

    receipt_events = [e for e in store.list_events(run_id) if e.event_type == "turn.receipt"]
    assert len(receipt_events) == 1
    assert receipt_events[0].payload["llm"]["calls"] == 1
    assert receipt_events[0].payload["llm"]["total_tokens"] == 185
    receipt_tools = receipt_events[0].payload["tools"]
    assert len(receipt_tools) == 1
    assert receipt_tools[0]["tool"] == "Read"
    assert receipt_tools[0]["status"] == "ok"

    captured = json.loads(capture_path.read_text(encoding="utf-8"))
    assert captured["cwd"] == str(workspace.resolve())
    assert captured["secret_keys"] == []
    assert captured["olympus_zcode_bin_present"] is False
    assert captured["config_exists"] is True
    assert captured["config"] == zcode._ISOLATED_CONFIG
    if os.name != "nt":
        assert captured["config_mode"] is not None
        assert captured["config_mode"] & 0o077 == 0
    home = Path(captured["env"]["HOME"] or "")
    assert str(home) not in {str(tmp_path / "host-home"), str(tmp_path / "host-zcode-data")}
    assert captured["env"]["USERPROFILE"] == captured["env"]["ZCODE_DATA_BASE_DIR"]
    assert captured["env"]["HOME"] == captured["env"]["ZCODE_DATA_BASE_DIR"]
    assert not home.exists()

    argv = captured["argv"]
    assert argv[argv.index("--prompt") + 1] == (
        "You are Hephaestus. --implement feature safely"
    )
    assert argv[argv.index("--cwd") + 1] == str(workspace.resolve())
    assert argv[argv.index("--mode") + 1] == "yolo"
    assert "--json" in argv
    assert "--output-format" in argv
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--no-color" in argv
    assert "--model" not in argv
    assert "--disallowed-tools" in argv

    trace_text = trace_path.read_text(encoding="utf-8")
    assert secret not in trace_text
    assert "You are Hephaestus." not in trace_text
    assert "--implement feature safely" not in trace_text
    trace_records = [json.loads(line) for line in trace_text.splitlines()]
    spawn_record = next(r for r in trace_records if r["event"] == "zcode.spawn")
    assert spawn_record["argv"][spawn_record["argv"].index("--prompt") + 1].startswith(
        "<prompt: "
    )
    assert _safe_argv(["zcode", "--prompt", "secret", "--mode", "yolo"]) == [
        "--prompt",
        "<prompt: 6 chars>",
        "--mode",
        "yolo",
    ]


def test_zcode_driver_permissions_read_only_and_disabled_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = _install_fake_zcode(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    events: list[tuple[str, dict[str, Any]]] = []

    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "permission_denied")
    outcome = ZCodeDriver(binary=str(fake_bin)).run_turn(
        _request(workspace, user_prompt="try edit"),
        on_event=lambda kind, payload: events.append((kind, payload)),
    )
    assert outcome.completed is True
    assert outcome.receipt["tools"] == [{"tool": "Edit", "status": "denied", "duration_ms": 0}]
    finished = next(payload for kind, payload in events if kind == "agent.tool_finished")
    assert finished["status"] == "error"
    assert finished["error_signature"] != ""

    read_capture = tmp_path / "readonly.json"
    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "happy")
    monkeypatch.setenv("FAKE_ZCODE_CAPTURE_PATH", str(read_capture))
    read_outcome = ZCodeDriver(binary=str(fake_bin)).run_turn(
        _request(workspace, read_only=True)
    )
    assert read_outcome.completed is True
    read_argv = json.loads(read_capture.read_text(encoding="utf-8"))["argv"]
    assert read_argv[read_argv.index("--mode") + 1] == "plan"
    read_disallowed = read_argv[read_argv.index("--disallowed-tools") + 1]
    assert "Write" in read_disallowed
    assert "Bash" in read_disallowed

    no_tool_capture = tmp_path / "notools.json"
    monkeypatch.setenv("FAKE_ZCODE_CAPTURE_PATH", str(no_tool_capture))
    no_tool_outcome = ZCodeDriver(binary=str(fake_bin)).run_turn(
        _request(workspace, disable_tools=True)
    )
    assert no_tool_outcome.completed is True
    no_tool_argv = json.loads(no_tool_capture.read_text(encoding="utf-8"))["argv"]
    assert no_tool_argv[no_tool_argv.index("--mode") + 1] == "plan"
    no_tool_disallowed = no_tool_argv[no_tool_argv.index("--disallowed-tools") + 1]
    assert "Read" in no_tool_disallowed
    assert "Bash" in no_tool_disallowed


def test_zcode_driver_accepts_single_json_object_and_json_only_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = _install_fake_zcode(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("FAKE_ZCODE_JSON_ONLY_HELP", "1")
    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "json_summary_only")
    monkeypatch.setenv("FAKE_ZCODE_CAPTURE_PATH", str(capture))
    events: list[tuple[str, dict[str, Any]]] = []

    outcome = ZCodeDriver(binary=str(fake_bin)).run_turn(
        _request(workspace, user_prompt="one-shot"),
        on_event=lambda kind, payload: events.append((kind, payload)),
    )
    assert outcome.completed is True
    assert outcome.final_content == "JSON only answer"
    assert [kind for kind, _ in events] == ["llm", "receipt"]
    argv = json.loads(capture.read_text(encoding="utf-8"))["argv"]
    assert "--json" in argv
    assert "--output-format" not in argv


def test_zcode_driver_budget_and_max_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = _install_fake_zcode(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    store, run_id = _new_store_and_run(tmp_path, max_tokens=500)
    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "budget_and_steps")
    budget_outcome = ZCodeDriver(binary=str(fake_bin), store=store, run_id=run_id).run_turn(
        _request(workspace, user_prompt="loop")
    )
    assert budget_outcome.completed is False
    assert budget_outcome.stop_reason.startswith("budget_exhausted:")
    ledger = store.get_run(run_id)["budget_ledger"]
    assert ledger.llm_calls_used == 2
    assert ledger.total_tokens == 510

    step_outcome = ZCodeDriver(binary=str(fake_bin)).run_turn(
        _request(workspace, user_prompt="loop", max_steps=1)
    )
    assert step_outcome.completed is False
    assert step_outcome.stop_reason == "max_steps_exceeded"

    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "multi_turn_started")
    cancel_driver = ZCodeDriver(
        binary=str(fake_bin), term_grace_seconds=0.2, cancel_grace_seconds=0.5
    )
    cancelled = cancel_driver.run_turn(
        _request(workspace, user_prompt="loop", max_steps=2)
    )
    assert cancelled.completed is False
    assert cancelled.stop_reason == "max_steps_exceeded"


def test_zcode_driver_cancel_reclaims_process_group_with_grandchild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = _install_fake_zcode(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    pid_file = tmp_path / "grandchild.pid"
    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "hang_with_grandchild")
    monkeypatch.setenv("FAKE_ZCODE_GRANDCHILD_PID_FILE", str(pid_file))

    driver = ZCodeDriver(
        binary=str(fake_bin), term_grace_seconds=0.2, cancel_grace_seconds=0.5
    )
    handle_ready = Event()
    captured_handle: list[ActiveTurnHandle] = []

    def on_handle(handle: ActiveTurnHandle) -> None:
        captured_handle.append(handle)
        handle_ready.set()

    def cancel_soon() -> None:
        handle_ready.wait(timeout=5.0)
        deadline = time.monotonic() + 5.0
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        captured_handle[0].cancel(reason="user_abort")

    started_at = time.monotonic()
    canceller = Thread(target=cancel_soon, daemon=True)
    canceller.start()
    outcome = driver.run_turn(
        _request(workspace, user_prompt="hang"),
        on_handle=on_handle,
    )
    canceller.join(timeout=5.0)
    elapsed = time.monotonic() - started_at

    assert outcome.completed is False
    assert outcome.stop_reason == "cancelled"
    assert elapsed < 5.0
    grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and _pid_alive(grandchild_pid):
        time.sleep(0.05)
    if _pid_alive(grandchild_pid):
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(grandchild_pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        pytest.fail("grandchild process survived cancellation")


def test_zcode_driver_errors_redaction_and_noise_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = _install_fake_zcode(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    secret = "sk-leak-check-zcode-abcdef123456"
    leak_file = tmp_path / "leak.txt"
    leak_file.write_text(secret, encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    monkeypatch.setenv("FAKE_ZCODE_LEAK_FILE", str(leak_file))
    trace = tmp_path / "trace.jsonl"

    driver = ZCodeDriver(binary=str(fake_bin))

    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "error_result")
    err_outcome = driver.run_turn(_request(workspace, user_prompt="fail", trace_path=trace))
    assert err_outcome.completed is False
    assert err_outcome.stop_reason.startswith("zcode_error:")
    assert secret not in err_outcome.stop_reason
    assert "***" in err_outcome.stop_reason

    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "stderr_fail")
    stderr_outcome = driver.run_turn(
        _request(workspace, user_prompt="crash", trace_path=trace)
    )
    assert stderr_outcome.completed is False
    assert stderr_outcome.stop_reason.startswith("zcode_error:")
    assert secret not in stderr_outcome.stop_reason
    assert "***" in stderr_outcome.stop_reason

    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "noisy_then_ok")
    noisy_outcome = driver.run_turn(
        _request(workspace, user_prompt="noise", trace_path=trace)
    )
    assert noisy_outcome.completed is True
    assert noisy_outcome.final_content == "Recovered"
    trace_text = trace.read_text(encoding="utf-8")
    assert secret not in trace_text
    assert "not json" in trace_text


def test_zcode_driver_persists_and_resumes_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = _install_fake_zcode(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    session_dir = tmp_path / "session"
    first_capture = tmp_path / "first.json"
    second_capture = tmp_path / "second.json"
    monkeypatch.setenv("FAKE_ZCODE_SCENARIO", "happy")
    monkeypatch.setenv("FAKE_ZCODE_CAPTURE_PATH", str(first_capture))

    driver = ZCodeDriver(binary=str(fake_bin))
    first = driver.run_turn(
        _request(workspace, session_dir=session_dir, user_prompt="first")
    )
    assert first.completed is True
    assert first.native_session_persisted is True
    assert (session_dir / "session_id.txt").read_text(encoding="utf-8").strip() == "sess_1"
    first_captured = json.loads(first_capture.read_text(encoding="utf-8"))
    assert "--resume" not in first_captured["argv"]
    home = Path(first_captured["env"]["HOME"] or "")
    assert home == session_dir / "zcode_home"
    assert home.is_dir()
    assert (home / ".zcode" / "cli" / "config.json").is_file()

    monkeypatch.setenv("FAKE_ZCODE_CAPTURE_PATH", str(second_capture))
    second = driver.run_turn(
        _request(workspace, session_dir=session_dir, user_prompt="second")
    )
    assert second.completed is True
    assert second.native_session_persisted is True
    second_argv = json.loads(second_capture.read_text(encoding="utf-8"))["argv"]
    assert second_argv[second_argv.index("--resume") + 1] == "sess_1"


def test_zcode_availability_registry_and_auto_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_zcode_availability_cache()
    assert zcode_available(binary="/nonexistent/path/to/zcode") is False
    with pytest.raises(ZCodeNotAvailableError):
        ZCodeDriver(binary="/nonexistent/path/to/zcode")

    fake_bin = _install_fake_zcode(tmp_path, name="zcode-bad-help")
    monkeypatch.setenv("FAKE_ZCODE_NO_STRUCTURED_HELP", "1")
    assert zcode_available(binary=str(fake_bin)) is False

    monkeypatch.delenv("FAKE_ZCODE_NO_STRUCTURED_HELP", raising=False)
    _reset_zcode_availability_cache()
    assert zcode_available(binary=str(fake_bin)) is True

    monkeypatch.setenv("OLYMPUS_ZCODE_BIN", str(fake_bin))
    factories = default_driver_factories(
        store=None,
        run_id=None,
        provider=None,
        execution_drivers=ExecutionDriversConfig(),
    )
    assert "zcode" in factories
    registry = DriverRegistry(factories=factories)
    driver, model = registry.resolve_external("zcode@glm-5")
    assert isinstance(driver, ZCodeDriver)
    assert model == "glm-5"

    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda **_: False)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda **_: False)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda **_: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda **_: True)
    resolved = resolve_driver_spec("auto", provider=_StubExternalProvider())  # type: ignore[arg-type]
    assert resolved == "zcode@demo-model"


def test_zcode_node_bundle_command_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zcode.shutil, "which", lambda name: "node" if name == "node" else None)
    command = zcode._binary_command("/opt/zcode/zcode.cjs")
    assert command == ["node", "/opt/zcode/zcode.cjs"]
    assert zcode._binary_command("/opt/zcode/zcode") == ["/opt/zcode/zcode"]

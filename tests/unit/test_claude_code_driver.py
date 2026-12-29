"""Offline ClaudeCodeDriver protocol, scope-gate, budget, and cancellation tests."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest

from olympus.core.contracts import BudgetPolicy, RunMode
from olympus.core.store import RunStore
from olympus.harness.claude_code import (
    ClaudeCodeDriver,
    ClaudeCodeNotAvailableError,
    _is_safe_session_id,
    _reset_claude_code_availability_cache,
    _safe_argv,
    claude_code_available,
)
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    ExternalDriverUnavailableError,
    default_driver_factories,
    resolve_driver_spec,
)

_FAKE = r"""
import json, os, signal, subprocess, sys, time
from pathlib import Path
argv = sys.argv[1:]
if "--help" in argv:
    print("--output-format text|json" if os.environ.get("FAKE_CC_NO_STREAM") == "1"
          else "--output-format stream-json --bare --verbose --allowedTools --max-turns")
    sys.exit(0)
if cap := os.environ.get("FAKE_CC_CAPTURE"):
    Path(cap).write_text(json.dumps({"argv": argv, "cwd": os.getcwd(), "env": dict(os.environ)}))
scenario = os.environ.get("FAKE_CC_SCENARIO", "happy")
sid = "550e8400-e29b-41d4-a716-446655440000"
def emit(record):
    sys.stdout.write(json.dumps(record) + "\n"); sys.stdout.flush()
def result(**extra):
    emit({"type": "result", "subtype": "success", "is_error": False, "session_id": sid,
          "num_turns": 1, "result": "done", "usage": {"input_tokens": 10, "output_tokens": 5},
          **extra})
if scenario == "happy":
    emit({"type": "system", "subtype": "init", "session_id": sid})
    emit({"type": "assistant", "session_id": sid, "message": {"content": [
        {"type": "text", "text": "Checking..."},
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "README.md"}}]}})
    emit({"type": "user", "session_id": sid, "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1",
         "content": [{"type": "text", "text": "hi"}]}]}})
    emit({"type": "assistant", "session_id": sid, "message": {"content": [
        {"type": "text", "text": "Final answer OK"}]}})
    result(num_turns=1, result="Final answer OK", usage={
        "input_tokens": 120, "output_tokens": 34, "cache_read_input_tokens": 40,
        "cache_creation": {"cache_creation_input_tokens": 7}})
elif scenario == "multi_turn":
    result(num_turns=3, usage={"input_tokens": 30, "output_tokens": 15})
elif scenario == "permission_denied":
    emit({"type": "assistant", "session_id": sid, "message": {"content": [
        {"type": "tool_use", "id": "tp", "name": "Write",
         "input": {"file_path": "allowed.txt", "content": "x"}}]}})
    emit({"type": "user", "session_id": sid, "message": {"content": [
        {"type": "tool_result", "tool_use_id": "tp", "is_error": True,
         "content": "Permission denied: blocked by CLI"}]}})
    result()
elif scenario == "errors_list":
    emit({"type": "result", "subtype": "error_during_execution", "is_error": True,
          "session_id": sid, "errors": [{"message": "quota exceeded"}],
          "usage": {"input_tokens": 1, "output_tokens": 1}})
    sys.exit(1)
elif scenario in ("in_scope", "out_of_scope", "empty_scope", "forbidden_scope"):
    target = {"in_scope": "src/ok.py", "out_of_scope": "outside/leak.py",
              "empty_scope": "src/blocked.py", "forbidden_scope": "src/secret.py"}[scenario]
    emit({"type": "assistant", "session_id": sid, "message": {"content": [
        {"type": "tool_use", "id": "tw", "name": "Write",
         "input": {"file_path": target, "content": "x = 1"}}]}})
    emit({"type": "user", "session_id": sid, "message": {"content": [
        {"type": "tool_result", "tool_use_id": "tw", "content": "ok"}]}})
    result()
elif scenario == "disk_write":
    Path("forbidden.txt").write_text("changed"); result()
elif scenario == "max_turns":
    emit({"type": "result", "subtype": "error_max_turns", "is_error": False, "session_id": sid,
          "terminal_reason": "max_turn_requests", "num_turns": 3, "result": "partial work",
          "usage": {"input_tokens": 50, "output_tokens": 10}})
elif scenario == "loop":
    result(); time.sleep(0.2); result()
elif scenario == "error":
    emit({"type": "result", "subtype": "error_during_execution", "is_error": True,
          "session_id": sid, "result": "auth failed " + os.environ.get("FAKE_CC_SECRET", ""),
          "usage": {"input_tokens": 1, "output_tokens": 1}})
    sys.exit(1)
elif scenario == "stderr":
    sys.stderr.write("fatal " + os.environ.get("FAKE_CC_SECRET", "") + "\n")
    sys.stderr.flush(); sys.exit(2)
elif scenario == "short_env":
    text = "1 4096 no " + os.environ.get("ANTHROPIC_API_KEY", "")
    result(result=text)
elif scenario == "hang":
    if pid_file := os.environ.get("FAKE_CC_GRANDCHILD_PID"):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        Path(pid_file).write_text(str(child.pid))
    try:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    except Exception:
        pass
    time.sleep(60)
"""


@pytest.fixture
def claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "claude_fake.py"
    script.write_text(f"#!{sys.executable}\n" + _FAKE, encoding="utf-8")
    binary = script
    if os.name == "nt":
        binary = tmp_path / "claude.cmd"
        binary.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        script.chmod(0o755)
    monkeypatch.setenv("OLYMPUS_CLAUDE_BIN", str(binary))
    _reset_claude_code_availability_cache()
    yield binary
    _reset_claude_code_availability_cache()


def _request(workspace: Path, **overrides: Any) -> DriverTurnRequest:
    workspace.mkdir(exist_ok=True)
    values: dict[str, Any] = {
        "workspace_path": workspace,
        "env_root": workspace.parent,
        "system_prompt": "",
        "user_prompt": "do the thing",
        "actor": "hephaestus",
    }
    values.update(overrides)
    return DriverTurnRequest(**values)


def _store(tmp_path: Path, **policy: Any) -> tuple[RunStore, str]:
    store = RunStore(tmp_path / "olympus.db")
    run_id = store.create_run(
        title="test", mode=RunMode.SIMULATION, budget_policy=BudgetPolicy(**policy)
    )
    return store, run_id


def test_stream_events_usage_receipt_command_and_state_cleanup(
    claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    capture = tmp_path / "capture.json"
    trace = tmp_path / "trace.jsonl"
    monkeypatch.setenv("FAKE_CC_CAPTURE", str(capture))
    store, run_id = _store(tmp_path)
    events: list[tuple[str, dict[str, Any]]] = []
    handles: list[ActiveTurnHandle] = []
    outcome = ClaudeCodeDriver(store=store, run_id=run_id).run_turn(
        _request(
            workspace,
            system_prompt="You are Hephaestus.",
            user_prompt="--implement feature safely",
            task_id="T1",
            write_scope=["src/**"],
            trace_path=trace,
            model="fake-model",
        ),
        on_event=lambda kind, payload: events.append((kind, payload)),
        on_handle=handles.append,
    )
    assert outcome.completed and outcome.stop_reason == "final_response"
    assert outcome.final_content == "Final answer OK" and outcome.steps_taken == 1
    assert (outcome.total_input_tokens, outcome.total_output_tokens) == (120, 34)
    assert (outcome.total_cache_read_tokens, outcome.total_cache_write_tokens) == (40, 7)
    assert outcome.driver_name == "claude_code" and len(handles) == 1
    assert handles[0].supports_steer is False and handles[0].steer("x", source="user") is False
    kinds = [kind for kind, _ in events]
    assert kinds[-1] == "receipt" and kinds.count("llm") == 1
    finished = next(payload for kind, payload in events if kind == "agent.tool_finished")
    assert finished["tool"] == "Read" and finished["status"] == "ok"
    ledger = store.get_run(run_id)["budget_ledger"]
    assert ledger.llm_calls_used == 1 and ledger.llm_calls_reserved == 0
    assert (ledger.input_tokens, ledger.output_tokens, ledger.cache_write_tokens) == (120, 34, 7)
    receipts = [e for e in store.list_events(run_id) if e.event_type == "turn.receipt"]
    assert len(receipts) == 1 and receipts[0].payload["llm"]["calls"] == 1
    captured = json.loads(capture.read_text(encoding="utf-8"))
    argv, env = captured["argv"], captured["env"]
    assert captured["cwd"] == str(workspace.resolve())
    assert argv[:2] == ["-p", "--bare"] and "stream-json" in argv and "--verbose" in argv
    assert argv[-2:] == ["--", "--implement feature safely"]
    assert argv[argv.index("--allowedTools") + 1].split(",") == [
        "Bash", "Read", "Edit", "Write", "Glob", "Grep"
    ]
    assert argv[argv.index("--model") + 1] == "fake-model"
    assert "--append-system-prompt" in argv and "--session-id" in argv
    config_dir = Path(env["CLAUDE_CONFIG_DIR"])
    assert config_dir.is_dir() is False and env["DISABLE_TELEMETRY"] == "1"
    records = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    spawn = next(r for r in records if r["event"] == "claude_code.spawn")
    assert "<prompt: 26 chars>" in spawn["argv"]


def test_scope_gate_allows_legal_write_and_denies_empty_outside_forbidden(
    claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("FAKE_CC_CAPTURE", str(capture))
    monkeypatch.setenv("FAKE_CC_SCENARIO", "in_scope")
    (workspace / "src").mkdir(parents=True)
    allowed = ClaudeCodeDriver().run_turn(_request(workspace, write_scope=["src/**"]))
    assert allowed.completed and allowed.receipt["tools"][-1]["status"] == "ok"
    for scenario, scope, forbidden in [
        ("out_of_scope", ["src/**"], []),
        ("empty_scope", [], []),
        ("forbidden_scope", ["src/**"], ["src/secret.py"]),
    ]:
        monkeypatch.setenv("FAKE_CC_SCENARIO", scenario)
        outcome = ClaudeCodeDriver().run_turn(
            _request(workspace, write_scope=scope, forbidden_globs=forbidden)
        )
        assert not outcome.completed
        assert outcome.stop_reason.startswith("write_scope_violation:")
        assert all(t["status"] != "denied" for t in outcome.receipt["tools"])
        if scenario == "empty_scope":
            argv = json.loads(capture.read_text(encoding="utf-8"))["argv"]
            assert argv[argv.index("--allowedTools") + 1].split(",") == [
                "Read", "Glob", "Grep"
            ]
            assert "Edit" in argv[argv.index("--disallowedTools") + 1]
    monkeypatch.setenv("FAKE_CC_SCENARIO", "permission_denied")
    denied = ClaudeCodeDriver().run_turn(
        _request(workspace, write_scope=["allowed.txt"])
    )
    assert denied.receipt["tools"][-1]["status"] == "denied"


def test_read_only_disable_tools_redaction_short_env_and_disk_gate(
    claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("FAKE_CC_CAPTURE", str(capture))
    for key, value in {"ENABLE_KEY": "1", "MAX_TOKENS": "4096", "USE_PASSWORD": "no",
                       "ANTHROPIC_API_KEY": "secret-12345678"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("FAKE_CC_SCENARIO", "short_env")
    outcome = ClaudeCodeDriver().run_turn(_request(workspace, read_only=True))
    assert outcome.final_content == "1 4096 no [REDACTED]"
    argv = json.loads(capture.read_text(encoding="utf-8"))["argv"]
    assert argv[argv.index("--allowedTools") + 1].split(",") == ["Read", "Glob", "Grep"]
    assert "Edit" in argv[argv.index("--disallowedTools") + 1]
    ClaudeCodeDriver().run_turn(_request(workspace, disable_tools=True))
    argv = json.loads(capture.read_text(encoding="utf-8"))["argv"]
    assert "--disallowedTools" in argv and "--allowedTools" not in argv
    secret = "sk-leak-check-abcdef123456"
    monkeypatch.setenv("FAKE_CC_SECRET", secret)
    for scenario in ("error", "stderr"):
        monkeypatch.setenv("FAKE_CC_SCENARIO", scenario)
        failed = ClaudeCodeDriver().run_turn(_request(workspace))
        assert not failed.completed and failed.stop_reason.startswith("claude_code_error:")
        assert secret not in failed.stop_reason
    monkeypatch.setenv("FAKE_CC_SCENARIO", "errors_list")
    listed = ClaudeCodeDriver().run_turn(_request(workspace))
    assert not listed.completed and "quota exceeded" in listed.stop_reason
    monkeypatch.setenv("FAKE_CC_SCENARIO", "disk_write")
    rejected = ClaudeCodeDriver().run_turn(_request(workspace, write_scope=["allowed.txt"]))
    assert not rejected.completed and "Diff Gate rejected" in rejected.stop_reason
    assert "forbidden.txt" in rejected.stop_reason


def test_budget_caps_max_turns_and_session_resume(
    claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("FAKE_CC_CAPTURE", str(capture))
    store, run_id = _store(tmp_path, max_llm_calls=1)
    monkeypatch.setenv("FAKE_CC_SCENARIO", "happy")
    driver = ClaudeCodeDriver(store=store, run_id=run_id)
    first = driver.run_turn(_request(workspace))
    assert first.completed
    argv = json.loads(capture.read_text(encoding="utf-8"))["argv"]
    assert argv[argv.index("--max-turns") + 1] == "1"
    ledger = store.get_run(run_id)["budget_ledger"]
    assert ledger.llm_calls_used == 1 and ledger.llm_calls_reserved == 0
    second = driver.run_turn(_request(workspace, user_prompt="again"))
    assert not second.completed and second.stop_reason.startswith("budget_exhausted:")
    assert second.steps_taken == 0
    monkeypatch.setenv("FAKE_CC_SCENARIO", "loop")
    loop_store, loop_run = _store(tmp_path / "loop", max_llm_calls=1)
    loop_outcome = ClaudeCodeDriver(store=loop_store, run_id=loop_run).run_turn(
        _request(workspace)
    )
    assert not loop_outcome.completed
    assert loop_outcome.stop_reason.startswith("budget_exhausted:")
    assert loop_store.get_run(loop_run)["budget_ledger"].llm_calls_reserved == 0
    monkeypatch.setenv("FAKE_CC_SCENARIO", "max_turns")
    steps = ClaudeCodeDriver().run_turn(_request(workspace, max_steps=3))
    assert not steps.completed and steps.stop_reason == "max_steps_exceeded"
    assert steps.final_content == "partial work"
    multi_store, multi_run = _store(tmp_path / "multi")
    monkeypatch.setenv("FAKE_CC_SCENARIO", "multi_turn")
    multi = ClaudeCodeDriver(store=multi_store, run_id=multi_run).run_turn(
        _request(workspace)
    )
    assert multi.completed and multi.steps_taken == 3
    assert multi_store.get_run(multi_run)["budget_ledger"].llm_calls_used == 3
    assert multi.receipt["llm"]["calls"] == 3
    session_dir = tmp_path / "sessions"
    monkeypatch.setenv("FAKE_CC_SCENARIO", "happy")
    resumed = ClaudeCodeDriver()
    assert resumed.run_turn(_request(workspace, session_dir=session_dir)).native_session_persisted
    saved = (session_dir / "session_id.txt").read_text(encoding="utf-8").strip()
    assert _is_safe_session_id(saved)
    resumed.run_turn(_request(workspace, session_dir=session_dir, user_prompt="continue"))
    argv = json.loads(capture.read_text(encoding="utf-8"))["argv"]
    assert argv[argv.index("--resume") + 1] == saved and "--session-id" not in argv
    malformed = resumed.run_turn(
        _request(workspace, session_dir=tmp_path / "other", session_id="../../etc/passwd")
    )
    assert malformed.completed
    argv = json.loads(capture.read_text(encoding="utf-8"))["argv"]
    assert "--session-id" in argv and "../../etc/passwd" not in argv


def test_session_id_not_persisted_without_observed_id_or_spawn(
    claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    monkeypatch.setenv("FAKE_CC_SCENARIO", "stderr")
    failed_dir = tmp_path / "failed_session"
    failed = ClaudeCodeDriver().run_turn(_request(workspace, session_dir=failed_dir))
    assert not failed.completed and failed.native_session_persisted is False
    assert not (failed_dir / "session_id.txt").exists()
    driver = ClaudeCodeDriver()
    claude.unlink()
    spawn_dir = tmp_path / "spawn_session"
    with pytest.raises(ClaudeCodeNotAvailableError):
        driver.run_turn(_request(workspace, session_dir=spawn_dir))
    assert not (spawn_dir / "session_id.txt").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group semantics only")
def test_cancel_reclaims_process_group(
    claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    pid_file = tmp_path / "grandchild.pid"
    monkeypatch.setenv("FAKE_CC_SCENARIO", "hang")
    monkeypatch.setenv("FAKE_CC_GRANDCHILD_PID", str(pid_file))
    ready = Event()
    handles: list[ActiveTurnHandle] = []

    def on_handle(handle: ActiveTurnHandle) -> None:
        handles.append(handle)
        ready.set()

    def cancel_soon() -> None:
        ready.wait(timeout=5)
        deadline = time.monotonic() + 5
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        handles[0].cancel(reason="user_abort")

    Thread(target=cancel_soon, daemon=True).start()
    started = time.monotonic()
    outcome = ClaudeCodeDriver().run_turn(_request(workspace), on_handle=on_handle)
    assert not outcome.completed and outcome.stop_reason == "cancelled"
    assert time.monotonic() - started < 4
    pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 2
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
            break
    assert not alive


@pytest.mark.real_driver_resolution
def test_availability_registry_and_auto_resolution(
    claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert claude_code_available(binary=str(claude))
    assert not claude_code_available(binary=str(tmp_path / "missing"))
    with pytest.raises(ClaudeCodeNotAvailableError):
        ClaudeCodeDriver(binary=str(tmp_path / "missing"))
    monkeypatch.setenv("FAKE_CC_NO_STREAM", "1")
    _reset_claude_code_availability_cache()
    assert not claude_code_available(binary=str(claude))
    monkeypatch.delenv("FAKE_CC_NO_STREAM")
    _reset_claude_code_availability_cache()
    assert claude_code_available(binary=str(claude))
    factories = default_driver_factories(
        store=None, run_id=None, provider=None, execution_drivers=ExecutionDriversConfig()
    )
    driver, model = DriverRegistry(factories=factories).resolve_external(
        "claude_code@claude-sonnet-4-5"
    )
    assert isinstance(driver, ClaudeCodeDriver) and model == "claude-sonnet-4-5"

    class _Provider:
        provider_name = "remote"
        model_name = "demo-model"
        supports_external_driver = True

    assert resolve_driver_spec("claude_code@demo-model", provider=_Provider()) == (
        "claude_code@demo-model"
    )
    import olympus.harness.antigravity as agy_mod
    import olympus.harness.claude_code as cc_mod
    import olympus.harness.codebuddy as cb_mod
    import olympus.harness.codex as codex_mod
    import olympus.harness.opencode as oc_mod
    import olympus.harness.pi as pi_mod
    import olympus.harness.zcode as zc_mod

    for mod, name in (
        (pi_mod, "pi_available"),
        (oc_mod, "opencode_available"),
        (cb_mod, "codebuddy_available"),
        (codex_mod, "codex_available"),
        (zc_mod, "zcode_available"),
        (agy_mod, "antigravity_available"),
    ):
        monkeypatch.setattr(mod, name, lambda: False)
    monkeypatch.setattr(cc_mod, "claude_code_available", lambda: True)
    assert resolve_driver_spec("auto", provider=_Provider()) == "claude_code"
    assert (
        resolve_driver_spec("auto@claude-sonnet-4-5", provider=_Provider())
        == "claude_code@claude-sonnet-4-5"
    )
    monkeypatch.setattr(cc_mod, "claude_code_available", lambda: False)
    with pytest.raises(ExternalDriverUnavailableError):
        resolve_driver_spec("auto", provider=_Provider())
    assert _safe_argv(["claude", "-p", "--", "secret prompt"]) == [
        "-p", "--", "<prompt: 13 chars>"
    ]

"""Offline tests for the documented agy NDJSON protocol.

The fake CLI mirrors the documented stdin ``event: "user"`` envelope, omitted ``-p``,
and inclusive ``usage.input_tokens`` semantics; a real agy binary was unavailable locally.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from olympus.core.contracts import BudgetPolicy, RunMode
from olympus.core.store import RunStore
from olympus.harness.antigravity import AntigravityDriver, antigravity_available
from olympus.harness.driver import DriverTurnRequest, default_driver_factories

_FAKE = r"""
import sys, json, time, os
from pathlib import Path
if "--help" in sys.argv:
    with Path(__file__).with_suffix(".count").open("a") as f:
        f.write("x")
    print("--input-format --output-format stream-json --disable-slash-commands --print-timeout")
    sys.exit()
msg = json.loads(sys.stdin.readline())
assert msg["event"] == "user"
prompt = msg["message"]["content"]
Path(__file__).with_name("command.json").write_text(json.dumps([sys.argv[1:],prompt]))
def emit(event, **data):
    print(json.dumps({"event":event,event:data}),flush=True)
if prompt == "diagnostic":
    print("auth " + os.environ["GOOGLE_API_KEY"] + "x"*200000, file=sys.stderr)
    sys.exit(1)
if prompt == "scope":
    Path("forbidden.txt").write_text("changed")
if prompt == "scope_sleep":
    Path("forbidden.txt").write_text("changed")
    time.sleep(30)
if prompt == "symlink":
    Path("escape_link").symlink_to(Path(__file__).with_name("outside.txt"))
if prompt == "short":
    text = "1 4096 no " + os.environ["GOOGLE_API_KEY"]
    emit("step_update",step_index=1,state="DONE",step_type="agent_response",text_delta=text)
    emit("result",status="SUCCESS",response=text)
    sys.exit()
if prompt == "sleep":
    time.sleep(30)
if prompt == "broken":
    print("not-json")
    sys.exit()
if prompt == "empty":
    sys.exit()
if prompt == "error":
    emit("result",status="ERROR",conversation_id="bad-conv-id",error=os.environ["GOOGLE_API_KEY"])
    sys.exit(1)
if prompt == "conv_init":
    cid = "11111111-2222-3333-4444-555555555555"
    print(json.dumps({"event":"init","conversation_id":cid,"init":{"model":"gemini-4-neon-high"}}),flush=True)
    emit("step_update",conversation_id=cid,step_index=1,state="DONE",step_type="agent_response",text_delta="turn1")
    emit("result",conversation_id=cid,status="SUCCESS",num_turns=1,response="turn1")
    sys.exit()
if prompt == "conv_result_only":
    emit("step_update",step_index=1,state="DONE",step_type="agent_response",text_delta="ok")
    emit("result",conversation_id="aaaa1111-bbbb-2222-cccc-333333333333",status="SUCCESS",num_turns=1,response="ok")
    sys.exit()
usage = dict(input_tokens=12,cache_read_tokens=2,output_tokens=5,thinking_tokens=3)
emit("step_update",step_index=1,state="ACTIVE",step_type="agent_response",text_delta="hi")
emit("step_update",step_index=1,state="DONE",step_type="agent_response",text_delta="!",usage=usage)
emit("step_update",step_index=2,state="DONE",step_type="tool",tool_name="run_command",
     duration_seconds=0.07,tool_info={"parameters":{"CommandLine":"echo hi"},"output":"hi"})
if prompt == "many":
    emit("step_update",step_index=3,state="ACTIVE",step_type="agent_response",text_delta="more")
if prompt == "nullable":
    emit("result",status="SUCCESS",num_turns=None,response=None,usage=usage)
    emit("step_update",step_index=5,state="DONE",step_type="agent_response",text_delta="late")
    sys.exit()
if prompt == "extra":
    emit("step_update",step_index=3,state="ERROR",step_type="tool",tool_name="a")
    emit("step_update",step_index=4,state="DONE",step_type="tool",tool_info={"error":"bad"})
    usage.update(input_tokens=15,output_tokens=7)
emit("result",status="SUCCESS",num_turns=1,response="hi!",usage=usage)
"""


@pytest.fixture
def agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "agy.py"
    script.write_text(f"#!{sys.executable}\n" + _FAKE, encoding="utf-8")
    binary = script
    if os.name == "nt":
        binary = tmp_path / "agy.cmd"
        binary.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        binary.chmod(0o755)
    monkeypatch.setenv("OLYMPUS_AGY_BIN", str(binary))
    return binary


def request_for(root: Path, prompt: str = "hello") -> DriverTurnRequest:
    workspace = root / "workspace"
    workspace.mkdir(exist_ok=True)
    return DriverTurnRequest(
        workspace_path=workspace,
        env_root=root,
        actor="worker",
        system_prompt="",
        user_prompt=prompt,
        trace_path=root / "trace.jsonl",
        max_steps=1,
    )


def test_registry_and_probe(agy: Path) -> None:
    factories = default_driver_factories(store=None, run_id=None)
    assert isinstance(factories["agy"](), AntigravityDriver)
    assert isinstance(factories["antigravity"](), AntigravityDriver)
    assert antigravity_available() and antigravity_available()
    assert agy.with_suffix(".count").read_text() == "x"
    with agy.open("a") as f:
        f.write("\n")
    assert antigravity_available()
    assert agy.with_suffix(".count").read_text() == "xx"
    assert not antigravity_available(binary=str(agy.parent / "missing"))


def test_accounting(agy: Path) -> None:
    root = agy.parent
    store = RunStore(root / "test.db")
    run = store.create_run(title="test", mode=RunMode.SIMULATION, budget_policy=BudgetPolicy())
    events = []
    req = request_for(root).model_copy(update={"model": "gemini", "system_prompt": "system"})
    outcome = AntigravityDriver(store=store, run_id=run).run_turn(
        req, on_event=lambda kind, data: events.append(kind)
    )
    ledger = store.get_run(run)["budget_ledger"]
    assert ledger.llm_calls_used == 1
    assert (ledger.input_tokens, ledger.cache_read_tokens, ledger.output_tokens) == (10, 2, 5)
    assert outcome.total_reasoning_tokens == 3
    assert any(e.event_type == "turn.receipt" for e in store.list_events(run))
    assert outcome.completed and outcome.final_content == "hi!"
    assert events == [
        "text_delta",
        "text_delta",
        "agent.tool_started",
        "agent.tool_finished",
        "receipt",
    ]
    args, prompt = json.loads((root / "command.json").read_text())
    assert prompt == "system\n\nhello"
    assert "--disable-slash-commands" in args and "--print-timeout" in args
    assert args[args.index("--model") + 1] == "gemini"
    assert outcome.receipt["tools"][0]["duration_ms"] == 70


@pytest.mark.parametrize(
    ("prompt", "reason"),
    [
        ("broken", "antigravity_error"),
        ("empty", "antigravity_error"),
        ("error", "antigravity_error"),
        ("many", "max_steps_exceeded"),
        ("sleep", "timeout"),
    ],
)
def test_failures(agy: Path, prompt: str, reason: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "very-secret-value")
    result = AntigravityDriver(print_timeout=0.5 if prompt == "sleep" else 10).run_turn(
        request_for(agy.parent, prompt)
    )
    assert not result.completed and result.stop_reason.startswith(reason)
    assert "very-secret-value" not in result.stop_reason


def test_cancel(agy: Path) -> None:
    result = AntigravityDriver(print_timeout=5).run_turn(
        request_for(agy.parent, "sleep"), on_handle=lambda handle: handle.cancel(reason="stop")
    )
    assert result.stop_reason == "cancelled"


@pytest.mark.parametrize("flag", ["read_only", "disable_tools"])
def test_restricted_turn_never_launches(agy: Path, flag: str) -> None:
    result = AntigravityDriver().run_turn(request_for(agy.parent).model_copy(update={flag: True}))
    assert result.stop_reason == "unsupported_isolation"
    assert not (agy.parent / "command.json").exists()


def test_short_values_and_real_secret(agy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        "ENABLE_KEY": "1",
        "MAX_TOKENS": "4096",
        "USE_PASSWORD": "no",
        "GOOGLE_API_KEY": "secret-12345678",
    }.items():
        monkeypatch.setenv(key, value)
    result = AntigravityDriver().run_turn(request_for(agy.parent, "short"))
    assert result.final_content == "1 4096 no [REDACTED]"
    trace = (agy.parent / "trace.jsonl").read_text()
    assert result.final_content in trace and "secret-12345678" not in trace


def test_diagnostics(agy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "secret-12345678")
    result = AntigravityDriver().run_turn(request_for(agy.parent, "diagnostic"))
    assert "auth [REDACTED]" in result.stop_reason
    assert "secret-12345678" not in result.stop_reason and len(result.stop_reason) < 600


def test_nullable_and_late_cancel(agy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handles = []
    req = request_for(agy.parent, "nullable").model_copy(update={"session_id": "session-42"})
    result = AntigravityDriver().run_turn(req, on_handle=handles.append)
    assert result.completed and result.final_content == "hi!" and result.steps_taken == 1
    args, _ = json.loads((agy.parent / "command.json").read_text())
    assert args[args.index("--conversation") + 1] == "session-42"
    assert args[args.index("--input-format") + 1] == "stream-json"

    def unexpected(*args, **kwargs):
        pytest.fail("signalled an exited process")

    monkeypatch.setattr("subprocess.run", unexpected)
    monkeypatch.setattr(os, "killpg", unexpected, raising=False)
    handles[0].cancel(reason="late")


def test_delta_and_failed_tools(agy: Path) -> None:
    store = RunStore(agy.parent / "run.db")
    run = store.create_run(title="delta", mode=RunMode.SIMULATION, budget_policy=BudgetPolicy())
    result = AntigravityDriver(store=store, run_id=run).run_turn(request_for(agy.parent, "extra"))
    assert result.completed
    assert [t["status"] for t in result.receipt["tools"]] == ["ok", "error", "error"]
    ledger = store.get_run(run)["budget_ledger"]
    assert (ledger.input_tokens, ledger.output_tokens, ledger.cache_read_tokens) == (13, 7, 2)


def test_direct_gate_and_masked_paths(agy: Path) -> None:
    req = request_for(agy.parent, "scope")
    driver = AntigravityDriver()
    masked_dir = agy.parent / "private"
    masked_dir.mkdir(exist_ok=True)
    masked = req.model_copy(
        update={"masked_host_paths": [str(masked_dir)], "write_scope": ["allowed.txt"]}
    )
    masked_result = driver.run_turn(masked)
    assert not masked_result.completed and "forbidden.txt" in masked_result.stop_reason
    (req.workspace_path / "forbidden.txt").unlink(missing_ok=True)
    result = driver.run_turn(req.model_copy(update={"write_scope": ["allowed.txt"]}))
    assert not result.completed and "forbidden.txt" in result.stop_reason


def test_escaping_symlink_rejected(agy: Path) -> None:
    root = agy.parent
    outside = root / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    try:
        probe = root / "probe_link"
        probe.symlink_to(outside)
        probe.unlink()
    except OSError:
        pytest.skip("symlink creation unavailable on this platform")
    result = AntigravityDriver().run_turn(
        request_for(root, "symlink").model_copy(update={"write_scope": ["escape_link"]})
    )
    assert not result.completed
    assert "escaping symlink" in result.stop_reason and "escape_link" in result.stop_reason


def test_existing_failure_reason_preserved_when_gate_rejects(agy: Path) -> None:
    result = AntigravityDriver(print_timeout=0.5).run_turn(
        request_for(agy.parent, "scope_sleep")
    )
    assert not result.completed
    assert result.stop_reason.startswith("timeout")
    assert "forbidden.txt" in result.stop_reason


def test_budget_preflight_and_receipt_failure(agy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = RunStore(agy.parent / "run.db")
    run = store.create_run(
        title="budget", mode=RunMode.SIMULATION, budget_policy=BudgetPolicy(max_llm_calls=1)
    )
    driver = AntigravityDriver(store=store, run_id=run)

    def fail_receipt(**kwargs):
        raise OSError("storage unavailable")

    monkeypatch.setattr(store, "append_event", fail_receipt)
    result = driver.run_turn(request_for(agy.parent))
    assert result.completed and result.receipt
    assert "receipt.persist_error" in (agy.parent / "trace.jsonl").read_text()
    result = driver.run_turn(request_for(agy.parent, "blocked"))
    assert result.stop_reason.startswith("budget_exhausted")
    assert json.loads((agy.parent / "command.json").read_text())[1] == "hello"


def test_conversation_id_extraction_and_session_dir_resume(agy: Path) -> None:
    root = agy.parent
    session_dir = root / "driver_session"
    driver = AntigravityDriver()
    assert driver.supports_read_only is False
    assert driver.supports_disable_tools is False

    # Turn 1 with synthetic olympus-* session_id omits --conversation and persists agy UUID.
    req1 = request_for(root, "conv_init").model_copy(
        update={"session_dir": session_dir, "session_id": "olympus-run-123"}
    )
    out1 = driver.run_turn(req1)
    assert out1.completed is True
    assert out1.session_id == "11111111-2222-3333-4444-555555555555"
    assert out1.native_session_persisted is True
    args1, _ = json.loads((root / "command.json").read_text())
    assert "--conversation" not in args1
    assert (session_dir / "session_id.txt").read_text(encoding="utf-8").strip() == out1.session_id

    # Turn 2 resumes using persisted session_id.txt instead of synthetic olympus-* ID.
    req2 = request_for(root, "conv_result_only").model_copy(
        update={"session_dir": session_dir, "session_id": "olympus-run-123"}
    )
    out2 = driver.run_turn(req2)
    assert out2.completed is True
    assert out2.session_id == "aaaa1111-bbbb-2222-cccc-333333333333"
    assert out2.native_session_persisted is True
    args2, _ = json.loads((root / "command.json").read_text())
    assert args2[args2.index("--conversation") + 1] == "11111111-2222-3333-4444-555555555555"
    assert (session_dir / "session_id.txt").read_text(encoding="utf-8").strip() == out2.session_id


def test_failed_turn_does_not_persist_echoed_error_conversation_id(
    agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "secret-key-value")
    root = agy.parent
    session_dir = root / "err_session"
    req = request_for(root, "error").model_copy(update={"session_dir": session_dir})
    out = AntigravityDriver().run_turn(req)
    assert out.completed is False
    assert out.session_id is None
    assert out.native_session_persisted is False
    assert not (session_dir / "session_id.txt").exists()

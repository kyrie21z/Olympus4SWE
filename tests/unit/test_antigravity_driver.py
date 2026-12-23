"""Offline tests for the documented agy NDJSON protocol."""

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
Path("command.json").write_text(json.dumps([sys.argv[1:],prompt]))
def emit(event, **data):
    print(json.dumps({"event":event,event:data}),flush=True)
if prompt == "sleep":
    time.sleep(30)
if prompt == "broken":
    print("not-json")
    sys.exit()
if prompt == "empty":
    sys.exit()
if prompt == "error":
    emit("result",status="ERROR",error=os.environ["GOOGLE_API_KEY"])
    sys.exit(1)
usage = dict(input_tokens=12,cache_read_tokens=2,output_tokens=5,thinking_tokens=3)
emit("step_update",step_index=1,state="ACTIVE",step_type="agent_response",text_delta="hi")
emit("step_update",step_index=1,state="DONE",step_type="agent_response",text_delta="!",usage=usage)
emit("step_update",step_index=2,state="DONE",step_type="tool",tool_name="run_command",
     duration_seconds=0.07,tool_info={"parameters":{"CommandLine":"echo hi"},"output":"hi"})
if prompt == "many":
    emit("step_update",step_index=3,state="ACTIVE",step_type="agent_response",text_delta="more")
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
    return DriverTurnRequest(
        workspace_path=root,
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


@pytest.mark.parametrize("limit", [10, 100])
def test_accounting(agy: Path, limit: int) -> None:
    root = agy.parent
    store = RunStore(root / "test.db")
    run = store.create_run(
        title="test", mode=RunMode.SIMULATION, budget_policy=BudgetPolicy(max_total_tokens=limit)
    )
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
    if limit == 10:
        assert outcome.stop_reason.startswith("budget_exhausted")
        return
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

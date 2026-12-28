"""Offline unit tests for AntigravityDriver ACP first-class parity."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from olympus.core.contracts import BudgetPolicy, RunMode
from olympus.core.store import RunStore
from olympus.harness import antigravity as agy_mod
from olympus.harness.antigravity import (
    AntigravityDriver,
    antigravity_acp_available,
    antigravity_capabilities,
    resolve_antigravity_model_and_thinking,
)
from olympus.harness.driver import DriverTurnRequest, McpServerSpec

_FAKE_ACP = r"""
import json, os, sys
from pathlib import Path

if len(sys.argv) >= 2 and sys.argv[1] == "--help":
    print("Usage of agy:")
    print("  --input-format --output-format --print-timeout --disable-slash-commands --effort")
    print("Available subcommands:")
    print("  acp   Start the Agent Client Protocol (ACP) stdio server")
    sys.exit(0)

if len(sys.argv) >= 3 and sys.argv[1] == "acp" and sys.argv[2] == "--help":
    print("Usage: agy acp [flags]")
    print("  --stdio   Use stdio JSON-RPC transport")
    sys.exit(0)

log_path = Path(__file__).with_name("acp_log.jsonl")
def record(item):
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(item) + "\n")

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

record({"argv": sys.argv[1:]})

session_id = "acp-session-001"
current_model = "gemini-4-neon"
current_thinking = "high"
current_mode = "default"

def config_options():
    return [
        {
            "id": "model",
            "category": "model",
            "currentValue": current_model,
            "options": [
                {"value": "gemini-4-neon", "name": "Gemini Neon"},
                {"value": "gemini-helium", "name": "Gemini Helium"},
                {"value": "gemini-4-carbon", "name": "Gemini Carbon"},
            ],
        },
        {
            "id": "thought_level",
            "category": "thought_level",
            "currentValue": current_thinking,
            "options": [
                {"value": "low", "name": "Low"},
                {"value": "medium", "name": "Medium"},
                {"value": "high", "name": "High"},
                {"value": "xhigh", "name": "Extra"},
            ],
        },
        {
            "id": "mode",
            "category": "mode",
            "currentValue": current_mode,
            "options": [
                {"value": "default", "name": "Default"},
                {"value": "plan", "name": "Plan"},
            ],
        },
    ]

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    record(msg)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": 1,
                "agentCapabilities": {
                    "mcpCapabilities": {"http": True},
                    "sessionCapabilities": {"resume": {}},
                },
            },
        })
    elif method == "session/new":
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "sessionId": session_id,
                "configOptions": config_options(),
            },
        })
    elif method == "session/resume":
        requested_sid = params.get("sessionId")
        if requested_sid == "expired-session":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32001, "message": "session not found"},
            })
        else:
            session_id = requested_sid
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "sessionId": session_id,
                    "configOptions": config_options(),
                },
            })
    elif method == "session/set_config_option":
        cid = params.get("configId")
        val = params.get("value")
        if cid == "model":
            current_model = val
        elif cid == "thought_level":
            if os.environ.get("FAKE_SILENT_DOWNGRADE") == "1":
                current_thinking = "low"
            else:
                current_thinking = val
        elif cid == "mode":
            current_mode = val
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"configOptions": config_options()},
        })
    elif method == "session/prompt":
        prompt_text = ""
        for block in params.get("prompt") or []:
            if block.get("type") == "text":
                prompt_text += block.get("text", "")
        if prompt_text == "quota_err":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": 429, "message": "RESOURCE_EXHAUSTED: quota exceeded"},
            })
            continue
        if prompt_text == "rate_limit_err":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": 429, "message": "HTTP 429 Too Many Requests rate limit"},
            })
            continue
        if prompt_text == "transient_err":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": 503, "message": "stream disconnected: 503 service unavailable"},
            })
            continue
        if prompt_text == "perm_check":
            # Request write tool permission first, then MCP tool permission.
            send({
                "jsonrpc": "2.0",
                "id": 901,
                "method": "session/request_permission",
                "params": {
                    "toolCall": {"name": "write_file", "kind": "edit", "args": {"Path": "x.txt"}},
                    "options": [
                        {"optionId": "allow_opt", "kind": "allow_once"},
                        {"optionId": "reject_opt", "kind": "reject_once"},
                    ],
                },
            })
            perm1 = json.loads(sys.stdin.readline())
            record({"perm_reply_1": perm1})
            send({
                "jsonrpc": "2.0",
                "id": 902,
                "method": "session/request_permission",
                "params": {
                    "toolCall": {
                        "name": "call_mcp_tool",
                        "kind": "execute",
                        "args": {"ServerName": "olympus_hermes", "ToolName": "status"},
                    },
                    "options": [
                        {"optionId": "allow_opt", "kind": "allow_once"},
                        {"optionId": "reject_opt", "kind": "reject_once"},
                    ],
                },
            })
            perm2 = json.loads(sys.stdin.readline())
            record({"perm_reply_2": perm2})

        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-1",
                    "name": "call_mcp_tool",
                    "status": "in_progress",
                },
            },
        })
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-1",
                    "name": "call_mcp_tool",
                    "status": "completed",
                    "rawOutput": "MCP_OK",
                },
            },
        })
        reply_text = f"reply:{prompt_text}:{current_model}:{current_thinking}:{current_mode}"
        if "MCP_SECRET" in os.environ:
            reply_text += f":{os.environ['MCP_SECRET']}"
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "messageId": "msg-1",
                    "content": {"type": "text", "text": reply_text},
                },
            },
        })
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "stopReason": "end_turn",
                "usage": {
                    "inputTokens": 100,
                    "outputTokens": 25,
                    "cachedReadTokens": 40,
                    "cachedWriteTokens": 10,
                    "thoughtTokens": 15,
                },
            },
        })
"""


@pytest.fixture
def acp_agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "agy_acp.py"
    script.write_text(f"#!{sys.executable}\n" + _FAKE_ACP, encoding="utf-8")
    if os.name == "nt":
        binary = tmp_path / "agy_acp.cmd"
        binary.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        script.chmod(0o755)
        binary = script
    monkeypatch.setenv("OLYMPUS_AGY_BIN", str(binary))
    agy_mod._probe_details.cache_clear()
    return binary


def _req(root: Path, prompt: str = "hello", **overrides: object) -> DriverTurnRequest:
    ws = root / "workspace"
    ws.mkdir(exist_ok=True)
    base: dict[str, object] = {
        "workspace_path": ws,
        "env_root": root,
        "actor": "hermes",
        "system_prompt": "Be precise.",
        "user_prompt": prompt,
        "trace_path": root / "trace.jsonl",
        "max_steps": 2,
    }
    base.update(overrides)
    return DriverTurnRequest.model_validate(base)


def _read_acp_log(binary: Path) -> list[dict[str, object]]:
    log_file = binary.with_name("acp_log.jsonl")
    if not log_file.exists():
        return []
    return [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line]


def test_acp_probe_and_capabilities(acp_agy: Path) -> None:
    assert antigravity_acp_available() is True
    caps = antigravity_capabilities()
    assert caps.acp_protocol is True
    assert caps.persistent_session is True
    assert caps.native_mcp is True
    assert caps.thinking_level is True
    assert caps.read_only_enforcement is True

    driver = AntigravityDriver()
    assert driver.supports_read_only is True
    assert driver.supports_disable_tools is True
    assert driver.supports_mcp_servers is True
    assert driver.capabilities == caps


def test_acp_two_turn_persistent_session_and_mcp_attachment(
    acp_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = acp_agy.parent
    session_dir = root / "persisted_session"
    store = RunStore(root / "run.db")
    run_id = store.create_run(title="acp", mode=RunMode.SIMULATION, budget_policy=BudgetPolicy())
    driver = AntigravityDriver(store=store, run_id=run_id)

    mcp_http = McpServerSpec(
        name="olympus_hermes",
        transport="http",
        url="http://127.0.0.1:41234/mcp",
        bearer_token_env_var="OLYMPUS_HERMES_MCP_TOKEN",
    )
    mcp_stdio = McpServerSpec(
        name="local_tools",
        transport="stdio",
        command=["python3", "-m", "demo_mcp"],
        env={"DEMO_FLAG": "1"},
    )

    req1 = _req(
        root,
        "turn-one",
        model="gemini-helium",
        thinking_level="high",
        session_dir=session_dir,
        session_id="olympus-synthetic-1",
        mcp_servers=[mcp_http, mcp_stdio],
        extra_env={
            "OLYMPUS_HERMES_MCP_TOKEN": "tok-super-secret-999",
            "MCP_SECRET": "tok-super-secret-999",
        },
    )
    out1 = driver.run_turn(req1)
    assert out1.completed is True
    assert out1.session_id == "acp-session-001"
    assert out1.native_session_persisted is True
    assert (session_dir / "session_id.txt").read_text(encoding="utf-8").strip() == "acp-session-001"
    assert "tok-super-secret-999" not in out1.final_content
    assert "[REDACTED]" in out1.final_content
    assert "gemini-helium:high" in out1.final_content
    assert (out1.total_input_tokens, out1.total_output_tokens) == (100, 25)
    assert (out1.total_cache_read_tokens, out1.total_cache_write_tokens) == (40, 10)
    assert out1.total_reasoning_tokens == 15
    assert [t["status"] for t in out1.receipt["tools"]] == ["ok"]

    # Turn 2 hot-resumes via session/resume using session_dir/session_id.txt.
    req2 = _req(
        root,
        "turn-two",
        model="gemini-helium",
        thinking_level="high",
        session_dir=session_dir,
        session_id="olympus-synthetic-1",
        mcp_servers=[mcp_http],
        extra_env={"OLYMPUS_HERMES_MCP_TOKEN": "tok-super-secret-999"},
    )
    out2 = driver.run_turn(req2)
    assert out2.completed is True
    assert out2.session_id == "acp-session-001"

    log = _read_acp_log(acp_agy)
    methods = [m.get("method") for m in log if "method" in m]
    assert "session/new" in methods
    assert "session/resume" in methods
    new_call = next(m for m in log if m.get("method") == "session/new")
    mcp_list = new_call["params"]["mcpServers"]  # type: ignore[index]
    assert mcp_list[0]["type"] == "http"
    assert mcp_list[0]["headers"] == [
        {"name": "Authorization", "value": "Bearer tok-super-secret-999"}
    ]
    assert mcp_list[1]["type"] == "stdio"
    assert mcp_list[1]["command"] == "python3"
    assert mcp_list[1]["args"] == ["-m", "demo_mcp"]

    # Expired session falls back cleanly to session/new with observable trace event.
    (session_dir / "session_id.txt").write_text("expired-session\n", encoding="utf-8")
    out3 = driver.run_turn(req2)
    assert out3.completed is True
    assert "acp.session_resume_fallback" in (root / "trace.jsonl").read_text(encoding="utf-8")


def test_strict_thinking_level_and_helium_high_only_guard(
    acp_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert resolve_antigravity_model_and_thinking("gemini-helium", None) == (
        "gemini-helium",
        "high",
    )
    assert resolve_antigravity_model_and_thinking("gemini-helium-high", "high") == (
        "gemini-helium",
        "high",
    )
    for banned in ("low", "medium", "xhigh", "off", "minimal", "max"):
        with pytest.raises(ValueError, match="only allows thinking_level='high'"):
            resolve_antigravity_model_and_thinking("gemini-helium", banned)
    for bad_model in ("gemini-helium-low", "gemini-helium-medium", "gemini-helium-xhigh"):
        with pytest.raises(ValueError, match="gemini-helium only allows 'high'"):
            resolve_antigravity_model_and_thinking(bad_model, None)

    driver = AntigravityDriver()
    rejected = driver.run_turn(
        _req(acp_agy.parent, "hi", model="gemini-helium", thinking_level="low")
    )
    assert rejected.completed is False
    assert rejected.stop_reason.startswith("thinking_level_rejected:")

    # Silent downgrade by ACP server must fail closed.
    monkeypatch.setenv("FAKE_SILENT_DOWNGRADE", "1")
    downgraded = driver.run_turn(
        _req(acp_agy.parent, "hi", model="gemini-4-neon", thinking_level="high")
    )
    assert downgraded.completed is False
    assert downgraded.stop_reason.startswith("thinking_level_downgrade_rejected:")


@pytest.mark.parametrize(
    ("prompt", "expected_prefix"),
    [
        ("quota_err", "quota_exceeded:"),
        ("rate_limit_err", "rate_limit:"),
        ("transient_err", "transient_stream:"),
    ],
)
def test_acp_error_classification_does_not_burn_max_steps(
    acp_agy: Path, prompt: str, expected_prefix: str
) -> None:
    driver = AntigravityDriver()
    out = driver.run_turn(_req(acp_agy.parent, prompt, max_steps=1))
    assert out.completed is False
    assert out.stop_reason.startswith(expected_prefix)
    assert out.steps_taken == 0


def test_acp_read_only_and_disable_tools_permission_boundaries(
    acp_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Avoid host bwrap dependency in this unit test so fake script can write acp_log.jsonl.
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: None)
    driver = AntigravityDriver()
    mcp_spec = McpServerSpec(
        name="olympus_hermes",
        transport="http",
        url="http://127.0.0.1:41234/mcp",
    )
    out = driver.run_turn(
        _req(
            acp_agy.parent,
            "perm_check",
            read_only=True,
            disable_tools=True,
            mcp_servers=[mcp_spec],
        )
    )
    assert out.completed is True
    assert ":plan" in out.final_content
    log = _read_acp_log(acp_agy)
    # --dangerously-skip-permissions must NOT be passed in read_only/disable_tools mode.
    argv = log[0]["argv"]
    assert "--dangerously-skip-permissions" not in argv  # type: ignore[operator]
    reply1 = next(m["perm_reply_1"] for m in log if "perm_reply_1" in m)
    reply2 = next(m["perm_reply_2"] for m in log if "perm_reply_2" in m)
    assert reply1["result"]["outcome"]["optionId"] == "reject_opt"  # type: ignore[index]
    assert reply2["result"]["outcome"]["optionId"] == "allow_opt"  # type: ignore[index]


def test_bwrap_command_wrapping_for_masked_paths_and_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    secret_dir = tmp_path / "holdout"
    secret_dir.mkdir()
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(
        "olympus.harness.holdout_isolation.probe_bwrap_tmpfs", lambda: "/usr/bin/bwrap"
    )
    cmd = agy_mod._wrap_command_with_isolation(
        ["/usr/bin/agy", "acp", "--stdio"],
        masked_host_paths=[str(secret_dir)],
        read_only=True,
        workspace_path=ws,
    )
    assert cmd[0] == "/usr/bin/bwrap"
    assert "--tmpfs" in cmd
    assert str(secret_dir.resolve()) in cmd
    assert "--ro-bind" in cmd
    assert str(ws.resolve()) in cmd
    assert cmd.index("--ro-bind") < cmd.index("--")
    assert cmd[cmd.index("--") + 1 :] == ["/usr/bin/agy", "acp", "--stdio"]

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
    _effective_acp_timeout,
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
            elif os.environ.get("FAKE_OMIT_THOUGHT_LEVEL") == "1":
                send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "configOptions": [
                            opt for opt in config_options() if opt["id"] != "thought_level"
                        ]
                    },
                })
                continue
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
        if prompt_text == "multi_chunk_no_msgid":
            for part in ("hel", "lo ", "wor", "ld"):
                send({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": session_id,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": part},
                        },
                    },
                })
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "stopReason": "end_turn",
                    "usage": {"inputTokens": 10, "outputTokens": 4},
                },
            })
            continue
        if prompt_text == "pure_tool_loop":
            for i in range(1, 5):
                send({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": session_id,
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": f"loop-{i}",
                            "title": "read_file",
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
                            "toolCallId": f"loop-{i}",
                            "title": "read_file",
                            "status": "completed",
                            "rawInput": {"Path": f"file{i}.txt"},
                            "rawOutput": "ok",
                        },
                    },
                })
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "stopReason": "end_turn",
                    "usage": {"inputTokens": 20, "outputTokens": 5},
                },
            })
            continue
        if prompt_text == "mutate_workspace":
            # Simulate host-side MCP integrate_worker mutating the workspace during the turn.
            Path("integrated_worker_output.py").write_text("VALUE = 42\n", encoding="utf-8")
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "messageId": "msg-mutate",
                        "content": {"type": "text", "text": "integrated"},
                    },
                },
            })
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "stopReason": "end_turn",
                    "usage": {"inputTokens": 10, "outputTokens": 4},
                },
            })
            continue
        if prompt_text == "mutate_runtime_artifact":
            # Simulate a gitignored SQLite runtime sidecar appearing during verification.
            Path("data").mkdir(parents=True, exist_ok=True)
            Path("data/blacknote.db-shm").write_bytes(b"\x00\x01shm")
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "messageId": "msg-runtime",
                        "content": {
                            "type": "text",
                            "text": '{"verdict": "pass", "summary": "verified"}',
                        },
                    },
                },
            })
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "stopReason": "end_turn",
                    "usage": {"inputTokens": 12, "outputTokens": 8},
                },
            })
            continue
        if prompt_text == "perm_check":
            # Standard ACP v1 RequestPermissionParams shape (title + rawInput, no name/args).
            send({
                "jsonrpc": "2.0",
                "id": 901,
                "method": "session/request_permission",
                "params": {
                    "toolCall": {
                        "toolCallId": "c1",
                        "title": "Write x.txt",
                        "kind": "edit",
                        "rawInput": {"Path": "x.txt"},
                    },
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
                        "toolCallId": "c2",
                        "title": "call_mcp_tool",
                        "kind": "execute",
                        "rawInput": {"ServerName": "olympus_hermes", "ToolName": "status"},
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
    monkeypatch.delenv("FAKE_SILENT_DOWNGRADE")

    # Omitting thought_level from set_config_option response must also fail closed.
    monkeypatch.setenv("FAKE_OMIT_THOUGHT_LEVEL", "1")
    omitted = driver.run_turn(
        _req(acp_agy.parent, "hi", model="gemini-4-neon", thinking_level="high")
    )
    assert omitted.completed is False
    assert omitted.stop_reason.startswith("thinking_level_downgrade_rejected:")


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
    assert ":default" in out.final_content
    assert ":plan" not in out.final_content
    log = _read_acp_log(acp_agy)
    # --dangerously-skip-permissions must NOT be passed in read_only/disable_tools mode.
    argv = log[0]["argv"]
    assert "--dangerously-skip-permissions" not in argv  # type: ignore[operator]
    mode_calls = [
        m["params"]
        for m in log
        if m.get("method") == "session/set_config_option"
        and isinstance(m.get("params"), dict)
        and m["params"].get("configId") == "mode"
    ]
    assert mode_calls == [
        {"sessionId": "acp-session-001", "configId": "mode", "value": "default"}
    ]
    assert all(call.get("value") != "plan" for call in mode_calls)
    reply1 = next(m["perm_reply_1"] for m in log if "perm_reply_1" in m)
    reply2 = next(m["perm_reply_2"] for m in log if "perm_reply_2" in m)
    assert reply1["result"]["outcome"]["optionId"] == "reject_opt"  # type: ignore[index]
    assert reply2["result"]["outcome"]["optionId"] == "allow_opt"  # type: ignore[index]


def test_acp_disables_default_customizations_only_when_flag_is_advertised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: None)

    def _make_fake_agy(subdir: Path, *, advertise_flag: bool) -> Path:
        subdir.mkdir(parents=True, exist_ok=True)
        flag_line = (
            '    print("  --include-default-customizations   Include host ~/.gemini rules")\n'
            if advertise_flag
            else ""
        )
        source = _FAKE_ACP.replace(
            '    print("  --stdio   Use stdio JSON-RPC transport")\n',
            '    print("  --stdio   Use stdio JSON-RPC transport")\n' + flag_line,
        )
        script = subdir / "agy_acp.py"
        script.write_text(f"#!{sys.executable}\n" + source, encoding="utf-8")
        if os.name == "nt":
            binary = subdir / "agy_acp.cmd"
            binary.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
        else:
            script.chmod(0o755)
            binary = script
        return binary

    with_flag = _make_fake_agy(tmp_path / "with_flag", advertise_flag=True)
    monkeypatch.setenv("OLYMPUS_AGY_BIN", str(with_flag))
    agy_mod._probe_details.cache_clear()
    out_with = AntigravityDriver().run_turn(_req(with_flag.parent, "hello"))
    assert out_with.completed is True
    argv_with = _read_acp_log(with_flag)[0]["argv"]
    assert "--include-default-customizations=false" in argv_with  # type: ignore[operator]

    without_flag = _make_fake_agy(tmp_path / "without_flag", advertise_flag=False)
    monkeypatch.setenv("OLYMPUS_AGY_BIN", str(without_flag))
    agy_mod._probe_details.cache_clear()
    out_without = AntigravityDriver().run_turn(_req(without_flag.parent, "hello"))
    assert out_without.completed is True
    argv_without = _read_acp_log(without_flag)[0]["argv"]
    assert "--include-default-customizations=false" not in argv_without  # type: ignore[operator]


def test_bwrap_command_wrapping_for_masked_paths_and_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    ws = tmp_path / "ws"
    ws.mkdir()
    secret_dir = ws / "holdout"
    secret_dir.mkdir()
    secret_file = secret_dir / "answers.txt"
    secret_file.write_text("TOP_SECRET_HOLDOUT", encoding="utf-8")

    # 1. Ordering unit check: --ro-bind MUST strictly precede --tmpfs so tmpfs stays on top.
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(
        "olympus.harness.holdout_isolation.probe_bwrap_tmpfs", lambda: "/usr/bin/bwrap"
    )
    cmd = agy_mod._wrap_command_with_isolation(
        ["/usr/bin/agy", "acp", "--stdio"],
        masked_host_paths=[str(secret_dir), str(ws / "nonexistent_dir")],
        read_only=True,
        workspace_path=ws,
    )
    assert cmd[0] == "/usr/bin/bwrap"
    assert "--ro-bind" in cmd and "--tmpfs" in cmd
    assert cmd.index("--ro-bind") < cmd.index("--tmpfs") < cmd.index("--")
    assert cmd[cmd.index("--") + 1 :] == ["/usr/bin/agy", "acp", "--stdio"]
    # Non-existent masked path inside workspace must NOT be created under read_only=True.
    assert not (ws / "nonexistent_dir").exists()

    # 2. Live kernel bwrap check (when available on host): holdout file inside ws is invisible!
    monkeypatch.undo()
    from olympus.harness.holdout_isolation import probe_bwrap_tmpfs

    if probe_bwrap_tmpfs() is not None:
        cat_cmd = agy_mod._wrap_command_with_isolation(
            ["/bin/cat", str(secret_file)],
            masked_host_paths=[str(secret_dir)],
            read_only=True,
            workspace_path=ws,
        )
        res = subprocess.run(cat_cmd, capture_output=True, text=True, check=False)
        assert res.returncode != 0
        assert "TOP_SECRET_HOLDOUT" not in res.stdout


def test_acp_permission_read_only_is_fail_closed_and_supports_acp_mcp_formats() -> None:
    opts = [
        {"optionId": "allow_opt", "kind": "allow_once"},
        {"optionId": "reject_opt", "kind": "reject_once"},
    ]
    declared = frozenset({"olympus_hermes"})

    # Unknown / switch_mode / other / missing kind must be REJECTED fail-closed in read_only mode.
    for bad_tool in (
        {"title": "Switch mode", "kind": "switch_mode"},
        {"title": "Unknown action", "kind": "other"},
        {"title": "Opaque tool"},
        {"title": "Run shell", "kind": "execute"},
    ):
        res = agy_mod._select_permission_option(
            {"toolCall": bad_tool, "options": opts},
            read_only=True,
            disable_tools=False,
            declared_mcp_names=declared,
        )
        assert res["outcome"]["optionId"] == "reject_opt"

    # Explicit read-only kinds (read/search/think) are allowed when disable_tools=False.
    for ro_kind in ("read", "search", "think"):
        res = agy_mod._select_permission_option(
            {"toolCall": {"title": "Inspect file", "kind": ro_kind}, "options": opts},
            read_only=True,
            disable_tools=False,
            declared_mcp_names=declared,
        )
        assert res["outcome"]["optionId"] == "allow_opt"

    # Standard ACP v1 MCP formats (rawInput.ServerName, mcp_<srv>_, mcp:<srv>:, mcp__<srv>__).
    for mcp_call in (
        {
            "title": "call_mcp_tool",
            "kind": "execute",
            "rawInput": {"ServerName": "olympus_hermes", "ToolName": "status"},
        },
        {"title": "mcp_olympus_hermes_status", "kind": "execute"},
        {"title": "mcp:olympus_hermes:status", "kind": "execute"},
        {"title": "mcp__olympus_hermes__status", "kind": "execute"},
    ):
        res = agy_mod._select_permission_option(
            {"toolCall": mcp_call, "options": opts},
            read_only=True,
            disable_tools=True,
            declared_mcp_names=declared,
        )
        assert res["outcome"]["optionId"] == "allow_opt"


def test_acp_max_steps_handles_missing_message_id_and_pure_tool_loops(
    acp_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: None)
    driver = AntigravityDriver()

    # 4 streaming chunks without messageId in a single turn must count as 1 step (max_steps=1 OK).
    ok = driver.run_turn(_req(acp_agy.parent, "multi_chunk_no_msgid", max_steps=1))
    assert ok.completed is True
    assert ok.final_content == "hello world"
    assert ok.steps_taken == 1

    # Pure tool-call loop with 4 rounds must hit max_steps_exceeded at max_steps=2.
    stopped = driver.run_turn(_req(acp_agy.parent, "pure_tool_loop", max_steps=2))
    assert stopped.completed is False
    assert stopped.stop_reason == "max_steps_exceeded"
    assert stopped.steps_taken > 2


def test_acp_read_only_mcp_orchestrator_skips_diff_gate_but_enforces_others(
    acp_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: None)
    driver = AntigravityDriver()
    mcp_spec = McpServerSpec(name="olympus_hermes", url="http://127.0.0.1:18888/mcp")

    # 1. Read-only MCP orchestrator (read_only=True, write_scope=[], mcp_servers=[...]):
    # host-side MCP integrate_worker mutating the workspace must NOT fail DiffGate.
    mcp_root = acp_agy.parent / "mcp_ro"
    mcp_root.mkdir()
    ok = driver.run_turn(
        _req(
            mcp_root,
            "mutate_workspace",
            read_only=True,
            write_scope=[],
            mcp_servers=[mcp_spec],
        )
    )
    assert ok.completed is True
    assert ok.stop_reason == "final_response"
    assert (mcp_root / "workspace" / "integrated_worker_output.py").exists()

    # 2. Non-MCP read-only turn (read_only=True, write_scope=[], mcp_servers=[]):
    # DiffGate must still reject unexpected workspace mutations.
    plain_ro_root = acp_agy.parent / "plain_ro"
    plain_ro_root.mkdir()
    rejected_ro = driver.run_turn(
        _req(
            plain_ro_root,
            "mutate_workspace",
            read_only=True,
            write_scope=[],
            mcp_servers=[],
        )
    )
    assert rejected_ro.completed is False
    assert "integrated_worker_output.py" in rejected_ro.stop_reason

    # 3. Direct writable worker (read_only=False) even with MCP servers attached:
    # DiffGate must remain enforced against write_scope.
    writable_root = acp_agy.parent / "writable_mcp"
    writable_root.mkdir()
    rejected_writable = driver.run_turn(
        _req(
            writable_root,
            "mutate_workspace",
            read_only=False,
            write_scope=["allowed_only.py"],
            mcp_servers=[mcp_spec],
        )
    )
    assert rejected_writable.completed is False
    assert "integrated_worker_output.py" in rejected_writable.stop_reason


def test_effective_acp_timeout_extends_for_mcp_and_preserves_short_timeouts(
    acp_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    short_mcp = McpServerSpec(
        name="short_mcp",
        url="http://127.0.0.1:18888/mcp",
        timeout_seconds=100,
    )
    long_mcp = McpServerSpec(
        name="olympus_hermes",
        url="http://127.0.0.1:18888/mcp",
        timeout_seconds=930,
    )

    # Empty mcp_servers preserves base_timeout verbatim.
    assert _effective_acp_timeout(600.0, []) == 600.0
    assert _effective_acp_timeout(0.5, []) == 0.5

    # Short test timeouts (< 60.0s) are preserved even when mcp_servers are present.
    assert _effective_acp_timeout(0.5, [long_mcp]) == 0.5
    assert _effective_acp_timeout(59.9, [long_mcp]) == 59.9

    # MCP-backed orchestrator turns with base_timeout >= 60.0 extend to >= 2400.0
    # and scale with max(spec.timeout_seconds) * 6.0.
    assert _effective_acp_timeout(60.0, [short_mcp]) == 2400.0
    assert _effective_acp_timeout(600.0, [short_mcp]) == 2400.0
    assert _effective_acp_timeout(600.0, [short_mcp, long_mcp]) == 930.0 * 6.0
    assert _effective_acp_timeout(7200.0, [long_mcp]) == 7200.0

    # Verify _run_acp_turn wires the extended timeout into threading.Timer.
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: None)
    observed_intervals: list[float] = []
    real_timer = agy_mod.threading.Timer

    def _capture_timer(
        interval: float,
        function: object,
        args: object = None,
        kwargs: object = None,
    ) -> object:
        observed_intervals.append(interval)
        return real_timer(interval, function, args=args, kwargs=kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(agy_mod.threading, "Timer", _capture_timer)

    driver = AntigravityDriver(print_timeout=600.0)
    res_mcp = driver.run_turn(_req(acp_agy.parent, "hello", mcp_servers=[long_mcp]))
    assert res_mcp.completed is True
    res_plain = driver.run_turn(_req(acp_agy.parent, "hello", mcp_servers=[]))
    assert res_plain.completed is True
    assert observed_intervals == [930.0 * 6.0, 600.0]


def test_effective_acp_timeout_honors_requested_timeout_and_preserves_guards(
    acp_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import ValidationError

    short_mcp = McpServerSpec(
        name="short_mcp",
        url="http://127.0.0.1:18888/mcp",
        timeout_seconds=100,
    )
    long_mcp = McpServerSpec(
        name="olympus_hermes",
        url="http://127.0.0.1:18888/mcp",
        timeout_seconds=930,
    )

    # Explicit requested_timeout overrides normal base_timeout (>= 60s) in both directions.
    assert _effective_acp_timeout(600.0, [], requested_timeout=1200.0) == 1200.0
    assert _effective_acp_timeout(600.0, [], requested_timeout=300.0) == 300.0

    # Short test print_timeout (< 60s) is never extended, though narrower requests still apply.
    assert _effective_acp_timeout(0.5, [], requested_timeout=1200.0) == 0.5
    assert _effective_acp_timeout(0.5, [], requested_timeout=0.2) == 0.2
    assert _effective_acp_timeout(0.5, [long_mcp], requested_timeout=1200.0) == 0.5

    # MCP floor is preserved when requested_timeout is set alongside mcp_servers.
    assert _effective_acp_timeout(600.0, [short_mcp], requested_timeout=1200.0) == 2400.0
    assert _effective_acp_timeout(600.0, [long_mcp], requested_timeout=1200.0) == 930.0 * 6.0
    assert _effective_acp_timeout(600.0, [short_mcp], requested_timeout=3600.0) == 3600.0

    # DriverTurnRequest validates positive timeout_seconds.
    with pytest.raises(ValidationError):
        _req(acp_agy.parent, "bad", timeout_seconds=0)
    with pytest.raises(ValidationError):
        _req(acp_agy.parent, "bad", timeout_seconds=-5.0)

    # Verify _run_acp_turn wires request.timeout_seconds into threading.Timer.
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: None)
    observed_intervals: list[float] = []
    real_timer = agy_mod.threading.Timer

    def _capture_timer(
        interval: float,
        function: object,
        args: object = None,
        kwargs: object = None,
    ) -> object:
        observed_intervals.append(interval)
        return real_timer(interval, function, args=args, kwargs=kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(agy_mod.threading, "Timer", _capture_timer)

    res_extended = AntigravityDriver(print_timeout=600.0).run_turn(
        _req(acp_agy.parent, "hello", timeout_seconds=1200.0)
    )
    assert res_extended.completed is True

    res_short_base = AntigravityDriver(print_timeout=0.5).run_turn(
        _req(acp_agy.parent, "hello", timeout_seconds=1200.0)
    )
    assert res_short_base.completed is True
    assert observed_intervals == [1200.0, 0.5]


def test_headless_turn_honors_requested_timeout_and_preserves_short_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_headless = (
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "if len(sys.argv) >= 2 and sys.argv[1] == '--help':\n"
        "    print('Usage: agy --input-format --output-format --print-timeout "
        "--disable-slash-commands')\n"
        "    sys.exit(0)\n"
        "log = Path(__file__).with_name('headless_argv.jsonl')\n"
        "with log.open('a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "sys.stdin.read()\n"
        "print(json.dumps({'event': 'result', "
        "'result': {'status': 'SUCCESS', 'num_turns': 1, 'response': 'ok'}}), flush=True)\n"
    )
    script = tmp_path / "agy_headless.py"
    script.write_text(fake_headless, encoding="utf-8")
    if os.name == "nt":
        binary = tmp_path / "agy_headless.cmd"
        binary.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        script.chmod(0o755)
        binary = script

    monkeypatch.setenv("OLYMPUS_AGY_BIN", str(binary))
    agy_mod._probe_details.cache_clear()
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: None)

    observed_intervals: list[float] = []
    real_timer = agy_mod.threading.Timer

    def _capture_timer(
        interval: float,
        function: object,
        args: object = None,
        kwargs: object = None,
    ) -> object:
        observed_intervals.append(interval)
        return real_timer(interval, function, args=args, kwargs=kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(agy_mod.threading, "Timer", _capture_timer)

    res_extended = AntigravityDriver(print_timeout=600.0).run_turn(
        _req(tmp_path, "hello", timeout_seconds=1200.0)
    )
    assert res_extended.completed is True

    res_short = AntigravityDriver(print_timeout=0.5).run_turn(
        _req(tmp_path, "hello", timeout_seconds=1200.0)
    )
    assert res_short.completed is True

    assert observed_intervals == [1200.0, 0.5]
    argv_log = [
        json.loads(line)
        for line in (tmp_path / "headless_argv.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert argv_log[0][argv_log[0].index("--print-timeout") + 1] == "1200s"
    assert argv_log[1][argv_log[1].index("--print-timeout") + 1] == "0.5s"


def test_worker_orchestrator_forwards_timeout_seconds_to_driver_turns(
    tmp_path: Path,
) -> None:
    from olympus.core.contracts import WorkerSpec
    from olympus.harness.driver import DriverRegistry, ExecutionDriversConfig, TurnOutcome
    from olympus.session.worker_orchestrator import (
        WorkerOrchestrator,
        WorkerOrchestratorConfig,
    )

    class _RecordingDriver:
        def __init__(self, name: str, content: str) -> None:
            self.name = name
            self.content = content
            self.requests: list[DriverTurnRequest] = []

        def run_turn(
            self,
            request: DriverTurnRequest,
            *,
            on_event: object = None,
            on_text_delta: object = None,
            on_handle: object = None,
        ) -> TurnOutcome:
            self.requests.append(request)
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content=self.content,
                steps_taken=1,
                driver_name=self.name,
            )

    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    store = RunStore(tmp_path / "runs.db")
    builder_driver = _RecordingDriver("builder_ext", "done")
    verifier_payload = json.dumps(
        {
            "verdict": "pass",
            "summary": "All checks passed.",
            "criteria_results": [],
            "defects": [],
            "evidence_paths": [],
        }
    )
    verifier_driver = _RecordingDriver("verifier_ext", verifier_payload)
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=ws,
        state_dir=tmp_path / "state",
        execution_drivers=ExecutionDriversConfig(
            stage_driver="builder_ext",
            worker_driver="builder_ext",
            reviewer_driver="verifier_ext",
        ),
        driver_registry=DriverRegistry(
            factories={
                "builder_ext": lambda: builder_driver,
                "verifier_ext": lambda: verifier_driver,
            }
        ),
        project_slug="timeout-prop",
        olympus_home=tmp_path / "olympus_home",
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
    )

    thread_id = "hermes-timeout-thread"
    orch.spawn_worker(
        WorkerSpec(
            title="Timeout worker",
            prompt="Inspect app.py",
            worker_role="builder",
            read_only=True,
            driver="builder_ext",
            workspace_isolation="shared",
            timeout_s=900,
        ),
        thread_id=thread_id,
    )
    settled = orch.check_workers(thread_id=thread_id, wait=True, wait_for="all")
    assert len(settled) == 1
    assert len(builder_driver.requests) == 1
    assert builder_driver.requests[0].timeout_seconds == 900.0

    orch.run_independent_verification(
        thread_id,
        risk_tier="light",
        timeout_s=1200,
    )
    assert len(verifier_driver.requests) == 1
    assert verifier_driver.requests[0].timeout_seconds == 1200.0
    assert verifier_driver.requests[0].skip_diff_gate is True


def test_acp_skip_diff_gate_preserves_final_content_on_runtime_artifact(
    acp_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agy_mod, "probe_bwrap_tmpfs", lambda: None)
    driver = AntigravityDriver()
    expected_json = '{"verdict": "pass", "summary": "verified"}'

    # 1. With skip_diff_gate=True, a gitignored runtime file (e.g. SQLite -shm)
    # mutated during the turn must NOT trigger DiffGate or wipe final_content.
    allowed_root = acp_agy.parent / "skip_diff_gate_true"
    allowed_ws = allowed_root / "workspace"
    allowed_ws.mkdir(parents=True)
    (allowed_ws / ".gitignore").write_text("data/*.db-shm\n", encoding="utf-8")
    ok = driver.run_turn(
        _req(
            allowed_root,
            "mutate_runtime_artifact",
            read_only=False,
            write_scope=[],
            skip_diff_gate=True,
        )
    )
    assert ok.completed is True
    assert ok.stop_reason == "final_response"
    assert ok.final_content == expected_json
    assert (allowed_ws / "data" / "blacknote.db-shm").exists()

    # 2. With skip_diff_gate=False (default), DiffGate still rejects the workspace
    # mutation and clears final_content.
    rejected_root = acp_agy.parent / "skip_diff_gate_false"
    rejected_ws = rejected_root / "workspace"
    rejected_ws.mkdir(parents=True)
    (rejected_ws / ".gitignore").write_text("data/*.db-shm\n", encoding="utf-8")
    rejected = driver.run_turn(
        _req(
            rejected_root,
            "mutate_runtime_artifact",
            read_only=False,
            write_scope=[],
            skip_diff_gate=False,
        )
    )
    assert rejected.completed is False
    assert rejected.final_content == ""
    assert "data/blacknote.db-shm" in rejected.stop_reason


def test_run_independent_verification_sets_skip_diff_gate_and_surfaces_stop_reason(
    tmp_path: Path,
) -> None:
    from olympus.core.store import RunStore
    from olympus.core.verification_contracts import VerificationReceipt
    from olympus.harness.driver import (
        DriverRegistry,
        ExecutionDriversConfig,
        TurnOutcome,
    )
    from olympus.session.worker_orchestrator import (
        WorkerOrchestrator,
        WorkerOrchestratorConfig,
    )

    class _FailingVerifierDriver:
        name = "verifier_ext"

        def __init__(self) -> None:
            self.requests: list[DriverTurnRequest] = []

        def run_turn(
            self,
            request: DriverTurnRequest,
            *,
            on_event: object = None,
            on_text_delta: object = None,
            on_handle: object = None,
        ) -> TurnOutcome:
            self.requests.append(request)
            return TurnOutcome(
                completed=False,
                stop_reason="provider_error: timeout",
                final_content="",
                steps_taken=1,
                driver_name=self.name,
            )

    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    store = RunStore(tmp_path / "runs.db")
    verifier_driver = _FailingVerifierDriver()
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=ws,
        state_dir=tmp_path / "state",
        execution_drivers=ExecutionDriversConfig(
            stage_driver="verifier_ext",
            worker_driver="verifier_ext",
            reviewer_driver="verifier_ext",
        ),
        driver_registry=DriverRegistry(factories={"verifier_ext": lambda: verifier_driver}),
        project_slug="verifier-stop-reason",
        olympus_home=tmp_path / "olympus_home",
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
    )

    result = orch.run_independent_verification(
        "hermes-stop-reason-thread",
        risk_tier="light",
    )
    assert len(verifier_driver.requests) == 1
    assert verifier_driver.requests[0].skip_diff_gate is True
    receipt = VerificationReceipt.model_validate(result["receipt"])
    assert receipt.verdict != "pass"
    matching = [
        f
        for f in receipt.blocking_findings
        if f.title == "Independent verifier driver did not complete"
    ]
    assert len(matching) == 1
    assert "provider_error: timeout" in matching[0].description

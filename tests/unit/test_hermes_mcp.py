"""Unit tests for Hermes native CLI sessions, HermesMcpBridge, and read-only MCP boundaries."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from olympus.core.contracts import RunMode, RunStatus
from olympus.core.store import RunStore
from olympus.harness.antigravity import AntigravityDriver
from olympus.harness.claude_code import _allowed_tools_for as _claude_allowed_tools_for
from olympus.harness.claude_code import _write_claude_mcp_config
from olympus.harness.codex import _prepare_runtime as _codex_prepare_runtime
from olympus.harness.driver import (
    DriverTarget,
    DriverTurnRequest,
    McpServerSpec,
    TurnOutcome,
)
from olympus.harness.driver_provider import DriverLLMProvider
from olympus.harness.opencode import _build_agent_permissions
from olympus.harness.pi import _PiTurn, _write_pi_mcp_config
from olympus.providers.base import MockLLMProvider
from olympus.providers.types import LLMResponse, UsageStats
from olympus.session import hermes as hermes_mod
from olympus.session.hermes import (
    HermesConfig,
    HermesService,
    HermesToolkit,
    load_workflow_catalog,
)
from olympus.session.hermes_mcp import HermesMcpBridge
from olympus.session.stall_guard import _LoopStallGuard
from olympus.web.projection import _hermes_progress_summary


def _post_json(
    url: str,
    payload: Any,
    *,
    token: str | None = None,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = raw
        return exc.code, parsed


class _FakeNativeMcpDriver:
    """Controllable external driver advertising read-only + MCP support."""

    name = "pi"
    records_usage_internally = True
    supports_read_only = True
    supports_disable_tools = True
    supports_mcp_servers = True

    def __init__(self, handler: Any, *, name: str = "pi") -> None:
        self.name = name
        self._handler = handler
        self.requests: list[DriverTurnRequest] = []

    def run_turn(self, request: DriverTurnRequest, **kwargs: Any) -> TurnOutcome:
        del kwargs
        self.requests.append(request)
        return self._handler(request)


class _FakeNoMcpDriver:
    """External driver without MCP support: Hermes must fall back to provider.complete."""

    name = "zcode"
    records_usage_internally = True
    supports_read_only = True
    supports_disable_tools = True
    supports_mcp_servers = False

    def __init__(self) -> None:
        self.requests: list[DriverTurnRequest] = []

    def run_turn(self, request: DriverTurnRequest, **kwargs: Any) -> TurnOutcome:
        del kwargs
        self.requests.append(request)
        return TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content=json.dumps({"content": "Fallback reply", "tool_calls": []}),
            steps_taken=1,
            total_input_tokens=10,
            total_output_tokens=5,
            driver_name=self.name,
        )


def test_hermes_mcp_bridge_exposes_tools_enforces_hook_stall_guard_and_telemetry(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "README.md").write_text("# Demo Repo\nhello world\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("do not read\n", encoding="utf-8")

    store = RunStore(tmp_path / "state" / "olympus.db")
    catalog = load_workflow_catalog()
    toolkit = HermesToolkit(
        store=store,
        catalog=catalog,
        run_dispatcher=None,
        workspace_root=ws,
    )

    observed_calls: list[tuple[str, bool, str]] = []
    guard = _LoopStallGuard(
        repeat_call_threshold=2,
        repeat_error_threshold=2,
        no_progress_threshold=5,
        post_pivot_grace=0,
        max_pivots=1,
    )

    with HermesMcpBridge(
        toolkit=toolkit,
        stall_guard=guard,
        on_tool_call=lambda name, _args, out, ok: observed_calls.append((name, ok, out)),
    ) as bridge:
        # Unauthenticated request rejected
        status, _ = _post_json(bridge.mcp_url, {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert status == 401

        # Initialize + tools/list
        status, init_resp = _post_json(
            bridge.mcp_url,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            token=bridge.token,
        )
        assert status == 200
        assert init_resp["result"]["serverInfo"]["name"] == "olympus-hermes"

        status, list_resp = _post_json(
            bridge.mcp_url,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            token=bridge.token,
        )
        assert status == 200
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        assert {"list_workflows", "list_runs", "dispatch_run", "read_file"} <= tool_names

        # Valid read-only MCP tool call succeeds
        status, read_resp = _post_json(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "read_file", "arguments": {"path": str(ws / "README.md")}},
            },
            token=bridge.token,
        )
        assert status == 200
        assert read_resp["result"]["isError"] is False
        assert "Demo Repo" in read_resp["result"]["content"][0]["text"]

        # pre_tool_hook blocks workspace escape
        status, blocked_resp = _post_json(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "read_file", "arguments": {"path": str(outside)}},
            },
            token=bridge.token,
        )
        assert status == 200
        assert blocked_resp["result"]["isError"] is True
        assert "BLOCKED:" in blocked_resp["result"]["content"][0]["text"]
        assert "escapes workspace root" in blocked_resp["result"]["content"][0]["text"]

        # Repeated identical calls trigger _LoopStallGuard pivot then halt
        for req_id in (5, 6, 7):
            _post_json(
                bridge.mcp_url,
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": "list_workflows", "arguments": {}},
                },
                token=bridge.token,
            )
        assert bridge.stall_halt is not None
        assert bridge.stall_halt.reason == "repeated_call"

        # Subsequent call after halt is rejected immediately
        status, halted_resp = _post_json(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "list_runs", "arguments": {}},
            },
            token=bridge.token,
        )
        assert status == 200
        assert halted_resp["result"]["isError"] is True
        assert "[STALL GUARD HALT]" in halted_resp["result"]["content"][0]["text"]

    assert len(observed_calls) >= 5
    assert observed_calls[0][0] == "read_file"
    assert observed_calls[0][1] is True
    assert observed_calls[1][0] == "read_file"
    assert observed_calls[1][1] is False


def test_hermes_native_cli_mcp_turn_read_only_boundary_and_realtime_sqlite_events(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")
    live_events: list[dict[str, Any]] = []
    mid_turn_db_events: list[str] = []

    def _handle_turn(request: DriverTurnRequest) -> TurnOutcome:
        # Strict read-only physical boundary assertions
        assert request.actor == "hermes"
        assert request.read_only is True
        assert request.disable_tools is False
        assert request.write_scope == []
        assert request.strict_scope is True
        assert request.host_exec_mode is False
        assert request.isolation_profile == "hermetic"
        assert request.session_dir is not None
        assert not request.session_dir.resolve().is_relative_to(ws.resolve())
        assert request.session_dir.resolve().is_relative_to(olympus_home.resolve())
        assert len(request.mcp_servers) == 1
        mcp = request.mcp_servers[0]
        assert mcp.name == "olympus_hermes"
        assert mcp.url is not None
        token = request.extra_env["OLYMPUS_HERMES_MCP_TOKEN"]

        # Call list_workflows over real HTTP MCP mid-turn
        status, resp = _post_json(
            mcp.url,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_workflows", "arguments": {}},
            },
            token=token,
        )
        assert status == 200
        assert resp["result"]["isError"] is False

        # Verify SQLite ALREADY received the live hermes.tool_called event BEFORE turn ends
        runs = store.list_runs(limit=20, workspace_root=ws)
        orch_runs = [r for r in runs if r.get("workflow_name") == "hermes_orchestrator"]
        assert len(orch_runs) == 1
        evts = store.list_events(str(orch_runs[0]["run_id"]))
        mid_turn_db_events.extend(e.event_type for e in evts)

        # Persist mock Pi session JSONL file
        request.session_dir.mkdir(parents=True, exist_ok=True)
        (request.session_dir / "session.jsonl").write_text(
            json.dumps({"type": "session", "id": request.session_id}) + "\n",
            encoding="utf-8",
        )
        return TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content="Checked available workflows via Hermes MCP.",
            steps_taken=2,
            total_input_tokens=120,
            total_output_tokens=45,
            driver_name="pi",
            session_id=request.session_id,
            native_session_persisted=True,
        )

    fake_driver = _FakeNativeMcpDriver(_handle_turn)
    provider = DriverLLMProvider(
        target=DriverTarget(
            driver="pi",
            model="gemini-4-neon",
            pi_provider="google-ai-ultra",
            thinking_level="high",
        ),
        workspace_root=ws,
        driver=fake_driver,
        actor="hermes",
    )
    service = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(
            workspace_root=ws,
            olympus_home=olympus_home,
            caller_mode="zeus_supervised",
            enable_worker_orchestration=True,
            on_tool_event=live_events.append,
        ),
    )
    try:
        turn, _ = service.send_message("Inspect available workflows")
    finally:
        service.close()

    assert turn.stop_reason == "completed"
    assert turn.input_tokens == 120
    assert turn.output_tokens == 45
    assert "hermes.tool_called" in mid_turn_db_events
    assert len(live_events) == 1
    assert live_events[0]["tool_name"] == "list_workflows"
    assert live_events[0]["ok"] is True
    assert any(entry["tool"] == "list_workflows" for entry in turn.assistant_message.tool_trace)

    # Verify projection formats live hermes.tool_called cleanly
    summary = _hermes_progress_summary(
        "hermes.tool_called",
        {"tool_name": "list_workflows", "ok": True},
        actor="hermes",
        worker_roles={},
    )
    assert summary == "Hermes 调用 list_workflows"


def test_hermes_session_dir_warm_resume_driver_switch_and_corruption_sqlite_rebuild(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")
    captured_prompts: list[tuple[str, str, Path]] = []

    def _make_driver(driver_name: str) -> _FakeNativeMcpDriver:
        def _handler(request: DriverTurnRequest) -> TurnOutcome:
            assert request.session_dir is not None
            captured_prompts.append((driver_name, request.user_prompt, request.session_dir))
            request.session_dir.mkdir(parents=True, exist_ok=True)
            (request.session_dir / "session.jsonl").write_text(
                json.dumps({"type": "session", "id": request.session_id}) + "\n",
                encoding="utf-8",
            )
            return TurnOutcome(
                completed=True,
                stop_reason="final_response",
                final_content=f"Reply from {driver_name}: ok",
                steps_taken=1,
                total_input_tokens=15,
                total_output_tokens=10,
                driver_name=driver_name,
                session_id=request.session_id,
                native_session_persisted=True,
            )

        return _FakeNativeMcpDriver(_handler, name=driver_name)

    pi_driver = _make_driver("pi")
    pi_provider = DriverLLMProvider(
        target=DriverTarget(driver="pi", model="model-a", thinking_level="high"),
        workspace_root=ws,
        driver=pi_driver,
        actor="hermes",
    )
    service = HermesService(
        store=store,
        provider=pi_provider,
        config=HermesConfig(workspace_root=ws, olympus_home=olympus_home),
    )

    # Turn 1: cold start sends full prompt and creates session cache under $OLYMPUS_HOME
    turn1, _ = service.send_message("First question about architecture")
    thread_id = turn1.thread.thread_id
    first_session_dir = captured_prompts[0][2]
    assert first_session_dir.is_dir()
    assert (first_session_dir / ".session_meta.json").is_file()
    assert "First question about architecture" in captured_prompts[0][1]

    # Turn 2: warm resume sends only incremental prompt and reuses exact session_dir
    service.send_message("Second follow-up question", thread_id=thread_id)
    assert captured_prompts[1][2] == first_session_dir
    assert captured_prompts[1][1] == "Second follow-up question"
    assert "First question about architecture" not in captured_prompts[1][1]

    # Corrupt session_dir JSONL -> Turn 3 must wipe cache and rebuild history from SQLite!
    (first_session_dir / "session.jsonl").write_text("{corrupted-json\n", encoding="utf-8")
    service.send_message("Third question after corruption", thread_id=thread_id)
    assert captured_prompts[2][2] == first_session_dir
    assert "First question about architecture" in captured_prompts[2][1]
    assert "Second follow-up question" in captured_prompts[2][1]
    assert "Third question after corruption" in captured_prompts[2][1]

    # Switch driver/model -> isolated session_dir + rebuilt from SQLite history!
    oc_driver = _make_driver("opencode")
    oc_provider = DriverLLMProvider(
        target=DriverTarget(driver="opencode", model="model-b", thinking_level="high"),
        workspace_root=ws,
        driver=oc_driver,
        actor="hermes",
    )
    service_switched = HermesService(
        store=store,
        provider=oc_provider,
        config=HermesConfig(workspace_root=ws, olympus_home=olympus_home),
    )
    service_switched.send_message("Fourth question on switched driver", thread_id=thread_id)
    switched_session_dir = captured_prompts[3][2]
    assert switched_session_dir != first_session_dir
    assert "opencode" in str(switched_session_dir)
    assert "First question about architecture" in captured_prompts[3][1]
    assert "Fourth question on switched driver" in captured_prompts[3][1]


def test_hermes_native_cli_transient_retry_preserves_thinking_level_no_silent_downgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")
    monkeypatch.setattr(hermes_mod, "_sleep_transient_retry", lambda _attempt: None)

    seen_thinking_levels: list[str | None] = []
    call_count = 0

    def _flaky_handler(request: DriverTurnRequest) -> TurnOutcome:
        nonlocal call_count
        call_count += 1
        seen_thinking_levels.append(request.thinking_level)
        if call_count == 1:
            raise RuntimeError("Interaction ended with status failed: connection reset by peer")
        if call_count == 2:
            return TurnOutcome(
                completed=False,
                stop_reason="stream_error: 503 service unavailable",
                final_content="",
                steps_taken=1,
                total_input_tokens=5,
                total_output_tokens=0,
                driver_name="pi",
            )
        return TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content="Recovered cleanly on third attempt.",
            steps_taken=1,
            total_input_tokens=30,
            total_output_tokens=15,
            driver_name="pi",
        )

    fake_driver = _FakeNativeMcpDriver(_flaky_handler)
    provider = DriverLLMProvider(
        target=DriverTarget(
            driver="pi",
            model="gemini-4-neon",
            pi_provider="google-ai-ultra",
            thinking_level="high",
        ),
        workspace_root=ws,
        driver=fake_driver,
        actor="hermes",
    )
    service = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(
            workspace_root=ws,
            olympus_home=olympus_home,
            thinking_level="high",
        ),
    )

    turn, _ = service.send_message("Run retry test")
    assert turn.stop_reason == "completed"
    assert turn.assistant_message.content == "Recovered cleanly on third attempt."
    assert call_count == 3
    assert seen_thinking_levels == ["high", "high", "high"]


def test_hermes_fallback_for_fake_llm_provider_and_non_mcp_drivers(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    store = RunStore(tmp_path / "state" / "olympus.db")

    # 1. MockLLMProvider uses legacy provider.complete loop seamlessly
    fake_llm = MockLLMProvider(
        responder=lambda _msgs, _tools: LLMResponse(
            content="Direct FakeLLMProvider reply",
            usage=UsageStats(input_tokens=12, output_tokens=6),
        )
    )
    svc_fake = HermesService(store=store, provider=fake_llm, config=HermesConfig(workspace_root=ws))
    turn1, _ = svc_fake.send_message("Hello fake provider")
    assert turn1.stop_reason == "completed"
    assert turn1.assistant_message.content == "Direct FakeLLMProvider reply"

    # 2. Driver without supports_mcp_servers falls back to DriverLLMProvider.complete
    no_mcp_driver = _FakeNoMcpDriver()
    no_mcp_provider = DriverLLMProvider(
        target=DriverTarget(driver="zcode", model="test-model"),
        workspace_root=ws,
        driver=no_mcp_driver,
        actor="hermes",
    )
    svc_no_mcp = HermesService(
        store=store,
        provider=no_mcp_provider,
        config=HermesConfig(workspace_root=ws, olympus_home=tmp_path / "olympus_home"),
    )
    turn2, _ = svc_no_mcp.send_message("Hello non-MCP driver")
    assert turn2.stop_reason == "completed"
    assert turn2.assistant_message.content == "Fallback reply"
    assert len(no_mcp_driver.requests) == 1
    assert no_mcp_driver.requests[0].disable_tools is True
    assert no_mcp_driver.requests[0].mcp_servers == []


def test_driver_read_only_mcp_permissions_across_pi_opencode_claude_and_antigravity(
    tmp_path: Path,
) -> None:
    mcp_spec = McpServerSpec(
        name="olympus_hermes",
        transport="http",
        url="http://127.0.0.1:45679/mcp",
        bearer_token_env_var="OLYMPUS_HERMES_MCP_TOKEN",
        exposure="direct",
        timeout_seconds=300,
    )

    # 1. Pi hermetic + MCP links ONLY auth.json & models-store.json (no extensions/ambient mcp)
    fake_home = tmp_path / "home"
    ambient_pi = fake_home / ".pi" / "agent"
    ambient_pi.mkdir(parents=True)
    (ambient_pi / "auth.json").write_text('{"google-ai-ultra": {"access": "tok"}}\n')
    (ambient_pi / "models-store.json").write_text("{}\n")
    (ambient_pi / "mcp.json").write_text('{"mcpServers": {"ambient": {"url": "http://bad"}}}\n')
    (ambient_pi / "extensions").mkdir()
    pi_env = {"HOME": str(fake_home)}
    pi_cfg_dir = _write_pi_mcp_config(
        env=pi_env,
        cfg_dir=None,
        mcp_servers=[mcp_spec],
        isolation_profile="hermetic",
    )
    assert pi_cfg_dir is not None
    assert (pi_cfg_dir / "auth.json").is_symlink()
    assert (pi_cfg_dir / "models-store.json").is_symlink()
    assert not (pi_cfg_dir / "extensions").exists()
    written_mcp = json.loads((pi_cfg_dir / "mcp.json").read_text(encoding="utf-8"))
    assert list(written_mcp["mcpServers"].keys()) == ["olympus_hermes"]

    # 1b. Pi hermetic + read_only + MCP enables builtin:mcp and mcp__<name>__* while blocking writes
    pi_req = DriverTurnRequest(
        workspace_path=tmp_path,
        env_root=tmp_path,
        system_prompt="hermes",
        user_prompt="inspect",
        actor="hermes",
        read_only=True,
        write_scope=[],
        strict_scope=True,
        isolation_profile="hermetic",
        mcp_servers=[mcp_spec],
    )
    pi_turn = _PiTurn(
        request=pi_req,
        binary="pi",
        supports_rpc=True,
        store=None,
        run_id=None,
        provider=None,
        cancel_grace_seconds=3.0,
        term_grace_seconds=2.0,
        scope_guard_path=tmp_path / "missing_scope_guard.ts",
        emit=None,
    )
    pi_argv = pi_turn._build_command()
    assert "--no-extensions" in pi_argv
    assert "--no-mcp" not in pi_argv
    ext_idx = pi_argv.index("--extension")
    assert pi_argv[ext_idx + 1] == "builtin:mcp"
    tools_idx = pi_argv.index("--tools")
    assert "mcp__olympus_hermes__*" in pi_argv[tools_idx + 1].split(",")
    excl_idx = pi_argv.index("--exclude-tools")
    for forbidden in ("bash", "write", "edit"):
        assert forbidden in pi_argv[excl_idx + 1].split(",")

    # 2. OpenCode read_only=True keeps "*": "deny" for write/bash while allowing mounted MCP tools
    oc_req = DriverTurnRequest(
        workspace_path=tmp_path,
        env_root=tmp_path,
        system_prompt="hermes",
        user_prompt="inspect",
        actor="hermes",
        read_only=True,
        write_scope=[],
        strict_scope=True,
        mcp_servers=[mcp_spec],
    )
    oc_perms = _build_agent_permissions(oc_req)
    assert oc_perms["*"] == "deny"
    assert oc_perms["read"] == "allow"
    assert oc_perms["external_directory"] == "deny"
    assert oc_perms["olympus_hermes_*"] == "allow"
    assert oc_perms["olympus_hermes"] == "allow"

    # 3. Claude Code read_only=True allows mcp__olympus_hermes__* and writes --mcp-config
    claude_allowed = _claude_allowed_tools_for(oc_req)
    assert "Read" in claude_allowed
    assert "Write" not in claude_allowed
    assert "Bash" not in claude_allowed
    assert "mcp__olympus_hermes__*" in claude_allowed
    claude_mcp_file = _write_claude_mcp_config(
        oc_req, {"OLYMPUS_HERMES_MCP_TOKEN": "secret-token"}
    )
    assert claude_mcp_file is not None
    claude_mcp_doc = json.loads(claude_mcp_file.read_text(encoding="utf-8"))
    assert claude_mcp_doc["mcpServers"]["olympus_hermes"]["type"] == "http"
    assert (
        claude_mcp_doc["mcpServers"]["olympus_hermes"]["headers"]["Authorization"]
        == "Bearer secret-token"
    )

    # 4. Antigravity (ACP) is a first-class read-only MCP control-plane driver,
    # while an instance pointing to an unavailable / non-ACP binary fails closed.
    from olympus.harness.antigravity import (
        _build_acp_mcp_servers,
        _select_permission_option,
    )

    assert AntigravityDriver.supports_read_only is True
    assert AntigravityDriver.supports_mcp_servers is True
    missing_agy = AntigravityDriver(binary=str(tmp_path / "missing-agy"))
    assert missing_agy.supports_read_only is False
    assert missing_agy.supports_mcp_servers is False

    acp_mcp = _build_acp_mcp_servers(
        oc_req.mcp_servers, {"OLYMPUS_HERMES_MCP_TOKEN": "secret-token"}
    )
    assert acp_mcp == [
        {
            "type": "http",
            "name": "olympus_hermes",
            "url": oc_req.mcp_servers[0].url,
            "headers": [{"name": "Authorization", "value": "Bearer secret-token"}],
        }
    ]
    perm_opts = [
        {"optionId": "allow_opt", "kind": "allow_once"},
        {"optionId": "reject_opt", "kind": "reject_once"},
    ]
    write_decision = _select_permission_option(
        {"toolCall": {"name": "write_file", "kind": "edit"}, "options": perm_opts},
        read_only=True,
        disable_tools=False,
        declared_mcp_names=frozenset({"olympus_hermes"}),
    )
    mcp_decision = _select_permission_option(
        {
            "toolCall": {
                "name": "call_mcp_tool",
                "kind": "execute",
                "args": {"ServerName": "olympus_hermes", "ToolName": "list_runs"},
            },
            "options": perm_opts,
        },
        read_only=True,
        disable_tools=True,
        declared_mcp_names=frozenset({"olympus_hermes"}),
    )
    assert write_decision["outcome"]["optionId"] == "reject_opt"
    assert mcp_decision["outcome"]["optionId"] == "allow_opt"


def test_hermes_existing_orch_run_receives_live_mcp_tool_event_in_standalone_mode(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")

    # Pre-create thread + existing backing orchestrator run
    def _handler(request: DriverTurnRequest) -> TurnOutcome:
        mcp = request.mcp_servers[0]
        assert mcp.url is not None
        token = request.extra_env["OLYMPUS_HERMES_MCP_TOKEN"]
        status, resp = _post_json(
            mcp.url,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_runs", "arguments": {}},
            },
            token=token,
        )
        assert status == 200
        assert resp["result"]["isError"] is False
        return TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content="Listed runs.",
            steps_taken=1,
            total_input_tokens=10,
            total_output_tokens=5,
            driver_name="pi",
        )

    provider = DriverLLMProvider(
        target=DriverTarget(driver="pi", model="gemini-4-neon"),
        workspace_root=ws,
        driver=_FakeNativeMcpDriver(_handler),
        actor="hermes",
    )
    service = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(
            workspace_root=ws,
            olympus_home=olympus_home,
            enable_worker_orchestration=True,
        ),
    )
    thread = service.get_or_create_thread()
    orch_run_id = store.create_run(
        title=f"Hermes orchestration ({thread.thread_id})",
        mode=RunMode.EXECUTION,
        workflow_name="hermes_orchestrator",
        workspace_root=str(ws.resolve()),
    )
    store.set_run_status(orch_run_id, RunStatus.RUNNING, expected_revision=1, actor="hermes")

    try:
        turn, _ = service.send_message("Check runs", thread_id=thread.thread_id)
    finally:
        service.close()

    assert turn.stop_reason == "completed"
    events = store.list_events(orch_run_id)
    tool_events = [e for e in events if e.event_type == "hermes.tool_called"]
    assert len(tool_events) == 1
    assert tool_events[0].payload["tool_name"] == "list_runs"
    assert tool_events[0].payload["ok"] is True


def test_hermes_warm_resume_runtime_failure_wipes_session_and_rebuilds_from_sqlite(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")
    seen_prompts: list[str] = []
    call_idx = 0

    def _handler(request: DriverTurnRequest) -> TurnOutcome:
        nonlocal call_idx
        call_idx += 1
        seen_prompts.append(request.user_prompt)
        assert request.session_dir is not None
        if call_idx == 2:
            # Simulate warm resume failure on turn 2 first attempt
            return TurnOutcome(
                completed=False,
                stop_reason="session_corrupt: failed to resume session",
                final_content="",
                steps_taken=1,
                total_input_tokens=0,
                total_output_tokens=0,
                driver_name="pi",
            )
        request.session_dir.mkdir(parents=True, exist_ok=True)
        (request.session_dir / "session.jsonl").write_text(
            json.dumps({"type": "session", "id": request.session_id}) + "\n",
            encoding="utf-8",
        )
        return TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content=f"Turn ok ({call_idx})",
            steps_taken=1,
            total_input_tokens=20,
            total_output_tokens=10,
            driver_name="pi",
            session_id=request.session_id,
            native_session_persisted=True,
        )

    provider = DriverLLMProvider(
        target=DriverTarget(driver="pi", model="gemini-4-neon", thinking_level="high"),
        workspace_root=ws,
        driver=_FakeNativeMcpDriver(_handler),
        actor="hermes",
    )
    service = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(workspace_root=ws, olympus_home=olympus_home),
    )

    t1, _ = service.send_message("Initial context from SQLite")
    t2, _ = service.send_message("Second turn with resume failure", thread_id=t1.thread.thread_id)
    assert t2.stop_reason == "completed"
    assert call_idx == 3
    # Attempt 2 was warm incremental; attempt 3 rebuilt full SQLite history!
    assert seen_prompts[1] == "Second turn with resume failure"
    assert "Initial context from SQLite" in seen_prompts[2]
    assert "Second turn with resume failure" in seen_prompts[2]


def test_hermes_stdio_mcp_proxy_forwards_jsonrpc(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    store = RunStore(tmp_path / "state" / "olympus.db")
    toolkit = HermesToolkit(
        store=store,
        catalog=load_workflow_catalog(),
        run_dispatcher=None,
        workspace_root=ws,
    )
    with HermesMcpBridge(toolkit=toolkit) as bridge:
        env = dict(os.environ)
        env["OLYMPUS_HERMES_MCP_URL"] = bridge.mcp_url
        env["OLYMPUS_HERMES_MCP_TOKEN"] = bridge.token
        rpc_lines = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            + "\n"
        )
        proc = subprocess.run(
            [sys.executable, "-m", "olympus.session.hermes_mcp"],
            input=rpc_lines,
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        assert len(responses) == 2
        assert responses[0]["result"]["serverInfo"]["name"] == "olympus-hermes"
        tool_names = {t["name"] for t in responses[1]["result"]["tools"]}
        assert "list_workflows" in tool_names


def test_hermes_unbound_disables_native_tools_and_holdout_vault_sets_masks(
    tmp_path: Path,
) -> None:
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")
    seen_unbound: list[DriverTurnRequest] = []

    def _unbound_handler(request: DriverTurnRequest) -> TurnOutcome:
        seen_unbound.append(request)
        return TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content="Unbound reply",
            steps_taken=1,
            total_input_tokens=5,
            total_output_tokens=5,
            driver_name="pi",
        )

    unbound_provider = DriverLLMProvider(
        target=DriverTarget(driver="pi", model="gemini-helium", thinking_level="high"),
        workspace_root=tmp_path,
        driver=_FakeNativeMcpDriver(_unbound_handler),
        actor="hermes",
    )
    svc_unbound = HermesService(
        store=store,
        provider=unbound_provider,
        config=HermesConfig(workspace_root=None, olympus_home=olympus_home),
    )
    t_unbound, _ = svc_unbound.send_message("Unbound question")
    assert t_unbound.stop_reason == "completed"
    assert len(seen_unbound) == 1
    assert seen_unbound[0].disable_tools is True
    assert len(seen_unbound[0].mcp_servers) == 1

    # Verify drivers keep mounted MCP tools when disable_tools=True + mcp_servers non-empty
    mcp_spec = seen_unbound[0].mcp_servers[0]
    pi_turn = _PiTurn(
        request=seen_unbound[0],
        binary="pi",
        supports_rpc=True,
        store=None,
        run_id=None,
        provider=None,
        cancel_grace_seconds=3.0,
        term_grace_seconds=2.0,
        scope_guard_path=tmp_path / "missing_scope_guard.ts",
        emit=None,
    )
    pi_argv = pi_turn._build_command()
    assert "--no-tools" not in pi_argv
    assert pi_argv[pi_argv.index("--tools") + 1] == "mcp__olympus_hermes__*"
    assert "read" in pi_argv[pi_argv.index("--exclude-tools") + 1].split(",")
    oc_perms = _build_agent_permissions(seen_unbound[0])
    assert oc_perms["*"] == "deny"
    assert oc_perms["olympus_hermes_*"] == "allow"
    assert "read" not in oc_perms
    assert _claude_allowed_tools_for(seen_unbound[0]) == ("mcp__olympus_hermes__*",)

    # Verify Codex read_only + MCP disables shell_tool/unified_exec
    ws = tmp_path / "repo"
    ws.mkdir()
    codex_state = tmp_path / "codex_state"
    codex_state.mkdir()
    codex_req = DriverTurnRequest(
        workspace_path=ws,
        env_root=ws,
        system_prompt="hermes",
        user_prompt="inspect",
        actor="hermes",
        read_only=True,
        write_scope=[],
        strict_scope=True,
        strip_olympus_home=True,
        mcp_servers=[mcp_spec],
    )
    _codex_prepare_runtime(codex_req, codex_state, api_key="")
    codex_cfg = (codex_state / "config.toml").read_text(encoding="utf-8")
    assert "shell_tool = false" in codex_cfg
    assert "unified_exec = false" in codex_cfg
    assert "[mcp_servers.olympus_hermes]" in codex_cfg

    # Verify holdout vault masks + strip_olympus_home when orchestrator has holdout isolation
    holdout_root = olympus_home / "projects" / "demo-proj" / "verification"
    holdout_root.mkdir(parents=True)
    (holdout_root / "suite.json").write_text("{}\n", encoding="utf-8")
    seen_bound: list[DriverTurnRequest] = []

    def _bound_handler(request: DriverTurnRequest) -> TurnOutcome:
        seen_bound.append(request)
        return TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content="Bound reply",
            steps_taken=1,
            total_input_tokens=5,
            total_output_tokens=5,
            driver_name="pi",
        )

    bound_provider = DriverLLMProvider(
        target=DriverTarget(driver="pi", model="gemini-helium", thinking_level="high"),
        workspace_root=ws,
        driver=_FakeNativeMcpDriver(_bound_handler),
        actor="hermes",
    )
    svc_bound = HermesService(
        store=RunStore(tmp_path / "state2" / "olympus.db"),
        provider=bound_provider,
        config=HermesConfig(
            workspace_root=ws,
            olympus_home=olympus_home,
            project_slug="demo-proj",
            enable_worker_orchestration=True,
        ),
    )
    try:
        t_bound, _ = svc_bound.send_message("Check repo")
    finally:
        svc_bound.close()
    assert t_bound.stop_reason == "completed"
    assert seen_bound[0].strip_olympus_home is True
    assert str(holdout_root.resolve()) in seen_bound[0].masked_host_paths


def test_hermes_no_replay_after_side_effect_and_clean_cold_retry_and_preserve_warm_on_auth_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    olympus_home = tmp_path / "olympus_home"
    monkeypatch.setattr(hermes_mod, "_sleep_transient_retry", lambda _attempt: None)

    # 1. Non-idempotent side-effect tool succeeded -> must NOT replay on subsequent stream drop
    store1 = RunStore(tmp_path / "state1" / "olympus.db")
    dispatched: list[str] = []
    calls_1 = 0

    def _side_effect_then_drop(request: DriverTurnRequest) -> TurnOutcome:
        nonlocal calls_1
        calls_1 += 1
        mcp = request.mcp_servers[0]
        assert mcp.url is not None
        status, resp = _post_json(
            mcp.url,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "dispatch_run",
                    "arguments": {
                        "workflow_name": "investigate",
                        "title": "Investigate issue",
                        "raw_input": "Investigate why tests failed",
                        "rationale": "Run read-only investigation",
                    },
                },
            },
            token=request.extra_env["OLYMPUS_HERMES_MCP_TOKEN"],
        )
        assert status == 200
        assert resp["result"]["isError"] is False
        dispatched.append("ok")
        return TurnOutcome(
            completed=False,
            stop_reason="stream_error: 503 service unavailable",
            final_content="",
            steps_taken=1,
            total_input_tokens=10,
            total_output_tokens=0,
            driver_name="pi",
        )

    svc1 = HermesService(
        store=store1,
        provider=DriverLLMProvider(
            target=DriverTarget(driver="pi", model="gemini-4-neon", thinking_level="high"),
            workspace_root=ws,
            driver=_FakeNativeMcpDriver(_side_effect_then_drop),
            actor="hermes",
        ),
        config=HermesConfig(workspace_root=ws, olympus_home=olympus_home),
    )
    t1, _ = svc1.send_message("Dispatch investigation")
    assert calls_1 == 1
    assert len(dispatched) == 1
    assert t1.stop_reason.startswith("provider_error:")
    assert len(t1.dispatched_runs) == 1

    # 2. Cold-start transient retry cleans partial session_dir before Attempt 2
    store2 = RunStore(tmp_path / "state2" / "olympus.db")
    partial_present_on_retry: list[bool] = []
    calls_2 = 0

    def _cold_partial_then_ok(request: DriverTurnRequest) -> TurnOutcome:
        nonlocal calls_2
        calls_2 += 1
        assert request.session_dir is not None
        if calls_2 == 1:
            request.session_dir.mkdir(parents=True, exist_ok=True)
            (request.session_dir / "partial.jsonl").write_text("{truncated", encoding="utf-8")
            return TurnOutcome(
                completed=False,
                stop_reason="stream_error: 503 service unavailable",
                final_content="",
                steps_taken=1,
                total_input_tokens=5,
                total_output_tokens=0,
                driver_name="pi",
            )
        partial_present_on_retry.append((request.session_dir / "partial.jsonl").exists())
        request.session_dir.mkdir(parents=True, exist_ok=True)
        (request.session_dir / "session.jsonl").write_text(
            json.dumps({"type": "session", "id": request.session_id}) + "\n",
            encoding="utf-8",
        )
        return TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content="Clean retry succeeded.",
            steps_taken=1,
            total_input_tokens=15,
            total_output_tokens=10,
            driver_name="pi",
            session_id=request.session_id,
            native_session_persisted=True,
        )

    svc2 = HermesService(
        store=store2,
        provider=DriverLLMProvider(
            target=DriverTarget(driver="pi", model="gemini-4-neon", thinking_level="high"),
            workspace_root=ws,
            driver=_FakeNativeMcpDriver(_cold_partial_then_ok),
            actor="hermes",
        ),
        config=HermesConfig(workspace_root=ws, olympus_home=olympus_home),
    )
    t2, _ = svc2.send_message("Cold retry test")
    assert t2.stop_reason == "completed"
    assert partial_present_on_retry == [False]

    # 3. Permanent auth error on warm session does NOT wipe healthy session_dir
    warm_calls = 0

    def _warm_auth_fail(request: DriverTurnRequest) -> TurnOutcome:
        nonlocal warm_calls
        warm_calls += 1
        return TurnOutcome(
            completed=False,
            stop_reason="provider_error: HTTP 401 unauthorized invalid_api_key",
            final_content="",
            steps_taken=1,
            total_input_tokens=0,
            total_output_tokens=0,
            driver_name="pi",
        )

    svc2_auth_fail = HermesService(
        store=store2,
        provider=DriverLLMProvider(
            target=DriverTarget(driver="pi", model="gemini-4-neon", thinking_level="high"),
            workspace_root=ws,
            driver=_FakeNativeMcpDriver(_warm_auth_fail),
            actor="hermes",
        ),
        config=HermesConfig(workspace_root=ws, olympus_home=olympus_home),
    )
    t3, _ = svc2_auth_fail.send_message("Warm auth error", thread_id=t2.thread.thread_id)
    assert warm_calls == 1
    assert t3.stop_reason.startswith("provider_error:")
    session_metas = list((olympus_home / "hermes_sessions").rglob(".session_meta.json"))
    assert len(session_metas) == 1

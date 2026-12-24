"""Unit & integration tests for Zeus standard MCP bridge, confirmation cards, and driver wiring."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from olympus.core.global_contracts import HOST_EXEC_APPROVAL_PAUSE_KIND
from olympus.harness.codebuddy import _prepare_codebuddy_runtime
from olympus.harness.codex import _prepare_runtime as _prepare_codex_runtime
from olympus.harness.driver import DriverTurnRequest, McpServerSpec, TurnOutcome
from olympus.harness.opencode import _build_agent_permissions, _prepare_opencode_runtime
from olympus.harness.pi import _write_pi_mcp_config
from olympus.providers.base import MockLLMProvider
from olympus.session.zeus import ZEUS_TOOL_NAMES, ZeusConfig, ZeusService, ZeusToolkit
from olympus.session.zeus_mcp import (
    REQUEST_USER_CONFIRMATION_TOOL,
    HostApprovalBroker,
    ZeusMcpBridge,
)


def _http_post(
    url: str,
    payload: dict[str, Any],
    *,
    token: str | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8").strip()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8").strip()
        return exc.code, json.loads(raw) if raw else {}


def _make_zeus(tmp_path: Path, **kwargs: Any) -> ZeusService:
    return ZeusService(
        provider=MockLLMProvider(),
        config=ZeusConfig(
            olympus_home=tmp_path / "olympus_home",
            allowed_roots=(tmp_path,),
            auto_distill_on_gap=False,
        ),
        **kwargs,
    )


def test_mcp_bridge_auth_protocol_tools_and_policy_endpoints(tmp_path: Path) -> None:
    zeus = _make_zeus(tmp_path)
    thread = zeus.get_or_create_thread()
    user_msg = zeus.store.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="check projects",
    )
    toolkit = ZeusToolkit(
        service=zeus,
        thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
    )

    with ZeusMcpBridge(
        toolkit=toolkit,
        store=zeus.store,
        zeus_thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
        olympus_home=zeus.olympus_home,
        default_cwd=tmp_path,
    ) as bridge:
        # Unauthorized request must be rejected
        status, _ = _http_post(
            bridge.mcp_url,
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            token="wrong-token",
        )
        assert status == 401

        # Initialize handshake
        status, init_resp = _http_post(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            token=bridge.token,
        )
        assert status == 200
        assert init_resp["result"]["serverInfo"]["name"] == "olympus-zeus"

        # Notification returns HTTP 202
        status, _ = _http_post(
            bridge.mcp_url,
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            token=bridge.token,
        )
        assert status == 202

        # tools/list exposes all 11 Zeus control tools + request_user_confirmation
        status, list_resp = _http_post(
            bridge.mcp_url,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            token=bridge.token,
        )
        assert status == 200
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        assert tool_names == (set(ZEUS_TOOL_NAMES) | {REQUEST_USER_CONFIRMATION_TOOL})

        # tools/call invokes list_projects
        status, call_resp = _http_post(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_projects", "arguments": {}},
            },
            token=bridge.token,
        )
        assert status == 200
        assert call_resp["result"]["isError"] is False
        body = json.loads(call_resp["result"]["content"][0]["text"])
        assert body["ok"] is True

        # Policy check & redact endpoints
        status, verdict = _http_post(
            f"{bridge.base_url}/policy/check",
            {
                "tool_name": "bash",
                "arguments": {"command": "rm -rf /tmp/demo"},
                "cwd": str(tmp_path),
            },
            token=bridge.token,
        )
        assert status == 200
        assert verdict["decision"] == "confirm"

        status, redacted = _http_post(
            f"{bridge.base_url}/policy/redact",
            {"text": "OPENAI_API_KEY=sk-proj-1234567890abcdefghij123456"},
            token=bridge.token,
        )
        assert status == 200
        assert "sk-proj-1234567890abcdefghij123456" not in redacted["text"]
        assert "OPENAI_API_KEY=[REDACTED:" in redacted["text"]


def test_blocking_confirmation_approve_unlocks_exact_hash_once(tmp_path: Path) -> None:
    broker = HostApprovalBroker()
    zeus = _make_zeus(tmp_path, approval_broker=broker)
    thread = zeus.get_or_create_thread()
    user_msg = zeus.store.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="clean /tmp/demo_dir",
    )
    toolkit = ZeusToolkit(
        service=zeus,
        thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
    )

    with ZeusMcpBridge(
        toolkit=toolkit,
        store=zeus.store,
        zeus_thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
        olympus_home=zeus.olympus_home,
        default_cwd=tmp_path,
        broker=broker,
        approval_timeout_seconds=15,
    ) as bridge:
        result_box: dict[str, Any] = {}

        def _invoke_confirmation() -> None:
            _, resp = _http_post(
                bridge.mcp_url,
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {
                        "name": REQUEST_USER_CONFIRMATION_TOOL,
                        "arguments": {
                            "action_summary": "Delete temporary directory /tmp/demo_dir",
                            "risk_reason": "Recursive deletion via rm -rf",
                            "tool_name": "bash",
                            "command": "rm -rf /tmp/demo_dir",
                            "cwd": str(tmp_path),
                        },
                    },
                },
                token=bridge.token,
            )
            result_box["resp"] = resp

        worker = threading.Thread(target=_invoke_confirmation, daemon=True)
        worker.start()

        # Poll user_inbox until the confirmation card appears
        deadline = time.monotonic() + 5.0
        inbox = []
        while time.monotonic() < deadline:
            inbox = zeus.list_user_inbox(thread_id=thread.thread_id)
            if inbox:
                break
            time.sleep(0.02)
        assert len(inbox) == 1
        card = inbox[0]
        assert card.pause_kind == HOST_EXEC_APPROVAL_PAUSE_KIND
        assert card.risk_tier == "high"
        assert card.scope == "user_inbox"
        assert {o.option_id for o in card.options} == {"approve", "reject"}

        # User approves via existing resolve_user_escalation API
        resolve_res = zeus.resolve_user_escalation(
            card.escalation_id,
            ruling_message="Approved for demo cleanup",
            selected_option_id="approve",
        )
        assert resolve_res["ok"] is True
        assert resolve_res["approved"] is True

        worker.join(timeout=5.0)
        assert not worker.is_alive()
        payload = json.loads(result_box["resp"]["result"]["content"][0]["text"])
        assert payload["approved"] is True
        assert payload["action_hash"] == card.artifact_hash

        # One-time unlock: first policy check with consume_approval=True allows, second blocks again
        _, first = _http_post(
            f"{bridge.base_url}/policy/check",
            {
                "tool_name": "bash",
                "arguments": {"command": "rm -rf /tmp/demo_dir"},
                "cwd": str(tmp_path),
                "consume_approval": True,
            },
            token=bridge.token,
        )
        assert first["decision"] == "allow"
        assert first["category"] == "user_approved"

        _, second = _http_post(
            f"{bridge.base_url}/policy/check",
            {
                "tool_name": "bash",
                "arguments": {"command": "rm -rf /tmp/demo_dir"},
                "cwd": str(tmp_path),
                "consume_approval": True,
            },
            token=bridge.token,
        )
        assert second["decision"] == "confirm"


def test_confirmation_hard_deny_and_expired_waiter_fences(tmp_path: Path) -> None:
    broker = HostApprovalBroker()
    zeus = _make_zeus(tmp_path, approval_broker=broker)
    thread = zeus.get_or_create_thread()
    user_msg = zeus.store.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="test deny",
    )
    toolkit = ZeusToolkit(
        service=zeus,
        thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
    )

    with ZeusMcpBridge(
        toolkit=toolkit,
        store=zeus.store,
        zeus_thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
        olympus_home=zeus.olympus_home,
        default_cwd=tmp_path,
        broker=broker,
    ) as bridge:
        # Tier C hard deny does not create an escalation card
        _, resp = _http_post(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": REQUEST_USER_CONFIRMATION_TOOL,
                    "arguments": {
                        "action_summary": "Wipe root",
                        "risk_reason": "Destructive",
                        "tool_name": "bash",
                        "command": "rm -rf /",
                    },
                },
            },
            token=bridge.token,
        )
        body = json.loads(resp["result"]["content"][0]["text"])
        assert body["approved"] is False
        assert body["denied_hard"] is True
        assert zeus.list_user_inbox(thread_id=thread.thread_id) == []

    # Resolving a host_exec_approval after server restart (no active waiter) fences fail-closed
    from olympus.core.contracts import DelegationRecord, new_id
    from olympus.core.global_contracts import EscalationPacket

    del_rec = zeus.store.create_delegation(
        DelegationRecord(
            delegation_id=new_id("del"),
            zeus_thread_id=thread.thread_id,
            kind="general_scratch",
            objective="stale host op",
            status="awaiting_human",
        )
    )
    stale_packet = zeus.store.create_escalation(
        EscalationPacket(
            delegation_id=del_rec.delegation_id,
            zeus_thread_id=thread.thread_id,
            pause_kind=HOST_EXEC_APPROVAL_PAUSE_KIND,
            category="approval",
            risk_tier="high",
            scope="user_inbox",
            status="awaiting_user",
            question_summary="Confirm stale command",
        )
    )
    res = zeus.resolve_user_escalation(
        stale_packet.escalation_id,
        ruling_message="approve",
        selected_option_id="approve",
    )
    assert res["ok"] is False
    assert res["fenced"] is True
    assert zeus.store.get_escalation(stale_packet.escalation_id).status == "fenced"


def test_zeus_service_runs_natively_on_external_host_driver_with_mcp(tmp_path: Path) -> None:
    captured_requests: list[DriverTurnRequest] = []
    mcp_tool_responses: list[dict[str, Any]] = []

    class _FakeHostDriver:
        name = "fake_host"

        def run_turn(
            self,
            request: DriverTurnRequest,
            *,
            on_event: Any = None,
            on_handle: Any = None,
        ) -> TurnOutcome:
            del on_event, on_handle
            captured_requests.append(request)
            assert request.host_exec_mode is True
            assert request.disable_tools is False
            assert request.isolation_profile == "native"
            assert len(request.mcp_servers) == 1
            mcp = request.mcp_servers[0]
            assert mcp.name == "olympus_zeus"
            assert mcp.url is not None
            assert mcp.bearer_token_env_var == "OLYMPUS_ZEUS_MCP_TOKEN"
            token = request.extra_env["OLYMPUS_ZEUS_MCP_TOKEN"]
            status, resp = _http_post(
                mcp.url,
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "list_projects", "arguments": {}},
                },
                token=token,
            )
            assert status == 200
            mcp_tool_responses.append(resp)
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content="Port 8000 checked; key=sk-proj-SECRET123456789012345678",
                steps_taken=2,
                total_input_tokens=120,
                total_output_tokens=40,
                driver_name="fake_host",
            )

    zeus = _make_zeus(tmp_path, host_driver=_FakeHostDriver())
    turn = zeus.send_message("Check port 8000 and list projects")

    assert len(captured_requests) == 1
    assert len(mcp_tool_responses) == 1
    assert turn.stop_reason == "completed"
    assert "Port 8000 checked" in turn.assistant_message.content
    assert "sk-proj-SECRET123456789012345678" not in turn.assistant_message.content
    assert "[REDACTED:" in turn.assistant_message.content


def test_driver_mcp_config_generation_across_pi_opencode_codebuddy_codex(tmp_path: Path) -> None:
    mcp_spec = McpServerSpec(
        name="olympus_zeus",
        transport="http",
        url="http://127.0.0.1:45678/mcp",
        bearer_token_env_var="OLYMPUS_ZEUS_MCP_TOKEN",
        description="Zeus MCP",
        exposure="direct",
        timeout_seconds=930,
    )

    # 1. Pi: writes ephemeral mcp.json without touching ambient ~/.pi/agent/mcp.json symlink
    fake_home = tmp_path / "home"
    ambient_pi = fake_home / ".pi" / "agent"
    ambient_pi.mkdir(parents=True)
    ambient_mcp = ambient_pi / "mcp.json"
    ambient_mcp.write_text('{"mcpServers": {"existing": {"url": "https://ex.test/mcp"}}}\n')
    pi_env: dict[str, str] = {"HOME": str(fake_home), "OLYMPUS_ZEUS_MCP_TOKEN": "tok-secret"}
    cfg_dir = _write_pi_mcp_config(
        env=pi_env,
        cfg_dir=None,
        mcp_servers=[mcp_spec],
        isolation_profile="native",
    )
    assert cfg_dir is not None
    written_pi_mcp = cfg_dir / "mcp.json"
    assert not written_pi_mcp.is_symlink()
    parsed_pi = json.loads(written_pi_mcp.read_text(encoding="utf-8"))
    assert "existing" in parsed_pi["mcpServers"]
    assert parsed_pi["mcpServers"]["olympus_zeus"]["exposure"] == "direct"
    assert parsed_pi["mcpServers"]["olympus_zeus"]["timeout"] == 930
    assert (
        parsed_pi["mcpServers"]["olympus_zeus"]["headers"]["Authorization"]
        == "Bearer ${OLYMPUS_ZEUS_MCP_TOKEN}"
    )
    # Original user ambient mcp.json must be untouched
    assert "olympus_zeus" not in ambient_mcp.read_text(encoding="utf-8")

    # 2. OpenCode: declarative destructive bash denies + remote MCP injection with ms timeout
    oc_req = DriverTurnRequest(
        workspace_path=tmp_path,
        env_root=tmp_path,
        system_prompt="zeus",
        user_prompt="hi",
        actor="zeus",
        isolation_profile="native",
        host_exec_mode=True,
        mcp_servers=[mcp_spec],
        extra_env={"OLYMPUS_ZEUS_MCP_TOKEN": "tok-secret"},
        model="openai/gpt-5",
    )
    perms = _build_agent_permissions(oc_req)
    assert perms["bash"]["*rm -rf*"] == "deny"
    assert perms["bash"]["*git push*--force*"] == "deny"
    oc_env, _, _, _ = _prepare_opencode_runtime(
        oc_req,
        provider=None,
        context_window=None,
        step_cap=None,
    )
    oc_cfg = json.loads(oc_env["OPENCODE_CONFIG_CONTENT"])
    assert oc_cfg["mcp"]["olympus_zeus"]["type"] == "remote"
    assert oc_cfg["mcp"]["olympus_zeus"]["url"] == "http://127.0.0.1:45678/mcp"
    assert oc_cfg["mcp"]["olympus_zeus"]["timeout"] == 930_000
    assert (
        oc_cfg["mcp"]["olympus_zeus"]["headers"]["Authorization"]
        == "Bearer {env:OLYMPUS_ZEUS_MCP_TOKEN}"
    )

    # 3. CodeBuddy: ephemeral olympus-mcp.json without overriding native CODEBUDDY_CONFIG_DIR
    cb_env, cb_dir, _, cb_mcp_path, _ = _prepare_codebuddy_runtime(oc_req)
    assert cb_dir is None
    assert "CODEBUDDY_CONFIG_DIR" not in cb_env
    assert cb_mcp_path is not None and cb_mcp_path.is_file()
    cb_mcp = json.loads(cb_mcp_path.read_text(encoding="utf-8"))
    assert cb_mcp["mcpServers"]["olympus_zeus"]["url"] == "http://127.0.0.1:45678/mcp"
    assert cb_env["OLYMPUS_ZEUS_MCP_TOKEN"] == "tok-secret"

    # 4. Codex: [mcp_servers.olympus_zeus] in config.toml and danger-full-access in host_exec_mode
    codex_state = tmp_path / "codex_state"
    codex_state.mkdir()
    _prepare_codex_runtime(oc_req, codex_state, api_key=None)
    codex_toml = (codex_state / "config.toml").read_text(encoding="utf-8")
    assert "[mcp_servers.olympus_zeus]" in codex_toml
    assert 'url = "http://127.0.0.1:45678/mcp"' in codex_toml
    assert 'bearer_token_env_var = "OLYMPUS_ZEUS_MCP_TOKEN"' in codex_toml


def test_write_confirmation_via_action_hash_and_cancel_fences_orphan(tmp_path: Path) -> None:
    broker = HostApprovalBroker()
    zeus = _make_zeus(tmp_path, approval_broker=broker)
    thread = zeus.get_or_create_thread()
    user_msg = zeus.store.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="update .env",
    )
    toolkit = ZeusToolkit(
        service=zeus,
        thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
    )

    # 1. Sensitive write blocked by /policy/check -> confirmed via action_hash -> unlocked once
    with ZeusMcpBridge(
        toolkit=toolkit,
        store=zeus.store,
        zeus_thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
        olympus_home=zeus.olympus_home,
        default_cwd=tmp_path,
        broker=broker,
        approval_timeout_seconds=15,
    ) as bridge:
        write_args = {"path": str(tmp_path / ".env"), "content": "PORT=8080\n"}
        _, verdict = _http_post(
            f"{bridge.base_url}/policy/check",
            {
                "tool_name": "write",
                "arguments": write_args,
                "cwd": str(tmp_path),
                "consume_approval": True,
            },
            token=bridge.token,
        )
        assert verdict["decision"] == "confirm"
        action_hash = verdict["action_hash"]

        box: dict[str, Any] = {}

        def _confirm() -> None:
            _, resp = _http_post(
                bridge.mcp_url,
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": REQUEST_USER_CONFIRMATION_TOOL,
                        "arguments": {
                            "action_hash": action_hash,
                            "tool_name": "write",
                            "path": str(tmp_path / ".env"),
                            "action_summary": "Write PORT=8080 to .env",
                            "risk_reason": "Modifies .env file",
                        },
                    },
                },
                token=bridge.token,
            )
            box["resp"] = resp

        t = threading.Thread(target=_confirm, daemon=True)
        t.start()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not zeus.list_user_inbox(thread_id=thread.thread_id):
            time.sleep(0.02)
        card = zeus.list_user_inbox(thread_id=thread.thread_id)[0]
        assert card.artifact_hash == action_hash
        res = zeus.resolve_user_escalation(
            card.escalation_id,
            ruling_message="ok",
            selected_option_id="approve",
        )
        assert res["ok"] is True
        t.join(timeout=5.0)
        body = json.loads(box["resp"]["result"]["content"][0]["text"])
        assert body["approved"] is True
        assert body["action_hash"] == action_hash

        # Retry with exact write payload succeeds once; altered content stays blocked
        _, mutated = _http_post(
            f"{bridge.base_url}/policy/check",
            {
                "tool_name": "write",
                "arguments": {"path": str(tmp_path / ".env"), "content": "PORT=9999\n"},
                "cwd": str(tmp_path),
                "consume_approval": True,
            },
            token=bridge.token,
        )
        assert mutated["decision"] == "confirm"

        _, allowed = _http_post(
            f"{bridge.base_url}/policy/check",
            {
                "tool_name": "write",
                "arguments": write_args,
                "cwd": str(tmp_path),
                "consume_approval": True,
            },
            token=bridge.token,
        )
        assert allowed["decision"] == "allow"
        assert allowed["category"] == "user_approved"

    # 2. Closing bridge mid-confirmation fences the escalation instead of leaving awaiting_user
    bridge2 = ZeusMcpBridge(
        toolkit=toolkit,
        store=zeus.store,
        zeus_thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
        olympus_home=zeus.olympus_home,
        default_cwd=tmp_path,
        broker=broker,
        approval_timeout_seconds=15,
    ).start()
    cancel_box: dict[str, Any] = {}

    def _confirm_cancelled() -> None:
        _, resp = _http_post(
            bridge2.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": REQUEST_USER_CONFIRMATION_TOOL,
                    "arguments": {
                        "tool_name": "bash",
                        "command": "rm -rf /tmp/cancel_me",
                        "action_summary": "Delete /tmp/cancel_me",
                        "risk_reason": "Recursive delete",
                    },
                },
            },
            token=bridge2.token,
        )
        cancel_box["resp"] = resp

    t2 = threading.Thread(target=_confirm_cancelled, daemon=True)
    t2.start()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not zeus.list_user_inbox(thread_id=thread.thread_id):
        time.sleep(0.02)
    pending_card = zeus.list_user_inbox(thread_id=thread.thread_id)[0]
    bridge2.close()
    t2.join(timeout=5.0)
    assert zeus.list_user_inbox(thread_id=thread.thread_id) == []
    assert zeus.store.get_escalation(pending_card.escalation_id).status == "fenced"


def test_stdio_mcp_proxy_roundtrip(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    zeus = _make_zeus(tmp_path)
    thread = zeus.get_or_create_thread()
    user_msg = zeus.store.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="stdio proxy check",
    )
    toolkit = ZeusToolkit(
        service=zeus,
        thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
    )

    with ZeusMcpBridge(
        toolkit=toolkit,
        store=zeus.store,
        zeus_thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
        olympus_home=zeus.olympus_home,
        default_cwd=tmp_path,
    ) as bridge:
        env = dict(os.environ)
        env["OLYMPUS_ZEUS_MCP_URL"] = bridge.mcp_url
        env["OLYMPUS_ZEUS_MCP_TOKEN"] = bridge.token
        stdin_payload = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                }
            )
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            + "\n"
        )
        proc = subprocess.run(
            [sys.executable, "-m", "olympus.session.zeus_mcp"],
            input=stdin_payload,
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        assert len(lines) == 2
        assert lines[0]["result"]["serverInfo"]["name"] == "olympus-zeus"
        names = {t["name"] for t in lines[1]["result"]["tools"]}
        assert names == (set(ZEUS_TOOL_NAMES) | {REQUEST_USER_CONFIRMATION_TOOL})

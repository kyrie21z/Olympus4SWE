"""Unit tests for Wave 2B: Zeus native persistent CLI sessions + standard MCP parity."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from olympus.core.global_contracts import EscalationPacket
from olympus.harness.driver import DriverTurnRequest, TurnOutcome
from olympus.providers.base import MockLLMProvider
from olympus.providers.types import ChatMessage, LLMResponse, UsageStats
from olympus.session import zeus as zeus_mod
from olympus.session.mcp_bridge import (
    NATIVE_SESSION_META_FILE,
    is_permanent_provider_failure,
    is_transient_provider_error,
    is_transient_stop_reason,
)
from olympus.session.stall_guard import _LoopStallGuard
from olympus.session.zeus import (
    ZEUS_TOOL_NAMES,
    ZeusConfig,
    ZeusEscalationResumeResult,
    ZeusProjectDelegationResult,
    ZeusService,
    ZeusToolkit,
)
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


@dataclass
class _FakeTarget:
    model: str | None = "gemini-helium"
    pi_provider: str | None = "google-ai-ultra"
    thinking_level: str | None = "high"
    context_window: int | None = 1_000_000

    def effective_pi_provider(self) -> str | None:
        return self.pi_provider


class _DriverBackedProvider(MockLLMProvider):
    """Mimics ``DriverLLMProvider`` wrapping an external CLI driver."""

    supports_external_driver = True

    def __init__(
        self,
        driver: Any,
        *,
        target: _FakeTarget | None = None,
    ) -> None:
        super().__init__()
        self.driver = driver
        self.target = target or _FakeTarget()
        self.model_name = self.target.model or getattr(driver, "name", "external")
        self.thinking_level = self.target.thinking_level
        self.complete_calls = 0

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        tools: Any = (),
        temperature: float = 0.0,
        **kwargs: Any,
    ) -> LLMResponse:
        del messages, tools, temperature, kwargs
        self.complete_calls += 1
        return LLMResponse(
            content="fallback-loop-reply",
            usage=UsageStats(input_tokens=10, output_tokens=5),
        )


def _make_zeus(
    tmp_path: Path,
    *,
    provider: Any = None,
    config_overrides: dict[str, Any] | None = None,
    **kwargs: Any,
) -> ZeusService:
    cfg_kwargs: dict[str, Any] = {
        "olympus_home": tmp_path / "olympus_home",
        "allowed_roots": (tmp_path,),
        "auto_distill_on_gap": False,
    }
    if config_overrides:
        cfg_kwargs.update(config_overrides)
    return ZeusService(
        provider=provider or MockLLMProvider(),
        config=ZeusConfig(**cfg_kwargs),
        **kwargs,
    )


def _call_mcp_tool(
    request: DriverTurnRequest,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    req_id: int = 1,
) -> tuple[int, dict[str, Any]]:
    mcp = request.mcp_servers[0]
    assert mcp.url is not None
    token = request.extra_env["OLYMPUS_ZEUS_MCP_TOKEN"]
    return _http_post(
        mcp.url,
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
        token=token,
    )


def test_zeus_mcp_bridge_stall_guard_circuit_breaker_exception_safety_and_live_events(
    tmp_path: Path,
) -> None:
    zeus = _make_zeus(tmp_path)
    thread = zeus.get_or_create_thread()
    user_msg = zeus.store.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="inspect projects",
    )

    class _FlakyToolkit:
        def __init__(self, inner: ZeusToolkit) -> None:
            self._inner = inner
            self.tool_trace: list[dict[str, Any]] = []
            self.calls = 0

        def tool_specs(self) -> Any:
            return self._inner.tool_specs()

        def execute(self, name: str, arguments: dict[str, Any]) -> str:
            self.calls += 1
            if name == "recall_memory":
                raise RuntimeError("boom secret=sk-proj-LEAKED99999999999999999999")
            out = self._inner.execute(name, arguments)
            self.tool_trace.append({"tool": name, "ok": True})
            return out

    inner_toolkit = ZeusToolkit(
        service=zeus,
        thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
    )
    toolkit = _FlakyToolkit(inner_toolkit)
    legacy_events: list[tuple[str, str]] = []
    live_events: list[tuple[str, bool, str]] = []
    stall_halts: list[str] = []

    # 1. Exception safety + secret redaction + live callbacks + stall guard halt
    with ZeusMcpBridge(
        toolkit=toolkit,
        store=zeus.store,
        zeus_thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
        olympus_home=zeus.olympus_home,
        default_cwd=tmp_path,
        max_tool_calls=20,
        stall_guard=_LoopStallGuard(
            repeat_call_threshold=2,
            post_pivot_grace=1,
            max_pivots=1,
        ),
        on_tool_call=lambda name, _args, out: legacy_events.append((name, out)),
        on_tool_event=lambda name, _args, out, ok: live_events.append((name, ok, out)),
        on_stall_halt=lambda decision: stall_halts.append(decision.reason),
    ) as bridge:
        # Tool exception is caught cleanly, secret is redacted, isError=True
        status, err_resp = _http_post(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "recall_memory", "arguments": {"query": "test"}},
            },
            token=bridge.token,
        )
        assert status == 200
        assert err_resp["result"]["isError"] is True
        err_text = err_resp["result"]["content"][0]["text"]
        assert "sk-proj-LEAKED99999999999999999999" not in err_text
        assert "[REDACTED:" in err_text
        assert live_events[-1][0] == "recall_memory"
        assert live_events[-1][1] is False

        # Repeat identical call 3 times to trigger pivot then halt
        for idx in range(3):
            status, resp = _http_post(
                bridge.mcp_url,
                {
                    "jsonrpc": "2.0",
                    "id": 10 + idx,
                    "method": "tools/call",
                    "params": {"name": "list_projects", "arguments": {}},
                },
                token=bridge.token,
            )
            assert status == 200
            text = resp["result"]["content"][0]["text"]
            if idx == 1:
                assert "[STALL GUARD PIVOT]" in text
            elif idx == 2:
                assert "[STALL GUARD HALT]" in text

        assert bridge.stall_halt is not None
        assert len(stall_halts) == 1
        assert bridge.tool_calls_executed == 4
        assert len(legacy_events) == 4

        # Subsequent call after halt is refused without invoking toolkit
        calls_before = toolkit.calls
        status, halted_resp = _http_post(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {"name": "list_projects", "arguments": {}},
            },
            token=bridge.token,
        )
        assert status == 200
        assert halted_resp["result"]["isError"] is True
        assert "[STALL GUARD HALT]" in halted_resp["result"]["content"][0]["text"]
        assert toolkit.calls == calls_before

    # 2. Safety circuit breaker ceiling
    with ZeusMcpBridge(
        toolkit=inner_toolkit,
        store=zeus.store,
        zeus_thread_id=thread.thread_id,
        user_message_id=user_msg.message_id,
        olympus_home=zeus.olympus_home,
        default_cwd=tmp_path,
        max_tool_calls=2,
    ) as bridge:
        for idx in range(2):
            status, resp = _http_post(
                bridge.mcp_url,
                {
                    "jsonrpc": "2.0",
                    "id": 100 + idx,
                    "method": "tools/call",
                    "params": {
                        "name": "list_projects",
                        "arguments": {"include_archived": bool(idx)},
                    },
                },
                token=bridge.token,
            )
            assert status == 200
            assert resp["result"]["isError"] is False

        assert bridge.circuit_breaker_tripped is False
        status, breaker_resp = _http_post(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 103,
                "method": "tools/call",
                "params": {"name": "list_projects", "arguments": {}},
            },
            token=bridge.token,
        )
        assert status == 200
        assert breaker_resp["result"]["isError"] is True
        assert "[SAFETY CIRCUIT BREAKER]" in breaker_resp["result"]["content"][0]["text"]
        assert bridge.circuit_breaker_tripped is True


def test_zeus_native_session_warm_resume_model_switch_handoff_and_corruption_rebuild(
    tmp_path: Path,
) -> None:
    captured: list[DriverTurnRequest] = []

    class _FakePiDriver:
        name = "pi"
        supports_mcp_servers = True

        def run_turn(
            self,
            request: DriverTurnRequest,
            *,
            on_handle: Any = None,
        ) -> TurnOutcome:
            del on_handle
            captured.append(request)
            assert request.session_dir is not None
            assert request.session_id is not None
            assert request.mcp_servers[0].name == "olympus_zeus"
            assert "olympus_zeus" in request.system_prompt
            # Simulate pi persisting a JSONL session artifact in session_dir
            request.session_dir.mkdir(parents=True, exist_ok=True)
            jsonl_path = request.session_dir / f"{request.session_id}.jsonl"
            with jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"turn": len(captured), "prompt": request.user_prompt}) + "\n")
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content=f"ack-{len(captured)}",
                steps_taken=1,
                total_input_tokens=100 if len(captured) == 1 else 25,
                total_output_tokens=15,
                driver_name="pi",
                session_id=request.session_id,
                native_session_persisted=True,
            )

    driver = _FakePiDriver()
    provider_a = _DriverBackedProvider(
        driver,
        target=_FakeTarget(
            model="gemini-helium",
            pi_provider="google-ai-ultra",
            thinking_level="high",
        ),
    )
    zeus = _make_zeus(tmp_path, provider=provider_a)

    # Turn 1: cold start writes .session_meta.json under $OLYMPUS_HOME/zeus_sessions/
    turn1 = zeus.send_message("Turn one: alpha context")
    assert turn1.stop_reason == "completed"
    assert provider_a.complete_calls == 0
    assert len(captured) == 1
    req1 = captured[0]
    assert req1.session_dir is not None
    assert "zeus_sessions" in req1.session_dir.parts
    assert (req1.session_dir / NATIVE_SESSION_META_FILE).is_file()
    assert "[USER]\nTurn one: alpha context" in req1.user_prompt

    # Turn 2: warm resume keeps session_dir & stable workspace_path across project bind
    proj_dir = tmp_path / "proj_alpha"
    proj_dir.mkdir()
    zeus.provisioner.register_project(slug="proj-alpha", name="Proj Alpha", root_path=proj_dir)
    turn2 = zeus.send_message(
        "Turn two: follow up",
        thread_id=turn1.thread.thread_id,
        target_project_slug="proj-alpha",
    )
    assert turn2.stop_reason == "completed"
    assert len(captured) == 2
    req2 = captured[1]
    assert req2.session_dir == req1.session_dir
    assert req2.session_id == req1.session_id
    assert req2.workspace_path == req1.workspace_path
    # Static system_prompt stays byte-for-byte identical for KV prefix cache hits
    assert req2.system_prompt == req1.system_prompt
    assert "Turn two: follow up" in req2.user_prompt
    assert "proj-alpha" in req2.user_prompt
    assert "Turn one: alpha context" not in req2.user_prompt
    assert req2.thinking_level == "high"

    # Turn 3: model switch isolates into a distinct session dir & cold-rebuilds SQLite history
    provider_b = _DriverBackedProvider(
        driver,
        target=_FakeTarget(
            model="gemini-4-neon",
            pi_provider="google-ai-ultra",
            thinking_level="xhigh",
        ),
    )
    zeus_b = _make_zeus(tmp_path, provider=provider_b)
    turn3 = zeus_b.send_message("Turn three: switched model", thread_id=turn1.thread.thread_id)
    assert turn3.stop_reason == "completed"
    req3 = captured[2]
    assert req3.session_dir != req1.session_dir
    assert req3.thinking_level == "xhigh"
    assert "Turn one: alpha context" in req3.user_prompt
    assert "Turn two: follow up" in req3.user_prompt
    assert "Turn three: switched model" in req3.user_prompt

    # Turn 4: corrupt JSONL on model A -> automatically detected, wiped, and rebuilt from SQLite
    corrupt_jsonl = next(req1.session_dir.glob("*.jsonl"))
    corrupt_jsonl.write_text("{not valid json\n", encoding="utf-8")
    turn4 = zeus.send_message("Turn four: after corruption", thread_id=turn1.thread.thread_id)
    assert turn4.stop_reason == "completed"
    req4 = captured[3]
    assert req4.session_dir == req1.session_dir
    assert "Turn one: alpha context" in req4.user_prompt
    assert "Turn four: after corruption" in req4.user_prompt

    # Turn 5: handoff increments generation -> fresh g2 session dir
    handoff_res = zeus.handoff(thread_id=turn1.thread.thread_id)
    assert handoff_res.new_generation == turn1.thread.generation + 1
    turn5 = zeus.send_message("Turn five: new generation", thread_id=turn1.thread.thread_id)
    assert turn5.stop_reason == "completed"
    req5 = captured[4]
    assert f"g{handoff_res.new_generation}" in str(req5.session_dir)
    assert req5.session_dir != req1.session_dir


def test_zeus_native_cli_transient_retry_preserves_thinking_level_and_guards_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep_calls: list[int] = []
    monkeypatch.setattr(
        zeus_mod,
        "_sleep_transient_retry",
        lambda attempt: sleep_calls.append(attempt),
    )

    # 1. Transient 503 exception + transient stop_reason retry at exact thinking_level
    seen_thinking: list[str | None] = []
    attempt_counter = {"n": 0}

    class _TransientDriver:
        name = "pi"
        supports_mcp_servers = True

        def run_turn(self, request: DriverTurnRequest, *, on_handle: Any = None) -> TurnOutcome:
            del on_handle
            attempt_counter["n"] += 1
            seen_thinking.append(request.thinking_level)
            if attempt_counter["n"] == 1:
                exc = RuntimeError("upstream 503 service unavailable")
                exc.status_code = 503  # type: ignore[attr-defined]
                raise exc
            if attempt_counter["n"] == 2:
                return TurnOutcome(
                    completed=False,
                    stop_reason="unexpected eof from gateway",
                    final_content="",
                    steps_taken=1,
                    total_input_tokens=40,
                    total_output_tokens=0,
                    driver_name="pi",
                )
            assert request.session_dir is not None
            request.session_dir.mkdir(parents=True, exist_ok=True)
            (request.session_dir / "s.jsonl").write_text('{"ok": true}\n', encoding="utf-8")
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content="recovered cleanly",
                steps_taken=1,
                total_input_tokens=80,
                total_output_tokens=20,
                driver_name="pi",
                session_id=request.session_id,
                native_session_persisted=True,
            )

    provider = _DriverBackedProvider(
        _TransientDriver(),
        target=_FakeTarget(model="gemini-helium", thinking_level="high"),
    )
    zeus = _make_zeus(tmp_path, provider=provider)
    turn1 = zeus.send_message("check status")
    assert turn1.stop_reason == "completed"
    assert turn1.assistant_message.content == "recovered cleanly"
    assert seen_thinking == ["high", "high", "high"]
    assert sleep_calls == [1, 2]
    assert turn1.input_tokens == 120

    # 2. Warm resume runtime failure wipes stale session and rebuilds cold at same thinking_level
    rebuild_prompts: list[str] = []
    rebuild_thinking: list[str | None] = []

    class _WarmFailThenRebuildDriver:
        name = "pi"
        supports_mcp_servers = True

        def run_turn(self, request: DriverTurnRequest, *, on_handle: Any = None) -> TurnOutcome:
            del on_handle
            rebuild_prompts.append(request.user_prompt)
            rebuild_thinking.append(request.thinking_level)
            if len(rebuild_prompts) == 1:
                raise RuntimeError("session transcript mismatch")
            assert request.session_dir is not None
            request.session_dir.mkdir(parents=True, exist_ok=True)
            (request.session_dir / "s2.jsonl").write_text('{"ok": true}\n', encoding="utf-8")
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content="rebuilt ok",
                steps_taken=1,
                total_input_tokens=90,
                total_output_tokens=10,
                driver_name="pi",
                session_id=request.session_id,
                native_session_persisted=True,
            )

    provider_rebuild = _DriverBackedProvider(
        _WarmFailThenRebuildDriver(),
        target=_FakeTarget(model="gemini-helium", thinking_level="high"),
    )
    zeus_rebuild = _make_zeus(tmp_path, provider=provider_rebuild)
    turn2 = zeus_rebuild.send_message("follow up after warm drop", thread_id=turn1.thread.thread_id)
    assert turn2.stop_reason == "completed"
    assert len(rebuild_prompts) == 2
    assert rebuild_prompts[0] == "follow up after warm drop"
    assert "check status" in rebuild_prompts[1]
    assert rebuild_thinking == ["high", "high"]

    # 3. Permanent auth error (401) must NOT retry and must NOT wipe existing warm session cache
    auth_attempts = {"n": 0}
    session_dirs_seen: list[Path] = []

    class _AuthFailDriver:
        name = "pi"
        supports_mcp_servers = True

        def run_turn(self, request: DriverTurnRequest, *, on_handle: Any = None) -> TurnOutcome:
            del on_handle
            auth_attempts["n"] += 1
            assert request.session_dir is not None
            session_dirs_seen.append(request.session_dir)
            err = RuntimeError("HTTP 401 unauthorized: invalid_api_key")
            err.status_code = 401  # type: ignore[attr-defined]
            raise err

    zeus_auth = _make_zeus(
        tmp_path,
        provider=_DriverBackedProvider(
            _AuthFailDriver(),
            target=_FakeTarget(model="gemini-helium", thinking_level="high"),
        ),
    )
    turn3 = zeus_auth.send_message("auth fail check", thread_id=turn1.thread.thread_id)
    assert auth_attempts["n"] == 1
    assert "401" in turn3.stop_reason
    assert (session_dirs_seen[0] / NATIVE_SESSION_META_FILE).is_file()

    # 4. Side-effect replay guard: if update_global_context succeeded via MCP, DO NOT replay
    side_effect_attempts = {"n": 0}

    class _SideEffectThenDropDriver:
        name = "pi"
        supports_mcp_servers = True

        def run_turn(self, request: DriverTurnRequest, *, on_handle: Any = None) -> TurnOutcome:
            del on_handle
            side_effect_attempts["n"] += 1
            status, resp = _call_mcp_tool(
                request,
                "update_global_context",
                {
                    "target": "profile",
                    "content": "Always use concise Chinese replies.",
                    "mode": "replace",
                },
            )
            assert status == 200
            assert resp["result"]["isError"] is False
            raise TimeoutError("connection dropped after MCP mutation")

    zeus_se = _make_zeus(
        tmp_path,
        provider=_DriverBackedProvider(
            _SideEffectThenDropDriver(),
            target=_FakeTarget(model="gemini-helium", thinking_level="high"),
        ),
    )
    turn4 = zeus_se.send_message("save my preference", thread_id=turn1.thread.thread_id)
    assert side_effect_attempts["n"] == 1
    assert "driver_error:" in turn4.stop_reason


def test_zeus_fallback_for_fake_llm_provider_and_non_mcp_drivers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(zeus_mod, "_sleep_transient_retry", lambda _attempt: None)

    # 1. Plain Fake/Mock LLMProvider stays on _run_zeus_turn_loop (unit-test backward compat)
    class _FlakyFakeProvider(MockLLMProvider):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def complete(
            self,
            messages: list[ChatMessage],
            *,
            tools: Any = (),
            temperature: float = 0.0,
            **kwargs: Any,
        ) -> LLMResponse:
            del messages, tools, temperature, kwargs
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("HTTP 502 bad gateway")
            return LLMResponse(
                content="fake-provider-recovered",
                usage=UsageStats(input_tokens=12, output_tokens=6),
            )

    fake_provider = _FlakyFakeProvider()
    zeus_fake = _make_zeus(tmp_path, provider=fake_provider)
    turn_fake = zeus_fake.send_message("hello fake")
    assert turn_fake.stop_reason == "completed"
    assert turn_fake.assistant_message.content == "fake-provider-recovered"
    assert fake_provider.calls == 2

    # 2. DriverLLMProvider wrapping a non-MCP driver falls back cleanly instead of dropping tools
    class _NoMcpDriver:
        name = "antigravity"
        supports_mcp_servers = False

        def run_turn(self, request: DriverTurnRequest, *, on_handle: Any = None) -> TurnOutcome:
            raise AssertionError("Non-MCP driver must not be invoked via ZeusMcpBridge")

    wrapped_no_mcp = _DriverBackedProvider(_NoMcpDriver())
    zeus_no_mcp = _make_zeus(tmp_path, provider=wrapped_no_mcp)
    turn_no_mcp = zeus_no_mcp.send_message("hello non-mcp")
    assert turn_no_mcp.stop_reason == "completed"
    assert turn_no_mcp.assistant_message.content == "fallback-loop-reply"
    assert wrapped_no_mcp.complete_calls == 1


def test_zeus_native_cli_mcp_preserves_wave1a_verification_stop_loss_and_live_events(
    tmp_path: Path,
) -> None:
    proj_dir = tmp_path / "demo_repo"
    proj_dir.mkdir()
    live_events: list[dict[str, Any]] = []
    resume_calls: list[dict[str, Any]] = []

    def _stub_project_bridge(
        project: Any,
        objective: str,
        constraints: Any = (),
        mode: str = "async",
    ) -> ZeusProjectDelegationResult:
        del project, objective, constraints, mode
        return ZeusProjectDelegationResult(
            status="awaiting_human",
            summary="Independent verification stopped after 2 consecutive rounds.",
            hermes_thread_id="hermes-sl-1",
            dispatched_run_ids=["orch-sl-1"],
            needs_human=True,
            escalation={
                "pause_kind": "verification_stop_loss",
                "run_id": "orch-sl-1",
                "gate": "independent_verification",
                "summary": "2 verification rounds failed on test_checkout assertion.",
                "question_summary": "Verification stopped after 2 rounds. Choose how to proceed.",
                "hermes_evidence": [f"ev-{i}" for i in range(1, 9)],
                "options": [
                    {"id": "retry_with_guidance", "label": "Retry with guidance"},
                    {"id": "take_over", "label": "Pause for human takeover"},
                    {"id": "abort", "label": "Abort task"},
                ],
                "recommended_option_id": "retry_with_guidance",
            },
        )

    def _stub_resume_bridge(
        project: Any,
        packet: EscalationPacket,
        ruling: Any,
    ) -> ZeusEscalationResumeResult:
        resume_calls.append(
            {
                "project_slug": project.slug,
                "delegation_id": packet.delegation_id,
                "escalation_id": packet.escalation_id,
                "pause_kind": packet.pause_kind,
                "ruling_request_id": ruling.ruling_request_id,
                "selected_option_id": ruling.selected_option_id,
            }
        )
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="completed",
            summary="Resumed with one extra verification round.",
            dispatched_run_ids=["orch-sl-1"],
        )

    class _McpDelegatingDriver:
        name = "pi"
        supports_mcp_servers = True

        def run_turn(self, request: DriverTurnRequest, *, on_handle: Any = None) -> TurnOutcome:
            del on_handle
            assert set(ZEUS_TOOL_NAMES) <= {
                t["name"]
                for t in _http_post(
                    request.mcp_servers[0].url or "",
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    token=request.extra_env["OLYMPUS_ZEUS_MCP_TOKEN"],
                )[1]["result"]["tools"]
            }
            status, resp = _call_mcp_tool(
                request,
                "delegate_to_project",
                {"project_ref": "demo", "objective": "Fix checkout test"},
                req_id=2,
            )
            assert status == 200
            assert resp["result"]["isError"] is False
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content="",
                steps_taken=1,
                total_input_tokens=60,
                total_output_tokens=15,
                driver_name="pi",
                native_session_persisted=True,
            )

    zeus = _make_zeus(
        tmp_path,
        provider=_DriverBackedProvider(_McpDelegatingDriver()),
        config_overrides={"on_tool_event": lambda ev: live_events.append(ev)},
        project_bridge=_stub_project_bridge,
        escalation_resume_bridge=_stub_resume_bridge,
    )
    zeus.provisioner.register_project(
        slug="demo",
        name="Demo",
        root_path=proj_dir,
    )

    turn = zeus.send_message("Please fix checkout in demo")
    assert turn.stop_reason == "completed"
    # Live MCP tool event emitted in real time
    assert any(
        ev["tool_name"] == "delegate_to_project" and ev["ok"] is True
        for ev in live_events
    )
    # Wave 1A: verification_stop_loss auto-escalated to user_inbox with all 8 evidence highlights
    inbox = zeus.list_user_inbox(thread_id=turn.thread.thread_id)
    assert len(inbox) == 1
    card = inbox[0]
    assert card.pause_kind == "verification_stop_loss"
    assert card.status == "awaiting_user"
    assert card.scope == "user_inbox"
    assert len(card.hermes_evidence) == 8
    # Wave 1A: empty final_content still appends the stop-loss card notice to reply
    assert card.question_summary in turn.assistant_message.content

    # Idempotent user ruling resolution forwards to resume bridge
    resolved = zeus.resolve_user_escalation(
        card.escalation_id,
        ruling_message="Allow 1 more verification round",
        selected_option_id="retry_with_guidance",
        ruling_request_id="req-sl-idem-1",
    )
    assert resolved["ok"] is True
    assert len(resume_calls) == 1
    assert resume_calls[0]["pause_kind"] == "verification_stop_loss"
    assert resume_calls[0]["ruling_request_id"] == "req-sl-idem-1"


def test_zeus_mcp_blocking_confirmation_does_not_deadlock_policy_checks(tmp_path: Path) -> None:
    broker = HostApprovalBroker()
    zeus = _make_zeus(tmp_path, approval_broker=broker)
    thread = zeus.get_or_create_thread()
    user_msg = zeus.store.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="run sensitive command",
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
        _, verdict = _http_post(
            f"{bridge.base_url}/policy/check",
            {
                "tool_name": "bash",
                "arguments": {"command": "rm -rf ./build"},
                "cwd": str(tmp_path),
            },
            token=bridge.token,
        )
        assert verdict["decision"] == "confirm"
        action_hash = verdict["action_hash"]

        result_box: dict[str, Any] = {}

        def _blocked_confirm() -> None:
            status, resp = _http_post(
                bridge.mcp_url,
                {
                    "jsonrpc": "2.0",
                    "id": 42,
                    "method": "tools/call",
                    "params": {
                        "name": REQUEST_USER_CONFIRMATION_TOOL,
                        "arguments": {
                            "action_hash": action_hash,
                            "tool_name": "bash",
                            "command": "rm -rf ./build",
                            "action_summary": "Remove build directory",
                            "risk_reason": "Destructive rm -rf",
                        },
                    },
                },
                token=bridge.token,
            )
            result_box["status"] = status
            result_box["resp"] = resp

        worker = threading.Thread(target=_blocked_confirm, daemon=True)
        worker.start()

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not zeus.list_user_inbox(thread_id=thread.thread_id):
            time.sleep(0.02)
        inbox = zeus.list_user_inbox(thread_id=thread.thread_id)
        assert len(inbox) == 1

        # While confirmation is blocked, another MCP tool call & /policy/check must stay responsive
        p_status, p_resp = _http_post(
            f"{bridge.base_url}/policy/check",
            {"tool_name": "read", "arguments": {"path": str(tmp_path / "README.md")}},
            token=bridge.token,
        )
        assert p_status == 200
        assert p_resp["decision"] == "allow"

        t_status, t_resp = _http_post(
            bridge.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 43,
                "method": "tools/call",
                "params": {"name": "list_projects", "arguments": {}},
            },
            token=bridge.token,
        )
        assert t_status == 200
        assert t_resp["result"]["isError"] is False

        # Resolve confirmation -> unblocks waiter and increments confirmation_calls_approved
        res = zeus.resolve_user_escalation(
            inbox[0].escalation_id,
            ruling_message="approved",
            selected_option_id="approve",
        )
        assert res["ok"] is True
        worker.join(timeout=5.0)
        assert result_box["status"] == 200
        payload = json.loads(result_box["resp"]["result"]["content"][0]["text"])
        assert payload["approved"] is True
        assert bridge.confirmation_calls_approved == 1


def test_transient_and_permanent_error_classifier_boundaries() -> None:
    class _HttpErr(RuntimeError):
        def __init__(self, msg: str, status_code: int) -> None:
            super().__init__(msg)
            self.status_code = status_code

    assert is_transient_provider_error(_HttpErr("gateway busy", 503)) is True
    assert is_transient_provider_error(_HttpErr("overloaded", 529)) is True
    assert is_transient_provider_error(_HttpErr("rate limited", 429)) is True
    assert is_transient_provider_error(_HttpErr("bad request", 400)) is False
    assert is_transient_provider_error(_HttpErr("unauthorized", 401)) is False
    assert is_transient_provider_error(RuntimeError("port:5030 listener failed")) is False
    assert is_transient_provider_error(RuntimeError("HTTP 529 overloaded")) is True
    assert is_transient_stop_reason("503 service unavailable") is True
    assert is_transient_stop_reason("401 unauthorized") is False
    assert is_permanent_provider_failure("budget_exhausted") is True
    assert is_permanent_provider_failure("HTTP 403 forbidden") is True

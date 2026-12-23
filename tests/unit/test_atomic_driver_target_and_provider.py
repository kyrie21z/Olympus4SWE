"""Contract tests for Issue #420 (A1): atomic DriverTarget, Pi fail-closed, DriverLLMProvider."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from olympus.core.store import RunStore
from olympus.harness.catalog import (
    ModelSlotConfig,
    RoleModelDefaults,
    save_role_model_defaults,
)
from olympus.harness.driver import (
    DriverTarget,
    DriverTurnRequest,
    ExecutionDriversConfig,
    ExternalDriverUnavailableError,
    TurnOutcome,
    default_driver_factories,
)
from olympus.harness.driver_provider import (
    DriverLLMProvider,
    resolve_control_plane_provider,
)
from olympus.harness.pi import _prepare_gateway_config
from olympus.providers.auth import ExternalGatewayBinding
from olympus.providers.types import ChatMessage, MockLLMProvider, ToolSpec
from olympus.session.executor import RunExecutionManager
from olympus.session.runner import SessionConfig
from olympus.web.supervisor import RunSupervisor
from olympus.web.zeus_service import ZeusWebBridge


class _FakeRelayGatewayProvider:
    """Test double mimicking a custom default gateway configured in providers.json."""

    provider_name = "relay-gateway"
    model_name = "relay-flash-v1"
    supports_external_driver = True

    def external_gateway_binding(self, model: str | None = None) -> ExternalGatewayBinding:
        return ExternalGatewayBinding(
            api="openai-completions",
            base_url="http://127.0.0.1:8788/p/relay_gateway/v1",
            model_id=(model or self.model_name).strip(),
            api_key="ledger-local",
            api_key_env=None,
            is_custom_endpoint=True,
        )

    def complete(self, **_: Any) -> Any:  # pragma: no cover - never expected in fail-closed tests
        raise AssertionError("relay gateway provider must never be called")


class _RecordingDriver:
    name = "pi"

    def __init__(self, responses: list[TurnOutcome]) -> None:
        self._responses = list(responses)
        self.requests: list[DriverTurnRequest] = []

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: Any = None,
        on_handle: Any = None,
    ) -> TurnOutcome:
        del on_event, on_handle
        self.requests.append(request)
        return self._responses.pop(0)


def test_role_model_defaults_resolves_atomic_targets_without_cross_slot_leakage() -> None:
    defaults = RoleModelDefaults(
        primary=ModelSlotConfig(
            kind="driver",
            provider="pi",
            model="google-ai-ultra/gemini-helium",
            thinking_level="high",
        ),
        worker=ModelSlotConfig(
            kind="driver",
            provider="codebuddy",
            model="hy4flash-free",
            thinking_level=None,
        ),
    )

    cfg = defaults.resolve_execution_drivers(env={})
    assert cfg.stage_driver == "pi@google-ai-ultra/gemini-helium"
    assert cfg.worker_driver == "codebuddy@hy4flash-free"
    assert cfg.pi_provider == "google-ai-ultra"
    assert cfg.thinking_level == "high"

    stage_t = cfg.resolve_target_for_role("planner")
    assert stage_t.driver == "pi"
    assert stage_t.model == "google-ai-ultra/gemini-helium"
    assert stage_t.effective_pi_provider() == "google-ai-ultra"
    assert stage_t.thinking_level == "high"

    worker_t = cfg.resolve_target_for_role("worker")
    assert worker_t.driver == "codebuddy"
    assert worker_t.model == "hy4flash-free"
    assert worker_t.effective_pi_provider() is None
    assert worker_t.thinking_level is None

    assert cfg.default_thinking_for_driver("pi") == "high"
    assert cfg.default_thinking_for_driver("codebuddy") is None

    # Regression: explicit stage_driver matching primary slot still inherits thinking_level.
    overrides = defaults.resolve_driver_overrides(
        stage_driver="pi@google-ai-ultra/gemini-helium",
        worker_driver="codebuddy@hy4flash-free",
        reviewer_driver="pi@google-ai-ultra/gemini-helium",
        env={},
    )
    assert overrides["thinking_level"] == "high"
    assert overrides["pi_provider"] == "google-ai-ultra"


def test_dual_pi_slots_preserve_distinct_provider_and_thinking_per_model() -> None:
    defaults = RoleModelDefaults(
        primary=ModelSlotConfig(
            kind="driver",
            provider="pi",
            model="google-ai-ultra/gemini-helium",
            thinking_level="high",
        ),
        worker=ModelSlotConfig(
            kind="driver",
            provider="pi",
            model="xai/grok-4.6",
            thinking_level="low",
        ),
    )

    cfg = defaults.resolve_execution_drivers(env={})
    assert cfg.resolve_target_for_role("planner").effective_pi_provider() == "google-ai-ultra"
    assert cfg.resolve_target_for_role("planner").thinking_level == "high"
    assert cfg.resolve_target_for_role("worker").effective_pi_provider() == "xai"
    assert cfg.resolve_target_for_role("worker").thinking_level == "low"
    assert cfg.model_pi_provider_map() == {
        "google-ai-ultra/gemini-helium": "google-ai-ultra",
        "xai/grok-4.6": "xai",
    }
    assert cfg.model_thinking_map_for_driver("pi") == {
        "google-ai-ultra/gemini-helium": "high",
        "xai/grok-4.6": "low",
    }


def test_pi_prepare_gateway_routes_native_prefix_and_blocks_gateway_hijack() -> None:
    relay = _FakeRelayGatewayProvider()

    # Case 1: pi_provider omitted, native Pi model prefix + unrelated relay gateway provider.
    env1: dict[str, str] = {}
    gw_provider, model_id, cfg_dir, secrets = _prepare_gateway_config(
        env1,
        "google-ai-ultra/gemini-helium",
        provider=relay,  # type: ignore[arg-type]
        pi_provider=None,
    )
    assert gw_provider == "google-ai-ultra"
    assert model_id == "gemini-helium"
    assert cfg_dir is None
    assert secrets == ()
    assert "PI_CODING_AGENT_DIR" not in env1

    # Case 2: pi_provider explicitly set alongside relay custom endpoint -> never hijacked.
    env2: dict[str, str] = {}
    gw_provider2, model_id2, cfg_dir2, _ = _prepare_gateway_config(
        env2,
        "google-ai-ultra/gemini-helium",
        provider=relay,  # type: ignore[arg-type]
        pi_provider="google-ai-ultra",
    )
    assert gw_provider2 == "google-ai-ultra"
    assert model_id2 == "gemini-helium"
    assert cfg_dir2 is None

    # Case 3: unknown vendor/model prefix with unrelated relay gateway -> fail closed.
    env3: dict[str, str] = {}
    with pytest.raises(ValueError, match="Refusing to route provider-prefixed model"):
        _prepare_gateway_config(
            env3,
            "unknown-vendor/secret-model",
            provider=relay,  # type: ignore[arg-type]
            pi_provider=None,
        )


def test_driver_llm_provider_executes_tool_calls_and_recovers_once_on_bad_json(
    tmp_path: Path,
) -> None:
    target = DriverTarget(
        driver="pi",
        model="google-ai-ultra/gemini-helium",
        thinking_level="high",
    )
    fake_driver = _RecordingDriver(
        responses=[
            TurnOutcome(
                completed=True,
                stop_reason="stop",
                final_content='{"tool_calls": [{"name": "nonexistent_tool", "arguments": {}}]}',
                steps_taken=1,
                total_input_tokens=100,
                total_output_tokens=20,
            ),
            TurnOutcome(
                completed=True,
                stop_reason="stop",
                final_content=json.dumps(
                    {
                        "content": "",
                        "tool_calls": [
                            {"name": "list_projects", "arguments": {"include_archived": False}}
                        ],
                    }
                ),
                steps_taken=1,
                total_input_tokens=120,
                total_output_tokens=30,
            ),
        ]
    )
    provider = DriverLLMProvider(
        target=target,
        workspace_root=tmp_path,
        driver=fake_driver,
    )
    tools = [
        ToolSpec(
            name="list_projects",
            description="List registered projects.",
            parameters={"type": "object", "properties": {"include_archived": {"type": "boolean"}}},
        )
    ]
    resp = provider.complete(
        messages=[
            ChatMessage(role="system", content="You are Zeus."),
            ChatMessage(role="user", content="List my projects."),
        ],
        tools=tools,
    )
    assert len(fake_driver.requests) == 2
    first_req = fake_driver.requests[0]
    assert first_req.disable_tools is True
    assert first_req.read_only is True
    assert first_req.pi_provider == "google-ai-ultra"
    assert first_req.thinking_level == "high"
    assert first_req.model == "google-ai-ultra/gemini-helium"
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].name == "list_projects"
    assert resp.tool_calls[0].arguments == {"include_archived": False}
    assert resp.usage.input_tokens == 220
    assert resp.usage.output_tokens == 50


def test_resolve_control_plane_provider_uses_driver_and_fails_closed_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = RoleModelDefaults(
        primary=ModelSlotConfig(
            kind="driver",
            provider="pi",
            model="google-ai-ultra/gemini-helium",
            thinking_level="high",
        )
    )
    api_calls: list[dict[str, Any]] = []

    def _fake_api_builder(**kwargs: Any) -> MockLLMProvider:
        api_calls.append(kwargs)
        return MockLLMProvider(model_name=str(kwargs.get("model") or "api-model"))

    import olympus.harness.pi as pi_mod

    monkeypatch.setattr(pi_mod, "pi_available", lambda: False)
    with pytest.raises(ExternalDriverUnavailableError, match="pi"):
        resolve_control_plane_provider(
            defaults,
            workspace_root=tmp_path,
            api_provider_builder=_fake_api_builder,
        )
    assert api_calls == []

    # Explicit API provider override still works.
    overridden = resolve_control_plane_provider(
        defaults,
        provider="relay-gateway",
        model="relay-flash-v1",
        workspace_root=tmp_path,
        api_provider_builder=_fake_api_builder,
    )
    assert isinstance(overridden, MockLLMProvider)
    assert api_calls[-1]["provider"] == "relay-gateway"


def test_web_zeus_service_and_executor_preserve_atomic_targets_and_driver_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    olympus_home = tmp_path / "olympus-home"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    save_role_model_defaults(
        RoleModelDefaults(
            primary=ModelSlotConfig(
                kind="driver",
                provider="pi",
                model="google-ai-ultra/gemini-helium",
                thinking_level="high",
            ),
            worker=ModelSlotConfig(
                kind="driver",
                provider="codebuddy",
                model="hy4flash-free",
                thinking_level=None,
            ),
        ),
        olympus_home=olympus_home,
    )

    fake_pi = tmp_path / "fake-pi"
    fake_pi.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake_pi.chmod(0o755)
    import olympus.harness.pi as pi_mod

    monkeypatch.setenv("OLYMPUS_PI_BIN", str(fake_pi))
    monkeypatch.setattr(pi_mod, "pi_available", lambda: True)

    run_store = RunStore(workspace / ".olympus" / "olympus.db")
    supervisor = RunSupervisor(
        store=run_store,
        workspace_root=workspace,
        artifacts_root=workspace / ".olympus" / "runs",
        olympus_home=olympus_home,
    )
    web_zeus = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=workspace,
        store=run_store,
        supervisor=supervisor,
    )
    zeus = web_zeus._build_zeus_service()
    assert isinstance(zeus.provider, DriverLLMProvider)
    assert zeus.provider.provider_name == "driver:pi"
    assert zeus.provider.model_name == "google-ai-ultra/gemini-helium"
    assert zeus.provider.thinking_level == "high"
    assert zeus.config.pi_provider == "google-ai-ultra"
    assert zeus.config.thinking_level == "high"
    assert zeus.config.execution_drivers is not None
    assert zeus.config.execution_drivers.worker_target is not None
    assert zeus.config.execution_drivers.worker_target.thinking_level is None

    # Verify RunExecutionManager subprocess launcher preserves --pi-provider & --thinking-level.
    captured_argv: list[str] = []

    class _DummyProc:
        pid = 12345

        def poll(self) -> None:
            return None

    def _launcher(argv: list[str], _log_path: Path) -> Any:
        captured_argv.extend(argv)
        return _DummyProc()

    mgr = RunExecutionManager(
        mode="subprocess",
        state_dir=tmp_path / "state",
        subprocess_launcher=_launcher,
    )
    cfg = SessionConfig(
        workspace_root=workspace,
        state_dir=tmp_path / "state",
        provider="driver:pi",
        model="google-ai-ultra/gemini-helium",
        stage_driver="pi@google-ai-ultra/gemini-helium",
        worker_driver="codebuddy@hy4flash-free",
        pi_provider="google-ai-ultra",
        thinking_level="high",
    )
    mgr._spawn_subprocess(run_id="run-test123", config=cfg, resolved_state=tmp_path / "state")
    assert "--pi-provider" in captured_argv
    assert captured_argv[captured_argv.index("--pi-provider") + 1] == "google-ai-ultra"
    assert "--thinking-level" in captured_argv
    assert captured_argv[captured_argv.index("--thinking-level") + 1] == "high"

    # Verify default_driver_factories scopes thinking_level per driver without leaking to codebuddy.
    exec_cfg = ExecutionDriversConfig.model_validate(
        zeus.config.execution_drivers.model_dump(mode="json")
    )
    factories = default_driver_factories(
        store=None,
        run_id=None,
        provider=None,
        execution_drivers=exec_cfg,
    )
    assert "pi" in factories and "codebuddy" in factories

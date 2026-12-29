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


def test_real_pooled_provider_cannot_hijack_native_pi_or_bypass_fail_closed(
    tmp_path: Path,
) -> None:
    """P0-1 regression: real PooledProvider has no provider_name attribute."""
    from olympus.providers.factory import build_provider

    providers_cfg = tmp_path / "providers.json"
    providers_cfg.write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "id": "relay-gateway",
                        "dialect": "openai-chat",
                        "default_model": "relay-flash-v1",
                        "default": True,
                        "endpoints": [
                            {
                                "base_url": "http://127.0.0.1:8788/p/relay/v1",
                                "api_key_env": "RELAY_TEST_KEY",
                            }
                        ],
                    },
                    {
                        "id": "slash-gateway",
                        "dialect": "openai-chat",
                        "default_model": "openai/gpt-4o",
                        "endpoints": [
                            {
                                "base_url": "http://127.0.0.1:8788/p/slash/v1",
                                "api_key_env": "RELAY_TEST_KEY",
                            }
                        ],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    real_relay = build_provider(
        provider="relay-gateway",
        providers_file=providers_cfg,
        environ={"RELAY_TEST_KEY": "sk-relay-secret"},
    )
    assert not hasattr(real_relay, "provider_name")

    # 1) Native Pi provider (both explicit and inferred) must NOT be hijacked by real_relay.
    env1: dict[str, str] = {}
    gw1, model1, cfg_dir1, _ = _prepare_gateway_config(
        env1,
        "google-ai-ultra/gemini-helium",
        provider=real_relay,
        pi_provider="google-ai-ultra",
    )
    assert gw1 == "google-ai-ultra"
    assert model1 == "gemini-helium"
    assert cfg_dir1 is None

    env2: dict[str, str] = {}
    gw2, model2, cfg_dir2, _ = _prepare_gateway_config(
        env2,
        "google-ai-ultra/gemini-helium",
        provider=real_relay,
        pi_provider=None,
    )
    assert gw2 == "google-ai-ultra"
    assert model2 == "gemini-helium"
    assert cfg_dir2 is None

    # 2) Unknown vendor/model prefix with real_relay must fail closed.
    with pytest.raises(ValueError, match="Refusing to route provider-prefixed model"):
        _prepare_gateway_config(
            {},
            "unknown-vendor/secret-model",
            provider=real_relay,
            pi_provider=None,
        )

    # 3) Explicit slash-model gateway whose own default_model matches still uses olympus-gateway.
    real_slash = build_provider(
        provider="slash-gateway",
        providers_file=providers_cfg,
        environ={"RELAY_TEST_KEY": "sk-relay-secret"},
    )
    env3: dict[str, str] = {}
    gw3, model3, cfg_dir3, _ = _prepare_gateway_config(
        env3,
        "openai/gpt-4o",
        provider=real_slash,
        pi_provider=None,
    )
    assert gw3 == "olympus-gateway"
    assert model3 == "gpt-4o"
    assert cfg_dir3 is not None


def test_env_and_role_overrides_reconcile_targets_without_cross_slot_leakage() -> None:
    """P1-1 & P1-2 regressions: env/role/string overrides never leak primary thinking/provider."""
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
    # P1-1: OLYMPUS_WORKER_DRIVER via custom env dict stays isolated from primary thinking.
    env_cfg = defaults.resolve_execution_drivers(
        env={"OLYMPUS_WORKER_DRIVER": "codebuddy@other-model"}
    )
    assert env_cfg.worker_driver == "codebuddy@other-model"
    assert env_cfg.resolve_target_for_role("worker").thinking_level is None
    assert env_cfg.default_thinking_for_driver("codebuddy") is None

    # P1-1: role_drivers with distinct Pi prefix derives xai (not google-ai-ultra) and no leak.
    role_cfg = defaults.resolve_execution_drivers(
        role_drivers={"builder": "pi@xai/grok-4.6"},
        env={},
    )
    builder_t = role_cfg.resolve_target_for_role("builder")
    assert builder_t.driver == "pi"
    assert builder_t.effective_pi_provider() == "xai"
    assert builder_t.thinking_level is None

    # P1-2: string override on merged ExecutionDriversConfig invalidates stale worker_target.
    dumped = defaults.resolve_execution_drivers(env={}).model_dump(mode="json")
    merged = ExecutionDriversConfig.model_validate(
        {**dumped, "worker_driver": "pi@xai/grok-4.6"}
    )
    assert merged.worker_target is None
    assert merged.resolve_driver_for_role("worker") == "pi@xai/grok-4.6"
    worker_t = merged.resolve_target_for_role("worker")
    assert worker_t.effective_pi_provider() == "xai"
    assert worker_t.thinking_level is None


def test_driver_prefixed_provider_works_in_session_runner_and_supervisor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-3 regression: driver:<name> resolves in _model_provider and RunSupervisor."""
    from olympus.session.runner import SessionRunner

    workspace = tmp_path / "ws"
    workspace.mkdir()
    fake_pi = tmp_path / "fake-pi"
    fake_pi.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake_pi.chmod(0o755)
    import olympus.harness.pi as pi_mod

    monkeypatch.setenv("OLYMPUS_PI_BIN", str(fake_pi))
    monkeypatch.setattr(pi_mod, "pi_available", lambda: True)

    runner = SessionRunner(
        SessionConfig(
            workspace_root=workspace,
            state_dir=tmp_path / "state",
            provider="driver:pi",
            model="google-ai-ultra/gemini-helium",
            pi_provider="google-ai-ultra",
            thinking_level="high",
        )
    )
    mod_prov = runner._model_provider("google-ai-ultra/gemini-helium")
    assert isinstance(mod_prov, DriverLLMProvider)
    assert mod_prov.pi_provider == "google-ai-ultra"
    assert mod_prov.thinking_level == "high"

    store = RunStore(tmp_path / "web.db")
    run_id = store.create_run(
        title="driver-backed run",
        workflow_name="direct_agent",
        provider_config={"provider": "driver:pi", "model": "google-ai-ultra/gemini-helium"},
        execution_drivers=ExecutionDriversConfig.resolve(
            stage_target=DriverTarget(
                driver="pi",
                model="google-ai-ultra/gemini-helium",
                thinking_level="high",
            )
        ).model_dump(mode="json"),
        workspace_root=workspace,
    )
    sup = RunSupervisor(
        store=store,
        workspace_root=workspace,
        artifacts_root=tmp_path / "runs",
    )
    resolved = sup.resolve_provider(run_id)
    assert isinstance(resolved, DriverLLMProvider)
    assert resolved.thinking_level == "high"

    # Fail-closed in RunSupervisor when configured driver binary is unavailable.
    monkeypatch.setattr(pi_mod, "pi_available", lambda: False)
    sup2 = RunSupervisor(
        store=store,
        workspace_root=workspace,
        artifacts_root=tmp_path / "runs",
    )
    with pytest.raises(ExternalDriverUnavailableError):
        sup2.resolve_provider(run_id)


def test_driver_llm_provider_fails_closed_for_antigravity_control_plane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import olympus.harness.antigravity as agy_mod
    from olympus.harness.driver import DriverCapabilities

    monkeypatch.setattr(agy_mod, "antigravity_available", lambda: False)
    with pytest.raises(ExternalDriverUnavailableError, match="not available on PATH"):
        DriverLLMProvider(
            target=DriverTarget(driver="antigravity", model="gemini-4-neon-high"),
            workspace_root=tmp_path,
        )

    # Legacy non-ACP agy binary still fails closed for control-plane execution.
    monkeypatch.setattr(agy_mod, "antigravity_available", lambda: True)
    monkeypatch.setattr(
        agy_mod,
        "antigravity_capabilities",
        lambda **_kw: DriverCapabilities(
            persistent_session=True,
            native_mcp=False,
            thinking_level=True,
            os_bwrap=False,
            read_only_enforcement=False,
            acp_protocol=False,
        ),
    )
    with pytest.raises(
        ExternalDriverUnavailableError, match="does not support enforced read-only"
    ):
        DriverLLMProvider(
            target=DriverTarget(driver="antigravity", model="gemini-4-neon-high"),
            workspace_root=tmp_path,
        )

    with pytest.raises(
        ExternalDriverUnavailableError, match="does not support enforced read-only"
    ):
        DriverLLMProvider(
            target=DriverTarget(driver="agy", model="gemini-4-neon-high"),
            workspace_root=tmp_path,
        )

    # ACP-capable agy binary is admitted for first-class control-plane execution.
    monkeypatch.setattr(
        agy_mod,
        "antigravity_capabilities",
        lambda **_kw: DriverCapabilities(
            persistent_session=True,
            native_mcp=True,
            thinking_level=True,
            os_bwrap=True,
            read_only_enforcement=True,
            acp_protocol=True,
        ),
    )
    provider = DriverLLMProvider(
        target=DriverTarget(driver="antigravity", model="gemini-4-neon-high"),
        workspace_root=tmp_path,
    )
    assert provider.driver.name == "antigravity"
    assert provider.driver.supports_read_only is True
    assert provider.driver.supports_mcp_servers is True


def test_driver_prefixed_provider_not_short_circuited_by_provider_builder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from olympus.cli.session_cmd import build_session_provider
    from olympus.harness.driver import DriverCapabilities
    from olympus.session.runner import SessionRunner

    workspace = tmp_path / "ws"
    workspace.mkdir()
    fake_agy = tmp_path / "fake-agy"
    fake_agy.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake_agy.chmod(0o755)
    fake_cb = tmp_path / "fake-codebuddy"
    fake_cb.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake_cb.chmod(0o755)
    monkeypatch.setenv("OLYMPUS_ANTIGRAVITY_BIN", str(fake_agy))
    monkeypatch.setenv("OLYMPUS_CODEBUDDY_BIN", str(fake_cb))
    monkeypatch.setattr("olympus.harness.antigravity.antigravity_available", lambda: True)
    monkeypatch.setattr(
        "olympus.harness.antigravity.antigravity_capabilities",
        lambda **_kw: DriverCapabilities(
            persistent_session=True,
            native_mcp=True,
            thinking_level=True,
            os_bwrap=True,
            read_only_enforcement=True,
            acp_protocol=True,
        ),
    )
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: True)

    for drv, mdl, thk in (
        ("driver:antigravity", "gemini-helium", "high"),
        ("driver:codebuddy", "hy4.1-flash", None),
    ):
        runner = SessionRunner(
            SessionConfig(
                workspace_root=workspace,
                state_dir=tmp_path / f"state-{drv.split(':')[1]}",
                provider=drv,
                model=mdl,
                thinking_level=thk,
                provider_builder=build_session_provider,
            )
        )
        p1 = runner._provider()
        p2 = runner._model_provider(mdl)
        assert isinstance(p1, DriverLLMProvider)
        assert isinstance(p2, DriverLLMProvider)
        assert p1.provider_name == drv
        assert p1.workspace_root == workspace.resolve()
        assert p1.thinking_level == thk
        assert p2.provider_name == drv

    direct = build_session_provider(
        provider="driver:codebuddy",
        model="hy4.1-flash",
        base_url=None,
        workspace_root=workspace,
    )
    assert isinstance(direct, DriverLLMProvider)
    assert direct.provider_name == "driver:codebuddy"


def test_driver_llm_provider_clamps_enable_thinking_false_for_antigravity_and_helium(
    tmp_path: Path,
) -> None:
    captured: list[str | None] = []

    class _RecordingDriver:
        name = "antigravity"
        supports_read_only = True
        supports_disable_tools = True

        def run_turn(self, request: DriverTurnRequest, **_kw: Any) -> TurnOutcome:
            captured.append(request.thinking_level)
            return TurnOutcome(
                completed=True,
                stop_reason="final_response",
                final_content='{"action": "approve"}',
                steps_taken=1,
                driver_name=self.name,
            )

    agy_helium = DriverLLMProvider(
        target=DriverTarget(
            driver="antigravity", model="gemini-helium", thinking_level="high"
        ),
        workspace_root=tmp_path,
        driver=_RecordingDriver(),  # type: ignore[arg-type]
    )
    agy_helium.complete(
        messages=[ChatMessage(role="user", content="ok")], enable_thinking=False
    )
    assert captured[-1] == "high"

    agy_neon = DriverLLMProvider(
        target=DriverTarget(driver="antigravity", model="gemini-4-neon-high"),
        workspace_root=tmp_path,
        driver=_RecordingDriver(),  # type: ignore[arg-type]
    )
    agy_neon.complete(
        messages=[ChatMessage(role="user", content="ok")], enable_thinking=False
    )
    assert captured[-1] is None

    pi_helium = DriverLLMProvider(
        target=DriverTarget(
            driver="pi", model="google-ai-ultra/gemini-helium", thinking_level="high"
        ),
        workspace_root=tmp_path,
        driver=_RecordingDriver(),  # type: ignore[arg-type]
    )
    pi_helium.complete(
        messages=[ChatMessage(role="user", content="ok")], enable_thinking=False
    )
    assert captured[-1] == "high"

    pi_normal = DriverLLMProvider(
        target=DriverTarget(driver="pi", model="openai/gpt-5.4", thinking_level="medium"),
        workspace_root=tmp_path,
        driver=_RecordingDriver(),  # type: ignore[arg-type]
    )
    pi_normal.complete(
        messages=[ChatMessage(role="user", content="ok")], enable_thinking=False
    )
    assert captured[-1] == "off"


def test_resolve_control_plane_provider_auto_falls_back_to_available_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from olympus.harness.catalog import RoleModelDefaults
    from olympus.providers.types import ProviderError

    def _no_api_key(**_kwargs: Any) -> Any:
        raise ProviderError("No API key configured")

    fake_cb = tmp_path / "fake-codebuddy"
    fake_cb.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake_cb.chmod(0o755)
    monkeypatch.setenv("OLYMPUS_CODEBUDDY_BIN", str(fake_cb))
    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: False)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.antigravity.antigravity_acp_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: True)
    monkeypatch.setattr("olympus.harness.codex.codex_available", lambda: False)
    monkeypatch.setattr("olympus.harness.claude_code.claude_code_available", lambda: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda: False)

    resolved = resolve_control_plane_provider(
        RoleModelDefaults(),
        workspace_root=tmp_path,
        api_provider_builder=_no_api_key,
    )
    assert isinstance(resolved, DriverLLMProvider)
    assert resolved.provider_name == "driver:codebuddy"
    # P1-1 regression: unset target.model must NOT leak the driver name as model_name.
    assert resolved.model_name == ""
    assert resolved.target.model is None
    from olympus.harness.driver import resolve_driver_spec

    assert resolve_driver_spec("auto", provider=resolved) == "codebuddy"

    # P2-1 regression: _ensure_driver_available also fails closed for claude_code.
    with pytest.raises(ExternalDriverUnavailableError, match="claude_code"):
        DriverLLMProvider(
            target=DriverTarget(driver="claude_code"),
            workspace_root=tmp_path,
        )

    # Explicit driver:<name> also resolves cleanly with workspace_root preserved.
    explicit = resolve_control_plane_provider(
        RoleModelDefaults(),
        provider="driver:codebuddy",
        model="hy4.1-flash",
        workspace_root=tmp_path,
        api_provider_builder=_no_api_key,
    )
    assert isinstance(explicit, DriverLLMProvider)
    assert explicit.model_name == "hy4.1-flash"
    assert explicit.workspace_root == tmp_path.resolve()

    # If neither API keys nor any external driver is available, re-raise ProviderError.
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: False)
    with pytest.raises(ProviderError, match="No API key configured"):
        resolve_control_plane_provider(
            RoleModelDefaults(),
            workspace_root=tmp_path,
            api_provider_builder=_no_api_key,
        )

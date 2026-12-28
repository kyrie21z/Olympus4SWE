"""Unit tests for DriverCapabilities manifest, honest probing, and optional quota fallback."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from olympus.core.contracts import BudgetPolicy, RunMode
from olympus.core.store import RunStore
from olympus.harness import catalog
from olympus.harness.catalog import (
    ModelSlotConfig,
    RoleModelDefaults,
    probe_driver_capabilities,
    probe_driver_catalog,
    reset_driver_catalog_cache,
)
from olympus.harness.cli_env import ProbeCommandResult, resolve_fallback_driver_env
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverCapabilities,
    DriverEvent,
    DriverRegistry,
    DriverTarget,
    DriverTurnRequest,
    ExecutionDriversConfig,
    QuotaFallbackDriver,
    TurnOutcome,
    classify_driver_error,
    default_driver_factories,
    get_driver_capabilities,
    is_quota_or_rate_limit_error,
    is_transient_stream_error,
)


class _StubDriver:
    def __init__(
        self,
        name: str,
        outcome: TurnOutcome,
        *,
        capabilities: DriverCapabilities | None = None,
    ) -> None:
        self.name = name
        self._outcome = outcome
        self.capabilities = capabilities or DriverCapabilities(
            persistent_session=True,
            native_mcp=True,
            thinking_level=True,
            os_bwrap=True,
            read_only_enforcement=True,
            acp_protocol=(name == "antigravity"),
        )
        self.requests: list[DriverTurnRequest] = []

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: DriverEvent | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        del on_event, on_handle
        self.requests.append(request)
        return self._outcome


def _request(tmp_path: Path, **overrides: Any) -> DriverTurnRequest:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    payload: dict[str, Any] = {
        "workspace_path": ws,
        "env_root": tmp_path,
        "system_prompt": "sys",
        "user_prompt": "hello",
        "actor": "worker",
        "model": "google-ai-ultra/gemini-helium",
        "pi_provider": "google-ai-ultra",
        "thinking_level": "high",
        "session_dir": tmp_path / "sess",
        "session_id": "pi-session-123",
    }
    payload.update(overrides)
    return DriverTurnRequest.model_validate(payload)


def test_capability_manifest_honestly_reflects_unavailable_partial_and_full_drivers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Unavailable driver must report all-False capabilities.
    assert probe_driver_capabilities("pi", available=False) == DriverCapabilities()
    assert probe_driver_capabilities("antigravity", available=False) == DriverCapabilities()

    # Half-capable legacy agy (no ACP) must NOT claim native_mcp / read_only_enforcement / acp.
    legacy_agy = probe_driver_capabilities(
        "antigravity", available=True, acp_available=False, bwrap_available=True
    )
    assert legacy_agy == DriverCapabilities(
        persistent_session=True,
        native_mcp=False,
        thinking_level=True,
        os_bwrap=True,
        read_only_enforcement=False,
        acp_protocol=False,
    )

    # Full ACP agy matches first-class parity with pi plus acp_protocol=True.
    full_agy = probe_driver_capabilities(
        "antigravity", available=True, acp_available=True, bwrap_available=True
    )
    pi_caps = probe_driver_capabilities("pi", available=True, bwrap_available=True)
    assert full_agy.persistent_session is True
    assert full_agy.native_mcp is True
    assert full_agy.thinking_level is True
    assert full_agy.os_bwrap is True
    assert full_agy.read_only_enforcement is True
    assert full_agy.acp_protocol is True
    assert pi_caps.acp_protocol is False
    assert pi_caps.native_mcp is True
    assert pi_caps.thinking_level is True

    # Catalog probe propagates real capabilities & supports_control_plane per driver.
    reset_driver_catalog_cache()
    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: False)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codex.codex_available", lambda: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.antigravity.antigravity_available", lambda: True)
    monkeypatch.setattr("olympus.harness.antigravity.antigravity_acp_available", lambda: True)
    monkeypatch.setattr(catalog, "probe_bwrap_tmpfs", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(
        catalog,
        "_resolve_cli_binary",
        lambda env_var, default_name: "/fake/bin/agy" if default_name == "agy" else None,
    )
    monkeypatch.setattr(
        catalog,
        "run_probe_command",
        lambda cmd, **_kw: ProbeCommandResult(
            returncode=0, stdout="gemini-helium-high\tGemini Helium (High)\n", stderr=""
        ),
    )
    entries = probe_driver_catalog(refresh=True, timeout_seconds=1.0)
    by_id = {e.id: e for e in entries}
    assert by_id["pi"].available is False
    assert by_id["pi"].capabilities == DriverCapabilities()
    assert by_id["antigravity"].available is True
    assert by_id["antigravity"].supports_control_plane is True
    assert by_id["antigravity"].capabilities == full_agy
    reset_driver_catalog_cache()


def test_error_classification_helpers() -> None:
    assert classify_driver_error("final_response") == "none"
    assert is_quota_or_rate_limit_error("quota_exceeded: out of credits") is True
    assert is_quota_or_rate_limit_error("antigravity_error: HTTP 429 Too Many Requests") is True
    assert is_quota_or_rate_limit_error("pi_error: daily limit reached") is True
    assert is_quota_or_rate_limit_error("timeout") is False
    assert is_quota_or_rate_limit_error("max_steps_exceeded") is False
    assert is_quota_or_rate_limit_error("antigravity_error: syntax error") is False
    assert is_transient_stream_error("stream disconnected: 503 service unavailable") is True


def test_fallback_env_and_config_resolution_are_opt_in_with_zero_side_effects() -> None:
    assert resolve_fallback_driver_env({}) == (None, None)
    assert resolve_fallback_driver_env(
        {"OLYMPUS_FALLBACK_DRIVER": "antigravity", "OLYMPUS_FALLBACK_MODEL": "gemini-helium"}
    ) == ("antigravity", "gemini-helium")
    assert resolve_fallback_driver_env(
        {"OLYMPUS_FALLBACK_DRIVER": "antigravity@gemini-helium"}
    ) == ("antigravity", "gemini-helium")
    with pytest.raises(ValueError, match="requires OLYMPUS_FALLBACK_DRIVER"):
        resolve_fallback_driver_env({"OLYMPUS_FALLBACK_MODEL": "gemini-helium"})

    # Unconfigured ExecutionDriversConfig has None fallback and returns raw factories.
    default_cfg = ExecutionDriversConfig.resolve(env={})
    assert default_cfg.fallback_driver is None
    assert default_cfg.fallback_model is None
    assert default_cfg.resolve_fallback_target_for_role("worker") is None
    raw_factories = default_driver_factories(store=None, run_id=None, execution_drivers=default_cfg)
    assert not isinstance(raw_factories["pi"](), QuotaFallbackDriver)

    # Configured fallback preserves primary thinking_level strictly.
    defaults = RoleModelDefaults(
        primary=ModelSlotConfig(
            kind="driver",
            provider="pi",
            model="google-ai-ultra/gemini-helium",
            thinking_level="high",
        )
    )
    cfg = defaults.resolve_execution_drivers(
        env={
            "OLYMPUS_FALLBACK_DRIVER": "antigravity",
            "OLYMPUS_FALLBACK_MODEL": "gemini-helium",
        }
    )
    assert cfg.fallback_driver == "antigravity"
    assert cfg.fallback_model == "gemini-helium"
    fb_target = cfg.resolve_fallback_target_for_role("stage")
    assert fb_target == DriverTarget(
        driver="antigravity",
        model="gemini-helium",
        thinking_level="high",
    )

    # Validation rejects model-without-driver and removed native fallback.
    with pytest.raises(ValidationError):
        DriverTarget(driver="pi", fallback_model="gemini-helium")
    with pytest.raises(ValidationError):
        ExecutionDriversConfig(fallback_driver="native")


def test_quota_fallback_driver_triggers_only_on_quota_errors_and_preserves_thinking(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "run.db")
    run_id = store.create_run(title="fb", mode=RunMode.SIMULATION, budget_policy=BudgetPolicy())

    quota_fail = TurnOutcome(
        completed=False,
        stop_reason="quota_exceeded: Google AI Ultra quota exhausted",
        final_content="",
        steps_taken=0,
        total_input_tokens=10,
        driver_name="pi",
    )
    fb_ok = TurnOutcome(
        completed=True,
        stop_reason="final_response",
        final_content="recovered via antigravity",
        steps_taken=1,
        total_input_tokens=50,
        total_output_tokens=20,
        driver_name="antigravity",
        session_id="acp-fb-01",
        native_session_persisted=True,
    )
    primary = _StubDriver("pi", quota_fail)
    fallback = _StubDriver("antigravity", fb_ok)
    wrapper = QuotaFallbackDriver(
        primary,
        fallback_factory=lambda: fallback,
        fallback_driver_name="antigravity",
        fallback_model="gemini-helium",
        store=store,
        run_id=run_id,
        default_thinking_level="high",
    )
    assert get_driver_capabilities(wrapper) == primary.capabilities

    seen_events: list[tuple[str, dict[str, Any]]] = []
    outcome = wrapper.run_turn(
        _request(tmp_path),
        on_event=lambda kind, payload: seen_events.append((kind, payload)),
    )
    assert outcome.completed is True
    assert outcome.driver_name == "antigravity"
    assert outcome.final_content == "recovered via antigravity"
    assert outcome.total_input_tokens == 60
    assert outcome.total_output_tokens == 20
    assert outcome.receipt["quota_fallback"]["error_kind"] == "quota_exceeded"
    assert outcome.receipt["quota_fallback"]["thinking_level"] == "high"

    # Fallback request must preserve thinking_level="high" and isolate session_dir/session_id.
    assert len(fallback.requests) == 1
    fb_req = fallback.requests[0]
    assert fb_req.model == "gemini-helium"
    assert fb_req.thinking_level == "high"
    assert fb_req.session_id is None
    assert fb_req.session_dir == tmp_path / "sess" / "fallback-antigravity"
    assert fb_req.pi_provider is None

    # Observable event emitted both to callback and RunStore.
    assert any(kind == "driver.quota_fallback" for kind, _ in seen_events)
    assert any(e.event_type == "driver.quota_fallback" for e in store.list_events(run_id))

    # Non-quota error must NOT trigger fallback.
    non_quota_primary = _StubDriver(
        "pi",
        TurnOutcome(
            completed=False,
            stop_reason="timeout",
            final_content="",
            steps_taken=1,
            driver_name="pi",
        ),
    )
    unused_fallback = _StubDriver("antigravity", fb_ok)
    wrapper2 = QuotaFallbackDriver(
        non_quota_primary,
        fallback_factory=lambda: unused_fallback,
        fallback_driver_name="antigravity",
        fallback_model="gemini-helium",
    )
    out2 = wrapper2.run_turn(_request(tmp_path))
    assert out2.completed is False
    assert out2.stop_reason == "timeout"
    assert len(unused_fallback.requests) == 0


def test_default_driver_factories_wraps_primary_only_when_fallback_configured() -> None:
    cfg = ExecutionDriversConfig.resolve(
        worker_target=DriverTarget(
            driver="pi", model="google-ai-ultra/gemini-helium", thinking_level="high"
        ),
        fallback_driver="antigravity",
        fallback_model="gemini-helium",
        env={},
    )
    registry = DriverRegistry(
        factories=default_driver_factories(store=None, run_id=None, execution_drivers=cfg)
    )
    pi_driver, _ = registry.resolve("pi")
    agy_driver, _ = registry.resolve("antigravity")
    assert isinstance(pi_driver, QuotaFallbackDriver)
    assert not isinstance(agy_driver, QuotaFallbackDriver)

"""Unit tests for unified provider/driver model discovery and dual-tier role defaults."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from olympus.core.store import RunStore
from olympus.harness import catalog
from olympus.harness.catalog import (
    DriverCatalogEntry,
    ModelCatalogItem,
    ModelOptionSpec,
    ModelSlotConfig,
    RoleModelDefaults,
    load_role_model_defaults,
    model_defaults_path,
    parse_antigravity_models_output,
    parse_codebuddy_help_output,
    parse_opencode_models_output,
    parse_pi_models_output,
    probe_driver_catalog,
    reset_driver_catalog_cache,
    sanitize_probe_error,
    save_role_model_defaults,
)
from olympus.harness.cli_env import ProbeCommandResult
from olympus.harness.codebuddy import _CodeBuddyTurn
from olympus.harness.driver import DriverTurnRequest
from olympus.providers.base import MockLLMProvider
from olympus.web.server import AriadneApp, create_fastapi_app
from olympus.web.supervisor import RunSupervisor


def test_parse_pi_models_output() -> None:
    sample = """
provider         model                  context  max-out  thinking  images
google-ai-ultra  gemini-helium          1.0M     65.5K    yes       yes
google-ai-ultra  gemini-4-neon          1.0M     65.5K    yes       yes
xai              grok-4.6               500K     500K     no        yes
"""
    items = parse_pi_models_output(sample)
    assert [m.id for m in items] == [
        "google-ai-ultra/gemini-helium",
        "google-ai-ultra/gemini-4-neon",
        "xai/grok-4.6",
    ]
    assert items[0].label == "gemini-helium"
    assert items[0].provider_prefix == "google-ai-ultra"
    assert items[0].context_window == "1.0M"
    assert items[0].supports_thinking is True
    assert items[0].options[0].id == "thinking"
    assert "high" in items[0].options[0].values
    assert items[2].supports_thinking is False
    assert items[2].options == []


def test_parse_opencode_models_output() -> None:
    sample = """
\x1b[32mopencode/deepseek-v4.1-flash-free\x1b[0m
opencode/hy4-flash-free
ignored informational line with spaces
opencode/deepseek-v4.1-flash-free
"""
    items = parse_opencode_models_output(sample)
    assert [m.id for m in items] == [
        "opencode/deepseek-v4.1-flash-free",
        "opencode/hy4-flash-free",
    ]
    assert items[0].provider_prefix == "opencode"
    assert items[0].label == "deepseek-v4.1-flash-free"


def test_parse_codebuddy_help_output() -> None:
    sample = """
  --model <model>   Currently supported: (qwen4-max, deepseek-v4.1-flash, glm-5.4)
  --effort <level>  Reasoning effort level (minimal, low, medium, high, xhigh, max)
"""
    items = parse_codebuddy_help_output(sample)
    assert [m.id for m in items] == ["qwen4-max", "deepseek-v4.1-flash", "glm-5.4"]
    assert items[0].supports_thinking is True
    assert items[0].options[0].id == "effort"
    assert items[0].options[0].values == ["minimal", "low", "medium", "high", "xhigh", "max"]


def test_sanitize_probe_error_redacts_secrets_and_env() -> None:
    secret_env = {"MY_API_TOKEN": "super-secret-oauth-token-12345"}
    raw = (
        "Auth failed: Bearer tok_abcdef123456 "
        "key=sk-live1234567890 "
        "val=super-secret-oauth-token-12345"
    )
    cleaned = sanitize_probe_error(raw, env=secret_env)
    assert cleaned is not None
    assert "tok_abcdef123456" not in cleaned
    assert "sk-live1234567890" not in cleaned
    assert "super-secret-oauth-token-12345" not in cleaned
    assert "[REDACTED]" in cleaned


def test_probe_driver_catalog_timeout_redaction_and_caching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_driver_catalog_cache()
    calls: list[list[str]] = []

    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: True)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda: True)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codex.codex_available", lambda: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.antigravity.antigravity_available", lambda: False)
    monkeypatch.setattr(
        catalog,
        "_resolve_cli_binary",
        lambda env_var, default_name: f"/fake/bin/{default_name}"
        if default_name in {"pi", "opencode"}
        else None,
    )

    def _fake_probe(cmd: list[str], **_kwargs: object) -> ProbeCommandResult:
        calls.append(cmd)
        if cmd[0].endswith("pi"):
            return ProbeCommandResult(
                returncode=None,
                stdout="",
                stderr="",
                timed_out=True,
                error="probe timed out",
            )
        return ProbeCommandResult(
            returncode=1,
            stdout="",
            stderr="fatal error Bearer secret_token_xyz987654",
        )

    monkeypatch.setattr(catalog, "run_probe_command", _fake_probe)

    first = probe_driver_catalog(refresh=True, timeout_seconds=1.0, cache_ttl_seconds=60.0)
    by_id = {entry.id: entry for entry in first}
    assert by_id["pi"].available is True
    assert by_id["pi"].models == []
    assert by_id["pi"].error == "model probe timed out"
    assert by_id["opencode"].available is True
    assert by_id["opencode"].models == []
    assert by_id["opencode"].error is not None
    assert "secret_token_xyz987654" not in by_id["opencode"].error
    assert "[REDACTED]" in by_id["opencode"].error
    assert by_id["codebuddy"].available is False
    assert by_id["codebuddy"].error == "not found on PATH"
    assert by_id["antigravity"].available is False
    assert by_id["antigravity"].error == "not found on PATH"
    assert by_id["antigravity"].supports_control_plane is False

    # Cached second call must not invoke subprocess again.
    call_count = len(calls)
    second = probe_driver_catalog(refresh=False, timeout_seconds=1.0, cache_ttl_seconds=60.0)
    assert len(calls) == call_count
    assert [e.id for e in second] == [e.id for e in first]
    reset_driver_catalog_cache()


def test_parse_antigravity_models_output_strips_ansi_and_spinners() -> None:
    sample = (
        "\x1b[?25lFetching available models...\r"
        "\x1b[32mgemini-4-neon-high\x1b[0m\tGemini Neon (High)\n"
        "Fetching available models...\n"
        "gemini-4-neon-high\tGemini Neon (High)\n"
        "claude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
        "gemini-pro-orchestrator-neon  Orchestrator (Neon)\n"
        "Not a valid model sentence\n"
    )
    items = parse_antigravity_models_output(sample)
    assert [m.id for m in items] == [
        "gemini-4-neon-high",
        "claude-opus-5-5-high",
        "gemini-pro-orchestrator-neon",
    ]
    assert items[0].label == "Gemini Neon (High)"
    assert items[0].provider_prefix == "gemini"
    assert items[0].supports_thinking is True
    assert items[0].options[0].id == "thinking"
    assert items[0].options[0].default == "high"
    assert items[1].label == "Claude Opus 5.5 (High)"
    assert items[1].provider_prefix == "claude"
    assert items[1].supports_thinking is True
    assert items[2].label == "Orchestrator (Neon)"
    assert items[2].supports_thinking is False
    assert items[2].options == []


def test_parse_antigravity_models_filters_disallowed_helium_and_sets_thinking() -> None:
    sample = (
        "gemini-helium-low\tGemini Helium (Low)\n"
        "gemini-helium-medium\tGemini Helium (Medium)\n"
        "gemini-helium-high\tGemini Helium (High)\n"
        "gemini-helium-xhigh\tGemini Helium (XHigh)\n"
        "gemini-helium\tGemini Helium\n"
        "gemini-4-carbon-medium\tGemini Carbon (Medium)\n"
    )
    items = parse_antigravity_models_output(sample)
    assert [m.id for m in items] == [
        "gemini-helium-high",
        "gemini-helium",
        "gemini-4-carbon-medium",
    ]
    for helium_item in items[:2]:
        assert helium_item.supports_thinking is True
        assert len(helium_item.options) == 1
        assert helium_item.options[0].id == "thinking"
        assert helium_item.options[0].values == ["high"]
        assert helium_item.options[0].default == "high"
    assert items[2].supports_thinking is True
    assert items[2].options[0].values == ["low", "medium", "high", "xhigh"]
    assert items[2].options[0].default == "medium"


def test_probe_driver_catalog_antigravity_models_timeout_and_cache_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_driver_catalog_cache()
    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: False)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codex.codex_available", lambda: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.antigravity.antigravity_available", lambda: True)
    monkeypatch.setattr(
        catalog,
        "_resolve_cli_binary",
        lambda env_var, default_name: "/fake/bin/agy" if default_name == "agy" else None,
    )

    monkeypatch.setattr(
        catalog,
        "run_probe_command",
        lambda cmd, **_kw: ProbeCommandResult(
            returncode=0,
            stdout="Fetching available models...\rgemini-4-neon-high\tGemini Neon (High)\n",
            stderr="Fetching available models...\r",
        ),
    )
    monkeypatch.setenv("OLYMPUS_AGY_BIN", "/fake/bin/agy-v1")
    entries = probe_driver_catalog(refresh=True, timeout_seconds=2.0, cache_ttl_seconds=60.0)
    agy_entry = next(e for e in entries if e.id == "antigravity")
    assert agy_entry.available is True
    assert agy_entry.label == "Antigravity"
    assert agy_entry.supports_control_plane is False
    assert [m.id for m in agy_entry.models] == ["gemini-4-neon-high"]
    assert agy_entry.error is None

    # Changing OLYMPUS_AGY_BIN invalidates cache key and hits timeout protection.
    monkeypatch.setenv("OLYMPUS_AGY_BIN", "/fake/bin/agy-v2")
    monkeypatch.setattr(
        catalog,
        "run_probe_command",
        lambda cmd, **_kw: ProbeCommandResult(
            returncode=None,
            stdout="",
            stderr="",
            timed_out=True,
            error="probe timed out",
        ),
    )
    entries2 = probe_driver_catalog(refresh=False, timeout_seconds=1.0, cache_ttl_seconds=60.0)
    agy_entry2 = next(e for e in entries2 if e.id == "antigravity")
    assert agy_entry2.available is True
    assert agy_entry2.models == []
    assert agy_entry2.error == "model probe timed out"
    assert agy_entry2.supports_control_plane is False
    reset_driver_catalog_cache()


def test_probe_driver_catalog_coalesces_concurrent_cold_probes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    reset_driver_catalog_cache()
    probe_calls = 0
    probe_lock = threading.Lock()

    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: False)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codex.codex_available", lambda: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.antigravity.antigravity_available", lambda: True)
    monkeypatch.setattr(
        catalog,
        "_resolve_cli_binary",
        lambda env_var, default_name: "/fake/bin/agy" if default_name == "agy" else None,
    )

    def _slow_probe(_cmd: list[str], **_kw: object) -> ProbeCommandResult:
        nonlocal probe_calls
        with probe_lock:
            probe_calls += 1
        threading.Event().wait(0.15)
        return ProbeCommandResult(
            returncode=0,
            stdout="gemini-4-neon-high\tGemini Neon (High)\n",
            stderr="",
        )

    monkeypatch.setattr(catalog, "run_probe_command", _slow_probe)

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(
            pool.map(
                lambda _: probe_driver_catalog(refresh=False, timeout_seconds=2.0),
                range(5),
            )
        )

    assert probe_calls == 1
    assert all(
        next(e for e in batch if e.id == "antigravity").models[0].id == "gemini-4-neon-high"
        for batch in results
    )
    reset_driver_catalog_cache()


def test_role_model_defaults_persistence_validation_and_corrupt_fallback(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    # Missing file falls back cleanly to auto.
    initial = load_role_model_defaults(home)
    assert initial.primary.kind == "auto"
    assert initial.worker.kind == "auto"

    # Rejects removed native driver, invalid thinking levels, and API worker slot.
    with pytest.raises(ValidationError):
        ModelSlotConfig(kind="driver", provider="native")
    with pytest.raises(ValidationError):
        ModelSlotConfig(kind="driver", provider="pi", model="x/y", thinking_level="turbo")
    with pytest.raises(ValidationError):
        RoleModelDefaults(
            worker=ModelSlotConfig(kind="api", provider="custom-compat", model="demo-flash")
        )

    desired = RoleModelDefaults(
        primary=ModelSlotConfig(
            kind="driver",
            provider="pi",
            model="google-ai-ultra/gemini-helium",
            thinking_level="high",
        ),
        worker=ModelSlotConfig(
            kind="driver",
            provider="codebuddy",
            model="qwen4-max",
            thinking_level="medium",
        ),
    )
    save_role_model_defaults(desired, olympus_home=home)
    loaded = load_role_model_defaults(home)
    assert loaded == desired
    assert model_defaults_path(home).is_file()

    # Inline driver override derives pi_provider from effective specs and scopes thinking_level.
    overridden = loaded.resolve_driver_overrides(
        stage_driver="pi@xai/grok-4.6",
        reviewer_driver="pi@xai/grok-4.6",
        env={},
    )
    assert overridden["pi_provider"] == "xai"
    assert overridden["thinking_level"] == "medium"

    from_auto = RoleModelDefaults().resolve_driver_overrides(
        stage_driver="pi@google-ai-ultra/gemini-helium",
        env={},
    )
    assert from_auto["pi_provider"] == "google-ai-ultra"
    assert from_auto["thinking_level"] is None

    # Corrupt JSON degrades gracefully to safe auto defaults.
    model_defaults_path(home).write_text("{corrupt json", encoding="utf-8")
    degraded = load_role_model_defaults(home)
    assert degraded.primary.kind == "auto"
    assert degraded.worker.kind == "auto"


def test_codebuddy_turn_passes_effort_when_thinking_level_set(tmp_path: Path) -> None:
    req = DriverTurnRequest(
        workspace_path=tmp_path,
        env_root=tmp_path,
        system_prompt="sys",
        user_prompt="hi",
        actor="worker",
        model="qwen4-max",
        thinking_level="high",
    )
    turn = _CodeBuddyTurn(
        request=req,
        binary="/usr/bin/codebuddy",
        store=None,
        run_id=None,
        thinking_level=None,
        context_window=None,
        cancel_grace_seconds=1.0,
        term_grace_seconds=1.0,
        on_event=None,
    )
    cmd = turn._build_command()
    assert "--model" in cmd and "qwen4-max" in cmd
    assert "--effort" in cmd and "high" in cmd


def test_web_providers_and_model_defaults_roundtrip_and_run_inheritance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    home = tmp_path / "olympus-home"

    fake_drivers = [
        DriverCatalogEntry(
            id="pi",
            label="Pi",
            available=True,
            models=[
                ModelCatalogItem(
                    id="google-ai-ultra/gemini-helium",
                    label="gemini-helium",
                    provider_prefix="google-ai-ultra",
                    context_window="1.0M",
                    supports_thinking=True,
                    options=[
                        ModelOptionSpec(
                            id="thinking",
                            label="Thinking",
                            values=["off", "low", "medium", "high"],
                        )
                    ],
                )
            ],
            error=None,
        )
    ]
    monkeypatch.setattr("olympus.web.supervisor.probe_driver_catalog", lambda **_kw: fake_drivers)

    store = RunStore(ws / ".olympus" / "olympus.db")
    sup = RunSupervisor(
        store=store,
        workspace_root=ws,
        olympus_home=home,
        provider_builder=lambda **_kwargs: MockLLMProvider(),
    )
    monkeypatch.setattr(
        sup,
        "_launch",
        lambda run_id, **_kw: {"run_id": run_id, "status": "queued"},
    )
    app_service = AriadneApp(
        store=store,
        workspace_root=ws,
        olympus_home=home,
        supervisor=sup,
    )
    api = create_fastapi_app(app_service)

    try:
        with TestClient(api) as client:
            res = client.get("/api/providers")
            assert res.status_code == 200
            entries = {item["id"]: item for item in res.json()["providers"]}
            assert entries["pi"]["kind"] == "driver"
            assert entries["pi"]["available"] is True
            assert entries["pi"]["models"][0]["id"] == "google-ai-ultra/gemini-helium"
            assert entries["openai"]["kind"] == "api"

            # Persist dual-tier defaults via PATCH /api/model-defaults
            patch_res = client.patch(
                "/api/model-defaults",
                json={
                    "primary": {
                        "kind": "driver",
                        "provider": "pi",
                        "model": "google-ai-ultra/gemini-helium",
                        "thinking_level": "high",
                    },
                    "worker": {
                        "kind": "driver",
                        "provider": "codebuddy",
                        "model": "qwen4-max",
                    },
                },
            )
            assert patch_res.status_code == 200
            defaults = patch_res.json()["defaults"]
            assert defaults["primary"]["provider"] == "pi"
            assert defaults["primary"]["thinking_level"] == "high"
            assert defaults["worker"]["provider"] == "codebuddy"
            # Verify out-of-repo storage (nothing created under workspace repo)
            assert (home / "model_defaults.json").is_file()
            assert not (ws / "model_defaults.json").exists()

            # Create a run without explicit driver overrides -> inherits saved dual-tier defaults.
            run_res = client.post(
                "/api/runs",
                json={
                    "title": "Inherited defaults run",
                    "raw_input": "Build an inventory service",
                    "workflow_name": "product_blueprint",
                    "provider_config": {"provider": "mock"},
                    "sync": False,
                },
            )
            assert run_res.status_code == 200, run_res.text
            run_id = run_res.json()["run_id"]
            snap = store.get_run(run_id)
            drivers = snap["execution_drivers"]
            assert drivers["stage_driver"] == "pi@google-ai-ultra/gemini-helium"
            assert drivers["reviewer_driver"] == "pi@google-ai-ultra/gemini-helium"
            assert drivers["worker_driver"] == "codebuddy@qwen4-max"
            assert drivers["thinking_level"] == "high"
            assert drivers["pi_provider"] == "google-ai-ultra"

            # Explicit inline override wins over persisted defaults.
            override_res = client.post(
                "/api/runs",
                json={
                    "title": "Inline override run",
                    "raw_input": "Build an inventory service",
                    "workflow_name": "product_blueprint",
                    "provider_config": {"provider": "mock"},
                    "worker_driver": "opencode@opencode/hy4-flash-free",
                    "sync": False,
                },
            )
            assert override_res.status_code == 200
            snap2 = store.get_run(override_res.json()["run_id"])
            assert snap2["execution_drivers"]["worker_driver"] == "opencode@opencode/hy4-flash-free"
            assert (
                snap2["execution_drivers"]["stage_driver"] == "pi@google-ai-ultra/gemini-helium"
            )

            # Reject API provider for coding worker slot with 422.
            bad_worker = client.patch(
                "/api/model-defaults",
                json={
                    "worker": {
                        "kind": "api",
                        "provider": "openai",
                        "model": "gpt-4o-mini",
                    }
                },
            )
            assert bad_worker.status_code == 422

            # Allow antigravity/agy in primary slot (ACP first-class) as well as worker slot.
            for agy_driver in ("antigravity", "agy"):
                agy_primary = client.patch(
                    "/api/model-defaults",
                    json={
                        "primary": {
                            "kind": "driver",
                            "provider": agy_driver,
                            "model": "gemini-4-neon-high",
                        }
                    },
                )
                assert agy_primary.status_code == 200
                assert agy_primary.json()["defaults"]["primary"]["provider"] == agy_driver
            # Restore primary slot to pi before testing worker slot and ZeusWebBridge forwarding.
            restore_primary = client.patch(
                "/api/model-defaults",
                json={
                    "primary": {
                        "kind": "driver",
                        "provider": "pi",
                        "model": "google-ai-ultra/gemini-helium",
                        "thinking_level": "high",
                    }
                },
            )
            assert restore_primary.status_code == 200

            good_agy_worker = client.patch(
                "/api/model-defaults",
                json={
                    "worker": {
                        "kind": "driver",
                        "provider": "antigravity",
                        "model": "gemini-4-neon-high",
                    }
                },
            )
            assert good_agy_worker.status_code == 200
            assert good_agy_worker.json()["defaults"]["worker"]["provider"] == "antigravity"
            # Restore codebuddy worker before verifying ZeusWebBridge forwarding below.
            restore_res = client.patch(
                "/api/model-defaults",
                json={
                    "worker": {
                        "kind": "driver",
                        "provider": "codebuddy",
                        "model": "qwen4-max",
                    }
                },
            )
            assert restore_res.status_code == 200

            # ZeusWebBridge forwards persisted dual-tier drivers into ZeusConfig.
            zeus_svc = app_service.zeus_bridge._build_zeus_service(control_plane=True)
            assert zeus_svc.config.stage_driver == "pi@google-ai-ultra/gemini-helium"
            assert zeus_svc.config.reviewer_driver == "pi@google-ai-ultra/gemini-helium"
            assert zeus_svc.config.worker_driver == "codebuddy@qwen4-max"

            # Reset clears defaults back to auto.
            reset_res = client.patch("/api/model-defaults", json={"reset": True})
            assert reset_res.status_code == 200
            assert reset_res.json()["defaults"]["primary"]["kind"] == "auto"
            assert reset_res.json()["defaults"]["worker"]["kind"] == "auto"
    finally:
        sup.shutdown()


def test_role_model_defaults_allows_primary_antigravity_and_persists_roundtrip(
    tmp_path: Path,
) -> None:
    import json

    for driver_name in ("antigravity", "agy"):
        cfg = RoleModelDefaults(
            primary=ModelSlotConfig(
                kind="driver",
                provider=driver_name,
                model="gemini-4-neon-high",
                thinking_level="high",
            )
        )
        assert cfg.primary.provider == driver_name

    home = tmp_path / "olympus-home"
    defaults_file = model_defaults_path(home)
    defaults_file.parent.mkdir(parents=True, exist_ok=True)
    defaults_file.write_text(
        json.dumps(
            {
                "primary": {
                    "kind": "driver",
                    "provider": "antigravity",
                    "model": "gemini-4-neon-high",
                },
                "worker": {
                    "kind": "driver",
                    "provider": "antigravity",
                    "model": "gemini-4-neon-high",
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = load_role_model_defaults(home)
    assert loaded.primary.kind == "driver"
    assert loaded.primary.provider == "antigravity"
    assert loaded.worker.kind == "driver"
    assert loaded.worker.provider == "antigravity"

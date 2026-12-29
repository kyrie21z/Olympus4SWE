"""Read-only external driver model catalog discovery and out-of-repo role defaults.

All driver probes are strictly read-only, bounded by a short timeout, cached with a
TTL, and redacted so OAuth tokens or API keys never leave the process. Persisted
dual-tier role defaults live under ``$OLYMPUS_HOME/model_defaults.json`` outside any
target repository.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator

from olympus.core.contracts import StrictModel
from olympus.core.global_store import resolve_olympus_home
from olympus.harness.cli_env import (
    clear_cli_binary_cache,
    resolve_cli_binary,
    run_probe_command,
)
from olympus.harness.driver import (
    VALID_THINKING_LEVELS,
    DriverCapabilities,
    DriverTarget,
    ExecutionDriversConfig,
    merge_fallback_settings,
)
from olympus.harness.holdout_isolation import probe_bwrap_tmpfs

_PI_THINKING_VALUES: tuple[str, ...] = (
    "off",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
_CODEBUDDY_EFFORT_VALUES: tuple[str, ...] = (
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{12,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{12,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
)
_SECRET_ENV_KEYWORDS: tuple[str, ...] = (
    "KEY",
    "TOKEN",
    "SECRET",
    "AUTH",
    "PASSWORD",
    "COOKIE",
)
_CODEBUDDY_MODELS_RE = re.compile(r"Currently supported:\s*\(([^)]+)\)", re.IGNORECASE)
_CODEBUDDY_EFFORT_RE = re.compile(r"--effort\s+<[^>]+>.*?\(([^)]+)\)", re.IGNORECASE)
_OPENCODE_MODEL_RE = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._:@-]+)+$")
_AGY_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
_AGY_KNOWN_FAMILIES: frozenset[str] = frozenset({"gemini", "claude", "gpt", "o1", "o3", "o4"})

_DEFAULTS_FILENAME = "model_defaults.json"
_DEFAULTS_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_CATALOG_CACHE: dict[tuple[str, ...], tuple[float, list[DriverCatalogEntry]]] = {}
_INFLIGHT_PROBES: dict[tuple[str, ...], threading.Event] = {}

BUILTIN_DRIVER_IDS: tuple[str, ...] = (
    "pi",
    "opencode",
    "codebuddy",
    "codex",
    "zcode",
    "antigravity",
)

_DRIVER_LABELS: dict[str, str] = {
    "pi": "Pi",
    "opencode": "OpenCode",
    "codebuddy": "CodeBuddy",
    "codex": "Codex",
    "zcode": "ZCode",
    "antigravity": "Antigravity",
}


class ModelOptionSpec(StrictModel):
    """One selectable per-model parameter (e.g. Pi ``thinking`` or CodeBuddy ``effort``)."""

    id: str
    label: str
    values: list[str] = Field(default_factory=list)
    default: str | None = None


class ModelCatalogItem(StrictModel):
    """One discovered or configured model exposed under a provider or external driver."""

    id: str
    label: str
    provider_prefix: str | None = None
    context_window: str | None = None
    supports_thinking: bool = False
    options: list[ModelOptionSpec] = Field(default_factory=list)


class DriverCatalogEntry(StrictModel):
    """Availability, deterministic capabilities, and discovered models for one external driver."""

    id: str
    label: str
    available: bool
    models: list[ModelCatalogItem] = Field(default_factory=list)
    error: str | None = None
    supports_control_plane: bool = True
    capabilities: DriverCapabilities = Field(default_factory=DriverCapabilities)


def probe_driver_capabilities(
    driver_name: str,
    *,
    available: bool | None = None,
    acp_available: bool | None = None,
    bwrap_available: bool | None = None,
    effort_available: bool | None = None,
) -> DriverCapabilities:
    """Return the deterministic executable :class:`DriverCapabilities` for ``driver_name``.

    Unavailable drivers always report all-``False`` capabilities so callers never treat an
    uninstalled or half-configured driver as full-capability.
    """
    normalized = driver_name.strip().lower()
    if normalized == "agy":
        normalized = "antigravity"
    if available is False:
        return DriverCapabilities()

    if normalized == "antigravity":
        from olympus.harness.antigravity import (
            antigravity_acp_available,
            antigravity_available,
            antigravity_capabilities,
        )

        if (
            available is None
            and acp_available is None
            and bwrap_available is None
            and effort_available is None
        ):
            return antigravity_capabilities()
        is_avail = antigravity_available() if available is None else available
        if not is_avail:
            return DriverCapabilities()
        has_acp = antigravity_acp_available() if acp_available is None else acp_available
        has_bwrap = (
            (probe_bwrap_tmpfs() is not None) if bwrap_available is None else bwrap_available
        )
        if effort_available is not None:
            has_thinking = bool(has_acp or effort_available)
        elif has_acp:
            has_thinking = True
        else:
            has_thinking = bool(antigravity_capabilities().thinking_level)
        return DriverCapabilities(
            persistent_session=True,
            native_mcp=bool(has_acp),
            thinking_level=has_thinking,
            os_bwrap=bool(has_bwrap),
            read_only_enforcement=bool(has_acp),
            acp_protocol=bool(has_acp),
        )

    probe_lookup = dict(builtin_driver_availability_probes())
    if available is None:
        if normalized == "claude_code":
            from olympus.harness.claude_code import claude_code_available

            is_avail = bool(claude_code_available())
        elif normalized in probe_lookup:
            is_avail = bool(probe_lookup[normalized]())
        else:
            is_avail = False
    else:
        is_avail = available
    if not is_avail:
        return DriverCapabilities()

    has_bwrap = (probe_bwrap_tmpfs() is not None) if bwrap_available is None else bwrap_available
    if normalized == "pi":
        return DriverCapabilities(
            persistent_session=True,
            native_mcp=True,
            thinking_level=True,
            os_bwrap=bool(has_bwrap),
            read_only_enforcement=True,
            acp_protocol=False,
        )
    if normalized == "opencode":
        return DriverCapabilities(
            persistent_session=True,
            native_mcp=True,
            thinking_level=False,
            os_bwrap=bool(has_bwrap),
            read_only_enforcement=True,
            acp_protocol=False,
        )
    if normalized == "codebuddy":
        return DriverCapabilities(
            persistent_session=True,
            native_mcp=True,
            thinking_level=True,
            os_bwrap=bool(has_bwrap),
            read_only_enforcement=True,
            acp_protocol=False,
        )
    if normalized == "codex":
        return DriverCapabilities(
            persistent_session=False,
            native_mcp=True,
            thinking_level=False,
            os_bwrap=bool(has_bwrap),
            read_only_enforcement=True,
            acp_protocol=False,
        )
    if normalized == "zcode":
        return DriverCapabilities(
            persistent_session=True,
            native_mcp=False,
            thinking_level=False,
            os_bwrap=bool(has_bwrap),
            read_only_enforcement=True,
            acp_protocol=False,
        )
    if normalized == "claude_code":
        return DriverCapabilities(
            persistent_session=True,
            native_mcp=True,
            thinking_level=False,
            os_bwrap=bool(has_bwrap),
            read_only_enforcement=True,
            acp_protocol=False,
        )
    return DriverCapabilities()


class ModelSlotConfig(StrictModel):
    """Persisted provider/driver, model, and reasoning-level binding for one role tier."""

    kind: Literal["auto", "api", "driver"] = "auto"
    provider: str | None = None
    model: str | None = None
    thinking_level: str | None = None

    @field_validator("provider", "model", mode="before")
    @classmethod
    def _clean_optional_str(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"Expected string, got {type(value).__name__}")
        cleaned = value.strip()
        return cleaned or None

    @field_validator("thinking_level", mode="before")
    @classmethod
    def _clean_thinking_level(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"thinking_level must be a string, got {type(value).__name__}")
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if cleaned not in VALID_THINKING_LEVELS:
            raise ValueError(
                f"Invalid thinking_level {value!r}; expected one of "
                f"{', '.join(sorted(VALID_THINKING_LEVELS))}"
            )
        return cleaned

    @model_validator(mode="after")
    def _validate_consistency(self) -> ModelSlotConfig:
        if self.kind == "auto":
            self.provider = None
            self.model = None
            self.thinking_level = None
            return self
        if not self.provider:
            raise ValueError(f"provider is required when kind is {self.kind!r}")
        normalized_provider = self.provider.lower()
        if self.kind == "driver" and normalized_provider == "native":
            raise ValueError(
                "Custom native coding agent has been removed; choose an external driver."
            )
        self.provider = normalized_provider if self.kind == "driver" else self.provider
        return self

    def to_driver_spec(self) -> str | None:
        """Format this slot as an external ``driver[@model]`` spec, or ``None``."""
        if self.kind != "driver" or not self.provider:
            return None
        if self.model:
            return f"{self.provider}@{self.model}"
        return self.provider

    def to_driver_target(self) -> DriverTarget | None:
        """Build an atomic :class:`DriverTarget` when this slot targets an external driver."""
        if self.kind != "driver" or not self.provider:
            return None
        return DriverTarget(
            driver=self.provider,
            model=self.model,
            pi_provider=self.effective_pi_provider(),
            thinking_level=self.thinking_level,
        )

    def effective_pi_provider(self) -> str | None:
        """Extract Pi's ``<provider>`` prefix from ``<provider>/<model>`` when applicable."""
        if self.kind != "driver" or self.provider != "pi" or not self.model:
            return None
        prefix, sep, rest = self.model.partition("/")
        if sep and prefix.strip() and rest.strip():
            return prefix.strip()
        return None


def _extract_pi_prefix_from_spec(spec: str | None) -> str | None:
    """Extract Pi's ``<provider>`` prefix from a ``pi@<provider>/<model>`` spec."""
    if not spec:
        return None
    cleaned = spec.strip()
    driver_name, sep, raw_model = cleaned.partition("@")
    if not sep or driver_name.strip().lower() != "pi":
        return None
    prefix, slash, rest = raw_model.strip().partition("/")
    if slash and prefix.strip() and rest.strip():
        return prefix.strip()
    return None


class RoleModelDefaults(StrictModel):
    """Out-of-repo dual-tier default model configuration persisted in ``$OLYMPUS_HOME``."""

    primary: ModelSlotConfig = Field(default_factory=ModelSlotConfig)
    worker: ModelSlotConfig = Field(default_factory=ModelSlotConfig)

    @model_validator(mode="after")
    def _validate_worker_slot(self) -> RoleModelDefaults:
        if self.worker.kind == "api":
            raise ValueError(
                "worker slot must use 'auto' or an external 'driver' "
                "(coding workers execute strictly via external drivers)"
            )
        return self

    def resolve_driver_overrides(
        self,
        *,
        stage_driver: str | None = None,
        worker_driver: str | None = None,
        reviewer_driver: str | None = None,
        thinking_level: str | None = None,
        pi_provider: str | None = None,
        fallback_driver: str | None = None,
        fallback_model: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, str | None]:
        """Fill unset driver args from saved defaults without overriding explicit inputs or env."""
        environ = os.environ if env is None else env
        primary_spec = self.primary.to_driver_spec()
        worker_spec = self.worker.to_driver_spec()

        env_stage = environ.get("OLYMPUS_STAGE_DRIVER", "").strip()
        env_reviewer = environ.get("OLYMPUS_REVIEWER_DRIVER", "").strip()
        env_worker = environ.get("OLYMPUS_WORKER_DRIVER", "").strip()

        inherited_primary = False
        eff_stage = stage_driver
        if eff_stage is None and not env_stage:
            eff_stage = primary_spec
            if primary_spec is not None:
                inherited_primary = True

        eff_reviewer = reviewer_driver
        if eff_reviewer is None and not env_reviewer:
            eff_reviewer = primary_spec
            if primary_spec is not None:
                inherited_primary = True

        inherited_worker = False
        eff_worker = worker_driver
        if eff_worker is None and not env_worker:
            eff_worker = worker_spec
            if worker_spec is not None:
                inherited_worker = True

        eff_thinking = thinking_level
        if eff_thinking is None and not environ.get("OLYMPUS_THINKING_LEVEL", "").strip():
            matched_primary = inherited_primary or (
                primary_spec is not None
                and (eff_stage == primary_spec or eff_reviewer == primary_spec)
            )
            matched_worker = inherited_worker or (
                worker_spec is not None and eff_worker == worker_spec
            )
            if matched_primary and self.primary.thinking_level:
                eff_thinking = self.primary.thinking_level
            elif matched_worker and self.worker.thinking_level:
                eff_thinking = self.worker.thinking_level

        eff_pi_provider = pi_provider
        if eff_pi_provider is None and not environ.get("OLYMPUS_PI_PROVIDER", "").strip():
            active_specs = (
                eff_stage or env_stage or None,
                eff_reviewer or env_reviewer or None,
                eff_worker or env_worker or None,
            )
            pi_prefixes = {
                prefix
                for spec in active_specs
                if (prefix := _extract_pi_prefix_from_spec(spec)) is not None
            }
            if len(pi_prefixes) == 1:
                eff_pi_provider = next(iter(pi_prefixes))

        eff_fb_driver, eff_fb_model = merge_fallback_settings(
            fallback_driver, fallback_model, environ
        )

        return {
            "stage_driver": eff_stage,
            "worker_driver": eff_worker,
            "reviewer_driver": eff_reviewer,
            "thinking_level": eff_thinking,
            "pi_provider": eff_pi_provider,
            "fallback_driver": eff_fb_driver,
            "fallback_model": eff_fb_model,
        }

    def resolve_execution_drivers(
        self,
        *,
        stage_driver: str | None = None,
        worker_driver: str | None = None,
        reviewer_driver: str | None = None,
        role_drivers: Mapping[str, str] | None = None,
        thinking_level: str | None = None,
        pi_provider: str | None = None,
        context_window: int | None = None,
        fallback_driver: str | None = None,
        fallback_model: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> ExecutionDriversConfig:
        """Build an :class:`ExecutionDriversConfig` preserving atomic per-slot targets."""
        environ = os.environ if env is None else env
        overrides = self.resolve_driver_overrides(
            stage_driver=stage_driver,
            worker_driver=worker_driver,
            reviewer_driver=reviewer_driver,
            thinking_level=thinking_level,
            pi_provider=pi_provider,
            fallback_driver=fallback_driver,
            fallback_model=fallback_model,
            env=environ,
        )
        primary_spec = self.primary.to_driver_spec()
        worker_spec = self.worker.to_driver_spec()
        primary_target = self.primary.to_driver_target()
        worker_target = self.worker.to_driver_target()
        explicit_thinking = (
            thinking_level or environ.get("OLYMPUS_THINKING_LEVEL", "").strip() or None
        )
        explicit_pi_provider = (
            pi_provider or environ.get("OLYMPUS_PI_PROVIDER", "").strip() or None
        )

        def _slot_target(
            spec: str | None,
            default_spec: str | None,
            default_target: DriverTarget | None,
        ) -> DriverTarget | None:
            if spec is None:
                return None
            if default_target is not None and spec == default_spec:
                return DriverTarget(
                    driver=default_target.driver,
                    model=default_target.model,
                    pi_provider=(
                        explicit_pi_provider
                        if default_target.driver == "pi" and explicit_pi_provider is not None
                        else default_target.pi_provider
                    ),
                    thinking_level=(
                        explicit_thinking
                        if explicit_thinking is not None
                        else default_target.thinking_level
                    ),
                    context_window=context_window or default_target.context_window,
                )
            return DriverTarget.from_spec(
                spec,
                pi_provider=explicit_pi_provider,
                thinking_level=explicit_thinking,
                context_window=context_window,
            )

        eff_stage_spec = (
            overrides["stage_driver"] or environ.get("OLYMPUS_STAGE_DRIVER", "").strip() or None
        )
        eff_reviewer_spec = (
            overrides["reviewer_driver"]
            or environ.get("OLYMPUS_REVIEWER_DRIVER", "").strip()
            or None
        )
        eff_worker_spec = (
            overrides["worker_driver"] or environ.get("OLYMPUS_WORKER_DRIVER", "").strip() or None
        )
        stage_t = _slot_target(eff_stage_spec, primary_spec, primary_target)
        reviewer_t = _slot_target(eff_reviewer_spec, primary_spec, primary_target)
        worker_t = _slot_target(eff_worker_spec, worker_spec, worker_target)
        return ExecutionDriversConfig.resolve(
            stage_driver=overrides["stage_driver"],
            worker_driver=overrides["worker_driver"],
            reviewer_driver=overrides["reviewer_driver"],
            role_drivers=role_drivers,
            stage_target=stage_t,
            worker_target=worker_t,
            reviewer_target=reviewer_t,
            thinking_level=overrides["thinking_level"],
            pi_provider=overrides["pi_provider"],
            context_window=context_window,
            fallback_driver=overrides["fallback_driver"],
            fallback_model=overrides["fallback_model"],
            env=environ,
        )

    def resolve_primary_api_provider(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> tuple[str | None, str | None]:
        """Inherit primary API provider/model when caller requested ``auto`` or left both unset."""
        req_provider = (provider or "").strip()
        req_model = (model or "").strip()
        if req_provider and req_provider.lower() != "auto":
            return req_provider, req_model or None
        if req_model:
            return req_provider or None, req_model
        if self.primary.kind == "api" and self.primary.provider:
            return self.primary.provider, self.primary.model
        return req_provider or None, None


def model_defaults_path(olympus_home: Path | str | None = None) -> Path:
    """Return ``$OLYMPUS_HOME/model_defaults.json``."""
    return resolve_olympus_home(olympus_home) / _DEFAULTS_FILENAME


def load_role_model_defaults(olympus_home: Path | str | None = None) -> RoleModelDefaults:
    """Read dual-tier role defaults safely; missing or corrupt files degrade to ``auto``."""
    path = model_defaults_path(olympus_home)
    if not path.is_file():
        return RoleModelDefaults()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return RoleModelDefaults.model_validate(raw)
    except Exception:  # noqa: BLE001 - corrupt user config must never break boot or API
        return RoleModelDefaults()
    return RoleModelDefaults()


def save_role_model_defaults(
    defaults: RoleModelDefaults,
    *,
    olympus_home: Path | str | None = None,
) -> RoleModelDefaults:
    """Atomically persist dual-tier role defaults under ``$OLYMPUS_HOME``."""
    target = model_defaults_path(olympus_home)
    payload = json.dumps(defaults.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
    with _DEFAULTS_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=".model_defaults.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                fh.write(payload)
                tmp_path = Path(fh.name)
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink()
    return defaults


def sanitize_probe_error(
    raw: str | None,
    *,
    env: Mapping[str, str] | None = None,
    max_chars: int = 160,
) -> str | None:
    """Strip ANSI codes and redact credentials/tokens before exposing any probe error."""
    if not raw:
        return None
    cleaned = _ANSI_ESCAPE_RE.sub("", str(raw))
    environ = os.environ if env is None else env
    for key, val in environ.items():
        if not val or len(val) < 6:
            continue
        upper_key = key.upper()
        if any(word in upper_key for word in _SECRET_ENV_KEYWORDS):
            cleaned = cleaned.replace(val, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned:
        return None
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def parse_pi_models_output(stdout: str) -> list[ModelCatalogItem]:
    """Parse tabular output from ``pi --list-models`` into structured catalog items."""
    text = _ANSI_ESCAPE_RE.sub("", stdout)
    items: list[ModelCatalogItem] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        cols = line.split()
        if len(cols) < 2:
            continue
        if cols[0].lower() == "provider" and cols[1].lower() == "model":
            continue
        if set(cols[0]) <= {"-", "=", "─"}:
            continue
        provider_prefix = cols[0].strip()
        model_name = cols[1].strip()
        if not provider_prefix or not model_name:
            continue
        full_id = f"{provider_prefix}/{model_name}"
        if full_id in seen:
            continue
        seen.add(full_id)
        context_window = cols[2].strip() if len(cols) >= 3 else None
        supports_thinking = len(cols) >= 5 and cols[4].strip().lower() in {"yes", "true", "1"}
        options: list[ModelOptionSpec] = []
        if supports_thinking:
            options.append(
                ModelOptionSpec(
                    id="thinking",
                    label="Thinking",
                    values=list(_PI_THINKING_VALUES),
                    default=None,
                )
            )
        items.append(
            ModelCatalogItem(
                id=full_id,
                label=model_name,
                provider_prefix=provider_prefix,
                context_window=context_window or None,
                supports_thinking=supports_thinking,
                options=options,
            )
        )
    return items


def parse_opencode_models_output(stdout: str) -> list[ModelCatalogItem]:
    """Parse ``opencode models`` output (one ``provider/model`` per line)."""
    text = _ANSI_ESCAPE_RE.sub("", stdout)
    items: list[ModelCatalogItem] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or " " in line or not _OPENCODE_MODEL_RE.match(line):
            continue
        if line in seen:
            continue
        seen.add(line)
        prefix, _, name = line.partition("/")
        items.append(
            ModelCatalogItem(
                id=line,
                label=name or line,
                provider_prefix=prefix or None,
                supports_thinking=False,
                options=[],
            )
        )
    return items


def parse_codebuddy_help_output(stdout: str) -> list[ModelCatalogItem]:
    """Extract supported models and ``--effort`` choices from ``codebuddy --help``."""
    text = _ANSI_ESCAPE_RE.sub("", stdout)
    match = _CODEBUDDY_MODELS_RE.search(text)
    if match is None:
        return []
    effort_values = list(_CODEBUDDY_EFFORT_VALUES)
    effort_match = _CODEBUDDY_EFFORT_RE.search(text)
    if effort_match is not None:
        parsed_levels = [
            lvl.strip().lower()
            for lvl in effort_match.group(1).split(",")
            if lvl.strip().lower() in VALID_THINKING_LEVELS
        ]
        if parsed_levels:
            effort_values = parsed_levels
    effort_option = ModelOptionSpec(
        id="effort",
        label="Reasoning Effort",
        values=effort_values,
        default=None,
    )
    items: list[ModelCatalogItem] = []
    seen: set[str] = set()
    for raw_model in match.group(1).split(","):
        model_id = raw_model.strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        items.append(
            ModelCatalogItem(
                id=model_id,
                label=model_id,
                provider_prefix=None,
                supports_thinking=True,
                options=[effort_option],
            )
        )
    return items


_AGY_EFFORT_SUFFIXES: tuple[str, ...] = ("xhigh", "high", "medium", "low")
_AGY_THINKING_VALUES: tuple[str, ...] = ("low", "medium", "high", "xhigh")


def _split_agy_effort_suffix(model_id: str) -> tuple[str, str | None]:
    leaf = model_id.rsplit("/", 1)[-1].lower()
    for suffix in _AGY_EFFORT_SUFFIXES:
        token = f"-{suffix}"
        if leaf.endswith(token) and len(leaf) > len(token):
            return leaf[: -len(token)], suffix
    return leaf, None


def parse_antigravity_models_output(stdout: str) -> list[ModelCatalogItem]:
    """Parse ``agy models`` output (``<model_id>\\t<Display Name>``), stripping ANSI/spinners.

    Filters out disallowed ``gemini-helium-{low,medium,xhigh}`` variants and attaches
    accurate ``thinking`` option metadata (restricting ``gemini-helium`` to ``["high"]``).
    """
    text = _ANSI_ESCAPE_RE.sub("", stdout)
    items: list[ModelCatalogItem] = []
    seen: set[str] = set()
    for raw_line in text.split("\n"):
        # Handle carriage-return spinner overwrites (e.g. "Fetching...\r<id>\t<label>")
        line = raw_line.rsplit("\r", 1)[-1].strip()
        if not line:
            continue
        lower = line.lower()
        if (
            lower.startswith("fetching ")
            or lower.startswith("loading ")
            or lower.startswith("model\t")
        ):
            continue
        if "\t" in line:
            cols = [col.strip() for col in line.split("\t") if col.strip()]
        else:
            cols = [col.strip() for col in re.split(r"\s{2,}", line) if col.strip()]
        if not cols:
            continue
        model_id = cols[0]
        if " " in model_id or not _AGY_MODEL_ID_RE.match(model_id):
            continue
        base_leaf, embedded_level = _split_agy_effort_suffix(model_id)
        if base_leaf == "gemini-helium" and embedded_level is not None and embedded_level != "high":
            continue
        if model_id in seen:
            continue
        seen.add(model_id)
        label = cols[1] if len(cols) >= 2 and cols[1] else model_id
        provider_prefix: str | None = None
        if "/" in model_id:
            provider_prefix = model_id.partition("/")[0] or None
        else:
            family = model_id.partition("-")[0].lower()
            if family in _AGY_KNOWN_FAMILIES:
                provider_prefix = family

        supports_thinking = False
        options: list[ModelOptionSpec] = []
        if base_leaf == "gemini-helium":
            supports_thinking = True
            options.append(
                ModelOptionSpec(
                    id="thinking",
                    label="Thinking",
                    values=["high"],
                    default="high",
                )
            )
        elif embedded_level is not None:
            supports_thinking = True
            options.append(
                ModelOptionSpec(
                    id="thinking",
                    label="Thinking",
                    values=list(_AGY_THINKING_VALUES),
                    default=embedded_level,
                )
            )
        elif "orchestrator" not in base_leaf:
            supports_thinking = True
            options.append(
                ModelOptionSpec(
                    id="thinking",
                    label="Thinking",
                    values=list(_AGY_THINKING_VALUES),
                    default=None,
                )
            )

        items.append(
            ModelCatalogItem(
                id=model_id,
                label=label,
                provider_prefix=provider_prefix,
                supports_thinking=supports_thinking,
                options=options,
            )
        )
    return items


def _resolve_cli_binary(env_var: str, default_name: str) -> str | None:
    return resolve_cli_binary(default_name, env_vars=(env_var,))


def _run_readonly_probe(
    command: list[str],
    *,
    timeout_seconds: float,
) -> tuple[str | None, str | None]:
    """Run one read-only CLI command safely; returns ``(stdout, sanitized_error)``."""
    result = run_probe_command(command, timeout_seconds=timeout_seconds)
    if result.timed_out:
        return None, "model probe timed out"
    if result.error is not None:
        return None, sanitize_probe_error(result.error) or "probe execution failed"
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        return (
            None,
            sanitize_probe_error(detail) or f"probe exited with code {result.returncode}",
        )
    return result.stdout, None


def builtin_driver_availability_probes() -> tuple[tuple[str, Callable[[], bool]], ...]:
    """Return canonical built-in driver ``(name, available_fn)`` pairs in display order."""
    from olympus.harness.antigravity import antigravity_available
    from olympus.harness.codebuddy import codebuddy_available
    from olympus.harness.codex import codex_available
    from olympus.harness.opencode import opencode_available
    from olympus.harness.pi import pi_available
    from olympus.harness.zcode import zcode_available

    probe_map: dict[str, Callable[[], bool]] = {
        "pi": pi_available,
        "opencode": opencode_available,
        "codebuddy": codebuddy_available,
        "codex": codex_available,
        "zcode": zcode_available,
        "antigravity": antigravity_available,
    }
    return tuple((name, probe_map[name]) for name in BUILTIN_DRIVER_IDS)


def _probe_single_driver(name: str, *, timeout_seconds: float) -> DriverCatalogEntry:
    label = _DRIVER_LABELS.get(name, name)
    if name == "pi":
        from olympus.harness.pi import pi_available

        binary = _resolve_cli_binary("OLYMPUS_PI_BIN", "pi")
        if not binary or not pi_available():
            return DriverCatalogEntry(
                id=name,
                label=label,
                available=False,
                models=[],
                error="not found on PATH",
                capabilities=DriverCapabilities(),
            )
        caps = probe_driver_capabilities(name, available=True)
        stdout, err = _run_readonly_probe(
            [binary, "--list-models"], timeout_seconds=timeout_seconds
        )
        if err is not None or stdout is None:
            return DriverCatalogEntry(
                id=name, label=label, available=True, models=[], error=err, capabilities=caps
            )
        return DriverCatalogEntry(
            id=name,
            label=label,
            available=True,
            models=parse_pi_models_output(stdout),
            error=None,
            capabilities=caps,
        )

    if name == "opencode":
        from olympus.harness.opencode import opencode_available

        binary = _resolve_cli_binary("OLYMPUS_OPENCODE_BIN", "opencode")
        if not binary or not opencode_available():
            return DriverCatalogEntry(
                id=name,
                label=label,
                available=False,
                models=[],
                error="not found on PATH",
                capabilities=DriverCapabilities(),
            )
        caps = probe_driver_capabilities(name, available=True)
        stdout, err = _run_readonly_probe([binary, "models"], timeout_seconds=timeout_seconds)
        if err is not None or stdout is None:
            return DriverCatalogEntry(
                id=name, label=label, available=True, models=[], error=err, capabilities=caps
            )
        return DriverCatalogEntry(
            id=name,
            label=label,
            available=True,
            models=parse_opencode_models_output(stdout),
            error=None,
            capabilities=caps,
        )

    if name == "codebuddy":
        from olympus.harness.codebuddy import codebuddy_available

        binary = _resolve_cli_binary("OLYMPUS_CODEBUDDY_BIN", "codebuddy")
        if not binary or not codebuddy_available():
            return DriverCatalogEntry(
                id=name,
                label=label,
                available=False,
                models=[],
                error="not found on PATH",
                capabilities=DriverCapabilities(),
            )
        caps = probe_driver_capabilities(name, available=True)
        stdout, err = _run_readonly_probe([binary, "--help"], timeout_seconds=timeout_seconds)
        if err is not None or stdout is None:
            return DriverCatalogEntry(
                id=name, label=label, available=True, models=[], error=err, capabilities=caps
            )
        return DriverCatalogEntry(
            id=name,
            label=label,
            available=True,
            models=parse_codebuddy_help_output(stdout),
            error=None,
            capabilities=caps,
        )

    if name == "codex":
        from olympus.harness.codex import codex_available

        avail = bool(codex_available())
        return DriverCatalogEntry(
            id=name,
            label=label,
            available=avail,
            models=[],
            error=None if avail else "not found on PATH",
            capabilities=probe_driver_capabilities(name, available=avail),
        )

    if name == "zcode":
        from olympus.harness.zcode import zcode_available

        avail = bool(zcode_available())
        return DriverCatalogEntry(
            id=name,
            label=label,
            available=avail,
            models=[],
            error=None if avail else "not found on PATH",
            capabilities=probe_driver_capabilities(name, available=avail),
        )

    if name == "antigravity":
        from olympus.harness.antigravity import (
            antigravity_acp_available,
            antigravity_available,
        )

        binary = _resolve_cli_binary("OLYMPUS_AGY_BIN", "agy")
        if not binary or not antigravity_available():
            return DriverCatalogEntry(
                id=name,
                label=label,
                available=False,
                models=[],
                error="not found on PATH",
                supports_control_plane=False,
                capabilities=DriverCapabilities(),
            )
        has_acp = bool(antigravity_acp_available())
        caps = probe_driver_capabilities(name, available=True, acp_available=has_acp)
        stdout, err = _run_readonly_probe([binary, "models"], timeout_seconds=timeout_seconds)
        if err is not None or stdout is None:
            return DriverCatalogEntry(
                id=name,
                label=label,
                available=True,
                models=[],
                error=err,
                supports_control_plane=caps.read_only_enforcement,
                capabilities=caps,
            )
        return DriverCatalogEntry(
            id=name,
            label=label,
            available=True,
            models=parse_antigravity_models_output(stdout),
            error=None,
            supports_control_plane=caps.read_only_enforcement,
            capabilities=caps,
        )

    return DriverCatalogEntry(
        id=name,
        label=label,
        available=False,
        models=[],
        error="unknown driver",
        capabilities=DriverCapabilities(),
    )


def _cache_key() -> tuple[str, ...]:
    return (
        os.getenv("PATH", ""),
        os.getenv("OLYMPUS_PI_BIN", ""),
        os.getenv("OLYMPUS_OPENCODE_BIN", ""),
        os.getenv("OLYMPUS_CODEBUDDY_BIN", ""),
        os.getenv("OLYMPUS_CODEX_BIN", ""),
        os.getenv("OLYMPUS_ZCODE_BIN", ""),
        os.getenv("OLYMPUS_AGY_BIN", ""),
    )


def reset_driver_catalog_cache() -> None:
    """Clear the in-memory driver model catalog cache (for tests and explicit refreshes)."""
    clear_cli_binary_cache()
    with _CACHE_LOCK:
        _CATALOG_CACHE.clear()


def probe_driver_catalog(
    *,
    refresh: bool = False,
    timeout_seconds: float = 8.0,
    cache_ttl_seconds: float = 60.0,
) -> list[DriverCatalogEntry]:
    """Probe built-in external coding drivers in parallel with TTL caching and timeouts."""
    if refresh:
        clear_cli_binary_cache()
    key = _cache_key()
    inflight: threading.Event | None = None
    if not refresh and cache_ttl_seconds > 0:
        while True:
            with _CACHE_LOCK:
                cached = _CATALOG_CACHE.get(key)
                if cached is not None and (time.monotonic() - cached[0]) < cache_ttl_seconds:
                    return [entry.model_copy(deep=True) for entry in cached[1]]
                existing = _INFLIGHT_PROBES.get(key)
                if existing is None:
                    inflight = threading.Event()
                    _INFLIGHT_PROBES[key] = inflight
                    break
            existing.wait(timeout=timeout_seconds + 8.0)

    driver_names = BUILTIN_DRIVER_IDS
    results_by_name: dict[str, DriverCatalogEntry] = {}
    try:
        with ThreadPoolExecutor(max_workers=len(driver_names)) as pool:
            futures = {
                name: pool.submit(_probe_single_driver, name, timeout_seconds=timeout_seconds)
                for name in driver_names
            }
            for name, future in futures.items():
                try:
                    results_by_name[name] = future.result(timeout=timeout_seconds + 6.0)
                except Exception as exc:  # noqa: BLE001 - defensive fallback
                    results_by_name[name] = DriverCatalogEntry(
                        id=name,
                        label=_DRIVER_LABELS.get(name, name),
                        available=False,
                        models=[],
                        error=sanitize_probe_error(str(exc)) or "probe failed",
                        supports_control_plane=False,
                        capabilities=DriverCapabilities(),
                    )

        ordered = [results_by_name[name] for name in driver_names]
        with _CACHE_LOCK:
            _CATALOG_CACHE[key] = (
                time.monotonic(),
                [entry.model_copy(deep=True) for entry in ordered],
            )
        return ordered
    finally:
        if inflight is not None:
            with _CACHE_LOCK:
                if _INFLIGHT_PROBES.get(key) is inflight:
                    _INFLIGHT_PROBES.pop(key, None)
            inflight.set()


__all__ = [
    "BUILTIN_DRIVER_IDS",
    "DriverCapabilities",
    "DriverCatalogEntry",
    "ModelCatalogItem",
    "ModelOptionSpec",
    "ModelSlotConfig",
    "RoleModelDefaults",
    "builtin_driver_availability_probes",
    "load_role_model_defaults",
    "model_defaults_path",
    "parse_antigravity_models_output",
    "parse_codebuddy_help_output",
    "parse_opencode_models_output",
    "parse_pi_models_output",
    "probe_driver_capabilities",
    "probe_driver_catalog",
    "reset_driver_catalog_cache",
    "sanitize_probe_error",
    "save_role_model_defaults",
]

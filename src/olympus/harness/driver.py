"""Execution contract for external coding agent harnesses (Pi, OpenCode, and future drivers)."""

from __future__ import annotations

import base64
import json
import os
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Protocol

from pydantic import Field, StringConstraints, field_validator, model_validator

from olympus.core.contracts import StrictModel
from olympus.harness.cli_env import resolve_fallback_driver_env
from olympus.providers.base import LLMProvider, MockLLMProvider

if TYPE_CHECKING:
    from olympus.core.store import RunStore

DriverEvent = Callable[[str, dict[str, Any]], None]
DriverFactory = Callable[[], "AgentDriver"]
ModelProviderFactory = Callable[[str], LLMProvider]


@dataclass(frozen=True)
class ExternalDriverContext:
    """Context passed to registered external driver factories."""

    store: RunStore | None
    run_id: str | None
    provider: LLMProvider | None
    execution_drivers: ExecutionDriversConfig
    model_provider: ModelProviderFactory | None = None


ExternalDriverFactory = Callable[[ExternalDriverContext], "AgentDriver"]
DriverAvailabilityProbe = Callable[[LLMProvider | None], bool]
NonEmptySetting = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

_REMOVED_NATIVE_ERROR = (
    "Custom native coding agent has been removed; configure an external driver "
    "('pi', 'opencode', or 'auto')."
)


class ExternalDriverUnavailableError(RuntimeError):
    """Raised when ``auto`` cannot find any available external coding agent driver."""


def _reject_native_spec(spec: str) -> str:
    cleaned = spec.strip()
    name = cleaned.partition("@")[0].strip().lower()
    if name == "native":
        raise ValueError(_REMOVED_NATIVE_ERROR)
    return cleaned


_RESERVED_DRIVER_NAMES: frozenset[str] = frozenset(
    {
        "native", "auto", "pi", "opencode", "codebuddy", "codex", "zcode",
        "antigravity", "agy", "claude_code",
    }
)
_EXTRA_DRIVERS_LOCK = threading.Lock()
_EXTRA_EXTERNAL_DRIVERS: dict[
    str, tuple[ExternalDriverFactory, DriverAvailabilityProbe | None]
] = {}


def register_external_driver(
    name: str,
    factory: ExternalDriverFactory,
    *,
    is_available: DriverAvailabilityProbe | None = None,
) -> None:
    """Register an additional external coding agent driver (e.g. future CLIs or test doubles)."""
    if (
        not name
        or "@" in name
        or any(ch.isspace() for ch in name)
        or name.lower() in _RESERVED_DRIVER_NAMES
    ):
        raise ValueError(f"Invalid external driver name {name!r}")
    cleaned = name.lower()
    with _EXTRA_DRIVERS_LOCK:
        _EXTRA_EXTERNAL_DRIVERS[cleaned] = (factory, is_available)


def unregister_external_driver(name: str) -> None:
    """Remove a previously registered external coding agent driver."""
    with _EXTRA_DRIVERS_LOCK:
        _EXTRA_EXTERNAL_DRIVERS.pop(name.strip().lower(), None)

# Pi ``--thinking`` levels per its documented thinkingLevelMap scale.
VALID_THINKING_LEVELS = frozenset(
    {"off", "minimal", "low", "medium", "high", "xhigh", "max"}
)
_VALID_THINKING_LEVELS = VALID_THINKING_LEVELS


IsolationProfile = Literal["hermetic", "native"]


class DriverCapabilities(StrictModel):
    """Deterministic capability manifest declared by an external AgentDriver."""

    persistent_session: bool = False
    native_mcp: bool = False
    thinking_level: bool = False
    os_bwrap: bool = False
    read_only_enforcement: bool = False
    acp_protocol: bool = False


DriverErrorKind = Literal[
    "none",
    "quota_exceeded",
    "rate_limit",
    "usage_limit",
    "transient_stream",
    "auth_error",
    "timeout",
    "cancelled",
    "budget_exhausted",
    "max_steps_exceeded",
    "unsupported_isolation",
    "driver_error",
]

QUOTA_FALLBACK_ERROR_KINDS: frozenset[str] = frozenset(
    {"quota_exceeded", "rate_limit", "usage_limit"}
)

_QUOTA_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bquota[_\s-]?exceeded\b", re.I),
    re.compile(r"\bresource[_\s-]?exhausted\b", re.I),
    re.compile(r"\binsufficient[_\s-]?quota\b", re.I),
    re.compile(r"\bexceeded\s+your\s+current\s+quota\b", re.I),
    re.compile(r"\bquota\s+limit\b", re.I),
    re.compile(r"\bout\s+of\s+(?:quota|credits?)\b", re.I),
    re.compile(r"\bcredit\s+balance\b", re.I),
)
_USAGE_LIMIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\busage[_\s-]?limit\b", re.I),
    re.compile(r"\b(?:daily|hourly|weekly|monthly|plan)\s+limit\b", re.I),
    re.compile(r"\bhit\s+your\s+limit\b", re.I),
)
_RATE_LIMIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\brate[_\s-]?limit(?:ed)?\b", re.I),
    re.compile(r"\btoo\s+many\s+requests\b", re.I),
    re.compile(r"\b(?:http|status|error|code)\s*[:=]?\s*429\b", re.I),
    re.compile(r"\bretry-after\b", re.I),
    re.compile(r"\bcapacity\s+(?:exhausted|limit)\b", re.I),
)
_TRANSIENT_STREAM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\btransient[_\s-]?stream\b", re.I),
    re.compile(r"\bconnection\s+reset\b", re.I),
    re.compile(r"\beconnreset\b", re.I),
    re.compile(r"\bbroken\s+pipe\b", re.I),
    re.compile(r"\bunexpected\s+eof\b", re.I),
    re.compile(r"\bstream\s+(?:closed|disconnected|interrupted)\b", re.I),
    re.compile(r"\betimedout\b", re.I),
    re.compile(r"\bservice\s+unavailable\b", re.I),
    re.compile(r"\bbad\s+gateway\b", re.I),
    re.compile(r"\bgateway\s+timeout\b", re.I),
    re.compile(r"\b(?:http|status|error)\s*[:=]?\s*(?:502|503|504)\b", re.I),
    re.compile(r"\btemporarily\s+unavailable\b", re.I),
)
_AUTH_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bunauthorized\b", re.I),
    re.compile(r"\b(?:http|status|error)\s*[:=]?\s*401\b", re.I),
    re.compile(r"\binvalid\s+api\s+key\b", re.I),
    re.compile(r"\bauthentication\s+failed\b", re.I),
    re.compile(r"\bnot\s+logged\s+in\b", re.I),
    re.compile(r"\blogin\s+required\b", re.I),
)


def classify_driver_error(stop_reason: str, *, diagnostic: str = "") -> DriverErrorKind:
    """Deterministically classify a driver stop reason / diagnostic string."""
    cleaned = (stop_reason or "").strip()
    if not cleaned or cleaned == "final_response":
        return "none"
    prefix = cleaned.partition(":")[0].strip().lower()
    if prefix == "quota_exceeded":
        return "quota_exceeded"
    if prefix == "rate_limit":
        return "rate_limit"
    if prefix == "usage_limit":
        return "usage_limit"
    if prefix == "transient_stream":
        return "transient_stream"
    if prefix == "timeout":
        return "timeout"
    if prefix == "cancelled":
        return "cancelled"
    if prefix == "budget_exhausted":
        return "budget_exhausted"
    if prefix == "max_steps_exceeded":
        return "max_steps_exceeded"
    if prefix == "unsupported_isolation":
        return "unsupported_isolation"
    combined = f"{cleaned} {diagnostic}".strip()
    if any(p.search(combined) for p in _QUOTA_ERROR_PATTERNS):
        return "quota_exceeded"
    if any(p.search(combined) for p in _USAGE_LIMIT_PATTERNS):
        return "usage_limit"
    if any(p.search(combined) for p in _RATE_LIMIT_PATTERNS):
        return "rate_limit"
    if any(p.search(combined) for p in _TRANSIENT_STREAM_PATTERNS):
        return "transient_stream"
    if any(p.search(combined) for p in _AUTH_ERROR_PATTERNS):
        return "auth_error"
    return "driver_error"


def is_quota_or_rate_limit_error(stop_reason: str, *, diagnostic: str = "") -> bool:
    """Return True only when ``stop_reason``/``diagnostic`` indicates quota or rate limiting."""
    return classify_driver_error(stop_reason, diagnostic=diagnostic) in QUOTA_FALLBACK_ERROR_KINDS


def is_transient_stream_error(stop_reason: str, *, diagnostic: str = "") -> bool:
    """Return True when ``stop_reason``/``diagnostic`` indicates a transient stream drop."""
    return classify_driver_error(stop_reason, diagnostic=diagnostic) == "transient_stream"


def get_driver_capabilities(driver: AgentDriver) -> DriverCapabilities:
    """Return an explicit :class:`DriverCapabilities` manifest for ``driver``."""
    declared = getattr(driver, "capabilities", None)
    if isinstance(declared, DriverCapabilities):
        return declared
    canonical = _canonical_driver_name(str(getattr(driver, "name", "") or ""))
    if canonical == "antigravity":
        from olympus.harness.antigravity import antigravity_capabilities

        return antigravity_capabilities(binary=getattr(driver, "binary", None))
    if canonical in {"pi", "opencode", "codebuddy", "codex", "zcode", "claude_code"}:
        from olympus.harness.holdout_isolation import probe_bwrap_tmpfs

        has_bwrap = probe_bwrap_tmpfs() is not None
        return DriverCapabilities(
            persistent_session=(canonical != "codex"),
            native_mcp=(canonical != "zcode"),
            thinking_level=(canonical in {"pi", "codebuddy"}),
            os_bwrap=has_bwrap,
            read_only_enforcement=True,
            acp_protocol=False,
        )
    return DriverCapabilities(
        persistent_session=bool(getattr(driver, "supports_persistent_session", False)),
        native_mcp=bool(getattr(driver, "supports_mcp_servers", False)),
        thinking_level=bool(getattr(driver, "supports_thinking_level", False)),
        os_bwrap=bool(getattr(driver, "supports_os_bwrap", False)),
        read_only_enforcement=bool(getattr(driver, "supports_read_only", True)),
        acp_protocol=bool(getattr(driver, "supports_acp_protocol", False)),
    )


def merge_fallback_settings(
    fallback_driver: str | None,
    fallback_model: str | None,
    env: Mapping[str, str],
) -> tuple[str | None, str | None]:
    """Merge explicit fallback overrides with ``OLYMPUS_FALLBACK_*`` env vars consistently."""
    eff_driver = (fallback_driver or "").strip() or None
    eff_model = (fallback_model or "").strip() or None
    if eff_driver is None and eff_model is None:
        return resolve_fallback_driver_env(env)
    if eff_driver is None:
        env_driver, _ = resolve_fallback_driver_env(env)
        return env_driver, eff_model
    if eff_model is None and "@" not in eff_driver:
        env_driver, env_model = resolve_fallback_driver_env(env)
        if env_driver and _canonical_driver_name(env_driver) == _canonical_driver_name(eff_driver):
            eff_model = env_model
    return eff_driver, eff_model


class McpServerSpec(StrictModel):
    """Driver-agnostic MCP server attachment passed to an external AgentDriver."""

    name: str = Field(..., min_length=1)
    transport: Literal["http", "stdio"] = "http"
    url: str | None = None
    bearer_token_env_var: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    command: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    description: str = ""
    exposure: Literal["direct", "deferred", "codemode"] = "direct"
    timeout_seconds: int = Field(default=930, ge=5)


_IMAGE_NAME_UNSAFE_RE = re.compile(r"[\x00-\x1f\x7f\"\\\r\n]+")
_DEFAULT_MAX_RPC_IMAGE_BYTES = 10 * 1024 * 1024


class DriverImage(StrictModel):
    """Validated local image attachment forwarded to an external AgentDriver."""

    path: Path
    mime_type: str = Field(..., min_length=1)
    name: str = ""


def format_prompt_with_images(prompt: str, images: Sequence[DriverImage]) -> str:
    """Append universal path-text fallback lines for attached images to a driver prompt.

    Ensures CLI drivers without native multimodal protocols (e.g. codebuddy, zcode)
    always receive the exact absolute path to each attached image.
    """
    if not images:
        return prompt
    lines: list[str] = []
    for image in images:
        abs_path = str(image.path.expanduser().resolve())
        raw_name = image.name.strip() or image.path.name or "image"
        safe_name = _IMAGE_NAME_UNSAFE_RE.sub("", raw_name).strip() or "image"
        note = f'[Attached image "{safe_name}" is saved at: {abs_path}]'
        if note not in prompt and note not in lines:
            lines.append(note)
    if not lines:
        return prompt
    block = "\n".join(lines)
    if not prompt.strip():
        return block
    return f"{prompt.rstrip()}\n\n{block}"


def encode_driver_images_for_rpc(
    images: Sequence[DriverImage],
    *,
    max_bytes: int = _DEFAULT_MAX_RPC_IMAGE_BYTES,
) -> list[dict[str, str]]:
    """Encode existing local DriverImage files into Pi RPC ``images`` payload blocks."""
    encoded: list[dict[str, str]] = []
    for image in images:
        candidate = image.path.expanduser()
        if candidate.is_symlink():
            continue
        try:
            resolved = candidate.resolve(strict=True)
            if not resolved.is_file():
                continue
            size = resolved.stat().st_size
            if size <= 0 or size > max_bytes:
                continue
            raw = resolved.read_bytes()
        except OSError:
            continue
        encoded.append(
            {
                "type": "image",
                "data": base64.b64encode(raw).decode("ascii"),
                "mimeType": image.mime_type,
            }
        )
    return encoded


class DriverTurnRequest(StrictModel):
    workspace_path: Path
    env_root: Path
    system_prompt: str
    user_prompt: str
    actor: str
    task_id: str | None = None
    lease_generation: int | None = None
    read_only: bool = False
    disable_tools: bool = False
    strict_scope: bool = True
    write_scope: list[str] = Field(default_factory=list)
    forbidden_globs: list[str] = Field(default_factory=list)
    max_steps: int | None = Field(default=None, ge=1)
    timeout_seconds: float | None = Field(default=None, gt=0)
    trace_path: Path | None = None
    model: str | None = None
    pi_provider: str | None = None
    thinking_level: str | None = None
    context_window: int | None = Field(default=None, ge=1024)
    isolation_profile: IsolationProfile = "hermetic"
    session_dir: Path | None = None
    session_id: str | None = None
    masked_host_paths: list[str] = Field(default_factory=list)
    strip_olympus_home: bool = False
    mcp_servers: list[McpServerSpec] = Field(default_factory=list)
    extra_extensions: list[Path] = Field(default_factory=list)
    extra_env: dict[str, str] = Field(default_factory=dict)
    host_exec_mode: bool = False
    skip_diff_gate: bool = False
    images: list[DriverImage] = Field(default_factory=list)


@dataclass(frozen=True)
class TurnOutcome:
    completed: bool
    stop_reason: str
    final_content: str
    steps_taken: int
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cache_read_tokens: int = 0
    total_cache_write_tokens: int = 0
    total_reasoning_tokens: int = 0
    receipt: dict[str, Any] = field(default_factory=dict)
    driver_name: str = ""
    session_id: str | None = None
    native_session_persisted: bool = False


class ActiveTurnHandle(Protocol):
    @property
    def supports_steer(self) -> bool: ...

    def steer(self, guidance: str, *, source: str) -> bool: ...

    def cancel(self, *, reason: str) -> None: ...


class AgentDriver(Protocol):
    """Publish a handle before execution and emit callbacks during the turn.

    Tool milestones use agent.tool_started / agent.tool_finished, with step,
    tool and (for completion) status, duration_ms and error_signature.
    agent.steered carries the source of guidance. text_delta carries text,
    with replace=True when a driver supplies a complete message.
    Drivers own local JSONL traces. Finished tools use event="tool_end" with
    the milestone's tool fields plus arguments and output. Text records use
    event="text_delta" with the corresponding text payload.
    """

    name: str

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: DriverEvent | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome: ...


_STAGE_ROLES: frozenset[str] = frozenset(
    {"stage", "explorer", "architect", "planner", "aligner", "designer"}
)
_REVIEWER_ROLES: frozenset[str] = frozenset(
    {
        "reviewer",
        "interrogator",
        "thermo_reviewer",
        "verifier",
        "judge",
        "arena_judge",
        "critic",
    }
)
_WORKER_ROLES: frozenset[str] = frozenset(
    {"worker", "builder", "hygiene", "arena_runner", "hillclimber"}
)


def _omit_empty_mapping(value: object) -> bool:
    return not value


class DriverTarget(StrictModel):
    """Atomic external-driver binding (driver + model + provider + reasoning options)."""

    driver: NonEmptySetting = "auto"
    model: NonEmptySetting | None = None
    pi_provider: NonEmptySetting | None = None
    thinking_level: NonEmptySetting | None = None
    context_window: int | None = Field(default=None, ge=1024)
    fallback_driver: NonEmptySetting | None = Field(default=None, exclude_if=lambda v: v is None)
    fallback_model: NonEmptySetting | None = Field(default=None, exclude_if=lambda v: v is None)

    @field_validator("driver", mode="before")
    @classmethod
    def _validate_driver(cls, value: object) -> object:
        if isinstance(value, str) and value.strip():
            cleaned = _reject_native_spec(value)
            if "@" in cleaned:
                raise ValueError(
                    f"DriverTarget.driver must be a bare driver name, got {value!r}"
                )
            return cleaned.lower()
        return value

    @field_validator("fallback_driver", mode="before")
    @classmethod
    def _validate_fallback_driver(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            cleaned = _reject_native_spec(stripped)
            if "@" in cleaned:
                raise ValueError(
                    f"DriverTarget.fallback_driver must be a bare driver name, got {value!r}"
                )
            return cleaned.lower()
        return value

    @field_validator("fallback_model", mode="before")
    @classmethod
    def _clean_fallback_model(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("thinking_level", mode="before")
    @classmethod
    def _normalize_target_thinking(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"thinking_level must be a string, got {type(value).__name__}")
        normalized = value.strip().lower()
        if not normalized:
            return None
        if normalized not in VALID_THINKING_LEVELS:
            raise ValueError(
                f"Invalid thinking_level {value!r}; expected one of "
                f"{', '.join(sorted(VALID_THINKING_LEVELS))}"
            )
        return normalized

    @model_validator(mode="after")
    def _derive_pi_provider(self) -> DriverTarget:
        if self.driver == "pi" and self.pi_provider is None and self.model:
            prefix, sep, rest = self.model.partition("/")
            if sep and prefix.strip() and rest.strip():
                self.pi_provider = prefix.strip()
        if self.fallback_model is not None and self.fallback_driver is None:
            raise ValueError("DriverTarget.fallback_model requires fallback_driver")
        return self

    def to_fallback_target(self) -> DriverTarget | None:
        """Build the optional quota-fallback target, strictly preserving ``thinking_level``."""
        if self.fallback_driver is None:
            return None
        return DriverTarget(
            driver=self.fallback_driver,
            model=self.fallback_model,
            thinking_level=self.thinking_level,
            context_window=self.context_window,
        )

    def to_driver_spec(self) -> str:
        """Render as a legacy ``driver[@model]`` spec string."""
        if self.model:
            return f"{self.driver}@{self.model}"
        return self.driver

    def effective_pi_provider(self) -> str | None:
        """Return the Pi provider name when targeting Pi."""
        if self.driver != "pi":
            return None
        if self.pi_provider:
            return self.pi_provider
        if self.model:
            prefix, sep, rest = self.model.partition("/")
            if sep and prefix.strip() and rest.strip():
                return prefix.strip()
        return None

    @classmethod
    def from_spec(
        cls,
        spec: str,
        *,
        pi_provider: str | None = None,
        thinking_level: str | None = None,
        context_window: int | None = None,
        fallback_driver: str | None = None,
        fallback_model: str | None = None,
    ) -> DriverTarget:
        cleaned = _reject_native_spec(spec)
        driver_name, sep, raw_model = cleaned.partition("@")
        model = raw_model.strip() or None
        if sep and model is None:
            raise ValueError(f"Missing model override in driver spec {spec!r}")
        normalized_driver = driver_name.strip().lower()
        eff_pi_provider: str | None = None
        if normalized_driver == "pi":
            if model and "/" in model:
                prefix, _, rest = model.partition("/")
                eff_pi_provider = (
                    prefix.strip() if prefix.strip() and rest.strip() else pi_provider
                )
            else:
                eff_pi_provider = pi_provider
        return cls(
            driver=normalized_driver,
            model=model,
            pi_provider=eff_pi_provider,
            thinking_level=thinking_level,
            context_window=context_window,
            fallback_driver=fallback_driver,
            fallback_model=fallback_model,
        )


class ExecutionDriversConfig(StrictModel):
    stage_driver: NonEmptySetting = "auto"
    worker_driver: NonEmptySetting = "auto"
    reviewer_driver: NonEmptySetting = "auto"
    role_drivers: dict[NonEmptySetting, NonEmptySetting] = Field(
        default_factory=dict,
        exclude_if=_omit_empty_mapping,
    )
    stage_target: DriverTarget | None = Field(default=None, exclude_if=lambda v: v is None)
    worker_target: DriverTarget | None = Field(default=None, exclude_if=lambda v: v is None)
    reviewer_target: DriverTarget | None = Field(default=None, exclude_if=lambda v: v is None)
    role_targets: dict[NonEmptySetting, DriverTarget] = Field(
        default_factory=dict,
        exclude_if=_omit_empty_mapping,
    )
    monitor_model: NonEmptySetting | None = None
    pi_provider: NonEmptySetting | None = None
    thinking_level: NonEmptySetting | None = None
    context_window: int | None = Field(default=None, ge=1024)
    fallback_driver: NonEmptySetting | None = Field(default=None, exclude_if=lambda v: v is None)
    fallback_model: NonEmptySetting | None = Field(default=None, exclude_if=lambda v: v is None)

    @field_validator("stage_driver", "worker_driver", "reviewer_driver", mode="before")
    @classmethod
    def _reject_removed_native(cls, value: object) -> object:
        if isinstance(value, str) and value.strip():
            return _reject_native_spec(value)
        return value

    @field_validator("fallback_driver", mode="before")
    @classmethod
    def _normalize_fallback_driver(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            cleaned = _reject_native_spec(stripped)
            return cleaned
        return value

    @field_validator("fallback_model", mode="before")
    @classmethod
    def _normalize_fallback_model(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("role_drivers", mode="before")
    @classmethod
    def _normalize_role_drivers(cls, value: object) -> object:
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise ValueError(
                f"role_drivers must be a mapping, got {type(value).__name__}"
            )
        normalized: dict[str, str] = {}
        for raw_role, raw_spec in value.items():
            if not isinstance(raw_role, str) or not raw_role.strip():
                raise ValueError(f"role_drivers keys must be non-empty strings, got {raw_role!r}")
            if not isinstance(raw_spec, str) or not raw_spec.strip():
                raise ValueError(
                    f"role_drivers[{raw_role!r}] must be a non-empty string, got {raw_spec!r}"
                )
            normalized[raw_role.strip().lower()] = _reject_native_spec(raw_spec)
        return normalized

    @field_validator("thinking_level", mode="before")
    @classmethod
    def _normalize_thinking_level(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"thinking_level must be a string, got {type(value).__name__}")
        normalized = value.strip().lower()
        if not normalized:
            return None
        if normalized not in VALID_THINKING_LEVELS:
            raise ValueError(
                f"Invalid thinking_level {value!r}; expected one of "
                f"{', '.join(sorted(VALID_THINKING_LEVELS))}"
            )
        return normalized

    @model_validator(mode="after")
    def _reconcile_slot_targets(self) -> ExecutionDriversConfig:
        """Drop stale atomic slot targets when string overrides diverge."""
        if (
            self.stage_target is not None
            and self.stage_target.to_driver_spec() != self.stage_driver
        ):
            self.stage_target = None
        if (
            self.worker_target is not None
            and self.worker_target.to_driver_spec() != self.worker_driver
        ):
            self.worker_target = None
        if (
            self.reviewer_target is not None
            and self.reviewer_target.to_driver_spec() != self.reviewer_driver
        ):
            self.reviewer_target = None
        for role_key, spec in self.role_drivers.items():
            existing = self.role_targets.get(role_key)
            if existing is not None and existing.to_driver_spec() != spec:
                self.role_targets.pop(role_key, None)
        if self.fallback_driver is not None:
            driver_part, sep, inline_model = self.fallback_driver.partition("@")
            cleaned_driver = driver_part.strip().lower()
            if not cleaned_driver:
                raise ValueError(f"Invalid fallback_driver {self.fallback_driver!r}")
            inline_cleaned = inline_model.strip()
            if sep and not inline_cleaned:
                raise ValueError(
                    f"Missing model override in fallback_driver {self.fallback_driver!r}"
                )
            self.fallback_driver = cleaned_driver
            if self.fallback_model is None and inline_cleaned:
                self.fallback_model = inline_cleaned
        elif self.fallback_model is not None:
            raise ValueError("ExecutionDriversConfig.fallback_model requires fallback_driver")
        return self

    def resolve_fallback_target_for_role(self, role: str | None) -> DriverTarget | None:
        """Resolve optional quota-fallback target for ``role``, preserving ``thinking_level``."""
        primary = self.resolve_target_for_role(role)
        candidate = primary.to_fallback_target()
        if candidate is None and self.fallback_driver is not None:
            candidate = DriverTarget(
                driver=self.fallback_driver,
                model=self.fallback_model,
                thinking_level=primary.thinking_level,
                context_window=primary.context_window,
            )
        if candidate is None:
            return None
        if _canonical_driver_name(candidate.driver) == _canonical_driver_name(primary.driver) and (
            candidate.model == primary.model
        ):
            return None
        return candidate

    def resolve_driver_for_role(self, role: str | None) -> str:
        """Return the driver spec for ``role``, falling back cleanly to coarse slots."""
        if role is not None:
            normalized = role.strip().lower()
            if normalized:
                explicit_target = self.role_targets.get(normalized)
                if explicit_target is not None:
                    return explicit_target.to_driver_spec()
                explicit = self.role_drivers.get(normalized)
                if explicit is not None:
                    return explicit
                if normalized in _REVIEWER_ROLES:
                    return (
                        self.reviewer_target.to_driver_spec()
                        if self.reviewer_target is not None
                        else self.reviewer_driver
                    )
                if normalized in _STAGE_ROLES:
                    return (
                        self.stage_target.to_driver_spec()
                        if self.stage_target is not None
                        else self.stage_driver
                    )
                if normalized in _WORKER_ROLES:
                    return (
                        self.worker_target.to_driver_spec()
                        if self.worker_target is not None
                        else self.worker_driver
                    )
        return (
            self.worker_target.to_driver_spec()
            if self.worker_target is not None
            else self.worker_driver
        )

    def resolve_target_for_role(self, role: str | None) -> DriverTarget:
        """Return the atomic :class:`DriverTarget` for ``role`` without cross-slot leakage."""
        has_slot_targets = bool(self._slot_targets())
        if role is not None:
            normalized = role.strip().lower()
            if normalized:
                if normalized in self.role_targets:
                    return self.role_targets[normalized]
                if normalized in self.role_drivers:
                    fallback_slot = (
                        self.reviewer_target
                        if normalized in _REVIEWER_ROLES
                        else self.stage_target
                        if normalized in _STAGE_ROLES
                        else self.worker_target
                    )
                    fallback_thinking = (
                        fallback_slot.thinking_level
                        if fallback_slot is not None
                        else (None if has_slot_targets else self.thinking_level)
                    )
                    return DriverTarget.from_spec(
                        self.role_drivers[normalized],
                        pi_provider=None if has_slot_targets else self.pi_provider,
                        thinking_level=fallback_thinking,
                        context_window=self.context_window,
                    )
                if normalized in _REVIEWER_ROLES:
                    if self.reviewer_target is not None:
                        return self.reviewer_target
                    return DriverTarget.from_spec(
                        self.reviewer_driver,
                        pi_provider=self.pi_provider,
                        thinking_level=self.thinking_level,
                        context_window=self.context_window,
                    )
                if normalized in _STAGE_ROLES:
                    if self.stage_target is not None:
                        return self.stage_target
                    return DriverTarget.from_spec(
                        self.stage_driver,
                        pi_provider=self.pi_provider,
                        thinking_level=self.thinking_level,
                        context_window=self.context_window,
                    )
                if normalized in _WORKER_ROLES:
                    if self.worker_target is not None:
                        return self.worker_target
                    return DriverTarget.from_spec(
                        self.worker_driver,
                        pi_provider=None if has_slot_targets else self.pi_provider,
                        thinking_level=None if has_slot_targets else self.thinking_level,
                        context_window=self.context_window,
                    )
        if self.worker_target is not None:
            return self.worker_target
        return DriverTarget.from_spec(
            self.worker_driver,
            pi_provider=None if has_slot_targets else self.pi_provider,
            thinking_level=None if has_slot_targets else self.thinking_level,
            context_window=self.context_window,
        )

    def _slot_targets(self) -> tuple[DriverTarget, ...]:
        targets: list[DriverTarget] = []
        for candidate in (
            self.stage_target,
            self.reviewer_target,
            self.worker_target,
            *self.role_targets.values(),
        ):
            if candidate is not None:
                targets.append(candidate)
        return tuple(targets)

    def default_thinking_for_driver(self, driver_name: str) -> str | None:
        """Return default thinking_level scoped to ``driver_name`` when slot targets exist."""
        normalized = _canonical_driver_name(driver_name)
        targets = self._slot_targets()
        if not targets:
            return self.thinking_level
        matching = [t for t in targets if _canonical_driver_name(t.driver) == normalized]
        if not matching:
            return None
        levels = {t.thinking_level for t in matching}
        if len(levels) == 1:
            return next(iter(levels))
        return None

    def default_pi_provider_for_driver(self) -> str | None:
        """Return default Pi provider scoped to Pi slot targets when unambiguous."""
        targets = [t for t in self._slot_targets() if t.driver == "pi"]
        if not targets:
            return self.pi_provider
        providers = {p for t in targets if (p := t.effective_pi_provider()) is not None}
        if len(providers) == 1:
            return next(iter(providers))
        return self.pi_provider

    def model_thinking_map_for_driver(self, driver_name: str) -> dict[str, str | None]:
        """Map exact model IDs to per-slot ``thinking_level`` for ``driver_name``."""
        normalized = _canonical_driver_name(driver_name)
        result: dict[str, str | None] = {}
        for target in self._slot_targets():
            if _canonical_driver_name(target.driver) == normalized and target.model:
                result[target.model] = target.thinking_level
        return result

    def model_pi_provider_map(self) -> dict[str, str]:
        """Map exact Pi model IDs to per-slot ``pi_provider``."""
        result: dict[str, str] = {}
        for target in self._slot_targets():
            if target.driver == "pi" and target.model:
                eff = target.effective_pi_provider()
                if eff:
                    result[target.model] = eff
        return result

    @classmethod
    def resolve(
        cls,
        *,
        stage_driver: str | None = None,
        worker_driver: str | None = None,
        reviewer_driver: str | None = None,
        role_drivers: Mapping[str, str] | None = None,
        stage_target: DriverTarget | None = None,
        worker_target: DriverTarget | None = None,
        reviewer_target: DriverTarget | None = None,
        role_targets: Mapping[str, DriverTarget] | None = None,
        monitor_model: str | None = None,
        pi_provider: str | None = None,
        thinking_level: str | None = None,
        context_window: int | None = None,
        fallback_driver: str | None = None,
        fallback_model: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> ExecutionDriversConfig:
        environ = os.environ if env is None else env
        explicit = {
            "stage_driver": stage_driver
            or (stage_target.to_driver_spec() if stage_target is not None else None),
            "worker_driver": worker_driver
            or (worker_target.to_driver_spec() if worker_target is not None else None),
            "reviewer_driver": reviewer_driver
            or (reviewer_target.to_driver_spec() if reviewer_target is not None else None),
            "monitor_model": monitor_model,
            "pi_provider": pi_provider,
            "thinking_level": thinking_level,
        }
        values: dict[str, Any] = {}
        for field_name, value in explicit.items():
            if value is not None:
                values[field_name] = value
            elif setting := environ.get(f"OLYMPUS_{field_name.upper()}", "").strip():
                values[field_name] = setting
        eff_fb_driver, eff_fb_model = merge_fallback_settings(
            fallback_driver, fallback_model, environ
        )
        if eff_fb_driver is not None:
            values["fallback_driver"] = eff_fb_driver
        if eff_fb_model is not None:
            values["fallback_model"] = eff_fb_model
        if stage_target is not None:
            values["stage_target"] = stage_target
        if worker_target is not None:
            values["worker_target"] = worker_target
        if reviewer_target is not None:
            values["reviewer_target"] = reviewer_target
        if role_targets:
            values["role_targets"] = {
                key.strip().lower(): target for key, target in role_targets.items()
            }
        merged_roles: dict[str, str] = {}
        raw_roles_env = environ.get("OLYMPUS_ROLE_DRIVERS", "").strip()
        if raw_roles_env:
            try:
                parsed_roles = json.loads(raw_roles_env)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Invalid OLYMPUS_ROLE_DRIVERS JSON: {exc.msg}"
                ) from exc
            if not isinstance(parsed_roles, Mapping):
                raise ValueError("Invalid OLYMPUS_ROLE_DRIVERS: expected a JSON object")
            for raw_role, raw_spec in parsed_roles.items():
                key = raw_role.strip().lower() if isinstance(raw_role, str) else raw_role
                merged_roles[key] = raw_spec
        if role_drivers is not None:
            for raw_role, raw_spec in role_drivers.items():
                key = raw_role.strip().lower() if isinstance(raw_role, str) else raw_role
                merged_roles[key] = raw_spec
        if merged_roles:
            values["role_drivers"] = merged_roles
        raw_window = environ.get("OLYMPUS_CONTEXT_WINDOW", "").strip()
        if context_window is not None:
            values["context_window"] = context_window
        elif raw_window:
            try:
                values["context_window"] = int(raw_window)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid OLYMPUS_CONTEXT_WINDOW {raw_window!r}: not an integer"
                ) from exc
        return cls.model_validate(values)


def _is_external_driver_eligible(provider: LLMProvider | None) -> bool:
    """Allow ``auto`` to choose Pi only for real remote providers (never test doubles)."""
    if provider is None or isinstance(provider, MockLLMProvider):
        return False
    if str(getattr(provider, "provider_name", "") or "").strip().lower() == "mock":
        return False
    if getattr(provider, "supports_external_driver", False) is True:
        return True
    from olympus.providers.auth import PooledProvider

    return isinstance(provider, PooledProvider)


def resolve_driver_spec(
    spec: str,
    *,
    provider: LLMProvider | None,
    require_read_only: bool = False,
) -> str:
    """Resolve ``auto``/``auto@<model>`` strictly to an available external agent driver.

    Never falls back to any custom built-in coding agent. Resolution order for ``auto``:
    1. Registered extra external drivers whose availability probe passes.
    2. ``pi`` (when ``pi_available()`` on an external-driver-eligible provider).
    3. ``opencode`` (when ``opencode_available()`` on an external-driver-eligible provider).
    4. ``codebuddy`` (when ``codebuddy_available()`` on an external-driver-eligible provider).
    5. ``codex`` (when ``codex_available()`` on an external-driver-eligible provider;
       uses explicit ``auto@<model>`` only, never inherits an upstream API model name).
    6. ``claude_code`` (when ``claude_code_available()`` on an external-driver-eligible provider;
       uses explicit ``auto@<model>`` only, never inherits an upstream API model name).
    7. ``zcode`` (when ``zcode_available()`` on an external-driver-eligible provider).
    8. ``antigravity`` (when ``antigravity_available()`` and either ``not require_read_only``
       or ``antigravity_acp_available()``; uses explicit ``auto@<model>`` only).
    Raises :class:`ExternalDriverUnavailableError` if none is available.
    """
    cleaned = _reject_native_spec(spec)
    name, _, raw_model = cleaned.partition("@")
    if name != "auto":
        return cleaned
    explicit_model = raw_model.strip()
    provider_target = getattr(provider, "target", None)
    if isinstance(provider_target, DriverTarget):
        inherited_model = str(provider_target.model or "").strip()
    else:
        inherited_model = str(getattr(provider, "model_name", "") or "").strip()
    model = explicit_model or inherited_model

    with _EXTRA_DRIVERS_LOCK:
        extra_entries = list(_EXTRA_EXTERNAL_DRIVERS.items())
    for extra_name, (_factory, probe) in extra_entries:
        if probe is None or probe(provider):
            return f"{extra_name}@{model}" if model else extra_name

    if _is_external_driver_eligible(provider):
        from olympus.harness.antigravity import (
            antigravity_acp_available,
            antigravity_available,
        )
        from olympus.harness.claude_code import claude_code_available
        from olympus.harness.codebuddy import codebuddy_available
        from olympus.harness.codex import codex_available
        from olympus.harness.opencode import opencode_available
        from olympus.harness.pi import pi_available
        from olympus.harness.zcode import zcode_available

        if pi_available():
            return f"pi@{model}" if model else "pi"
        if opencode_available():
            return f"opencode@{model}" if model else "opencode"
        if codebuddy_available():
            return f"codebuddy@{model}" if model else "codebuddy"
        if codex_available():
            return f"codex@{explicit_model}" if explicit_model else "codex"
        if claude_code_available():
            return f"claude_code@{explicit_model}" if explicit_model else "claude_code"
        if zcode_available():
            return f"zcode@{model}" if model else "zcode"
        if antigravity_available() and (not require_read_only or antigravity_acp_available()):
            return f"antigravity@{explicit_model}" if explicit_model else "antigravity"

    checked = "pi, opencode, codebuddy, codex, claude_code, zcode, antigravity"
    raise ExternalDriverUnavailableError(
        f"No external coding agent driver is available (checked: {checked}). "
        "Install Pi (https://github.com/badlogic/pi-mono), OpenCode (https://opencode.ai), "
        "CodeBuddy (https://www.codebuddy.ai/docs/cli), Codex (https://github.com/openai/codex), "
        "Claude Code (https://docs.anthropic.com/en/docs/claude-code), "
        "ZCode (https://zcode.z.ai/), "
        "or Antigravity (https://antigravity.google/docs/cli/headless/), "
        "or configure an explicit registered external driver. "
        "Custom native coding agent fallback has been removed."
    )


class DriverRegistry:
    """Resolve external agent driver specs against explicit drivers and lazy factories."""

    def __init__(
        self,
        drivers: Mapping[str, AgentDriver] | None = None,
        *,
        factories: Mapping[str, DriverFactory] | None = None,
    ) -> None:
        for key in (*(drivers or ()), *(factories or ())):
            if str(key).strip().lower() == "native":
                raise ValueError(_REMOVED_NATIVE_ERROR)
        self._drivers = dict(drivers or {})
        self._factories = dict(factories or {})
        self._built: dict[str, AgentDriver] = {}

    def explicit_driver_names(self) -> tuple[str, ...]:
        return tuple(self._drivers.keys())

    def with_factories(self, factories: Mapping[str, DriverFactory]) -> DriverRegistry:
        """Return a registry that keeps explicit drivers and adds lazy default drivers."""
        merged = dict(self._factories)
        merged.update(factories)
        return DriverRegistry(self._drivers, factories=merged)

    @staticmethod
    def _split_spec(spec: str) -> tuple[str, str | None]:
        cleaned = _reject_native_spec(spec)
        name, separator, raw_model = cleaned.partition("@")
        model = raw_model.strip() or None
        if separator and model is None:
            raise ValueError(f"Missing model override in driver spec {spec!r}")
        return name, model

    def _build(self, name: str) -> AgentDriver:
        if name in self._drivers:
            return self._drivers[name]
        if name in self._factories:
            built = self._built.get(name)
            if built is None:
                built = self._factories[name]()
                self._built[name] = built
            return built
        registered = sorted({*self._drivers, *self._factories})
        raise ValueError(
            f"Unknown agent driver {name!r}; registered external drivers: "
            f"{', '.join(registered)}"
        )

    def resolve(self, spec: str) -> tuple[AgentDriver, str | None]:
        """Resolve an external driver spec to ``(driver, model_override)``."""
        name, model = self._split_spec(spec)
        return self._build(name), model

    def resolve_external(self, spec: str) -> tuple[AgentDriver, str | None]:
        """Alias of :meth:`resolve` (all drivers are external)."""
        return self.resolve(spec)


def _canonical_driver_name(name: str) -> str:
    cleaned = name.strip().lower()
    return "antigravity" if cleaned == "agy" else cleaned


class QuotaFallbackDriver:
    """Opt-in quota/rate-limit fallback wrapper that strictly preserves ``thinking_level``.

    Triggered only when the primary driver fails with an explicit quota/rate-limit/usage-limit
    error (``quota_exceeded``, ``rate_limit``, ``usage_limit``). Non-quota errors return the
    primary outcome unchanged.
    """

    def __init__(
        self,
        primary: AgentDriver,
        *,
        fallback_factory: DriverFactory | None = None,
        fallback_driver_name: str | None = None,
        fallback_model: str | None = None,
        fallback_routes: Mapping[str, tuple[DriverFactory, str, str | None]] | None = None,
        store: RunStore | None = None,
        run_id: str | None = None,
        default_thinking_level: str | None = None,
        model_thinking_levels: Mapping[str, str | None] | None = None,
    ) -> None:
        self._primary = primary
        self._fallback_factory = fallback_factory
        self._fallback_driver_name = (
            _canonical_driver_name(fallback_driver_name) if fallback_driver_name else None
        )
        self._fallback_model = (fallback_model or "").strip() or None
        self._fallback_routes: dict[str, tuple[DriverFactory, str, str | None]] = {
            k.strip(): (factory, _canonical_driver_name(drv), (mdl or "").strip() or None)
            for k, (factory, drv, mdl) in (fallback_routes or {}).items()
            if k.strip()
        }
        self._store = store
        self._run_id = run_id
        self._default_thinking_level = default_thinking_level
        self._model_thinking_levels: dict[str, str | None] = {
            k.strip(): v for k, v in (model_thinking_levels or {}).items() if k.strip()
        }
        self.name = primary.name

    @property
    def capabilities(self) -> DriverCapabilities:
        return get_driver_capabilities(self._primary)

    @property
    def supports_read_only(self) -> bool:
        return bool(getattr(self._primary, "supports_read_only", True))

    @property
    def supports_disable_tools(self) -> bool:
        return bool(getattr(self._primary, "supports_disable_tools", True))

    @property
    def supports_mcp_servers(self) -> bool:
        return bool(getattr(self._primary, "supports_mcp_servers", False))

    @property
    def records_usage_internally(self) -> bool:
        return bool(getattr(self._primary, "records_usage_internally", False))

    def _resolve_effective_thinking(self, request: DriverTurnRequest) -> str | None:
        if request.thinking_level is not None:
            return request.thinking_level
        if request.model and request.model in self._model_thinking_levels:
            return self._model_thinking_levels[request.model]
        return self._default_thinking_level

    def _resolve_route(
        self, request: DriverTurnRequest
    ) -> tuple[DriverFactory, str, str | None] | None:
        if request.model and request.model in self._fallback_routes:
            return self._fallback_routes[request.model]
        if self._fallback_factory is not None and self._fallback_driver_name is not None:
            return (
                self._fallback_factory,
                self._fallback_driver_name,
                self._fallback_model,
            )
        return None

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: DriverEvent | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        primary_outcome = self._primary.run_turn(
            request, on_event=on_event, on_handle=on_handle
        )
        if primary_outcome.completed:
            return primary_outcome
        error_kind = classify_driver_error(primary_outcome.stop_reason)
        if error_kind not in QUOTA_FALLBACK_ERROR_KINDS:
            return primary_outcome

        route = self._resolve_route(request)
        if route is None:
            return primary_outcome
        fb_factory, fb_driver_name, fb_model = route

        primary_canonical = _canonical_driver_name(
            primary_outcome.driver_name or self._primary.name
        )
        if fb_driver_name == primary_canonical and (
            fb_model is None or fb_model == request.model
        ):
            return primary_outcome

        effective_thinking = self._resolve_effective_thinking(request)
        fallback_driver = fb_factory()
        if effective_thinking is not None and not get_driver_capabilities(
            fallback_driver
        ).thinking_level:
            reject_reason = (
                f"thinking_level_downgrade_rejected: fallback driver {fb_driver_name!r} "
                f"does not support thinking_level={effective_thinking!r}"
            )
            reject_payload: dict[str, Any] = {
                "primary_driver": primary_outcome.driver_name or self._primary.name,
                "primary_model": request.model,
                "fallback_driver": fb_driver_name,
                "fallback_model": fb_model,
                "error_kind": error_kind,
                "primary_stop_reason": primary_outcome.stop_reason[:300],
                "thinking_level": effective_thinking,
                "rejected_reason": reject_reason,
            }
            if on_event is not None:
                with suppress(Exception):
                    on_event("driver.quota_fallback", dict(reject_payload))
            if self._store is not None and self._run_id:
                with suppress(Exception):
                    self._store.append_event(
                        run_id=self._run_id,
                        stage="orchestrate",
                        actor=request.actor,
                        event_type="driver.quota_fallback",
                        payload=reject_payload,
                    )
            merged_receipt = dict(primary_outcome.receipt)
            merged_receipt["quota_fallback"] = reject_payload
            return TurnOutcome(
                completed=False,
                stop_reason=reject_reason,
                final_content="",
                steps_taken=primary_outcome.steps_taken,
                total_input_tokens=primary_outcome.total_input_tokens,
                total_output_tokens=primary_outcome.total_output_tokens,
                total_cache_read_tokens=primary_outcome.total_cache_read_tokens,
                total_cache_write_tokens=primary_outcome.total_cache_write_tokens,
                total_reasoning_tokens=primary_outcome.total_reasoning_tokens,
                receipt=merged_receipt,
                driver_name=primary_outcome.driver_name or self._primary.name,
                session_id=primary_outcome.session_id,
                native_session_persisted=primary_outcome.native_session_persisted,
            )

        fb_pi_provider: str | None = None
        if fb_driver_name == "pi" and fb_model and "/" in fb_model:
            prefix, _, rest = fb_model.partition("/")
            if prefix.strip() and rest.strip():
                fb_pi_provider = prefix.strip()
        fb_session_dir = (
            request.session_dir / f"fallback-{fb_driver_name}"
            if request.session_dir is not None
            else None
        )
        fallback_request = request.model_copy(
            update={
                "model": fb_model,
                "pi_provider": fb_pi_provider,
                "thinking_level": effective_thinking,
                "session_id": None,
                "session_dir": fb_session_dir,
            }
        )
        event_payload: dict[str, Any] = {
            "primary_driver": primary_outcome.driver_name or self._primary.name,
            "primary_model": request.model,
            "fallback_driver": fb_driver_name,
            "fallback_model": fb_model,
            "error_kind": error_kind,
            "primary_stop_reason": primary_outcome.stop_reason[:300],
            "thinking_level": effective_thinking,
        }
        if on_event is not None:
            with suppress(Exception):
                on_event("driver.quota_fallback", dict(event_payload))
        if self._store is not None and self._run_id:
            with suppress(Exception):
                self._store.append_event(
                    run_id=self._run_id,
                    stage="orchestrate",
                    actor=request.actor,
                    event_type="driver.quota_fallback",
                    payload=event_payload,
                )

        fallback_outcome = fallback_driver.run_turn(
            fallback_request, on_event=on_event, on_handle=on_handle
        )
        merged_receipt = dict(fallback_outcome.receipt)
        merged_receipt["quota_fallback"] = event_payload
        return TurnOutcome(
            completed=fallback_outcome.completed,
            stop_reason=fallback_outcome.stop_reason,
            final_content=fallback_outcome.final_content,
            steps_taken=fallback_outcome.steps_taken,
            total_input_tokens=(
                primary_outcome.total_input_tokens + fallback_outcome.total_input_tokens
            ),
            total_output_tokens=(
                primary_outcome.total_output_tokens + fallback_outcome.total_output_tokens
            ),
            total_cache_read_tokens=(
                primary_outcome.total_cache_read_tokens + fallback_outcome.total_cache_read_tokens
            ),
            total_cache_write_tokens=(
                primary_outcome.total_cache_write_tokens
                + fallback_outcome.total_cache_write_tokens
            ),
            total_reasoning_tokens=(
                primary_outcome.total_reasoning_tokens + fallback_outcome.total_reasoning_tokens
            ),
            receipt=merged_receipt,
            driver_name=fallback_outcome.driver_name or fb_driver_name,
            session_id=fallback_outcome.session_id,
            native_session_persisted=fallback_outcome.native_session_persisted,
        )


def default_driver_factories(
    *,
    store: RunStore | None,
    run_id: str | None,
    provider: LLMProvider | None = None,
    execution_drivers: ExecutionDriversConfig | None = None,
    model_provider: ModelProviderFactory | None = None,
) -> dict[str, DriverFactory]:
    """Lazily build the external drivers shipped with Olympus (never at import time)."""
    from olympus.harness.antigravity import AntigravityDriver
    from olympus.harness.claude_code import ClaudeCodeDriver
    from olympus.harness.codebuddy import CodeBuddyDriver
    from olympus.harness.codex import CodexDriver
    from olympus.harness.opencode import OpenCodeDriver
    from olympus.harness.pi import PiDriver
    from olympus.harness.zcode import ZCodeDriver

    settings = execution_drivers or ExecutionDriversConfig()
    pi_provider = settings.default_pi_provider_for_driver()
    pi_thinking = settings.default_thinking_for_driver("pi")
    pi_model_thinking = settings.model_thinking_map_for_driver("pi")
    pi_model_providers = settings.model_pi_provider_map()
    codebuddy_thinking = settings.default_thinking_for_driver("codebuddy")
    codebuddy_model_thinking = settings.model_thinking_map_for_driver("codebuddy")
    antigravity_thinking = settings.default_thinking_for_driver("antigravity")
    antigravity_model_thinking = settings.model_thinking_map_for_driver("antigravity")
    context_window = settings.context_window
    raw_factories: dict[str, DriverFactory] = {
        "antigravity": lambda: AntigravityDriver(
            store=store,
            run_id=run_id,
            thinking_level=antigravity_thinking,
            model_thinking_levels=antigravity_model_thinking or None,
        ),
        "agy": lambda: AntigravityDriver(
            store=store,
            run_id=run_id,
            thinking_level=antigravity_thinking,
            model_thinking_levels=antigravity_model_thinking or None,
        ),
        "claude_code": lambda: ClaudeCodeDriver(store=store, run_id=run_id),
        "codex": lambda: CodexDriver(store=store, run_id=run_id),
        "pi": lambda: PiDriver(
            store=store,
            run_id=run_id,
            provider=provider,
            pi_provider=pi_provider,
            thinking_level=pi_thinking,
            model_thinking_levels=pi_model_thinking or None,
            model_pi_providers=pi_model_providers or None,
            context_window=context_window,
        ),
        "opencode": lambda: OpenCodeDriver(
            store=store,
            run_id=run_id,
            provider=provider,
            context_window=context_window,
        ),
        "codebuddy": lambda: CodeBuddyDriver(
            store=store,
            run_id=run_id,
            thinking_level=codebuddy_thinking,
            model_thinking_levels=codebuddy_model_thinking or None,
            context_window=context_window,
        ),
        "zcode": lambda: ZCodeDriver(
            store=store,
            run_id=run_id,
            context_window=context_window,
        ),
    }

    ctx = ExternalDriverContext(
        store=store,
        run_id=run_id,
        provider=provider,
        execution_drivers=settings,
        model_provider=model_provider,
    )

    def _bind_extra(factory_fn: ExternalDriverFactory) -> DriverFactory:
        return lambda: factory_fn(ctx)

    with _EXTRA_DRIVERS_LOCK:
        extra_entries = list(_EXTRA_EXTERNAL_DRIVERS.items())
    for extra_name, (extra_factory, _probe) in extra_entries:
        raw_factories[extra_name] = _bind_extra(extra_factory)

    top_fb_name = settings.fallback_driver
    top_fb_canonical = _canonical_driver_name(top_fb_name) if top_fb_name else None
    top_fb_factory = (
        raw_factories.get(top_fb_name)
        if top_fb_name
        else None
    )
    top_fb_model = settings.fallback_model

    # Collect per-slot DriverTarget fallback routes keyed by canonical primary driver.
    per_driver_model_routes: dict[str, dict[str, tuple[DriverFactory, str, str | None]]] = {}
    per_driver_default_route: dict[str, tuple[DriverFactory, str, str | None]] = {}
    for target in settings._slot_targets():
        if target.fallback_driver is None or target.fallback_driver not in raw_factories:
            continue
        p_canon = _canonical_driver_name(target.driver)
        fb_canon = _canonical_driver_name(target.fallback_driver)
        route = (raw_factories[target.fallback_driver], fb_canon, target.fallback_model)
        if target.model:
            per_driver_model_routes.setdefault(p_canon, {})[target.model] = route
        else:
            per_driver_default_route[p_canon] = route

    if top_fb_factory is None and not per_driver_model_routes and not per_driver_default_route:
        return raw_factories

    def _wrap_with_fallback(
        driver_key: str,
        primary_factory: DriverFactory,
        *,
        default_route: tuple[DriverFactory, str, str | None] | None,
        model_routes: dict[str, tuple[DriverFactory, str, str | None]],
    ) -> DriverFactory:
        default_thinking = settings.default_thinking_for_driver(driver_key)
        model_thinking = settings.model_thinking_map_for_driver(driver_key)
        fb_factory = default_route[0] if default_route else None
        fb_name = default_route[1] if default_route else None
        fb_model = default_route[2] if default_route else None
        return lambda: QuotaFallbackDriver(
            primary_factory(),
            fallback_factory=fb_factory,
            fallback_driver_name=fb_name,
            fallback_model=fb_model,
            fallback_routes=model_routes or None,
            store=store,
            run_id=run_id,
            default_thinking_level=default_thinking,
            model_thinking_levels=model_thinking or None,
        )

    wrapped: dict[str, DriverFactory] = {}
    for driver_key, factory in raw_factories.items():
        canon_key = _canonical_driver_name(driver_key)
        model_routes = dict(per_driver_model_routes.get(canon_key, {}))
        default_route = per_driver_default_route.get(canon_key)
        if (
            default_route is None
            and top_fb_factory is not None
            and top_fb_canonical is not None
            and (canon_key != top_fb_canonical or top_fb_model is not None)
        ):
            # Allow same-driver fallback when an explicit fallback_model is configured;
            # skip wrapping only when same driver AND no fallback_model is specified.
            default_route = (top_fb_factory, top_fb_canonical, top_fb_model)
        if default_route is None and not model_routes:
            wrapped[driver_key] = factory
        else:
            wrapped[driver_key] = _wrap_with_fallback(
                driver_key,
                factory,
                default_route=default_route,
                model_routes=model_routes,
            )
    return wrapped

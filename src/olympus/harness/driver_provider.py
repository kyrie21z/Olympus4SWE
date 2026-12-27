"""Driver-backed ``LLMProvider`` adapter for running control-plane turns on external drivers.

When ``model_defaults.json`` configures ``primary.kind == "driver"`` (for example
``pi`` with ``google-ai-ultra/gemini-helium`` and ``thinking_level: "high"``),
Zeus and Hermes execute their control-plane turns through the same external
``AgentDriver`` target instead of silently falling back to ``providers.json``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from olympus.harness.driver import (
    AgentDriver,
    DriverRegistry,
    DriverTarget,
    DriverTurnRequest,
    ExecutionDriversConfig,
    ExternalDriverUnavailableError,
    TurnOutcome,
    default_driver_factories,
)
from olympus.harness.parsing import extract_json_payload
from olympus.providers.types import (
    ChatMessage,
    LLMProvider,
    LLMResponse,
    ProviderError,
    ToolCall,
    ToolSpec,
    UsageStats,
    canonical_tool_specs,
)

if TYPE_CHECKING:
    from olympus.harness.catalog import RoleModelDefaults

_TOOL_PROTOCOL_HEADER = """\
## Control-Plane Tool Protocol (Mandatory)
You have NO built-in file or shell tools in this turn. Instead, you may invoke ONLY the
Olympus control-plane tools listed below by returning a single JSON object.

Response schema (strict JSON object, no surrounding prose):
- To invoke one or more tools:
  {"content": "", "tool_calls": [{"name": "<tool_name>", "arguments": { ... }}]}
- To reply directly without calling tools:
  {"content": "<your complete response>", "tool_calls": []}

Rules:
1. Every tool name in `tool_calls` MUST exactly match one of the declared tools below.
2. `arguments` MUST be a JSON object matching the tool's parameter schema.
3. Never fabricate tool results; if you need data or actions, emit `tool_calls` and wait.
"""


_THINKING_STEP_DOWN: dict[str, str] = {
    "xhigh": "high",
    "high": "medium",
    "medium": "low",
}

_MAX_THINKING_STEP_DOWNS = 2

_STEPDOWN_PERMANENT_ERROR_MARKERS: tuple[str, ...] = (
    "api key",
    "invalid_api_key",
    "unauthorized",
    "forbidden",
    "invalid tool-call payload",
    "invalid_request_error",
    "invalid argument",
)
_STEPDOWN_PERMANENT_HTTP_CODE_RE = re.compile(r"(?<!:)\b(?:401|403)\b")

_STEPDOWN_TRANSIENT_ERROR_MARKERS: tuple[str, ...] = (
    "interaction ended with status failed",
    "timed out",
    "timeout",
    "overloaded",
)
_STEPDOWN_TRANSIENT_HTTP_CODE_RE = re.compile(r"(?<!:)\b(?:502|503|504)\b")


def _step_down_thinking_level(level: str | None) -> str | None:
    """Return the next lower thinking level, or ``None`` when no further step-down applies."""
    if not level:
        return None
    return _THINKING_STEP_DOWN.get(level.strip().lower())


def _is_stepdown_eligible_error(reason: str) -> bool:
    """Return True when ``reason`` indicates a transient upstream deadline/overload failure."""
    lowered = (reason or "").strip().lower()
    if not lowered:
        return False
    if any(marker in lowered for marker in _STEPDOWN_PERMANENT_ERROR_MARKERS) or bool(
        _STEPDOWN_PERMANENT_HTTP_CODE_RE.search(lowered)
    ):
        return False
    return any(marker in lowered for marker in _STEPDOWN_TRANSIENT_ERROR_MARKERS) or bool(
        _STEPDOWN_TRANSIENT_HTTP_CODE_RE.search(lowered)
    )


def _format_tool_catalog(tools: Sequence[ToolSpec]) -> str:
    entries = [
        {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        }
        for spec in canonical_tool_specs(tools)
    ]
    return json.dumps(entries, ensure_ascii=False, indent=2)


def _render_messages(messages: Sequence[ChatMessage]) -> tuple[str, str]:
    """Split ``messages`` into ``(system_prompt, conversation_prompt)``."""
    system_parts: list[str] = []
    convo_parts: list[str] = []
    for msg in messages:
        if msg.role == "system":
            if msg.content.strip():
                system_parts.append(msg.content.strip())
            continue
        if msg.role == "user":
            convo_parts.append(f"[USER]\n{msg.content}")
            continue
        if msg.role == "assistant":
            blocks: list[str] = []
            if msg.content.strip():
                blocks.append(msg.content)
            if msg.tool_calls:
                calls_payload = [
                    {
                        "id": call.id,
                        "name": call.name,
                        "arguments": call.arguments,
                    }
                    for call in msg.tool_calls
                ]
                blocks.append(
                    "Tool calls:\n" + json.dumps(calls_payload, ensure_ascii=False)
                )
            convo_parts.append("[ASSISTANT]\n" + ("\n".join(blocks) if blocks else ""))
            continue
        if msg.role == "tool":
            label = msg.name or "tool"
            call_ref = f" id={msg.tool_call_id}" if msg.tool_call_id else ""
            convo_parts.append(f"[TOOL RESULT {label}{call_ref}]\n{msg.content}")
    system_prompt = "\n\n".join(system_parts)
    user_prompt = "\n\n".join(convo_parts) if convo_parts else "Continue."
    return system_prompt, user_prompt


def _parse_tool_envelope(
    raw_text: str,
    allowed_tools: frozenset[str],
) -> tuple[str, tuple[ToolCall, ...], str | None]:
    """Parse one tool-protocol completion into ``(content, tool_calls, error)``."""
    cleaned = raw_text.strip()
    if not cleaned:
        return "", (), None

    parsed: Any = None
    try:
        parsed = json.loads(extract_json_payload(cleaned))
    except (ValueError, json.JSONDecodeError):
        if '"tool_calls"' in cleaned or "'tool_calls'" in cleaned:
            return "", (), "Response contained malformed JSON tool_calls envelope."
        return raw_text, (), None

    if not isinstance(parsed, dict):
        if '"tool_calls"' in cleaned:
            return "", (), f"Expected a JSON object, got {type(parsed).__name__}."
        return raw_text, (), None

    has_envelope_keys = "tool_calls" in parsed or "content" in parsed
    if not has_envelope_keys:
        return raw_text, (), None

    raw_content = parsed.get("content")
    content = "" if raw_content is None else str(raw_content)

    raw_calls = parsed.get("tool_calls")
    if raw_calls is None:
        return content, (), None
    if not isinstance(raw_calls, list):
        return "", (), "Field 'tool_calls' must be a JSON array."

    tool_calls: list[ToolCall] = []
    for idx, item in enumerate(raw_calls, start=1):
        if not isinstance(item, dict):
            return "", (), f"tool_calls[{idx - 1}] must be an object."
        name = str(item.get("name") or "").strip()
        if not name:
            return "", (), f"tool_calls[{idx - 1}] is missing a non-empty 'name'."
        if name not in allowed_tools:
            return (
                "",
                (),
                f"Unknown tool {name!r}; allowed tools: {', '.join(sorted(allowed_tools))}.",
            )
        raw_args = item.get("arguments", {})
        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError as exc:
                return "", (), f"tool_calls[{idx - 1}].arguments is invalid JSON: {exc.msg}."
        if raw_args is None:
            raw_args = {}
        if not isinstance(raw_args, dict):
            return "", (), f"tool_calls[{idx - 1}].arguments must be a JSON object."
        call_id = str(item.get("id") or f"drvcall_{idx}")
        tool_calls.append(ToolCall(id=call_id, name=name, arguments=dict(raw_args)))

    return content, tuple(tool_calls), None


def _ensure_driver_available(driver_name: str) -> None:
    """Fail closed before spawning when a configured built-in external driver is missing."""
    normalized = driver_name.strip().lower()
    if normalized == "pi":
        from olympus.harness.pi import pi_available

        if not pi_available():
            raise ExternalDriverUnavailableError(
                "Configured primary driver 'pi' is not available on PATH."
            )
    elif normalized == "opencode":
        from olympus.harness.opencode import opencode_available

        if not opencode_available():
            raise ExternalDriverUnavailableError(
                "Configured primary driver 'opencode' is not available on PATH."
            )
    elif normalized == "codebuddy":
        from olympus.harness.codebuddy import codebuddy_available

        if not codebuddy_available():
            raise ExternalDriverUnavailableError(
                "Configured primary driver 'codebuddy' is not available on PATH."
            )
    elif normalized == "codex":
        from olympus.harness.codex import codex_available

        if not codex_available():
            raise ExternalDriverUnavailableError(
                "Configured primary driver 'codex' is not available on PATH."
            )
    elif normalized == "zcode":
        from olympus.harness.zcode import zcode_available

        if not zcode_available():
            raise ExternalDriverUnavailableError(
                "Configured primary driver 'zcode' is not available on PATH."
            )
    elif normalized in {"antigravity", "agy"}:
        from olympus.harness.antigravity import antigravity_available

        if not antigravity_available():
            raise ExternalDriverUnavailableError(
                "Configured primary driver 'antigravity' is not available on PATH."
            )


class DriverLLMProvider:
    """``LLMProvider`` backed by an external ``AgentDriver`` running ``disable_tools=True``."""

    supports_external_driver: bool = True

    def __init__(
        self,
        *,
        target: DriverTarget,
        workspace_root: Path | None = None,
        driver: AgentDriver | None = None,
        actor: str = "control_plane",
    ) -> None:
        self.target = target
        self.workspace_root = (workspace_root or Path.cwd()).resolve()
        self.actor = actor
        self.provider_name = f"driver:{target.driver}"
        self.model_name = target.model or target.driver
        self.pi_provider = target.effective_pi_provider()
        self.thinking_level = target.thinking_level
        if driver is not None:
            self._driver = driver
        else:
            _ensure_driver_available(target.driver)
            exec_cfg = ExecutionDriversConfig.resolve(
                stage_target=target,
                worker_target=target,
                reviewer_target=target,
                pi_provider=target.effective_pi_provider(),
                thinking_level=target.thinking_level,
                context_window=target.context_window,
            )
            registry = DriverRegistry(
                factories=default_driver_factories(
                    store=None,
                    run_id=None,
                    provider=None,
                    execution_drivers=exec_cfg,
                )
            )
            resolved_driver, _ = registry.resolve(target.to_driver_spec())
            self._driver = resolved_driver
        if not getattr(self._driver, "supports_disable_tools", True) or not getattr(
            self._driver, "supports_read_only", True
        ):
            raise ExternalDriverUnavailableError(
                f"External driver {target.driver!r} does not support enforced read-only / "
                "no-tools control-plane execution; use it as a coding worker driver instead."
            )

    @property
    def driver(self) -> AgentDriver:
        """Return the underlying external ``AgentDriver`` backing this provider."""
        return self._driver

    def _run_turn_with_stepdown(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        thinking_level: str | None,
        remaining_step_downs: int,
    ) -> tuple[TurnOutcome, int, int, str | None, int]:
        """Run one driver turn, stepping down ``thinking_level`` on transient failures."""
        cur_thinking = thinking_level
        step_downs_left = remaining_step_downs
        in_tokens = 0
        out_tokens = 0

        while True:
            request = DriverTurnRequest(
                workspace_path=self.workspace_root,
                env_root=self.workspace_root,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                actor=self.actor,
                read_only=True,
                disable_tools=True,
                max_steps=1,
                model=self.target.model,
                pi_provider=self.target.effective_pi_provider(),
                thinking_level=cur_thinking,
                context_window=self.target.context_window,
            )
            try:
                outcome = self._driver.run_turn(request)
            except Exception as exc:  # noqa: BLE001 - wrap external driver errors uniformly
                exc_reason = f"{type(exc).__name__}: {exc}"
                next_thinking = (
                    _step_down_thinking_level(cur_thinking)
                    if step_downs_left > 0 and _is_stepdown_eligible_error(exc_reason)
                    else None
                )
                if next_thinking is not None:
                    cur_thinking = next_thinking
                    step_downs_left -= 1
                    continue
                raise ProviderError(f"{self.provider_name} turn failed: {exc}") from exc

            in_tokens += outcome.total_input_tokens
            out_tokens += outcome.total_output_tokens
            if not outcome.completed and not outcome.final_content.strip():
                next_thinking = (
                    _step_down_thinking_level(cur_thinking)
                    if step_downs_left > 0 and _is_stepdown_eligible_error(outcome.stop_reason)
                    else None
                )
                if next_thinking is not None:
                    cur_thinking = next_thinking
                    step_downs_left -= 1
                    continue
                raise ProviderError(
                    f"{self.provider_name} did not complete ({outcome.stop_reason})"
                )

            return outcome, in_tokens, out_tokens, cur_thinking, step_downs_left

    def complete(
        self,
        *,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float = 0.0,
        enable_thinking: bool | None = None,
        stream: bool = False,
        timeout: float | None = None,
    ) -> LLMResponse:
        del temperature, stream, timeout
        system_prompt, user_prompt = _render_messages(messages)
        eff_thinking = "off" if enable_thinking is False else self.target.thinking_level

        if tools:
            catalog_json = _format_tool_catalog(tools)
            system_prompt = (
                f"{system_prompt}\n\n{_TOOL_PROTOCOL_HEADER}\n"
                f"Declared tools:\n{catalog_json}"
                if system_prompt
                else f"{_TOOL_PROTOCOL_HEADER}\nDeclared tools:\n{catalog_json}"
            )

        allowed_names = frozenset(spec.name for spec in tools)
        total_in = 0
        total_out = 0
        prompt = user_prompt
        cur_thinking = eff_thinking
        remaining_step_downs = _MAX_THINKING_STEP_DOWNS

        for attempt in range(2 if tools else 1):
            (
                outcome,
                turn_in,
                turn_out,
                cur_thinking,
                remaining_step_downs,
            ) = self._run_turn_with_stepdown(
                system_prompt=system_prompt,
                user_prompt=prompt,
                thinking_level=cur_thinking,
                remaining_step_downs=remaining_step_downs,
            )
            total_in += turn_in
            total_out += turn_out

            if not tools:
                return LLMResponse(
                    content=outcome.final_content,
                    tool_calls=(),
                    usage=UsageStats(input_tokens=total_in, output_tokens=total_out),
                    raw_model=self.model_name,
                )

            content, calls, parse_error = _parse_tool_envelope(
                outcome.final_content, allowed_names
            )
            if parse_error is None:
                return LLMResponse(
                    content=content,
                    tool_calls=calls,
                    usage=UsageStats(input_tokens=total_in, output_tokens=total_out),
                    raw_model=self.model_name,
                )
            if attempt == 0:
                prompt = (
                    f"{user_prompt}\n\n"
                    f"[FORMAT ERROR] {parse_error}\n"
                    "Return ONLY a valid JSON object matching "
                    '{"content": "...", "tool_calls": [...]} with no extra text.'
                )
                continue
            raise ProviderError(
                f"{self.provider_name} returned invalid tool-call payload: {parse_error}"
            )

        raise ProviderError(f"{self.provider_name} exhausted completion attempts")


def resolve_control_plane_provider(
    role_defaults: RoleModelDefaults,
    *,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    workspace_root: Path | None = None,
    api_provider_builder: Callable[..., LLMProvider],
) -> LLMProvider:
    """Resolve the live control-plane ``LLMProvider`` for Zeus / Hermes.

    Explicit ``provider`` (other than ``auto``) or explicit ``model`` honors the
    caller override via ``api_provider_builder``. When unset/``auto`` and
    ``role_defaults.primary.kind == "driver"``, returns a :class:`DriverLLMProvider`
    bound to the atomic primary target (failing closed if unavailable instead of
    silently falling back to ``providers.json``).
    """
    req_provider = (provider or "").strip()
    req_model = (model or "").strip()

    if req_provider.lower() == "mock":
        return api_provider_builder(
            provider="mock",
            model=req_model or None,
            base_url=base_url,
        )
    if req_provider and req_provider.lower() != "auto":
        return api_provider_builder(
            provider=req_provider,
            model=req_model or None,
            base_url=base_url,
        )
    if req_model:
        return api_provider_builder(
            provider=req_provider or None,
            model=req_model,
            base_url=base_url,
        )
    if role_defaults.primary.kind == "driver":
        target = role_defaults.primary.to_driver_target()
        if target is None:
            raise ExternalDriverUnavailableError(
                "Primary model slot is set to 'driver' without a driver name."
            )
        return DriverLLMProvider(target=target, workspace_root=workspace_root)
    if role_defaults.primary.kind == "api" and role_defaults.primary.provider:
        return api_provider_builder(
            provider=role_defaults.primary.provider,
            model=role_defaults.primary.model,
            base_url=base_url,
        )
    return api_provider_builder(
        provider=req_provider or None,
        model=None,
        base_url=base_url,
    )


def build_driver_provider_if_prefixed(
    provider: str | None,
    *,
    model: str | None = None,
    workspace_root: Path | None = None,
    pi_provider: str | None = None,
    thinking_level: str | None = None,
    context_window: int | None = None,
) -> DriverLLMProvider | None:
    """Return a :class:`DriverLLMProvider` when ``provider`` uses ``driver:<name>`` syntax."""
    cleaned = (provider or "").strip()
    if not cleaned.lower().startswith("driver:"):
        return None
    driver_name = cleaned.split(":", 1)[1].strip()
    if not driver_name:
        raise ExternalDriverUnavailableError("Missing driver name in 'driver:' provider spec.")
    target = DriverTarget(
        driver=driver_name,
        model=(model or "").strip() or None,
        pi_provider=pi_provider if driver_name.lower() == "pi" else None,
        thinking_level=thinking_level,
        context_window=context_window,
    )
    return DriverLLMProvider(target=target, workspace_root=workspace_root)


__all__ = [
    "DriverLLMProvider",
    "build_driver_provider_if_prefixed",
    "resolve_control_plane_provider",
]

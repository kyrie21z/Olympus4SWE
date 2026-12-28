"""Standard MCP bridge exposing Hermes control-plane tools to native external CLIs.

Mounts ``HermesToolkit`` over an ephemeral authenticated localhost Streamable-HTTP
MCP server (:class:`LocalMcpBridge`) while preserving every Hermes guardrail:
- ``pre_tool_hook`` (read-only allowlist + absolute workspace path containment);
- ``_LoopStallGuard`` (repeated-call / repeated-error / no-progress pivot & halt);
- safety circuit-breaker ceiling (``max_tool_calls``);
- secret redaction before returning tool output to the external CLI;
- synchronous per-call ``on_tool_call`` callback so real-time SQLite/SSE events
  are emitted as each MCP tool executes rather than buffered until turn end.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Sequence
from contextlib import suppress
from typing import Any, Protocol

from olympus.core.host_exec_policy import redact_secrets
from olympus.providers.types import ToolSpec
from olympus.session.mcp_bridge import (
    LocalMcpBridge,
    _infer_tool_output_error,
    run_stdio_mcp_proxy,
    spec_to_mcp_tool,
)
from olympus.session.stall_guard import (
    DEFAULT_SAFETY_MAX_STEPS,
    StallDecision,
    StallToolEvent,
    _LoopStallGuard,
)


class HermesToolkitLike(Protocol):
    """Minimal protocol satisfied by ``HermesToolkit``."""

    tool_trace: list[dict[str, Any]]

    def tool_specs(self) -> Sequence[ToolSpec]: ...

    def as_pre_tool_hook(self) -> Callable[[str, dict[str, Any]], tuple[bool, str]]: ...

    def execute(self, name: str, arguments: dict[str, Any]) -> str: ...


HermesToolCallCallback = Callable[[str, dict[str, Any], str, bool], None]


class HermesMcpBridge(LocalMcpBridge):
    """Ephemeral authenticated localhost Streamable-HTTP MCP server for one Hermes turn."""

    def __init__(
        self,
        *,
        toolkit: HermesToolkitLike,
        max_tool_calls: int = DEFAULT_SAFETY_MAX_STEPS,
        stall_guard: _LoopStallGuard | None = None,
        on_tool_call: HermesToolCallCallback | None = None,
        on_stall_halt: Callable[[StallDecision], None] | None = None,
    ) -> None:
        super().__init__(
            server_name="olympus-hermes",
            server_version="1.0.0",
            thread_name="olympus-hermes-mcp",
        )
        self._toolkit = toolkit
        self._pre_tool_hook = toolkit.as_pre_tool_hook()
        self._max_tool_calls = max(1, int(max_tool_calls))
        self._stall_guard = stall_guard or _LoopStallGuard()
        self._on_tool_call = on_tool_call
        self._on_stall_halt = on_stall_halt
        self._exec_lock = threading.RLock()
        self._tool_calls_executed = 0
        self._stall_halt: StallDecision | None = None
        self._circuit_breaker_tripped = False
        self._mcp_tools_cache: list[dict[str, Any]] = [
            spec_to_mcp_tool(spec) for spec in toolkit.tool_specs()
        ]
        self._tool_names: frozenset[str] = frozenset(
            spec.name for spec in toolkit.tool_specs()
        )

    @property
    def tool_calls_executed(self) -> int:
        with self._exec_lock:
            return self._tool_calls_executed

    @property
    def stall_halt(self) -> StallDecision | None:
        with self._exec_lock:
            return self._stall_halt

    @property
    def circuit_breaker_tripped(self) -> bool:
        with self._exec_lock:
            return self._circuit_breaker_tripped

    def _list_mcp_tools(self) -> list[dict[str, Any]]:
        return self._mcp_tools_cache

    def _emit_callback(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        output: str,
        ok: bool,
    ) -> None:
        if self._on_tool_call is None:
            return
        with suppress(Exception):
            self._on_tool_call(tool_name, arguments, output, ok)

    def _execute_mcp_tool(self, tool_name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        halt_to_notify: StallDecision | None = None
        with self._exec_lock:
            if self._stall_halt is not None:
                halt_msg = (
                    "[STALL GUARD HALT] Tool execution is halted for this turn "
                    f"({self._stall_halt.reason or 'stalled'}). Stop calling tools and "
                    "immediately return your concise summary of verified progress and blockers."
                )
                output, is_err = halt_msg, True
            elif self._tool_calls_executed >= self._max_tool_calls:
                self._circuit_breaker_tripped = True
                breaker_msg = (
                    f"[SAFETY CIRCUIT BREAKER] Reached maximum tool call budget "
                    f"({self._max_tool_calls}). Stop calling tools and immediately "
                    "synthesize your final summary from the evidence already collected."
                )
                output, is_err = breaker_msg, True
            elif tool_name not in self._tool_names:
                unknown_msg = json.dumps(
                    {"ok": False, "error": f"Unknown Hermes MCP tool '{tool_name}'."},
                    ensure_ascii=False,
                )
                output, is_err = unknown_msg, True
            else:
                allowed, reason = self._pre_tool_hook(tool_name, arguments)
                if not allowed:
                    output = f"BLOCKED: {reason}"
                    tool_ok: bool | None = False
                    is_err = True
                else:
                    trace_len_before = len(self._toolkit.tool_trace)
                    try:
                        raw_output = self._toolkit.execute(tool_name, arguments)
                    except Exception as exc:  # noqa: BLE001 - surface error cleanly over MCP
                        raw_output = json.dumps(
                            {"ok": False, "error": f"{tool_name} failed: {exc}"},
                            ensure_ascii=False,
                        )
                        tool_ok = False
                    else:
                        if len(self._toolkit.tool_trace) > trace_len_before:
                            tool_ok = bool(self._toolkit.tool_trace[-1].get("ok"))
                        else:
                            tool_ok = not (
                                raw_output.startswith("Error:")
                                or _infer_tool_output_error(raw_output)
                            )
                    output = redact_secrets(raw_output)
                    is_err = tool_ok is False or _infer_tool_output_error(output)

                self._tool_calls_executed += 1
                decision = self._stall_guard.record_step(
                    [
                        StallToolEvent(
                            tool_name=tool_name,
                            arguments=arguments,
                            output=output,
                            ok=tool_ok,
                        )
                    ]
                )
                if decision.action == "pivot" and decision.prompt_message:
                    output = f"{output}\n\n[STALL GUARD PIVOT]\n{decision.prompt_message}"
                elif decision.action == "halt":
                    self._stall_halt = decision
                    halt_to_notify = decision
                    if decision.prompt_message:
                        output = f"{output}\n\n[STALL GUARD HALT]\n{decision.prompt_message}"

            self._emit_callback(tool_name, arguments, output, not is_err)

        if halt_to_notify is not None and self._on_stall_halt is not None:
            with suppress(Exception):
                self._on_stall_halt(halt_to_notify)

        return output, is_err


BENCHMARK_GUARD_MCP_TOOLS: frozenset[str] = frozenset(
    {"benchmark_guard_freeze", "benchmark_guard_evaluate"}
)
PLAN_UPDATE_MCP_TOOL = "update_plan"


def extract_plan_update_telemetry(
    tool_name: str,
    output: str,
) -> dict[str, Any] | None:
    """Extract lightweight ``update_plan`` telemetry from a tool JSON receipt."""
    if tool_name != PLAN_UPDATE_MCP_TOOL:
        return None
    stripped = output.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed, _ = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    keys = ("run_id", "step_count", "step_ids", "summary")
    telemetry = {k: parsed[k] for k in keys if k in parsed}
    return telemetry or None


def extract_benchmark_guard_telemetry(
    tool_name: str,
    output: str,
) -> dict[str, Any] | None:
    """Extract structured ``benchmark_guard`` metrics from a tool JSON receipt."""
    if tool_name not in BENCHMARK_GUARD_MCP_TOOLS:
        return None
    stripped = output.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed, _ = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    keys = (
        "guard_id",
        "decision",
        "round_index",
        "direction",
        "baseline",
        "baseline_metric",
        "baseline_commit",
        "best",
        "current",
        "delta_pct",
        "speedup_pct",
        "checkpoint_commit",
        "tampered_paths",
        "equivalence_passed",
        "isolation_level",
        "hypothesis",
        "reason",
    )
    telemetry = {k: parsed[k] for k in keys if k in parsed}
    return telemetry or None


def run_hermes_stdio_mcp_proxy() -> int:
    """Line-delimited JSON-RPC stdio proxy forwarding to ``OLYMPUS_HERMES_MCP_URL``."""
    return run_stdio_mcp_proxy(
        url_env="OLYMPUS_HERMES_MCP_URL",
        token_env="OLYMPUS_HERMES_MCP_TOKEN",
        fallback_url_envs=("OLYMPUS_MCP_URL",),
        fallback_token_envs=("OLYMPUS_MCP_TOKEN",),
    )


__all__ = [
    "BENCHMARK_GUARD_MCP_TOOLS",
    "PLAN_UPDATE_MCP_TOOL",
    "HermesMcpBridge",
    "HermesToolCallCallback",
    "HermesToolkitLike",
    "extract_benchmark_guard_telemetry",
    "extract_plan_update_telemetry",
    "run_hermes_stdio_mcp_proxy",
]


if __name__ == "__main__":
    raise SystemExit(run_hermes_stdio_mcp_proxy())

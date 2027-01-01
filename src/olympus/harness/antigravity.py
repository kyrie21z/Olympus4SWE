"""First-class Google Antigravity CLI / ACP external AgentDriver adapter.

Prefers the Agent Client Protocol (``agy acp --stdio``) when supported by the installed
``agy`` binary, giving full parity with Pi: persistent session resume (``session/resume``),
native HTTP/stdio MCP server attachment (``mcpServers``), strict ``thinking_level``
pass-through without silent downgrade (with ``gemini-helium`` restricted to ``high``),
error classification without burning ``max_steps``, ``os_bwrap`` holdout/read-only
isolation, and post-turn ``DiffGate`` verification.

Falls back to legacy headless ``stream-json`` mode only when an older or stub ``agy``
binary does not advertise ``acp`` support, honestly reporting degraded capabilities and
failing closed on unsupported isolation/MCP requests.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from olympus.core.contracts import new_id
from olympus.core.store import RunStore
from olympus.harness.cli_env import (
    build_cli_subprocess_env,
    resolve_cli_binary,
    run_probe_command,
)
from olympus.harness.diff_gate import run_diff_gate
from olympus.harness.driver import (
    VALID_THINKING_LEVELS,
    ActiveTurnHandle,
    DriverCapabilities,
    DriverEvent,
    DriverTurnRequest,
    McpServerSpec,
    TurnOutcome,
    classify_driver_error,
    encode_driver_images_for_rpc,
    format_prompt_with_images,
)
from olympus.harness.holdout_isolation import (
    probe_bwrap_tmpfs,
    wrap_command_with_holdout_isolation,
)
from olympus.harness.receipt import build_turn_receipt
from olympus.harness.worktree import SandboxHandle, snapshot_sandbox_state
from olympus.tools.aci import build_sandbox_env


class AntigravityNotAvailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class _AgyProbeResult:
    headless: bool
    acp: bool
    has_effort: bool
    has_include_default_customizations: bool = False


_ACP_SUBCOMMAND_RE = re.compile(r"(?m)^\s*acp\b")
_MODEL_EFFORT_SUFFIXES: tuple[str, ...] = ("xhigh", "high", "medium", "low")
_HEADLESS_EFFORT_MAP: dict[str, str] = {
    "off": "none",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}
_READ_ONLY_ALLOWED_KINDS: frozenset[str] = frozenset({"read", "search", "think"})
_READ_ONLY_DENIED_TOOLS: frozenset[str] = frozenset(
    {
        "write_file",
        "edit_file",
        "multi_edit",
        "replace_file_content",
        "multi_replace_file_content",
        "delete_file",
        "run_command",
        "bash",
        "shell",
    }
)
_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
)
_SAFE_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_CLASSIFIED_STOP_PREFIXES: frozenset[str] = frozenset(
    {"quota_exceeded", "rate_limit", "usage_limit", "transient_stream"}
)


@lru_cache(maxsize=32)
def _probe_details(path: str, mtime_ns: int, size: int) -> _AgyProbeResult:
    result = run_probe_command([path, "--help"], timeout_seconds=10.0)
    if result.timed_out or result.error is not None or result.returncode != 0:
        return _AgyProbeResult(headless=False, acp=False, has_effort=False)
    help_text = result.combined_output
    headless = all(
        flag in help_text
        for flag in (
            "--input-format",
            "--output-format",
            "--print-timeout",
            "--disable-slash-commands",
        )
    )
    has_effort = "--effort" in help_text
    acp = False
    has_include_default_customizations = False
    if _ACP_SUBCOMMAND_RE.search(help_text):
        acp_res = run_probe_command([path, "acp", "--help"], timeout_seconds=10.0)
        if (
            not acp_res.timed_out
            and acp_res.error is None
            and acp_res.returncode == 0
            and "--stdio" in acp_res.combined_output
        ):
            acp = True
            has_include_default_customizations = (
                "--include-default-customizations" in acp_res.combined_output
            )
    return _AgyProbeResult(
        headless=headless,
        acp=acp,
        has_effort=has_effort,
        has_include_default_customizations=has_include_default_customizations,
    )


def _probe(path: str, mtime_ns: int, size: int) -> bool:
    details = _probe_details(path, mtime_ns, size)
    return details.headless or details.acp


def _resolve_with_details(binary: str | None) -> tuple[str, _AgyProbeResult]:
    path = resolve_cli_binary("agy", binary=binary, env_vars=("OLYMPUS_AGY_BIN",))
    if path:
        try:
            resolved = Path(path).resolve()
            stat = resolved.stat()
            details = _probe_details(str(resolved), stat.st_mtime_ns, stat.st_size)
            if details.headless or details.acp:
                return str(resolved), details
        except OSError as exc:
            raise AntigravityNotAvailableError("agy probe failed") from exc
    raise AntigravityNotAvailableError("Install a compatible agy CLI or set OLYMPUS_AGY_BIN")


def _resolve(binary: str | None) -> str:
    path, _details = _resolve_with_details(binary)
    return path


def antigravity_available(*, binary: str | None = None) -> bool:
    try:
        _resolve(binary)
    except AntigravityNotAvailableError:
        return False
    return True


def antigravity_acp_available(*, binary: str | None = None) -> bool:
    try:
        _path, details = _resolve_with_details(binary)
    except AntigravityNotAvailableError:
        return False
    return details.acp


def antigravity_capabilities(*, binary: str | None = None) -> DriverCapabilities:
    """Return real executable capabilities for the resolved ``agy`` binary."""
    try:
        _path, details = _resolve_with_details(binary)
    except AntigravityNotAvailableError:
        return DriverCapabilities()
    bwrap_ok = probe_bwrap_tmpfs() is not None
    return DriverCapabilities(
        persistent_session=True,
        native_mcp=details.acp,
        thinking_level=details.acp or details.has_effort,
        os_bwrap=bwrap_ok,
        read_only_enforcement=details.acp,
        acp_protocol=details.acp,
    )


def _normalize_thinking_level(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if cleaned not in VALID_THINKING_LEVELS:
        raise ValueError(
            f"Invalid thinking_level {value!r}; expected one of "
            f"{', '.join(sorted(VALID_THINKING_LEVELS))}"
        )
    return cleaned


def _split_model_effort_suffix(model: str) -> tuple[str, str | None]:
    lowered = model.lower()
    for suffix in _MODEL_EFFORT_SUFFIXES:
        token = f"-{suffix}"
        if lowered.endswith(token) and len(model) > len(token):
            return model[: -len(token)], suffix
    return model, None


def _is_gemini_helium_model(model: str | None) -> bool:
    if not model:
        return False
    leaf = model.strip().rsplit("/", 1)[-1].lower()
    base, _ = _split_model_effort_suffix(leaf)
    return base == "gemini-helium"


def resolve_antigravity_model_and_thinking(
    model: str | None,
    thinking_level: str | None,
) -> tuple[str | None, str | None]:
    """Resolve ``(base_model, effective_thinking_level)`` without silent downgrade.

    Enforces the invariant that ``gemini-helium`` only allows ``high`` thinking level.
    """
    normalized_thinking = _normalize_thinking_level(thinking_level)
    cleaned_model = (model or "").strip() or None
    if cleaned_model is None:
        return None, normalized_thinking

    base_model, embedded_level = _split_model_effort_suffix(cleaned_model)
    if _is_gemini_helium_model(cleaned_model):
        if normalized_thinking is not None and normalized_thinking != "high":
            raise ValueError(
                f"Model {cleaned_model!r} only allows thinking_level='high' "
                f"(got {normalized_thinking!r}); refusing silent downgrade"
            )
        if embedded_level is not None and embedded_level != "high":
            raise ValueError(
                f"Model {cleaned_model!r} encodes disallowed thinking level "
                f"{embedded_level!r}; gemini-helium only allows 'high'"
            )
        return base_model, "high"

    effective_thinking = (
        normalized_thinking if normalized_thinking is not None else embedded_level
    )
    return base_model, effective_thinking


def _is_within_dir(target: Path, parent: Path) -> bool:
    try:
        target.relative_to(parent)
        return True
    except ValueError:
        return False


def _wrap_command_with_isolation(
    command: Sequence[str],
    *,
    masked_host_paths: Sequence[str],
    read_only: bool,
    workspace_path: Path,
) -> list[str]:
    """Wrap command with ``bwrap`` applying ``--ro-bind`` strictly BEFORE ``--tmpfs`` masks."""
    wrapped = list(command)
    ws_resolved = workspace_path.resolve()
    has_bwrap_wrapper = False

    if masked_host_paths:
        resolved_masks: list[str] = []
        for raw_mask in masked_host_paths:
            expanded = Path(raw_mask).expanduser()
            candidate = (
                expanded if expanded.is_absolute() else workspace_path / expanded
            ).resolve()
            # Under read_only=True, never create missing directories inside workspace_path.
            if read_only and _is_within_dir(candidate, ws_resolved) and not candidate.exists():
                continue
            resolved_masks.append(str(candidate))
        if resolved_masks:
            wrapped = wrap_command_with_holdout_isolation(wrapped, resolved_masks)
            has_bwrap_wrapper = "--" in wrapped and wrapped[0] != command[0]

    if read_only:
        bwrap_bin = probe_bwrap_tmpfs()
        if bwrap_bin is not None:
            ro_args: list[str] = []
            seen: set[str] = set()
            for candidate_path in (ws_resolved, workspace_path):
                candidate_str = str(candidate_path)
                if candidate_str not in seen and candidate_path.is_dir():
                    seen.add(candidate_str)
                    ro_args.extend(["--ro-bind", candidate_str, candidate_str])
            if ro_args:
                if has_bwrap_wrapper:
                    # Insert --ro-bind strictly BEFORE the first --tmpfs so tmpfs masks stay on top.
                    insert_idx = (
                        wrapped.index("--tmpfs")
                        if "--tmpfs" in wrapped
                        else wrapped.index("--")
                    )
                    wrapped = wrapped[:insert_idx] + ro_args + wrapped[insert_idx:]
                else:
                    wrapped = [
                        bwrap_bin,
                        "--bind",
                        "/",
                        "/",
                        "--dev",
                        "/dev",
                        "--proc",
                        "/proc",
                        *ro_args,
                        "--",
                        *wrapped,
                    ]
    return wrapped


def _build_acp_mcp_servers(
    mcp_servers: Sequence[McpServerSpec],
    env: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Serialize driver-agnostic :class:`McpServerSpec` objects for ACP ``mcpServers``."""
    entries: list[dict[str, Any]] = []
    for spec in mcp_servers:
        if spec.transport == "http" and spec.url:
            headers_map = dict(spec.headers)
            if spec.bearer_token_env_var and not any(
                k.lower() == "authorization" for k in headers_map
            ):
                token = env.get(spec.bearer_token_env_var, "").strip()
                if token:
                    headers_map["Authorization"] = f"Bearer {token}"
            entries.append(
                {
                    "type": "http",
                    "name": spec.name,
                    "url": spec.url,
                    "headers": [{"name": k, "value": v} for k, v in headers_map.items()],
                }
            )
        elif spec.transport == "stdio" and spec.command:
            entries.append(
                {
                    "type": "stdio",
                    "name": spec.name,
                    "command": spec.command[0],
                    "args": list(spec.command[1:]),
                    "env": [{"name": k, "value": v} for k, v in spec.env.items()],
                }
            )
    return entries


def _effective_acp_timeout(
    base_timeout: float,
    mcp_servers: Sequence[McpServerSpec],
    requested_timeout: float | None = None,
) -> float:
    """Resolve ACP wall-clock turn timeout from driver default, per-turn request, and MCP floor.

    Short test timeouts (``base_timeout < 60.0``) are never extended so fast
    timeout unit tests keep exercising the timeout path without delay.
    """
    effective = float(base_timeout)
    if requested_timeout is not None and 0 < requested_timeout < float("inf"):
        if base_timeout < 60.0:
            effective = min(effective, float(requested_timeout))
        else:
            effective = float(requested_timeout)
    if mcp_servers and effective >= 60.0:
        max_mcp_timeout = max((float(spec.timeout_seconds) for spec in mcp_servers), default=0.0)
        return max(effective, max_mcp_timeout * 6.0, 2400.0)
    return effective


class _Handle:
    supports_steer = False

    def __init__(
        self,
        process: subprocess.Popen[str],
        *,
        on_cancel_rpc: Callable[[], None] | None = None,
    ) -> None:
        self.process = process
        self._on_cancel_rpc = on_cancel_rpc
        self.lock = threading.Lock()
        self.reason = ""

    def steer(self, guidance: str, *, source: str) -> bool:
        return False

    def cancel(self, *, reason: str) -> None:
        self.stop("cancelled", only_running=True)

    def stop(self, reason: str, *, only_running: bool = False) -> None:
        with self.lock:
            if self.reason:
                return
            if self.process.poll() is not None:
                if not only_running:
                    self.reason = reason
                return
            self.reason = reason
            if self._on_cancel_rpc is not None:
                with suppress(Exception):
                    self._on_cancel_rpc()
            with suppress(OSError, subprocess.SubprocessError):
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(self.process.pid)],
                        capture_output=True,
                        timeout=5,
                    )
                else:
                    os.killpg(self.process.pid, signal.SIGKILL)
            if self.process.poll() is None:
                with suppress(OSError):
                    self.process.kill()


def _is_safe_conversation_id(value: str) -> bool:
    return bool(_SAFE_CONVERSATION_ID_RE.match(value))


def _resolve_conversation_arg(request: DriverTurnRequest) -> str | None:
    if request.session_dir is not None:
        saved_file = request.session_dir / "session_id.txt"
        if saved_file.is_file():
            with suppress(OSError):
                saved = saved_file.read_text(encoding="utf-8").strip()
                if saved and _is_safe_conversation_id(saved):
                    return saved
        caller = (request.session_id or "").strip()
        if caller and not caller.startswith("olympus-") and _is_safe_conversation_id(caller):
            return caller
        return None
    caller = (request.session_id or "").strip()
    if caller and _is_safe_conversation_id(caller):
        return caller
    return None


def _extract_tool_args(tool_obj: Mapping[str, Any]) -> Mapping[str, Any] | None:
    raw = tool_obj.get("rawInput")
    if raw is None:
        raw = tool_obj.get("args")
    if isinstance(raw, Mapping):
        return raw
    if isinstance(raw, str) and raw.strip():
        with suppress(json.JSONDecodeError, ValueError):
            parsed = json.loads(raw)
            if isinstance(parsed, Mapping):
                return parsed
    return None


def _is_declared_mcp_tool(
    tool_name: str,
    args: Mapping[str, Any] | None,
    declared_mcp_names: frozenset[str],
) -> bool:
    if not declared_mcp_names:
        return False
    lowered = tool_name.strip().lower()
    if isinstance(args, Mapping) and (
        lowered == "call_mcp_tool" or "mcp" in lowered
    ):
        server_name = str(
            args.get("ServerName") or args.get("server_name") or args.get("server") or ""
        ).strip()
        if server_name in declared_mcp_names:
            return True
    for server in declared_mcp_names:
        s_low = server.lower()
        if (
            lowered.startswith(f"mcp__{s_low}__")
            or lowered.startswith(f"mcp_{s_low}_")
            or lowered.startswith(f"mcp:{s_low}:")
            or lowered.startswith(f"{s_low}/")
            or f"mcp: {s_low}/" in lowered
            or f"mcp {s_low}:" in lowered
        ):
            return True
    return False


def _select_permission_option(
    params: Mapping[str, Any],
    *,
    read_only: bool,
    disable_tools: bool,
    declared_mcp_names: frozenset[str],
) -> dict[str, Any]:
    """Deterministically enforce ``read_only`` / ``disable_tools`` fail-closed on ACP prompts."""
    options = params.get("options")
    option_list = options if isinstance(options, list) else []
    raw_tool_call = params.get("toolCall")
    tool_call: Mapping[str, Any] = raw_tool_call if isinstance(raw_tool_call, Mapping) else {}
    tool_name = str(
        tool_call.get("name") or tool_call.get("title") or params.get("toolName") or ""
    ).strip()
    tool_kind = str(tool_call.get("kind") or "").strip().lower()
    tool_args = _extract_tool_args(tool_call)

    is_mcp = _is_declared_mcp_tool(tool_name, tool_args, declared_mcp_names)
    if disable_tools:
        allow = is_mcp
    elif read_only:
        allow = is_mcp or (
            tool_kind in _READ_ONLY_ALLOWED_KINDS
            and tool_name.lower() not in _READ_ONLY_DENIED_TOOLS
        )
    else:
        allow = True

    if allow:
        for preferred in ("allow_once", "allow_always"):
            for opt in option_list:
                if isinstance(opt, Mapping) and opt.get("kind") == preferred:
                    return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}
        if option_list and isinstance(option_list[0], Mapping) and "optionId" in option_list[0]:
            return {"outcome": {"outcome": "selected", "optionId": option_list[0]["optionId"]}}
        return {"outcome": {"outcome": "cancelled"}}

    for preferred in ("reject_once", "reject_always"):
        for opt in option_list:
            if isinstance(opt, Mapping) and opt.get("kind") == preferred:
                return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}
    return {"outcome": {"outcome": "cancelled"}}


def _extract_config_option(
    config_options: Any,
    config_id: str,
) -> dict[str, Any] | None:
    if not isinstance(config_options, list):
        return None
    for item in config_options:
        if isinstance(item, dict) and item.get("id") == config_id:
            return item
    return None


def _config_option_values(option: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(option, Mapping):
        return []
    raw_opts = option.get("options")
    if not isinstance(raw_opts, list):
        return []
    values: list[str] = []
    for entry in raw_opts:
        if isinstance(entry, Mapping) and isinstance(entry.get("value"), str):
            values.append(entry["value"])
    return values


class _CapabilityFlag:
    """Descriptor exposing a boolean capability on both class (declared) and instance (probed)."""

    def __init__(self, field_name: str, *, class_default: bool = True) -> None:
        self._field_name = field_name
        self._class_default = class_default

    def __get__(self, instance: AntigravityDriver | None, owner: type[AntigravityDriver]) -> bool:
        if instance is None:
            return self._class_default
        return bool(getattr(instance.capabilities, self._field_name))


class AntigravityDriver:
    name = "antigravity"
    records_usage_internally = True
    supports_read_only = _CapabilityFlag("read_only_enforcement")
    supports_disable_tools = _CapabilityFlag("read_only_enforcement")
    supports_mcp_servers = _CapabilityFlag("native_mcp")
    supports_persistent_session = _CapabilityFlag("persistent_session")
    supports_thinking_level = _CapabilityFlag("thinking_level")
    supports_os_bwrap = _CapabilityFlag("os_bwrap")
    supports_acp_protocol = _CapabilityFlag("acp_protocol")

    def __init__(
        self,
        *,
        binary: str | None = None,
        store: RunStore | None = None,
        run_id: str | None = None,
        print_timeout: float = 600,
        thinking_level: str | None = None,
        model_thinking_levels: Mapping[str, str | None] | None = None,
        prefer_acp: bool = True,
    ) -> None:
        if not 0 < print_timeout < float("inf"):
            raise ValueError("print_timeout must be positive and finite")
        self.binary = binary
        self.store = store
        self.run_id = run_id
        self.timeout = print_timeout
        self.thinking_level = _normalize_thinking_level(thinking_level)
        self.model_thinking_levels: dict[str, str | None] = {
            k.strip(): _normalize_thinking_level(v)
            for k, v in (model_thinking_levels or {}).items()
            if k.strip()
        }
        self.prefer_acp = prefer_acp

    @property
    def capabilities(self) -> DriverCapabilities:
        return antigravity_capabilities(binary=self.binary)

    def _effective_requested_thinking(self, request: DriverTurnRequest) -> str | None:
        if request.thinking_level is not None:
            return request.thinking_level
        if request.model and request.model in self.model_thinking_levels:
            return self.model_thinking_levels[request.model]
        return self.thinking_level

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: DriverEvent | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        turn = _Turn(self, request, on_event)
        if self.store and self.run_id:
            run = self.store.get_run(self.run_id)
            if not run["budget_ledger"].can_reserve(run["budget_policy"]):
                return turn.finish("budget_exhausted: antigravity")

        try:
            base_model, effective_thinking = resolve_antigravity_model_and_thinking(
                request.model,
                self._effective_requested_thinking(request),
            )
        except ValueError as exc:
            return turn.finish(f"thinking_level_rejected: {turn.clean(exc)[:300]}")

        binary_path, details = _resolve_with_details(self.binary)
        use_acp = bool(self.prefer_acp and details.acp)
        if use_acp:
            return self._run_acp_turn(
                turn,
                request,
                binary_path=binary_path,
                details=details,
                base_model=base_model,
                effective_thinking=effective_thinking,
                on_handle=on_handle,
            )
        return self._run_headless_turn(
            turn,
            request,
            binary_path=binary_path,
            details=details,
            effective_thinking=effective_thinking,
            on_handle=on_handle,
        )

    def _run_acp_turn(
        self,
        turn: _Turn,
        request: DriverTurnRequest,
        *,
        binary_path: str,
        details: _AgyProbeResult | None = None,
        base_model: str | None,
        effective_thinking: str | None,
        on_handle: Callable[[ActiveTurnHandle], None] | None,
    ) -> TurnOutcome:
        # Read-only MCP orchestrators (e.g. Hermes) delegate workspace writes to
        # host-side Olympus MCP tools (such as integrate_worker) while their own
        # ACP subprocess remains isolated by os_bwrap --ro-bind, omitting
        # --dangerously-skip-permissions, mode="default", and fail-closed
        # permission gating. Skip host-workspace DiffGate so worker-integrated
        # edits are not falsely rejected against write_scope=[].
        skip_diff_gate = bool(
            request.host_exec_mode
            or request.skip_diff_gate
            or (request.read_only and request.mcp_servers)
        )
        sandbox = SandboxHandle(request.env_root, request.workspace_path, None, False)
        baseline = None if skip_diff_gate else snapshot_sandbox_state(sandbox)
        command = [binary_path, "acp", "--stdio"]
        if details is not None and details.has_include_default_customizations:
            command.append("--include-default-customizations=false")
        if not request.read_only and not request.disable_tools:
            command.append("--dangerously-skip-permissions")
        command = _wrap_command_with_isolation(
            command,
            masked_host_paths=request.masked_host_paths,
            read_only=request.read_only,
            workspace_path=request.workspace_path,
        )
        acp_mcp_servers = _build_acp_mcp_servers(request.mcp_servers, turn.env)
        declared_mcp_names = frozenset(spec.name for spec in request.mcp_servers)
        conversation_id = _resolve_conversation_arg(request)

        with subprocess.Popen(
            command,
            cwd=request.workspace_path,
            env=turn.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            start_new_session=os.name != "nt",
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        ) as proc:
            assert proc.stdin and proc.stdout and proc.stderr
            proc_stdin = proc.stdin
            proc_stdout = proc.stdout
            stdin_lock = threading.Lock()
            active_session_id: list[str] = []

            def send_rpc(payload: dict[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False) + "\n"
                with stdin_lock:
                    if not proc_stdin.closed:
                        proc_stdin.write(raw)
                        proc_stdin.flush()

            def cancel_acp_session() -> None:
                if active_session_id:
                    with suppress(OSError, ValueError):
                        send_rpc(
                            {
                                "jsonrpc": "2.0",
                                "method": "session/cancel",
                                "params": {"sessionId": active_session_id[0]},
                            }
                        )

            handle = _Handle(proc, on_cancel_rpc=cancel_acp_session)
            reader = threading.Thread(target=turn.drain_stderr, args=(proc.stderr,), daemon=True)
            reader.start()
            effective_timeout = _effective_acp_timeout(
                self.timeout,
                request.mcp_servers,
                requested_timeout=request.timeout_seconds,
            )
            timer = threading.Timer(
                effective_timeout,
                handle.stop,
                args=("timeout",),
                kwargs={"only_running": True},
            )
            timer.start()

            next_id = 1

            def call_rpc(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
                nonlocal next_id
                req_id = next_id
                next_id += 1
                try:
                    send_rpc({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
                except OSError as exc:
                    turn.set_classified_error(f"ACP write failed ({method}): {exc}")
                    return None
                for line in proc_stdout:
                    if handle.reason:
                        return None
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        msg = json.loads(stripped)
                        if not isinstance(msg, dict):
                            raise ValueError("non-object ACP frame")
                    except (ValueError, TypeError, OverflowError):
                        handle.stop("antigravity_error: invalid ACP stream")
                        return None
                    if "method" in msg and "id" in msg:
                        self._handle_acp_server_request(
                            msg,
                            send_rpc=send_rpc,
                            request=request,
                            declared_mcp_names=declared_mcp_names,
                        )
                        continue
                    if "method" in msg:
                        turn.consume_acp_notification(msg, handle)
                        continue
                    if msg.get("id") == req_id:
                        return msg
                return None

            try:
                if on_handle:
                    on_handle(handle)

                init_resp = call_rpc(
                    "initialize",
                    {"protocolVersion": 1, "clientCapabilities": {}},
                )
                if not init_resp or "error" in init_resp:
                    if not handle.reason and not turn.error:
                        err_obj = (init_resp or {}).get("error", {})
                        turn.set_classified_error(
                            str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj)
                            or "ACP initialize failed"
                        )
                else:
                    session_result: dict[str, Any] | None = None
                    if conversation_id:
                        resume_resp = call_rpc(
                            "session/resume",
                            {
                                "sessionId": conversation_id,
                                "cwd": str(request.workspace_path),
                                "mcpServers": acp_mcp_servers,
                            },
                        )
                        if resume_resp and isinstance(resume_resp.get("result"), dict):
                            session_result = resume_resp["result"]
                            turn.emit("acp.session_resumed", {"session_id": conversation_id})
                        elif not handle.reason:
                            turn.emit(
                                "acp.session_resume_fallback",
                                {
                                    "session_id": conversation_id,
                                    "error": turn.clean((resume_resp or {}).get("error", ""))[:300],
                                },
                            )

                    if session_result is None and not handle.reason and not turn.error:
                        new_params: dict[str, Any] = {
                            "cwd": str(request.workspace_path),
                            "mcpServers": acp_mcp_servers,
                        }
                        sys_parts: list[str] = []
                        if request.system_prompt.strip():
                            sys_parts.append(request.system_prompt.strip())
                        if request.disable_tools and not request.mcp_servers:
                            sys_parts.append(
                                "Tools are disabled for this turn; respond directly in plain text "
                                "without invoking workspace or shell tools."
                            )
                        if sys_parts:
                            new_params["_meta"] = {
                                "systemPrompt": {"append": "\n\n".join(sys_parts)}
                            }
                        new_resp = call_rpc("session/new", new_params)
                        if new_resp and isinstance(new_resp.get("result"), dict):
                            session_result = new_resp["result"]
                        elif not handle.reason and not turn.error:
                            err_obj = (new_resp or {}).get("error", {})
                            turn.set_classified_error(
                                str(
                                    err_obj.get("message")
                                    if isinstance(err_obj, dict)
                                    else err_obj
                                )
                                or "ACP session/new failed"
                            )

                    if session_result is not None and not handle.reason and not turn.error:
                        sid = str(session_result.get("sessionId") or conversation_id or "").strip()
                        if sid and _is_safe_conversation_id(sid):
                            active_session_id.append(sid)
                            turn._record_conversation_id(sid)
                        config_options = session_result.get("configOptions")

                        # 1. Configure model when requested.
                        if base_model or request.model:
                            model_opt = _extract_config_option(config_options, "model")
                            allowed_models = _config_option_values(model_opt)
                            chosen_model = base_model or request.model
                            if request.model and request.model in allowed_models:
                                chosen_model = request.model
                            elif base_model and base_model in allowed_models:
                                chosen_model = base_model
                            if chosen_model:
                                model_resp = call_rpc(
                                    "session/set_config_option",
                                    {
                                        "sessionId": sid,
                                        "configId": "model",
                                        "value": chosen_model,
                                    },
                                )
                                if not model_resp or "error" in model_resp:
                                    err_obj = (model_resp or {}).get("error", {})
                                    turn.set_classified_error(
                                        str(
                                            err_obj.get("message")
                                            if isinstance(err_obj, dict)
                                            else err_obj
                                        )
                                        or f"model_rejected: {chosen_model}"
                                    )
                                elif isinstance(model_resp.get("result"), dict):
                                    config_options = model_resp["result"].get(
                                        "configOptions", config_options
                                    )

                        # 2. Strictly enforce thinking_level (zero silent downgrade).
                        if effective_thinking and not handle.reason and not turn.error:
                            tl_opt = _extract_config_option(config_options, "thought_level")
                            allowed_levels = _config_option_values(tl_opt)
                            if allowed_levels and effective_thinking not in allowed_levels:
                                turn.error = (
                                    f"thinking_level_rejected: {effective_thinking!r} not in "
                                    f"supported ACP levels {allowed_levels}"
                                )
                            else:
                                tl_resp = call_rpc(
                                    "session/set_config_option",
                                    {
                                        "sessionId": sid,
                                        "configId": "thought_level",
                                        "value": effective_thinking,
                                    },
                                )
                                if not tl_resp or "error" in tl_resp:
                                    err_obj = (tl_resp or {}).get("error", {})
                                    msg_text = (
                                        str(err_obj.get("message"))
                                        if isinstance(err_obj, dict)
                                        else str(err_obj)
                                    )
                                    turn.error = (
                                        f"thinking_level_rejected: {turn.clean(msg_text)[:300]}"
                                    )
                                elif not isinstance(tl_resp.get("result"), dict):
                                    turn.error = (
                                        "thinking_level_downgrade_rejected: "
                                        "malformed ACP response when setting thought_level"
                                    )
                                else:
                                    updated_opts = tl_resp["result"].get("configOptions")
                                    updated_tl = _extract_config_option(
                                        updated_opts, "thought_level"
                                    )
                                    if updated_tl is None and (
                                        tl_opt is not None or updated_opts is not None
                                    ):
                                        turn.error = (
                                            "thinking_level_downgrade_rejected: "
                                            "server omitted thought_level in configOptions"
                                        )
                                    else:
                                        actual_val = (
                                            str(updated_tl.get("currentValue") or "")
                                            .strip()
                                            .lower()
                                            if updated_tl is not None
                                            else effective_thinking
                                        )
                                        if actual_val != effective_thinking:
                                            turn.error = (
                                                "thinking_level_downgrade_rejected: "
                                                f"requested {effective_thinking!r}, "
                                                f"server returned {actual_val!r}"
                                            )

                        # 3. Enforce permission-gated default mode for read_only / disable_tools
                        # turns. Never use ACP "plan" mode here: `agy acp` injects interactive
                        # `/plan` workflow directives that stall waiting for human approval
                        # instead of completing read-only or MCP-orchestrated turns. Isolation
                        # is enforced by omitting `--dangerously-skip-permissions`, fail-closed
                        # `_select_permission_option()`, `os_bwrap --ro-bind`, and `DiffGate`.
                        if (
                            (request.read_only or request.disable_tools)
                            and not handle.reason
                            and not turn.error
                        ):
                            mode_resp = call_rpc(
                                "session/set_config_option",
                                {"sessionId": sid, "configId": "mode", "value": "default"},
                            )
                            if not mode_resp or "error" in mode_resp:
                                err_obj = (mode_resp or {}).get("error", {})
                                turn.set_classified_error(
                                    str(
                                        err_obj.get("message")
                                        if isinstance(err_obj, dict)
                                        else err_obj
                                    )
                                    or (
                                        "failed to set ACP default permission-gated mode "
                                        "for read_only/disable_tools turn"
                                    )
                                )

                        # 4. Run prompt turn.
                        if not handle.reason and not turn.error:
                            prompt_blocks: list[dict[str, Any]] = []
                            encoded_images = encode_driver_images_for_rpc(request.images)
                            if encoded_images:
                                text_prompt = request.user_prompt
                            else:
                                text_prompt = format_prompt_with_images(
                                    request.user_prompt, request.images
                                )
                            prompt_blocks.append({"type": "text", "text": text_prompt})
                            prompt_blocks.extend(encoded_images)

                            prompt_resp = call_rpc(
                                "session/prompt",
                                {"sessionId": sid, "prompt": prompt_blocks},
                            )
                            if prompt_resp is None:
                                if not handle.reason and not turn.error:
                                    turn.set_classified_error(
                                        "ACP stream closed before prompt completed"
                                    )
                            elif "error" in prompt_resp:
                                err_obj = prompt_resp["error"]
                                err_msg = (
                                    str(err_obj.get("message") or err_obj)
                                    if isinstance(err_obj, dict)
                                    else str(err_obj)
                                )
                                turn.set_classified_error(err_msg)
                            elif isinstance(prompt_resp.get("result"), dict):
                                turn.consume_acp_prompt_result(prompt_resp["result"], handle)
                            else:
                                turn.set_classified_error("invalid ACP session/prompt response")

                with suppress(OSError):
                    proc.stdin.close()
                if proc.poll() is None:
                    with suppress(OSError):
                        proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        handle.stop("cleanup", only_running=True)
                        proc.wait(timeout=3)
                else:
                    proc.wait()
            finally:
                timer.cancel()
                if proc.poll() is None:
                    handle.stop("cancelled")
                timer.join()
                reader.join(timeout=2)

        reason = handle.reason or turn.error
        if reason == "cleanup":
            reason = turn.error
        if not reason and not turn.success:
            reason = turn.format_classified_error(
                f"exit {proc.returncode}, no successful ACP result"
            )
        if (
            reason
            and (
                reason.startswith("antigravity_error")
                or reason.partition(":")[0] in _CLASSIFIED_STOP_PREFIXES
            )
            and turn.diagnostic
            and turn.clean(turn.diagnostic).strip()[:120] not in reason
        ):
            diag = turn.clean(turn.diagnostic).strip()[:500]
            if diag:
                reason = turn.format_classified_error(f"{reason}: {diag}")
        if baseline is not None:
            gate = run_diff_gate(
                sandbox,
                baseline,
                allowed_write_scope=request.write_scope,
                forbidden_globs=request.forbidden_globs,
                strict_scope=request.strict_scope,
                forbidden_abs_paths=request.masked_host_paths,
                check_escaping_symlinks=True,
            )
            if gate.rejected:
                gate_reason = turn.clean(gate.rejection_message())
                reason = f"{reason}; {gate_reason}" if reason else gate_reason
        return turn.finish(reason)

    @staticmethod
    def _handle_acp_server_request(
        msg: Mapping[str, Any],
        *,
        send_rpc: Callable[[dict[str, Any]], None],
        request: DriverTurnRequest,
        declared_mcp_names: frozenset[str],
    ) -> None:
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params")
        if method == "session/request_permission" and isinstance(params, Mapping):
            result = _select_permission_option(
                params,
                read_only=request.read_only,
                disable_tools=request.disable_tools,
                declared_mcp_names=declared_mcp_names,
            )
            with suppress(OSError):
                send_rpc({"jsonrpc": "2.0", "id": req_id, "result": result})
            return
        with suppress(OSError):
            send_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not supported: {method}"},
                }
            )

    def _run_headless_turn(
        self,
        turn: _Turn,
        request: DriverTurnRequest,
        *,
        binary_path: str,
        details: _AgyProbeResult,
        effective_thinking: str | None,
        on_handle: Callable[[ActiveTurnHandle], None] | None,
    ) -> TurnOutcome:
        # Legacy print mode cannot enforce read-only, disable-tools, or MCP server attachment.
        if request.read_only or request.disable_tools or request.mcp_servers:
            return turn.finish("unsupported_isolation")

        effective_timeout = (
            float(request.timeout_seconds)
            if (
                request.timeout_seconds is not None
                and 0 < request.timeout_seconds < float("inf")
                and self.timeout >= 60.0
            )
            else self.timeout
        )
        command = [
            binary_path,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--print-timeout",
            f"{effective_timeout:g}s",
        ]
        if request.model:
            command.extend(["--model", request.model])
        if effective_thinking:
            if not details.has_effort:
                return turn.finish(
                    f"thinking_level_unsupported: headless agy does not support --effort "
                    f"for thinking_level={effective_thinking!r}"
                )
            mapped_effort = _HEADLESS_EFFORT_MAP.get(effective_thinking)
            if mapped_effort is None:
                return turn.finish(
                    f"thinking_level_rejected: headless agy does not support "
                    f"thinking_level={effective_thinking!r}"
                )
            command.extend(["--effort", mapped_effort])
        conversation_id = _resolve_conversation_arg(request)
        if conversation_id:
            command.extend(["--conversation", conversation_id])
        skip_diff_gate = bool(request.host_exec_mode or request.skip_diff_gate)
        sandbox = SandboxHandle(request.env_root, request.workspace_path, None, False)
        baseline = None if skip_diff_gate else snapshot_sandbox_state(sandbox)
        command = _wrap_command_with_isolation(
            command,
            masked_host_paths=request.masked_host_paths,
            read_only=False,
            workspace_path=request.workspace_path,
        )

        user_prompt = format_prompt_with_images(request.user_prompt, request.images)
        prompt = "\n\n".join(filter(None, (request.system_prompt, user_prompt)))
        with subprocess.Popen(
            command,
            cwd=request.workspace_path,
            env=turn.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            start_new_session=os.name != "nt",
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        ) as proc:
            handle = _Handle(proc)
            assert proc.stderr
            reader = threading.Thread(target=turn.drain_stderr, args=(proc.stderr,), daemon=True)
            reader.start()
            timer = threading.Timer(
                effective_timeout, handle.stop, args=("timeout",), kwargs={"only_running": True}
            )
            timer.start()
            try:
                if on_handle:
                    on_handle(handle)
                assert proc.stdin and proc.stdout
                with suppress(OSError):
                    proc.stdin.write(
                        json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
                    )
                    proc.stdin.close()
                for line in proc.stdout:
                    if handle.reason:
                        break
                    try:
                        record = json.loads(line)
                        if not isinstance(record, dict):
                            raise ValueError
                        turn.consume(record, handle)
                    except (ValueError, TypeError, OverflowError):
                        handle.stop("antigravity_error: invalid stream")
                        break
                proc.wait()
            finally:
                timer.cancel()
                if proc.poll() is None:
                    handle.stop("cancelled")
                timer.join()
                reader.join(timeout=2)
        reason = handle.reason or turn.error
        if not reason and (proc.returncode or not turn.success):
            reason = turn.format_classified_error(
                f"exit {proc.returncode}, no successful result"
            )
        if (
            reason
            and (
                reason.startswith("antigravity_error")
                or reason.partition(":")[0] in _CLASSIFIED_STOP_PREFIXES
            )
            and turn.diagnostic
        ):
            diag = turn.clean(turn.diagnostic).strip()[:500]
            if diag:
                reason = turn.format_classified_error(f"{reason}: {diag}")
        if baseline is not None:
            gate = run_diff_gate(
                sandbox,
                baseline,
                allowed_write_scope=request.write_scope,
                forbidden_globs=request.forbidden_globs,
                strict_scope=request.strict_scope,
                forbidden_abs_paths=request.masked_host_paths,
                check_escaping_symlinks=True,
            )
            if gate.rejected:
                gate_reason = turn.clean(gate.rejection_message())
                reason = f"{reason}; {gate_reason}" if reason else gate_reason
        return turn.finish(reason)


class _Turn:
    def __init__(
        self, driver: AntigravityDriver, request: DriverTurnRequest, callback: DriverEvent | None
    ) -> None:
        self.driver = driver
        self.request = request
        self.callback = callback
        base_env = build_cli_subprocess_env(
            build_sandbox_env(
                request.workspace_path,
                host_root=request.env_root,
                strip_olympus_home=request.strip_olympus_home,
            )
        )
        if request.extra_env:
            base_env.update(request.extra_env)
        self.env = base_env
        self.secrets = sorted(
            {
                v
                for k, v in self.env.items()
                if len(v) >= 8 and re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", k, re.I)
            },
            key=len,
            reverse=True,
        )
        self.events: list[dict[str, Any]] = []
        self.totals = dict.fromkeys(_FIELDS, 0)
        self.done: set[int] = set()
        self.started: set[int] = set()
        self.counted_steps: set[int] = set()
        self._acp_message_ids: set[str] = set()
        self._acp_step_open = False
        self._acp_tools_started: dict[str, tuple[str, float, int]] = {}
        self._acp_tools_done: set[str] = set()
        self._acp_tool_seq = 0
        self.steps = 0
        self.calls = 0
        self.content = ""
        self.error = ""
        self.success = False
        self.diagnostic = ""
        self.session_id: str | None = None

    def _record_conversation_id(self, value: Any) -> None:
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned and _is_safe_conversation_id(cleaned):
                self.session_id = cleaned

    def drain_stderr(self, stream: Any) -> None:
        limit = 500 + max(map(len, self.secrets), default=0)
        while chunk := stream.read(4096):
            if len(self.diagnostic) < limit:
                self.diagnostic += chunk[: limit - len(self.diagnostic)]

    def clean(self, value: Any) -> str:
        text = str(value)
        for secret in self.secrets:
            text = text.replace(secret, "[REDACTED]")
        return text

    def format_classified_error(self, raw_error: str) -> str:
        cleaned = self.clean(raw_error).strip()[:500] or "failed"
        prefix = cleaned.partition(":")[0].strip().lower()
        kind = classify_driver_error(cleaned, diagnostic=self.clean(self.diagnostic))
        if kind in _CLASSIFIED_STOP_PREFIXES:
            if prefix == kind:
                return cleaned
            body = cleaned.partition(":")[2].strip() if prefix == "antigravity_error" else cleaned
            return f"{kind}: {body}"[:550]
        if prefix == "antigravity_error":
            return cleaned
        return f"antigravity_error: {cleaned}"[:550]

    def set_classified_error(self, raw_error: str) -> None:
        self.error = self.format_classified_error(raw_error)

    def emit(self, kind: str, payload: dict[str, Any], **trace: Any) -> None:
        if self.request.trace_path:
            path = self.request.trace_path
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"event": kind, **payload, **trace}) + "\n")
        if self.callback:
            with suppress(Exception):
                self.callback(kind, payload)

    def _record_tokens(
        self,
        tokens: dict[str, int],
        handle: _Handle,
        *,
        final: bool,
    ) -> None:
        if not any(tokens.values()) and (self.calls or not final or not self.success):
            return
        for field, count in tokens.items():
            self.totals[field] += count
        self.calls += 1
        self.events.append({"kind": "llm", **tokens})
        store, run_id = self.driver.store, self.driver.run_id
        if (
            store
            and run_id
            and store.record_external_llm_usage(
                run_id,
                actor=self.request.actor,
                purpose=f"antigravity_step_{self.calls}",
                **tokens,
            )
        ):
            handle.stop("budget_exhausted: antigravity")

    def account(self, data: dict[str, Any], handle: _Handle, *, final: bool) -> None:
        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            raise ValueError
        tokens: dict[str, int] = {}
        for field in _FIELDS:
            key = "thinking_tokens" if field == "reasoning_tokens" else field
            count = int(usage.get(key, 0) or 0)
            # Legacy headless agy includes cache hits in input_tokens; Olympus sums separately.
            if field == "input_tokens":
                count -= max(0, int(usage.get("cache_read_tokens", 0) or 0))
            tokens[field] = max(0, count - (self.totals[field] if final else 0))
        self._record_tokens(tokens, handle, final=final)

    def account_acp_usage(
        self,
        usage: Mapping[str, Any] | None,
        handle: _Handle,
        *,
        final: bool,
    ) -> None:
        if not isinstance(usage, Mapping):
            return
        cumulative = {
            "input_tokens": max(0, int(usage.get("inputTokens") or usage.get("input_tokens") or 0)),
            "output_tokens": max(
                0, int(usage.get("outputTokens") or usage.get("output_tokens") or 0)
            ),
            "cache_read_tokens": max(
                0, int(usage.get("cachedReadTokens") or usage.get("cache_read_tokens") or 0)
            ),
            "cache_write_tokens": max(
                0, int(usage.get("cachedWriteTokens") or usage.get("cache_write_tokens") or 0)
            ),
            "reasoning_tokens": max(
                0,
                int(
                    usage.get("thoughtTokens")
                    or usage.get("thinking_tokens")
                    or usage.get("reasoning_tokens")
                    or 0
                ),
            ),
        }
        deltas = {
            field: max(0, cumulative[field] - self.totals[field])
            for field in _FIELDS
        }
        self._record_tokens(deltas, handle, final=final)

    def consume_acp_notification(self, msg: Mapping[str, Any], handle: _Handle) -> None:
        if msg.get("method") != "session/update":
            return
        params = msg.get("params")
        if not isinstance(params, Mapping):
            return
        self._record_conversation_id(params.get("sessionId"))
        update = params.get("update")
        if not isinstance(update, Mapping):
            return
        kind = str(update.get("sessionUpdate") or "")
        if kind == "agent_message_chunk":
            content_obj = update.get("content")
            text = ""
            if isinstance(content_obj, Mapping) and content_obj.get("type") == "text":
                text = str(content_obj.get("text") or "")
            elif isinstance(content_obj, str):
                text = content_obj
            raw_msg_id = update.get("messageId")
            msg_id = str(raw_msg_id).strip() if raw_msg_id is not None else ""
            if msg_id:
                if msg_id not in self._acp_message_ids:
                    self._acp_message_ids.add(msg_id)
                    self._acp_step_open = True
                    self.steps += 1
                    if self.request.max_steps and self.steps > self.request.max_steps:
                        handle.stop("max_steps_exceeded")
                        return
            elif not self._acp_step_open:
                self._acp_step_open = True
                self.steps += 1
                if self.request.max_steps and self.steps > self.request.max_steps:
                    handle.stop("max_steps_exceeded")
                    return
            if text:
                cleaned = self.clean(text)
                self.content += cleaned
                self.emit("text_delta", {"text": cleaned})
            return

        if kind == "tool_call":
            call_id = str(update.get("toolCallId") or f"call-{self._acp_tool_seq + 1}")
            name = self.clean(update.get("name") or update.get("title") or "tool")
            if call_id not in self._acp_tools_started:
                if not self._acp_step_open:
                    self._acp_step_open = True
                    self.steps += 1
                    if self.request.max_steps and self.steps > self.request.max_steps:
                        handle.stop("max_steps_exceeded")
                        return
                self._acp_tool_seq += 1
                step_num = self._acp_tool_seq
                self._acp_tools_started[call_id] = (name, time.monotonic(), step_num)
                self.emit("agent.tool_started", {"tool": name, "step": step_num})
            return

        if kind == "tool_call_update":
            call_id = str(update.get("toolCallId") or "")
            status = str(update.get("status") or "").lower()
            if not call_id or call_id in self._acp_tools_done:
                return
            if call_id not in self._acp_tools_started:
                if not self._acp_step_open:
                    self._acp_step_open = True
                    self.steps += 1
                    if self.request.max_steps and self.steps > self.request.max_steps:
                        handle.stop("max_steps_exceeded")
                        return
                name = self.clean(update.get("name") or update.get("title") or "tool")
                self._acp_tool_seq += 1
                self._acp_tools_started[call_id] = (name, time.monotonic(), self._acp_tool_seq)
                self.emit("agent.tool_started", {"tool": name, "step": self._acp_tool_seq})
            if status in ("completed", "failed", "error", "cancelled"):
                self._acp_tools_done.add(call_id)
                if len(self._acp_tools_done) >= len(self._acp_tools_started):
                    self._acp_step_open = False
                name, started_at, step_num = self._acp_tools_started[call_id]
                ms = max(0, int((time.monotonic() - started_at) * 1000))
                failed = status != "completed" or bool(update.get("error"))
                payload = {"tool": name, "step": step_num}
                self.events.append(
                    {"kind": "tool_end", **payload, "duration_ms": ms, "is_error": failed}
                )
                tool_args = update.get("rawInput")
                if tool_args is None:
                    tool_args = update.get("args", {})
                self.emit(
                    "agent.tool_finished",
                    {
                        **payload,
                        "duration_ms": ms,
                        "status": "error" if failed else "ok",
                        "error_signature": "tool_error" if failed else "",
                    },
                    event="tool_end",
                    arguments=self.clean(tool_args)[:2000],
                    output=self.clean(update.get("rawOutput") or update.get("content") or "")[
                        :2000
                    ],
                )
            return

        if kind == "usage_update":
            meta = update.get("_meta")
            if isinstance(meta, Mapping):
                agy_meta = meta.get("antigravity")
                if isinstance(agy_meta, Mapping) and isinstance(agy_meta.get("turnUsage"), Mapping):
                    self.account_acp_usage(agy_meta["turnUsage"], handle, final=False)
            return

    def consume_acp_prompt_result(self, result: Mapping[str, Any], handle: _Handle) -> None:
        stop_reason = str(result.get("stopReason") or "end_turn").strip().lower()
        usage = result.get("usage") if isinstance(result.get("usage"), Mapping) else None
        if stop_reason in ("end_turn", "max_tokens", "stop", ""):
            self.success = True
            self.steps = max(self.steps, 1)
            self.account_acp_usage(usage, handle, final=True)
            if self.request.max_steps and self.steps > self.request.max_steps:
                handle.stop("max_steps_exceeded")
        elif stop_reason == "cancelled":
            handle.stop("cancelled")
        else:
            # Driver/API error stopReason must NOT burn max_steps.
            err_detail = str(result.get("error") or stop_reason)
            self.set_classified_error(err_detail)
            self.account_acp_usage(usage, handle, final=True)

    def consume(self, record: dict[str, Any], handle: _Handle) -> None:
        event = record.get("event")
        if event == "init":
            self._record_conversation_id(record.get("conversation_id"))
            init_data = record.get("init")
            if isinstance(init_data, dict):
                self._record_conversation_id(init_data.get("conversation_id"))
            return
        if event not in ("result", "step_update"):
            return
        data = record.get(event)
        if event == "step_update" and (self.success or self.error):
            return
        if not isinstance(data, dict) or self.success or self.error:
            raise ValueError
        if event == "result":
            self.success = data.get("status") == "SUCCESS"
            if self.success:
                self._record_conversation_id(record.get("conversation_id"))
                self._record_conversation_id(data.get("conversation_id"))
                self.steps = max(self.steps, int(data.get("num_turns") or 1))
                self.account(data, handle, final=True)
                if self.request.max_steps and self.steps > self.request.max_steps:
                    handle.stop("max_steps_exceeded")
                if data.get("response") is not None:
                    self.content = self.clean(data["response"])
            else:
                # Driver errors do not count toward max_steps.
                self.set_classified_error(str(data.get("error") or "failed"))
                self.account(data, handle, final=True)
            return
        self._record_conversation_id(record.get("conversation_id"))
        self._record_conversation_id(data.get("conversation_id"))
        index = int(data["step_index"]) if "step_index" in data else -1
        if index < 0 or index in self.done:
            return
        kind = data.get("step_type")
        state = str(data.get("state") or "")
        is_error_step = state in ("ERROR", "FAILED") or bool(data.get("error"))
        done = state in ("DONE", "ERROR", "FAILED")
        if done:
            self.done.add(index)
            self.account(data, handle, final=False)
        if kind == "agent_response":
            if is_error_step:
                # Roll back if this step was optimistically counted during ACTIVE state.
                if index in self.counted_steps:
                    self.counted_steps.discard(index)
                    self.steps = max(0, self.steps - 1)
                return
            if index not in self.started:
                self.started.add(index)
                self.counted_steps.add(index)
                self.steps += 1
                if self.request.max_steps and self.steps > self.request.max_steps:
                    handle.stop("max_steps_exceeded")
                    return
            if data.get("text_delta"):
                delta = self.clean(data["text_delta"])
                self.content += delta
                self.emit("text_delta", {"text": delta})
        elif kind == "tool":
            info = data.get("tool_info") or {}
            if not isinstance(info, dict):
                raise ValueError
            name = self.clean(data.get("tool_name") or info.get("name") or "tool")
            payload = {"tool": name, "step": index}
            if index not in self.started:
                self.started.add(index)
                self.emit("agent.tool_started", payload)
            if done:
                failed = bool(info.get("error") or data.get("error") or state != "DONE")
                ms = max(0, int(float(data.get("duration_seconds", 0)) * 1000))
                self.events.append(
                    {"kind": "tool_end", **payload, "duration_ms": ms, "is_error": failed}
                )
                self.emit(
                    "agent.tool_finished",
                    {
                        **payload,
                        "duration_ms": ms,
                        "status": "error" if failed else "ok",
                        "error_signature": "tool_error" if failed else "",
                    },
                    event="tool_end",
                    arguments=self.clean(info.get("parameters", {}))[:2000],
                    output=self.clean(info.get("output", ""))[:2000],
                )

    def finish(self, reason: str) -> TurnOutcome:
        receipt = build_turn_receipt(
            turn_id=new_id("turn"),
            actor=self.request.actor,
            task_id=self.request.task_id,
            events=self.events,
        )
        if self.driver.store and self.driver.run_id:
            try:
                self.driver.store.append_event(
                    run_id=self.driver.run_id,
                    stage="orchestrate",
                    actor=self.request.actor,
                    event_type="turn.receipt",
                    payload=receipt,
                )
            except Exception as exc:
                self.emit("receipt.persist_error", {"error": self.clean(str(exc))[:300]})
        self.emit("receipt", receipt)
        native_persisted = False
        if not reason and self.session_id:
            if self.request.session_dir is not None:
                try:
                    self.request.session_dir.mkdir(parents=True, exist_ok=True)
                    (self.request.session_dir / "session_id.txt").write_text(
                        self.session_id + "\n", encoding="utf-8"
                    )
                    native_persisted = True
                except OSError:
                    native_persisted = False
            else:
                native_persisted = True
        return TurnOutcome(
            completed=not reason,
            stop_reason=reason or "final_response",
            final_content="" if reason else self.content,
            steps_taken=self.steps,
            total_input_tokens=self.totals["input_tokens"],
            total_output_tokens=self.totals["output_tokens"],
            total_cache_read_tokens=self.totals["cache_read_tokens"],
            total_cache_write_tokens=self.totals["cache_write_tokens"],
            total_reasoning_tokens=self.totals["reasoning_tokens"],
            receipt=receipt,
            driver_name=self.driver.name,
            session_id=self.session_id,
            native_session_persisted=native_persisted,
        )

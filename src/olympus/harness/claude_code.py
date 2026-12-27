"""AgentDriver adapter for the Claude Code CLI (``claude -p --output-format stream-json``)."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import suppress
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from olympus.core.contracts import new_id
from olympus.core.fingerprint import content_hash
from olympus.core.store import RunStore
from olympus.harness.cli_env import (
    build_cli_subprocess_env,
    resolve_cli_binary,
    run_probe_command,
)
from olympus.harness.diff_gate import run_diff_gate
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverEvent,
    DriverTurnRequest,
    TurnOutcome,
    format_prompt_with_images,
)
from olympus.harness.holdout_isolation import wrap_command_with_holdout_isolation
from olympus.harness.receipt import build_turn_receipt
from olympus.harness.worktree import SandboxHandle, snapshot_sandbox_state
from olympus.tools.aci import WorkspacePolicy, build_sandbox_env

_INSTALL_HINT = (
    "Install Claude Code (https://code.claude.com/docs/en/quickstart) or point "
    "OLYMPUS_CLAUDE_BIN at the claude executable."
)
_SESSION_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_SECRET_ENV_RE = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|passwd|credential|authorization|auth)"
)
_MAIN_TOOLS = ("Bash", "Read", "Edit", "Write", "Glob", "Grep")
_READ_ONLY_TOOLS = ("Read", "Glob", "Grep")
_DISABLED_TOOLS = "Bash,Read,Edit,Write,Glob,Grep,WebFetch,WebSearch"
_READ_ONLY_DISALLOWED = "Bash,Edit,Write,MultiEdit,NotebookEdit"
_MUTATING_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})


class ClaudeCodeNotAvailableError(RuntimeError):
    """The Claude Code executable was missing or lacked stream-json support."""


def _resolve_binary(binary: str | None) -> str:
    requested = (
        binary
        or os.getenv("OLYMPUS_CLAUDE_BIN", "").strip()
        or os.getenv("OLYMPUS_CLAUDE_CODE_BIN", "").strip()
        or "claude"
    )
    resolved = resolve_cli_binary(
        "claude",
        binary=binary,
        env_vars=("OLYMPUS_CLAUDE_BIN", "OLYMPUS_CLAUDE_CODE_BIN"),
    )
    if resolved is None:
        raise ClaudeCodeNotAvailableError(
            f"ClaudeCodeDriver requires the Claude Code CLI but {requested!r} was not found. "
            + _INSTALL_HINT
        )
    return str(Path(resolved).resolve())


@lru_cache(maxsize=32)
def _probe(path: str, mtime_ns: int, size: int) -> bool:
    result = run_probe_command([path, "--help"], timeout_seconds=10.0)
    if result.timed_out or result.error is not None:
        return False
    text = result.combined_output
    return result.returncode == 0 and "--output-format" in text and "stream-json" in text


def _checked_binary(binary: str | None) -> str:
    resolved = _resolve_binary(binary)
    try:
        stat = Path(resolved).stat()
    except OSError as exc:
        raise ClaudeCodeNotAvailableError(_INSTALL_HINT) from exc
    if not _probe(resolved, stat.st_mtime_ns, stat.st_size):
        raise ClaudeCodeNotAvailableError(
            f"Claude Code CLI at {resolved!r} does not advertise --output-format stream-json. "
            + _INSTALL_HINT
        )
    return resolved


def claude_code_available(*, binary: str | None = None) -> bool:
    """Return True when the Claude Code CLI resolves and passes its cached help probe."""
    try:
        _checked_binary(binary)
    except ClaudeCodeNotAvailableError:
        return False
    return True


def _reset_claude_code_availability_cache() -> None:
    """Drop cached binary probes (used by tests that swap fake binaries per case)."""
    _probe.cache_clear()


def _non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _collect_secrets(env: Mapping[str, str]) -> tuple[str, ...]:
    values = {v for k, v in env.items() if len(v) >= 8 and _SECRET_ENV_RE.search(k)}
    return tuple(sorted(values, key=len, reverse=True))


def _redact_value(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, dict):
        return {k: _redact_value(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(v, secrets) for v in value]
    return value


def _is_safe_session_id(value: str) -> bool:
    return bool(_SESSION_ID_RE.fullmatch(value.strip()))


def _safe_argv(command: list[str]) -> list[str]:
    safe: list[str] = []
    redact_next = False
    for index, argument in enumerate(command):
        if index == 0:
            continue
        if redact_next:
            safe.append(f"<prompt: {len(argument)} chars>")
            redact_next = False
        else:
            safe.append(argument)
            redact_next = argument == "--"
    return safe


def _allowed_tools_for(request: DriverTurnRequest) -> tuple[str, ...]:
    if request.disable_tools:
        if request.mcp_servers:
            return tuple(f"mcp__{spec.name}__*" for spec in request.mcp_servers)
        return ()
    base = (
        _READ_ONLY_TOOLS
        if request.read_only or (request.strict_scope and not request.write_scope)
        else _MAIN_TOOLS
    )
    if not request.mcp_servers:
        return base
    mcp_patterns = tuple(f"mcp__{spec.name}__*" for spec in request.mcp_servers)
    return (*base, *mcp_patterns)


def _write_claude_mcp_config(
    request: DriverTurnRequest,
    env: Mapping[str, str],
) -> Path | None:
    if not request.mcp_servers:
        return None
    mcp_dir = Path(tempfile.mkdtemp(prefix="olympus-claude-mcp-"))
    os.chmod(mcp_dir, 0o700)
    mcp_servers_doc: dict[str, Any] = {}
    for spec in request.mcp_servers:
        if spec.transport == "http" and spec.url:
            headers = dict(spec.headers)
            if spec.bearer_token_env_var:
                token_val = env.get(spec.bearer_token_env_var, "")
                if token_val:
                    headers["Authorization"] = f"Bearer {token_val}"
            entry: dict[str, Any] = {"type": "http", "url": spec.url}
            if headers:
                entry["headers"] = headers
            mcp_servers_doc[spec.name] = entry
        elif spec.transport == "stdio" and spec.command:
            entry = {
                "command": spec.command[0],
                "args": list(spec.command[1:]),
            }
            if spec.env:
                entry["env"] = dict(spec.env)
            mcp_servers_doc[spec.name] = entry
    mcp_config_path = mcp_dir / "olympus-mcp.json"
    mcp_config_path.write_text(
        json.dumps({"mcpServers": mcp_servers_doc}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.chmod(mcp_config_path, 0o600)
    return mcp_config_path


def _prepare_runtime(
    request: DriverTurnRequest,
) -> tuple[dict[str, str], Path, bool, Path | None, tuple[str, ...]]:
    env = build_cli_subprocess_env(
        build_sandbox_env(
            request.workspace_path,
            host_root=request.env_root,
            tmp_dir=tempfile.gettempdir(),
            strip_olympus_home=request.strip_olympus_home,
        )
    )
    env.update(request.extra_env)
    env["PWD"] = str(request.workspace_path.resolve())
    env.pop("OLDPWD", None)
    if request.session_dir is not None:
        config_home, owns_config = request.session_dir / "claude-config", False
        config_home.mkdir(parents=True, exist_ok=True)
    else:
        config_home, owns_config = Path(tempfile.mkdtemp(prefix="olympus-claude-state-")), True
    with suppress(OSError):
        os.chmod(config_home, 0o700)
    env.update(
        CLAUDE_CONFIG_DIR=str(config_home), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        DISABLE_AUTOUPDATER="1", DISABLE_TELEMETRY="1",
    )
    env.setdefault("IS_SANDBOX", "1")
    mcp_config_path = _write_claude_mcp_config(request, env)
    return env, config_home, owns_config, mcp_config_path, _collect_secrets(env)


class _Turn:
    """Single turn lifecycle, stream event pump, and ActiveTurnHandle."""

    supports_steer = False

    def __init__(
        self, driver: ClaudeCodeDriver, request: DriverTurnRequest, on_event: DriverEvent | None
    ) -> None:
        self.driver, self.request, self.on_event = driver, request, on_event
        self.lock = threading.RLock()
        self.receipt_events: list[dict[str, Any]] = []
        self.pending: dict[str, tuple[str, dict[str, Any], int, float]] = {}
        self.started_ids: set[str] = set()
        self.process: subprocess.Popen[str] | None = None
        self.stderr_reader: threading.Thread | None = None
        self.config_home: Path | None = None
        self.mcp_config_path: Path | None = None
        self.sandbox: SandboxHandle | None = None
        self.baseline: Any = None
        self.secrets: tuple[str, ...] = ()
        self.owns_config = self.cancelled = self.max_steps_exceeded = False
        self.saw_error_result = self.session_id_observed = False
        self.steps = 0
        self.cancel_reason = self.budget_reason = self.last_error = ""
        self.policy_violation = ""
        self.last_stderr_line = self.content = self.captured_session_id = ""
        self.returncode: int | None = None
        self.total_input_tokens = self.total_output_tokens = 0
        self.total_cache_read_tokens = self.total_cache_write_tokens = 0
        self.total_reasoning_tokens = 0
        self.policy = WorkspacePolicy(
            workspace_root=request.workspace_path.resolve(),
            allowed_write_scope=list(request.write_scope) if request.strict_scope else None,
            forbidden_write_scope=list(request.forbidden_globs),
            read_only=request.read_only,
        )

    def steer(self, guidance: str, *, source: str) -> bool:
        del guidance, source
        return False

    def cancel(self, *, reason: str) -> None:
        with self.lock:
            if self.cancelled:
                return
            self.cancelled, self.cancel_reason = True, reason
        self._trace({"event": "agent.cancelled", "reason": reason})
        if self.process is not None and self.process.poll() is None:
            self._kill(self.process)

    @staticmethod
    def _kill(proc: subprocess.Popen[str]) -> None:
        with suppress(OSError, subprocess.SubprocessError):
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                    timeout=5,
                )
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        if proc.poll() is None:
            with suppress(OSError):
                proc.kill()

    def _clean_obj(self, value: Any) -> Any:
        return _redact_value(value, self.secrets)

    def _clean_str(self, value: str) -> str:
        for secret in self.secrets:
            value = value.replace(secret, "[REDACTED]")
        return value

    def _trace(self, entry: dict[str, Any]) -> None:
        path = self.request.trace_path
        if path is None:
            return
        with self.lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(self._clean_obj(entry), ensure_ascii=False) + "\n")

    def _emit(self, kind: str, payload: dict[str, Any], **trace: Any) -> None:
        self._trace({"event": kind, **payload, **trace})
        if self.on_event is not None:
            with suppress(Exception):
                self.on_event(kind, self._clean_obj(payload))

    def _drain_stderr(self, stream: Any) -> None:
        traced = 0
        for raw in stream:
            text = raw.strip()
            if not text:
                continue
            cleaned = self._clean_str(text)[:300]
            with self.lock:
                self.last_stderr_line = cleaned
            if traced < 50:
                self._trace({"event": "claude_code.stderr", "line": cleaned})
                traced += 1

    def _preflight_step_cap(self) -> int | None:
        request, store, run_id = self.request, self.driver.store, self.driver.run_id
        cap = request.max_steps
        if store is None or run_id is None:
            return cap
        try:
            run = store.get_run(run_id)
            policy, ledger = run["budget_policy"], run["budget_ledger"]
            if not ledger.can_reserve(policy):
                return 0
            if policy.max_llm_calls is not None:
                remaining = max(
                    1, policy.max_llm_calls - ledger.llm_calls_used - ledger.llm_calls_reserved
                )
                cap = remaining if cap is None else min(cap, remaining)
            return cap
        except Exception as exc:  # noqa: BLE001
            err = self._clean_str(str(exc))[:300]
            self._trace({"event": "budget.preflight_error", "error": err})
            return cap

    def _record_usage(
        self, input_tokens: int, output_tokens: int, cache_read: int, cache_write: int
    ) -> bool:
        store, run_id = self.driver.store, self.driver.run_id
        if store is None or run_id is None:
            return False
        try:
            return store.record_external_llm_usage(
                run_id, actor=self.request.actor, purpose=f"claude_code_step_{self.steps}",
                input_tokens=input_tokens, output_tokens=output_tokens,
                cache_read_tokens=cache_read, cache_write_tokens=cache_write,
                reasoning_tokens=0,
            )
        except Exception as exc:  # noqa: BLE001 - usage accounting must not kill the turn
            err = self._clean_str(str(exc))[:300]
            self._trace({"event": "usage.settle_error", "error": err})
            return False

    def _session_args(self) -> list[str]:
        saved = ""
        if self.request.session_dir is not None:
            saved_file = self.request.session_dir / "session_id.txt"
            if saved_file.is_file():
                with suppress(OSError):
                    saved = saved_file.read_text(encoding="utf-8").strip()
        caller = (self.request.session_id or "").strip()
        resume_id = saved if _is_safe_session_id(saved) else ""
        if not resume_id and _is_safe_session_id(caller):
            resume_id = caller
        if resume_id:
            return ["--resume", resume_id]
        return ["--session-id", str(uuid.uuid4())]

    def _build_command(self, step_cap: int | None) -> list[str]:
        request = self.request
        command = [self.driver.binary, "-p", "--bare", "--output-format", "stream-json",
                   "--verbose"]
        if request.model and request.model.strip():
            command += ["--model", request.model.strip()]
        if request.system_prompt.strip():
            command += ["--append-system-prompt", request.system_prompt]
        allowed = _allowed_tools_for(request)
        if allowed:
            command += ["--allowedTools", ",".join(allowed)]
        if request.disable_tools:
            command += ["--disallowedTools", _DISABLED_TOOLS]
        elif request.read_only or (request.strict_scope and not request.write_scope):
            command += ["--disallowedTools", _READ_ONLY_DISALLOWED]
        if self.mcp_config_path is not None and self.mcp_config_path.is_file():
            command += ["--mcp-config", str(self.mcp_config_path)]
            if request.isolation_profile != "native":
                command.append("--strict-mcp-config")
        if step_cap is not None:
            command += ["--max-turns", str(step_cap)]
        command += self._session_args()
        return command + ["--", format_prompt_with_images(request.user_prompt, request.images)]

    def _spawn(self, step_cap: int | None) -> None:
        request = self.request
        env, config_home, owns_config, mcp_config_path, secrets = _prepare_runtime(request)
        self.config_home, self.owns_config, self.secrets = config_home, owns_config, secrets
        self.mcp_config_path = mcp_config_path
        command = self._build_command(step_cap)
        if request.masked_host_paths:
            command = wrap_command_with_holdout_isolation(command, request.masked_host_paths)
        self._trace({"event": "claude_code.spawn", "argv": _safe_argv(command)})
        if not (request.read_only and request.mcp_servers):
            self.sandbox = SandboxHandle(request.env_root, request.workspace_path, None, False)
            self.baseline = snapshot_sandbox_state(self.sandbox)
        try:
            self.process = subprocess.Popen(
                command, cwd=request.workspace_path, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace", start_new_session=os.name != "nt",
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        except OSError as exc:
            raise ClaudeCodeNotAvailableError(
                f"ClaudeCodeDriver could not launch {self.driver.binary!r}: {exc}. "
                + _INSTALL_HINT
            ) from exc
        assert self.process.stderr
        self.stderr_reader = threading.Thread(
            target=self._drain_stderr, args=(self.process.stderr,), daemon=True
        )
        self.stderr_reader.start()

    def _handle_record(self, record: dict[str, Any]) -> None:
        raw_sid = record.get("session_id")
        if isinstance(raw_sid, str) and _is_safe_session_id(raw_sid):
            self.captured_session_id = raw_sid.strip()
            self.session_id_observed = True
        kind = str(record.get("type") or "")
        if kind == "assistant":
            self._on_assistant(record)
        elif kind == "user":
            self._on_user(record)
        elif kind == "result":
            self._on_result(record)
        elif kind == "system" and record.get("subtype") in ("api_retry", "permission_denied"):
            self._trace({"event": f"claude_code.{record.get('subtype')}", "record": record})

    def _on_assistant(self, record: dict[str, Any]) -> None:
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str) and text:
                    self.content = self._clean_str(text)
                    self._emit("text_delta", {"text": self.content, "replace": True})
            elif block.get("type") == "tool_use":
                self._on_tool_use(block)

    def _authorize_write(self, tool: str, arguments: Mapping[str, Any]) -> tuple[bool, str]:
        if tool not in _MUTATING_TOOLS:
            return True, ""
        raw = (
            arguments.get("file_path")
            or arguments.get("path")
            or arguments.get("notebook_path")
            or ""
        )
        if not isinstance(raw, str) or not raw.strip():
            return False, f"Tool {tool} requires a non-empty path argument."
        workspace = self.request.workspace_path.resolve()
        pure = PurePosixPath(raw.replace("\\", "/"))
        if not pure.is_absolute() and ".." in pure.parts:
            return False, f"Path '{raw}' must not contain '..' traversal."
        try:
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                candidate = workspace / candidate
            rel = candidate.resolve().relative_to(workspace).as_posix()
        except (OSError, ValueError):
            return False, f"Path '{raw}' escapes workspace root '{workspace}'."
        if self.policy.read_only:
            return False, f"Toolkit is read-only; {tool} is disabled."
        if self.request.disable_tools:
            return False, f"Tools are disabled; {tool} is not allowed."
        matched = self.policy.forbidden_match(rel)
        if matched is not None:
            return False, (
                f"Target path '{rel}' is a forbidden read-only contract path "
                f"{list(self.policy.forbidden_write_scope)} (matches {matched!r})."
            )
        if not self.policy.allows_relative_path(rel):
            return False, (
                f"Target path '{rel}' is outside authorized write_scope: "
                f"{list(self.request.write_scope)}"
            )
        return True, ""

    def _on_tool_use(self, block: dict[str, Any]) -> None:
        tool, call_id = str(block.get("name") or "unknown"), str(block.get("id") or "")
        raw_args = block.get("input")
        arguments = raw_args if isinstance(raw_args, dict) else {}
        allowed, reason = self._authorize_write(tool, arguments)
        with self.lock:
            step = self.steps + 1
            emit_started = not call_id or call_id not in self.started_ids
            if call_id:
                self.started_ids.add(call_id)
                self.pending[call_id] = (tool, arguments, step, time.monotonic())
        if emit_started:
            self._emit("agent.tool_started", {
                "actor": self.request.actor, "task_id": self.request.task_id,
                "step": step, "tool": tool,
            })
        if not allowed:
            output = self._clean_str(reason)[:240]
            if not self.policy_violation:
                self.policy_violation = output
            self._trace(
                {"event": "claude_code.policy_violation", "tool": tool, "reason": output}
            )
            self.cancel(reason="write_scope_violation")

    def _on_user(self, record: dict[str, Any]) -> None:
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                self._on_tool_result(block)

    def _on_tool_result(self, block: dict[str, Any]) -> None:
        call_id = str(block.get("tool_use_id") or "")
        with self.lock:
            pending = self.pending.pop(call_id, None)
        if pending is None:
            return
        tool, arguments, step, started_at = pending
        is_error = bool(block.get("is_error"))
        raw = block.get("content")
        joined = (
            " ".join(str(item.get("text") or "") for item in raw if isinstance(item, dict))
            if isinstance(raw, list) else str(raw or "")
        )
        output = self._clean_str(joined)[:240]
        duration_ms = max(0, int((time.monotonic() - started_at) * 1000))
        is_permission_denied = is_error and output.lower().startswith("permission denied")
        if is_permission_denied:
            self.receipt_events.append({"kind": "pre_tool_blocked", "tool": tool})
        else:
            self.receipt_events.append({
                "kind": "tool_end", "tool": tool, "is_error": is_error,
                "duration_ms": duration_ms,
            })
        signature = content_hash({"tool": tool, "output": output}) if is_error else ""
        self._emit(
            "agent.tool_finished",
            {"actor": self.request.actor, "task_id": self.request.task_id, "step": step,
             "tool": tool, "status": "error" if is_error else "ok", "is_error": is_error,
             "duration_ms": duration_ms, "error_signature": signature},
            event="tool_end", arguments=self._clean_obj(arguments), output=output,
        )

    def _on_result(self, record: dict[str, Any]) -> None:
        usage = record.get("usage") if isinstance(record.get("usage"), dict) else {}
        assert isinstance(usage, dict)
        cache = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
        assert isinstance(cache, dict)
        input_tokens = _non_negative_int(usage.get("input_tokens"))
        output_tokens = _non_negative_int(usage.get("output_tokens"))
        cache_read = _non_negative_int(usage.get("cache_read_input_tokens"))
        cache_write = _non_negative_int(usage.get("cache_creation_input_tokens")) or (
            _non_negative_int(cache.get("cache_creation_input_tokens"))
        )
        result_text, terminal = record.get("result"), str(record.get("terminal_reason") or "")
        subtype = str(record.get("subtype") or "")
        turns = max(1, _non_negative_int(record.get("num_turns")))
        is_error_result = bool(record.get("is_error")) or terminal == "error_during_execution"
        hit_max_turns = terminal == "max_turn_requests" or subtype == "error_max_turns"
        with self.lock:
            self.steps += turns
            step = self.steps
            self.total_input_tokens += input_tokens
            self.total_output_tokens += output_tokens
            self.total_cache_read_tokens += cache_read
            self.total_cache_write_tokens += cache_write
            if isinstance(result_text, str) and result_text:
                self.content = self._clean_str(result_text)
            if is_error_result:
                self.saw_error_result = True
                detail = result_text or terminal
                errors = record.get("errors")
                if not detail and isinstance(errors, list):
                    detail = " ".join(
                        str(item.get("message") if isinstance(item, dict) else item)
                        for item in errors[:3]
                    )
                self.last_error = self._clean_str(str(detail or "failed"))[:300]
        self.receipt_events.append({
            "kind": "llm", "calls": turns, "input_tokens": input_tokens,
            "output_tokens": output_tokens, "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write, "reasoning_tokens": 0,
        })
        self._emit("llm", {
            "actor": self.request.actor, "task_id": self.request.task_id, "step": step,
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "cache_read_tokens": cache_read, "cache_write_tokens": cache_write,
            "reasoning_tokens": 0,
        }, num_turns=turns)
        over_budget = False
        for index in range(turns):
            first = index == 0
            if self._record_usage(
                input_tokens if first else 0, output_tokens if first else 0,
                cache_read if first else 0, cache_write if first else 0,
            ):
                over_budget = True
                break
        if over_budget:
            self.budget_reason = "budget_exhausted: Claude Code exceeded configured budget"
            self.cancel(reason="budget_exhausted")
        elif hit_max_turns:
            self.max_steps_exceeded = True
            self.cancel(reason="max_steps_exceeded")

    def _persist_session_id(self) -> None:
        if (
            self.request.session_dir is None
            or not self.session_id_observed
            or not self.captured_session_id
        ):
            return
        with suppress(OSError):
            self.request.session_dir.mkdir(parents=True, exist_ok=True)
            (self.request.session_dir / "session_id.txt").write_text(
                self.captured_session_id + "\n", encoding="utf-8"
            )

    def _reap(self) -> None:
        proc = self.process
        if proc is not None:
            if proc.poll() is None:
                self._kill(proc)
            with suppress(subprocess.TimeoutExpired, OSError):
                self.returncode = proc.wait(timeout=2)
            if self.stderr_reader is not None:
                self.stderr_reader.join(timeout=2)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    with suppress(OSError):
                        stream.close()
        if self.config_home is not None and self.owns_config:
            with suppress(OSError):
                shutil.rmtree(self.config_home, ignore_errors=True)
        if self.mcp_config_path is not None:
            with suppress(OSError):
                shutil.rmtree(self.mcp_config_path.parent, ignore_errors=True)
            self.mcp_config_path = None

    def _error_reason(self) -> str:
        clean = (self.last_error or self.last_stderr_line).strip()
        return f"claude_code_error: {clean}" if clean else "claude_code_error"

    def execute(
        self, on_handle: Callable[[ActiveTurnHandle], None] | None = None
    ) -> TurnOutcome:
        step_cap = self._preflight_step_cap()
        if step_cap == 0:
            self.budget_reason = "budget_exhausted: Claude Code exceeded configured budget"
        else:
            try:
                self._spawn(step_cap)
                assert self.process is not None and self.process.stdout is not None
                if on_handle is not None:
                    on_handle(self)
                for raw_line in self.process.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        self._trace({"event": "claude_code.non_json_stdout",
                                     "line": self._clean_str(line)[:240]})
                        continue
                    if isinstance(record, dict):
                        self._handle_record(record)
                with suppress(subprocess.TimeoutExpired):
                    self.process.wait(timeout=5)
            finally:
                self._reap()
                self._persist_session_id()
        request = self.request
        if self.policy_violation:
            reason, final_content = f"write_scope_violation: {self.policy_violation}", ""
        elif self.budget_reason:
            reason, final_content = self.budget_reason, ""
        elif self.max_steps_exceeded:
            reason, final_content = "max_steps_exceeded", self.content
        elif self.cancelled:
            reason, final_content = "cancelled", ""
        elif self.saw_error_result or self.returncode not in (0, None) or self.steps == 0:
            reason, final_content = self._error_reason(), ""
        else:
            reason, final_content = "", self.content
        if self.sandbox is not None and self.baseline is not None:
            read_only = request.read_only or request.disable_tools
            gate = run_diff_gate(
                self.sandbox, self.baseline,
                allowed_write_scope=[] if read_only else request.write_scope,
                forbidden_globs=request.forbidden_globs,
                strict_scope=read_only or request.strict_scope,
                forbidden_abs_paths=request.masked_host_paths, check_escaping_symlinks=True,
            )
            if gate.rejected:
                gate_reason = self._clean_str(gate.rejection_message())
                reason = f"{reason}; {gate_reason}" if reason else gate_reason
                if not final_content or not reason.startswith("max_steps_exceeded"):
                    final_content = ""
        return self._finish(reason, final_content)

    def _finish(self, reason: str, final_content: str) -> TurnOutcome:
        receipt = build_turn_receipt(
            turn_id=new_id("turn"), actor=self.request.actor,
            task_id=self.request.task_id, events=self.receipt_events,
        )
        store, run_id = self.driver.store, self.driver.run_id
        if store is not None and run_id is not None:
            try:
                store.append_event(
                    run_id=run_id, stage="orchestrate", event_type="turn.receipt",
                    actor=self.request.actor, payload=receipt,
                )
            except Exception as exc:  # noqa: BLE001
                err = self._clean_str(str(exc))[:300]
                self._trace({"event": "receipt.persist_error", "error": err})
        self._emit("receipt", receipt)
        return TurnOutcome(
            completed=not reason, stop_reason=reason or "final_response",
            final_content=final_content, steps_taken=self.steps,
            total_input_tokens=self.total_input_tokens,
            total_output_tokens=self.total_output_tokens,
            total_cache_read_tokens=self.total_cache_read_tokens,
            total_cache_write_tokens=self.total_cache_write_tokens,
            total_reasoning_tokens=self.total_reasoning_tokens, receipt=receipt,
            driver_name=self.driver.name,
            native_session_persisted=bool(
                self.request.session_dir is not None and self.session_id_observed
            ),
        )


class ClaudeCodeDriver:
    """Run one Claude Code turn inside the task workspace behind the AgentDriver seam."""

    name = "claude_code"
    records_usage_internally = True
    supports_mcp_servers = True

    def __init__(
        self, *, binary: str | None = None, store: RunStore | None = None,
        run_id: str | None = None,
    ) -> None:
        self.binary, self.store, self.run_id = _checked_binary(binary), store, run_id

    def run_turn(
        self, request: DriverTurnRequest, *, on_event: DriverEvent | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        return _Turn(self, request, on_event).execute(on_handle=on_handle)

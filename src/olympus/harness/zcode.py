"""AgentDriver adapter for the ZCode CLI (``zcode`` / ``zcode.cjs``).

ZCode runs as an isolated one-shot subprocess inside the task workspace. The
CLI emits structured ``stream-json`` NDJSON events when available and always
accepts ``--json`` for the closing result object; those records are normalized
onto the ``AgentDriver`` observer seam, token usage is settled into the run
ledger, and cancellation terminates the process group.

Hermetic turns use a private ``HOME`` / ``XDG`` / ``ZCODE_DATA_BASE_DIR`` with
a ``0600`` ``~/.zcode/cli/config.json`` that disables ambient extensions, strip
ambient secret environment variables, and never trace prompts or credentials.
``OLYMPUS_ZCODE_BIN`` overrides PATH discovery and a ``.cjs`` / ``.js`` path is
launched through Node.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from olympus.core.contracts import new_id, utc_now
from olympus.core.fingerprint import content_hash
from olympus.core.store import RunStore
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverEvent,
    DriverTurnRequest,
    TurnOutcome,
)
from olympus.harness.holdout_isolation import wrap_command_with_holdout_isolation
from olympus.harness.receipt import build_turn_receipt
from olympus.tools.aci import build_sandbox_env

_INSTALL_HINT = (
    "Install ZCode CLI (https://zcode.z.ai/) or point OLYMPUS_ZCODE_BIN at "
    "the zcode executable (or the zcode.cjs Node bundle)."
)
_HEADLESS_DISALLOWED_TOOLS = "AskUserQuestion EnterPlanMode ExitPlanMode"
_READ_ONLY_DISALLOWED_TOOLS = (
    "AskUserQuestion EnterPlanMode ExitPlanMode Bash Write Edit MultiEdit"
)
_DISABLED_TOOLS = (
    "AskUserQuestion EnterPlanMode ExitPlanMode Bash Read Write Edit MultiEdit "
    "Glob Grep WebSearch WebFetch Task Agent Skill"
)
_HELP_PROBE_TIMEOUT_SECONDS = 10.0
_MAX_STDERR_TRACE_LINES = 50
_SECRET_ENV_RE = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|passwd|credential|authorization|auth)"
)
_REDACT_VALUE_FLAGS = frozenset(
    {"--prompt", "-p", "--disallowed-tools", "--disallowedTools"}
)
_ISOLATED_CONFIG: dict[str, Any] = {
    "features": {"mcp": False, "subagent": False, "memory": False, "skill": False},
    "hooks": {"enabled": False},
    "memory": {"use": False},
    "plugins": {"enabled": False},
    "skills": {"enabled": False},
    "ui": {"locale": "en-US"},
}
_EVENT_TYPE_ALIASES: dict[str, str] = {
    "assistant_message": "message.upserted",
    "model_streaming": "model.streaming",
    "session_created": "session.created",
    "session_resumed": "session.resumed",
    "tool_call_error": "tool.updated",
    "tool_call_progress": "tool.updated",
    "tool_call_result": "tool.updated",
    "tool_call_scheduled": "tool.updated",
    "tool_call_started": "tool.updated",
    "turn_complete": "turn.completed",
    "turn_completed": "turn.completed",
    "turn_error": "turn.failed",
    "turn_failed": "turn.failed",
    "turn_started": "turn.started",
}
_TOOL_KIND_ALIASES: dict[str, str] = {
    "tool_call_error": "error",
    "tool_call_progress": "progress",
    "tool_call_result": "result",
    "tool_call_scheduled": "scheduled",
    "tool_call_started": "started",
}


class ZCodeNotAvailableError(RuntimeError):
    """Raised when the configured ZCode CLI is missing or unusable."""


_BinaryCacheKey = tuple[str, int, int]
# Caches whether the binary advertises stream-json; False means --json only.
_help_cache: dict[_BinaryCacheKey, bool] = {}
_help_cache_lock = threading.Lock()
_availability_cache: dict[_BinaryCacheKey, bool] = {}
_availability_cache_lock = threading.Lock()


def _binary_cache_key(resolved: str) -> _BinaryCacheKey:
    """Bind cached binary probes to the concrete file identity on disk."""
    try:
        st = os.stat(resolved)
        return (resolved, st.st_mtime_ns, st.st_size)
    except OSError:
        return (resolved, -1, -1)


def _collect_redaction_secrets(
    env: Mapping[str, str], extra_secrets: tuple[str, ...] = ()
) -> tuple[str, ...]:
    values: set[str] = {s.strip() for s in extra_secrets if s and s.strip()}
    for key, val in env.items():
        if val and len(val) >= 8 and _SECRET_ENV_RE.search(key):
            values.add(val)
    return tuple(sorted(values, key=len, reverse=True))


def _redact_secrets(text: str, secrets: tuple[str, ...]) -> str:
    if not text or not secrets:
        return text
    redacted = text
    for secret in secrets:
        redacted = redacted.replace(secret, "***")
    return redacted


def _redact_value(value: Any, secrets: tuple[str, ...]) -> Any:
    if not secrets:
        return value
    if isinstance(value, str):
        return _redact_secrets(value, secrets)
    if isinstance(value, dict):
        return {key: _redact_value(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_value(item, secrets) for item in value]
    return value


def _non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _first_str(payload: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _short_target(arguments: Mapping[str, Any]) -> str:
    for key in ("path", "file_path", "filePath", "command", "pattern", "query"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:160]
    return ""


def _error_preview(error: Any) -> str:
    if isinstance(error, str):
        return error[:240]
    if isinstance(error, dict):
        for key in ("message", "detail", "type", "code"):
            value = error.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:240]
    return ""


def _binary_command(binary: str) -> list[str]:
    """Run a Node bundle (``zcode.cjs`` / ``.js``) through Node; run binaries directly."""
    if Path(binary).suffix.lower() in {".cjs", ".js", ".mjs"}:
        node = shutil.which("node") or "node"
        return [node, binary]
    return [binary]


def _resolve_binary(binary: str | None) -> str:
    requested = (binary or os.getenv("OLYMPUS_ZCODE_BIN", "") or "zcode").strip()
    candidate = Path(requested).expanduser()
    if candidate.is_file():
        return str(candidate.resolve())
    resolved = shutil.which(requested)
    if resolved is None:
        raise ZCodeNotAvailableError(
            f"ZCodeDriver requires the ZCode CLI but {requested!r} was not found. "
            + _INSTALL_HINT
        )
    return resolved


def _probe_env() -> dict[str, str]:
    """Build a minimal probe environment without inherited secret values."""
    return {
        key: value
        for key, value in os.environ.items()
        if not _SECRET_ENV_RE.search(key) and not key.upper().startswith("ZCODE_")
    }


def _kill_probe(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        with suppress(OSError):
            proc.kill()
        return
    killpg = getattr(os, "killpg", None)
    if killpg is not None:
        with suppress(ProcessLookupError, PermissionError, OSError):
            killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    with suppress(ProcessLookupError, OSError):
        proc.kill()


def _probe_structured_output(binary: str, env: Mapping[str, str]) -> bool:
    """Verify help advertises structured output; return True when stream-json is present."""
    cache_key = _binary_cache_key(binary)
    with _help_cache_lock:
        if cache_key in _help_cache:
            return _help_cache[cache_key]
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            [*_binary_command(binary), "--help"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=dict(env),
            start_new_session=True,
        )
        stdout, stderr = proc.communicate(timeout=_HELP_PROBE_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ZCodeNotAvailableError(
            f"ZCodeDriver could not run {binary!r} --help: {exc}. {_INSTALL_HINT}"
        ) from exc
    finally:
        if proc is not None:
            _kill_probe(proc)
            with suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=2)
    combined = f"{stdout}\n{stderr}"
    supports_stream = "--output-format" in combined and "stream-json" in combined
    supports_json = "--json" in combined
    if not (supports_stream or supports_json):
        raise ZCodeNotAvailableError(
            f"ZCode CLI at {binary!r} does not advertise structured output "
            "(`--json` or `--output-format stream-json`) in --help; upgrade ZCode so "
            "Olympus can parse results and token usage."
        )
    with _help_cache_lock:
        _help_cache[cache_key] = supports_stream
    return supports_stream


def zcode_available(*, binary: str | None = None) -> bool:
    """Return True when the ZCode CLI resolves and passes its cached help probe."""
    requested = (binary or os.getenv("OLYMPUS_ZCODE_BIN", "") or "zcode").strip()
    try:
        resolved = _resolve_binary(requested)
    except ZCodeNotAvailableError:
        return False
    cache_key = _binary_cache_key(resolved)
    with _availability_cache_lock:
        cached = _availability_cache.get(cache_key)
    if cached is not None:
        return cached
    available = False
    try:
        _probe_structured_output(resolved, _probe_env())
        available = True
    except ZCodeNotAvailableError:
        available = False
    with _availability_cache_lock:
        _availability_cache[cache_key] = available
    return available


def _reset_zcode_availability_cache() -> None:
    """Drop cached binary probes (used by tests that swap fake binaries per case)."""
    with _availability_cache_lock:
        _availability_cache.clear()
    with _help_cache_lock:
        _help_cache.clear()


def _read_only_tmp_dir(request: DriverTurnRequest) -> Path | None:
    """Keep temp dirs outside the repository for read-only turns on the repo root."""
    if not request.read_only:
        return None
    ws = request.workspace_path.resolve()
    host = request.env_root.resolve()
    if ws != host and not ws.is_relative_to(host):
        return None
    safe_actor = "".join(
        c if c.isalnum() or c in "-_" else "-" for c in request.actor
    ) or "stage"
    if request.trace_path is not None:
        trace_parent = request.trace_path.resolve().parent
        if not trace_parent.is_relative_to(ws):
            return trace_parent / ".zcode_tmp" / safe_actor
    digest = hashlib.sha256(str(ws).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / "olympus-zcode-readonly-tmp" / f"{digest}-{safe_actor}"


def _write_isolated_config(home: Path) -> Path:
    """Create the private ``~/.zcode/cli/config.json`` with ``0600`` permissions."""
    cli_dir = home / ".zcode" / "cli"
    cli_dir.mkdir(parents=True, exist_ok=True)
    for directory in (home, home / ".zcode", cli_dir):
        with suppress(OSError):
            os.chmod(directory, 0o700)
    config_path = cli_dir / "config.json"
    payload = json.dumps(_ISOLATED_CONFIG, ensure_ascii=False, sort_keys=True) + "\n"
    fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
    with suppress(OSError):
        os.chmod(config_path, 0o600)
    return config_path


def _prepare_zcode_runtime(
    request: DriverTurnRequest,
) -> tuple[dict[str, str], Path | None, bool, tuple[str, ...]]:
    """Build isolated env, private home dir, ownership flag, and redaction secrets."""
    env = build_sandbox_env(
        request.workspace_path,
        host_root=request.env_root,
        tmp_dir=_read_only_tmp_dir(request),
        strip_olympus_home=request.strip_olympus_home,
    )
    secrets = _collect_redaction_secrets(env)
    for key in list(env):
        if _SECRET_ENV_RE.search(key) or key.upper().startswith("ZCODE_"):
            env.pop(key, None)
    env.pop("OLYMPUS_ZCODE_BIN", None)
    env["PWD"] = str(request.workspace_path.resolve())
    env.pop("OLDPWD", None)

    home: Path
    if request.session_dir is not None:
        request.session_dir.mkdir(parents=True, exist_ok=True)
        home = request.session_dir / "zcode_home"
        home.mkdir(mode=0o700, exist_ok=True)
        owns_home = False
    else:
        home = Path(tempfile.mkdtemp(prefix="olympus-zcode-home-"))
        with suppress(OSError):
            os.chmod(home, 0o700)
        owns_home = True

    _write_isolated_config(home)
    home_text = str(home.resolve())
    env["HOME"] = home_text
    env["USERPROFILE"] = home_text
    env["ZCODE_DATA_BASE_DIR"] = home_text
    env["ZCODE_STORAGE_DIR"] = str(home.resolve() / ".zcode")
    env["ZCODE_LOG_DIR"] = str(home.resolve() / ".zcode" / "cli" / "logs")
    env["ZCODE_SESSION_DB_PATH"] = str(
        home.resolve() / ".zcode" / "cli" / "db" / "db.sqlite"
    )
    env["XDG_CONFIG_HOME"] = str(home.resolve() / ".config")
    env["XDG_DATA_HOME"] = str(home.resolve() / ".local" / "share")
    env["XDG_STATE_HOME"] = str(home.resolve() / ".local" / "state")
    env["XDG_CACHE_HOME"] = str(home.resolve() / ".cache")
    return env, home, owns_home, secrets


def _safe_argv(command: list[str]) -> list[str]:
    """Redact prompts so on-disk traces stay compact and credential-free."""
    safe: list[str] = []
    redact_next: str | None = None
    for index, argument in enumerate(command):
        if index == 0:
            continue
        if redact_next is not None:
            if redact_next == "prompt":
                safe.append(f"<prompt: {len(argument)} chars>")
            else:
                safe.append(f"<{len(argument)} chars>")
            redact_next = None
        elif argument in _REDACT_VALUE_FLAGS:
            safe.append(argument)
            redact_next = "prompt" if argument in ("--prompt", "-p") else "value"
        else:
            safe.append(argument)
    return safe


class _TraceWriter:
    """Append-only JSONL trace guarded across stdout/stderr/cancel threads."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._handle: Any = None
        self._secrets: tuple[str, ...] = ()

    def set_secrets(self, secrets: tuple[str, ...]) -> None:
        with self._lock:
            self._secrets = secrets

    def append(self, entry: dict[str, Any]) -> None:
        if self._path is None:
            return
        with self._lock:
            safe_entry = _redact_value(entry, self._secrets)
            record = {"timestamp": utc_now().isoformat(), **safe_entry}
            if self._handle is None:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._handle = self._path.open("a", encoding="utf-8")
            self._handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            self._handle.flush()

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                with suppress(Exception):
                    self._handle.close()
                self._handle = None


_PendingTool = tuple[int, float, dict[str, Any], str]


def _parse_usage(usage: Mapping[str, Any]) -> tuple[int, int, int, int, int, int] | None:
    """Return ``(calls, input, output, cache_read, cache_write, reasoning)``.

    ZCode's ``ModelUsageSummary.inputTokens`` already includes cache read/write
    tokens, matching the Codex convention; Olympus stores cache buckets
    separately so ordinary input is derived by subtraction.
    """

    def pick(*names: str) -> Any:
        for name in names:
            if name in usage:
                return usage[name]
        return None

    input_total_raw = pick("inputTokens", "input_tokens", "input")
    output_raw = pick("outputTokens", "output_tokens", "output")
    cache_read_raw = pick("cacheReadTokens", "cache_read_tokens", "cacheRead")
    cache_write_raw = pick("cacheWriteTokens", "cache_write_tokens", "cacheWrite")
    reasoning_raw = pick(
        "reasoningTokens", "reasoning_tokens", "reasoning"
    )
    calls_raw = pick("modelRequestCount", "model_request_count", "calls")
    total_raw = pick("totalTokens", "total_tokens", "total")
    if not usage:
        return None
    input_total = _non_negative_int(input_total_raw)
    output = _non_negative_int(output_raw)
    cache_read = _non_negative_int(cache_read_raw)
    cache_write = _non_negative_int(cache_write_raw)
    reasoning = _non_negative_int(reasoning_raw)
    if input_total_raw is None and total_raw is not None:
        input_total = max(0, _non_negative_int(total_raw) - output)
    if input_total_raw is None and total_raw is None:
        input_total = cache_read + cache_write
    ordinary_input = max(0, input_total - cache_read - cache_write)
    calls = _non_negative_int(calls_raw) if calls_raw is not None else 1
    if calls == 0 and (ordinary_input or output or cache_read or cache_write or reasoning):
        calls = 1
    return calls, ordinary_input, output, cache_read, cache_write, reasoning


class _ZCodeTurn:
    """Single-turn lifecycle coordinator implementing ``ActiveTurnHandle``."""

    def __init__(
        self,
        *,
        request: DriverTurnRequest,
        binary: str,
        supports_stream_json: bool,
        store: RunStore | None,
        run_id: str | None,
        context_window: int | None,
        cancel_grace_seconds: float,
        term_grace_seconds: float,
        on_event: DriverEvent | None,
    ) -> None:
        self._request = request
        self._binary = binary
        self._supports_stream_json = supports_stream_json
        self._store = store
        self._run_id = run_id
        self._context_window = context_window
        self._cancel_grace_seconds = cancel_grace_seconds
        self._term_grace_seconds = term_grace_seconds
        self._emit_callback = on_event

        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._trace = _TraceWriter(request.trace_path)
        self._process: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._home_dir: Path | None = None
        self._owns_home = False
        self._redaction_secrets: tuple[str, ...] = ()

        self._cancel_requested = False
        self._max_steps_exceeded = False
        self._budget_exhausted_reason = ""
        self._last_error_message = ""
        self._last_stderr_line = ""
        self._returncode: int | None = None
        self._result_seen = False
        self._result_is_error = False
        self._result_response = ""
        self._result_usage: dict[str, Any] | None = None
        self._turn_completed_seen = False
        self._turn_failed = False
        self._turn_result_type = ""
        self._last_turn_response = ""
        self._last_turn_usage: dict[str, Any] | None = None
        self._session_id = ""
        self._captured_session_id = False

        self._turn_count = 0
        self._model_request_count = 0
        self._usage_calls = 0
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        self._total_cache_read_tokens = 0
        self._total_cache_write_tokens = 0
        self._total_reasoning_tokens = 0
        self._text_parts: list[str] = []
        self._pending_tools: dict[str, _PendingTool] = {}
        self._receipt_events: list[dict[str, Any]] = []
        self._anon_tool_seq = 0

    @property
    def _steps(self) -> int:
        return max(self._turn_count, self._model_request_count, self._usage_calls, 0)

    @property
    def supports_steer(self) -> bool:
        return False

    def steer(self, guidance: str, *, source: str) -> bool:
        return False

    def cancel(self, *, reason: str) -> None:
        with self._lock:
            if self._cancel_requested:
                return
            self._cancel_requested = True
            self._trace.append({"event": "agent.cancelled", "reason": reason})
        if self._closed.is_set():
            return
        self._signal_group(hard=False)
        if threading.current_thread() is self._reader:
            threading.Thread(
                target=self._escalate_cancel,
                name="zcode-cancel-escalation",
                daemon=True,
            ).start()
            return
        self._escalate_cancel()

    def execute(self, on_handle: Callable[[ActiveTurnHandle], None] | None = None) -> TurnOutcome:
        try:
            self._spawn()
            reader = threading.Thread(target=self._pump_stdout, name="zcode-stdout", daemon=True)
            stderr_reader = threading.Thread(
                target=self._pump_stderr, name="zcode-stderr", daemon=True
            )
            self._reader = reader
            self._stderr_reader = stderr_reader
            reader.start()
            stderr_reader.start()
            if on_handle is not None:
                on_handle(self)
            self._await_stdout_close()
        finally:
            self._reap()
            self._trace.close()

        self._finalize_usage()
        receipt = build_turn_receipt(
            turn_id=new_id("turn"),
            actor=self._request.actor,
            task_id=self._request.task_id,
            events=self._receipt_events,
        )
        completed, stop_reason, final_content = self._classify_outcome()
        self._persist_receipt(receipt)
        self._emit("receipt", receipt)
        return TurnOutcome(
            completed=completed,
            stop_reason=stop_reason,
            final_content=final_content,
            steps_taken=self._steps_taken(completed),
            total_input_tokens=self._total_input_tokens,
            total_output_tokens=self._total_output_tokens,
            total_cache_read_tokens=self._total_cache_read_tokens,
            total_cache_write_tokens=self._total_cache_write_tokens,
            total_reasoning_tokens=self._total_reasoning_tokens,
            receipt=receipt,
            driver_name="zcode",
            native_session_persisted=bool(
                self._request.session_dir is not None and self._captured_session_id
            ),
        )

    def _steps_taken(self, completed: bool) -> int:
        steps = self._steps
        if steps == 0 and completed:
            return 1
        return steps

    def _spawn(self) -> None:
        env, home, owns_home, secrets = _prepare_zcode_runtime(self._request)
        self._home_dir = home
        self._owns_home = owns_home
        self._redaction_secrets = secrets
        self._trace.set_secrets(secrets)
        command = self._build_command()
        if self._request.masked_host_paths:
            command = wrap_command_with_holdout_isolation(
                command,
                self._request.masked_host_paths,
            )
        self._trace.append({"event": "zcode.spawn", "argv": _safe_argv(command)})
        try:
            self._process = subprocess.Popen(
                command,
                cwd=self._request.workspace_path,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            raise ZCodeNotAvailableError(
                f"ZCodeDriver could not launch {self._binary!r}: {exc}. {_INSTALL_HINT}"
            ) from exc

    def _prompt_text(self) -> str:
        system_prompt = self._request.system_prompt.strip()
        if system_prompt:
            # Keep argv single-line so Windows command wrappers do not truncate it.
            return f"{system_prompt} {self._request.user_prompt}"
        return self._request.user_prompt

    def _build_command(self) -> list[str]:
        request = self._request
        mode = "plan" if (request.read_only or request.disable_tools) else "yolo"
        if request.disable_tools:
            disallowed = _DISABLED_TOOLS
        elif request.read_only:
            disallowed = _READ_ONLY_DISALLOWED_TOOLS
        else:
            disallowed = _HEADLESS_DISALLOWED_TOOLS
        command = [
            *_binary_command(self._binary),
            "--prompt",
            self._prompt_text(),
            "--cwd",
            str(request.workspace_path.resolve()),
            "--mode",
            mode,
            "--json",
        ]
        if self._supports_stream_json:
            command += ["--output-format", "stream-json"]
        command += ["--no-color", "--disallowed-tools", disallowed]
        saved_id = self._saved_session_id()
        if saved_id:
            command += ["--resume", saved_id]
        elif request.session_id and request.session_id.strip():
            command += ["--resume", request.session_id.strip()]
        return command

    def _saved_session_id(self) -> str:
        if self._request.session_dir is None:
            return ""
        path = self._request.session_dir / "session_id.txt"
        if not path.is_file():
            return ""
        with suppress(OSError):
            return path.read_text(encoding="utf-8").strip()
        return ""

    def _await_stdout_close(self) -> None:
        proc = self._process
        if proc is None:
            return
        while not self._closed.wait(0.05):
            if proc.poll() is not None:
                if self._closed.wait(0.5):
                    break
                self._signal_group(hard=True)
                self._closed.wait(2.0)
                break

    def _escalate_cancel(self) -> None:
        if self._closed.wait(self._term_grace_seconds):
            return
        self._signal_group(hard=True)
        self._closed.wait(self._cancel_grace_seconds)

    def _signal_group(self, *, hard: bool) -> None:
        proc = self._process
        if proc is None:
            return
        if os.name == "nt":
            # Windows has no process-group signal; kill the full tree directly.
            with suppress(OSError):
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            return
        sig = getattr(signal, "SIGKILL", signal.SIGTERM) if hard else signal.SIGTERM
        killpg = getattr(os, "killpg", None)
        if killpg is not None:
            try:
                killpg(proc.pid, sig)
                return
            except (ProcessLookupError, PermissionError):
                pass
        with suppress(ProcessLookupError, PermissionError):
            proc.send_signal(sig)

    def _reap(self) -> None:
        try:
            proc = self._process
            if proc is not None:
                if proc.poll() is None:
                    self._signal_group(hard=False)
                    with suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=self._term_grace_seconds)
                if proc.poll() is None:
                    self._signal_group(hard=True)
                    with suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=self._cancel_grace_seconds)
                self._signal_group(hard=True)
                self._returncode = proc.poll()
                if self._reader is not None:
                    self._reader.join(timeout=5.0)
                if self._stderr_reader is not None:
                    self._stderr_reader.join(timeout=2.0)
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        with suppress(OSError):
                            stream.close()
        finally:
            if self._home_dir is not None and self._owns_home:
                with suppress(OSError):
                    shutil.rmtree(self._home_dir, ignore_errors=True)
            self._home_dir = None

    def _pump_stderr(self) -> None:
        proc = self._process
        if proc is None or proc.stderr is None:
            return
        traced_lines = 0
        for raw_line in proc.stderr:
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            redacted = _redact_secrets(text, self._redaction_secrets)[:300]
            with self._lock:
                self._last_stderr_line = redacted
            if traced_lines < _MAX_STDERR_TRACE_LINES:
                self._trace.append({"event": "zcode.stderr", "line": redacted})
                traced_lines += 1

    def _pump_stdout(self) -> None:
        try:
            proc = self._process
            if proc is None or proc.stdout is None:
                return
            for raw_line in proc.stdout:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    self._trace.append(
                        {
                            "event": "zcode.non_json_stdout",
                            "line": _redact_secrets(line, self._redaction_secrets)[:240],
                        }
                    )
                    continue
                if isinstance(record, dict):
                    self._handle_record(record)
        finally:
            self._closed.set()

    def _handle_record(self, record: dict[str, Any]) -> None:
        with self._lock:
            stopped = (
                self._cancel_requested
                or bool(self._budget_exhausted_reason)
                or self._max_steps_exceeded
            )
        if stopped:
            return
        self._capture_session_id(record)
        raw_type = str(record.get("type") or "")
        event_type = _EVENT_TYPE_ALIASES.get(raw_type, raw_type)
        default_tool_kind = _TOOL_KIND_ALIASES.get(raw_type, "")
        if event_type == "result" or (
            event_type == "" and self._looks_like_result(record)
        ):
            self._on_result(record)
        elif event_type == "model.streaming":
            self._on_model_streaming(self._payload(record))
        elif event_type == "tool.updated":
            self._on_tool_updated(self._payload(record), default_kind=default_tool_kind)
        elif event_type == "turn.started":
            self._on_turn_started()
        elif event_type == "turn.completed":
            self._on_turn_completed(self._payload(record))
        elif event_type == "turn.failed":
            self._on_turn_failed(self._payload(record))
        elif event_type == "session.updated":
            self._on_session_updated(self._payload(record))
        elif event_type in ("session.created", "session.resumed"):
            self._trace.append({"event": "zcode.session", "type": event_type})
        else:
            if self._looks_like_result(record):
                self._on_result(record)

    @staticmethod
    def _payload(record: Mapping[str, Any]) -> dict[str, Any]:
        payload = record.get("payload")
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _looks_like_result(record: Mapping[str, Any]) -> bool:
        if "response" not in record:
            return False
        return any(
            key in record
            for key in ("sessionId", "usage", "projection", "eventCount", "traceId")
        )

    def _capture_session_id(self, record: Mapping[str, Any]) -> None:
        raw_sid = record.get("sessionId")
        if not isinstance(raw_sid, str) or not raw_sid.strip():
            return
        sid = raw_sid.strip()
        self._session_id = sid
        if self._request.session_dir is None:
            return
        with suppress(OSError):
            (self._request.session_dir / "session_id.txt").write_text(
                sid + "\n", encoding="utf-8"
            )
            self._captured_session_id = True

    def _on_turn_started(self) -> None:
        self._turn_count += 1
        self._trace.append({"event": "turn.started", "step": self._turn_count})
        max_steps = self._request.max_steps
        if max_steps is not None and self._turn_count > max_steps:
            with self._lock:
                self._max_steps_exceeded = True
            self.cancel(reason="max_steps_exceeded")

    def _on_model_streaming(self, payload: dict[str, Any]) -> None:
        kind = str(payload.get("kind") or "")
        if kind == "start":
            self._model_request_count += 1
            max_steps = self._request.max_steps
            if max_steps is not None and self._model_request_count > max_steps:
                with self._lock:
                    self._max_steps_exceeded = True
                self.cancel(reason="max_steps_exceeded")
                return
        if kind in ("text_delta", ""):
            delta = payload.get("delta")
            if not isinstance(delta, str):
                delta = payload.get("text")
            if isinstance(delta, str) and delta:
                text = _redact_secrets(delta, self._redaction_secrets)
                self._text_parts.append(text)
                self._trace.append({"event": "text_delta", "text": text})
                self._emit("text_delta", {"text": text, "replace": False})
        elif kind == "tool_call":
            self._start_tool_from_payload(payload)

    def _on_session_updated(self, payload: dict[str, Any]) -> None:
        usage = payload.get("usage")
        if isinstance(usage, dict) and (
            "stopReason" in payload or "content" in payload or "toolCallCount" in payload
        ):
            self._model_request_count += 1
            max_steps = self._request.max_steps
            if max_steps is not None and self._model_request_count > max_steps:
                with self._lock:
                    self._max_steps_exceeded = True
                self.cancel(reason="max_steps_exceeded")
                return
            content = payload.get("content")
            if isinstance(content, str) and content:
                self._last_turn_response = content

    def _on_turn_completed(self, payload: dict[str, Any]) -> None:
        self._turn_completed_seen = True
        result_type = _first_str(payload, "resultType", "result_type")
        if result_type:
            self._turn_result_type = result_type
        response = payload.get("response")
        if isinstance(response, str) and response:
            self._last_turn_response = response
        usage = payload.get("usage")
        if isinstance(usage, dict):
            self._last_turn_usage = usage
        if result_type == "cancelled":
            with self._lock:
                self._cancel_requested = True
        elif result_type.startswith("error"):
            self._turn_failed = True
            detail = _first_str(payload, "error", "message") or result_type
            with self._lock:
                self._last_error_message = _redact_secrets(
                    detail, self._redaction_secrets
                )[:300]

    def _on_turn_failed(self, payload: dict[str, Any]) -> None:
        self._turn_failed = True
        raw_error = payload.get("error")
        detail = _error_preview(raw_error)
        if not detail:
            detail = _first_str(payload, "message", "detail") or "turn failed"
        redacted = _redact_secrets(detail, self._redaction_secrets)[:300]
        with self._lock:
            self._last_error_message = redacted
        self._trace.append({"event": "zcode.turn_failed", "error": redacted})

    def _on_result(self, record: dict[str, Any]) -> None:
        self._result_seen = True
        subtype = str(record.get("subtype") or "")
        is_error = (
            bool(record.get("is_error"))
            or bool(record.get("error"))
            or subtype.startswith("error")
            or record.get("success") is False
        )
        response = record.get("response")
        if isinstance(response, str):
            self._result_response = response
        usage = record.get("usage")
        if isinstance(usage, dict):
            self._result_usage = usage
        if is_error:
            self._result_is_error = True
            detail = _error_preview(record.get("error"))
            if not detail:
                errors = record.get("errors")
                if isinstance(errors, list) and errors:
                    detail = str(errors[0])
            if not detail and isinstance(response, str):
                detail = response
            redacted = _redact_secrets(detail or subtype, self._redaction_secrets)[:300]
            with self._lock:
                self._last_error_message = redacted
            self._trace.append(
                {"event": "zcode.result_error", "subtype": subtype, "error": redacted}
            )

    def _start_tool_from_payload(self, payload: Mapping[str, Any]) -> None:
        tool = _first_str(payload, "toolName", "tool_name", "tool", "name") or "unknown"
        raw_args = payload.get("input", payload.get("arguments"))
        arguments: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
        call_id = _first_str(payload, "toolCallId", "tool_call_id", "id")
        if not call_id:
            self._anon_tool_seq += 1
            call_id = f"_anon_{self._anon_tool_seq}"
        step = self._steps or 1
        with self._lock:
            if call_id in self._pending_tools:
                return
            self._pending_tools[call_id] = (
                step,
                time.monotonic(),
                arguments,
                tool,
            )
        self._trace.append(
            {
                "event": "tool_call",
                "step": step,
                "tool": tool,
                "target": _short_target(arguments),
                "status": "ok",
            }
        )
        self._emit(
            "agent.tool_started",
            {
                "actor": self._request.actor,
                "task_id": self._request.task_id,
                "step": step,
                "tool": tool,
            },
        )

    def _on_tool_updated(self, payload: dict[str, Any], *, default_kind: str = "") -> None:
        kind = str(payload.get("kind") or default_kind)
        if kind in ("scheduled", "started"):
            self._start_tool_from_payload(payload)
            return
        if kind == "progress":
            return
        if kind not in ("result", "error"):
            return
        call_id = _first_str(payload, "toolCallId", "tool_call_id", "id")
        with self._lock:
            pending = self._pending_tools.pop(call_id, None)
        if pending is None and not call_id:
            # Results without IDs consume the oldest pending tool, if any.
            with self._lock:
                if self._pending_tools:
                    call_id = next(iter(self._pending_tools))
                    pending = self._pending_tools.pop(call_id)
        if pending is None:
            pending = (
                self._steps or 1,
                time.monotonic(),
                {},
                _first_str(payload, "toolName", "tool_name", "tool", "name") or "unknown",
            )
        step, started, arguments, tool = pending
        payload_tool = _first_str(payload, "toolName", "tool_name", "tool", "name")
        if payload_tool:
            tool = payload_tool
        duration_raw = payload.get("duration", payload.get("durationMs"))
        if isinstance(duration_raw, (int, float)) and not isinstance(duration_raw, bool):
            duration_ms = max(0, int(duration_raw))
        else:
            duration_ms = max(0, int((time.monotonic() - started) * 1000))
        is_error = kind == "error"
        output_raw = ""
        if kind == "error":
            output_raw = _error_preview(payload.get("error")) or _first_str(
                payload, "message", "detail", "output"
            )
        else:
            result = payload.get("result")
            if isinstance(result, dict):
                success = result.get("success")
                if success is False:
                    is_error = True
                content = result.get("content")
                if isinstance(content, str):
                    output_raw = content
                error_text = _error_preview(result.get("error"))
                if error_text:
                    output_raw = error_text or output_raw
                    is_error = True
            elif isinstance(result, str):
                output_raw = result
            else:
                output_raw = _first_str(payload, "output", "content")
        output_preview = _redact_secrets(output_raw, self._redaction_secrets)[:240]
        lowered = output_preview.lower()
        is_permission_denied = is_error and (
            lowered.startswith("permission denied")
            or "permission denied" in lowered
            or "requested permissions" in lowered
            or "haven't granted" in lowered
            or "not granted" in lowered
            or "no permission client configured" in lowered
        )
        error_signature = (
            content_hash({"tool": tool, "output": output_preview}) if is_error else ""
        )
        self._trace.append(
            {
                "event": "tool_end",
                "step": step,
                "tool": tool,
                "target": _short_target(arguments),
                "arguments": arguments,
                "status": "error" if is_error else "ok",
                "is_error": is_error,
                "duration_ms": duration_ms,
                "output": output_preview,
            }
        )
        if is_permission_denied:
            self._receipt_events.append({"kind": "pre_tool_blocked", "tool": tool})
        else:
            self._receipt_events.append(
                {
                    "kind": "tool_end",
                    "tool": tool,
                    "is_error": is_error,
                    "duration_ms": duration_ms,
                }
            )
        self._emit(
            "agent.tool_finished",
            {
                "actor": self._request.actor,
                "task_id": self._request.task_id,
                "step": step,
                "tool": tool,
                "status": "error" if is_error else "ok",
                "is_error": is_error,
                "duration_ms": duration_ms,
                "error_signature": error_signature,
            },
        )

    def _finalize_usage(self) -> None:
        usage = self._result_usage if self._result_usage is not None else self._last_turn_usage
        if not isinstance(usage, dict):
            return
        parsed = _parse_usage(usage)
        if parsed is None:
            return
        calls, input_tokens, output_tokens, cache_read, cache_write, reasoning = parsed
        self._usage_calls = calls
        self._total_input_tokens = input_tokens
        self._total_output_tokens = output_tokens
        self._total_cache_read_tokens = cache_read
        self._total_cache_write_tokens = cache_write
        self._total_reasoning_tokens = reasoning
        max_steps = self._request.max_steps
        if max_steps is not None and calls > max_steps and not self._max_steps_exceeded:
            with self._lock:
                self._max_steps_exceeded = True
        over_budget = self._settle_usage(
            calls,
            input_tokens,
            output_tokens,
            cache_read,
            cache_write,
            reasoning,
        )
        if over_budget and not self._budget_exhausted_reason:
            self._budget_exhausted_reason = (
                "budget_exhausted: ZCode exceeded configured token budget"
            )
        llm_payload = {
            "actor": self._request.actor,
            "task_id": self._request.task_id,
            "step": self._steps or 1,
            "calls": calls,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "reasoning_tokens": reasoning,
        }
        self._receipt_events.append({"kind": "llm", **llm_payload})
        self._trace.append(
            {
                "event": "llm",
                "step": llm_payload["step"],
                "calls": calls,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_tokens": cache_read,
                "cache_write_tokens": cache_write,
                "reasoning_tokens": reasoning,
            }
        )
        self._emit("llm", llm_payload)

    def _settle_usage(
        self,
        calls: int,
        input_tokens: int,
        output_tokens: int,
        cache_read: int,
        cache_write: int,
        reasoning: int,
    ) -> bool:
        if self._store is None or self._run_id is None or calls <= 0:
            return False
        over_budget = False
        for index in range(calls):
            try:
                exceeded = self._store.record_external_llm_usage(
                    self._run_id,
                    actor=self._request.actor,
                    purpose=f"zcode_turn_{index + 1}",
                    input_tokens=input_tokens if index == 0 else 0,
                    output_tokens=output_tokens if index == 0 else 0,
                    cache_read_tokens=cache_read if index == 0 else 0,
                    cache_write_tokens=cache_write if index == 0 else 0,
                    reasoning_tokens=reasoning if index == 0 else 0,
                )
            except Exception as exc:  # noqa: BLE001 - usage accounting must not kill the turn
                self._trace.append(
                    {"event": "usage.settle_error", "step": index + 1, "error": str(exc)[:300]}
                )
                return over_budget
            over_budget = over_budget or exceeded
        return over_budget

    def _final_content(self) -> str:
        raw = self._result_response or self._last_turn_response or "".join(self._text_parts)
        return _redact_secrets(raw, self._redaction_secrets)

    def _zcode_error_reason(self, detail: str = "") -> str:
        clean = (detail or self._last_error_message or self._last_stderr_line).strip()
        return f"zcode_error: {clean}" if clean else "zcode_error"

    def _classify_outcome(self) -> tuple[bool, str, str]:
        final_content = self._final_content()
        if self._budget_exhausted_reason:
            return False, self._budget_exhausted_reason, ""
        if self._max_steps_exceeded:
            return False, "max_steps_exceeded", final_content
        if self._cancel_requested:
            return False, "cancelled", ""
        if self._turn_result_type == "cancelled":
            return False, "cancelled", ""
        if self._turn_result_type == "error_max_turns":
            return False, "max_steps_exceeded", final_content
        if self._turn_result_type.startswith("error"):
            return False, self._zcode_error_reason(self._turn_result_type), ""
        if self._turn_failed:
            return False, self._zcode_error_reason(), ""
        if self._result_seen and self._result_is_error:
            return False, self._zcode_error_reason(), ""
        if self._returncode not in (0, None):
            return False, self._zcode_error_reason(), ""
        if not self._result_seen and not self._turn_completed_seen:
            return False, self._zcode_error_reason("missing result event"), ""
        return True, "final_response", final_content

    def _persist_receipt(self, receipt: dict[str, Any]) -> None:
        if self._store is None or self._run_id is None:
            return
        try:
            self._store.append_event(
                run_id=self._run_id,
                stage="orchestrate",
                event_type="turn.receipt",
                actor=self._request.actor,
                payload=receipt,
            )
        except Exception as exc:  # noqa: BLE001 - receipt persistence must not fail a turn
            self._trace.append({"event": "receipt.persist_error", "error": str(exc)[:300]})

    def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        if self._emit_callback is None:
            return
        try:
            self._emit_callback(kind, payload)
        except Exception as exc:  # noqa: BLE001 - observers must never abort a harness turn
            self._trace.append({"event": "observer.error", "kind": kind, "error": str(exc)[:300]})


class ZCodeDriver:
    """Run one ZCode turn inside the task workspace behind the ``AgentDriver`` seam."""

    name = "zcode"
    records_usage_internally = True

    def __init__(
        self,
        *,
        binary: str | None = None,
        store: RunStore | None = None,
        run_id: str | None = None,
        context_window: int | None = None,
        cancel_grace_seconds: float = 3.0,
        term_grace_seconds: float = 2.0,
    ) -> None:
        self._binary = _resolve_binary(binary)
        self._store = store
        self._run_id = run_id
        self._context_window = context_window
        self._cancel_grace_seconds = cancel_grace_seconds
        self._term_grace_seconds = term_grace_seconds

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: DriverEvent | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        supports_stream_json = _probe_structured_output(self._binary, _probe_env())
        turn = _ZCodeTurn(
            request=request,
            binary=self._binary,
            supports_stream_json=supports_stream_json,
            store=self._store,
            run_id=self._run_id,
            context_window=self._context_window,
            cancel_grace_seconds=self._cancel_grace_seconds,
            term_grace_seconds=self._term_grace_seconds,
            on_event=on_event,
        )
        return turn.execute(on_handle=on_handle)

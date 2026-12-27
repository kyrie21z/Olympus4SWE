"""Single-turn Google Antigravity CLI adapter (https://antigravity.google/docs/cli/headless/)."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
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
    ActiveTurnHandle,
    DriverEvent,
    DriverTurnRequest,
    TurnOutcome,
    format_prompt_with_images,
)
from olympus.harness.receipt import build_turn_receipt
from olympus.harness.worktree import SandboxHandle, snapshot_sandbox_state
from olympus.tools.aci import build_sandbox_env


class AntigravityNotAvailableError(RuntimeError):
    pass


@lru_cache(maxsize=32)
def _probe(path: str, mtime_ns: int, size: int) -> bool:
    result = run_probe_command([path, "--help"], timeout_seconds=10.0)
    if result.timed_out or result.error is not None:
        return False
    help_text = result.combined_output
    return result.returncode == 0 and all(
        flag in help_text
        for flag in (
            "--input-format",
            "--output-format",
            "--print-timeout",
            "--disable-slash-commands",
        )
    )


def _resolve(binary: str | None) -> str:
    path = resolve_cli_binary("agy", binary=binary, env_vars=("OLYMPUS_AGY_BIN",))
    if path:
        try:
            resolved = Path(path).resolve()
            stat = resolved.stat()
            if _probe(str(resolved), stat.st_mtime_ns, stat.st_size):
                return str(resolved)
        except OSError as exc:
            raise AntigravityNotAvailableError("agy probe failed") from exc
    raise AntigravityNotAvailableError("Install a compatible agy CLI or set OLYMPUS_AGY_BIN")


def antigravity_available(*, binary: str | None = None) -> bool:
    try:
        _resolve(binary)
    except AntigravityNotAvailableError:
        return False
    return True


class _Handle:
    supports_steer = False

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self.process = process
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
                # A buffered usage or protocol error still invalidates the result.
                if not only_running:
                    self.reason = reason
                return
            self.reason = reason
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


_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "reasoning_tokens")
_SAFE_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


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


class AntigravityDriver:
    name = "antigravity"
    records_usage_internally = True
    supports_read_only = False
    supports_disable_tools = False
    supports_mcp_servers = False

    def __init__(
        self,
        *,
        binary: str | None = None,
        store: RunStore | None = None,
        run_id: str | None = None,
        print_timeout: float = 600,
    ) -> None:
        if not 0 < print_timeout < float("inf"):
            raise ValueError("print_timeout must be positive and finite")
        self.binary = binary
        self.store = store
        self.run_id = run_id
        self.timeout = print_timeout

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: DriverEvent | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        turn = _Turn(self, request, on_event)
        # Print mode has no enforceable read-only or no-tools switch.
        if request.read_only or request.disable_tools or request.masked_host_paths:
            return turn.finish("unsupported_isolation")
        if self.store and self.run_id:
            run = self.store.get_run(self.run_id)
            if not run["budget_ledger"].can_reserve(run["budget_policy"]):
                return turn.finish("budget_exhausted: antigravity")
        # Google's headless "Stream prompts from stdin" mode uses a user event, not -p.
        # https://antigravity.google/docs/cli/headless/
        command = [
            _resolve(self.binary),
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--print-timeout",
            f"{self.timeout:g}s",
        ]
        if request.model:
            command.extend(["--model", request.model])
        conversation_id = _resolve_conversation_arg(request)
        if conversation_id:
            command.extend(["--conversation", conversation_id])
        user_prompt = format_prompt_with_images(request.user_prompt, request.images)
        prompt = "\n\n".join(filter(None, (request.system_prompt, user_prompt)))
        sandbox = SandboxHandle(request.env_root, request.workspace_path, None, False)
        baseline = snapshot_sandbox_state(sandbox)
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
                self.timeout, handle.stop, args=("timeout",), kwargs={"only_running": True}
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
            reason = f"antigravity_error: exit {proc.returncode}, no successful result"
        if reason.startswith("antigravity_error") and turn.diagnostic:
            reason += ": " + turn.clean(turn.diagnostic).strip()[:500]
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
        self.env = build_cli_subprocess_env(
            build_sandbox_env(
                request.workspace_path,
                host_root=request.env_root,
                strip_olympus_home=request.strip_olympus_home,
            )
        )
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
        # Drain even after the preview fills so the child cannot block on a full pipe.
        limit = 500 + max(map(len, self.secrets), default=0)
        while chunk := stream.read(4096):
            if len(self.diagnostic) < limit:
                self.diagnostic += chunk[: limit - len(self.diagnostic)]

    def clean(self, value: Any) -> str:
        text = str(value)
        for secret in self.secrets:
            text = text.replace(secret, "[REDACTED]")
        return text

    def emit(self, kind: str, payload: dict[str, Any], **trace: Any) -> None:
        if self.request.trace_path:
            path = self.request.trace_path
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"event": kind, **payload, **trace}) + "\n")
        if self.callback:
            with suppress(Exception):
                self.callback(kind, payload)

    def account(self, data: dict[str, Any], handle: _Handle, *, final: bool) -> None:
        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            raise ValueError
        tokens = {}
        for field in _FIELDS:
            key = "thinking_tokens" if field == "reasoning_tokens" else field
            count = int(usage.get(key, 0))
            # agy includes cache hits in input. Olympus sums them separately.
            if field == "input_tokens":
                count -= max(0, int(usage.get("cache_read_tokens", 0)))
            tokens[field] = max(0, count - (self.totals[field] if final else 0))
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
                run_id, actor=self.request.actor, purpose=f"antigravity_step_{self.calls}", **tokens
            )
        ):
            handle.stop("budget_exhausted: antigravity")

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
            if not self.success:
                self.error = "antigravity_error: " + self.clean(data.get("error") or "failed")[:500]
            self.steps = max(self.steps, int(data.get("num_turns") or int(self.success)))
            self.account(data, handle, final=True)
            if self.request.max_steps and self.steps > self.request.max_steps:
                handle.stop("max_steps_exceeded")
            if data.get("response") is not None:
                self.content = self.clean(data["response"])
            return
        self._record_conversation_id(record.get("conversation_id"))
        self._record_conversation_id(data.get("conversation_id"))
        index = int(data["step_index"]) if "step_index" in data else -1
        if index < 0 or index in self.done:
            return
        kind = data.get("step_type")
        done = data.get("state") in ("DONE", "ERROR", "FAILED")
        if done:
            self.done.add(index)
            self.account(data, handle, final=False)
        if kind == "agent_response":
            if index not in self.started:
                self.started.add(index)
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
                failed = bool(info.get("error") or data.get("error") or data["state"] != "DONE")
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
            total_reasoning_tokens=self.totals["reasoning_tokens"],
            receipt=receipt,
            driver_name=self.driver.name,
            session_id=self.session_id,
            native_session_persisted=native_persisted,
        )

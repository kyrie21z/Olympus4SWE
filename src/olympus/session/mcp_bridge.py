"""Shared ephemeral localhost Streamable-HTTP MCP bridge and stdio JSON-RPC proxy.

This module provides the transport-only foundation shared by Zeus and Hermes
control-plane MCP bridges without importing web/CLI frameworks (Invariant 4):
1. ``LocalMcpBridge``: an ephemeral per-turn localhost HTTP server
   (``127.0.0.1:0``) authenticated with a random 256-bit Bearer token, serving
   JSON-RPC 2.0 MCP methods on ``POST /mcp`` (``initialize``, ``ping``,
   ``tools/list``, ``tools/call``, ``notifications/*``), health checks on
   ``GET /health``, and clean session termination on ``DELETE /mcp``.
2. ``python -m olympus.session.mcp_bridge``: a line-delimited stdio-to-HTTP
   JSON-RPC proxy so external Agent Harnesses preferring stdio MCP can attach
   to the exact same ephemeral turn server.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol, Self

from olympus.providers.types import ChatMessage, ToolSpec

MCP_PROTOCOL_VERSION = "2025-03-26"
DEFAULT_STDIO_PROXY_TIMEOUT_SECONDS = 330


class ToolkitLike(Protocol):
    """Minimal toolkit protocol satisfied by ``ZeusToolkit`` and ``HermesToolkit``."""

    def tool_specs(self) -> Sequence[ToolSpec]: ...

    def execute(self, name: str, arguments: Mapping[str, Any]) -> str: ...


def spec_to_mcp_tool(spec: ToolSpec) -> dict[str, Any]:
    """Convert an Olympus ``ToolSpec`` to an MCP ``tools/list`` tool descriptor."""
    return {
        "name": spec.name,
        "description": spec.description,
        "inputSchema": dict(spec.parameters),
    }


def _infer_tool_output_error(output: str) -> bool:
    """Best-effort JSON ``{"ok": false}`` error detection for MCP ``isError``."""
    stripped = output.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                return True
        except json.JSONDecodeError:
            pass
    return False


class LocalMcpBridge:
    """Ephemeral authenticated localhost Streamable-HTTP MCP server for one turn."""

    def __init__(
        self,
        *,
        server_name: str,
        server_version: str = "1.0.0",
        thread_name: str = "olympus-local-mcp",
        max_body_bytes: int = 4 * 1024 * 1024,
    ) -> None:
        self._server_name = server_name
        self._server_version = server_version
        self._thread_name = thread_name
        self._max_body_bytes = max(1024, int(max_body_bytes))
        self._token = secrets.token_urlsafe(32)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def token(self) -> str:
        return self._token

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError(f"{type(self).__name__} has not been started.")
        host_raw, port = self._server.server_address[:2]
        host = (
            host_raw.decode("utf-8")
            if isinstance(host_raw, (bytes, bytearray))
            else str(host_raw)
        )
        return f"http://{host}:{int(port)}"

    @property
    def mcp_url(self) -> str:
        return f"{self.base_url}/mcp"

    def start(self) -> Self:
        if self._server is not None:
            return self
        bridge = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _is_authorized(self) -> bool:
                auth = str(self.headers.get("Authorization") or "").strip()
                expected = f"Bearer {bridge._token}"
                return secrets.compare_digest(auth, expected)

            def _send_json(self, status: int, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_empty(self, status: int) -> None:
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _read_json_body(self) -> tuple[Any | None, str | None]:
                raw_len = self.headers.get("Content-Length")
                try:
                    length = int(raw_len or "0")
                except ValueError:
                    return None, "Invalid Content-Length header."
                if length <= 0:
                    return {}, None
                if length > bridge._max_body_bytes:
                    return None, "Request body exceeds 4 MiB limit."
                raw = self.rfile.read(length)
                try:
                    return json.loads(raw.decode("utf-8")), None
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    return None, f"Invalid JSON payload: {exc}"

            def do_GET(self) -> None:  # noqa: N802
                if not self._is_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                    return
                if self.path == "/health":
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    return
                self._send_empty(HTTPStatus.METHOD_NOT_ALLOWED)

            def do_DELETE(self) -> None:  # noqa: N802
                if not self._is_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                    return
                self._send_empty(HTTPStatus.OK)

            def do_POST(self) -> None:  # noqa: N802
                if not self._is_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                    return
                payload, err = self._read_json_body()
                if err is not None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": err})
                    return

                if self.path == "/mcp":
                    response = bridge._handle_mcp_rpc(payload)
                    if response is None:
                        self._send_empty(HTTPStatus.ACCEPTED)
                    else:
                        self._send_json(HTTPStatus.OK, response)
                    return

                extra = bridge._handle_extra_post(self.path, payload)
                if extra is not None:
                    status, body = extra
                    self._send_json(status, body)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown path {self.path}"})

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
            name=self._thread_name,
        )
        self._thread.start()
        return self

    def close(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            server.shutdown()
            server.server_close()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ---- Subclass extension hooks ------------------------------------------

    def _handle_extra_post(self, path: str, payload: Any) -> tuple[int, Any] | None:
        del path, payload
        return None

    def _list_mcp_tools(self) -> list[dict[str, Any]]:
        return []

    def _execute_mcp_tool(self, tool_name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        del arguments
        return (
            json.dumps(
                {"ok": False, "error": f"Unknown MCP tool '{tool_name}'."},
                ensure_ascii=False,
            ),
            True,
        )

    # ---- MCP JSON-RPC 2.0 handling -----------------------------------------

    def _handle_mcp_rpc(self, payload: Any) -> dict[str, Any] | None:
        if not isinstance(payload, dict):
            return self._rpc_error(None, -32600, "Invalid Request: expected JSON object.")
        req_id = payload.get("id")
        method = str(payload.get("method") or "").strip()
        raw_params = payload.get("params")
        params: dict[str, Any] = dict(raw_params) if isinstance(raw_params, Mapping) else {}

        # Notifications have no id and expect HTTP 202 with no body.
        if req_id is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_version = str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": client_version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": self._server_name,
                        "version": self._server_version,
                    },
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self._list_mcp_tools()},
            }

        if method == "tools/call":
            tool_name = str(params.get("name") or "").strip()
            raw_args = params.get("arguments")
            arguments = dict(raw_args) if isinstance(raw_args, Mapping) else {}
            if not tool_name:
                return self._rpc_error(req_id, -32602, "tools/call requires non-empty 'name'.")
            result_text, is_error = self._execute_mcp_tool(tool_name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": result_text}],
                    "isError": is_error,
                },
            }

        return self._rpc_error(req_id, -32601, f"Method not found: {method}")

    @staticmethod
    def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }


def run_stdio_mcp_proxy(
    *,
    url_env: str = "OLYMPUS_MCP_URL",
    token_env: str = "OLYMPUS_MCP_TOKEN",
    fallback_url_envs: Sequence[str] = ("OLYMPUS_HERMES_MCP_URL", "OLYMPUS_ZEUS_MCP_URL"),
    fallback_token_envs: Sequence[str] = ("OLYMPUS_HERMES_MCP_TOKEN", "OLYMPUS_ZEUS_MCP_TOKEN"),
    timeout_seconds: float = DEFAULT_STDIO_PROXY_TIMEOUT_SECONDS,
) -> int:
    """Line-delimited JSON-RPC stdio proxy forwarding to a local Olympus MCP bridge."""
    url = (os.environ.get(url_env) or "").strip()
    if not url:
        for env_name in fallback_url_envs:
            url = (os.environ.get(env_name) or "").strip()
            if url:
                break
    token = (os.environ.get(token_env) or "").strip()
    if not token:
        for env_name in fallback_token_envs:
            token = (os.environ.get(env_name) or "").strip()
            if token:
                break
    if not url or not token:
        sys.stderr.write(
            f"{url_env} and {token_env} must be set for stdio MCP proxy.\n"
        )
        return 2

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req = urllib.request.Request(
            url,
            data=line.encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                body = resp.read().decode("utf-8").strip()
                if body:
                    sys.stdout.write(body + "\n")
                    sys.stdout.flush()
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(line)
                req_id = parsed.get("id") if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                req_id = None
            if req_id is not None:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": f"HTTP {exc.code}: {err_body[:240]}"},
                }
                sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        except Exception as exc:  # noqa: BLE001
            try:
                parsed = json.loads(line)
                req_id = parsed.get("id") if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                req_id = None
            if req_id is not None:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": f"MCP proxy error: {exc}"},
                }
                sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    return 0


# ---- Native CLI session persistence & transient-error primitives ------------

NATIVE_SESSION_META_FILE = ".session_meta.json"

TRANSIENT_HTTP_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504, 529})

PERMANENT_PROVIDER_ERROR_MARKERS: tuple[str, ...] = (
    "api key",
    "invalid_api_key",
    "unauthorized",
    "forbidden",
    "authentication",
    "invalid tool-call payload",
    "invalid_request_error",
    "invalid argument",
)
_PERMANENT_HTTP_CODE_RE = re.compile(r"(?<!:)\b(?:401|403)\b")

TRANSIENT_PROVIDER_ERROR_MARKERS: tuple[str, ...] = (
    "interaction ended with status failed",
    "overloaded",
    "rate limit",
    "temporarily unavailable",
    "connection reset",
    "connection closed",
    "unexpected eof",
    "bad gateway",
    "service unavailable",
)
_TRANSIENT_HTTP_CODE_RE = re.compile(r"(?<!:)\b(?:429|502|503|504|529)\b")
_TRANSIENT_EOF_RE = re.compile(r"\beof\b")


def is_permanent_provider_failure(reason_text: str) -> bool:
    """Return True for permanent failures (auth/budget/scope) that must not wipe session cache."""
    lowered = (reason_text or "").strip().lower()
    if not lowered:
        return False
    return (
        any(marker in lowered for marker in PERMANENT_PROVIDER_ERROR_MARKERS)
        or bool(_PERMANENT_HTTP_CODE_RE.search(lowered))
        or "budget_exhausted" in lowered
        or "write_scope_violation" in lowered
        or "unsupported_isolation" in lowered
    )


def is_transient_provider_error(exc: BaseException) -> bool:
    """Detect transient upstream transport/provider failures across __cause__ and __context__."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    messages: list[str] = []
    status_codes: list[int] = []
    has_typed_transient = False
    while pending:
        cur = pending.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        cls_name = type(cur).__name__.lower()
        if isinstance(cur, (TimeoutError, EOFError)) or "timeout" in cls_name:
            has_typed_transient = True
        status_code = getattr(cur, "status_code", None)
        if isinstance(status_code, int) and not isinstance(status_code, bool):
            status_codes.append(status_code)
        messages.append(str(cur).lower())
        if cur.__context__ is not None:
            pending.append(cur.__context__)
        if cur.__cause__ is not None:
            pending.append(cur.__cause__)

    if has_typed_transient:
        return True

    for status_code in status_codes:
        if status_code in TRANSIENT_HTTP_STATUS_CODES:
            return True
        if 400 <= status_code < 500:
            return False

    if any(
        any(marker in msg for marker in PERMANENT_PROVIDER_ERROR_MARKERS)
        or bool(_PERMANENT_HTTP_CODE_RE.search(msg))
        for msg in messages
    ):
        return False

    return any(
        any(marker in msg for marker in TRANSIENT_PROVIDER_ERROR_MARKERS)
        or bool(_TRANSIENT_HTTP_CODE_RE.search(msg))
        or bool(_TRANSIENT_EOF_RE.search(msg))
        or "timed out" in msg
        or "timeout" in msg
        for msg in messages
    )


def is_transient_stop_reason(stop_reason: str) -> bool:
    """Return True when a non-completed driver ``stop_reason`` indicates a transient failure."""
    lowered = (stop_reason or "").strip().lower()
    if not lowered or is_permanent_provider_failure(lowered):
        return False
    return (
        any(marker in lowered for marker in TRANSIENT_PROVIDER_ERROR_MARKERS)
        or bool(_TRANSIENT_HTTP_CODE_RE.search(lowered))
        or bool(_TRANSIENT_EOF_RE.search(lowered))
        or "timed out" in lowered
        or "timeout" in lowered
    )


def sleep_transient_retry(attempt: int) -> None:
    """Sleep briefly with bounded linear backoff before a transient provider retry."""
    time.sleep(min(2.0 * max(1, attempt), 4.0))


@dataclass(frozen=True)
class NativeSessionKey:
    """Deterministic identity & filesystem layout for a persistent native CLI session."""

    thread_id: str
    generation: int
    driver_name: str
    model: str
    pi_provider: str
    session_dir: Path
    session_id: str


def sanitize_session_segment(raw: str | None, *, default: str, max_len: int = 64) -> str:
    cleaned = "".join(
        ch if ch.isalnum() or ch in ("_", "-") else "_"
        for ch in str(raw or "").strip().lower()
    ).strip("_-")
    return cleaned[:max_len] or default


def resolve_native_session_key(
    *,
    base_root: Path,
    thread_id: str,
    generation: int,
    driver_name: str,
    model: str | None,
    pi_provider: str | None,
) -> NativeSessionKey:
    """Build a deterministic session directory and ID scoped by thread/gen/driver/model/provider."""
    thread_seg = sanitize_session_segment(thread_id, default="thread", max_len=64)
    driver_seg = sanitize_session_segment(driver_name, default="external", max_len=32)
    model_raw = str(model or "default").strip() or "default"
    model_seg = sanitize_session_segment(model_raw, default="default", max_len=40)
    pi_prov_raw = str(pi_provider or "").strip()
    key_digest = hashlib.sha256(
        json.dumps(
            [thread_id, int(generation), driver_name, pi_prov_raw, model_raw],
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()[:12]
    session_dir = (
        base_root
        / thread_seg
        / f"g{int(generation)}"
        / driver_seg
        / f"{model_seg}-{key_digest}"
    )
    session_id = f"{thread_seg}-g{int(generation)}-{driver_seg}-{key_digest}"
    return NativeSessionKey(
        thread_id=thread_id,
        generation=int(generation),
        driver_name=driver_name,
        model=model_raw,
        pi_provider=pi_prov_raw,
        session_dir=session_dir,
        session_id=session_id,
    )


def session_artifacts_healthy(session_dir: Path, *, driver_name: str) -> bool:
    """Detect obvious corruption in cached native CLI session files."""
    if not session_dir.is_dir():
        return False
    jsonl_files = sorted(session_dir.rglob("*.jsonl"))
    for jf in jsonl_files:
        try:
            raw = jf.read_text(encoding="utf-8")
        except OSError:
            return False
        non_empty_lines = [line for line in raw.splitlines() if line.strip()]
        if not non_empty_lines:
            return False
        for line in non_empty_lines:
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                return False
            if not isinstance(parsed, dict):
                return False
    if driver_name == "pi" and not jsonl_files:
        return False
    sid_file = session_dir / "session_id.txt"
    if sid_file.exists():
        try:
            if not sid_file.read_text(encoding="utf-8").strip():
                return False
        except OSError:
            return False
    return True


def validate_or_reset_native_session(
    key: NativeSessionKey,
    *,
    meta_filename: str = NATIVE_SESSION_META_FILE,
) -> bool:
    """Return True if ``key.session_dir`` is a valid warm cache; wipe and return False otherwise."""
    session_dir = key.session_dir
    meta_file = session_dir / meta_filename
    if not meta_file.is_file():
        if session_dir.exists():
            shutil.rmtree(session_dir, ignore_errors=True)
        return False
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        shutil.rmtree(session_dir, ignore_errors=True)
        return False
    expected = {
        "thread_id": key.thread_id,
        "generation": key.generation,
        "driver_name": key.driver_name,
        "model": key.model,
        "pi_provider": key.pi_provider,
    }
    if (
        not isinstance(meta, dict)
        or meta.get("ready") is not True
        or any(meta.get(k) != v for k, v in expected.items())
        or not session_artifacts_healthy(session_dir, driver_name=key.driver_name)
    ):
        shutil.rmtree(session_dir, ignore_errors=True)
        return False
    return True


def write_native_session_meta(
    key: NativeSessionKey,
    *,
    persisted_session_id: str | None = None,
    meta_filename: str = NATIVE_SESSION_META_FILE,
) -> None:
    """Atomically write ``.session_meta.json`` marking a native CLI session directory warm."""
    meta = {
        "ready": True,
        "thread_id": key.thread_id,
        "generation": key.generation,
        "driver_name": key.driver_name,
        "model": key.model,
        "pi_provider": key.pi_provider,
        "session_id": persisted_session_id or key.session_id,
    }
    with contextlib.suppress(OSError):
        key.session_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = key.session_dir / f"{meta_filename}.tmp"
        tmp_path.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp_path.replace(key.session_dir / meta_filename)


def render_cold_start_history_prompt(
    initial_messages: Sequence[ChatMessage],
    *,
    fallback: str,
) -> str:
    """Render SQLite-backed conversation history for cold-start or rebuilt CLI sessions."""
    parts: list[str] = []
    for msg in initial_messages:
        if msg.role == "system":
            continue
        if msg.role == "user":
            parts.append(f"[USER]\n{msg.content}")
        elif msg.role == "assistant":
            parts.append(f"[ASSISTANT]\n{msg.content}")
    return "\n\n".join(parts) if parts else fallback


__all__ = [
    "DEFAULT_STDIO_PROXY_TIMEOUT_SECONDS",
    "LocalMcpBridge",
    "MCP_PROTOCOL_VERSION",
    "NATIVE_SESSION_META_FILE",
    "NativeSessionKey",
    "PERMANENT_PROVIDER_ERROR_MARKERS",
    "TRANSIENT_HTTP_STATUS_CODES",
    "TRANSIENT_PROVIDER_ERROR_MARKERS",
    "ToolkitLike",
    "_infer_tool_output_error",
    "is_permanent_provider_failure",
    "is_transient_provider_error",
    "is_transient_stop_reason",
    "render_cold_start_history_prompt",
    "resolve_native_session_key",
    "run_stdio_mcp_proxy",
    "sanitize_session_segment",
    "session_artifacts_healthy",
    "sleep_transient_retry",
    "spec_to_mcp_tool",
    "validate_or_reset_native_session",
    "write_native_session_meta",
]


if __name__ == "__main__":
    raise SystemExit(run_stdio_mcp_proxy())

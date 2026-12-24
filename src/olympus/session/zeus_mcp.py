"""Standard MCP bridge for exposing Zeus control-plane tools and user confirmation cards.

This module serves two roles without importing web/CLI frameworks (Invariant 4):
1. ``ZeusMcpBridge``: an ephemeral per-turn localhost Streamable-HTTP MCP server
   (JSON-RPC 2.0 on ``POST /mcp`` with a random 256-bit Bearer token) exposing
   Zeus's 11 control-plane tools plus the blocking ``request_user_confirmation``
   card tool, alongside deterministic ``/policy/check`` and ``/policy/redact``
   endpoints for external driver guards.
2. ``python -m olympus.session.zeus_mcp``: a tiny stdio-to-HTTP JSON-RPC proxy so
   external Agent Harnesses preferring stdio MCP can attach to the exact same
   ephemeral turn server.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol

from olympus.core.contracts import DelegationRecord, new_id
from olympus.core.global_contracts import (
    DEFAULT_HOST_EXEC_APPROVAL_TTL_SECONDS,
    HOST_EXEC_APPROVAL_PAUSE_KIND,
    EscalationPacket,
    build_host_exec_approval_options,
)
from olympus.core.global_store import GlobalStore
from olympus.core.host_exec_policy import (
    HostExecVerdict,
    classify_host_tool_call,
    redact_secrets,
)
from olympus.providers.types import ToolSpec

MCP_PROTOCOL_VERSION = "2025-03-26"
REQUEST_USER_CONFIRMATION_TOOL = "request_user_confirmation"


class ZeusToolkitLike(Protocol):
    """Minimal protocol satisfied by ``ZeusToolkit``."""

    def tool_specs(self) -> Sequence[ToolSpec]: ...

    def execute(self, name: str, arguments: Mapping[str, Any]) -> str: ...


@dataclass
class PendingHostApproval:
    """In-flight confirmation waiter blocked inside an MCP tool call."""

    escalation_id: str
    delegation_id: str
    action_hash: str
    tool_name: str
    arguments: dict[str, Any]
    cwd: str
    event: threading.Event = field(default_factory=threading.Event)
    approved: bool = False
    ruling_message: str = ""
    cancelled: bool = False


@dataclass(frozen=True)
class ApprovalWaitResult:
    """Outcome returned by ``HostApprovalBroker.wait``."""

    approved: bool
    ruling_message: str
    timed_out: bool
    cancelled: bool


class HostApprovalBroker:
    """Process-local thread-safe coordinator bridging blocking MCP cards to user rulings."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiters: dict[str, PendingHostApproval] = {}

    def register(self, pending: PendingHostApproval) -> PendingHostApproval:
        with self._lock:
            self._waiters[pending.escalation_id] = pending
        return pending

    def wait(
        self,
        escalation_id: str,
        *,
        timeout_seconds: float,
    ) -> ApprovalWaitResult:
        """Block until resolved, cancelled, or timed out."""
        with self._lock:
            pending = self._waiters.get(escalation_id)
        if pending is None:
            return ApprovalWaitResult(
                approved=False,
                ruling_message="Approval waiter not found.",
                timed_out=True,
                cancelled=False,
            )
        signaled = pending.event.wait(timeout=max(0.1, float(timeout_seconds)))
        with self._lock:
            self._waiters.pop(escalation_id, None)
        if not signaled:
            return ApprovalWaitResult(
                approved=False,
                ruling_message="Confirmation timed out (fail-closed).",
                timed_out=True,
                cancelled=False,
            )
        if pending.cancelled:
            return ApprovalWaitResult(
                approved=False,
                ruling_message=pending.ruling_message or "Confirmation cancelled.",
                timed_out=False,
                cancelled=True,
            )
        return ApprovalWaitResult(
            approved=pending.approved,
            ruling_message=pending.ruling_message,
            timed_out=False,
            cancelled=False,
        )

    def resolve(
        self,
        escalation_id: str,
        *,
        approved: bool,
        ruling_message: str = "",
    ) -> bool:
        """Wake a waiting MCP confirmation call; returns False if no live waiter exists."""
        with self._lock:
            pending = self._waiters.get(escalation_id)
            if pending is None:
                return False
            pending.approved = approved
            pending.ruling_message = ruling_message
            pending.event.set()
            return True

    def cancel(self, escalation_id: str, *, reason: str = "Turn ended.") -> None:
        with self._lock:
            pending = self._waiters.pop(escalation_id, None)
            if pending is not None:
                pending.approved = False
                pending.cancelled = True
                pending.ruling_message = reason
                pending.event.set()

    def cancel_many(self, escalation_ids: Sequence[str], *, reason: str = "Turn ended.") -> None:
        for esc_id in escalation_ids:
            self.cancel(esc_id, reason=reason)


_GLOBAL_HOST_APPROVAL_BROKER = HostApprovalBroker()


def get_host_approval_broker() -> HostApprovalBroker:
    """Return the process-wide ``HostApprovalBroker`` shared by Zeus MCP & Web/CLI resolvers."""
    return _GLOBAL_HOST_APPROVAL_BROKER


def _confirmation_tool_spec() -> dict[str, Any]:
    return {
        "name": REQUEST_USER_CONFIRMATION_TOOL,
        "description": (
            "Pop an interactive confirmation card for the user and block until they "
            "approve or reject a high-risk host action (such as `rm -rf`, database "
            "DROP/TRUNCATE, `git push --force`, `sudo`/`systemctl`, reading private keys, "
            "or overwriting sensitive credential/system files). When approved, returns "
            "`approved=true` and unlocks that exact action hash once so you can proceed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action_summary": {
                    "type": "string",
                    "description": "Concise human-readable description of the requested action.",
                },
                "risk_reason": {
                    "type": "string",
                    "description": "Why this action is potentially destructive or sensitive.",
                },
                "action_hash": {
                    "type": "string",
                    "description": (
                        "Optional exact action_hash returned by Olympus host guard when "
                        "a native tool call was blocked; binds confirmation to that exact payload."
                    ),
                },
                "tool_name": {
                    "type": "string",
                    "description": "Host tool to authorize (bash, write, edit, read, grep).",
                    "default": "bash",
                },
                "command": {
                    "type": "string",
                    "description": "Exact shell command when tool_name is bash.",
                },
                "path": {
                    "type": "string",
                    "description": "Exact file path when tool_name is read/write/edit.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Working directory for resolving the action.",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 5,
                    "maximum": DEFAULT_HOST_EXEC_APPROVAL_TTL_SECONDS,
                    "description": "Seconds to wait for user confirmation before failing closed.",
                },
            },
            "required": ["action_summary", "risk_reason"],
            "additionalProperties": False,
        },
    }


def _spec_to_mcp_tool(spec: ToolSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "description": spec.description,
        "inputSchema": dict(spec.parameters),
    }


class ZeusMcpBridge:
    """Ephemeral authenticated localhost Streamable-HTTP MCP server for one Zeus turn."""

    def __init__(
        self,
        *,
        toolkit: ZeusToolkitLike,
        store: GlobalStore,
        zeus_thread_id: str,
        user_message_id: str | None,
        olympus_home: Path,
        active_project_id: str | None = None,
        default_cwd: Path | None = None,
        broker: HostApprovalBroker | None = None,
        approval_timeout_seconds: int = DEFAULT_HOST_EXEC_APPROVAL_TTL_SECONDS,
        on_tool_call: Callable[[str, dict[str, Any], str], None] | None = None,
    ) -> None:
        self._toolkit = toolkit
        self._store = store
        self._zeus_thread_id = zeus_thread_id
        self._user_message_id = user_message_id
        self._olympus_home = olympus_home.expanduser().resolve()
        self._active_project_id = active_project_id
        self._default_cwd = (default_cwd or Path.cwd()).expanduser().resolve()
        self._broker = broker or get_host_approval_broker()
        self._approval_timeout_seconds = max(
            5, min(int(approval_timeout_seconds), DEFAULT_HOST_EXEC_APPROVAL_TTL_SECONDS)
        )
        self._on_tool_call = on_tool_call
        self._token = secrets.token_urlsafe(32)
        self._lock = threading.Lock()
        self._approved_hashes: set[str] = set()
        self._pending_confirm_actions: dict[
            str, tuple[str, dict[str, Any], str, HostExecVerdict]
        ] = {}
        self._active_escalation_ids: list[str] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._mcp_tools_cache: list[dict[str, Any]] = [
            *(_spec_to_mcp_tool(spec) for spec in toolkit.tool_specs()),
            _confirmation_tool_spec(),
        ]
        self._zeus_tool_names: frozenset[str] = frozenset(
            spec.name for spec in toolkit.tool_specs()
        )

    @property
    def token(self) -> str:
        return self._token

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("ZeusMcpBridge has not been started.")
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

    def start(self) -> ZeusMcpBridge:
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
                if length > 4 * 1024 * 1024:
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

                if self.path == "/policy/check":
                    if not isinstance(payload, dict):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "expected object"})
                        return
                    self._send_json(HTTPStatus.OK, bridge.check_policy(payload))
                    return

                if self.path == "/policy/redact":
                    if not isinstance(payload, dict):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "expected object"})
                        return
                    text = str(payload.get("text") or "")
                    self._send_json(HTTPStatus.OK, {"text": redact_secrets(text)})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown path {self.path}"})

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
            name="olympus-zeus-mcp",
        )
        self._thread.start()
        return self

    def close(self) -> None:
        with self._lock:
            pending_ids = list(self._active_escalation_ids)
            self._active_escalation_ids.clear()
        if pending_ids:
            self._broker.cancel_many(pending_ids, reason="Zeus turn ended before confirmation.")
        server = self._server
        self._server = None
        if server is not None:
            server.shutdown()
            server.server_close()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def __enter__(self) -> ZeusMcpBridge:
        return self.start()

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ---- Policy helpers -----------------------------------------------------

    def check_policy(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        tool_name = str(payload.get("tool_name") or "").strip()
        raw_args = payload.get("arguments")
        arguments: dict[str, Any] = dict(raw_args) if isinstance(raw_args, Mapping) else {}
        cwd_raw = payload.get("cwd")
        cwd = (
            str(cwd_raw).strip()
            if isinstance(cwd_raw, str) and cwd_raw.strip()
            else str(self._default_cwd)
        )
        consume_approval = bool(payload.get("consume_approval", False))

        with self._lock:
            approved_snapshot = frozenset(self._approved_hashes)

        verdict = classify_host_tool_call(
            tool_name=tool_name,
            arguments=arguments,
            cwd=cwd,
            olympus_home=self._olympus_home,
            approved_hashes=approved_snapshot,
        )
        if consume_approval and verdict.category == "user_approved":
            with self._lock:
                self._approved_hashes.discard(verdict.action_hash)
        elif verdict.decision == "confirm":
            with self._lock:
                if len(self._pending_confirm_actions) >= 64:
                    oldest_key = next(iter(self._pending_confirm_actions))
                    self._pending_confirm_actions.pop(oldest_key, None)
                self._pending_confirm_actions[verdict.action_hash] = (
                    tool_name,
                    dict(arguments),
                    cwd,
                    verdict,
                )
        return verdict.to_dict()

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
                    "serverInfo": {"name": "olympus-zeus", "version": "1.0.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self._mcp_tools_cache},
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

    def _execute_mcp_tool(self, tool_name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        if tool_name == REQUEST_USER_CONFIRMATION_TOOL:
            result = self._exec_request_user_confirmation(arguments)
            text = json.dumps(result, ensure_ascii=False)
            if self._on_tool_call is not None:
                self._on_tool_call(tool_name, arguments, text)
            return text, not bool(result.get("ok", True))

        if tool_name in self._zeus_tool_names:
            output = self._toolkit.execute(tool_name, arguments)
            redacted = redact_secrets(output)
            if self._on_tool_call is not None:
                self._on_tool_call(tool_name, arguments, redacted)
            is_err = False
            try:
                parsed = json.loads(redacted)
                if isinstance(parsed, dict) and parsed.get("ok") is False:
                    is_err = True
            except json.JSONDecodeError:
                pass
            return redacted, is_err

        return json.dumps(
            {"ok": False, "error": f"Unknown Zeus MCP tool '{tool_name}'."},
            ensure_ascii=False,
        ), True

    def _exec_request_user_confirmation(self, args: dict[str, Any]) -> dict[str, Any]:
        action_summary = str(args.get("action_summary") or "").strip()
        risk_reason = str(args.get("risk_reason") or "").strip()
        if not action_summary or not risk_reason:
            return {
                "ok": False,
                "approved": False,
                "error": "action_summary and risk_reason must be non-empty strings.",
            }

        requested_hash = str(args.get("action_hash") or "").strip()
        cached_action: tuple[str, dict[str, Any], str, HostExecVerdict] | None = None
        if requested_hash:
            with self._lock:
                cached_action = self._pending_confirm_actions.get(requested_hash)

        if cached_action is not None:
            tool_name, target_args, cwd, verdict = cached_action
        else:
            tool_name = str(args.get("tool_name") or "bash").strip().lower() or "bash"
            cwd = str(args.get("cwd") or "").strip() or str(self._default_cwd)
            target_args = {}
            if isinstance(args.get("command"), str) and args["command"].strip():
                target_args["command"] = args["command"].strip()
            if isinstance(args.get("path"), str) and args["path"].strip():
                target_args["path"] = args["path"].strip()
            verdict = classify_host_tool_call(
                tool_name=tool_name,
                arguments=target_args,
                cwd=cwd,
                olympus_home=self._olympus_home,
            )

        raw_timeout = args.get("timeout_seconds")
        timeout = (
            max(5, min(int(raw_timeout), DEFAULT_HOST_EXEC_APPROVAL_TTL_SECONDS))
            if isinstance(raw_timeout, int)
            else self._approval_timeout_seconds
        )
        if verdict.decision == "deny":
            return {
                "ok": False,
                "approved": False,
                "denied_hard": True,
                "category": verdict.category,
                "error": verdict.reason,
            }

        redacted_summary = redact_secrets(action_summary)[:400]
        redacted_risk = redact_secrets(risk_reason)[:400]

        delegation = DelegationRecord(
            delegation_id=new_id("del"),
            zeus_thread_id=self._zeus_thread_id,
            zeus_message_id=self._user_message_id,
            project_id=self._active_project_id,
            kind="general_scratch",
            objective=redacted_summary,
            status="awaiting_human",
            summary=f"Host confirmation: {redacted_summary[:180]}",
        )
        self._store.create_delegation(delegation)

        evidence = [
            f"tool={tool_name}",
            f"cwd={cwd}",
            f"target={verdict.summary or redacted_summary}",
            f"policy_category={verdict.category}",
        ]
        packet = EscalationPacket(
            delegation_id=delegation.delegation_id,
            zeus_thread_id=self._zeus_thread_id,
            project_id=self._active_project_id,
            artifact_hash=verdict.action_hash,
            pause_kind=HOST_EXEC_APPROVAL_PAUSE_KIND,
            category="approval",
            risk_tier="high",
            scope="user_inbox",
            status="awaiting_user",
            question_summary=f"Confirm high-risk host action: {redacted_summary}",
            options=build_host_exec_approval_options(
                action_summary=verdict.summary or redacted_summary,
                risk_reason=redacted_risk,
            ),
            hermes_evidence=evidence,
            residual_risk=redacted_risk,
            stale_after_seconds=timeout,
        )
        created = self._store.create_escalation(packet)

        pending = PendingHostApproval(
            escalation_id=created.escalation_id,
            delegation_id=delegation.delegation_id,
            action_hash=verdict.action_hash,
            tool_name=tool_name,
            arguments=target_args,
            cwd=cwd,
        )
        self._broker.register(pending)
        with self._lock:
            self._active_escalation_ids.append(created.escalation_id)

        wait_res = self._broker.wait(
            created.escalation_id,
            timeout_seconds=timeout,
        )

        with self._lock:
            if created.escalation_id in self._active_escalation_ids:
                self._active_escalation_ids.remove(created.escalation_id)
            if wait_res.approved:
                self._approved_hashes.add(verdict.action_hash)

        if wait_res.timed_out or wait_res.cancelled:
            fence_reason = "approval_timeout" if wait_res.timed_out else "turn_cancelled"
            self._store.mark_escalation_applied(
                created.escalation_id,
                status="fenced",
                ruling_payload_patch={"resume_outcome": "fenced", "reason": fence_reason},
            )
            cancel_prefix = (
                "Timed out awaiting user confirmation"
                if wait_res.timed_out
                else "Cancelled awaiting user confirmation"
            )
            self._store.update_delegation(
                delegation.delegation_id,
                status="cancelled",
                summary=f"{cancel_prefix}: {redacted_summary[:160]}",
            )
            return {
                "ok": True,
                "approved": False,
                "timed_out": wait_res.timed_out,
                "cancelled": wait_res.cancelled,
                "escalation_id": created.escalation_id,
                "message": (
                    "Confirmation timed out (fail-closed). "
                    "Do not execute the blocked action."
                    if wait_res.timed_out
                    else "Turn ended before confirmation completed (fail-closed)."
                ),
            }

        if not wait_res.approved:
            self._store.update_delegation(
                delegation.delegation_id,
                status="cancelled",
                summary=f"User rejected host action: {redacted_summary[:160]}",
            )
            return {
                "ok": True,
                "approved": False,
                "timed_out": False,
                "cancelled": False,
                "escalation_id": created.escalation_id,
                "ruling_message": wait_res.ruling_message,
                "message": "User rejected this host action. Do not execute it.",
            }

        self._store.update_delegation(
            delegation.delegation_id,
            status="completed",
            summary=f"User approved host action: {redacted_summary[:160]}",
        )
        return {
            "ok": True,
            "approved": True,
            "timed_out": False,
            "cancelled": False,
            "escalation_id": created.escalation_id,
            "action_hash": verdict.action_hash,
            "ruling_message": wait_res.ruling_message,
            "message": (
                "User approved this exact action once. You may now proceed with "
                "the exact command/path authorized."
            ),
        }


def run_stdio_mcp_proxy() -> int:
    """Line-delimited JSON-RPC stdio proxy forwarding to ``OLYMPUS_ZEUS_MCP_URL``."""
    url = (os.environ.get("OLYMPUS_ZEUS_MCP_URL") or "").strip()
    token = (os.environ.get("OLYMPUS_ZEUS_MCP_TOKEN") or "").strip()
    if not url or not token:
        sys.stderr.write(
            "OLYMPUS_ZEUS_MCP_URL and OLYMPUS_ZEUS_MCP_TOKEN must be set for stdio MCP proxy.\n"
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
            timeout = DEFAULT_HOST_EXEC_APPROVAL_TTL_SECONDS + 30
            with urllib.request.urlopen(req, timeout=timeout) as resp:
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


__all__ = [
    "ApprovalWaitResult",
    "HostApprovalBroker",
    "MCP_PROTOCOL_VERSION",
    "PendingHostApproval",
    "REQUEST_USER_CONFIRMATION_TOOL",
    "ZeusMcpBridge",
    "ZeusToolkitLike",
    "get_host_approval_broker",
    "run_stdio_mcp_proxy",
]


if __name__ == "__main__":
    raise SystemExit(run_stdio_mcp_proxy())

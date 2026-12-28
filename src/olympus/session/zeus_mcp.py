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
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any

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
from olympus.session.mcp_bridge import (
    MCP_PROTOCOL_VERSION,
    LocalMcpBridge,
    ToolkitLike,
    _infer_tool_output_error,
    spec_to_mcp_tool,
)
from olympus.session.mcp_bridge import (
    run_stdio_mcp_proxy as _run_generic_stdio_mcp_proxy,
)
from olympus.session.stall_guard import (
    DEFAULT_SAFETY_MAX_STEPS,
    StallDecision,
    StallToolEvent,
    _LoopStallGuard,
)

REQUEST_USER_CONFIRMATION_TOOL = "request_user_confirmation"

ZeusToolkitLike = ToolkitLike
ZeusToolEventCallback = Callable[[str, dict[str, Any], str, bool], None]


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


class ZeusMcpBridge(LocalMcpBridge):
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
        max_tool_calls: int = DEFAULT_SAFETY_MAX_STEPS,
        stall_guard: _LoopStallGuard | None = None,
        on_tool_call: Callable[[str, dict[str, Any], str], None] | None = None,
        on_tool_event: ZeusToolEventCallback | None = None,
        on_stall_halt: Callable[[StallDecision], None] | None = None,
    ) -> None:
        super().__init__(
            server_name="olympus-zeus",
            server_version="1.0.0",
            thread_name="olympus-zeus-mcp",
        )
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
        self._max_tool_calls = max(1, int(max_tool_calls))
        self._stall_guard = stall_guard or _LoopStallGuard()
        self._on_tool_call = on_tool_call
        self._on_tool_event = on_tool_event
        self._on_stall_halt = on_stall_halt
        self._lock = threading.Lock()
        self._exec_lock = threading.RLock()
        self._tool_calls_executed = 0
        self._in_flight_tool_calls = 0
        self._confirmation_calls_approved = 0
        self._stall_halt: StallDecision | None = None
        self._circuit_breaker_tripped = False
        self._approved_hashes: set[str] = set()
        self._pending_confirm_actions: dict[
            str, tuple[str, dict[str, Any], str, HostExecVerdict]
        ] = {}
        self._active_escalation_ids: list[str] = []
        self._mcp_tools_cache: list[dict[str, Any]] = [
            *(spec_to_mcp_tool(spec) for spec in toolkit.tool_specs()),
            _confirmation_tool_spec(),
        ]
        self._zeus_tool_names: frozenset[str] = frozenset(
            spec.name for spec in toolkit.tool_specs()
        )

    @property
    def tool_calls_executed(self) -> int:
        with self._exec_lock:
            return self._tool_calls_executed

    @property
    def confirmation_calls_approved(self) -> int:
        with self._exec_lock:
            return self._confirmation_calls_approved

    @property
    def stall_halt(self) -> StallDecision | None:
        with self._exec_lock:
            return self._stall_halt

    @property
    def circuit_breaker_tripped(self) -> bool:
        with self._exec_lock:
            return self._circuit_breaker_tripped

    def close(self) -> None:
        with self._lock:
            pending_ids = list(self._active_escalation_ids)
            self._active_escalation_ids.clear()
        if pending_ids:
            self._broker.cancel_many(pending_ids, reason="Zeus turn ended before confirmation.")
        super().close()

    def _list_mcp_tools(self) -> list[dict[str, Any]]:
        return self._mcp_tools_cache

    def _handle_extra_post(self, path: str, payload: Any) -> tuple[int, Any] | None:
        if path == "/policy/check":
            if not isinstance(payload, dict):
                return HTTPStatus.BAD_REQUEST, {"error": "expected object"}
            return HTTPStatus.OK, self.check_policy(payload)
        if path == "/policy/redact":
            if not isinstance(payload, dict):
                return HTTPStatus.BAD_REQUEST, {"error": "expected object"}
            text = str(payload.get("text") or "")
            return HTTPStatus.OK, {"text": redact_secrets(text)}
        return None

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

    # ---- MCP tool execution -------------------------------------------------

    def _emit_callbacks(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        output: str,
        ok: bool,
    ) -> None:
        if self._on_tool_call is not None:
            with suppress(Exception):
                self._on_tool_call(tool_name, arguments, output)
        if self._on_tool_event is not None:
            with suppress(Exception):
                self._on_tool_event(tool_name, arguments, output, ok)

    def _check_budget_and_halt_locked(self) -> tuple[str, bool] | None:
        if self._stall_halt is not None:
            return (
                "[STALL GUARD HALT] Tool execution is halted for this turn "
                f"({self._stall_halt.reason or 'stalled'}). Stop calling tools and "
                "immediately return your concise summary of verified progress and blockers."
            ), True
        if self._tool_calls_executed + self._in_flight_tool_calls >= self._max_tool_calls:
            self._circuit_breaker_tripped = True
            return (
                f"[SAFETY CIRCUIT BREAKER] Reached maximum tool call budget "
                f"({self._max_tool_calls}). Stop calling tools and immediately "
                "synthesize your final summary from the evidence already collected."
            ), True
        return None

    @staticmethod
    def _parse_tool_ok(raw_output: str) -> bool:
        try:
            parsed = json.loads(raw_output)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, Mapping) and "ok" in parsed:
            return bool(parsed["ok"])
        return not (
            raw_output.startswith("Error:") or _infer_tool_output_error(raw_output)
        )

    def _record_stall_step_locked(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        output: str,
        ok: bool | None,
    ) -> tuple[str, StallDecision | None]:
        self._tool_calls_executed += 1
        decision = self._stall_guard.record_step(
            [
                StallToolEvent(
                    tool_name=tool_name,
                    arguments=arguments,
                    output=output,
                    ok=ok,
                )
            ]
        )
        halt_to_notify: StallDecision | None = None
        if decision.action == "pivot" and decision.prompt_message:
            output = f"{output}\n\n[STALL GUARD PIVOT]\n{decision.prompt_message}"
        elif decision.action == "halt":
            self._stall_halt = decision
            halt_to_notify = decision
            if decision.prompt_message:
                output = f"{output}\n\n[STALL GUARD HALT]\n{decision.prompt_message}"
        return output, halt_to_notify

    def _execute_mcp_tool(self, tool_name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        if tool_name == REQUEST_USER_CONFIRMATION_TOOL:
            with self._exec_lock:
                blocked = self._check_budget_and_halt_locked()
                if blocked is None:
                    self._in_flight_tool_calls += 1
            if blocked is not None:
                output, is_err = blocked
                self._emit_callbacks(tool_name, arguments, output, not is_err)
                return output, is_err

            # Never hold _exec_lock while blocking on broker.wait(...), so turn
            # cancellation and concurrent /policy/check requests stay responsive.
            in_flight_released = False
            halt_to_notify: StallDecision | None = None
            try:
                result = self._exec_request_user_confirmation(arguments)
                text = redact_secrets(json.dumps(result, ensure_ascii=False))
                is_err = not bool(result.get("ok", True))
                with self._exec_lock:
                    self._in_flight_tool_calls = max(0, self._in_flight_tool_calls - 1)
                    in_flight_released = True
                    if bool(result.get("approved")):
                        self._confirmation_calls_approved += 1
                    text, halt_to_notify = self._record_stall_step_locked(
                        tool_name=tool_name,
                        arguments=arguments,
                        output=text,
                        ok=not is_err,
                    )
            finally:
                if not in_flight_released:
                    with self._exec_lock:
                        self._in_flight_tool_calls = max(0, self._in_flight_tool_calls - 1)
            self._emit_callbacks(tool_name, arguments, text, not is_err)
            if halt_to_notify is not None and self._on_stall_halt is not None:
                with suppress(Exception):
                    self._on_stall_halt(halt_to_notify)
            return text, is_err

        if tool_name not in self._zeus_tool_names:
            with self._exec_lock:
                blocked = self._check_budget_and_halt_locked()
            if blocked is not None:
                output, is_err = blocked
                self._emit_callbacks(tool_name, arguments, output, not is_err)
                return output, is_err
            unknown_msg = json.dumps(
                {"ok": False, "error": f"Unknown Zeus MCP tool '{tool_name}'."},
                ensure_ascii=False,
            )
            self._emit_callbacks(tool_name, arguments, unknown_msg, False)
            return unknown_msg, True

        with self._exec_lock:
            blocked = self._check_budget_and_halt_locked()
            if blocked is None:
                self._in_flight_tool_calls += 1
        if blocked is not None:
            output, is_err = blocked
            self._emit_callbacks(tool_name, arguments, output, not is_err)
            return output, is_err

        # Execute toolkit I/O outside _exec_lock so concurrent cross-project
        # delegations and status queries run without global serialization.
        halt_to_notify = None
        in_flight_released = False
        try:
            try:
                raw_output = self._toolkit.execute(tool_name, arguments)
            except Exception as exc:  # noqa: BLE001 - surface error cleanly over MCP
                raw_output = json.dumps(
                    {"ok": False, "error": f"{tool_name} failed: {exc}"},
                    ensure_ascii=False,
                )
                tool_ok: bool | None = False
            else:
                tool_ok = self._parse_tool_ok(raw_output)
            output = redact_secrets(raw_output)
            is_err = tool_ok is False or _infer_tool_output_error(output)
            with self._exec_lock:
                self._in_flight_tool_calls = max(0, self._in_flight_tool_calls - 1)
                in_flight_released = True
                output, halt_to_notify = self._record_stall_step_locked(
                    tool_name=tool_name,
                    arguments=arguments,
                    output=output,
                    ok=tool_ok,
                )
        finally:
            if not in_flight_released:
                with self._exec_lock:
                    self._in_flight_tool_calls = max(0, self._in_flight_tool_calls - 1)

        self._emit_callbacks(tool_name, arguments, output, not is_err)
        if halt_to_notify is not None and self._on_stall_halt is not None:
            with suppress(Exception):
                self._on_stall_halt(halt_to_notify)
        return output, is_err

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
    return _run_generic_stdio_mcp_proxy(
        url_env="OLYMPUS_ZEUS_MCP_URL",
        token_env="OLYMPUS_ZEUS_MCP_TOKEN",
        fallback_url_envs=(),
        fallback_token_envs=(),
        timeout_seconds=DEFAULT_HOST_EXEC_APPROVAL_TTL_SECONDS + 30,
    )


__all__ = [
    "ApprovalWaitResult",
    "HostApprovalBroker",
    "MCP_PROTOCOL_VERSION",
    "PendingHostApproval",
    "REQUEST_USER_CONFIRMATION_TOOL",
    "ZeusMcpBridge",
    "ZeusToolEventCallback",
    "ZeusToolkitLike",
    "get_host_approval_broker",
    "run_stdio_mcp_proxy",
]


if __name__ == "__main__":
    raise SystemExit(run_stdio_mcp_proxy())

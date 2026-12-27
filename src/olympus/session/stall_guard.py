"""Shared progress-stall guard and safety circuit-breaker constants for session loops."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

# High safety circuit-breaker ceiling for Hermes/Zeus loops (runaway-loop fuse only).
# Business-level stop-loss contracts (MAX_ESCALATION_ROUNDS, verification_contracts,
# monotonic BudgetPolicy) remain governed by their own domain modules.
DEFAULT_SAFETY_MAX_STEPS = 120

DEFAULT_REPEAT_CALL_THRESHOLD = 3
DEFAULT_REPEAT_ERROR_THRESHOLD = 3
DEFAULT_NO_PROGRESS_THRESHOLD = 5
DEFAULT_POST_PIVOT_GRACE = 1
DEFAULT_MAX_PIVOTS = 2

StallAction = Literal["continue", "pivot", "halt"]
StallReason = Literal["repeated_call", "repeated_error", "no_progress"]

_PROGRESS_MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        "dispatch_run",
        "spawn_worker",
        "promote_worker_changes",
        "cancel_worker",
        "prepare_acceptance_spec",
        "run_local_fast_checks",
        "run_independent_verification",
        "propose_holdout_case",
        "delegate_to_project",
        "create_project",
        "manage_project",
        "bind_project_context",
        "update_global_context",
        "run_general_task",
        "resolve_escalation",
    }
)

_POLLING_TOOLS: frozenset[str] = frozenset(
    {
        "check_workers",
        "get_run_receipt",
        "get_delegation_receipt",
        "list_runs",
        "get_project_status",
    }
)

_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class StallToolEvent:
    """Single executed tool invocation observed by :class:`_LoopStallGuard`."""

    tool_name: str
    arguments: Mapping[str, Any]
    output: str
    ok: bool | None = None


@dataclass(frozen=True)
class StallDecision:
    """Outcome emitted by :meth:`_LoopStallGuard.record_step`."""

    action: StallAction
    reason: StallReason | None = None
    detail: str = ""
    prompt_message: str = ""


def _hash_canonical_args(arguments: Mapping[str, Any]) -> str:
    payload = json.dumps(
        dict(arguments),
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _hash_output(output: str) -> str:
    return hashlib.sha256(output.strip().encode("utf-8")).hexdigest()[:16]


def _normalize_error_text(raw: str) -> str:
    first_line = next((line.strip() for line in raw.splitlines() if line.strip()), "")
    return _WS_RE.sub(" ", first_line).strip().lower()[:240]


def _extract_error_signature(tool_name: str, output: str, ok: bool | None) -> str | None:
    """Return a normalized error signature if the tool call failed, else ``None``."""
    if ok is True:
        return None
    stripped = output.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            if parsed.get("ok") is False:
                err_raw = str(parsed.get("error") or parsed.get("message") or stripped)
                return _normalize_error_text(err_raw) or f"{tool_name}:failed"
            if parsed.get("ok") is True and ok is None:
                return None
            if ok is False:
                compact = str(
                    parsed.get("error")
                    or parsed.get("message")
                    or parsed.get("summary")
                    or json.dumps(parsed, sort_keys=True, ensure_ascii=False)
                )
                return _normalize_error_text(compact) or f"{tool_name}:failed"
    if stripped.startswith("BLOCKED:") or stripped.lower().startswith("error:"):
        return _normalize_error_text(stripped) or f"{tool_name}:error"
    if ok is False:
        return _normalize_error_text(stripped) or f"{tool_name}:failed"
    return None


def format_safety_circuit_breaker_prompt(limit: int) -> str:
    """Return the synthesis prompt used when the high safety circuit-breaker ceiling hits."""
    return (
        f"[SAFETY CIRCUIT-BREAKER] Reached the safety iteration ceiling ({limit} steps) "
        "designed to stop runaway loops. Stop making tool calls and provide a concise "
        "final summary of verified actions, findings, and any remaining work."
    )


class _LoopStallGuard:
    """Progress-based stall detector for session tool loops (pivot once, then halt).

    Tracks three orthogonal stall signals across consecutive LLM steps:
    1. Repeated identical ``(tool_name, args_hash)`` calls (exempting async polling
       tools when their output changes).
    2. Repeated identical normalized tool error signatures.
    3. Consecutive no-progress turns (no state-mutating tool success and no
       previously unseen successful tool output).

    When a threshold is reached, the guard emits a single ``pivot`` prompt to let
    the agent change course. If progress remains stalled afterwards, it emits
    ``halt`` so the caller runs a clean tool-free synthesis turn.
    """

    def __init__(
        self,
        *,
        repeat_call_threshold: int = DEFAULT_REPEAT_CALL_THRESHOLD,
        repeat_error_threshold: int = DEFAULT_REPEAT_ERROR_THRESHOLD,
        no_progress_threshold: int = DEFAULT_NO_PROGRESS_THRESHOLD,
        post_pivot_grace: int = DEFAULT_POST_PIVOT_GRACE,
        max_pivots: int = DEFAULT_MAX_PIVOTS,
        progress_tools: frozenset[str] = _PROGRESS_MUTATING_TOOLS,
        polling_tools: frozenset[str] = _POLLING_TOOLS,
    ) -> None:
        self._repeat_call_threshold = max(2, repeat_call_threshold)
        self._repeat_error_threshold = max(2, repeat_error_threshold)
        self._no_progress_threshold = max(2, no_progress_threshold)
        self._post_pivot_grace = max(1, post_pivot_grace)
        self._max_pivots = max(1, max_pivots)
        self._progress_tools = progress_tools
        self._polling_tools = polling_tools

        self._last_call_sig: tuple[tuple[str, str], ...] | None = None
        self._consecutive_same_call = 0
        self._last_error_sig: tuple[str, ...] | None = None
        self._consecutive_same_error = 0
        self._seen_outputs: set[tuple[str, str]] = set()
        self._consecutive_no_progress = 0

        self._pivot_active = False
        self._post_pivot_stall_steps = 0
        self._total_pivots = 0

    def record_step(self, events: Sequence[StallToolEvent]) -> StallDecision:
        """Record one completed step's tool invocations and return the guard decision."""
        if not events:
            return StallDecision(action="continue")

        call_keys = tuple(
            sorted((ev.tool_name, _hash_canonical_args(ev.arguments)) for ev in events)
        )
        error_sigs: list[str] = []
        has_new_output = False
        has_mutating_success = False
        new_output_keys: list[tuple[str, str]] = []

        for ev in events:
            err_sig = _extract_error_signature(ev.tool_name, ev.output, ev.ok)
            if err_sig is not None:
                error_sigs.append(err_sig)
                continue
            out_key = (ev.tool_name, _hash_output(ev.output))
            if out_key not in self._seen_outputs:
                has_new_output = True
                new_output_keys.append(out_key)
            if ev.tool_name in self._progress_tools:
                has_mutating_success = True

        self._seen_outputs.update(new_output_keys)
        all_polling = all(ev.tool_name in self._polling_tools for ev in events)
        made_progress = has_mutating_success or has_new_output

        # 1. Track consecutive identical (tool_name, args_hash) calls.
        if call_keys == self._last_call_sig and not (all_polling and has_new_output):
            self._consecutive_same_call += 1
        else:
            self._last_call_sig = call_keys
            self._consecutive_same_call = 1

        # 2. Track consecutive identical tool error signatures.
        if error_sigs and not made_progress:
            step_err_sig = tuple(sorted(set(error_sigs)))
            if step_err_sig == self._last_error_sig:
                self._consecutive_same_error += 1
            else:
                self._last_error_sig = step_err_sig
                self._consecutive_same_error = 1
        else:
            self._last_error_sig = None
            self._consecutive_same_error = 0

        # 3. Track consecutive no-progress steps.
        if made_progress:
            self._consecutive_no_progress = 0
        else:
            self._consecutive_no_progress += 1

        triggered = self._detect_trigger(call_keys)
        if triggered is None:
            if self._pivot_active and made_progress:
                self._pivot_active = False
                self._post_pivot_stall_steps = 0
            return StallDecision(action="continue")

        reason, detail = triggered
        if self._pivot_active:
            self._post_pivot_stall_steps += 1
            if self._post_pivot_stall_steps >= self._post_pivot_grace:
                return StallDecision(
                    action="halt",
                    reason=reason,
                    detail=detail,
                    prompt_message=(
                        f"[STALL STOP] Progress remained stalled ({detail}) after pivot guidance. "
                        "Stop making tool calls and provide a concise final summary of verified "
                        "findings, what remained blocked, and the recommended next step."
                    ),
                )
            return StallDecision(action="continue")

        if self._total_pivots >= self._max_pivots:
            return StallDecision(
                action="halt",
                reason=reason,
                detail=detail,
                prompt_message=(
                    f"[STALL STOP] Progress stalled again ({detail}) after prior pivot attempts. "
                    "Stop making tool calls and provide a concise final summary of verified "
                    "findings, what remained blocked, and the recommended next step."
                ),
            )

        self._pivot_active = True
        self._post_pivot_stall_steps = 0
        self._total_pivots += 1
        return StallDecision(
            action="pivot",
            reason=reason,
            detail=detail,
            prompt_message=(
                f"[STALL DETECTED — PIVOT REQUIRED] Progress appears stalled ({detail}). "
                "Do NOT repeat the same tool call or failing action. Change approach "
                "(inspect different evidence, narrow the scope, delegate a worker, or "
                "conclude with verified findings and remaining blockers)."
            ),
        )

    def _detect_trigger(
        self, call_keys: tuple[tuple[str, str], ...]
    ) -> tuple[StallReason, str] | None:
        if self._consecutive_same_error >= self._repeat_error_threshold and self._last_error_sig:
            preview = self._last_error_sig[0][:100]
            return (
                "repeated_error",
                f"same tool error repeated {self._consecutive_same_error} times ({preview})",
            )
        if self._consecutive_same_call >= self._repeat_call_threshold:
            names = ", ".join(sorted({name for name, _ in call_keys}))
            return (
                "repeated_call",
                f"identical tool call ({names}) repeated {self._consecutive_same_call} times",
            )
        if self._consecutive_no_progress >= self._no_progress_threshold:
            return (
                "no_progress",
                f"{self._consecutive_no_progress} consecutive steps without new state or evidence",
            )
        return None

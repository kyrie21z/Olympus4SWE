"""Hermes driver quota fallback, transient retry/session helpers, and router/driver turns."""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import re
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from olympus.core.contracts import HermesThread
from olympus.core.global_store import resolve_olympus_home
from olympus.core.host_exec_policy import redact_secrets
from olympus.core.store import RunStore
from olympus.harness.cli_env import resolve_fallback_driver_env
from olympus.harness.driver import (
    ActiveTurnHandle,
    AgentDriver,
    DriverTurnRequest,
    ExecutionDriversConfig,
    McpServerSpec,
    QuotaFallbackDriver,
    TurnOutcome,
    classify_driver_error,
    default_driver_factories,
)
from olympus.harness.holdout_isolation import collect_mask_targets
from olympus.providers.base import LLMProvider, ToolSpec
from olympus.providers.types import ChatMessage
from olympus.session.hermes_mcp import HermesMcpBridge
from olympus.session.hermes_prompts import (
    _HERMES_NATIVE_MCP_ADDENDUM,
    HermesConfig,
)
from olympus.session.hermes_toolkit import HermesToolkit
from olympus.session.stall_guard import (
    StallDecision,
    StallToolEvent,
    _LoopStallGuard,
    format_safety_circuit_breaker_prompt,
)
from olympus.session.worker_orchestrator import WorkerOrchestrator


def wrap_driver_with_optional_quota_fallback(
    driver: AgentDriver,
    *,
    primary_model: str | None = None,
    fallback_driver: str | None = None,
    fallback_model: str | None = None,
    target: Any | None = None,
    execution_drivers: ExecutionDriversConfig | None = None,
    thinking_level: str | None = None,
    pi_provider: str | None = None,
    context_window: int | None = None,
    store: RunStore | None = None,
    run_id: str | None = None,
) -> AgentDriver:
    """Wrap ``driver`` with :class:`QuotaFallbackDriver` iff a fallback chain is configured.

    Returns ``driver`` unchanged (zero side effects) when no ``fallback_driver`` is configured
    or when ``driver`` is already a ``QuotaFallbackDriver``.
    """
    if isinstance(driver, QuotaFallbackDriver):
        return driver

    raw_primary_name = str(getattr(driver, "name", "") or "").strip().lower()
    primary_canon = "antigravity" if raw_primary_name == "agy" else raw_primary_name

    fb_driver = (fallback_driver or "").strip() or None
    fb_model = (fallback_model or "").strip() or None

    if fb_driver is None and target is not None:
        t_fb_drv = getattr(target, "fallback_driver", None)
        t_fb_mdl = getattr(target, "fallback_model", None)
        if isinstance(t_fb_drv, str) and t_fb_drv.strip():
            fb_driver = t_fb_drv.strip()
            if fb_model is None and isinstance(t_fb_mdl, str) and t_fb_mdl.strip():
                fb_model = t_fb_mdl.strip()

    if fb_driver is None and execution_drivers is not None:
        if execution_drivers.fallback_driver:
            fb_driver = execution_drivers.fallback_driver.strip() or None
            if fb_model is None and execution_drivers.fallback_model:
                fb_model = execution_drivers.fallback_model.strip() or None
        else:
            for slot_target in execution_drivers._slot_targets():
                slot_canon = (
                    "antigravity"
                    if slot_target.driver.strip().lower() == "agy"
                    else slot_target.driver.strip().lower()
                )
                if slot_canon == primary_canon and slot_target.fallback_driver:
                    fb_driver = slot_target.fallback_driver.strip() or None
                    if fb_model is None and slot_target.fallback_model:
                        fb_model = slot_target.fallback_model.strip() or None
                    break

    if fb_driver is None:
        env_driver, env_model = resolve_fallback_driver_env()
        if env_driver:
            fb_driver = env_driver
            if fb_model is None:
                fb_model = env_model

    if not fb_driver:
        return driver

    fb_canon = "antigravity" if fb_driver.lower() == "agy" else fb_driver.lower()
    if fb_canon == primary_canon and (
        fb_model is None or fb_model == (primary_model or "").strip()
    ):
        return driver

    base_settings = ExecutionDriversConfig(
        pi_provider=(
            pi_provider
            or (execution_drivers.pi_provider if execution_drivers is not None else None)
        ),
        thinking_level=(
            thinking_level
            or (execution_drivers.thinking_level if execution_drivers is not None else None)
        ),
        context_window=(
            context_window
            or (execution_drivers.context_window if execution_drivers is not None else None)
        ),
    )
    raw_factories = default_driver_factories(
        store=store,
        run_id=run_id,
        provider=None,
        execution_drivers=base_settings,
    )
    fb_factory = raw_factories.get(fb_driver) or raw_factories.get(fb_canon)
    if fb_factory is None:
        return driver

    return QuotaFallbackDriver(
        driver,
        fallback_factory=fb_factory,
        fallback_driver_name=fb_canon,
        fallback_model=fb_model,
        store=store,
        run_id=run_id,
        default_thinking_level=thinking_level,
    )


class _PreFailedPrimaryDriver:
    """Replay stub returning an already-observed primary quota failure without re-running it."""

    def __init__(self, primary: AgentDriver, outcome: TurnOutcome) -> None:
        self.name = primary.name
        self._outcome = outcome
        self.capabilities = getattr(primary, "capabilities", None)
        self.supports_read_only = bool(getattr(primary, "supports_read_only", True))
        self.supports_disable_tools = bool(getattr(primary, "supports_disable_tools", True))
        self.supports_mcp_servers = bool(getattr(primary, "supports_mcp_servers", False))
        self.records_usage_internally = bool(getattr(primary, "records_usage_internally", False))

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: Any | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        del request, on_event, on_handle
        return self._outcome


def run_driver_turn_with_quota_history_guard(
    driver: AgentDriver,
    request: DriverTurnRequest,
    *,
    has_native_session: bool,
    full_history_prompt: str,
    on_handle: Callable[[ActiveTurnHandle], None] | None = None,
) -> TurnOutcome:
    """Run ``driver.run_turn`` preserving full history if a warm session falls back on quota."""

    def _invoke(target_driver: AgentDriver, req: DriverTurnRequest) -> TurnOutcome:
        if on_handle is not None and _driver_accepts_on_handle(target_driver):
            return target_driver.run_turn(req, on_handle=on_handle)
        return target_driver.run_turn(req)

    if not (has_native_session and isinstance(driver, QuotaFallbackDriver)):
        return _invoke(driver, request)

    primary_outcome = _invoke(driver._primary, request)
    if primary_outcome.completed:
        return primary_outcome
    error_kind = classify_driver_error(primary_outcome.stop_reason)
    if error_kind not in ("quota_exceeded", "rate_limit", "usage_limit"):
        return primary_outcome

    cold_request = request.model_copy(
        update={
            "user_prompt": full_history_prompt,
            "session_id": None,
        }
    )
    replay_fallback = QuotaFallbackDriver(
        _PreFailedPrimaryDriver(driver._primary, primary_outcome),
        fallback_factory=driver._fallback_factory,
        fallback_driver_name=driver._fallback_driver_name,
        fallback_model=driver._fallback_model,
        fallback_routes=driver._fallback_routes,
        store=driver._store,
        run_id=driver._run_id,
        default_thinking_level=driver._default_thinking_level,
        model_thinking_levels=driver._model_thinking_levels,
    )
    return _invoke(replay_fallback, cold_request)


@dataclass(frozen=True)
class _HermesRouterOutcome:
    final_content: str
    steps_taken: int
    stop_reason: str
    total_input_tokens: int
    total_output_tokens: int


_ACCEPTED_SPEC_HANDOFF_PREFIX = "[ACCEPTED_SPEC_HANDOFF]"
_HANDOFF_KEY_LINE_RE = re.compile(r"(?m)^\s*handoff_key\s*:\s*(\S+)\s*$")

_TRANSIENT_HTTP_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504, 529})

_PERMANENT_PROVIDER_ERROR_MARKERS: tuple[str, ...] = (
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

_TRANSIENT_PROVIDER_ERROR_MARKERS: tuple[str, ...] = (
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
_TRANSIENT_HTTP_CODE_RE = re.compile(r"(?<!:)\b(?:429|502|503|504)\b")
_TRANSIENT_EOF_RE = re.compile(r"\beof\b")


def _extract_accepted_spec_handoff_key(content: str) -> str | None:
    """Return handoff_key when content is an [ACCEPTED_SPEC_HANDOFF] message."""
    stripped = content.lstrip()
    if not stripped.startswith(_ACCEPTED_SPEC_HANDOFF_PREFIX):
        return None
    match = _HANDOFF_KEY_LINE_RE.search(stripped)
    if match is None:
        return None
    key = match.group(1).strip()
    return key or None


def _is_transient_timeout(exc: BaseException) -> bool:
    """Detect built-in and HTTP/SDK timeout errors across __cause__ and __context__."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        cur = pending.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        if isinstance(cur, TimeoutError):
            return True
        cls_name = type(cur).__name__.lower()
        msg = str(cur).lower()
        if "timeout" in cls_name or "timed out" in msg or "timeout" in msg:
            return True
        if cur.__cause__ is not None:
            pending.append(cur.__cause__)
        if cur.__context__ is not None:
            pending.append(cur.__context__)
    return False


def _is_transient_provider_error(exc: BaseException) -> bool:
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
        if status_code in _TRANSIENT_HTTP_STATUS_CODES:
            return True
        if 400 <= status_code < 500:
            return False

    if any(
        any(marker in msg for marker in _PERMANENT_PROVIDER_ERROR_MARKERS)
        or bool(_PERMANENT_HTTP_CODE_RE.search(msg))
        for msg in messages
    ):
        return False

    return any(
        any(marker in msg for marker in _TRANSIENT_PROVIDER_ERROR_MARKERS)
        or bool(_TRANSIENT_HTTP_CODE_RE.search(msg))
        or bool(_TRANSIENT_EOF_RE.search(msg))
        or "timed out" in msg
        or "timeout" in msg
        for msg in messages
    )


def _sleep_transient_retry(attempt: int) -> None:
    """Sleep briefly with bounded linear backoff before a transient provider retry."""
    time.sleep(min(2.0 * attempt, 4.0))


_HERMES_CANCELLED_STOP_REASONS: frozenset[str] = frozenset(
    {"cancelled", "canceled", "user_cancelled", "aborted"}
)
_HERMES_SESSION_META_FILE = ".session_meta.json"


_DEFAULT_SLEEP_TRANSIENT_RETRY = _sleep_transient_retry


def _invoke_sleep_transient_retry(attempt: int) -> None:
    """Invoke ``_sleep_transient_retry``, honoring monkeypatches on the ``hermes`` facade."""
    facade = sys.modules.get("olympus.session.hermes")
    facade_fn = getattr(facade, "_sleep_transient_retry", None) if facade is not None else None
    if callable(facade_fn) and facade_fn is not _DEFAULT_SLEEP_TRANSIENT_RETRY:
        facade_fn(attempt)
        return
    _sleep_transient_retry(attempt)


def _driver_accepts_on_handle(driver: Any) -> bool:
    try:
        sig = inspect.signature(driver.run_turn)
    except (TypeError, ValueError):
        return False
    return "on_handle" in sig.parameters or any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in sig.parameters.values()
    )


def _is_permanent_provider_failure(reason_text: str) -> bool:
    """Return True for permanent failures (auth/budget/scope) that must not wipe session cache."""
    lowered = (reason_text or "").strip().lower()
    if not lowered:
        return False
    return (
        any(marker in lowered for marker in _PERMANENT_PROVIDER_ERROR_MARKERS)
        or bool(_PERMANENT_HTTP_CODE_RE.search(lowered))
        or "budget_exhausted" in lowered
        or "write_scope_violation" in lowered
        or "unsupported_isolation" in lowered
    )


def _is_transient_stop_reason(stop_reason: str) -> bool:
    """Return True when a non-completed driver ``stop_reason`` indicates a transient failure."""
    lowered = (stop_reason or "").strip().lower()
    if not lowered or _is_permanent_provider_failure(lowered):
        return False
    return (
        any(marker in lowered for marker in _TRANSIENT_PROVIDER_ERROR_MARKERS)
        or bool(_TRANSIENT_HTTP_CODE_RE.search(lowered))
        or bool(_TRANSIENT_EOF_RE.search(lowered))
        or "timed out" in lowered
        or "timeout" in lowered
    )


def _sanitize_session_segment(raw: str | None, *, default: str, max_len: int = 64) -> str:
    cleaned = "".join(
        ch if ch.isalnum() or ch in ("_", "-") else "_"
        for ch in str(raw or "").strip().lower()
    ).strip("_-")
    return cleaned[:max_len] or default


def _resolve_hermes_session_dir(
    *,
    olympus_home: Path | None,
    workspace_root: Path | None,
    thread_id: str,
    generation: int,
    driver_name: str,
    model: str | None,
    pi_provider: str | None,
) -> tuple[Path, str]:
    """Compute a deterministic session cache directory strictly under ``$OLYMPUS_HOME``."""
    base_root = resolve_olympus_home(olympus_home) / "hermes_sessions"
    if workspace_root is not None:
        resolved_ws = workspace_root.resolve()
        try:
            base_root.resolve().relative_to(resolved_ws)
        except ValueError:
            pass
        else:
            ws_digest = hashlib.sha256(str(resolved_ws).encode("utf-8")).hexdigest()[:12]
            base_root = Path(tempfile.gettempdir()) / "olympus-hermes-sessions" / ws_digest

    thread_seg = _sanitize_session_segment(thread_id, default="thread", max_len=64)
    driver_seg = _sanitize_session_segment(driver_name, default="external", max_len=32)
    model_raw = str(model or "default").strip() or "default"
    model_seg = _sanitize_session_segment(model_raw, default="default", max_len=40)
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
    return session_dir, session_id


def _session_artifacts_healthy(session_dir: Path, *, driver_name: str) -> bool:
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


def _validate_or_reset_hermes_session_dir(
    *,
    session_dir: Path,
    thread_id: str,
    generation: int,
    driver_name: str,
    model: str | None,
    pi_provider: str | None,
) -> bool:
    """Return True if ``session_dir`` is a valid warm cache; wipe and return False otherwise."""
    meta_file = session_dir / _HERMES_SESSION_META_FILE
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
        "thread_id": thread_id,
        "generation": int(generation),
        "driver_name": driver_name,
        "model": str(model or "default").strip() or "default",
        "pi_provider": str(pi_provider or "").strip(),
    }
    if (
        not isinstance(meta, dict)
        or meta.get("ready") is not True
        or any(meta.get(k) != v for k, v in expected.items())
        or not _session_artifacts_healthy(session_dir, driver_name=driver_name)
    ):
        shutil.rmtree(session_dir, ignore_errors=True)
        return False
    return True


def _write_hermes_session_meta(
    *,
    session_dir: Path,
    thread_id: str,
    generation: int,
    driver_name: str,
    model: str | None,
    pi_provider: str | None,
    session_id: str | None,
) -> None:
    meta = {
        "ready": True,
        "thread_id": thread_id,
        "generation": int(generation),
        "driver_name": driver_name,
        "model": str(model or "default").strip() or "default",
        "pi_provider": str(pi_provider or "").strip(),
        "session_id": session_id or "",
    }
    with contextlib.suppress(OSError):
        session_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = session_dir / f"{_HERMES_SESSION_META_FILE}.tmp"
        tmp_path.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp_path.replace(session_dir / _HERMES_SESSION_META_FILE)


def _render_hermes_history_prompt(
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


_ACTION_HERMES_TOOLS: frozenset[str] = frozenset(
    {
        "dispatch_run",
        "spawn_worker",
        "promote_worker_changes",
        "cancel_worker",
        "run_local_fast_checks",
        "run_independent_verification",
        "benchmark_guard_freeze",
        "benchmark_guard_evaluate",
    }
)
_SIDE_EFFECT_HERMES_TOOLS: frozenset[str] = _ACTION_HERMES_TOOLS | frozenset(
    {"prepare_acceptance_spec"}
)
_STATUS_RECEIPT_HERMES_TOOLS: frozenset[str] = frozenset(
    {
        "check_workers",
        "get_run_receipt",
    }
)

_UNVERIFIED_CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "git_commit_claim",
        re.compile(
            r"(?:已提交|提交完成|committed\s+(?:changes|to)|"
            r"(?:created|made|pushed|创建了|生成了|已生成)\s+commit\s+[`'\"]?[0-9a-f]{7,40}[`'\"]?)",
            re.IGNORECASE,
        ),
    ),
    (
        "service_started_claim",
        re.compile(
            r"(?:服务已启动|server\s+(?:is\s+)?(?:started|running|listening)|"
            r"(?:已启动|启动了|started|launched|listening)[^\n]{0,40}\bPID\s*[:：=]?\s*[`'\"]?\d{2,}[`'\"]?|"
            r"https?://(?:localhost|127\.0\.0\.1):\d+[^\n]{0,40}(?:已启动|running|200\s*OK))",
            re.IGNORECASE,
        ),
    ),
    (
        "workflow_dispatched_claim",
        re.compile(
            r"(?:已启动\s*[`'\"]?(?:pstack_|repo_fast_patch|full_sdlc|direct_agent)|"
            r"dispatched\s+[`'\"]?(?:run-[a-z0-9]+|pstack_|repo_fast_patch))",
            re.IGNORECASE,
        ),
    ),
)

_NEGATION_CLAUSE_RE = re.compile(
    r"(?:\b(?:not|no|never|haven't|hasn't|didn't|wasn't|weren't|without)\b|"
    r"未(?:执行|提交|启动|派发)|尚未|没有(?:执行|提交|启动|派发)|并未|并未执行)",
    re.IGNORECASE,
)


def _clause_around(text: str, start: int, end: int) -> str:
    """Return the single line/sentence clause containing ``[start, end)``."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end]
    rel_start = start - line_start
    rel_end = end - line_start
    left = max(
        (line.rfind(sep, 0, rel_start) for sep in (". ", "。", ";", "；", "!", "！")),
        default=-1,
    )
    right_candidates = [
        pos for sep in (". ", "。", ";", "；", "!", "！") if (pos := line.find(sep, rel_end)) != -1
    ]
    right = min(right_candidates) if right_candidates else len(line)
    return line[left + 1 : right]


def _detect_unverified_action_claims(
    reply_text: str,
    *,
    tool_trace: Sequence[Mapping[str, Any]],
    dispatched_runs: Sequence[Any],
) -> list[str]:
    """Return violated claim tags when Hermes asserts side effects with zero action execution."""
    if dispatched_runs:
        return []
    executed_or_inspected = any(
        str(entry.get("tool") or "") in (_ACTION_HERMES_TOOLS | _STATUS_RECEIPT_HERMES_TOOLS)
        and bool(entry.get("ok"))
        for entry in tool_trace
    )
    if executed_or_inspected:
        return []
    hits: list[str] = []
    for label, pattern in _UNVERIFIED_CLAIM_PATTERNS:
        for match in pattern.finditer(reply_text):
            clause = _clause_around(reply_text, match.start(), match.end())
            if _NEGATION_CLAUSE_RE.search(clause):
                continue
            hits.append(label)
            break
    return hits


def _run_hermes_router_turn(
    *,
    provider: LLMProvider,
    toolkit: HermesToolkit,
    initial_messages: Sequence[ChatMessage],
    max_steps: int,
    temperature: float,
) -> _HermesRouterOutcome:
    """Bounded read-only CoS routing turn over Hermes's control/read tools."""
    messages: list[ChatMessage] = list(initial_messages)
    tools = toolkit.tool_specs()
    pre_tool_hook = toolkit.as_pre_tool_hook()
    limit = max(1, max_steps)
    total_in = 0
    total_out = 0
    provider_calls = 0
    transient_retries = 0
    max_transient_retries = 2
    synthesis_prompt_appended = False
    stall_guard = _LoopStallGuard()
    pending_stall_halt: StallDecision | None = None

    while provider_calls < limit:
        stall_synthesizing = pending_stall_halt is not None
        breaker_synthesizing = (
            not stall_synthesizing
            and provider_calls == limit - 1
            and any(msg.role == "tool" for msg in messages)
        )
        synthesizing = stall_synthesizing or breaker_synthesizing
        if synthesizing and not synthesis_prompt_appended:
            synthesis_prompt_appended = True
            synthesis_msg = (
                pending_stall_halt.prompt_message
                if pending_stall_halt is not None
                else format_safety_circuit_breaker_prompt(limit)
            )
            messages.append(ChatMessage(role="user", content=synthesis_msg))
        step_tools: Sequence[ToolSpec] = () if synthesizing else tools
        provider_calls += 1
        try:
            resp = provider.complete(
                messages=messages,
                tools=step_tools,
                temperature=temperature,
            )
        except Exception as exc:  # noqa: BLE001 - preserve dispatched runs and token accounting
            if (
                transient_retries < max_transient_retries
                and _is_transient_provider_error(exc)
                and provider_calls < limit
            ):
                transient_retries += 1
                _invoke_sleep_transient_retry(transient_retries)
                continue
            return _HermesRouterOutcome(
                final_content="",
                steps_taken=provider_calls,
                stop_reason=f"provider_error: {exc}",
                total_input_tokens=total_in,
                total_output_tokens=total_out,
            )
        transient_retries = 0

        total_in += resp.usage.input_tokens
        total_out += resp.usage.output_tokens
        messages.append(
            ChatMessage(
                role="assistant",
                content=resp.content,
                tool_calls=resp.tool_calls,
            )
        )
        if synthesizing:
            if pending_stall_halt is not None:
                stall_stop = f"stalled:{pending_stall_halt.reason or 'unknown'}"
                return _HermesRouterOutcome(
                    final_content=resp.content,
                    steps_taken=provider_calls,
                    stop_reason=stall_stop,
                    total_input_tokens=total_in,
                    total_output_tokens=total_out,
                )
            return _HermesRouterOutcome(
                final_content=resp.content,
                steps_taken=provider_calls,
                stop_reason="completed" if resp.content.strip() else "safety_circuit_breaker",
                total_input_tokens=total_in,
                total_output_tokens=total_out,
            )
        if not resp.tool_calls:
            return _HermesRouterOutcome(
                final_content=resp.content,
                steps_taken=provider_calls,
                stop_reason="completed",
                total_input_tokens=total_in,
                total_output_tokens=total_out,
            )
        step_events: list[StallToolEvent] = []
        for tc in resp.tool_calls:
            allowed, reason = pre_tool_hook(tc.name, tc.arguments)
            if not allowed:
                output = f"BLOCKED: {reason}"
                tool_ok: bool | None = False
            else:
                trace_len_before = len(toolkit.tool_trace)
                output = toolkit.execute(tc.name, tc.arguments)
                tool_ok = (
                    bool(toolkit.tool_trace[-1].get("ok"))
                    if len(toolkit.tool_trace) > trace_len_before
                    else None
                )
            step_events.append(
                StallToolEvent(
                    tool_name=tc.name,
                    arguments=tc.arguments,
                    output=output,
                    ok=tool_ok,
                )
            )
            messages.append(
                ChatMessage(
                    role="tool",
                    content=output,
                    tool_call_id=tc.id,
                    name=tc.name,
                )
            )
        decision = stall_guard.record_step(step_events)
        if decision.action == "pivot" and provider_calls < limit - 1:
            messages.append(ChatMessage(role="user", content=decision.prompt_message))
        elif decision.action == "halt":
            pending_stall_halt = decision

    fallback_reason = (
        f"stalled:{pending_stall_halt.reason or 'unknown'}"
        if pending_stall_halt is not None
        else "safety_circuit_breaker"
    )
    return _HermesRouterOutcome(
        final_content="",
        steps_taken=provider_calls,
        stop_reason=fallback_reason,
        total_input_tokens=total_in,
        total_output_tokens=total_out,
    )


def run_hermes_driver_turn(
    *,
    config: HermesConfig,
    emit_live_tool_event: Callable[..., None],
    driver: AgentDriver,
    driver_opts: Mapping[str, Any],
    toolkit: HermesToolkit,
    orchestrator: WorkerOrchestrator | None,
    thread: HermesThread,
    effective_ws_root: Path | None,
    initial_messages: Sequence[ChatMessage],
    incremental_user_prompt: str,
    max_steps: int,
    on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> _HermesRouterOutcome:
    """Run one Hermes turn natively on an external CLI with ``HermesMcpBridge``."""
    if cancel_event is not None and cancel_event.is_set():
        return _HermesRouterOutcome(
            final_content="",
            steps_taken=0,
            stop_reason="cancelled",
            total_input_tokens=0,
            total_output_tokens=0,
        )

    temp_unbound_dir: Path | None = None
    if effective_ws_root is not None and effective_ws_root.is_dir():
        workspace_cwd = effective_ws_root.resolve()
        disable_native_tools = False
    else:
        temp_unbound_dir = Path(tempfile.mkdtemp(prefix="olympus-hermes-ro-"))
        workspace_cwd = temp_unbound_dir.resolve()
        disable_native_tools = True

    masked_host_paths: list[str] = []
    strip_olympus_home = False
    if (
        orchestrator is not None
        and orchestrator.config.enable_holdout_isolation
        and orchestrator.holdout_vault.root.is_dir()
    ):
        masked_host_paths = list(collect_mask_targets(orchestrator.holdout_vault.root))
        strip_olympus_home = True

    raw_driver_name = str(getattr(driver, "name", "") or "external").strip().lower()
    model_name = driver_opts.get("model")
    pi_provider = driver_opts.get("pi_provider")
    # Never silently downgrade thinking_level across retries or session rebuilds.
    thinking_level = driver_opts.get("thinking_level")
    context_window = driver_opts.get("context_window")

    session_dir: Path | None = None
    session_id: str | None = None
    if config.native_session_persistence:
        session_dir, session_id = _resolve_hermes_session_dir(
            olympus_home=config.olympus_home,
            workspace_root=effective_ws_root,
            thread_id=thread.thread_id,
            generation=thread.generation,
            driver_name=raw_driver_name,
            model=model_name,
            pi_provider=pi_provider,
        )

    has_native_session = False
    if session_dir is not None:
        has_native_session = _validate_or_reset_hermes_session_dir(
            session_dir=session_dir,
            thread_id=thread.thread_id,
            generation=thread.generation,
            driver_name=raw_driver_name,
            model=model_name,
            pi_provider=pi_provider,
        )

    system_parts = [
        msg.content.strip()
        for msg in initial_messages
        if msg.role == "system" and msg.content.strip()
    ]
    system_parts.append(_HERMES_NATIVE_MCP_ADDENDUM)
    system_prompt = "\n\n".join(system_parts)

    full_history_prompt = _render_hermes_history_prompt(
        initial_messages,
        fallback=incremental_user_prompt,
    )

    total_in = 0
    total_out = 0
    total_steps = 0
    transient_retries = 0
    max_transient_retries = 2
    rebuilt_after_resume_failure = False
    attempts = 0
    trace_start = len(toolkit.tool_trace)

    def _has_side_effect_tool_succeeded() -> bool:
        return any(
            entry.get("ok") is True and entry.get("tool") in _SIDE_EFFECT_HERMES_TOOLS
            for entry in toolkit.tool_trace[trace_start:]
        )

    def _publish_handle(handle: ActiveTurnHandle) -> None:
        if on_handle is not None:
            with contextlib.suppress(Exception):
                on_handle(handle)
        if cancel_event is not None and cancel_event.is_set():
            with contextlib.suppress(Exception):
                handle.cancel(reason="cancelled")

    def _on_tool_call(
        tool_name: str,
        arguments: dict[str, Any],
        output: str,
        ok: bool,
    ) -> None:
        emit_live_tool_event(
            thread=thread,
            toolkit=toolkit,
            orchestrator=orchestrator,
            tool_name=tool_name,
            arguments=arguments,
            output=output,
            ok=ok,
            tool_call_index=bridge.tool_calls_executed,
        )

    try:
        with HermesMcpBridge(
            toolkit=toolkit,
            max_tool_calls=max(1, max_steps),
            on_tool_call=_on_tool_call,
        ) as bridge:
            mcp_spec = McpServerSpec(
                name="olympus_hermes",
                transport="http",
                url=bridge.mcp_url,
                bearer_token_env_var="OLYMPUS_HERMES_MCP_TOKEN",
                description=(
                    "Olympus Hermes read-only project control-plane tools "
                    "(workflow discovery, worker orchestration, verification, and receipts)."
                ),
                exposure="direct",
                timeout_seconds=300,
            )
            extra_env = {
                "OLYMPUS_HERMES_MCP_TOKEN": bridge.token,
                "OLYMPUS_HERMES_MCP_URL": bridge.mcp_url,
            }

            while True:
                attempts += 1
                user_prompt = (
                    incremental_user_prompt
                    if has_native_session
                    else full_history_prompt
                )
                request = DriverTurnRequest(
                    workspace_path=workspace_cwd,
                    env_root=workspace_cwd,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    actor="hermes",
                    read_only=True,
                    disable_tools=disable_native_tools,
                    write_scope=[],
                    strict_scope=True,
                    isolation_profile="hermetic",
                    masked_host_paths=masked_host_paths,
                    strip_olympus_home=strip_olympus_home,
                    session_dir=session_dir,
                    session_id=session_id,
                    mcp_servers=[mcp_spec],
                    extra_env=extra_env,
                    host_exec_mode=False,
                    model=model_name,
                    pi_provider=pi_provider,
                    thinking_level=thinking_level,
                    context_window=context_window,
                )
                try:
                    turn_outcome = run_driver_turn_with_quota_history_guard(
                        driver,
                        request,
                        has_native_session=has_native_session,
                        full_history_prompt=full_history_prompt,
                        on_handle=_publish_handle,
                    )
                except Exception as exc:  # noqa: BLE001 - preserve dispatched runs and telemetry
                    if cancel_event is not None and cancel_event.is_set():
                        if session_dir is not None:
                            shutil.rmtree(session_dir, ignore_errors=True)
                        return _HermesRouterOutcome(
                            final_content="",
                            steps_taken=max(1, total_steps or attempts),
                            stop_reason="cancelled",
                            total_input_tokens=total_in,
                            total_output_tokens=total_out,
                        )
                    if not _has_side_effect_tool_succeeded():
                        if (
                            has_native_session
                            and not rebuilt_after_resume_failure
                            and session_dir is not None
                            and not _is_permanent_provider_failure(str(exc))
                        ):
                            shutil.rmtree(session_dir, ignore_errors=True)
                            has_native_session = False
                            rebuilt_after_resume_failure = True
                            continue
                        if (
                            transient_retries < max_transient_retries
                            and _is_transient_provider_error(exc)
                        ):
                            if not has_native_session and session_dir is not None:
                                shutil.rmtree(session_dir, ignore_errors=True)
                            transient_retries += 1
                            _invoke_sleep_transient_retry(transient_retries)
                            continue
                    return _HermesRouterOutcome(
                        final_content="",
                        steps_taken=max(1, total_steps or attempts),
                        stop_reason=f"provider_error: {exc}",
                        total_input_tokens=total_in,
                        total_output_tokens=total_out,
                    )

                total_in += turn_outcome.total_input_tokens
                total_out += turn_outcome.total_output_tokens
                total_steps += max(1, turn_outcome.steps_taken)

                is_cancelled = turn_outcome.stop_reason in _HERMES_CANCELLED_STOP_REASONS or (
                    cancel_event is not None and cancel_event.is_set()
                )
                if is_cancelled:
                    if session_dir is not None:
                        shutil.rmtree(session_dir, ignore_errors=True)
                    return _HermesRouterOutcome(
                        final_content=redact_secrets(turn_outcome.final_content),
                        steps_taken=max(1, total_steps),
                        stop_reason="cancelled",
                        total_input_tokens=total_in,
                        total_output_tokens=total_out,
                    )

                if not turn_outcome.completed:
                    if bridge.stall_halt is not None:
                        return _HermesRouterOutcome(
                            final_content=redact_secrets(turn_outcome.final_content),
                            steps_taken=max(1, total_steps, bridge.tool_calls_executed),
                            stop_reason=f"stalled:{bridge.stall_halt.reason or 'unknown'}",
                            total_input_tokens=total_in,
                            total_output_tokens=total_out,
                        )
                    if (
                        not _has_side_effect_tool_succeeded()
                        and not turn_outcome.final_content.strip()
                    ):
                        if (
                            has_native_session
                            and not rebuilt_after_resume_failure
                            and session_dir is not None
                            and "quota_fallback" not in turn_outcome.receipt
                            and not _is_permanent_provider_failure(turn_outcome.stop_reason)
                        ):
                            shutil.rmtree(session_dir, ignore_errors=True)
                            has_native_session = False
                            rebuilt_after_resume_failure = True
                            continue
                        if (
                            transient_retries < max_transient_retries
                            and _is_transient_stop_reason(turn_outcome.stop_reason)
                        ):
                            if not has_native_session and session_dir is not None:
                                shutil.rmtree(session_dir, ignore_errors=True)
                            transient_retries += 1
                            _invoke_sleep_transient_retry(transient_retries)
                            continue
                    return _HermesRouterOutcome(
                        final_content=redact_secrets(turn_outcome.final_content),
                        steps_taken=max(1, total_steps, bridge.tool_calls_executed),
                        stop_reason=f"provider_error: {turn_outcome.stop_reason}",
                        total_input_tokens=total_in,
                        total_output_tokens=total_out,
                    )

                if "quota_fallback" in turn_outcome.receipt:
                    if session_dir is not None:
                        shutil.rmtree(session_dir, ignore_errors=True)
                elif (
                    session_dir is not None
                    and turn_outcome.completed
                    and turn_outcome.native_session_persisted
                ):
                    _write_hermes_session_meta(
                        session_dir=session_dir,
                        thread_id=thread.thread_id,
                        generation=thread.generation,
                        driver_name=raw_driver_name,
                        model=model_name,
                        pi_provider=pi_provider,
                        session_id=turn_outcome.session_id or session_id,
                    )

                if bridge.stall_halt is not None:
                    final_stop = f"stalled:{bridge.stall_halt.reason or 'unknown'}"
                elif (
                    bridge.circuit_breaker_tripped
                    and not turn_outcome.final_content.strip()
                ):
                    final_stop = "safety_circuit_breaker"
                else:
                    final_stop = "completed"

                return _HermesRouterOutcome(
                    final_content=redact_secrets(turn_outcome.final_content),
                    steps_taken=max(1, total_steps, bridge.tool_calls_executed),
                    stop_reason=final_stop,
                    total_input_tokens=total_in,
                    total_output_tokens=total_out,
                )
    finally:
        if temp_unbound_dir is not None:
            shutil.rmtree(temp_unbound_dir, ignore_errors=True)

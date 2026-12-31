"""Web bridge projecting Global Zeus, Escalations, and Nyx Context into strict HTTP contracts.

All read operations tolerate an empty or uninitialized ``olympus_home`` without mutating
disk. Control-plane mutations (thread creation, escalation ack/resolve/override, profile
updates) operate cleanly even when no live LLM API key is configured.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from olympus.core.contracts import (
    ApprovalTarget,
    DelegationRecord,
    GoalSpec,
    ProjectIconSpec,
    ProjectRecord,
    RunStatus,
    UnresolvedBlockerInfo,
    ZeusAttachment,
    ZeusDigest,
    ZeusMessage,
    ZeusThread,
    new_id,
    utc_now,
)
from olympus.core.global_context import GlobalContextError
from olympus.core.global_contracts import (
    EscalationPacket,
    EscalationScope,
    EscalationStatus,
    FourAgentProgressSnapshot,
    build_default_blocked_options,
    fence_untrusted_data,
)
from olympus.core.global_store import (
    EscalationConflictError,
    EscalationNotFoundError,
    GlobalStore,
    GlobalStoreError,
    ProjectNotFoundError,
    open_sqlite_readonly,
)
from olympus.core.locale import build_assistant_locale_hint
from olympus.core.store import ConcurrencyConflictError, NotFoundError, RunStore
from olympus.harness.driver import ActiveTurnHandle, DriverImage, format_prompt_with_images
from olympus.memory.contracts import (
    DreamReport,
    LessonRecord,
    MemorySearchHit,
    NyxMemoryError,
    ZeusRulingOverride,
    redact_secrets,
)
from olympus.memory.dream import distill_pending_overrides, list_dream_reports
from olympus.memory.retrieval import hybrid_search
from olympus.memory.vault import NyxVault
from olympus.memory.verify import verify_vault
from olympus.providers.factory import build_provider
from olympus.providers.types import LLMProvider, MockLLMProvider
from olympus.session.attachments import ZeusAttachmentStore
from olympus.session.provisioning import ProjectProvisioner
from olympus.session.runner import extract_run_four_agent_progress_readonly
from olympus.session.zeus import (
    ZeusConfig,
    ZeusService,
    ZeusTurnCancelledError,
    discover_hermes_orchestrator_run_ids_readonly,
)
from olympus.session.zeus_contracts import AsyncDelegationCompletionEvent
from olympus.web.project_git_diff import collect_project_git_diff
from olympus.web.project_icons import (
    read_custom_project_icon,
    remove_custom_project_icon_file,
    save_custom_project_icon,
)
from olympus.web.supervisor import RunSupervisor
from olympus.web.zeus_completion_report import (
    build_completion_summary_prompts,
    build_deterministic_completion_report,
    completion_report_message_id,
    extract_completion_dossier,
    reconcile_completion_markdown,
)
from olympus.web.zeus_schemas import (
    ArchiveProjectRequest,
    CancelZeusTurnRequest,
    CreateZeusThreadRequest,
    EscalationListResponse,
    EscalationOverrideResponse,
    EscalationResolveResponse,
    EscalationResponse,
    EscalationView,
    NyxContextStatusResponse,
    NyxDocListResponse,
    NyxDocResponse,
    NyxDocSummary,
    NyxDreamReportSummary,
    NyxOverrideEntryView,
    NyxOverridesResponse,
    NyxSearchHitView,
    NyxSearchRequest,
    NyxSearchResponse,
    NyxVerifySummary,
    OverrideEscalationRequest,
    ProjectGitDiffResponse,
    RenameProjectRequest,
    ResolveEscalationRequest,
    SendZeusMessageRequest,
    SteerZeusThreadRequest,
    SymmetricOptionView,
    UpdateNyxProjectRequest,
    UpdateProfileRequest,
    UpdateProjectAliasesRequest,
    UpdateProjectIconRequest,
    UpdateZeusRuntimeConfigRequest,
    UpdateZeusThreadRequest,
    UpsertNyxLessonRequest,
    ZeusAttachmentRef,
    ZeusAttachmentUploadResponse,
    ZeusAttachmentView,
    ZeusBudgetSummary,
    ZeusDelegationView,
    ZeusDigestListResponse,
    ZeusDigestResponse,
    ZeusDigestView,
    ZeusDriverStatus,
    ZeusEngineStatusResponse,
    ZeusHandoffRequest,
    ZeusMessageView,
    ZeusProjectIconView,
    ZeusProjectListResponse,
    ZeusProjectMessagesResponse,
    ZeusProjectResponse,
    ZeusProjectRunSummary,
    ZeusProjectView,
    ZeusQueuedMessageView,
    ZeusRuntimeConfig,
    ZeusRuntimeConfigResponse,
    ZeusSideChatRequest,
    ZeusSideChatResponse,
    ZeusSteerMode,
    ZeusSteerResponse,
    ZeusStreamSnapshot,
    ZeusThreadDetailResponse,
    ZeusThreadListResponse,
    ZeusThreadResponse,
    ZeusThreadState,
    ZeusThreadSummary,
    ZeusTurnAcceptedResponse,
    ZeusTurnStatus,
    ZeusTurnStatusResponse,
)

_ACTIVE_DELEGATION_STATUSES: frozenset[str] = frozenset(
    {"dispatched", "running", "awaiting_human"}
)
_FOUR_AGENT_PROBE_DELEGATION_STATUSES: frozenset[str] = frozenset(
    {"dispatched", "running", "awaiting_human", "paused", "pending", "queued"}
)
_CANCELLED_STOP_REASONS: frozenset[str] = frozenset({"cancelled", "pi_aborted"})
_SIDE_CHAT_CACHE_MAX_ENTRIES = 64
_SIDE_CHAT_CACHE_TTL_SECONDS = 600.0


logger = logging.getLogger(__name__)


def _project_attachment(item: ZeusAttachment) -> ZeusAttachmentView:
    return ZeusAttachmentView(
        attachment_id=item.attachment_id,
        name=item.name,
        mime_type=item.mime_type,
        size_bytes=item.size_bytes,
        url=item.url,
    )


@dataclass(frozen=True)
class _QueuedTurnEntry:
    queue_id: str
    thread_id: str
    message: str
    mode: ZeusSteerMode
    created_at: str
    attachments: tuple[ZeusAttachment, ...] = ()
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    record_only: bool = False
    target_project_slug: str | None = None
    router_provider: str | None = None
    router_model: str | None = None
    idle_distill_minutes: int | None = None
    locale: Literal["zh", "en"] | None = None

    def to_view(self) -> ZeusQueuedMessageView:
        return ZeusQueuedMessageView(
            queue_id=self.queue_id,
            thread_id=self.thread_id,
            message=self.message,
            mode=self.mode,
            attachments=[_project_attachment(item) for item in self.attachments],
            created_at=self.created_at,
        )
_ACTIVE_RUN_STATUSES: frozenset[str] = frozenset(
    {
        RunStatus.CREATED.value,
        RunStatus.ALIGNING.value,
        RunStatus.DESIGNING.value,
        RunStatus.PLANNING.value,
        RunStatus.AWAITING_HUMAN.value,
        RunStatus.RUNNING.value,
    }
)


def _iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _mtime_iso(path: Path) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat()


def _extract_project_description(vault: NyxVault, slug: str) -> str:
    try:
        path = vault.project_path(slug)
        if not path.is_file():
            return ""
        text = vault.read_project(slug, max_chars=600)
    except (NyxMemoryError, GlobalContextError, OSError):
        return ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("---"):
            continue
        return line[:240]
    return ""


def _rel_path_from_home(path_str: str, olympus_home: Path) -> str:
    try:
        candidate = Path(path_str).resolve()
        if candidate.is_relative_to(olympus_home):
            return candidate.relative_to(olympus_home).as_posix()
    except (OSError, ValueError):
        pass
    return path_str


def _probe_drivers() -> list[ZeusDriverStatus]:
    """Probe built-in external coding agent drivers using the canonical catalog roster."""
    from olympus.harness.catalog import builtin_driver_availability_probes

    results: list[ZeusDriverStatus] = []
    for name, fn in builtin_driver_availability_probes():
        try:
            avail = bool(fn())
            detail = "available" if avail else "not found on PATH"
        except Exception as exc:  # noqa: BLE001 - defensive probe
            avail = False
            detail = str(exc) or exc.__class__.__name__
        results.append(ZeusDriverStatus(name=name, available=avail, detail=detail))
    return results


_DIRECTIVE_PREFIX_RE = re.compile(r"^(?:/[a-zA-Z0-9_-]+|@[a-zA-Z0-9._-]+)\s+")
_FRONTMATTER_RE = re.compile(r"^---\s*\n.*?\n---\s*\n?", re.DOTALL)
_DEFAULT_THREAD_TITLES = frozenset({"", "zeus"})


def _derive_thread_title(message: str, *, max_chars: int = 42) -> str:
    """Deterministically extract a short readable chapter title from the first user message."""
    cleaned = message.strip()
    while True:
        updated = _DIRECTIVE_PREFIX_RE.sub("", cleaned, count=1).strip()
        if updated == cleaned:
            break
        cleaned = updated
    if not cleaned:
        cleaned = message.strip()
    first_line = next((line.strip() for line in cleaned.splitlines() if line.strip()), "")
    if not first_line:
        return "Zeus"
    first_line = re.sub(r"^[#>*\-\s`]+", "", first_line)
    first_line = re.sub(r"\s+", " ", first_line).strip()
    if not first_line:
        return "Zeus"
    clause = re.split(r"[。！？!?]|(?:\.\s+)", first_line, maxsplit=1)[0].strip()
    candidate = clause or first_line
    if len(candidate) > max_chars:
        candidate = candidate[: max_chars - 1].rstrip(" ,.;:，；：") + "…"
    return candidate or "Zeus"


def _build_doc_preview(raw_text: str, *, max_chars: int = 240) -> str:
    """Extract clean plain-text preview lines for Nyx sticky-note cards."""
    stripped = _FRONTMATTER_RE.sub("", raw_text).strip()
    if not stripped:
        return ""
    lines: list[str] = []
    for raw_line in stripped.splitlines():
        line = re.sub(r"^#{1,6}\s+", "", raw_line).strip()
        if not line:
            continue
        lines.append(line)
        if sum(len(item) for item in lines) >= max_chars:
            break
    joined = "\n".join(lines)
    if len(joined) > max_chars:
        return joined[: max_chars - 1].rstrip() + "…"
    return joined


def _safe_read_preview(path: Path, *, max_chars: int = 240) -> str:
    if not path.is_file() or path.is_symlink():
        return ""
    with contextlib.suppress(OSError, UnicodeDecodeError):
        return _build_doc_preview(path.read_text(encoding="utf-8"), max_chars=max_chars)
    return ""


_MAX_SYNC_CACHE_ENTRIES = 512


class _WeakLock:
    """Weak-referenceable mutex wrapper for zero-leak per-entity lock pools."""

    __slots__ = ("_lock", "__weakref__")

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if timeout < 0:
            return self._lock.acquire(blocking=blocking)
        return self._lock.acquire(blocking=blocking, timeout=timeout)

    def release(self) -> None:
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()

    def __enter__(self) -> _WeakLock:
        self._lock.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._lock.release()


def _derive_escalation_stage_label(packet: EscalationPacket) -> str:
    pause_kind = (packet.pause_kind or "").strip().lower()
    gate = (packet.gate or "").strip().lower()
    category = (packet.category or "").strip().lower()
    if pause_kind == "verification_stop_loss":
        return "Stop-Loss"
    if gate == "spec" or packet.spec_preview is not None or pause_kind == "spec_approval":
        return "Align"
    if gate == "design" or pause_kind == "design_approval":
        return "Design"
    if gate in ("verify", "verification", "delivery") or pause_kind in (
        "verify",
        "verification",
        "delivery",
    ):
        return "Verify"
    if pause_kind in ("clarify", "clarification") or category in ("clarify", "clarification"):
        return "Clarify"
    if category == "failed" and bool(packet.raw_error.strip()):
        return "Retry"
    if pause_kind == "blocked" or category == "blocked":
        return "Blocked"
    return "Execute"


def _derive_delegation_stage_label(
    record: DelegationRecord,
    progress: FourAgentProgressSnapshot | None,
) -> str:
    if progress is not None:
        phase = (progress.active_phase or "").strip().lower()
        if phase in {
            "decompose",
            "investigate",
            "debate",
            "synthesize",
            "ready",
            "research",
            "propose",
            "critique",
            "align",
            "spec",
        }:
            return "Align"
        if phase in {"verify", "verification", "delivery"}:
            return "Verify"
        if phase in {"stop_loss", "verification_stop_loss"}:
            return "Stop-Loss"
    status = (record.status or "").strip().lower()
    if status == "awaiting_human":
        return "Awaiting Human"
    if status in {"running", "dispatched"}:
        return "Execute"
    if status in {"queued", "pending"}:
        return "Queued"
    if status == "completed":
        return "Completed"
    if status == "failed":
        return "Failed"
    return "Execute"


def _set_bounded_cache(cache: dict[str, Any], key: str, value: Any) -> None:
    if key in cache:
        cache.pop(key, None)
    cache[key] = value
    while len(cache) > _MAX_SYNC_CACHE_ENTRIES:
        cache.pop(next(iter(cache)), None)


class ZeusWebBridge:
    """Thread-safe service adapter bridging Zeus, Escalations, and Nyx Vault to HTTP/SSE."""

    def __init__(
        self,
        *,
        olympus_home: Path | str,
        workspace_root: Path | str,
        store: RunStore,
        supervisor: RunSupervisor,
        zeus_service_factory: Callable[..., Any] | None = None,
        completion_report_timeout_seconds: float = 45.0,
    ) -> None:
        self.olympus_home = Path(olympus_home).expanduser().resolve()
        self.workspace_root = Path(workspace_root).expanduser().resolve()
        self.run_store = store
        self.supervisor = supervisor
        self._zeus_service_factory = zeus_service_factory
        self._completion_report_timeout_seconds = max(
            0.5, float(completion_report_timeout_seconds)
        )
        self._lock = threading.Lock()
        self._thread_cond = threading.Condition(self._lock)
        self._runtime_config_lock = threading.Lock()
        self._side_chat_cache_lock = threading.Lock()
        self._side_chat_cache: dict[str, tuple[float, ZeusSideChatResponse]] = {}
        self._delegation_sync_locks: weakref.WeakValueDictionary[str, _WeakLock] = (
            weakref.WeakValueDictionary()
        )
        self._delegation_sync_last: dict[str, float] = {}
        self._delegation_db_sig: dict[
            str, tuple[tuple[int, int] | None, tuple[int, int] | None]
        ] = {}
        self._resolving_delegations: set[str] = set()
        self._escalation_locks: weakref.WeakValueDictionary[str, _WeakLock] = (
            weakref.WeakValueDictionary()
        )
        self._project_db_cache_key: (
            tuple[int, tuple[int, int] | None, tuple[int, int] | None] | None
        ) = None
        self._project_db_paths_cache: tuple[Path, ...] = ()
        self._turns: dict[str, ZeusTurnStatus] = {}
        self._active_turn_by_thread: dict[str, str] = {}
        self._active_handle_by_thread: dict[str, tuple[str, ActiveTurnHandle]] = {}
        self._cancel_events_by_turn: dict[str, threading.Event] = {}
        self._cancel_reason_by_turn: dict[str, str] = {}
        self._queued_by_thread: dict[str, list[_QueuedTurnEntry]] = {}
        self._pending_completions_by_thread: dict[str, list[AsyncDelegationCompletionEvent]] = {}
        self._active_completion_threads: set[str] = set()
        self._reported_completion_ids: set[str] = set()
        self._thread_locale_by_thread: dict[str, str] = {}
        self._distilling_threads: set[str] = set()
        self._version = 0
        self._worker_threads: set[threading.Thread] = set()
        self._sweeper_stop = threading.Event()
        self._sweeper_thread: threading.Thread | None = None

    @property
    def runtime_config_path(self) -> Path:
        return self.olympus_home / "zeus_runtime.json"

    def get_runtime_config(self) -> ZeusRuntimeConfig:
        """Read Zeus runtime configuration (read-only safe; returns defaults if missing)."""
        if not self.runtime_config_path.is_file():
            return ZeusRuntimeConfig()
        try:
            raw = json.loads(self.runtime_config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return ZeusRuntimeConfig.model_validate(raw)
        except Exception:  # noqa: BLE001 - corrupt config degrades to safe defaults
            return ZeusRuntimeConfig()
        return ZeusRuntimeConfig()

    def update_runtime_config(
        self, req: UpdateZeusRuntimeConfigRequest
    ) -> ZeusRuntimeConfigResponse:
        with self._runtime_config_lock:
            current = self.get_runtime_config()
            fields_set = req.model_fields_set
            updates: dict[str, Any] = {}
            if "idle_distill_minutes" in fields_set and req.idle_distill_minutes is not None:
                updates["idle_distill_minutes"] = int(req.idle_distill_minutes)
            if (
                "auto_pull_project_drawer" in fields_set
                and req.auto_pull_project_drawer is not None
            ):
                updates["auto_pull_project_drawer"] = bool(req.auto_pull_project_drawer)
            if req.clear_router:
                updates["router_provider"] = None
                updates["router_model"] = None
            else:
                if "router_provider" in fields_set:
                    cleaned_p = (req.router_provider or "").strip()
                    updates["router_provider"] = cleaned_p or None
                if "router_model" in fields_set:
                    cleaned_m = (req.router_model or "").strip()
                    updates["router_model"] = cleaned_m or None
            updated = current.model_copy(update=updates)
            self.olympus_home.mkdir(parents=True, exist_ok=True)
            payload = (
                json.dumps(updated.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
            )
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=self.olympus_home,
                    prefix=".zeus_runtime.",
                    suffix=".tmp",
                    delete=False,
                ) as fh:
                    fh.write(payload)
                    tmp_path = Path(fh.name)
                os.replace(tmp_path, self.runtime_config_path)
                tmp_path = None
            finally:
                if tmp_path is not None:
                    with contextlib.suppress(OSError):
                        tmp_path.unlink()
        self._bump_version()
        return ZeusRuntimeConfigResponse(config=updated)

    def start_idle_sweeper(
        self,
        *,
        interval_seconds: float = 30.0,
        delegation_sync_interval_seconds: float = 2.5,
    ) -> None:
        """Start background idle-distillation & delegation-sync sweeper thread (idempotent)."""
        with self._lock:
            if self._sweeper_thread is not None and self._sweeper_thread.is_alive():
                return
            self._sweeper_stop.clear()

            idle_every = max(1.0, float(interval_seconds))
            sync_every = max(0.5, min(float(delegation_sync_interval_seconds), idle_every))

            def _loop() -> None:
                last_idle = time.monotonic()
                while not self._sweeper_stop.wait(sync_every):
                    with contextlib.suppress(Exception):
                        self.sync_active_delegations(
                            min_interval_seconds=0.0,
                            force=True,
                            allow_llm_summary=True,
                        )
                    now_mono = time.monotonic()
                    if now_mono - last_idle >= idle_every:
                        last_idle = now_mono
                        with contextlib.suppress(Exception):
                            self.sweep_idle_threads()

            thread = threading.Thread(
                target=_loop,
                name="zeus-idle-distill-sweeper",
                daemon=True,
            )
            self._sweeper_thread = thread
            thread.start()

    @staticmethod
    def _db_file_sig(
        db_path: Path,
    ) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
        def _stat_pair(path: Path) -> tuple[int, int] | None:
            try:
                st = path.stat()
                return (st.st_mtime_ns, st.st_size)
            except OSError:
                return None

        return (_stat_pair(db_path), _stat_pair(Path(f"{db_path}-wal")))

    def sync_active_delegations(
        self,
        *,
        thread_id: str | None = None,
        project_id: str | None = None,
        min_interval_seconds: float = 1.5,
        force: bool = False,
        allow_llm_summary: bool = False,
    ) -> int:
        """Reconcile active background delegations against project RunStores and escalations.

        Uses per-``delegation_id`` fine-grained weak-referenced locks so syncing Project A
        never blocks Project B from syncing or resolving escalations concurrently. Non-forced
        HTTP read paths acquire each delegation lock non-blockingly and skip LLM summarization
        to stay sub-5ms.
        """
        if not self.global_db_path.is_file():
            return 0
        scope_key = f"thread:{thread_id or '*'}|project:{project_id or '*'}"
        now_mono = time.monotonic()
        with self._lock:
            last_ts = self._delegation_sync_last.get(scope_key, 0.0)
            if (
                not force
                and min_interval_seconds > 0
                and (now_mono - last_ts) < min_interval_seconds
            ):
                return 0

        try:
            ro_store = self._readonly_store()
            all_delegations = ro_store.list_delegations(
                zeus_thread_id=thread_id,
                project_id=project_id,
            )
        except Exception:  # noqa: BLE001 - defensive read-only probe
            return 0

        with self._lock:
            resolving_ids = set(self._resolving_delegations)

        active_statuses = {
            "queued",
            "pending",
            "dispatched",
            "running",
            "awaiting_human",
            "paused",
        }
        candidates = [
            d
            for d in all_delegations
            if d.status in active_statuses
            and (d.dispatched_run_ids or d.target_hermes_thread_id)
            and d.delegation_id not in resolving_ids
        ]
        if not candidates:
            with self._lock:
                _set_bounded_cache(self._delegation_sync_last, scope_key, now_mono)
            return 0

        state_dir_map = self._project_state_dir_map(ro_store)
        runnable: list[
            tuple[DelegationRecord, tuple[tuple[int, int] | None, tuple[int, int] | None]]
        ] = []
        for d in candidates:
            if d.project_id:
                sdir = state_dir_map.get(d.project_id)
            elif d.kind == "general_scratch":
                sdir = self.olympus_home / "scratch" / d.delegation_id / "state"
            else:
                sdir = None
            if sdir is None:
                continue
            db_path = sdir / "olympus.db"
            if not db_path.is_file():
                continue
            sig = self._db_file_sig(db_path)
            with self._lock:
                cached_sig = self._delegation_db_sig.get(d.delegation_id)
            if cached_sig == sig:
                continue
            runnable.append((d, sig))
        if not runnable:
            with self._lock:
                _set_bounded_cache(self._delegation_sync_last, scope_key, now_mono)
            return 0

        try:
            if allow_llm_summary or self._zeus_service_factory is not None:
                zeus = self._build_zeus_service(control_plane=True)
            else:
                zeus = ZeusService(
                    provider=MockLLMProvider(),
                    config=ZeusConfig(
                        olympus_home=self.olympus_home,
                        record_only=True,
                    ),
                )
        except Exception:  # noqa: BLE001 - offline/unconfigured fallback
            return 0

        changed = 0
        skipped_locked = False
        for d, sig in runnable:
            del_lock = self._delegation_sync_lock_for(d.delegation_id)
            if not del_lock.acquire(blocking=force):
                skipped_locked = True
                continue
            try:
                with self._lock:
                    if d.delegation_id in self._resolving_delegations:
                        continue
                    if self._delegation_db_sig.get(d.delegation_id) == sig:
                        continue
                pre_store = self._readonly_store()
                pre_del = pre_store.find_delegation(d.delegation_id) or d
                pre_esc_count = len(
                    pre_store.list_escalations(delegation_id=d.delegation_id)
                )
                pre_prog = self._probe_delegation_four_agent_progress(
                    pre_del, state_dir_map
                )
                pre_prog_key = (
                    (pre_prog.round_index, pre_prog.active_phase)
                    if pre_prog is not None
                    else None
                )
                pre_state = (
                    pre_del.status,
                    pre_esc_count,
                    pre_del.summary,
                    pre_prog_key,
                    tuple(pre_del.dispatched_run_ids),
                )

                with contextlib.suppress(Exception):
                    res = zeus.refresh_delegation(
                        d.delegation_id,
                        allow_llm_summary=allow_llm_summary,
                    )
                    with self._lock:
                        _set_bounded_cache(self._delegation_db_sig, d.delegation_id, sig)
                    new_status = str(res.get("status") or pre_del.status)
                    post_store = self._readonly_store()
                    post_esc_count = len(
                        post_store.list_escalations(delegation_id=d.delegation_id)
                    )
                    post_del = post_store.find_delegation(d.delegation_id)
                    post_summary = (
                        post_del.summary if post_del is not None else pre_del.summary
                    )
                    post_prog = self._probe_delegation_four_agent_progress(
                        post_del or pre_del, state_dir_map
                    )
                    post_prog_key = (
                        (post_prog.round_index, post_prog.active_phase)
                        if post_prog is not None
                        else None
                    )
                    post_run_ids = tuple(
                        post_del.dispatched_run_ids
                        if post_del is not None
                        else pre_del.dispatched_run_ids
                    )
                    if (
                        new_status,
                        post_esc_count,
                        post_summary,
                        post_prog_key,
                        post_run_ids,
                    ) != pre_state:
                        changed += 1
                    if (
                        pre_del.status not in ("completed", "failed")
                        and new_status in ("completed", "failed")
                        and post_del is not None
                        and post_del.project_id
                    ):
                        has_active_esc = any(
                            e.status in ("open", "awaiting_user")
                            for e in post_store.list_escalations(
                                delegation_id=post_del.delegation_id
                            )
                        )
                        if not has_active_esc:
                            proj = post_store.find_project(post_del.project_id)
                            if proj is not None:
                                self.enqueue_delegation_completion_report(
                                    AsyncDelegationCompletionEvent(
                                        project=proj,
                                        delegation_id=post_del.delegation_id,
                                        zeus_thread_id=post_del.zeus_thread_id,
                                        status=(
                                            "completed" if new_status == "completed" else "failed"
                                        ),
                                        objective=post_del.objective,
                                        assistant_reply=post_del.summary,
                                        summary=post_del.summary,
                                        hermes_thread_id=post_del.target_hermes_thread_id,
                                        merged_run_ids=tuple(post_del.dispatched_run_ids),
                                    )
                                )
            finally:
                del_lock.release()

        if not skipped_locked:
            with self._lock:
                _set_bounded_cache(self._delegation_sync_last, scope_key, time.monotonic())

        if changed > 0:
            self._bump_version()
        return changed

    def stop_idle_sweeper(self) -> None:
        """Signal the background idle sweeper to stop cleanly."""
        self._sweeper_stop.set()
        with self._lock:
            thread = self._sweeper_thread
            self._sweeper_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def sweep_idle_threads(
        self,
        *,
        now: datetime | None = None,
        use_llm: bool = True,
    ) -> list[ZeusDigestView]:
        """Distill any idle Zeus thread whose current generation passed idle_distill_minutes."""
        if not self.global_db_path.is_file():
            return []
        cfg = self.get_runtime_config()
        if cfg.idle_distill_minutes <= 0:
            return []
        store = self._readonly_store()
        threads = store.list_zeus_threads()
        created: list[ZeusDigestView] = []
        zeus: ZeusService | None = None
        for thread in threads:
            with self._lock:
                active_tid = self._active_turn_by_thread.get(thread.thread_id)
                active_t = self._turns.get(active_tid) if active_tid else None
                if (
                    (active_t is not None and active_t.status == "running")
                    or bool(self._queued_by_thread.get(thread.thread_id))
                    or thread.thread_id in self._distilling_threads
                ):
                    continue
                self._distilling_threads.add(thread.thread_id)
            try:
                latest_msg = store.get_latest_zeus_message(
                    thread.thread_id, generation=thread.generation
                )
                if latest_msg is None:
                    continue
                if store.find_zeus_digest(thread.thread_id, thread.generation) is not None:
                    continue
                if zeus is None:
                    zeus = self._build_zeus_service(
                        control_plane=True,
                        router_provider_name=cfg.router_provider,
                        router_model=cfg.router_model,
                        idle_distill_minutes=cfg.idle_distill_minutes,
                    )
                effective_use_llm = use_llm and not isinstance(
                    zeus.router_provider or zeus.provider, MockLLMProvider
                )
                digest = zeus.distill_if_idle(
                    thread_id=thread.thread_id,
                    idle_minutes=cfg.idle_distill_minutes,
                    trigger="idle_auto",
                    now=now,
                    use_llm=effective_use_llm,
                )
                if digest is not None:
                    created.append(self._project_digest(digest))
            finally:
                with self._lock:
                    self._distilling_threads.discard(thread.thread_id)
        if created:
            self._bump_version()
        return created

    def _delegation_sync_lock_for(self, delegation_id: str) -> _WeakLock:
        with self._lock:
            lock = self._delegation_sync_locks.get(delegation_id)
            if lock is None:
                lock = _WeakLock()
                self._delegation_sync_locks[delegation_id] = lock
            return lock

    def _escalation_lock_for(self, escalation_id: str) -> _WeakLock:
        with self._lock:
            lock = self._escalation_locks.get(escalation_id)
            if lock is None:
                lock = _WeakLock()
                self._escalation_locks[escalation_id] = lock
            return lock

    # ---- Store / Vault / Factory helpers ------------------------------------

    @property
    def global_db_path(self) -> Path:
        return self.olympus_home / "global.db"

    def _readonly_store(self) -> GlobalStore:
        return GlobalStore(self.global_db_path, read_only=True)

    def _writable_store(self) -> GlobalStore:
        return GlobalStore(self.global_db_path, read_only=False)

    def _vault(self) -> NyxVault:
        return NyxVault(self.olympus_home)

    def _bump_version(self) -> None:
        with self._lock:
            self._version += 1

    def _invoke_service_factory(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        record_only: bool = False,
        control_plane: bool = False,
    ) -> ZeusService:
        assert self._zeus_service_factory is not None
        available_kwargs: dict[str, Any] = {
            "olympus_home": self.olympus_home,
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "record_only": record_only,
            "control_plane": control_plane,
            "on_delegation_completion": self._handle_async_delegation_completion,
        }
        sig = inspect.signature(self._zeus_service_factory)
        params = sig.parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            svc = self._zeus_service_factory(**available_kwargs)
        else:
            filtered = {k: v for k, v in available_kwargs.items() if k in params}
            svc = self._zeus_service_factory(**filtered)
        existing_stores = getattr(svc, "extra_run_stores", None)
        if isinstance(existing_stores, tuple) and self.run_store not in existing_stores:
            svc.extra_run_stores = (self.run_store, *existing_stores)
        return svc  # type: ignore[no-any-return]

    def _resolve_live_provider(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
    ) -> LLMProvider:
        requested = (provider or "").strip().lower()
        if requested == "mock":
            return MockLLMProvider(model_name=model or "mock-model")
        kwargs: dict[str, Any] = {
            "provider": provider or "auto",
            "project_providers_path": self.workspace_root / ".olympus" / "providers.json",
        }
        if model:
            kwargs["model"] = model
        if base_url:
            kwargs["base_url"] = base_url
        return build_provider(**kwargs)

    def _build_zeus_service(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        record_only: bool = False,
        control_plane: bool = False,
        router_provider_name: str | None = None,
        router_model: str | None = None,
        idle_distill_minutes: int | None = None,
    ) -> ZeusService:
        if self._zeus_service_factory is not None:
            return self._invoke_service_factory(
                provider=provider,
                model=model,
                base_url=base_url,
                record_only=record_only,
                control_plane=control_plane,
            )
        runtime_cfg = self.get_runtime_config()
        eff_idle = (
            runtime_cfg.idle_distill_minutes
            if idle_distill_minutes is None
            else int(idle_distill_minutes)
        )
        eff_router_provider = (
            router_provider_name
            if router_provider_name is not None
            else runtime_cfg.router_provider
        )
        eff_router_model = (
            router_model if router_model is not None else runtime_cfg.router_model
        )

        from olympus.harness.catalog import load_role_model_defaults
        from olympus.harness.driver_provider import resolve_control_plane_provider

        role_defaults = load_role_model_defaults(self.olympus_home)
        eff_provider, eff_model = role_defaults.resolve_primary_api_provider(
            provider=provider,
            model=model,
        )
        exec_drivers = role_defaults.resolve_execution_drivers()

        llm_provider: LLMProvider
        if control_plane:
            try:
                llm_provider = resolve_control_plane_provider(
                    role_defaults,
                    provider=provider,
                    model=model,
                    base_url=base_url,
                    workspace_root=self.workspace_root,
                    api_provider_builder=self._resolve_live_provider,
                )
            except Exception:  # noqa: BLE001 - unconfigured provider is expected in offline mode
                llm_provider = MockLLMProvider()
        else:
            llm_provider = resolve_control_plane_provider(
                role_defaults,
                provider=provider,
                model=model,
                base_url=base_url,
                workspace_root=self.workspace_root,
                api_provider_builder=self._resolve_live_provider,
            )

        router_llm: LLMProvider | None = None
        if eff_router_provider or eff_router_model:
            # Never leak main provider's custom base_url (e.g., local proxy/vLLM) to a
            # heterogeneous router_provider whose API key comes from its own env var.
            same_vendor = eff_router_provider is None or (
                eff_provider is not None
                and eff_router_provider.strip().lower() == eff_provider.strip().lower()
            )
            router_base_url = base_url if same_vendor else None
            with contextlib.suppress(Exception):
                router_llm = self._resolve_live_provider(
                    provider=eff_router_provider,
                    model=eff_router_model,
                    base_url=router_base_url,
                )

        return ZeusService(
            provider=llm_provider,
            router_provider=router_llm,
            on_delegation_completion=self._handle_async_delegation_completion,
            config=ZeusConfig(
                olympus_home=self.olympus_home,
                record_only=record_only,
                idle_distill_minutes=eff_idle,
                stage_driver=exec_drivers.stage_driver,
                worker_driver=exec_drivers.worker_driver,
                reviewer_driver=exec_drivers.reviewer_driver,
                pi_provider=exec_drivers.pi_provider,
                thinking_level=exec_drivers.thinking_level,
                execution_drivers=exec_drivers,
                extra_run_stores=(self.run_store,),
            ),
        )

    # ---- Projections --------------------------------------------------------

    def _project_slug_map(self, store: GlobalStore) -> dict[str, str]:
        return {p.project_id: p.slug for p in store.list_projects(include_archived=True)}

    def _project_state_dir_map(self, store: GlobalStore) -> dict[str, Path]:
        return {
            p.project_id: Path(p.state_dir)
            for p in store.list_projects(include_archived=True)
            if p.state_dir
        }

    def _probe_delegation_four_agent_progress(
        self,
        record: DelegationRecord,
        state_dir_map: dict[str, Path] | None,
    ) -> FourAgentProgressSnapshot | None:
        if (
            record.status not in _FOUR_AGENT_PROBE_DELEGATION_STATUSES
            or not record.dispatched_run_ids
        ):
            return None
        state_dir: Path | None = None
        if record.project_id and state_dir_map:
            state_dir = state_dir_map.get(record.project_id)
        elif record.kind == "general_scratch":
            state_dir = self.olympus_home / "scratch" / record.delegation_id / "state"
        if state_dir is None:
            return None
        db_path = state_dir / "olympus.db"
        if not db_path.is_file():
            return None
        run_statuses: dict[str, str] = {}
        try:
            with contextlib.closing(open_sqlite_readonly(db_path, timeout=2.0)) as conn:
                placeholders = ",".join("?" for _ in record.dispatched_run_ids)
                rows = conn.execute(
                    f"SELECT run_id, status FROM runs WHERE run_id IN ({placeholders})",
                    tuple(record.dispatched_run_ids),
                ).fetchall()
                for row in rows:
                    run_statuses[str(row["run_id"])] = str(row["status"] or "").lower()
        except (sqlite3.Error, OSError):
            return None
        terminal_statuses = {"completed", "cancelled", "failed"}
        for run_id in reversed(record.dispatched_run_ids):
            if not run_id:
                continue
            status = run_statuses.get(run_id)
            if not status or status in terminal_statuses:
                continue
            try:
                raw = extract_run_four_agent_progress_readonly(db_path, run_id)
                if raw is not None:
                    return FourAgentProgressSnapshot.model_validate(raw)
            except Exception:  # noqa: BLE001 - strictly read-only defensive probe
                continue
        return None

    def _probe_spec_unresolved_blockers(
        self, packet: EscalationPacket
    ) -> list[UnresolvedBlockerInfo]:
        """Read-only fallback to project unresolved blockers for non-four-agent gate_spec cards."""
        if packet.gate != "spec" or not packet.run_id or not packet.project_id:
            return []
        try:
            project = self._readonly_store().find_project(packet.project_id)
            if project is None or not project.state_dir:
                return []
            db_path = Path(project.state_dir) / "olympus.db"
            if not db_path.is_file():
                return []
            with contextlib.closing(open_sqlite_readonly(db_path, timeout=2.0)) as conn:
                row = conn.execute(
                    "SELECT spec_json FROM runs WHERE run_id = ?",
                    (packet.run_id,),
                ).fetchone()
                if row is None or not row["spec_json"]:
                    return []
                spec = GoalSpec.model_validate_json(str(row["spec_json"]))
                approved_row = conn.execute(
                    "SELECT decision FROM approvals "
                    "WHERE run_id = ? AND target = ? AND target_id = ? AND target_hash = ? "
                    "ORDER BY rowid DESC LIMIT 1",
                    (
                        packet.run_id,
                        ApprovalTarget.GOAL_SPEC.value,
                        spec.spec_id,
                        spec.content_hash,
                    ),
                ).fetchone()
                if approved_row is not None and str(approved_row["decision"]) in (
                    "approved",
                    "accept_risk",
                ):
                    return []
                return spec.unresolved_blocker_items()
        except Exception:  # noqa: BLE001 - strictly read-only defensive probe
            return []

    def _project_escalation(
        self,
        packet: EscalationPacket,
        slug_map: dict[str, str],
    ) -> EscalationView:
        projected_options = list(packet.options)
        if (
            packet.status == "awaiting_user"
            and not projected_options
            and (packet.category == "blocked" or packet.pause_kind == "blocked")
        ):
            projected_options = build_default_blocked_options()
        projected_blockers: list[UnresolvedBlockerInfo] = []
        is_handoff_retry_card = (
            packet.category == "failed"
            and bool(packet.raw_error.strip())
            and any(opt.option_id == "hold_for_now" for opt in projected_options)
        )
        if is_handoff_retry_card:
            projected_blockers = []
        elif packet.spec_preview is not None:
            if packet.spec_preview.unresolved_blockers:
                projected_blockers = list(packet.spec_preview.unresolved_blockers)
            else:
                for fork in packet.spec_preview.decision_forks:
                    if not fork.blocking:
                        continue
                    if (fork.chosen_answer or "").strip() or (fork.chosen_option_id or "").strip():
                        continue
                    rec = next(
                        (opt.label for opt in fork.options if opt.is_recommended),
                        fork.options[0].label if fork.options else None,
                    )
                    projected_blockers.append(
                        UnresolvedBlockerInfo(
                            decision_id=fork.decision_id,
                            topic=fork.topic,
                            default_assumption=rec,
                            impact=fork.why_human_must_decide,
                        )
                    )
        elif packet.gate == "spec" and packet.run_id:
            projected_blockers = self._probe_spec_unresolved_blockers(packet)
        return EscalationView(
            escalation_id=packet.escalation_id,
            delegation_id=packet.delegation_id,
            zeus_thread_id=packet.zeus_thread_id,
            project_id=packet.project_id,
            project_slug=slug_map.get(packet.project_id) if packet.project_id else None,
            stage_label=_derive_escalation_stage_label(packet),
            hermes_thread_id=packet.hermes_thread_id,
            run_id=packet.run_id,
            gate=packet.gate,
            artifact_hash=packet.artifact_hash,
            pause_kind=packet.pause_kind,
            category=packet.category,
            risk_tier=packet.risk_tier,
            scope=packet.scope,
            status=packet.status,
            round_index=packet.round_index,
            question_summary=packet.question_summary,
            raw_error=packet.raw_error,
            recommended_option_id=packet.recommended_option_id,
            options=[
                SymmetricOptionView(
                    option_id=opt.option_id,
                    label=opt.label,
                    summary=opt.summary,
                    failure_cost=opt.failure_cost,
                    is_do_nothing_baseline=opt.is_do_nothing_baseline,
                )
                for opt in projected_options
            ],
            spec_preview=packet.spec_preview,
            unresolved_blockers=projected_blockers,
            hermes_evidence=list(packet.hermes_evidence),
            known_limitations=list(packet.known_limitations),
            residual_risk=packet.residual_risk,
            ruling_request_id=packet.ruling_request_id,
            resolution_source=packet.resolution_source,
            grounding_refs=list(packet.grounding_refs),
            ruling_payload=dict(packet.ruling_payload),
            profile_rule_suggestion=packet.profile_rule_suggestion,
            ack_at=_iso(packet.ack_at),
            stale_after_seconds=packet.stale_after_seconds,
            created_at=_iso(packet.created_at) or "",
            updated_at=_iso(packet.updated_at) or "",
            applied_at=_iso(packet.applied_at),
        )

    def _resolve_delegation_dispatched_run_ids(
        self,
        record: DelegationRecord,
        state_dir_map: dict[str, Path] | None,
    ) -> list[str]:
        dispatched = list(record.dispatched_run_ids)
        if (
            not record.target_hermes_thread_id
            or record.status not in _FOUR_AGENT_PROBE_DELEGATION_STATUSES
        ):
            return dispatched
        state_dir: Path | None = None
        if record.project_id and state_dir_map:
            state_dir = state_dir_map.get(record.project_id)
        elif record.kind == "general_scratch":
            state_dir = self.olympus_home / "scratch" / record.delegation_id / "state"
        if state_dir is None:
            return dispatched
        db_path = state_dir / "olympus.db"
        if not db_path.is_file():
            return dispatched
        discovered = discover_hermes_orchestrator_run_ids_readonly(
            db_path,
            record.target_hermes_thread_id,
            since_iso=record.created_at.isoformat(),
        )
        if not discovered:
            return dispatched
        return list(dict.fromkeys([*dispatched, *discovered]))

    def _project_delegation(
        self,
        record: DelegationRecord,
        slug_map: dict[str, str],
        state_dir_map: dict[str, Path] | None = None,
    ) -> ZeusDelegationView:
        progress = self._probe_delegation_four_agent_progress(record, state_dir_map)
        return ZeusDelegationView(
            delegation_id=record.delegation_id,
            zeus_thread_id=record.zeus_thread_id,
            project_id=record.project_id,
            project_slug=slug_map.get(record.project_id) if record.project_id else None,
            stage_label=_derive_delegation_stage_label(record, progress),
            kind=record.kind,
            objective=record.objective,
            status=record.status,
            hermes_thread_id=record.target_hermes_thread_id,
            dispatched_run_ids=self._resolve_delegation_dispatched_run_ids(
                record, state_dir_map
            ),
            four_agent_progress=progress,
            summary=record.summary or None,
            created_at=_iso(record.created_at) or "",
            updated_at=_iso(record.updated_at) or "",
        )

    def _project_message(self, msg: ZeusMessage) -> ZeusMessageView:
        metadata: dict[str, Any] = {
            "seq": msg.seq,
            "generation": msg.generation,
            "token_usage": dict(msg.token_usage),
            "delegation_ids": [d.delegation_id for d in msg.delegations],
        }
        return ZeusMessageView(
            message_id=msg.message_id,
            thread_id=msg.thread_id,
            generation=msg.generation,
            role=msg.role,
            content=msg.content,
            project_id=msg.project_id,
            project_slug=msg.project_slug,
            attachments=[_project_attachment(item) for item in msg.attachments],
            tool_calls=[dict(item) for item in msg.tool_trace],
            metadata=metadata,
            created_at=_iso(msg.created_at) or "",
        )

    def _project_digest(self, digest: ZeusDigest) -> ZeusDigestView:
        return ZeusDigestView(
            digest_id=digest.digest_id,
            thread_id=digest.thread_id,
            generation=digest.generation,
            trigger=digest.trigger,
            summary_markdown=digest.summary_markdown,
            decisions=list(digest.decisions),
            project_highlights={k: list(v) for k, v in digest.project_highlights.items()},
            open_loops=list(digest.open_loops),
            message_count=digest.message_count,
            first_message_at=_iso(digest.first_message_at),
            last_message_at=_iso(digest.last_message_at),
            created_at=_iso(digest.created_at) or "",
        )

    def _thread_runtime_state(
        self, thread_id: str
    ) -> tuple[ZeusTurnStatus | None, list[ZeusQueuedMessageView]]:
        with self._lock:
            turn_id = self._active_turn_by_thread.get(thread_id)
            active_turn: ZeusTurnStatus | None = None
            if turn_id is not None:
                turn = self._turns.get(turn_id)
                if turn is not None and turn.status == "running":
                    active_turn = turn.model_copy(deep=True)
            entries = self._queued_by_thread.get(thread_id)
            queued = [entry.to_view() for entry in entries] if entries else []
            return active_turn, queued

    def _active_turn_for_thread(self, thread_id: str) -> ZeusTurnStatus | None:
        with self._lock:
            turn_id = self._active_turn_by_thread.get(thread_id)
            if turn_id is None:
                return None
            turn = self._turns.get(turn_id)
            if turn is None or turn.status != "running":
                return None
            return turn.model_copy(deep=True)

    def _queued_views_for_thread(self, thread_id: str) -> list[ZeusQueuedMessageView]:
        with self._lock:
            entries = self._queued_by_thread.get(thread_id)
            if not entries:
                return []
            return [entry.to_view() for entry in entries]

    def _enqueue_locked(self, entry: _QueuedTurnEntry) -> None:
        queue = self._queued_by_thread.setdefault(entry.thread_id, [])
        if entry.mode == "steer":
            insert_at = 0
            while insert_at < len(queue) and queue[insert_at].mode == "steer":
                insert_at += 1
            queue.insert(insert_at, entry)
        else:
            queue.append(entry)

    def _reserve_turn_locked(self, thread_id: str) -> tuple[ZeusTurnStatus, threading.Event]:
        now_iso = utc_now().isoformat()
        turn_id = new_id("zturn")
        turn = ZeusTurnStatus(
            turn_id=turn_id,
            thread_id=thread_id,
            status="running",
            created_at=now_iso,
            updated_at=now_iso,
        )
        cancel_event = threading.Event()
        self._turns[turn_id] = turn
        self._active_turn_by_thread[thread_id] = turn_id
        self._cancel_events_by_turn[turn_id] = cancel_event
        self._version += 1
        return turn, cancel_event

    def _release_reserved_turn_locked(self, thread_id: str, turn_id: str) -> None:
        self._turns.pop(turn_id, None)
        self._cancel_events_by_turn.pop(turn_id, None)
        if self._active_turn_by_thread.get(thread_id) == turn_id:
            self._active_turn_by_thread.pop(thread_id, None)
        self._version += 1

    def _maybe_derive_thread_title(
        self, thread_id: str, existing_title: str, clean_message: str
    ) -> None:
        if existing_title.strip().lower() in _DEFAULT_THREAD_TITLES:
            derived = _derive_thread_title(clean_message)
            if derived.lower() not in _DEFAULT_THREAD_TITLES:
                with contextlib.suppress(GlobalStoreError, ValueError):
                    self._writable_store().update_zeus_thread_title(thread_id, derived)
                    self._bump_version()

    def _spawn_turn_worker(
        self,
        *,
        turn_id: str,
        entry: _QueuedTurnEntry,
        cancel_event: threading.Event,
    ) -> None:
        worker = threading.Thread(
            target=self._run_turn_worker,
            kwargs={
                "initial_turn_id": turn_id,
                "initial_entry": entry,
                "initial_cancel_event": cancel_event,
            },
            name=f"zeus-turn-{turn_id}",
            daemon=True,
        )
        with self._lock:
            self._worker_threads.add(worker)
        worker.start()

    def _project_thread_summary(
        self,
        thread: ZeusThread,
        *,
        pending_escalation_count: int,
        active_turn: ZeusTurnStatus | None | Literal["__unset__"] = "__unset__",
    ) -> ZeusThreadSummary:
        resolved_turn = (
            self._active_turn_for_thread(thread.thread_id)
            if active_turn == "__unset__"
            else active_turn
        )
        status: ZeusThreadState
        if resolved_turn is not None:
            status = "running"
        elif pending_escalation_count > 0:
            status = "awaiting_user"
        else:
            status = "idle"
        return ZeusThreadSummary(
            thread_id=thread.thread_id,
            title=thread.title,
            status=status,
            pinned=thread.pinned,
            generation=thread.generation,
            message_count=thread.message_count,
            created_at=_iso(thread.created_at) or "",
            updated_at=_iso(thread.updated_at) or "",
            active_turn_id=resolved_turn.turn_id if resolved_turn is not None else None,
            pending_escalation_count=pending_escalation_count,
        )

    def _count_active_runs_for_project(self, project: ProjectRecord) -> int:
        active_run_ids: set[str] = set()

        def _is_countably_active(status: str, workflow_name: str) -> bool:
            if status not in _ACTIVE_RUN_STATUSES:
                return False
            # An idle hermes_orchestrator shell in 'created' status has no active workers yet.
            return not (workflow_name == "hermes_orchestrator" and status == "created")

        with contextlib.suppress(Exception):
            runs = self.run_store.list_runs(
                workspace_root=project.root_path,
                limit=None,
                include_archived=False,
            )
            for row in runs:
                if _is_countably_active(
                    str(row.get("status") or ""),
                    str(row.get("workflow_name") or ""),
                ):
                    active_run_ids.add(str(row["run_id"]))

        sub_db = Path(project.state_dir) / "olympus.db"
        if sub_db.is_file():
            same_db = False
            with contextlib.suppress(OSError):
                same_db = sub_db.resolve() == Path(self.run_store.db_path).resolve()
            if not same_db:
                with (
                    contextlib.suppress(sqlite3.Error, OSError),
                    contextlib.closing(open_sqlite_readonly(sub_db, timeout=2.0)) as conn,
                ):
                    rows = conn.execute(
                        "SELECT run_id, status, workflow_name FROM runs"
                    ).fetchall()
                    for row in rows:
                        if _is_countably_active(
                            str(row["status"] or ""),
                            str(row["workflow_name"] or ""),
                        ):
                            active_run_ids.add(str(row["run_id"]))
        return len(active_run_ids)

    def _collect_project_recent_runs(
        self,
        project: ProjectRecord,
        *,
        delegations: list[DelegationRecord],
        escalations: list[EscalationPacket],
        limit: int = 20,
    ) -> list[ZeusProjectRunSummary]:
        pending_esc_run_ids = {
            e.run_id
            for e in escalations
            if e.run_id
            and e.scope == "user_inbox"
            and e.status == "awaiting_user"
            and (e.project_id is None or e.project_id == project.project_id)
        }
        run_to_delegation: dict[str, str] = {}
        for d in sorted(
            (item for item in delegations if item.project_id == project.project_id),
            key=lambda item: (item.updated_at, item.delegation_id),
        ):
            for rid in d.dispatched_run_ids:
                if rid:
                    run_to_delegation[rid] = d.delegation_id

        by_run_id: dict[str, ZeusProjectRunSummary] = {}

        def _ingest_row(row: Mapping[str, Any]) -> None:
            run_id = str(row.get("run_id") or "").strip()
            if not run_id:
                return
            status = str(row.get("status") or "").strip()
            workflow_name = str(row.get("workflow_name") or "").strip()
            if workflow_name == "hermes_orchestrator" and status == "created":
                return
            title = str(row.get("title") or "").strip() or run_id
            updated_at = _iso(row.get("updated_at")) or _iso(row.get("created_at")) or ""
            created_at = _iso(row.get("created_at")) or ""
            candidate = ZeusProjectRunSummary(
                run_id=run_id,
                title=title,
                status=status,
                workflow_name=workflow_name,
                updated_at=updated_at,
                created_at=created_at,
                has_pending_escalation=(run_id in pending_esc_run_ids),
                delegation_id=run_to_delegation.get(run_id),
            )
            existing = by_run_id.get(run_id)
            if existing is None or candidate.updated_at > existing.updated_at:
                by_run_id[run_id] = candidate

        with contextlib.suppress(Exception):
            runs = self.run_store.list_runs(
                workspace_root=project.root_path,
                limit=max(limit * 2, 20),
                include_archived=True,
            )
            for row in runs:
                _ingest_row(row)

        sub_db = Path(project.state_dir) / "olympus.db"
        if sub_db.is_file():
            same_db = False
            with contextlib.suppress(OSError):
                same_db = sub_db.resolve() == Path(self.run_store.db_path).resolve()
            if not same_db:
                with (
                    contextlib.suppress(sqlite3.Error, OSError),
                    contextlib.closing(open_sqlite_readonly(sub_db, timeout=2.0)) as conn,
                ):
                    rows = conn.execute(
                        """
                        SELECT run_id, title, status, workflow_name, created_at, updated_at
                        FROM runs
                        ORDER BY updated_at DESC, rowid DESC
                        LIMIT ?
                        """,
                        (max(limit * 2, 20),),
                    ).fetchall()
                    for row in rows:
                        _ingest_row(dict(row))

        ordered = sorted(
            by_run_id.values(),
            key=lambda item: (item.updated_at, item.created_at, item.run_id),
            reverse=True,
        )
        return ordered[:limit]

    def _project_project_view(
        self,
        project: ProjectRecord,
        *,
        vault: NyxVault,
        delegations: list[DelegationRecord],
        escalations: list[EscalationPacket],
        message_counts: dict[str, int] | None = None,
    ) -> ZeusProjectView:
        active_del_count = sum(
            1
            for d in delegations
            if d.project_id == project.project_id and d.status in _ACTIVE_DELEGATION_STATUSES
        )
        active_run_count = self._count_active_runs_for_project(project)
        pending_esc_count = sum(
            1
            for e in escalations
            if e.project_id == project.project_id
            and e.scope == "user_inbox"
            and e.status == "awaiting_user"
        )
        recent_runs = self._collect_project_recent_runs(
            project,
            delegations=delegations,
            escalations=escalations,
        )
        latest_run_id: str | None = None
        proj_delegations = sorted(
            (d for d in delegations if d.project_id == project.project_id and d.dispatched_run_ids),
            key=lambda d: (d.updated_at, d.delegation_id),
            reverse=True,
        )
        if proj_delegations:
            latest_run_id = proj_delegations[0].dispatched_run_ids[-1]
        if latest_run_id is None and recent_runs:
            latest_run_id = recent_runs[0].run_id
        return ZeusProjectView(
            project_id=project.project_id,
            slug=project.slug,
            name=project.name,
            root_path=project.root_path,
            description=_extract_project_description(vault, project.slug),
            default_workspace_mode=project.default_workspace_mode,
            aliases=list(project.aliases),
            icon=self._project_icon_view(project),
            message_count=(message_counts or {}).get(project.project_id, 0),
            is_archived=(project.status == "archived"),
            updated_at=_iso(project.updated_at) or "",
            active_delegation_count=active_del_count,
            active_run_count=active_run_count,
            pending_escalation_count=pending_esc_count,
            latest_run_id=latest_run_id,
            recent_runs=recent_runs,
        )

    @staticmethod
    def _project_icon_view(project: ProjectRecord) -> ZeusProjectIconView:
        icon = project.icon
        if icon.kind == "preset":
            return ZeusProjectIconView(
                kind="preset",
                preset_name=icon.preset_name,
                preset_color=icon.preset_color or "slate",
            )
        if icon.kind == "custom" and icon.filename:
            ver = f"?v={quote(icon.version, safe='')}" if icon.version else ""
            return ZeusProjectIconView(
                kind="custom",
                custom_url=f"/api/zeus/projects/{quote(project.slug, safe='')}/icon{ver}",
            )
        return ZeusProjectIconView(kind="default")

    # ---- Zeus APIs ----------------------------------------------------------

    def list_threads(self) -> ZeusThreadListResponse:
        store = self._readonly_store()
        threads = store.list_zeus_threads()
        pending_escs = store.list_escalations(scope="user_inbox", status="awaiting_user")
        pending_by_thread: dict[str, int] = {}
        for esc in pending_escs:
            pending_by_thread[esc.zeus_thread_id] = pending_by_thread.get(esc.zeus_thread_id, 0) + 1
        return ZeusThreadListResponse(
            threads=[
                self._project_thread_summary(
                    t,
                    pending_escalation_count=pending_by_thread.get(t.thread_id, 0),
                )
                for t in threads
            ]
        )

    def create_thread(self, req: CreateZeusThreadRequest) -> ZeusThreadResponse:
        store = self._writable_store()
        existing = store.list_zeus_threads()
        title = (req.title or "").strip() or "Zeus"
        created = store.get_or_create_zeus_thread(
            thread_id=new_id("zeus"),
            title=title,
            pinned=not existing,
        )
        self._bump_version()
        return ZeusThreadResponse(
            thread=self._project_thread_summary(created, pending_escalation_count=0)
        )

    def get_thread_detail(self, thread_id: str) -> ZeusThreadDetailResponse:
        # Reconcile active background delegations against project RunStores (throttled)
        # so paused runs (e.g. Stage 1 four-agent gate_spec) materialize escalations
        # automatically in Web mode without requiring CLI refresh_delegation.
        self.sync_active_delegations(thread_id=thread_id)
        # Snapshot in-memory turn/queue state under lock *before* reading SQLite so
        # callers that observe active_turn=None and queued_messages=[] are guaranteed
        # to see all messages committed before the worker cleared the active turn.
        active_turn, queued_messages = self._thread_runtime_state(thread_id)
        store = self._readonly_store()
        thread = store.find_zeus_thread(thread_id)
        if thread is None:
            raise NotFoundError(f"Zeus thread '{thread_id}' not found")
        slug_map = self._project_slug_map(store)
        state_dir_map = self._project_state_dir_map(store)
        messages = store.list_zeus_messages(thread_id)
        delegations = store.list_delegations(zeus_thread_id=thread_id)
        escalations = store.list_escalations(zeus_thread_id=thread_id)
        digests = store.list_zeus_digests(thread_id=thread_id, limit=20)
        pending_count = sum(
            1 for e in escalations if e.scope == "user_inbox" and e.status == "awaiting_user"
        )
        return ZeusThreadDetailResponse(
            thread=self._project_thread_summary(
                thread,
                pending_escalation_count=pending_count,
                active_turn=active_turn,
            ),
            messages=[self._project_message(m) for m in messages],
            delegations=[
                self._project_delegation(d, slug_map, state_dir_map) for d in delegations
            ],
            escalations=[self._project_escalation(e, slug_map) for e in escalations],
            digests=[self._project_digest(d) for d in digests],
            active_turn=active_turn,
            queued_messages=queued_messages,
        )

    def rename_thread(
        self, thread_id: str, req: UpdateZeusThreadRequest
    ) -> ZeusThreadResponse:
        clean_title = req.title.strip()
        if not clean_title:
            raise ValueError("Zeus thread title must be non-empty")
        store = self._writable_store()
        try:
            updated = store.update_zeus_thread_title(thread_id, clean_title)
        except GlobalStoreError as exc:
            raise NotFoundError(f"Zeus thread '{thread_id}' not found") from exc
        pending_count = sum(
            1
            for e in store.list_escalations(zeus_thread_id=thread_id)
            if e.scope == "user_inbox" and e.status == "awaiting_user"
        )
        self._bump_version()
        return ZeusThreadResponse(
            thread=self._project_thread_summary(updated, pending_escalation_count=pending_count)
        )

    def handoff_thread(
        self, thread_id: str, req: ZeusHandoffRequest
    ) -> ZeusThreadResponse:
        store = self._readonly_store()
        current = store.find_zeus_thread(thread_id)
        if current is None:
            raise NotFoundError(f"Zeus thread '{thread_id}' not found")
        with self._lock:
            existing_turn_id = self._active_turn_by_thread.get(thread_id)
            if existing_turn_id is not None:
                existing_turn = self._turns.get(existing_turn_id)
                if existing_turn is not None and existing_turn.status == "running":
                    raise ConcurrencyConflictError(
                        f"Zeus thread '{thread_id}' has an active turn ({existing_turn_id}); "
                        "wait for it to settle before handoff."
                    )
            if self._queued_by_thread.get(thread_id):
                raise ConcurrencyConflictError(
                    f"Zeus thread '{thread_id}' has queued follow-up messages; "
                    "wait for them to drain before handoff."
                )

        messages = store.list_zeus_messages(thread_id)
        summary_text = (req.summary or "").strip()
        if not summary_text:
            safe_title = redact_secrets(current.title)
            lines = [
                f"# Handoff · {safe_title}",
                "",
                f"- Previous chapter: `{current.thread_id}`",
                f"- Messages: {len(messages)}",
                f"- Handed off at: {utc_now().isoformat()}",
            ]
            if messages:
                lines.append("")
                lines.append("## Recent context")
                for msg in messages[-4:]:
                    snippet = redact_secrets(re.sub(r"\s+", " ", msg.content.strip()))
                    if len(snippet) > 160:
                        snippet = snippet[:159].rstrip() + "…"
                    lines.append(f"- **{msg.role}**: {snippet}")
            summary_text = "\n".join(lines) + "\n"

        vault = self._vault()
        try:
            vault.write_handoff(summary_text, mode="replace")
        except (NyxMemoryError, GlobalContextError) as exc:
            raise ValueError(str(exc)) from exc

        wstore = self._writable_store()
        next_title = (req.next_title or "").strip() or "Zeus"
        created = wstore.get_or_create_zeus_thread(
            thread_id=new_id("zeus"),
            title=next_title,
            pinned=True,
        )
        promoted = wstore.promote_zeus_thread_head(created.thread_id)
        self._bump_version()
        return ZeusThreadResponse(
            thread=self._project_thread_summary(promoted, pending_escalation_count=0)
        )

    def _attachment_store(self) -> ZeusAttachmentStore:
        return ZeusAttachmentStore(self.olympus_home)

    def upload_attachment(
        self,
        data: bytes,
        *,
        filename: str | None = None,
    ) -> ZeusAttachmentUploadResponse:
        saved = self._attachment_store().save_pending(data, filename=filename)
        return ZeusAttachmentUploadResponse(attachment=_project_attachment(saved))

    def read_attachment(self, attachment_id: str) -> tuple[bytes, str, bool]:
        return self._attachment_store().read_attachment(attachment_id)

    def _claim_request_attachments(
        self,
        thread_id: str,
        refs: Sequence[ZeusAttachmentRef],
    ) -> tuple[tuple[ZeusAttachment, ...], list[DriverImage]]:
        if not refs:
            return (), []
        claimed_pairs = self._attachment_store().claim_attachments(
            thread_id,
            [(item.attachment_id, item.name) for item in refs],
        )
        attachments = tuple(att for att, _ in claimed_pairs)
        driver_images = [
            DriverImage(path=path, mime_type=att.mime_type, name=att.name)
            for att, path in claimed_pairs
        ]
        return attachments, driver_images

    def send_message(
        self,
        thread_id: str,
        req: SendZeusMessageRequest,
    ) -> ZeusTurnAcceptedResponse:
        clean_message = req.message.strip()
        if not clean_message and not req.attachments:
            raise ValueError("Zeus message must be non-empty")
        store = self._readonly_store()
        existing_thread = store.find_zeus_thread(thread_id)
        if existing_thread is None:
            raise NotFoundError(f"Zeus thread '{thread_id}' not found")

        with self._lock:
            existing_turn_id = self._active_turn_by_thread.get(thread_id)
            if existing_turn_id is not None:
                existing_turn = self._turns.get(existing_turn_id)
                if existing_turn is not None and existing_turn.status == "running":
                    raise ConcurrencyConflictError(
                        f"Zeus thread '{thread_id}' already has an active turn "
                        f"({existing_turn_id})"
                    )
            turn, cancel_event = self._reserve_turn_locked(thread_id)
            turn_snap = turn.model_copy(deep=True)

        try:
            claimed_attachments, _ = self._claim_request_attachments(
                thread_id, req.attachments
            )
            title_seed = clean_message or (
                f"[Image] {claimed_attachments[0].name}" if claimed_attachments else ""
            )
            entry = _QueuedTurnEntry(
                queue_id=new_id("zqueue"),
                thread_id=thread_id,
                message=clean_message,
                mode="queue",
                created_at=utc_now().isoformat(),
                attachments=claimed_attachments,
                provider=req.provider,
                model=req.model,
                base_url=req.base_url,
                record_only=req.record_only,
                target_project_slug=req.target_project_slug,
                router_provider=req.router_provider,
                router_model=req.router_model,
                idle_distill_minutes=req.idle_distill_minutes,
                locale=req.locale,
            )
            self._maybe_derive_thread_title(thread_id, existing_thread.title, title_seed)
            if req.locale:
                with self._lock:
                    self._thread_locale_by_thread[thread_id] = req.locale
            self._spawn_turn_worker(
                turn_id=turn.turn_id,
                entry=entry,
                cancel_event=cancel_event,
            )
        except BaseException:
            with self._lock:
                self._release_reserved_turn_locked(thread_id, turn.turn_id)
            raise
        return ZeusTurnAcceptedResponse(turn=turn_snap)

    def steer_thread(
        self,
        thread_id: str,
        req: SteerZeusThreadRequest,
    ) -> ZeusSteerResponse:
        clean_message = req.message.strip()
        if not clean_message and not req.attachments:
            raise ValueError("Zeus message must be non-empty")
        store = self._readonly_store()
        existing_thread = store.find_zeus_thread(thread_id)
        if existing_thread is None:
            raise NotFoundError(f"Zeus thread '{thread_id}' not found")

        claimed_attachments, driver_images = self._claim_request_attachments(
            thread_id, req.attachments
        )
        title_seed = clean_message or (
            f"[Image] {claimed_attachments[0].name}" if claimed_attachments else ""
        )

        entry = _QueuedTurnEntry(
            queue_id=new_id("zqueue"),
            thread_id=thread_id,
            message=clean_message,
            mode=req.mode,
            created_at=utc_now().isoformat(),
            attachments=claimed_attachments,
            provider=req.provider,
            model=req.model,
            base_url=req.base_url,
            record_only=req.record_only,
            target_project_slug=req.target_project_slug,
            router_provider=req.router_provider,
            router_model=req.router_model,
            idle_distill_minutes=req.idle_distill_minutes,
            locale=req.locale,
        )

        candidate_handle: ActiveTurnHandle | None = None
        existing_turn_id: str | None = None
        started_turn: tuple[ZeusTurnStatus, threading.Event] | None = None

        with self._lock:
            active_tid = self._active_turn_by_thread.get(thread_id)
            active_turn = self._turns.get(active_tid) if active_tid is not None else None
            if active_turn is None or active_turn.status != "running" or active_tid is None:
                started_turn = self._reserve_turn_locked(thread_id)
                started_snap = started_turn[0].model_copy(deep=True)
            elif req.mode == "queue":
                self._enqueue_locked(entry)
                self._version += 1
                return ZeusSteerResponse(
                    action="queued",
                    turn=active_turn.model_copy(deep=True),
                    queued_message=entry.to_view(),
                )
            else:
                existing_turn_id = active_tid
                handle_pair = self._active_handle_by_thread.get(thread_id)
                cancel_ev = self._cancel_events_by_turn.get(active_tid)
                if (
                    handle_pair is not None
                    and handle_pair[0] == active_tid
                    and (cancel_ev is None or not cancel_ev.is_set())
                ):
                    candidate_handle = handle_pair[1]

        if started_turn is not None:
            self._maybe_derive_thread_title(thread_id, existing_thread.title, title_seed)
            if req.locale:
                with self._lock:
                    self._thread_locale_by_thread[thread_id] = req.locale
            self._spawn_turn_worker(
                turn_id=started_turn[0].turn_id,
                entry=entry,
                cancel_event=started_turn[1],
            )
            return ZeusSteerResponse(action="started", turn=started_snap)

        if candidate_handle is not None and existing_turn_id is not None:
            supports = False
            with contextlib.suppress(Exception):
                supports = bool(candidate_handle.supports_steer)
            if supports:
                steered = False
                with contextlib.suppress(Exception):
                    steer_fn: Any = candidate_handle.steer
                    steer_params = inspect.signature(steer_fn).parameters
                    if "images" in steer_params:
                        steered = bool(
                            steer_fn(
                                clean_message,
                                source="user_web",
                                images=driver_images,
                            )
                        )
                    else:
                        steer_text = format_prompt_with_images(
                            clean_message, driver_images
                        )
                        steered = bool(
                            candidate_handle.steer(steer_text, source="user_web")
                        )
                if steered:
                    wstore = self._writable_store()
                    if req.locale is not None:
                        wstore.update_zeus_thread_locale(thread_id, req.locale)
                    latest_thread = wstore.get_zeus_thread(thread_id)
                    with self._lock:
                        cur = self._turns.get(existing_turn_id)
                        proj_id = cur.resolved_project_id if cur is not None else None
                        proj_slug = cur.resolved_project_slug if cur is not None else None
                    steered_msg = wstore.append_zeus_message(
                        thread_id=thread_id,
                        role="user",
                        content=clean_message,
                        attachments=claimed_attachments,
                        generation=latest_thread.generation,
                        project_id=proj_id,
                        project_slug=proj_slug,
                    )
                    with self._lock:
                        cur = self._turns.get(existing_turn_id)
                        if cur is not None:
                            updated = cur.model_copy(
                                update={
                                    "steer_count": cur.steer_count + 1,
                                    "updated_at": utc_now().isoformat(),
                                }
                            )
                            self._turns[existing_turn_id] = updated
                            turn_snap: ZeusTurnStatus | None = updated.model_copy(deep=True)
                        else:
                            turn_snap = None
                        self._version += 1
                    return ZeusSteerResponse(
                        action="steered",
                        turn=turn_snap,
                        message_id=steered_msg.message_id,
                    )

        # Native steer unavailable or returned False: degrade gracefully to soft steer.
        cancel_handle: ActiveTurnHandle | None = None
        started_fallback: tuple[ZeusTurnStatus, threading.Event] | None = None
        fallback_snap: ZeusTurnStatus | None = None

        with self._lock:
            active_tid = self._active_turn_by_thread.get(thread_id)
            active_turn = self._turns.get(active_tid) if active_tid is not None else None
            if active_turn is None or active_turn.status != "running" or active_tid is None:
                started_fallback = self._reserve_turn_locked(thread_id)
                fallback_snap = started_fallback[0].model_copy(deep=True)
            else:
                self._enqueue_locked(entry)
                cancel_ev = self._cancel_events_by_turn.get(active_tid)
                if cancel_ev is not None:
                    cancel_ev.set()
                self._cancel_reason_by_turn[active_tid] = "soft_steer"
                updated = active_turn.model_copy(
                    update={
                        "cancel_requested": True,
                        "updated_at": utc_now().isoformat(),
                    }
                )
                self._turns[active_tid] = updated
                fallback_snap = updated.model_copy(deep=True)
                handle_pair = self._active_handle_by_thread.get(thread_id)
                if handle_pair is not None and handle_pair[0] == active_tid:
                    cancel_handle = handle_pair[1]
                self._version += 1

        if started_fallback is not None:
            self._maybe_derive_thread_title(thread_id, existing_thread.title, title_seed)
            if req.locale:
                with self._lock:
                    self._thread_locale_by_thread[thread_id] = req.locale
            self._spawn_turn_worker(
                turn_id=started_fallback[0].turn_id,
                entry=entry,
                cancel_event=started_fallback[1],
            )
            return ZeusSteerResponse(action="started", turn=fallback_snap)

        if cancel_handle is not None:
            with contextlib.suppress(Exception):
                cancel_handle.cancel(reason="soft_steer")

        return ZeusSteerResponse(
            action="soft_steered",
            turn=fallback_snap,
            queued_message=entry.to_view(),
        )

    def cancel_turn(
        self,
        turn_id: str,
        req: CancelZeusTurnRequest | None = None,
    ) -> ZeusTurnStatusResponse:
        reason = (
            req.reason.strip()
            if req is not None and req.reason is not None and req.reason.strip()
            else "user_cancelled"
        )
        clear_queue = bool(req.clear_queue) if req is not None else False
        cancel_handle: ActiveTurnHandle | None = None

        with self._lock:
            turn = self._turns.get(turn_id)
            if turn is None:
                raise NotFoundError(f"Zeus turn '{turn_id}' not found")
            if turn.status != "running":
                if clear_queue and self._queued_by_thread.pop(turn.thread_id, []):
                    self._version += 1
                return ZeusTurnStatusResponse(turn=turn.model_copy(deep=True))

            cancel_ev = self._cancel_events_by_turn.get(turn_id)
            if cancel_ev is not None:
                cancel_ev.set()
            self._cancel_reason_by_turn[turn_id] = reason
            updated = turn.model_copy(
                update={
                    "cancel_requested": True,
                    "updated_at": utc_now().isoformat(),
                }
            )
            self._turns[turn_id] = updated
            if clear_queue:
                self._queued_by_thread.pop(turn.thread_id, None)
            handle_pair = self._active_handle_by_thread.get(turn.thread_id)
            if handle_pair is not None and handle_pair[0] == turn_id:
                cancel_handle = handle_pair[1]
            self._version += 1
            snapshot = updated.model_copy(deep=True)

        if cancel_handle is not None:
            with contextlib.suppress(Exception):
                cancel_handle.cancel(reason=reason)

        return ZeusTurnStatusResponse(turn=snapshot)

    def _run_turn_worker(
        self,
        *,
        initial_turn_id: str,
        initial_entry: _QueuedTurnEntry,
        initial_cancel_event: threading.Event,
    ) -> None:
        thread_id = initial_entry.thread_id
        turn_id = initial_turn_id
        entry = initial_entry
        cancel_event = initial_cancel_event
        try:
            while True:
                with self._lock:
                    while (
                        thread_id in self._active_completion_threads
                        and not cancel_event.is_set()
                    ):
                        self._thread_cond.wait(timeout=0.25)
                update_fields = self._execute_single_turn(
                    turn_id=turn_id,
                    entry=entry,
                    cancel_event=cancel_event,
                )
                spawn_completion = False
                with self._lock:
                    cur = self._turns.get(turn_id)
                    if cur is not None:
                        self._turns[turn_id] = cur.model_copy(update=update_fields)
                    handle_pair = self._active_handle_by_thread.get(thread_id)
                    if handle_pair is not None and handle_pair[0] == turn_id:
                        self._active_handle_by_thread.pop(thread_id, None)
                    self._cancel_events_by_turn.pop(turn_id, None)
                    self._cancel_reason_by_turn.pop(turn_id, None)

                    queue = self._queued_by_thread.get(thread_id)
                    if queue:
                        next_entry = queue.pop(0)
                        if not queue:
                            self._queued_by_thread.pop(thread_id, None)
                        next_turn, next_cancel = self._reserve_turn_locked(thread_id)
                        turn_id = next_turn.turn_id
                        entry = next_entry
                        cancel_event = next_cancel
                    else:
                        if self._active_turn_by_thread.get(thread_id) == turn_id:
                            self._active_turn_by_thread.pop(thread_id, None)
                        if (
                            self._pending_completions_by_thread.get(thread_id)
                            and thread_id not in self._active_completion_threads
                        ):
                            self._active_completion_threads.add(thread_id)
                            spawn_completion = True
                        self._version += 1
                        self._thread_cond.notify_all()
                        break
            if spawn_completion:
                self._spawn_completion_worker(thread_id)
        finally:
            spawn_completion_finally = False
            with self._lock:
                if self._active_turn_by_thread.get(thread_id) == turn_id:
                    cur = self._turns.get(turn_id)
                    if cur is not None and cur.status == "running":
                        self._turns[turn_id] = cur.model_copy(
                            update={
                                "status": "failed",
                                "updated_at": utc_now().isoformat(),
                                "error": "Zeus worker terminated unexpectedly",
                            }
                        )
                    self._active_turn_by_thread.pop(thread_id, None)
                    self._version += 1
                handle_pair = self._active_handle_by_thread.get(thread_id)
                if handle_pair is not None and handle_pair[0] == turn_id:
                    self._active_handle_by_thread.pop(thread_id, None)
                self._cancel_events_by_turn.pop(turn_id, None)
                self._cancel_reason_by_turn.pop(turn_id, None)
                self._worker_threads.discard(threading.current_thread())
                if (
                    thread_id not in self._active_turn_by_thread
                    and self._pending_completions_by_thread.get(thread_id)
                    and thread_id not in self._active_completion_threads
                ):
                    self._active_completion_threads.add(thread_id)
                    spawn_completion_finally = True
                self._thread_cond.notify_all()
            if spawn_completion_finally:
                self._spawn_completion_worker(thread_id)

    def _has_completion_report_message(self, delegation_id: str) -> bool:
        if not self.global_db_path.is_file():
            return False
        msg_id = completion_report_message_id(delegation_id)
        try:
            with contextlib.closing(open_sqlite_readonly(self.global_db_path, timeout=2.0)) as conn:
                row = conn.execute(
                    "SELECT 1 FROM zeus_messages WHERE message_id = ? LIMIT 1",
                    (msg_id,),
                ).fetchone()
                return row is not None
        except (sqlite3.Error, OSError):
            return False

    def _handle_async_delegation_completion(
        self,
        event: AsyncDelegationCompletionEvent,
    ) -> None:
        self.enqueue_delegation_completion_report(event)

    def enqueue_delegation_completion_report(
        self,
        event: AsyncDelegationCompletionEvent,
    ) -> bool:
        """Schedule a strictly idempotent, read-only Zeus completion report for ``event``.

        Returns ``True`` when accepted for reporting and ``False`` when deduplicated,
        non-terminal, or missing a target Zeus thread.
        """
        if event.status not in ("completed", "failed"):
            return False
        delegation_id = (event.delegation_id or "").strip()
        if not delegation_id:
            return False

        thread_id = (event.zeus_thread_id or "").strip()
        if not thread_id:
            with contextlib.suppress(Exception):
                delegation = self._readonly_store().find_delegation(delegation_id)
                if delegation is not None:
                    thread_id = delegation.zeus_thread_id.strip()
        if not thread_id:
            return False

        try:
            if self._readonly_store().find_zeus_thread(thread_id) is None:
                return False
        except Exception:  # noqa: BLE001 - defensive probe
            return False

        if self._has_completion_report_message(delegation_id):
            with self._lock:
                self._reported_completion_ids.add(delegation_id)
            return False

        normalized_event = (
            event
            if event.zeus_thread_id == thread_id
            else AsyncDelegationCompletionEvent(
                project=event.project,
                delegation_id=delegation_id,
                zeus_thread_id=thread_id,
                status=event.status,
                objective=event.objective,
                assistant_reply=event.assistant_reply,
                summary=event.summary,
                hermes_thread_id=event.hermes_thread_id,
                merged_run_ids=event.merged_run_ids,
                result=event.result,
                error=event.error,
            )
        )

        spawn_now = False
        with self._lock:
            if delegation_id in self._reported_completion_ids:
                return False
            self._reported_completion_ids.add(delegation_id)
            self._pending_completions_by_thread.setdefault(thread_id, []).append(
                normalized_event
            )
            active_turn_id = self._active_turn_by_thread.get(thread_id)
            active_turn = (
                self._turns.get(active_turn_id) if active_turn_id is not None else None
            )
            user_turn_busy = active_turn is not None and active_turn.status == "running"
            if not user_turn_busy and thread_id not in self._active_completion_threads:
                self._active_completion_threads.add(thread_id)
                spawn_now = True

        if spawn_now:
            self._spawn_completion_worker(thread_id)
        return True

    def _spawn_completion_worker(self, thread_id: str) -> None:
        worker = threading.Thread(
            target=self._run_completion_worker,
            kwargs={"thread_id": thread_id},
            name=f"zeus-completion-{thread_id}",
            daemon=True,
        )
        with self._lock:
            self._worker_threads.add(worker)
        worker.start()

    def _run_completion_worker(self, *, thread_id: str) -> None:
        try:
            while True:
                with self._lock:
                    queue = self._pending_completions_by_thread.get(thread_id)
                    if not queue:
                        self._pending_completions_by_thread.pop(thread_id, None)
                        self._active_completion_threads.discard(thread_id)
                        self._thread_cond.notify_all()
                        return
                    event = queue.pop(0)
                    if not queue:
                        self._pending_completions_by_thread.pop(thread_id, None)

                try:
                    self._execute_single_completion_report(thread_id=thread_id, event=event)
                except Exception:  # noqa: BLE001 - never crash background completion worker
                    logger.exception(
                        "Unexpected failure generating Zeus completion report for %s",
                        event.delegation_id,
                    )

                with self._lock:
                    # If a user turn is waiting on this thread, yield cleanly before draining
                    # any further queued completions; the turn worker will re-spawn us after.
                    if thread_id in self._active_turn_by_thread:
                        self._active_completion_threads.discard(thread_id)
                        self._thread_cond.notify_all()
                        return
        finally:
            with self._lock:
                self._active_completion_threads.discard(thread_id)
                self._worker_threads.discard(threading.current_thread())
                self._thread_cond.notify_all()

    def _detect_thread_locale(
        self,
        thread_id: str,
        recent_history: Sequence[ZeusMessage],
    ) -> str:
        with self._lock:
            cached = self._thread_locale_by_thread.get(thread_id)
        if cached:
            return cached
        for msg in reversed(recent_history):
            if msg.role == "user" and msg.content.strip():
                has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in msg.content)
                return "zh" if has_cjk else "en"
        return "zh"

    def _execute_single_completion_report(
        self,
        *,
        thread_id: str,
        event: AsyncDelegationCompletionEvent,
    ) -> None:
        if self._has_completion_report_message(event.delegation_id):
            return
        ro_store = self._readonly_store()
        thread = ro_store.find_zeus_thread(thread_id)
        if thread is None:
            return
        recent_history = ro_store.list_zeus_messages(
            thread_id,
            generation=thread.generation,
        )[-6:]
        locale = self._detect_thread_locale(thread_id, recent_history)

        dossier = extract_completion_dossier(
            olympus_home=self.olympus_home,
            project=event.project,
            delegation_id=event.delegation_id,
            zeus_thread_id=thread_id,
            status=event.status,
            objective=event.objective,
            assistant_reply=event.assistant_reply,
            summary=event.summary,
            merged_run_ids=event.merged_run_ids,
            error=event.error,
        )
        system_instructions, user_prompt = build_completion_summary_prompts(
            dossier,
            recent_history=recent_history,
            locale=locale,
        )

        report_markdown = ""
        try:
            zeus = self._build_zeus_service(control_plane=False)
            summary_fn = getattr(zeus, "run_readonly_completion_summary", None)
            if callable(summary_fn):
                raw_text = str(
                    summary_fn(
                        prompt=user_prompt,
                        system_instructions=system_instructions,
                        project=event.project,
                        timeout_seconds=self._completion_report_timeout_seconds,
                    )
                    or ""
                )
                report_markdown = reconcile_completion_markdown(raw_text, dossier)
        except Exception as exc:  # noqa: BLE001 - deterministic fallback guarantees delivery
            logger.warning(
                "Zeus readonly completion summary failed for delegation %s (%s); "
                "using deterministic fallback: %s",
                event.delegation_id,
                event.project.slug,
                exc,
            )
            report_markdown = ""

        if not report_markdown.strip():
            report_markdown = build_deterministic_completion_report(
                dossier,
                locale=locale,
            )

        msg_id = completion_report_message_id(event.delegation_id)
        try:
            self._writable_store().append_zeus_message(
                thread_id=thread_id,
                role="assistant",
                content=report_markdown,
                message_id=msg_id,
                generation=thread.generation,
                project_id=event.project.project_id,
                project_slug=event.project.slug,
                delegations=(),
                tool_trace=(),
            )
            self._bump_version()
        except sqlite3.IntegrityError:
            pass

    def wait_for_completion_reports(
        self,
        *,
        thread_id: str | None = None,
        timeout: float = 10.0,
    ) -> bool:
        """Wait until pending/active completion reports finish (for tests/shutdown)."""
        deadline = time.monotonic() + max(0.05, float(timeout))
        with self._lock:
            while True:
                if thread_id is not None:
                    busy = (
                        thread_id in self._active_completion_threads
                        or bool(self._pending_completions_by_thread.get(thread_id))
                    )
                else:
                    busy = bool(self._active_completion_threads) or any(
                        bool(q) for q in self._pending_completions_by_thread.values()
                    )
                if not busy:
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._thread_cond.wait(timeout=min(0.25, remaining))

    def _execute_single_turn(
        self,
        *,
        turn_id: str,
        entry: _QueuedTurnEntry,
        cancel_event: threading.Event,
    ) -> dict[str, Any]:
        thread_id = entry.thread_id
        before_esc_ids = {
            e.escalation_id
            for e in self._readonly_store().list_escalations(zeus_thread_id=thread_id)
        }

        def _handle_project_bound(
            proj: ProjectRecord | None, source: str, reason: str
        ) -> None:
            now_str = utc_now().isoformat()
            with self._lock:
                cur = self._turns.get(turn_id)
                if cur is None:
                    return
                self._turns[turn_id] = cur.model_copy(
                    update={
                        "updated_at": now_str,
                        "resolved_project_id": proj.project_id if proj is not None else None,
                        "resolved_project_slug": proj.slug if proj is not None else None,
                        "routing_source": source,
                        "routing_reason": reason or None,
                    }
                )
                self._version += 1

        def _handle_turn_handle(handle: ActiveTurnHandle) -> None:
            supports = False
            with contextlib.suppress(Exception):
                supports = bool(handle.supports_steer)
            now_str = utc_now().isoformat()
            should_cancel = False
            cancel_reason = "cancelled"
            with self._lock:
                if self._active_turn_by_thread.get(thread_id) != turn_id:
                    return
                self._active_handle_by_thread[thread_id] = (turn_id, handle)
                cur = self._turns.get(turn_id)
                if cur is not None:
                    self._turns[turn_id] = cur.model_copy(
                        update={
                            "supports_steer": supports,
                            "updated_at": now_str,
                        }
                    )
                should_cancel = cancel_event.is_set()
                if should_cancel:
                    cancel_reason = self._cancel_reason_by_turn.get(turn_id, "cancelled")
                self._version += 1
            if should_cancel:
                with contextlib.suppress(Exception):
                    handle.cancel(reason=cancel_reason)

        try:
            zeus = self._build_zeus_service(
                provider=entry.provider,
                model=entry.model,
                base_url=entry.base_url,
                record_only=entry.record_only,
                control_plane=False,
                router_provider_name=entry.router_provider,
                router_model=entry.router_model,
                idle_distill_minutes=entry.idle_distill_minutes,
            )
            send_kwargs: dict[str, Any] = {"thread_id": thread_id}
            send_params = inspect.signature(zeus.send_message).parameters
            accepts_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in send_params.values()
            )
            if ("attachments" in send_params or accepts_var_kw) and entry.attachments:
                send_kwargs["attachments"] = list(entry.attachments)
            if "target_project_slug" in send_params:
                send_kwargs["target_project_slug"] = entry.target_project_slug
            if "on_project_bound" in send_params:
                send_kwargs["on_project_bound"] = _handle_project_bound
            if "on_handle" in send_params:
                send_kwargs["on_handle"] = _handle_turn_handle
            if "cancel_event" in send_params:
                send_kwargs["cancel_event"] = cancel_event
            if ("locale" in send_params or accepts_var_kw) and entry.locale is not None:
                send_kwargs["locale"] = entry.locale
            result = zeus.send_message(entry.message, **send_kwargs)
            delegation_ids = [d.delegation_id for d in result.delegations]
            delegation_id_set = set(delegation_ids)
            after_escs = self._readonly_store().list_escalations(zeus_thread_id=thread_id)
            escalation_ids = [
                e.escalation_id
                for e in after_escs
                if e.escalation_id not in before_esc_ids or e.delegation_id in delegation_id_set
            ]
            was_cancelled = (
                result.stop_reason in _CANCELLED_STOP_REASONS or cancel_event.is_set()
            )
            return {
                "status": "cancelled" if was_cancelled else "completed",
                "updated_at": utc_now().isoformat(),
                "assistant_message_id": result.assistant_message.message_id,
                "delegation_ids": delegation_ids,
                "escalation_ids": escalation_ids,
                "resolved_project_id": result.resolved_project_id,
                "resolved_project_slug": result.resolved_project_slug,
                "routing_source": result.routing_source,
                "routing_reason": result.routing_reason,
            }
        except ZeusTurnCancelledError as exc:
            return {
                "status": "cancelled",
                "updated_at": utc_now().isoformat(),
                "resolved_project_id": exc.resolved_project_id,
                "resolved_project_slug": exc.resolved_project_slug,
                "routing_source": exc.routing_source,
                "routing_reason": exc.routing_reason,
            }
        except Exception as exc:  # noqa: BLE001 - never crash background server thread
            if cancel_event.is_set():
                return {
                    "status": "cancelled",
                    "updated_at": utc_now().isoformat(),
                }
            err_msg = str(exc).strip() or exc.__class__.__name__
            return {
                "status": "failed",
                "updated_at": utc_now().isoformat(),
                "error": err_msg,
            }

    def get_turn_status(self, turn_id: str) -> ZeusTurnStatusResponse:
        with self._lock:
            turn = self._turns.get(turn_id)
            if turn is None:
                raise NotFoundError(f"Zeus turn '{turn_id}' not found")
            snapshot = turn.model_copy(deep=True)
        return ZeusTurnStatusResponse(turn=snapshot)

    def list_projects(self, *, include_archived: bool = True) -> ZeusProjectListResponse:
        store = self._readonly_store()
        vault = self._vault()
        projects = store.list_projects(include_archived=include_archived)
        delegations = store.list_delegations()
        escalations = store.list_escalations()
        msg_counts = store.count_project_zeus_messages()
        return ZeusProjectListResponse(
            projects=[
                self._project_project_view(
                    p,
                    vault=vault,
                    delegations=delegations,
                    escalations=escalations,
                    message_counts=msg_counts,
                )
                for p in projects
            ]
        )

    def get_project_messages(
        self,
        slug: str,
        *,
        limit: int = 40,
    ) -> ZeusProjectMessagesResponse:
        store = self._readonly_store()
        vault = self._vault()
        project = store.find_project(slug)
        if project is None:
            raise NotFoundError(f"Project '{slug}' not found")
        delegations = store.list_delegations()
        escalations = store.list_escalations()
        msg_counts = store.count_project_zeus_messages()
        slug_map = self._project_slug_map(store)
        state_dir_map = self._project_state_dir_map(store)
        messages = store.list_project_zeus_messages(project.slug, limit=max(1, min(limit, 200)))
        active_dels = [
            self._project_delegation(d, slug_map, state_dir_map)
            for d in delegations
            if d.project_id == project.project_id and d.status in _ACTIVE_DELEGATION_STATUSES
        ]
        summary_excerpt = ""
        with contextlib.suppress(GlobalContextError, OSError):
            raw_doc = vault.context_store.read_project_context(project.slug, max_chars=900)
            summary_excerpt = _build_doc_preview(raw_doc, max_chars=420)
        return ZeusProjectMessagesResponse(
            project=self._project_project_view(
                project,
                vault=vault,
                delegations=delegations,
                escalations=escalations,
                message_counts=msg_counts,
            ),
            messages=[self._project_message(m) for m in messages],
            summary_excerpt=summary_excerpt,
            active_delegations=active_dels,
            total_count=msg_counts.get(project.project_id, len(messages)),
        )

    def _lookup_side_chat_cache(
        self,
        idempotency_key: str,
    ) -> ZeusSideChatResponse | None:
        now = time.monotonic()
        with self._side_chat_cache_lock:
            expired = [
                k
                for k, (ts, _) in self._side_chat_cache.items()
                if now - ts > _SIDE_CHAT_CACHE_TTL_SECONDS
            ]
            for k in expired:
                self._side_chat_cache.pop(k, None)
            entry = self._side_chat_cache.get(idempotency_key)
            return entry[1] if entry is not None else None

    def _store_side_chat_cache(
        self,
        idempotency_key: str,
        response: ZeusSideChatResponse,
    ) -> None:
        now = time.monotonic()
        with self._side_chat_cache_lock:
            expired = [
                k
                for k, (ts, _) in self._side_chat_cache.items()
                if now - ts > _SIDE_CHAT_CACHE_TTL_SECONDS
            ]
            for k in expired:
                self._side_chat_cache.pop(k, None)
            self._side_chat_cache.pop(idempotency_key, None)
            self._side_chat_cache[idempotency_key] = (now, response)
            while len(self._side_chat_cache) > _SIDE_CHAT_CACHE_MAX_ENTRIES:
                self._side_chat_cache.pop(next(iter(self._side_chat_cache)), None)

    @staticmethod
    def _build_side_chat_system_instructions(
        *,
        project: ProjectRecord | None,
        requested_project_slug: str | None,
        run_id: str | None,
        run_summary: str | None,
        quoted_excerpt: str | None,
        quoted_message_id: str | None,
        locale: str | None,
    ) -> str:
        sections: list[str] = [
            (
                "You are Zeus Side Chat, a strictly read-only, ephemeral thinking partner "
                "for the Olympus Web Workbench.\n"
                "Rules:\n"
                "- Answer concisely and directly using the provided read-only context and "
                "conversation.\n"
                "- Tools, file writes, repository edits, delegations, and memory writes are "
                "disabled in Side Chat; never claim to have edited files or dispatched tasks."
            )
        ]
        locale_hint = build_assistant_locale_hint(locale) if locale else None
        if locale_hint:
            sections.append(locale_hint)

        context_lines: list[str] = []
        if project is not None:
            context_lines.append(
                f"Active project: {project.name} (slug={project.slug}, root={project.root_path})"
            )
        elif requested_project_slug:
            context_lines.append(f"Referenced project slug: {requested_project_slug}")
        if run_id:
            if run_summary:
                context_lines.append(f"Active run ({run_id}): {run_summary}")
            else:
                context_lines.append(f"Referenced run_id: {run_id}")
        if context_lines:
            sections.append("## Read-Only Workspace Context\n" + "\n".join(context_lines))

        if quoted_excerpt and quoted_excerpt.strip():
            header = "## Quoted Excerpt"
            if quoted_message_id and quoted_message_id.strip():
                header += f" (message_id={quoted_message_id.strip()})"
            sections.append(
                f"{header}\n{fence_untrusted_data('quoted_excerpt', quoted_excerpt.strip())}"
            )
        return "\n\n".join(sections)

    def _read_run_brief_readonly(self, run_id: str) -> str | None:
        if not Path(self.run_store.db_path).is_file():
            return None
        try:
            snapshot = self.run_store.get_run(run_id)
        except (NotFoundError, sqlite3.Error, OSError):
            return None
        parts: list[str] = []
        title = str(snapshot.get("title") or "").strip()
        if title:
            parts.append(f"title={title}")
        status = snapshot.get("status")
        if status is not None:
            status_val = status.value if hasattr(status, "value") else str(status)
            parts.append(f"status={status_val}")
        workflow_name = str(snapshot.get("workflow_name") or "").strip()
        if workflow_name:
            parts.append(f"workflow={workflow_name}")
        spec = snapshot.get("spec")
        if isinstance(spec, GoalSpec) and spec.goal.strip():
            goal_text = spec.goal.strip()
            if len(goal_text) > 400:
                goal_text = goal_text[:397] + "..."
            parts.append(f"goal={goal_text}")
        return "; ".join(parts) if parts else None

    def run_side_chat(self, payload: ZeusSideChatRequest) -> ZeusSideChatResponse:
        """Execute a strictly read-only, ephemeral Zeus side-chat turn with zero persistence."""
        if not payload.messages or payload.messages[-1].role != "user":
            raise ValueError("The last side chat message must have role 'user'.")
        if not payload.messages[-1].content.strip():
            raise ValueError("The last side chat message must be non-empty.")

        idem_key = (payload.idempotency_key or "").strip() or None
        if idem_key is not None:
            cached = self._lookup_side_chat_cache(idem_key)
            if cached is not None:
                return cached

        requested_slug = (payload.project_slug or "").strip() or None
        project: ProjectRecord | None = None
        if requested_slug is not None:
            with contextlib.suppress(GlobalStoreError, OSError):
                project = self._readonly_store().find_project(requested_slug)

        resolved_run_id = (payload.run_id or "").strip() or None
        run_summary = (
            self._read_run_brief_readonly(resolved_run_id)
            if resolved_run_id is not None
            else None
        )

        system_instructions = self._build_side_chat_system_instructions(
            project=project,
            requested_project_slug=requested_slug,
            run_id=resolved_run_id,
            run_summary=run_summary,
            quoted_excerpt=payload.quoted_excerpt,
            quoted_message_id=payload.quoted_message_id,
            locale=payload.locale,
        )

        zeus = self._build_zeus_service(control_plane=True)
        reply_text, model_name = zeus.run_readonly_side_chat(
            messages=[(msg.role, msg.content) for msg in payload.messages],
            system_instructions=system_instructions,
            project=project,
            timeout_seconds=self._completion_report_timeout_seconds,
        )

        response = ZeusSideChatResponse(
            ok=True,
            reply=reply_text,
            idempotency_key=idem_key,
            model=model_name,
            project_slug=project.slug if project is not None else requested_slug,
            run_id=resolved_run_id,
        )
        if idem_key is not None:
            self._store_side_chat_cache(idem_key, response)
        return response

    def get_project_git_diff(self, slug: str) -> ProjectGitDiffResponse:
        """Return a strictly read-only, bounded Git diff snapshot for a registered project."""
        store = self._readonly_store()
        project = store.find_project(slug)
        if project is None:
            raise NotFoundError(f"Project '{slug}' not found")
        return collect_project_git_diff(
            project_slug=project.slug,
            project_name=project.name,
            project_root_path=project.root_path,
        )

    def rename_project(
        self,
        slug: str,
        req: RenameProjectRequest,
        *,
        extra_run_stores: Sequence[RunStore] = (),
    ) -> ZeusProjectResponse:
        provisioner = ProjectProvisioner(olympus_home=self.olympus_home)
        try:
            result = provisioner.rename_project(
                slug,
                req.name,
                keep_old_alias=req.keep_old_alias,
                extra_run_stores=(self.run_store, *extra_run_stores),
            )
        except ProjectNotFoundError as exc:
            raise NotFoundError(f"Project '{slug}' not found") from exc
        store = provisioner.store
        vault = self._vault()
        delegations = store.list_delegations()
        escalations = store.list_escalations()
        msg_counts = store.count_project_zeus_messages()
        self._bump_version()
        return ZeusProjectResponse(
            project=self._project_project_view(
                result.project,
                vault=vault,
                delegations=delegations,
                escalations=escalations,
                message_counts=msg_counts,
            )
        )

    def archive_project(
        self,
        slug: str,
        req: ArchiveProjectRequest | None = None,
    ) -> ZeusProjectResponse:
        provisioner = ProjectProvisioner(olympus_home=self.olympus_home)
        store = provisioner.store
        project = store.find_project(slug)
        if project is None:
            raise NotFoundError(f"Project '{slug}' not found")
        delegations = store.list_delegations()
        if project.status != "archived" and not (req is not None and req.force):
            active_del_count = sum(
                1
                for d in delegations
                if d.project_id == project.project_id and d.status in _ACTIVE_DELEGATION_STATUSES
            )
            active_run_count = self._count_active_runs_for_project(project)
            if active_run_count > 0 or active_del_count > 0:
                raise ConcurrencyConflictError(
                    f"Project '{project.slug}' has {active_run_count} active run(s) and "
                    f"{active_del_count} active delegation(s). Confirm with force=true to "
                    "archive without deleting files."
                )
        try:
            updated = provisioner.archive_project(project.slug)
        except ProjectNotFoundError as exc:
            raise NotFoundError(f"Project '{slug}' not found") from exc
        vault = self._vault()
        escalations = store.list_escalations()
        msg_counts = store.count_project_zeus_messages()
        self._bump_version()
        return ZeusProjectResponse(
            project=self._project_project_view(
                updated,
                vault=vault,
                delegations=delegations,
                escalations=escalations,
                message_counts=msg_counts,
            )
        )

    def unarchive_project(self, slug: str) -> ZeusProjectResponse:
        provisioner = ProjectProvisioner(olympus_home=self.olympus_home)
        try:
            updated = provisioner.unarchive_project(slug)
        except ProjectNotFoundError as exc:
            raise NotFoundError(f"Project '{slug}' not found") from exc
        store = provisioner.store
        vault = self._vault()
        delegations = store.list_delegations()
        escalations = store.list_escalations()
        msg_counts = store.count_project_zeus_messages()
        self._bump_version()
        return ZeusProjectResponse(
            project=self._project_project_view(
                updated,
                vault=vault,
                delegations=delegations,
                escalations=escalations,
                message_counts=msg_counts,
            )
        )

    def update_project_aliases(
        self,
        slug: str,
        req: UpdateProjectAliasesRequest,
    ) -> ZeusProjectResponse:
        store = self._writable_store()
        project = store.find_project(slug)
        if project is None:
            raise NotFoundError(f"Project '{slug}' not found")
        updated = store.update_project_aliases(project.project_id, req.aliases)
        vault = self._vault()
        delegations = store.list_delegations()
        escalations = store.list_escalations()
        msg_counts = store.count_project_zeus_messages()
        self._bump_version()
        return ZeusProjectResponse(
            project=self._project_project_view(
                updated,
                vault=vault,
                delegations=delegations,
                escalations=escalations,
                message_counts=msg_counts,
            )
        )

    def update_project_icon(
        self,
        slug: str,
        req: UpdateProjectIconRequest,
    ) -> ZeusProjectResponse:
        store = self._writable_store()
        project = store.find_project(slug)
        if project is None:
            raise NotFoundError(f"Project '{slug}' not found")
        old_filename = project.icon.filename if project.icon.kind == "custom" else None
        if req.kind == "default":
            new_icon = ProjectIconSpec(kind="default")
        else:
            new_icon = ProjectIconSpec(
                kind="preset",
                preset_name=req.preset_name,
                preset_color=req.preset_color or "slate",
                updated_at=utc_now(),
            )
        updated = store.update_project_icon(project.project_id, new_icon)
        if old_filename:
            remove_custom_project_icon_file(self.olympus_home, old_filename)
        vault = self._vault()
        delegations = store.list_delegations()
        escalations = store.list_escalations()
        msg_counts = store.count_project_zeus_messages()
        self._bump_version()
        return ZeusProjectResponse(
            project=self._project_project_view(
                updated,
                vault=vault,
                delegations=delegations,
                escalations=escalations,
                message_counts=msg_counts,
            )
        )

    def upload_project_icon(
        self,
        slug: str,
        raw: bytes,
    ) -> ZeusProjectResponse:
        store = self._writable_store()
        project = store.find_project(slug)
        if project is None:
            raise NotFoundError(f"Project '{slug}' not found")
        old_filename = project.icon.filename if project.icon.kind == "custom" else None
        new_icon = save_custom_project_icon(self.olympus_home, project.slug, raw)
        try:
            updated = store.update_project_icon(project.project_id, new_icon)
        except Exception:
            if new_icon.filename and new_icon.filename != old_filename:
                remove_custom_project_icon_file(self.olympus_home, new_icon.filename)
            raise
        if old_filename and old_filename != new_icon.filename:
            remove_custom_project_icon_file(self.olympus_home, old_filename)
        vault = self._vault()
        delegations = store.list_delegations()
        escalations = store.list_escalations()
        msg_counts = store.count_project_zeus_messages()
        self._bump_version()
        return ZeusProjectResponse(
            project=self._project_project_view(
                updated,
                vault=vault,
                delegations=delegations,
                escalations=escalations,
                message_counts=msg_counts,
            )
        )

    def delete_project_icon(self, slug: str) -> ZeusProjectResponse:
        return self.update_project_icon(slug, UpdateProjectIconRequest(kind="default"))

    def read_project_icon(self, slug: str) -> tuple[bytes, str, dict[str, str]]:
        store = self._readonly_store()
        project = store.find_project(slug)
        if project is None:
            raise NotFoundError(f"Project '{slug}' not found")
        if project.icon.kind != "custom" or not project.icon.filename:
            raise NotFoundError(f"Project '{slug}' has no custom icon")
        try:
            return read_custom_project_icon(self.olympus_home, project.icon.filename)
        except FileNotFoundError as exc:
            raise NotFoundError(str(exc)) from exc

    def list_digests(
        self,
        *,
        thread_id: str | None = None,
        limit: int = 12,
    ) -> ZeusDigestListResponse:
        store = self._readonly_store()
        digests = store.list_zeus_digests(
            thread_id=thread_id,
            limit=max(1, min(limit, 50)),
        )
        return ZeusDigestListResponse(
            digests=[self._project_digest(d) for d in digests]
        )

    def distill_thread(self, thread_id: str) -> ZeusDigestResponse:
        store = self._readonly_store()
        current = store.find_zeus_thread(thread_id)
        if current is None:
            raise NotFoundError(f"Zeus thread '{thread_id}' not found")
        with self._lock:
            active_tid = self._active_turn_by_thread.get(thread_id)
            active_t = self._turns.get(active_tid) if active_tid else None
            if (
                (active_t is not None and active_t.status == "running")
                or bool(self._queued_by_thread.get(thread_id))
                or thread_id in self._distilling_threads
            ):
                raise ConcurrencyConflictError(
                    f"Zeus thread '{thread_id}' is busy with an active turn or distillation."
                )
            self._distilling_threads.add(thread_id)
        try:
            cfg = self.get_runtime_config()
            zeus = self._build_zeus_service(
                control_plane=True,
                router_provider_name=cfg.router_provider,
                router_model=cfg.router_model,
                idle_distill_minutes=cfg.idle_distill_minutes,
            )
            has_live = not isinstance(zeus.router_provider or zeus.provider, MockLLMProvider)
            digest = zeus.distill_generation(
                thread_id=thread_id,
                trigger="manual_handoff",
                use_llm=has_live,
            )
            refreshed = self._readonly_store().get_zeus_thread(thread_id)
            pending_count = sum(
                1
                for e in self._readonly_store().list_escalations(zeus_thread_id=thread_id)
                if e.scope == "user_inbox" and e.status == "awaiting_user"
            )
            if digest is not None:
                self._bump_version()
            return ZeusDigestResponse(
                digest=self._project_digest(digest) if digest is not None else None,
                thread=self._project_thread_summary(
                    refreshed,
                    pending_escalation_count=pending_count,
                ),
            )
        finally:
            with self._lock:
                self._distilling_threads.discard(thread_id)

    def get_engine_status(self, *, refresh: bool = False) -> ZeusEngineStatusResponse:
        if refresh:
            from olympus.harness.cli_env import clear_cli_binary_cache

            clear_cli_binary_cache()
        runs = self.run_store.list_runs(limit=None, include_archived=True)
        total_runs = len(runs)
        active_runs = sum(1 for r in runs if str(r.get("status") or "") in _ACTIVE_RUN_STATUSES)
        total_tokens = 0
        total_cache_read_tokens = 0
        for row in runs:
            with contextlib.suppress(Exception):
                snap = self.run_store.get_run(str(row["run_id"]))
                ledger = snap.get("budget_ledger")
                if ledger is not None:
                    total_tokens += int(ledger.total_tokens)
                    total_cache_read_tokens += int(ledger.cache_read_tokens)
        return ZeusEngineStatusResponse(
            olympus_home=str(self.olympus_home),
            drivers=_probe_drivers(),
            providers=self.supervisor.list_providers_status(refresh=refresh),
            budget=ZeusBudgetSummary(
                total_runs=total_runs,
                active_runs=active_runs,
                total_cost_usd=0.0,
                total_tokens=total_tokens,
                total_cache_read_tokens=total_cache_read_tokens,
            ),
        )

    def build_stream_snapshot(self) -> ZeusStreamSnapshot:
        store = self._readonly_store()
        vault = self._vault()
        threads = store.list_zeus_threads()
        projects = store.list_projects(include_archived=True)
        delegations = store.list_delegations()
        escalations = store.list_escalations()
        msg_counts = store.count_project_zeus_messages()
        recent_digests = store.list_zeus_digests(limit=6)
        slug_map = {p.project_id: p.slug for p in projects}
        state_dir_map = {p.project_id: Path(p.state_dir) for p in projects}

        pending_escs = [
            e for e in escalations if e.scope == "user_inbox" and e.status == "awaiting_user"
        ]
        pending_by_thread: dict[str, int] = {}
        for esc in pending_escs:
            pending_by_thread[esc.zeus_thread_id] = pending_by_thread.get(esc.zeus_thread_id, 0) + 1

        with self._lock:
            active_turns = [
                t.model_copy(deep=True)
                for t in self._turns.values()
                if t.status == "running"
            ]
            queued_messages = [
                entry.to_view()
                for entries in self._queued_by_thread.values()
                for entry in entries
            ]

        running_delegation_count = sum(
            1 for d in delegations if d.status in _ACTIVE_DELEGATION_STATUSES
        )
        recent_delegations = sorted(
            delegations,
            key=lambda d: (d.updated_at, d.delegation_id),
            reverse=True,
        )[:25]
        return ZeusStreamSnapshot(
            threads=[
                self._project_thread_summary(
                    t,
                    pending_escalation_count=pending_by_thread.get(t.thread_id, 0),
                )
                for t in threads
            ],
            projects=[
                self._project_project_view(
                    p,
                    vault=vault,
                    delegations=delegations,
                    escalations=escalations,
                    message_counts=msg_counts,
                )
                for p in projects
            ],
            active_turns=active_turns,
            queued_messages=queued_messages,
            pending_escalations=[self._project_escalation(e, slug_map) for e in pending_escs],
            recent_delegations=[
                self._project_delegation(d, slug_map, state_dir_map)
                for d in recent_delegations
            ],
            recent_digests=[self._project_digest(d) for d in recent_digests],
            pending_escalation_count=len(pending_escs),
            running_delegation_count=running_delegation_count,
        )

    def _active_project_db_paths(
        self,
        cache_key: tuple[int, tuple[int, int] | None, tuple[int, int] | None],
        run_db_resolved: Path | None,
    ) -> tuple[Path, ...]:
        with self._lock:
            if self._project_db_cache_key == cache_key:
                return self._project_db_paths_cache

        paths: list[Path] = []
        seen: set[Path] = set()
        if run_db_resolved is not None:
            seen.add(run_db_resolved)

        with contextlib.suppress(sqlite3.Error, OSError):
            projects = self._readonly_store().list_projects(include_archived=False)
            for project in projects:
                candidate = Path(project.state_dir) / "olympus.db"
                try:
                    resolved = candidate.resolve()
                except OSError:
                    resolved = candidate
                if resolved in seen:
                    continue
                seen.add(resolved)
                paths.append(candidate)

        result = tuple(sorted(paths, key=str))
        with self._lock:
            self._project_db_cache_key = cache_key
            self._project_db_paths_cache = result
        return result

    def change_token(self) -> tuple[Any, ...]:
        """Lightweight change marker for SSE polling (includes SQLite WAL & federated DBs)."""
        with self._lock:
            ver = self._version

        def _stat_pair(path: Path) -> tuple[int, int] | None:
            try:
                st = path.stat()
                return (st.st_mtime_ns, st.st_size)
            except OSError:
                return None

        wal_path = Path(f"{self.global_db_path}-wal")
        global_stat = _stat_pair(self.global_db_path)
        global_wal_stat = _stat_pair(wal_path)
        run_db_path = Path(self.run_store.db_path)
        run_wal_path = Path(f"{run_db_path}-wal")
        try:
            run_db_resolved: Path | None = run_db_path.resolve()
        except OSError:
            run_db_resolved = None
        sub_db_paths = self._active_project_db_paths(
            (ver, global_stat, global_wal_stat),
            run_db_resolved,
        )
        sub_db_stats = tuple(
            (str(sub_db), _stat_pair(sub_db), _stat_pair(Path(f"{sub_db}-wal")))
            for sub_db in sub_db_paths
        )
        vault = self._vault()
        return (
            ver,
            global_stat,
            global_wal_stat,
            _stat_pair(run_db_path),
            _stat_pair(run_wal_path),
            sub_db_stats,
            _stat_pair(vault.overrides_path),
            _stat_pair(vault.profile_path),
        )

    # ---- Escalations APIs ---------------------------------------------------

    def list_escalations(
        self,
        *,
        scope: EscalationScope | None = None,
        status: EscalationStatus | None = None,
        project_id: str | None = None,
        thread_id: str | None = None,
    ) -> EscalationListResponse:
        self.sync_active_delegations(thread_id=thread_id, project_id=project_id)
        store = self._readonly_store()
        slug_map = self._project_slug_map(store)
        items = store.list_escalations(
            zeus_thread_id=thread_id,
            project_id=project_id,
            status=status,
            scope=scope,
        )
        pending_user = store.list_escalations(
            zeus_thread_id=thread_id,
            project_id=project_id,
            scope="user_inbox",
            status="awaiting_user",
        )
        return EscalationListResponse(
            escalations=[self._project_escalation(e, slug_map) for e in items],
            pending_user_count=len(pending_user),
        )

    def ack_escalation(self, escalation_id: str) -> EscalationResponse:
        try:
            zeus = self._build_zeus_service(control_plane=True)
            acked = zeus.ack_escalation(escalation_id)
        except EscalationNotFoundError as exc:
            raise NotFoundError(str(exc)) from exc
        except EscalationConflictError as exc:
            raise ConcurrencyConflictError(str(exc)) from exc
        except GlobalStoreError as exc:
            if "not found" in str(exc).lower():
                raise NotFoundError(str(exc)) from exc
            raise ValueError(str(exc)) from exc
        self._bump_version()
        slug_map = self._project_slug_map(self._readonly_store())
        return EscalationResponse(escalation=self._project_escalation(acked, slug_map))

    def resolve_escalation(
        self,
        escalation_id: str,
        req: ResolveEscalationRequest,
    ) -> EscalationResolveResponse:
        req_id = req.ruling_request_id.strip()
        if not req_id:
            raise ValueError("ruling_request_id must be non-empty")

        persist_profile_rule = (
            req.profile_rule_text.strip()
            if req.save_profile_rule and req.profile_rule_text and req.profile_rule_text.strip()
            else None
        )
        apply_suggested_rule = bool(req.save_profile_rule and persist_profile_rule is None)

        with self._escalation_lock_for(escalation_id):
            pre_store = self._readonly_store()
            existing_by_req = pre_store.find_escalation_by_request_id(req_id)
            if existing_by_req is not None:
                if existing_by_req.escalation_id != escalation_id:
                    raise ConcurrencyConflictError(
                        f"ruling_request_id '{req_id}' already belongs to escalation "
                        f"'{existing_by_req.escalation_id}'"
                    )
            else:
                current = pre_store.find_escalation(escalation_id)
                if current is None:
                    raise NotFoundError(f"Escalation '{escalation_id}' not found")
                if current.scope != "user_inbox" or current.status != "awaiting_user":
                    raise ConcurrencyConflictError(
                        f"Escalation '{escalation_id}' is not awaiting user ruling "
                        f"(scope={current.scope}, status={current.status})"
                    )

            target_record = existing_by_req if existing_by_req is not None else current
            expected_project_id = (req.expected_project_id or "").strip() or None
            actual_project_id = (
                (target_record.project_id or "").strip() or None
                if target_record is not None
                else None
            )
            if (
                expected_project_id is not None
                and target_record is not None
                and actual_project_id != expected_project_id
            ):
                raise ConcurrencyConflictError(
                    f"Escalation '{escalation_id}' belongs to project "
                    f"'{actual_project_id or 'unscoped'}', not '{expected_project_id}'"
                )

            target_delegation_id = target_record.delegation_id if target_record is not None else ""
            if target_delegation_id:
                with self._lock:
                    self._resolving_delegations.add(target_delegation_id)
            try:
                zeus = self._build_zeus_service(control_plane=True)
                resolve_kwargs: dict[str, Any] = {
                    "ruling_message": req.ruling_message,
                    "ruling_request_id": req_id,
                    "selected_option_id": req.selected_option_id,
                    "approve_gate": req.approve_gate,
                    "fork_rulings": dict(req.fork_rulings) if req.fork_rulings else None,
                    "post_approve_action": req.post_approve_action,
                    "accept_risk": req.accept_risk,
                    "risk_reason": req.risk_reason,
                    "persist_profile_rule": persist_profile_rule,
                    "apply_suggested_rule": apply_suggested_rule,
                    "on_state_changed": self._bump_version,
                }
                if req.locale is not None:
                    resolve_kwargs["locale"] = req.locale
                res = zeus.resolve_user_escalation(escalation_id, **resolve_kwargs)
            except (EscalationNotFoundError, ProjectNotFoundError) as exc:
                raise NotFoundError(str(exc)) from exc
            except EscalationConflictError as exc:
                raise ConcurrencyConflictError(str(exc)) from exc
            except (GlobalContextError, NyxMemoryError) as exc:
                raise ValueError(str(exc)) from exc
            except GlobalStoreError as exc:
                if "not found" in str(exc).lower():
                    raise NotFoundError(str(exc)) from exc
                raise ValueError(str(exc)) from exc
            finally:
                with self._lock:
                    self._resolving_delegations.discard(target_delegation_id)
                    self._delegation_db_sig.pop(target_delegation_id, None)

            if not res.get("ok") and not res.get("fenced") and res.get("error"):
                raise ConcurrencyConflictError(str(res["error"]))

            self._bump_version()
            store = self._readonly_store()
            slug_map = self._project_slug_map(store)
            packet = store.find_escalation(escalation_id)
            if packet is None:
                raw_esc = res.get("escalation")
                if isinstance(raw_esc, dict):
                    packet = EscalationPacket.model_validate(raw_esc)
                else:
                    raise NotFoundError(f"Escalation '{escalation_id}' not found")

            idempotent_replay = bool(res.get("idempotent_replay", False))
            profile_updated = bool(res.get("persisted_profile_rule"))
            downstream_applied = packet.status == "applied"
            if not idempotent_replay:
                self._distill_pending_overrides_safe(trigger="resolve_escalation")
                if (
                    downstream_applied
                    and res.get("next_escalation") is None
                    and target_delegation_id
                ):
                    post_del = store.find_delegation(target_delegation_id)
                    if (
                        post_del is not None
                        and post_del.status in ("completed", "failed")
                        and post_del.project_id
                    ):
                        has_active_esc = any(
                            e.status in ("open", "awaiting_user")
                            for e in store.list_escalations(delegation_id=post_del.delegation_id)
                        )
                        if not has_active_esc:
                            proj = store.find_project(post_del.project_id)
                            if proj is not None:
                                self.enqueue_delegation_completion_report(
                                    AsyncDelegationCompletionEvent(
                                        project=proj,
                                        delegation_id=post_del.delegation_id,
                                        zeus_thread_id=post_del.zeus_thread_id,
                                        status=(
                                            "completed"
                                            if post_del.status == "completed"
                                            else "failed"
                                        ),
                                        objective=post_del.objective,
                                        assistant_reply=post_del.summary,
                                        summary=post_del.summary,
                                        hermes_thread_id=post_del.target_hermes_thread_id,
                                        merged_run_ids=tuple(post_del.dispatched_run_ids),
                                    )
                                )
            return EscalationResolveResponse(
                escalation=self._project_escalation(packet, slug_map),
                idempotent_replay=idempotent_replay,
                profile_updated=profile_updated,
                downstream_applied=downstream_applied,
            )

    def _distill_pending_overrides_safe(self, *, trigger: str) -> None:
        """Deterministically distill pending overrides without failing control-plane requests."""
        try:
            vault = self._vault()
            if vault.overrides_path.is_file():
                distill_pending_overrides(vault)
        except Exception as exc:  # noqa: BLE001 - never fail ruling/override submission
            logger.warning(
                "Pending override distillation failed (non-blocking) trigger=%s: %s",
                trigger,
                exc,
            )

    def override_escalation(
        self,
        escalation_id: str,
        req: OverrideEscalationRequest,
    ) -> EscalationOverrideResponse:
        clean_ruling = req.ruling_message.strip()
        clean_reason = req.override_reason.strip()
        effective_reason = clean_reason or clean_ruling
        if not effective_reason:
            raise ValueError("Override requires a non-empty ruling_message or override_reason")

        if req.selected_option_id and clean_ruling:
            preferred_rule = f"[{req.selected_option_id}] {clean_ruling}"
        elif req.selected_option_id:
            preferred_rule = f"[{req.selected_option_id}]"
        else:
            preferred_rule = clean_ruling

        store = self._readonly_store()
        if store.find_escalation(escalation_id) is None:
            raise NotFoundError(f"Escalation '{escalation_id}' not found")

        try:
            zeus = self._build_zeus_service(control_plane=True)
            override_rec, _path = zeus.record_ruling_override(
                escalation_id,
                reason=effective_reason,
                preferred_rule=preferred_rule,
            )
        except EscalationNotFoundError as exc:
            raise NotFoundError(str(exc)) from exc
        except NyxMemoryError as exc:
            if "not found" in str(exc).lower():
                raise NotFoundError(str(exc)) from exc
            raise ValueError(str(exc)) from exc

        self._distill_pending_overrides_safe(trigger="override_escalation")
        self._bump_version()
        fresh_store = self._readonly_store()
        packet = fresh_store.find_escalation(escalation_id)
        if packet is None:
            raise NotFoundError(f"Escalation '{escalation_id}' not found")
        slug_map = self._project_slug_map(fresh_store)
        return EscalationOverrideResponse(
            escalation=self._project_escalation(packet, slug_map),
            override_id=override_rec.override_id,
        )

    # ---- Nyx Context APIs ---------------------------------------------------

    def _dream_summary(self, report: DreamReport) -> NyxDreamReportSummary:
        return NyxDreamReportSummary(
            dream_id=report.dream_id,
            status=report.status,
            created_at=report.finished_at or report.started_at,
            summary=report.summary,
            lessons_created=len(report.upserted_lesson_ids),
            lessons_updated=0,
            overrides_processed=len(report.overrides_processed),
        )

    def _override_view(self, rec: ZeusRulingOverride) -> NyxOverrideEntryView:
        return NyxOverrideEntryView(
            override_id=rec.override_id,
            escalation_id=rec.escalation_id,
            project_slug=rec.project_slug,
            original_ruling=rec.original_ruling,
            user_override=rec.preferred_rule or rec.user_reason,
            reason=rec.user_reason,
            processed=(rec.status == "processed"),
            created_at=rec.created_at,
        )

    def _lesson_summary(self, lesson: LessonRecord) -> NyxDocSummary:
        preview_parts = [p for p in (lesson.rule.strip(), lesson.body.strip()) if p]
        preview = _build_doc_preview("\n".join(preview_parts), max_chars=240)
        return NyxDocSummary(
            kind="lesson",
            slug=lesson.lesson_id,
            title=lesson.title,
            rel_path=f"context/lessons/{lesson.lesson_id}.md",
            exists=True,
            updated_at=lesson.updated_at,
            status=lesson.status,
            tags=list(lesson.tags),
            preview=preview,
            trigger=lesson.trigger,
            rule=lesson.rule,
            project_slug=lesson.project_slug,
        )

    def get_context_status(self) -> NyxContextStatusResponse:
        vault = self._vault()
        profile_exists = vault.profile_path.is_file()
        handoff_exists = vault.handoff_path.is_file()
        project_slugs = vault.list_project_slugs()
        active_lessons = vault.list_lessons(status="active")
        retired_lessons = vault.list_lessons(status="retired")
        overrides = vault.list_ruling_overrides(status=None)
        unprocessed = sum(1 for item in overrides if item.status != "processed")
        report = verify_vault(vault)
        issues = [
            f"[{issue.code}] {issue.message}"
            for issue in (*report.errors, *report.warnings)
        ]
        recent_dreams = [self._dream_summary(d) for d in list_dream_reports(vault, limit=10)]
        return NyxContextStatusResponse(
            vault_root=str(vault.context_dir),
            profile_exists=profile_exists,
            handoff_exists=handoff_exists,
            project_count=len(project_slugs),
            active_lesson_count=len(active_lessons),
            retired_lesson_count=len(retired_lessons),
            override_count=len(overrides),
            unprocessed_override_count=unprocessed,
            verify=NyxVerifySummary(
                ok=report.passed,
                issue_count=len(report.errors),
                warning_count=len(report.warnings),
                issues=issues,
            ),
            recent_dreams=recent_dreams,
        )

    def list_context_docs(self) -> NyxDocListResponse:
        vault = self._vault()
        project_names = {
            p.slug: p.name for p in self._readonly_store().list_projects(include_archived=True)
        }
        docs: list[NyxDocSummary] = [
            NyxDocSummary(
                kind="profile",
                slug="profile",
                title="Profile",
                rel_path="context/profile.md",
                exists=vault.profile_path.is_file(),
                updated_at=_mtime_iso(vault.profile_path),
                preview=_safe_read_preview(vault.profile_path),
            ),
            NyxDocSummary(
                kind="handoff",
                slug="handoff",
                title="Handoff",
                rel_path="context/handoff.md",
                exists=vault.handoff_path.is_file(),
                updated_at=_mtime_iso(vault.handoff_path),
                preview=_safe_read_preview(vault.handoff_path),
            ),
        ]
        for slug in vault.list_project_slugs():
            path = vault.project_path(slug)
            docs.append(
                NyxDocSummary(
                    kind="project",
                    slug=slug,
                    title=project_names.get(slug, slug),
                    rel_path=f"context/projects/{slug}.md",
                    exists=path.is_file(),
                    updated_at=_mtime_iso(path),
                    preview=_safe_read_preview(path),
                    project_slug=slug,
                )
            )
        for lesson in vault.list_lessons(status=None):
            docs.append(self._lesson_summary(lesson))
        return NyxDocListResponse(vault_root=str(vault.context_dir), docs=docs)

    def get_singleton_doc(self, kind: str) -> NyxDocResponse:
        vault = self._vault()
        if kind == "profile":
            exists = vault.profile_path.is_file()
            content = vault.read_profile() if exists else ""
            doc = NyxDocSummary(
                kind="profile",
                slug="profile",
                title="Profile",
                rel_path="context/profile.md",
                exists=exists,
                updated_at=_mtime_iso(vault.profile_path),
            )
            return NyxDocResponse(doc=doc, content=content, vault_root=str(vault.context_dir))
        if kind == "handoff":
            exists = vault.handoff_path.is_file()
            content = vault.read_handoff() if exists else ""
            doc = NyxDocSummary(
                kind="handoff",
                slug="handoff",
                title="Handoff",
                rel_path="context/handoff.md",
                exists=exists,
                updated_at=_mtime_iso(vault.handoff_path),
            )
            return NyxDocResponse(doc=doc, content=content, vault_root=str(vault.context_dir))
        raise NotFoundError(f"Unknown context document kind '{kind}'")

    def get_slugged_doc(self, kind: str, slug: str) -> NyxDocResponse:
        vault = self._vault()
        if kind == "project":
            try:
                path = vault.project_path(slug)
            except NyxMemoryError as exc:
                raise NotFoundError(f"Project context '{slug}' not found") from exc
            if not path.is_file():
                raise NotFoundError(f"Project context '{slug}' not found")
            content = vault.read_project(slug)
            project_names = {
                p.slug: p.name for p in self._readonly_store().list_projects(include_archived=True)
            }
            doc = NyxDocSummary(
                kind="project",
                slug=slug,
                title=project_names.get(slug, slug),
                rel_path=f"context/projects/{slug}.md",
                exists=True,
                updated_at=_mtime_iso(path),
            )
            return NyxDocResponse(doc=doc, content=content, vault_root=str(vault.context_dir))

        if kind == "lesson":
            try:
                lesson = vault.get_lesson(slug)
            except NyxMemoryError as exc:
                if "symlink" in str(exc).lower():
                    raise ValueError(str(exc)) from exc
                raise NotFoundError(f"Lesson '{slug}' not found") from exc
            if lesson is None:
                raise NotFoundError(f"Lesson '{slug}' not found")
            path = vault.lesson_path(lesson.lesson_id)
            content = path.read_text(encoding="utf-8")
            return NyxDocResponse(
                doc=self._lesson_summary(lesson),
                content=content,
                vault_root=str(vault.context_dir),
            )

        raise NotFoundError(f"Unknown context document kind '{kind}'")

    def update_profile(self, req: UpdateProfileRequest) -> NyxDocResponse:
        vault = self._vault()
        try:
            vault.write_profile(req.content, mode=req.mode)
        except (NyxMemoryError, GlobalContextError) as exc:
            raise ValueError(str(exc)) from exc
        self._bump_version()
        return self.get_singleton_doc("profile")

    def update_project_doc(self, slug: str, req: UpdateNyxProjectRequest) -> NyxDocResponse:
        vault = self._vault()
        try:
            vault.write_project(slug, req.content, mode=req.mode)
        except (NyxMemoryError, GlobalContextError) as exc:
            raise ValueError(str(exc)) from exc
        self._bump_version()
        return self.get_slugged_doc("project", slug)

    def upsert_lesson(self, req: UpsertNyxLessonRequest) -> NyxDocResponse:
        clean_title = req.title.strip()
        if not clean_title:
            raise ValueError("Lesson title must be non-empty")
        clean_body = req.body.strip()
        clean_slug = (req.project_slug or "").strip() or None
        clean_trigger = req.trigger.strip() or (
            f"Project {clean_slug}" if clean_slug else "General note"
        )
        first_body_line = next(
            (line.strip() for line in clean_body.splitlines() if line.strip()),
            "",
        )
        clean_rule = req.rule.strip() or (first_body_line[:500] if first_body_line else clean_title)
        vault = self._vault()
        try:
            record, _ = vault.upsert_lesson(
                title=clean_title,
                trigger=clean_trigger,
                rule=clean_rule,
                lesson_id=(req.lesson_id or "").strip() or None,
                project_slug=clean_slug,
                tags=list(req.tags),
                source="user_feedback",
                grounding_refs=list(req.grounding_refs),
                body=clean_body,
            )
        except (NyxMemoryError, GlobalContextError, ValueError) as exc:
            raise ValueError(str(exc)) from exc
        self._bump_version()
        return self.get_slugged_doc("lesson", record.lesson_id)

    def search_context(self, req: NyxSearchRequest) -> NyxSearchResponse:
        vault = self._vault()
        cleaned = req.query.strip()
        if not cleaned:
            return NyxSearchResponse(query="", hits=[], total=0)
        try:
            raw_hits: list[MemorySearchHit] = hybrid_search(
                vault,
                cleaned,
                sources=tuple(req.sources),
                modes=tuple(req.modes),
                project_slug=req.project_slug,
                include_retired=req.include_retired,
                limit=req.limit,
                read_only=True,
            )
        except (NyxMemoryError, GlobalContextError) as exc:
            raise ValueError(str(exc)) from exc

        hits = [
            NyxSearchHitView(
                source=h.source,
                doc_id=h.doc_id,
                title=h.title,
                rel_path=_rel_path_from_home(h.path, vault.olympus_home),
                snippet=h.snippet,
                score=float(h.score),
                matched_modes=list(h.matched_by),
                metadata={
                    "kind": h.kind,
                    "project_slug": h.project_slug,
                    "status": h.status,
                    "tags": list(h.tags),
                    "citation": h.citation,
                },
            )
            for h in raw_hits
        ]
        return NyxSearchResponse(query=cleaned, hits=hits, total=len(hits))

    def list_overrides(self) -> NyxOverridesResponse:
        vault = self._vault()
        try:
            records = vault.list_ruling_overrides(status=None)
        except NyxMemoryError as exc:
            raise ValueError(str(exc)) from exc
        return NyxOverridesResponse(overrides=[self._override_view(r) for r in records])


__all__ = ["ZeusWebBridge"]

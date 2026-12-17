"""Deterministic external-worker orchestration control plane for Hermes (Phase A).

Enforces concurrency limits, recursion-depth locks, parallel write-scope mutual
exclusion, monotonic SQLite budget accounting, wall-clock timeouts, DiffGate
scope validation, and atomic transactional promotion back to the workspace.
All actual coding/shell turns run strictly via external ``AgentDriver`` harnesses.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from olympus.core.contracts import (
    BudgetPolicy,
    PromotionReceipt,
    RunMode,
    WorkerRecord,
    WorkerSpec,
    WorkerStatus,
    new_id,
    utc_now,
)
from olympus.core.scope_paths import normalize_scope_path, scopes_overlap
from olympus.core.store import RunStore
from olympus.harness.diff_gate import run_diff_gate
from olympus.harness.driver import (
    ActiveTurnHandle,
    AgentDriver,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
    default_driver_factories,
    resolve_driver_spec,
)
from olympus.harness.worktree import (
    SandboxBaseline,
    SandboxHandle,
    capture_sandbox_diff,
    collect_sandbox_changes,
    create_sandbox,
    is_git_repo,
    load_sandbox_baseline,
    promote_sandbox_changes,
    remove_sandbox,
    save_sandbox_baseline,
    snapshot_sandbox_state,
    sync_workspace_dirty_state_to_sandbox,
)
from olympus.providers.base import LLMProvider
from olympus.session.skills import load_skill_ref_contents
from olympus.tools.aci import WorkspacePolicy

ORCHESTRATION_DEPTH_ENV = "OLYMPUS_ORCHESTRATION_DEPTH"
_TERMINAL_STATUSES: frozenset[WorkerStatus] = frozenset(
    {"completed", "failed", "cancelled", "timed_out"}
)
_MAX_SUMMARY_CHARS = 4_000


class WorkerGuardrailError(ValueError):
    """Raised when a deterministic orchestration guardrail blocks an operation."""


@dataclass(frozen=True)
class WorkerOrchestratorConfig:
    """Deterministic guardrails and runtime settings for Hermes worker orchestration."""

    max_concurrent_workers: int = 3
    max_orchestration_depth: int = 1
    current_depth: int | None = None
    default_timeout_s: int = 600
    max_wait_s: float = 120.0
    budget_policy: BudgetPolicy = field(
        default_factory=lambda: BudgetPolicy(
            max_llm_calls=40,
            max_total_tokens=2_000_000,
        )
    )
    default_forbidden_globs: tuple[str, ...] = ()
    cleanup_sandbox_on_promote: bool = True
    cleanup_sandbox_on_cancel: bool = True
    sandbox_root: Path | None = None
    artifacts_root: Path | None = None

    def clamped_concurrency(self) -> int:
        return max(1, min(self.max_concurrent_workers, 6))

    def effective_current_depth(self) -> int:
        if self.current_depth is not None:
            return max(0, self.current_depth)
        raw = os.getenv(ORCHESTRATION_DEPTH_ENV, "").strip()
        if not raw:
            return 0
        try:
            return max(0, int(raw))
        except ValueError:
            # Fail closed on malformed depth env.
            return max(1, self.max_orchestration_depth)


@dataclass
class _LiveWorker:
    worker_id: str
    thread_id: str
    run_id: str
    read_only: bool
    write_scope: list[str]
    sandbox: SandboxHandle
    baseline: SandboxBaseline
    handle: ActiveTurnHandle | None = None
    future: Future[None] | None = None
    timer: threading.Timer | None = None
    cancel_requested: bool = False
    timed_out: bool = False
    cancel_reason: str = ""


def _build_diff_stat(changed_files: Sequence[str], diff_text: str) -> str:
    if not changed_files:
        return "0 files changed"
    added = 0
    removed = 0
    for line in diff_text.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return f"{len(changed_files)} file(s) changed, +{added}/-{removed} lines"


def _truncate_summary(text: str, *, limit: int = _MAX_SUMMARY_CHARS) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 15].rstrip() + "\n...(truncated)"


def _normalize_worker_scope(
    scope_paths: Sequence[str], *, workspace_root: Path
) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    root = workspace_root.resolve()
    for raw in scope_paths:
        text = str(raw).strip()
        if not text:
            continue
        candidate = Path(text)
        if candidate.is_absolute():
            resolved = candidate.resolve(strict=False)
            if not resolved.is_relative_to(root):
                raise WorkerGuardrailError(
                    f"write_scope path '{text}' escapes workspace root '{root}'."
                )
            rel = resolved.relative_to(root).as_posix()
            if rel == ".":
                continue
            text = rel
        norm = normalize_scope_path(text)
        if not norm or norm == "." or norm.startswith("..") or "/../" in f"/{norm}/":
            raise WorkerGuardrailError(
                f"Invalid write_scope path '{raw}': must stay inside workspace root."
            )
        if norm not in seen:
            seen.add(norm)
            normalized.append(norm)
    return normalized


class WorkerOrchestrator:
    """Deterministic control plane managing external AgentDriver workers for Hermes."""

    def __init__(
        self,
        *,
        store: RunStore,
        workspace_root: Path,
        state_dir: Path,
        execution_drivers: ExecutionDriversConfig | None = None,
        driver_registry: DriverRegistry | None = None,
        provider: LLMProvider | None = None,
        nyx_skills_dir: Path | None = None,
        config: WorkerOrchestratorConfig | None = None,
        on_worker_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.store = store
        self.workspace_root = workspace_root.resolve()
        self.state_dir = state_dir.resolve()
        self.execution_drivers = execution_drivers or ExecutionDriversConfig.resolve()
        self._explicit_driver_registry = driver_registry
        self._provider = provider
        self.nyx_skills_dir = nyx_skills_dir.resolve() if nyx_skills_dir is not None else None
        self.config = config or WorkerOrchestratorConfig()
        self._on_worker_event = on_worker_event

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._promotion_lock = threading.Lock()
        self._active: dict[str, _LiveWorker] = {}
        self._retained: dict[str, tuple[SandboxHandle, SandboxBaseline]] = {}
        self._thread_runs: dict[str, str] = {}
        self._pool = ThreadPoolExecutor(
            max_workers=self.config.clamped_concurrency(),
            thread_name_prefix="hermes-worker",
        )
        self._closed = False

    def _sandbox_root(self) -> Path:
        if self.config.sandbox_root is not None:
            return self.config.sandbox_root.resolve()
        return self.state_dir / "worker_sandboxes"

    def _artifacts_dir(self, worker_id: str) -> Path:
        root = (
            self.config.artifacts_root.resolve()
            if self.config.artifacts_root is not None
            else (self.state_dir / "worker_artifacts")
        )
        return root / worker_id

    def _find_persisted_run_id(self, thread_id: str) -> str | None:
        existing_workers = self.store.list_hermes_workers(thread_id=thread_id, limit=1)
        if not existing_workers:
            return None
        candidate = existing_workers[0].run_id
        try:
            self.store.get_run(candidate)
        except Exception:  # noqa: BLE001
            return None
        return candidate

    def _ensure_backing_run(self, thread_id: str) -> str:
        with self._lock:
            existing = self._thread_runs.get(thread_id)
            if existing is not None:
                return existing
            persisted = self._find_persisted_run_id(thread_id)
            if persisted is not None:
                self._thread_runs[thread_id] = persisted
                return persisted
            run_id = new_id("orch")
            self.store.create_run(
                title=f"Hermes orchestration ({thread_id})",
                mode=RunMode.EXECUTION,
                budget_policy=self.config.budget_policy,
                run_id=run_id,
                workflow_name="hermes_orchestrator",
                workspace_root=str(self.workspace_root),
            )
            self._thread_runs[thread_id] = run_id
            return run_id

    def _driver_registry_for(self, run_id: str) -> DriverRegistry:
        if self._explicit_driver_registry is not None:
            return self._explicit_driver_registry
        # Pass store=None so WorkerOrchestrator owns deterministic reserve/settle
        # accounting cleanly without inner-driver self-lock on the final budget slot.
        return DriverRegistry(
            factories=default_driver_factories(
                store=None,
                run_id=None,
                provider=self._provider,
                execution_drivers=self.execution_drivers,
            )
        )

    def _resolve_driver(
        self, spec: WorkerSpec, *, run_id: str
    ) -> tuple[AgentDriver, str | None]:
        registry = self._driver_registry_for(run_id)
        if spec.driver and spec.driver.strip():
            raw_spec = spec.driver.strip()
        else:
            role_slot = "reviewer" if spec.worker_role == "verifier" else "worker"
            raw_spec = self.execution_drivers.resolve_driver_for_role(role_slot)
        driver_spec = resolve_driver_spec(raw_spec, provider=self._provider)
        driver, model_override = registry.resolve(driver_spec)
        resolved_model = spec.model.strip() if spec.model and spec.model.strip() else model_override
        return driver, resolved_model

    def _emit_event(
        self,
        run_id: str,
        *,
        event_type: str,
        actor: str,
        payload: Mapping[str, Any],
    ) -> None:
        self.store.append_event(
            run_id=run_id,
            stage="hermes_orchestrator",
            event_type=event_type,
            actor=actor,
            payload=dict(payload),
        )
        if self._on_worker_event is not None:
            with suppress(Exception):
                self._on_worker_event(event_type, dict(payload))

    def _build_worker_system_prompt(
        self,
        spec: WorkerSpec,
        *,
        normalized_scope: Sequence[str],
        merged_forbidden: Sequence[str],
        loaded_skills: Sequence[tuple[str, str]],
        next_depth: int,
    ) -> str:
        lines: list[str] = [
            f"You are an isolated external worker (role={spec.worker_role}) "
            "dispatched by the Hermes project orchestrator.",
            f"{ORCHESTRATION_DEPTH_ENV}={next_depth}: do NOT spawn nested Olympus "
            "orchestrators or recursive sub-workers.",
        ]
        if spec.read_only:
            lines.append(
                "READ-ONLY MODE: inspect and report findings only; do NOT modify any files."
            )
        elif normalized_scope:
            lines.append(
                "Allowed write_scope: "
                + ", ".join(normalized_scope)
                + (" (strict enforcement enabled)." if spec.strict_scope else " (advisory).")
            )
        if merged_forbidden:
            lines.append(
                "Forbidden paths (never read/write): " + ", ".join(merged_forbidden)
            )
        if loaded_skills:
            lines.append("\n--- Project Playbook / Skill Instructions ---")
            for display_path, content in loaded_skills:
                lines.append(f"\n### Skill: {display_path}\n{content}")
        return "\n".join(lines)

    def spawn_worker(
        self,
        spec: WorkerSpec,
        *,
        thread_id: str,
        run_id: str | None = None,
    ) -> WorkerRecord:
        """Validate guardrails, provision an isolated sandbox, and launch an external worker."""
        if self._closed:
            raise WorkerGuardrailError("WorkerOrchestrator has been shut down.")

        # 1. Recursion-depth lock (fail-closed)
        current_depth = self.config.effective_current_depth()
        if current_depth >= self.config.max_orchestration_depth:
            raise WorkerGuardrailError(
                f"Recursion depth limit reached ({ORCHESTRATION_DEPTH_ENV}={current_depth} "
                f">= max_orchestration_depth={self.config.max_orchestration_depth}). "
                "Nested worker spawning is forbidden."
            )
        next_depth = current_depth + 1

        if not self.workspace_root.is_dir():
            raise WorkerGuardrailError(
                f"Workspace root does not exist: '{self.workspace_root}'."
            )
        if spec.workspace_isolation == "shared" and not spec.read_only:
            raise WorkerGuardrailError(
                "workspace_isolation='shared' is only permitted when read_only=True; "
                "writable workers must use 'worktree' isolation."
            )

        # 2. Validate write_scope & skill_refs deterministically
        normalized_scope = _normalize_worker_scope(
            spec.write_scope, workspace_root=self.workspace_root
        )
        try:
            loaded_skills = load_skill_ref_contents(
                spec.skill_refs,
                workspace_root=self.workspace_root,
                nyx_skills_dir=self.nyx_skills_dir,
            )
        except ValueError as exc:
            raise WorkerGuardrailError(str(exc)) from exc

        merged_forbidden = list(
            dict.fromkeys([*self.config.default_forbidden_globs, *spec.forbidden_globs])
        )
        target_run_id = run_id or self._ensure_backing_run(thread_id)
        worker_id = new_id("wrk")
        timeout_s = spec.timeout_s or self.config.default_timeout_s

        # 3. Atomic concurrency, write-scope mutual exclusion, driver resolution & budget lock
        # Lock hierarchy invariant: ALWAYS acquire _promotion_lock before _lock.
        promo_guard = (
            self._promotion_lock
            if spec.workspace_isolation == "worktree"
            else nullcontext()
        )
        with promo_guard, self._lock:
            cap = self.config.clamped_concurrency()
            if len(self._active) >= cap:
                active_ids = sorted(self._active.keys())
                raise WorkerGuardrailError(
                    f"Max concurrent workers limit ({cap}) reached. "
                    f"Active workers: {', '.join(active_ids)}. "
                    "Call check_workers(wait=true) or cancel_worker first."
                )

            if not spec.read_only:
                for active in self._active.values():
                    if active.read_only:
                        continue
                    if (
                        not normalized_scope
                        or not active.write_scope
                        or scopes_overlap(normalized_scope, active.write_scope)
                    ):
                        scope_hint = active.write_scope or ["<workspace>"]
                        raise WorkerGuardrailError(
                            f"Concurrent write_scope conflict with active worker "
                            f"'{active.worker_id}' (scope={scope_hint}). "
                            "Assign disjoint write_scope paths or wait/promote "
                            "the active worker first."
                        )

            driver, resolved_model = self._resolve_driver(spec, run_id=target_run_id)

            worker_actor = f"hermes_worker:{spec.worker_role}:{worker_id}"
            try:
                self.store.reserve_llm_call(
                    target_run_id,
                    actor=worker_actor,
                    purpose=f"spawn_worker:{worker_id}",
                )
            except ValueError as exc:
                raise WorkerGuardrailError(
                    f"Monotonic budget exhausted for orchestration run '{target_run_id}': {exc}"
                ) from exc

            # Provision sandbox inside try/except so budget reservation is never leaked.
            try:
                if spec.workspace_isolation == "worktree":
                    sandbox = create_sandbox(
                        self.workspace_root,
                        label=worker_id,
                        reuse=False,
                        sandbox_root=self._sandbox_root(),
                        base_ref=spec.base_ref,
                    )
                    if spec.base_ref is None:
                        sync_workspace_dirty_state_to_sandbox(sandbox)
                    baseline = snapshot_sandbox_state(sandbox)
                    save_sandbox_baseline(sandbox, baseline)
                else:
                    sandbox = SandboxHandle(
                        repo_root=self.workspace_root,
                        workspace_path=self.workspace_root,
                        base_commit=None,
                        is_git_worktree=is_git_repo(self.workspace_root),
                        reused=True,
                    )
                    baseline = snapshot_sandbox_state(sandbox)
            except Exception:
                self.store.settle_llm_call(
                    target_run_id,
                    actor=worker_actor,
                    cancelled=True,
                )
                raise

            eff_strict_spawn = (
                True
                if spec.read_only
                else (spec.strict_scope if normalized_scope else False)
            )
            record = WorkerRecord(
                worker_id=worker_id,
                thread_id=thread_id,
                run_id=target_run_id,
                title=spec.title,
                worker_role=spec.worker_role,
                status="running",
                workspace_isolation=spec.workspace_isolation,
                read_only=spec.read_only,
                driver_name=driver.name,
                model=resolved_model,
                worktree_path=str(sandbox.workspace_path),
                base_commit=sandbox.base_commit,
                write_scope=normalized_scope,
                forbidden_globs=merged_forbidden,
                strict_scope=eff_strict_spawn,
                skill_refs=list(spec.skill_refs),
                depth=next_depth,
                timeout_s=timeout_s,
                acceptance_spec_hash=spec.acceptance_spec_hash,
                verification_round=spec.verification_round,
            )
            self.store.create_hermes_worker(record)
            self._emit_event(
                target_run_id,
                event_type="hermes.worker_spawned",
                actor="hermes",
                payload={
                    "worker_id": worker_id,
                    "thread_id": thread_id,
                    "title": spec.title,
                    "worker_role": spec.worker_role,
                    "driver_name": driver.name,
                    "model": resolved_model,
                    "workspace_isolation": spec.workspace_isolation,
                    "read_only": spec.read_only,
                    "write_scope": normalized_scope,
                    "depth": next_depth,
                },
            )

            live = _LiveWorker(
                worker_id=worker_id,
                thread_id=thread_id,
                run_id=target_run_id,
                read_only=spec.read_only,
                write_scope=normalized_scope,
                sandbox=sandbox,
                baseline=baseline,
            )
            timer = threading.Timer(
                float(timeout_s),
                self._on_worker_timeout,
                args=(worker_id, timeout_s),
            )
            timer.daemon = True
            live.timer = timer
            self._active[worker_id] = live

            system_prompt = self._build_worker_system_prompt(
                spec,
                normalized_scope=normalized_scope,
                merged_forbidden=merged_forbidden,
                loaded_skills=loaded_skills,
                next_depth=next_depth,
            )
            trace_dir = self._artifacts_dir(worker_id)
            trace_dir.mkdir(parents=True, exist_ok=True)
            turn_request = DriverTurnRequest(
                workspace_path=sandbox.workspace_path,
                env_root=sandbox.workspace_path,
                system_prompt=system_prompt,
                user_prompt=spec.prompt,
                actor=worker_actor,
                task_id=worker_id,
                read_only=spec.read_only,
                strict_scope=eff_strict_spawn,
                write_scope=normalized_scope,
                forbidden_globs=merged_forbidden,
                max_steps=spec.max_steps,
                trace_path=trace_dir / "trace.jsonl",
                model=resolved_model,
                pi_provider=self.execution_drivers.pi_provider,
                thinking_level=self.execution_drivers.thinking_level,
                context_window=self.execution_drivers.context_window,
                isolation_profile="hermetic",
            )

            live.future = self._pool.submit(
                self._run_worker_background,
                live,
                driver,
                turn_request,
            )
            timer.start()
            return record

    def _on_worker_timeout(self, worker_id: str, timeout_s: int) -> None:
        handle_to_cancel: ActiveTurnHandle | None = None
        reason = f"Worker exceeded wall-clock timeout ({timeout_s}s)"
        with self._lock:
            live = self._active.get(worker_id)
            if live is None:
                return
            live.timed_out = True
            live.cancel_reason = reason
            handle_to_cancel = live.handle
        if handle_to_cancel is not None:
            with suppress(Exception):
                handle_to_cancel.cancel(reason=reason)

    def _run_worker_background(
        self,
        live: _LiveWorker,
        driver: AgentDriver,
        request: DriverTurnRequest,
    ) -> None:
        outcome: TurnOutcome | None = None
        error_msg = ""

        def _on_handle(handle: ActiveTurnHandle) -> None:
            should_cancel = False
            reason = ""
            with self._lock:
                live.handle = handle
                if live.cancel_requested or live.timed_out:
                    should_cancel = True
                    reason = live.cancel_reason or "cancelled"
            if should_cancel:
                with suppress(Exception):
                    handle.cancel(reason=reason)

        try:
            outcome = driver.run_turn(request, on_handle=_on_handle)
        except Exception as exc:  # noqa: BLE001 - capture worker failures deterministically
            error_msg = f"{type(exc).__name__}: {exc}"
        finally:
            if live.timer is not None:
                live.timer.cancel()

        with self._lock:
            was_timed_out = live.timed_out
            was_cancelled = live.cancel_requested
            cancel_reason = live.cancel_reason

        status: WorkerStatus
        if was_timed_out:
            status = "timed_out"
            error_msg = cancel_reason or error_msg or "timed out"
        elif was_cancelled:
            status = "cancelled"
            error_msg = cancel_reason or error_msg or "cancelled"
        elif error_msg:
            status = "failed"
        elif outcome is not None and outcome.completed:
            status = "completed"
        else:
            status = "failed"
            if outcome is not None and not error_msg:
                error_msg = f"Driver stopped without completion (stop_reason={outcome.stop_reason})"

        # Inspect sandbox changes and write diff artifact if any.
        changed_files: list[str] = []
        diff_stat = "0 files changed"
        diff_patch_path: str | None = None
        if status in ("completed", "failed"):
            try:
                changed_files = collect_sandbox_changes(live.sandbox, live.baseline)
                if changed_files:
                    diff_text = capture_sandbox_diff(live.sandbox, live.baseline)
                    diff_stat = _build_diff_stat(changed_files, diff_text)
                    patch_file = self._artifacts_dir(live.worker_id) / "diff.patch"
                    patch_file.parent.mkdir(parents=True, exist_ok=True)
                    patch_file.write_text(diff_text, encoding="utf-8")
                    diff_patch_path = str(patch_file)
            except Exception as exc:  # noqa: BLE001
                if not error_msg:
                    error_msg = f"Failed to collect sandbox diff: {exc}"

        # Settle monotonic budget ledger per unique worker actor so parallel workers
        # never race or drop accounting, while still avoiding double-counting if an
        # injected custom driver explicitly settled under this worker's actor.
        in_tok = outcome.total_input_tokens if outcome is not None else 0
        out_tok = outcome.total_output_tokens if outcome is not None else 0
        cache_r = outcome.total_cache_read_tokens if outcome is not None else 0
        cache_w = outcome.total_cache_write_tokens if outcome is not None else 0
        reasoning_t = outcome.total_reasoning_tokens if outcome is not None else 0
        steps_taken = outcome.steps_taken if outcome is not None else 0
        driver_already_settled = False
        with suppress(Exception):
            driver_already_settled = any(
                evt.actor == request.actor and evt.event_type == "budget.settled"
                for evt in self.store.list_events(live.run_id)
            )
        cancelled_before_tokens = status == "cancelled" and in_tok == 0 and out_tok == 0
        with suppress(Exception):
            if driver_already_settled or cancelled_before_tokens:
                self.store.settle_llm_call(
                    live.run_id,
                    actor=request.actor,
                    cancelled=True,
                )
            else:
                self.store.settle_llm_call(
                    live.run_id,
                    actor=request.actor,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cache_read_tokens=cache_r,
                    cache_write_tokens=cache_w,
                    reasoning_tokens=reasoning_t,
                    cancelled=False,
                )

        existing = self.store.get_hermes_worker(live.worker_id)
        if existing is not None:
            updated = existing.model_copy(
                update={
                    "status": status,
                    "steps_taken": steps_taken,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "changed_files": changed_files,
                    "diff_stat": diff_stat,
                    "diff_patch_path": diff_patch_path,
                    "final_summary": _truncate_summary(
                        outcome.final_content if outcome is not None else ""
                    ),
                    "error_message": error_msg,
                    "finished_at": utc_now(),
                }
            )
            self.store.update_hermes_worker(updated)

        self._emit_event(
            live.run_id,
            event_type=f"hermes.worker_{status}",
            actor=request.actor,
            payload={
                "worker_id": live.worker_id,
                "thread_id": live.thread_id,
                "status": status,
                "steps_taken": steps_taken,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "changed_files": changed_files,
                "diff_stat": diff_stat,
                "error_message": error_msg,
            },
        )

        with self._lock:
            self._active.pop(live.worker_id, None)
            if status == "cancelled" and self.config.cleanup_sandbox_on_cancel:
                if live.sandbox.workspace_path.resolve() != self.workspace_root:
                    remove_sandbox(live.sandbox)
            else:
                self._retained[live.worker_id] = (live.sandbox, live.baseline)
            self._cond.notify_all()

    def check_workers(
        self,
        *,
        thread_id: str,
        worker_ids: Sequence[str] | None = None,
        wait: bool = False,
        wait_for: str = "any",
        wait_timeout_s: float | None = None,
    ) -> list[WorkerRecord]:
        """Inspect worker states, optionally blocking until any or all target workers finish."""
        target_ids = [wid.strip() for wid in (worker_ids or ()) if wid.strip()]
        if wait:
            cap_wait = min(
                float(wait_timeout_s) if wait_timeout_s is not None else self.config.max_wait_s,
                self.config.max_wait_s,
            )
            deadline = time.monotonic() + max(0.0, cap_wait)
            with self._lock:
                watched = (
                    [wid for wid in target_ids if wid in self._active]
                    if target_ids
                    else [
                        wid
                        for wid, item in self._active.items()
                        if item.thread_id == thread_id
                    ]
                )
                while watched:
                    still_active = [wid for wid in watched if wid in self._active]
                    if wait_for == "any" and len(still_active) < len(watched):
                        break
                    if not still_active:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(timeout=remaining)

        if target_ids:
            records: list[WorkerRecord] = []
            for wid in target_ids:
                rec = self.store.get_hermes_worker(wid)
                if rec is not None and rec.thread_id == thread_id:
                    records.append(rec)
            return records
        return self.store.list_hermes_workers(thread_id=thread_id, limit=50)

    def cancel_worker(
        self,
        worker_id: str,
        *,
        thread_id: str | None = None,
        reason: str = "Cancelled by Hermes orchestrator",
        wait_s: float = 2.0,
    ) -> WorkerRecord:
        """Cancel a running worker, terminate its external driver handle, and free its slot."""
        record = self.store.get_hermes_worker(worker_id)
        if record is None or (thread_id is not None and record.thread_id != thread_id):
            raise WorkerGuardrailError(f"Worker '{worker_id}' not found.")
        if record.status in _TERMINAL_STATUSES:
            return record

        handle_to_cancel: ActiveTurnHandle | None = None
        with self._lock:
            live = self._active.get(worker_id)
            if live is not None:
                live.cancel_requested = True
                live.cancel_reason = reason
                if live.timer is not None:
                    live.timer.cancel()
                handle_to_cancel = live.handle

        if handle_to_cancel is not None:
            with suppress(Exception):
                handle_to_cancel.cancel(reason=reason)

        # Wait briefly for background thread to persist terminal state.
        deadline = time.monotonic() + max(0.0, wait_s)
        with self._lock:
            while worker_id in self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)

        refreshed = self.store.get_hermes_worker(worker_id)
        if refreshed is not None and refreshed.status in _TERMINAL_STATUSES:
            return refreshed

        # If worker driver did not exit synchronously, mark cancelled in store right away
        # and evict from _active so concurrency & write_scope slots are immediately freed.
        forced = (refreshed or record).model_copy(
            update={
                "status": "cancelled",
                "error_message": reason,
                "finished_at": utc_now(),
            }
        )
        updated = self.store.update_hermes_worker(forced)
        with self._lock:
            self._active.pop(worker_id, None)
            self._cond.notify_all()
        return updated

    def cancel_all_active(
        self,
        *,
        thread_id: str | None = None,
        reason: str = "Cancelled before escalating to user",
    ) -> list[str]:
        """Cancel all active workers (optionally scoped to one thread)."""
        with self._lock:
            target_ids = [
                wid
                for wid, live in self._active.items()
                if thread_id is None or live.thread_id == thread_id
            ]
        cancelled: list[str] = []
        for wid in target_ids:
            self.cancel_worker(wid, thread_id=thread_id, reason=reason, wait_s=1.0)
            cancelled.append(wid)
        return cancelled

    def _resolve_sandbox_and_baseline(
        self, record: WorkerRecord
    ) -> tuple[SandboxHandle, SandboxBaseline]:
        with self._lock:
            cached = self._retained.get(record.worker_id)
        if cached is not None:
            return cached
        if not record.worktree_path:
            raise WorkerGuardrailError(
                f"Worker '{record.worker_id}' has no recorded worktree_path."
            )
        ws_path = Path(record.worktree_path)
        if not ws_path.is_dir():
            raise WorkerGuardrailError(
                f"Worker '{record.worker_id}' sandbox directory is missing: '{ws_path}'."
            )
        handle = SandboxHandle(
            repo_root=self.workspace_root,
            workspace_path=ws_path,
            base_commit=record.base_commit,
            is_git_worktree=record.workspace_isolation == "worktree" and is_git_repo(ws_path),
            reused=True,
        )
        baseline = load_sandbox_baseline(handle)
        if baseline is None:
            raise WorkerGuardrailError(
                f"Worker '{record.worker_id}' baseline snapshot is missing; cannot safely promote."
            )
        return handle, baseline

    def promote_worker_changes(
        self,
        worker_id: str,
        *,
        thread_id: str | None = None,
        allowed_write_scope: Sequence[str] | None = None,
        forbidden_globs: Sequence[str] | None = None,
        strict_scope: bool | None = None,
        dry_run: bool = False,
    ) -> PromotionReceipt:
        """Run DiffGate + baseline conflict check + atomic promotion for a completed worker."""
        with self._promotion_lock:
            record = self.store.get_hermes_worker(worker_id)
            if record is None or (thread_id is not None and record.thread_id != thread_id):
                raise WorkerGuardrailError(f"Worker '{worker_id}' not found.")
            if record.status != "completed":
                raise WorkerGuardrailError(
                    f"Cannot promote worker '{worker_id}' with status '{record.status}'; "
                    "worker must be 'completed'."
                )
            if record.promoted and not dry_run and record.promotion_receipt is not None:
                return record.promotion_receipt
            if record.workspace_isolation == "shared":
                return PromotionReceipt(
                    worker_id=worker_id,
                    promoted=False,
                    dry_run=dry_run,
                    base_commit=record.base_commit,
                    diff_gate_passed=True,
                    rejection_reason=(
                        "Shared read-only worker has no isolated worktree edits to promote."
                    ),
                    acceptance_spec_hash=record.acceptance_spec_hash,
                    verification_round=record.verification_round,
                )

            sandbox, baseline = self._resolve_sandbox_and_baseline(record)
            eff_scope = (
                _normalize_worker_scope(
                    allowed_write_scope, workspace_root=self.workspace_root
                )
                if allowed_write_scope is not None
                else list(record.write_scope)
            )
            eff_forbidden = list(
                dict.fromkeys(
                    [
                        *self.config.default_forbidden_globs,
                        *record.forbidden_globs,
                        *(forbidden_globs or ()),
                    ]
                )
            )
            if record.strict_scope and strict_scope is False:
                raise WorkerGuardrailError(
                    "Cannot relax strict_scope from True to False during promotion."
                )
            if record.strict_scope and record.write_scope and allowed_write_scope is not None:
                bound_policy = WorkspacePolicy(allowed_write_scope=list(record.write_scope))
                widened = [
                    entry
                    for entry in eff_scope
                    if not bound_policy.allows_relative_path(entry)
                ]
                if widened or not eff_scope:
                    raise WorkerGuardrailError(
                        "Cannot widen allowed_write_scope beyond worker's original "
                        f"write_scope ({record.write_scope}) during promotion: {widened}."
                    )
            if record.read_only:
                eff_scope = []
                eff_strict = True
            elif allowed_write_scope is not None:
                eff_strict = True if strict_scope is None else strict_scope
            else:
                eff_strict = (
                    (record.strict_scope if eff_scope else False)
                    if strict_scope is None
                    else strict_scope
                )

            # Stage 1: Deterministic DiffGate scope verification
            gate = run_diff_gate(
                sandbox,
                baseline,
                allowed_write_scope=eff_scope,
                forbidden_globs=eff_forbidden,
                strict_scope=eff_strict,
            )
            if gate.rejected:
                receipt = PromotionReceipt(
                    worker_id=worker_id,
                    promoted=False,
                    dry_run=dry_run,
                    base_commit=record.base_commit,
                    changed_files=list(gate.changed_paths),
                    diff_patch_path=record.diff_patch_path,
                    diff_stat=record.diff_stat,
                    diff_gate_passed=False,
                    rejection_reason=gate.rejection_message(),
                    remediation_hint=(
                        "DiffGate rejected out-of-scope or forbidden file changes. "
                        "Re-spawn a worker restricted strictly to allowed_write_scope "
                        f"({eff_scope or ['<none>']}) or escalate scope expansion to user."
                    ),
                    acceptance_spec_hash=record.acceptance_spec_hash,
                    verification_round=record.verification_round,
                )
                self._emit_event(
                    record.run_id,
                    event_type="hermes.worker_promotion_rejected",
                    actor="hermes",
                    payload={
                        "worker_id": worker_id,
                        "reason": receipt.rejection_reason,
                        "changed_files": receipt.changed_files,
                    },
                )
                return receipt

            # Stage 2: Baseline conflict check + atomic promotion with rollback
            promo = promote_sandbox_changes(
                sandbox,
                baseline,
                changed_paths=gate.changed_paths,
                target_root=self.workspace_root,
                forbidden_write_scope=eff_forbidden,
                dry_run=dry_run,
            )
            if promo.conflict_paths:
                receipt = PromotionReceipt(
                    worker_id=worker_id,
                    promoted=False,
                    dry_run=dry_run,
                    base_commit=record.base_commit,
                    changed_files=list(gate.changed_paths),
                    diff_patch_path=record.diff_patch_path,
                    diff_stat=record.diff_stat,
                    diff_gate_passed=True,
                    conflict_paths=list(promo.conflict_paths),
                    rejection_reason=promo.error_message,
                    remediation_hint=(
                        "Target workspace changed since this worker's baseline on "
                        f"{list(promo.conflict_paths)}. Re-spawn the worker against the "
                        "latest workspace state or escalate the conflict to the user."
                    ),
                    acceptance_spec_hash=record.acceptance_spec_hash,
                    verification_round=record.verification_round,
                )
                self._emit_event(
                    record.run_id,
                    event_type="hermes.worker_promotion_rejected",
                    actor="hermes",
                    payload={
                        "worker_id": worker_id,
                        "reason": receipt.rejection_reason,
                        "conflict_paths": receipt.conflict_paths,
                    },
                )
                return receipt

            receipt = PromotionReceipt(
                worker_id=worker_id,
                promoted=promo.promoted,
                dry_run=dry_run,
                base_commit=record.base_commit,
                promoted_paths=list(promo.promoted_paths),
                deleted_paths=list(promo.deleted_paths),
                changed_files=list(gate.changed_paths),
                diff_patch_path=record.diff_patch_path,
                diff_stat=record.diff_stat,
                diff_gate_passed=True,
                acceptance_spec_hash=record.acceptance_spec_hash,
                verification_round=record.verification_round,
            )

            if not dry_run:
                updated = record.model_copy(
                    update={
                        "promoted": True,
                        "promotion_receipt": receipt,
                    }
                )
                self.store.update_hermes_worker(updated)
                self._emit_event(
                    record.run_id,
                    event_type="hermes.worker_promoted",
                    actor="hermes",
                    payload={
                        "worker_id": worker_id,
                        "promoted_paths": receipt.promoted_paths,
                        "deleted_paths": receipt.deleted_paths,
                        "diff_stat": receipt.diff_stat,
                    },
                )
                if (
                    self.config.cleanup_sandbox_on_promote
                    and sandbox.workspace_path.resolve() != self.workspace_root
                ):
                    remove_sandbox(sandbox)
                    with self._lock:
                        self._retained.pop(worker_id, None)

            return receipt

    def active_worker_ids(self, *, thread_id: str | None = None) -> list[str]:
        with self._lock:
            return sorted(
                wid
                for wid, live in self._active.items()
                if thread_id is None or live.thread_id == thread_id
            )

    def budget_summary(self, thread_id: str) -> dict[str, Any] | None:
        with self._lock:
            run_id = self._thread_runs.get(thread_id)
            if run_id is None:
                run_id = self._find_persisted_run_id(thread_id)
                if run_id is not None:
                    self._thread_runs[thread_id] = run_id
        if run_id is None:
            return None
        try:
            snap = self.store.get_run(run_id)
        except Exception:  # noqa: BLE001
            return None
        policy = snap["budget_policy"]
        ledger = snap["budget_ledger"]
        return {
            "run_id": run_id,
            "llm_calls_used": ledger.llm_calls_used,
            "llm_calls_reserved": ledger.llm_calls_reserved,
            "max_llm_calls": policy.max_llm_calls,
            "total_tokens": ledger.total_tokens,
            "max_total_tokens": policy.max_total_tokens,
        }

    def shutdown(self, *, wait: bool = True) -> None:
        handles_to_cancel: list[tuple[ActiveTurnHandle, str]] = []
        with self._lock:
            self._closed = True
            active_copy = list(self._active.values())
            for live in active_copy:
                live.cancel_requested = True
                if not live.cancel_reason:
                    live.cancel_reason = "WorkerOrchestrator shutting down"
                if live.timer is not None:
                    live.timer.cancel()
                if live.handle is not None:
                    handles_to_cancel.append((live.handle, live.cancel_reason))
        for handle, reason in handles_to_cancel:
            with suppress(Exception):
                handle.cancel(reason=reason)
        self._pool.shutdown(wait=wait, cancel_futures=not wait)

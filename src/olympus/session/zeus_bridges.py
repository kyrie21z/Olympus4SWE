"""Async project Hermes delegation coordinator, Hermes bridge runner, and scratch lane."""

from __future__ import annotations

import contextlib
import re
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from pathlib import Path
from typing import Any

from olympus.core.contracts import (
    DelegationStatus,
    ProjectRecord,
    RunMode,
)
from olympus.core.global_store import (
    GlobalStore,
    resolve_olympus_home,
)
from olympus.core.locale import normalize_locale
from olympus.core.store import RunStore
from olympus.providers.base import LLMProvider
from olympus.session.executor import RunExecutionManager
from olympus.session.hermes import (
    _ACTIVE_HERMES_DELEGATION_ID,
    HermesConfig,
    HermesDispatchRequest,
    HermesService,
    active_delegation_scope,
    extract_hermes_escalation_draft,
    resolve_hermes_context_snippets,
    resolve_hermes_memory_lessons,
    resolve_hermes_nyx_skills_dir,
)
from olympus.session.runner import (
    SessionConfig,
)
from olympus.session.stall_guard import (
    DEFAULT_SAFETY_MAX_STEPS,
)
from olympus.session.zeus_contracts import (
    AsyncBridgeCompletionCallback,
    AsyncBridgeEscalationCallback,
    AsyncDelegationCompletionEvent,
    ScratchDirectRunner,
    ZeusConfig,
    ZeusProjectDelegationResult,
    ZeusScratchResult,
    _build_align_nyx_metadata,
    _provider_session_overrides,
    aggregate_delegation_status,
    logger,
)
from olympus.session.zeus_readonly import (
    _capture_completed_project_delivery_safe,
    discover_hermes_orchestrator_run_ids_readonly,
)


class _AsyncBridgeCoordinator:
    """Process-wide async Hermes lane & in-flight registry sharded by canonical olympus_home."""

    def __init__(self, home_key: str) -> None:
        self.home_key = home_key
        self._lock = threading.Lock()
        self._project_lanes: dict[str, ThreadPoolExecutor] = {}
        self._in_flight_by_delegation: dict[str, Future[ZeusProjectDelegationResult]] = {}
        self._in_flight_futures: set[Future[ZeusProjectDelegationResult]] = set()
        self._active_runner_ids: set[int] = set()

    def register_runner(self, runner_id: int) -> None:
        with self._lock:
            self._active_runner_ids.add(runner_id)

    def submit(
        self,
        *,
        project: ProjectRecord,
        delegation_id: str | None,
        fn: Callable[[], ZeusProjectDelegationResult],
    ) -> Future[ZeusProjectDelegationResult]:
        with self._lock:
            lane = self._project_lanes.get(project.project_id)
            if lane is None:
                slug_prefix = re.sub(r"[^a-zA-Z0-9_-]+", "-", project.slug)[:20] or "project"
                lane = ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix=f"zeus-hermes-{slug_prefix}",
                )
                self._project_lanes[project.project_id] = lane
            future = lane.submit(fn)
            self._in_flight_futures.add(future)
            if delegation_id:
                self._in_flight_by_delegation[delegation_id] = future

        def _cleanup(done_future: Future[ZeusProjectDelegationResult]) -> None:
            lanes_to_shutdown: list[ThreadPoolExecutor] = []
            with _ASYNC_BRIDGE_COORDINATORS_LOCK, self._lock:
                self._in_flight_futures.discard(done_future)
                if (
                    delegation_id
                    and self._in_flight_by_delegation.get(delegation_id) is done_future
                ):
                    self._in_flight_by_delegation.pop(delegation_id, None)
                if not self._in_flight_futures and not self._active_runner_ids:
                    lanes_to_shutdown = list(self._project_lanes.values())
                    self._project_lanes.clear()
                    if _ASYNC_BRIDGE_COORDINATORS.get(self.home_key) is self:
                        _ASYNC_BRIDGE_COORDINATORS.pop(self.home_key, None)
            for idle_lane in lanes_to_shutdown:
                idle_lane.shutdown(wait=False)

        future.add_done_callback(_cleanup)
        return future

    def active_delegation_ids(self) -> list[str]:
        with self._lock:
            return sorted(
                did for did, fut in self._in_flight_by_delegation.items() if not fut.done()
            )

    def wait_delegation(
        self,
        delegation_id: str,
        *,
        timeout: float | None = None,
    ) -> ZeusProjectDelegationResult | None:
        with self._lock:
            future = self._in_flight_by_delegation.get(delegation_id)
        if future is None:
            return None
        return future.result(timeout=timeout)

    def wait_all(self, *, timeout: float | None = None) -> None:
        with self._lock:
            futures = list(self._in_flight_futures)
        if not futures:
            return
        wait_futures(futures, timeout=timeout)

    def release_runner(self, runner_id: int) -> None:
        lanes_to_shutdown: list[ThreadPoolExecutor] = []
        with _ASYNC_BRIDGE_COORDINATORS_LOCK, self._lock:
            self._active_runner_ids.discard(runner_id)
            if not self._active_runner_ids and not self._in_flight_futures:
                lanes_to_shutdown = list(self._project_lanes.values())
                self._project_lanes.clear()
                if _ASYNC_BRIDGE_COORDINATORS.get(self.home_key) is self:
                    _ASYNC_BRIDGE_COORDINATORS.pop(self.home_key, None)
        for idle_lane in lanes_to_shutdown:
            idle_lane.shutdown(wait=False)


_ASYNC_BRIDGE_COORDINATORS_LOCK = threading.Lock()


_ASYNC_BRIDGE_COORDINATORS: dict[str, _AsyncBridgeCoordinator] = {}


def _acquire_async_bridge_coordinator(
    olympus_home: Path | None,
    *,
    runner_id: int,
) -> _AsyncBridgeCoordinator:
    home_key = str(resolve_olympus_home(olympus_home))
    with _ASYNC_BRIDGE_COORDINATORS_LOCK:
        coord = _ASYNC_BRIDGE_COORDINATORS.get(home_key)
        if coord is None:
            coord = _AsyncBridgeCoordinator(home_key)
            _ASYNC_BRIDGE_COORDINATORS[home_key] = coord
        coord.register_runner(runner_id)
        return coord


def _get_async_bridge_coordinator(
    olympus_home: Path | None,
) -> _AsyncBridgeCoordinator | None:
    home_key = str(resolve_olympus_home(olympus_home))
    with _ASYNC_BRIDGE_COORDINATORS_LOCK:
        return _ASYNC_BRIDGE_COORDINATORS.get(home_key)


class ProjectHermesBridgeRunner:
    """Callable ProjectHermesBridge with per-project non-blocking async lanes.

    - ``mode="sync"`` or ``config.wait=True`` executes Hermes synchronously in the
      caller thread (preserving legacy callers and blocking tests).
    - ``mode="async"`` (with ``config.wait=False``) returns immediately with a
      ``running`` receipt while a process-shared per-project single-worker lane
      (sharded by canonical ``olympus_home``) drives Hermes concurrently across
      different projects and writes final status, escalations, and failures back
      to ``GlobalStore``.
    """

    def __init__(
        self,
        *,
        provider: LLMProvider,
        config: ZeusConfig,
        store: GlobalStore | None = None,
        on_escalation: AsyncBridgeEscalationCallback | None = None,
        on_completion: AsyncBridgeCompletionCallback | None = None,
    ) -> None:
        self._provider = provider
        self._config = config
        self._store = store
        self._on_escalation = on_escalation
        self._on_completion = on_completion
        self._lock = threading.Lock()
        self._owned_futures: set[Future[ZeusProjectDelegationResult]] = set()
        self._completion_notified_ids: set[str] = set()
        self._closed = False
        self._coordinator = _acquire_async_bridge_coordinator(
            config.olympus_home,
            runner_id=id(self),
        )

    def _claim_completion_notification(self, delegation_id: str) -> bool:
        """Atomically claim one-time terminal completion callback delivery per delegation_id."""
        with self._lock:
            if delegation_id in self._completion_notified_ids:
                return False
            self._completion_notified_ids.add(delegation_id)
            return True

    def _notify_completion(
        self,
        *,
        project: ProjectRecord,
        delegation_id: str,
        zeus_thread_id: str,
        status: str,
        objective: str,
        assistant_reply: str,
        summary: str,
        hermes_thread_id: str | None = None,
        merged_run_ids: list[str] | tuple[str, ...] = (),
        result: ZeusProjectDelegationResult | None = None,
        error: str | None = None,
    ) -> None:
        if self._on_completion is None:
            return
        if status not in ("completed", "failed"):
            return
        if not self._claim_completion_notification(delegation_id):
            return
        event = AsyncDelegationCompletionEvent(
            project=project,
            delegation_id=delegation_id,
            zeus_thread_id=zeus_thread_id,
            status="completed" if status == "completed" else "failed",
            objective=objective,
            assistant_reply=assistant_reply,
            summary=summary,
            hermes_thread_id=hermes_thread_id,
            merged_run_ids=tuple(merged_run_ids),
            result=result,
            error=error,
        )
        try:
            self._on_completion(event)
        except Exception as exc:  # noqa: BLE001 - never crash async bridge on callback failure
            logger.exception(
                "Failed to run async completion callback for delegation %s (%s): %s",
                delegation_id,
                project.slug,
                exc,
            )

    def _resolve_global_store(self) -> GlobalStore | None:
        if self._store is not None:
            return self._store
        global_db = resolve_olympus_home(self._config.olympus_home) / "global.db"
        if global_db.is_file():
            return GlobalStore(global_db)
        return None

    def _execute_hermes_turn(
        self,
        *,
        project: ProjectRecord,
        objective: str,
        constraints: list[str],
        wait: bool,
        thread_id: str | None = None,
    ) -> ZeusProjectDelegationResult:
        project_root = Path(project.root_path).expanduser().resolve()
        project_state_dir = Path(project.state_dir).expanduser().resolve()
        run_store = RunStore(project_state_dir / "olympus.db")
        global_ctx, project_ctx = resolve_hermes_context_snippets(
            project_root,
            olympus_home=self._config.olympus_home,
            profile_max_chars=self._config.profile_max_chars,
        )
        lessons_ctx = resolve_hermes_memory_lessons(
            project_root,
            query=objective,
            olympus_home=self._config.olympus_home,
        )
        nyx_skills_dir = resolve_hermes_nyx_skills_dir(
            project_root,
            olympus_home=self._config.olympus_home,
        )
        executor = RunExecutionManager(
            mode="thread" if wait else "subprocess",
            state_dir=project_state_dir,
        )
        if thread_id is None:
            thread = run_store.get_or_create_hermes_thread(workspace_root=project_root)
            resolved_thread_id = thread.thread_id
        else:
            resolved_thread_id = thread_id

        delegated_locale: str | None = None
        active_del_id = _ACTIVE_HERMES_DELEGATION_ID.get()
        if active_del_id:
            with contextlib.suppress(Exception):
                gstore = self._resolve_global_store()
                if gstore is not None:
                    del_rec = gstore.find_delegation(active_del_id)
                    if del_rec is not None and del_rec.zeus_thread_id:
                        z_thread = gstore.find_zeus_thread(del_rec.zeus_thread_id)
                        if z_thread is not None:
                            delegated_locale = normalize_locale(z_thread.locale)

        dispatcher = None
        if not self._config.record_only:
            align_nyx_meta = dict(
                _build_align_nyx_metadata(
                    self._config.olympus_home,
                    project_slug=project.slug,
                    query=objective,
                )
                or {}
            )
            if delegated_locale is not None:
                align_nyx_meta["locale"] = delegated_locale
            base_session_cfg = SessionConfig(
                workspace_root=project_root,
                state_dir=project_state_dir,
                workspace_mode=project.default_workspace_mode,
                **_provider_session_overrides(self._provider),
                stage_driver=self._config.stage_driver,
                worker_driver=self._config.worker_driver,
                reviewer_driver=self._config.reviewer_driver,
                pi_provider=self._config.pi_provider,
                thinking_level=self._config.thinking_level,
                execution_drivers=self._config.execution_drivers,
                metadata=align_nyx_meta,
                locale=delegated_locale,
                provider_builder=lambda **_kwargs: self._provider,
            )
            dispatcher = executor.as_dispatcher(
                base_config=base_session_cfg,
                hermes_thread_id=resolved_thread_id,
                wait=wait,
            )

        hermes = HermesService(
            store=run_store,
            provider=self._provider,
            config=HermesConfig(
                workspace_root=project_root,
                max_steps=DEFAULT_SAFETY_MAX_STEPS,
                default_workspace_mode=project.default_workspace_mode,
                stage_driver=self._config.stage_driver,
                worker_driver=self._config.worker_driver,
                reviewer_driver=self._config.reviewer_driver,
                pi_provider=self._config.pi_provider,
                thinking_level=self._config.thinking_level,
                fallback_driver=self._config.fallback_driver,
                fallback_model=self._config.fallback_model,
                execution_drivers=self._config.execution_drivers,
                global_context_snippet=global_ctx,
                project_context_snippet=project_ctx,
                memory_lessons_snippet=lessons_ctx,
                caller_mode="zeus_supervised",
                enable_worker_orchestration=not self._config.record_only,
                state_dir=project_state_dir,
                nyx_skills_dir=nyx_skills_dir,
                project_slug=project.slug,
                olympus_home=self._config.olympus_home,
                preturn_recall_config=self._config.preturn_recall_config,
            ),
            run_dispatcher=dispatcher,
            execution_tracker=executor,
        )
        try:
            send_kwargs: dict[str, Any] = {
                "thread_id": resolved_thread_id,
                "constraints": constraints,
            }
            if delegated_locale is not None:
                send_kwargs["locale"] = delegated_locale
            turn, _ = hermes.send_message(objective, **send_kwargs)
        finally:
            hermes.close()
            executor.shutdown(wait=wait)

        dispatched_ids = [run.run_id for run in turn.dispatched_runs]
        reply = turn.assistant_message.content.strip()
        escalation_draft = extract_hermes_escalation_draft(
            run_store,
            turn,
            caller_mode="zeus_supervised",
            provider=self._provider,
        )
        needs_human = escalation_draft is not None
        status: DelegationStatus
        tool_trace = list(turn.assistant_message.tool_trace or [])
        action_tools = [
            str(entry.get("tool") or "")
            for entry in tool_trace
            if bool(entry.get("ok"))
            and str(entry.get("tool") or "")
            in {
                "dispatch_run",
                "spawn_worker",
                "promote_worker_changes",
                "cancel_worker",
                "run_local_fast_checks",
                "run_independent_verification",
                "benchmark_guard_freeze",
                "benchmark_guard_evaluate",
            }
        ]
        ground_truth: dict[str, Any] = {
            "tools_called": len(tool_trace),
            "action_tools_called": action_tools,
            "dispatched_run_ids": list(dispatched_ids),
            "unverified_claim_blocked": turn.stop_reason == "unverified_claim_blocked",
            "stop_reason": turn.stop_reason,
        }
        if dispatched_ids:
            if self._config.record_only:
                status = "dispatched"
            else:
                raw_statuses = [run.status for run in turn.dispatched_runs]
                status = aggregate_delegation_status(raw_statuses, fallback="dispatched")
                if status == "awaiting_human" or escalation_draft is not None:
                    status = "awaiting_human"
                    needs_human = True
            summary = "; ".join(
                f"{run.workflow_name}:{run.run_id} ({run.status})"
                for run in turn.dispatched_runs
            )
        else:
            if turn.stop_reason.startswith("provider_error") or (
                turn.stop_reason == "unverified_claim_blocked"
            ):
                status = "failed"
            elif escalation_draft is not None:
                status = "awaiting_human"
                needs_human = True
            else:
                status = "completed"
            summary = reply[:400]

        return ZeusProjectDelegationResult(
            hermes_thread_id=turn.thread.thread_id,
            dispatched_run_ids=dispatched_ids,
            status=status,
            summary=summary,
            assistant_reply=reply,
            needs_human=needs_human,
            escalation=escalation_draft,
            ground_truth=ground_truth,
        )

    def _persist_async_result(
        self,
        *,
        target_store: GlobalStore | None,
        project: ProjectRecord,
        delegation_id: str | None,
        result: ZeusProjectDelegationResult,
    ) -> None:
        if not delegation_id or target_store is None or target_store.read_only:
            return
        summary = (result.summary or result.assistant_reply or "").strip()[:400]
        try:
            existing = target_store.find_delegation(delegation_id)
            discovered_orch: list[str] = []
            if result.hermes_thread_id:
                proj_db = Path(project.state_dir).expanduser().resolve() / "olympus.db"
                discovered_orch = discover_hermes_orchestrator_run_ids_readonly(
                    proj_db,
                    result.hermes_thread_id,
                    since_iso=existing.created_at.isoformat() if existing is not None else None,
                )
            merged_run_ids = list(
                dict.fromkeys(
                    [
                        *(existing.dispatched_run_ids if existing is not None else ()),
                        *discovered_orch,
                        *result.dispatched_run_ids,
                    ]
                )
            )
            target_store.update_delegation(
                delegation_id,
                status=result.status,
                target_hermes_thread_id=result.hermes_thread_id,
                dispatched_run_ids=merged_run_ids if merged_run_ids else None,
                summary=summary,
            )
        except Exception as exc:  # noqa: BLE001 - never silently drop persistence failure
            logger.exception(
                "Failed to persist async Hermes completion for delegation %s (%s): %s",
                delegation_id,
                project.slug,
                exc,
            )
            return

        if (
            self._on_escalation is not None
            and (
                result.escalation is not None
                or result.needs_human
                or result.status == "awaiting_human"
            )
        ):
            try:
                self._on_escalation(project, delegation_id, result)
            except Exception as exc:  # noqa: BLE001 - surface escalation writeback error
                logger.exception(
                    "Failed to materialize async escalation for delegation %s (%s): %s",
                    delegation_id,
                    project.slug,
                    exc,
                )

        if result.status == "completed":
            _capture_completed_project_delivery_safe(
                olympus_home=resolve_olympus_home(self._config.olympus_home),
                project=project,
                run_ids=merged_run_ids,
                objective=(existing.objective if existing is not None else "") or summary,
            )

        if result.status in ("completed", "failed"):
            self._notify_completion(
                project=project,
                delegation_id=delegation_id,
                zeus_thread_id=existing.zeus_thread_id if existing is not None else "",
                status=result.status,
                objective=(existing.objective if existing is not None else "") or summary,
                assistant_reply=(result.assistant_reply or "").strip(),
                summary=summary,
                hermes_thread_id=result.hermes_thread_id,
                merged_run_ids=merged_run_ids,
                result=result,
            )

    def _persist_async_failure(
        self,
        *,
        target_store: GlobalStore | None,
        delegation_id: str | None,
        thread_id: str,
        project_slug: str,
        exc: BaseException,
        project: ProjectRecord | None = None,
    ) -> None:
        if not delegation_id or target_store is None or target_store.read_only:
            return
        failure_msg = f"Project Hermes bridge failed for '{project_slug}': {exc}"
        existing = None
        try:
            existing = target_store.find_delegation(delegation_id)
            target_store.update_delegation(
                delegation_id,
                status="failed",
                target_hermes_thread_id=thread_id,
                summary=failure_msg[:400],
            )
        except Exception as persist_exc:  # noqa: BLE001 - log writeback failure
            logger.exception(
                "Failed to persist async Hermes failure for delegation %s (%s): %s",
                delegation_id,
                project_slug,
                persist_exc,
            )
            return

        if project is not None:
            self._notify_completion(
                project=project,
                delegation_id=delegation_id,
                zeus_thread_id=existing.zeus_thread_id if existing is not None else "",
                status="failed",
                objective=(existing.objective if existing is not None else "") or failure_msg[:400],
                assistant_reply=failure_msg,
                summary=failure_msg[:400],
                hermes_thread_id=thread_id,
                merged_run_ids=list(existing.dispatched_run_ids) if existing is not None else [],
                result=None,
                error=str(exc),
            )

    def __call__(
        self,
        project: ProjectRecord,
        objective: str,
        constraints: list[str],
        mode: str,
    ) -> ZeusProjectDelegationResult:
        wait = bool(self._config.wait or mode == "sync")
        if wait:
            return self._execute_hermes_turn(
                project=project,
                objective=objective,
                constraints=constraints,
                wait=True,
            )

        project_root = Path(project.root_path).expanduser().resolve()
        project_state_dir = Path(project.state_dir).expanduser().resolve()
        run_store = RunStore(project_state_dir / "olympus.db")
        thread = run_store.get_or_create_hermes_thread(workspace_root=project_root)
        delegation_id = _ACTIVE_HERMES_DELEGATION_ID.get()
        target_store = self._resolve_global_store()
        dispatch_summary = (
            f"Dispatched asynchronously to {project.slug} Hermes ({thread.thread_id})."
        )

        with self._lock:
            if self._closed:
                raise RuntimeError("ProjectHermesBridgeRunner has been shut down.")

        # Persist running state BEFORE launching the background task so a fast
        # worker completion can never be overwritten back to "running".
        if delegation_id and target_store is not None and not target_store.read_only:
            target_store.update_delegation(
                delegation_id,
                status="running",
                target_hermes_thread_id=thread.thread_id,
                summary=dispatch_summary,
            )

        captured_constraints = list(constraints)

        def _run_async_turn() -> ZeusProjectDelegationResult:
            with active_delegation_scope(delegation_id):
                try:
                    result = self._execute_hermes_turn(
                        project=project,
                        objective=objective,
                        constraints=captured_constraints,
                        wait=False,
                        thread_id=thread.thread_id,
                    )
                except Exception as exc:  # noqa: BLE001 - log and persist failure truthfully
                    logger.exception(
                        "Async Hermes bridge failed for project '%s' (delegation=%s): %s",
                        project.slug,
                        delegation_id,
                        exc,
                    )
                    self._persist_async_failure(
                        target_store=target_store,
                        delegation_id=delegation_id,
                        thread_id=thread.thread_id,
                        project_slug=project.slug,
                        exc=exc,
                        project=project,
                    )
                    raise
                self._persist_async_result(
                    target_store=target_store,
                    project=project,
                    delegation_id=delegation_id,
                    result=result,
                )
                return result

        future = self._coordinator.submit(
            project=project,
            delegation_id=delegation_id,
            fn=_run_async_turn,
        )
        with self._lock:
            self._owned_futures.add(future)

        def _cleanup_owned(done_future: Future[ZeusProjectDelegationResult]) -> None:
            with self._lock:
                self._owned_futures.discard(done_future)

        future.add_done_callback(_cleanup_owned)
        return ZeusProjectDelegationResult(
            hermes_thread_id=thread.thread_id,
            dispatched_run_ids=[],
            status="running",
            summary=dispatch_summary,
            assistant_reply="",
            needs_human=False,
            escalation=None,
            ground_truth={
                "async_dispatched": True,
                "delegation_id": delegation_id,
                "project_slug": project.slug,
                "hermes_thread_id": thread.thread_id,
            },
        )

    def active_delegation_ids(self) -> list[str]:
        return self._coordinator.active_delegation_ids()

    def wait_delegation(
        self,
        delegation_id: str,
        *,
        timeout: float | None = None,
    ) -> ZeusProjectDelegationResult | None:
        return self._coordinator.wait_delegation(delegation_id, timeout=timeout)

    def wait_all(self, *, timeout: float | None = None) -> None:
        self._coordinator.wait_all(timeout=timeout)

    def shutdown(self, *, wait: bool = False) -> None:
        with self._lock:
            self._closed = True
            owned = list(self._owned_futures)
        if owned:
            if wait:
                wait_futures(owned)
            else:
                for fut in owned:
                    fut.cancel()
        self._coordinator.release_runner(id(self))


def build_default_project_hermes_bridge(
    *,
    provider: LLMProvider,
    config: ZeusConfig,
    store: GlobalStore | None = None,
    on_escalation: AsyncBridgeEscalationCallback | None = None,
    on_completion: AsyncBridgeCompletionCallback | None = None,
) -> ProjectHermesBridgeRunner:
    """Build the default bridge forwarding Zeus objectives into a project's isolated Hermes."""
    return ProjectHermesBridgeRunner(
        provider=provider,
        config=config,
        store=store,
        on_escalation=on_escalation,
        on_completion=on_completion,
    )


def build_default_scratch_runner(
    *,
    provider: LLMProvider,
    config: ZeusConfig,
) -> ScratchDirectRunner:
    """Build the default runner executing project-unaffiliated tasks in isolated scratch dirs."""

    def _run(
        delegation_id: str,
        prompt: str,
        workspace_dir: Path,
        state_dir: Path,
    ) -> ZeusScratchResult:
        ws = workspace_dir.expanduser().resolve()
        st = state_dir.expanduser().resolve()
        if ws == st or st.is_relative_to(ws) or ws.is_relative_to(st):
            raise ValueError(
                f"Scratch workspace_dir ({ws}) and state_dir ({st}) must be strictly disjoint."
            )
        ws.mkdir(parents=True, exist_ok=True)
        st.mkdir(parents=True, exist_ok=True)

        title = prompt.strip().splitlines()[0][:80] or f"Scratch task {delegation_id}"
        if config.record_only:
            store = RunStore(st / "olympus.db")
            run_id = store.create_run(
                title=title,
                mode=RunMode.EXECUTION,
                workflow_name="direct_agent",
                workspace_root=str(ws),
                workspace_mode="greenfield",
                task_type="feature",
                actor="zeus",
            )
            store.append_event(
                run_id=run_id,
                stage="graph",
                event_type="graph.input_recorded",
                actor="zeus",
                payload={
                    "raw_input": prompt,
                    "workspace_mode": "greenfield",
                    "task_type": "feature",
                    "dispatched_by": "zeus",
                    "delegation_id": delegation_id,
                },
            )
            return ZeusScratchResult(
                run_id=run_id,
                workspace_dir=str(ws),
                state_dir=str(st),
                status="dispatched",
                summary=f"Recorded direct_agent scratch run {run_id}",
            )

        executor = RunExecutionManager(
            mode="thread" if config.wait else "subprocess",
            state_dir=st,
        )
        base_cfg = SessionConfig(
            workspace_root=ws,
            state_dir=st,
            workspace_mode="greenfield",
            scope_enforcement="strict",
            **_provider_session_overrides(provider),
            stage_driver=config.stage_driver,
            worker_driver=config.worker_driver,
            reviewer_driver=config.reviewer_driver,
            pi_provider=config.pi_provider,
            thinking_level=config.thinking_level,
            execution_drivers=config.execution_drivers,
            provider_builder=lambda **_kwargs: provider,
        )
        req = HermesDispatchRequest(
            workflow_name="direct_agent",
            title=title,
            raw_input=prompt,
            workspace_mode="greenfield",
            task_type="feature",
            scope_paths=["."],
            scope_enforcement="strict",
            rationale=f"Zeus general scratch task {delegation_id}",
            workflow_family="direct",
            dispatch_mode="autonomous",
        )
        try:
            dispatched = executor.submit(req, base_config=base_cfg, wait=config.wait)
        finally:
            executor.shutdown(wait=config.wait)

        status = aggregate_delegation_status([dispatched.status], fallback="dispatched")
        return ZeusScratchResult(
            run_id=dispatched.run_id,
            workspace_dir=str(ws),
            state_dir=str(st),
            status=status,
            summary=f"direct_agent:{dispatched.run_id} ({dispatched.status})",
        )

    return _run

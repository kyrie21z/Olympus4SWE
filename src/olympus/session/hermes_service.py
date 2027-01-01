"""HermesService: workspace-scoped Hermes Project Chief-of-Staff orchestration service."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sqlite3
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from olympus.core.contracts import (
    HermesDispatchedRun,
    HermesMessage,
    HermesThread,
    HermesTurnResult,
    RunMode,
    RunStatus,
)
from olympus.core.global_context import GlobalContextError
from olympus.core.global_store import GlobalStore, GlobalStoreError
from olympus.core.host_exec_policy import redact_secrets
from olympus.core.locale import build_assistant_locale_hint, normalize_locale
from olympus.core.store import ConcurrencyConflictError, NotFoundError, RunStore
from olympus.harness.driver import (
    ActiveTurnHandle,
    AgentDriver,
    ExecutionDriversConfig,
)
from olympus.memory import (
    NyxMemoryError,
    NyxVault,
    PreTurnRecallResult,
    run_preturn_recall,
)
from olympus.providers.base import LLMProvider
from olympus.providers.types import ChatMessage
from olympus.session.hermes_catalog import (
    load_workflow_catalog,
    summarize_workflow_catalog,
)
from olympus.session.hermes_escalation import _parse_structured_escalation_marker
from olympus.session.hermes_mcp import (
    extract_benchmark_guard_telemetry,
    extract_plan_update_telemetry,
)
from olympus.session.hermes_prompts import (
    _ACTIVE_HERMES_DELEGATION_ID,
    HermesConfig,
    HermesDispatchRequest,
    HermesRunDispatcher,
    RunExecutionTracker,
    _compact_workflow_description,
    _render_hermes_orchestrator_addendum,
    _render_hermes_system_prompt,
    active_delegation_scope,
)
from olympus.session.hermes_runtime import (
    _detect_unverified_action_claims,
    _extract_accepted_spec_handoff_key,
    _HermesRouterOutcome,
    _run_hermes_router_turn,
    run_hermes_driver_turn,
    wrap_driver_with_optional_quota_fallback,
)
from olympus.session.hermes_toolkit import HermesToolkit
from olympus.session.router import (
    classify_rail_to_fence_route,
    detect_explicit_workflow_opt_in,
)
from olympus.session.skills import (
    discover_builtin_pstack_skills,
    discover_project_skills,
    format_builtin_pstack_skills_index,
    format_project_skills_index,
)
from olympus.session.worker_orchestrator import WorkerOrchestrator

logger = logging.getLogger("olympus.session.hermes")


class HermesService:
    """Workspace-scoped Hermes Project Chief-of-Staff orchestration service.

    Designed for direct reuse across CLI, ``SessionRunner --workflow auto``,
    trajectory evals, and future Ariadne Web REST/SSE handlers.
    """

    def __init__(
        self,
        *,
        store: RunStore,
        provider: LLMProvider,
        config: HermesConfig | None = None,
        run_dispatcher: HermesRunDispatcher | None = None,
        execution_tracker: RunExecutionTracker | None = None,
        worker_orchestrator: WorkerOrchestrator | None = None,
    ) -> None:
        self.store = store
        self.provider = provider
        self.config = config or HermesConfig()
        self._run_dispatcher = run_dispatcher
        self._execution_tracker = execution_tracker
        self._worker_orchestrator = worker_orchestrator
        self._owns_worker_orchestrator = False
        self.last_preturn_recall: PreTurnRecallResult | None = None

    def _resolve_preturn_olympus_home(self) -> Path | None:
        """Resolve an explicitly configured OLYMPUS_HOME for Hermes pre-turn recall.

        Never scans global ``~/.olympus`` implicitly so isolated unit tests stay hermetic.
        """
        if self.config.olympus_home is not None:
            return self.config.olympus_home
        if (
            self.config.nyx_skills_dir is not None
            and len(self.config.nyx_skills_dir.parents) >= 3
        ):
            return self.config.nyx_skills_dir.parents[2]
        return None

    def _run_hermes_preturn_recall(
        self,
        *,
        thread: HermesThread,
        query: str,
        orchestrator: WorkerOrchestrator | None = None,
        toolkit: HermesToolkit | None = None,
    ) -> PreTurnRecallResult | None:
        """Run Pre-Turn Lightweight Recall once for a Hermes turn and emit telemetry."""
        olympus_home = self._resolve_preturn_olympus_home()
        if olympus_home is None:
            self.last_preturn_recall = None
            return None
        try:
            vault = NyxVault(olympus_home)
            if vault.context_dir.is_symlink():
                self.last_preturn_recall = None
                return None
            raw_slug = self.config.project_slug
            if raw_slug is None:
                global_db = olympus_home / "global.db"
                if global_db.is_file() and not global_db.is_symlink():
                    if thread.workspace_root:
                        with contextlib.suppress(
                            GlobalStoreError, OSError, sqlite3.Error, ValueError
                        ):
                            proj = GlobalStore(global_db, read_only=True).get_project_by_root(
                                thread.workspace_root
                            )
                            if proj is not None and proj.status != "archived":
                                raw_slug = proj.slug
                elif orchestrator is not None:
                    raw_slug = orchestrator.project_slug
            resolved_slug = (
                raw_slug.strip() if isinstance(raw_slug, str) and raw_slug.strip() else None
            )
            result = run_preturn_recall(
                vault,
                query=query,
                session_id=f"hermes:{thread.thread_id}",
                scope="hermes",
                project_slug=resolved_slug,
                config=self.config.preturn_recall_config,
            )
        except (NyxMemoryError, GlobalContextError, sqlite3.Error, OSError):
            self.last_preturn_recall = None
            return None

        self.last_preturn_recall = result
        payload = result.to_event_payload()
        logger.info("nyx_preturn_recall %s", json.dumps(payload, ensure_ascii=False))

        target_run_id: str | None = None
        if toolkit is not None:
            for card in reversed(toolkit.dispatched_runs):
                if card.run_id:
                    target_run_id = card.run_id
                    break
        if target_run_id is None and orchestrator is not None:
            with contextlib.suppress(Exception):
                target_run_id = orchestrator._find_persisted_run_id(thread.thread_id)
        if target_run_id is None:
            with contextlib.suppress(Exception):
                recent_runs = self.store.list_runs(
                    limit=1,
                    workspace_root=thread.workspace_root,
                )
                if recent_runs:
                    candidate_id = str(recent_runs[0].get("run_id") or "").strip()
                    if candidate_id:
                        target_run_id = candidate_id
        if target_run_id is not None:
            with contextlib.suppress(Exception):
                self.store.append_event(
                    run_id=target_run_id,
                    stage="hermes",
                    event_type="nyx_preturn_recall",
                    actor="hermes",
                    payload=payload,
                )
        return result

    def _resolve_worker_orchestrator(
        self, workspace_root: Path | None
    ) -> WorkerOrchestrator | None:
        if self._worker_orchestrator is not None:
            return self._worker_orchestrator
        if not self.config.enable_worker_orchestration or workspace_root is None:
            return None
        state_dir = (
            self.config.state_dir.resolve()
            if self.config.state_dir is not None
            else self.store.db_path.parent.resolve()
        )
        if self.config.execution_drivers is not None:
            base = self.config.execution_drivers
            exec_drivers = ExecutionDriversConfig.resolve(
                stage_driver=self.config.stage_driver or base.stage_driver,
                worker_driver=self.config.worker_driver or base.worker_driver,
                reviewer_driver=self.config.reviewer_driver or base.reviewer_driver,
                role_drivers=self.config.role_drivers or base.role_drivers or None,
                stage_target=base.stage_target,
                worker_target=base.worker_target,
                reviewer_target=base.reviewer_target,
                role_targets=base.role_targets or None,
                monitor_model=base.monitor_model,
                thinking_level=self.config.thinking_level or base.thinking_level,
                pi_provider=self.config.pi_provider or base.pi_provider,
                context_window=base.context_window,
                fallback_driver=self.config.fallback_driver or base.fallback_driver,
                fallback_model=self.config.fallback_model or base.fallback_model,
            )
        else:
            eff_stage = self.config.stage_driver
            eff_worker = self.config.worker_driver
            eff_reviewer = self.config.reviewer_driver
            eff_thinking = self.config.thinking_level
            eff_pi_provider = self.config.pi_provider
            eff_fb_driver = self.config.fallback_driver
            eff_fb_model = self.config.fallback_model
            env_home = os.getenv("OLYMPUS_HOME", "").strip()
            effective_home = self.config.olympus_home or (
                Path(env_home) if env_home else None
            )
            if effective_home is not None:
                from olympus.harness.catalog import load_role_model_defaults

                exec_drivers = load_role_model_defaults(
                    effective_home
                ).resolve_execution_drivers(
                    stage_driver=eff_stage,
                    worker_driver=eff_worker,
                    reviewer_driver=eff_reviewer,
                    role_drivers=self.config.role_drivers or None,
                    thinking_level=eff_thinking,
                    pi_provider=eff_pi_provider,
                    fallback_driver=eff_fb_driver,
                    fallback_model=eff_fb_model,
                )
            else:
                exec_drivers = ExecutionDriversConfig.resolve(
                    stage_driver=eff_stage,
                    worker_driver=eff_worker,
                    reviewer_driver=eff_reviewer,
                    thinking_level=eff_thinking,
                    pi_provider=eff_pi_provider,
                    role_drivers=self.config.role_drivers or None,
                    fallback_driver=eff_fb_driver,
                    fallback_model=eff_fb_model,
                )
        self._worker_orchestrator = WorkerOrchestrator(
            store=self.store,
            workspace_root=workspace_root,
            state_dir=state_dir,
            execution_drivers=exec_drivers,
            provider=self.provider,
            nyx_skills_dir=self.config.nyx_skills_dir,
            config=self.config.orchestrator_config,
            project_slug=self.config.project_slug,
            olympus_home=self.config.olympus_home,
        )
        self._owns_worker_orchestrator = True
        return self._worker_orchestrator

    def close(self) -> None:
        """Release resources owned by this HermesService instance."""
        if self._owns_worker_orchestrator and self._worker_orchestrator is not None:
            self._worker_orchestrator.shutdown(wait=True)
            self._worker_orchestrator = None
            self._owns_worker_orchestrator = False

    def _mark_orchestrator_run_status(
        self,
        run_id: str,
        target_status: RunStatus,
        *,
        reason: str,
        allowed_from: tuple[RunStatus, ...] = (
            RunStatus.CREATED,
            RunStatus.RUNNING,
            RunStatus.PAUSED,
            RunStatus.AWAITING_HUMAN,
        ),
    ) -> None:
        """Persist a deterministic control-plane status transition on a backing orchestrator run."""
        summary = re.sub(r"\s+", " ", reason).strip()[:300] or target_status.value
        for _ in range(2):
            try:
                snap = self.store.get_run(run_id)
            except NotFoundError:
                return
            if snap["status"] not in allowed_from:
                return
            if snap["status"] == target_status:
                return
            try:
                self.store.set_run_status(
                    run_id,
                    target_status,
                    expected_revision=int(snap["state_revision"]),
                    actor="hermes",
                    stage="hermes_orchestrator",
                    detail={"reason": summary, "error": summary},
                )
                return
            except ConcurrencyConflictError:
                continue
            except Exception:  # noqa: BLE001 - never fail turn completion on status persistence
                return

    def _mark_orchestrator_run_paused(self, run_id: str, *, reason: str) -> None:
        """Persist PAUSED status on a backing ``hermes_orchestrator`` run after a provider error.

        Uses ``PAUSED`` (matching ``WorkerOrchestrator.shutdown``) rather than terminal
        ``FAILED`` so the run leaves ``RUNNING`` cleanly while remaining resumable on
        a subsequent ``handoff_hermes`` retry or follow-up turn on the same thread.
        """
        self._mark_orchestrator_run_status(
            run_id,
            RunStatus.PAUSED,
            reason=reason or "provider_error",
            allowed_from=(RunStatus.CREATED, RunStatus.RUNNING, RunStatus.AWAITING_HUMAN),
        )

    def build_workflow_catalog(self) -> list[dict[str, Any]]:
        catalog = load_workflow_catalog(self.config.custom_workflows)
        return summarize_workflow_catalog(catalog)

    def get_or_create_thread(
        self,
        *,
        workspace_id: str | None = None,
        workspace_root: Path | str | None = None,
        title: str | None = None,
    ) -> HermesThread:
        effective_ws_id = workspace_id if workspace_id is not None else self.config.workspace_id
        effective_ws_root = (
            workspace_root if workspace_root is not None else self.config.workspace_root
        )
        return self.store.get_or_create_hermes_thread(
            workspace_id=effective_ws_id,
            workspace_root=effective_ws_root,
            title=title,
        )

    def get_thread(self, thread_id: str) -> HermesThread | None:
        return self.store.get_hermes_thread(thread_id)

    def list_threads(
        self,
        *,
        workspace_id: str | None = None,
        limit: int = 50,
    ) -> list[HermesThread]:
        return self.store.list_hermes_threads(workspace_id=workspace_id, limit=limit)

    def list_messages(
        self,
        thread_id: str,
        *,
        after_seq: int = 0,
        limit: int | None = None,
    ) -> list[HermesMessage]:
        return self.store.list_hermes_messages(thread_id, after_seq=after_seq, limit=limit)

    def reset_thread(self, thread_id: str) -> int:
        return self.store.reset_hermes_thread(thread_id)

    def _assert_thread_matches_config(self, thread: HermesThread) -> None:
        if (
            self.config.workspace_id is not None
            and thread.workspace_id is not None
            and self.config.workspace_id != thread.workspace_id
        ):
            raise ValueError(
                f"Hermes thread '{thread.thread_id}' is bound to workspace_id "
                f"'{thread.workspace_id}', not '{self.config.workspace_id}'"
            )
        if self.config.workspace_root is not None and thread.workspace_root is not None:
            cfg_root = self.config.workspace_root.resolve()
            thr_root = Path(thread.workspace_root).resolve()
            if cfg_root != thr_root:
                raise ValueError(
                    f"Hermes thread '{thread.thread_id}' is bound to workspace "
                    f"'{thr_root}', not '{cfg_root}'"
                )

    def _default_dispatcher(self, thread: HermesThread) -> HermesRunDispatcher:
        bound_root = Path(thread.workspace_root) if thread.workspace_root else None
        bound_ws_id = thread.workspace_id

        def _dispatch(req: HermesDispatchRequest) -> HermesDispatchedRun:
            run_id = self.store.create_run(
                title=req.title,
                mode=RunMode.EXECUTION,
                workflow_name=req.workflow_name,
                workspace_root=bound_root,
                workspace_id=bound_ws_id,
                workspace_mode=req.workspace_mode,
                task_type=req.task_type,
                base_ref=req.base_ref,
                scope_paths=list(req.scope_paths),
                actor="hermes",
                hermes_turn_fence=req.turn_fence,
            )
            payload: dict[str, Any] = {
                "raw_input": req.raw_input,
                "constraints": list(req.constraints),
                "workspace_id": bound_ws_id,
                "workspace_mode": req.workspace_mode,
                "task_type": req.task_type,
                "base_ref": req.base_ref,
                "scope_paths": list(req.scope_paths),
                "scope_enforcement": req.scope_enforcement,
                "dispatched_by": "hermes",
                "hermes_thread_id": thread.thread_id,
                "hermes_rationale": req.rationale,
            }
            if req.hillclimb_config is not None:
                payload["hillclimb_config"] = dict(req.hillclimb_config)
            thread_locale = normalize_locale(thread.locale)
            if thread_locale is not None:
                payload["locale"] = thread_locale
            self.store.append_event(
                run_id=run_id,
                stage="graph",
                event_type="graph.input_recorded",
                actor="hermes",
                payload=payload,
            )
            return HermesDispatchedRun(
                run_id=run_id,
                title=req.title,
                workflow_name=req.workflow_name,
                workflow_family=req.workflow_family,
                dispatch_mode=req.dispatch_mode,
                status="created",
                scope_paths=list(req.scope_paths),
                rationale=req.rationale,
            )

        return _dispatch

    def _build_context_preamble(
        self,
        *,
        thread: HermesThread,
        catalog_summary: Sequence[Mapping[str, Any]],
        constraints: Sequence[str],
        orchestrator_active: bool | None = None,
        include_deprecated: bool | None = None,
        route_hint: Mapping[str, Any] | None = None,
        preturn_recall_xml: str = "",
    ) -> str:
        sections: list[str] = []
        ws_lines = [
            f"thread_id: {thread.thread_id}",
            f"workspace_id: {thread.workspace_id or 'none'}",
            f"workspace_root: {thread.workspace_root or 'unbound (spec_only)'}",
            f"default_workspace_mode: {self.config.default_workspace_mode}",
        ]
        if self.config.default_base_ref:
            ws_lines.append(f"default_base_ref: {self.config.default_base_ref}")
        if self.config.default_scope_enforcement:
            ws_lines.append(f"default_scope_enforcement: {self.config.default_scope_enforcement}")
        if constraints:
            ws_lines.append(
                "explicit_constraints: " + json.dumps(list(constraints), ensure_ascii=False)
            )
        sections.append("## Workspace Context\n" + "\n".join(ws_lines))

        wf_lines: list[str] = []
        for wf in catalog_summary:
            flags = [
                f"family={wf['family']}",
                f"autonomy={wf['autonomy']}",
                f"cost={wf['cost_tier']}",
                f"stop_after={wf['stop_after']}",
                f"mode={wf['dispatch_mode']}",
                "mutates=yes" if wf["mutates_workspace"] else "mutates=no",
                f"scope={wf['default_scope_enforcement']}",
            ]
            if wf["requires_workspace"]:
                flags.append("requires_ws=yes")
            if wf["requires_hillclimb_config"]:
                flags.append("REQUIRES=hillclimb_config")
            cue = str(wf.get("routing_cue") or "").strip()
            desc = _compact_workflow_description(str(wf.get("description") or ""))
            scenarios = "; ".join(
                str(s).strip() for s in wf.get("applicable_scenarios", ()) if str(s).strip()
            )
            anti = "; ".join(
                str(a).strip() for a in wf.get("anti_patterns", ()) if str(a).strip()
            )
            detail_lines = [f"- `{wf['name']}` ({', '.join(flags)})"]
            if desc and desc != cue:
                detail_lines.append(f"  desc: {desc}")
            if cue:
                detail_lines.append(f"  cue: {cue}")
            if scenarios:
                detail_lines.append(f"  use: {scenarios}")
            if anti:
                detail_lines.append(f"  avoid: {anti}")
            wf_lines.append("\n".join(detail_lines))
        sections.append("## Available Workflows\n" + "\n".join(wf_lines))

        global_snippet = self.config.global_context_snippet.strip()[:3_000]
        if global_snippet:
            sections.append(f"## Global Preferences & Rules (Read-Only)\n{global_snippet}")

        project_snippet = self.config.project_context_snippet.strip()[:2_000]
        if project_snippet:
            sections.append(f"## Project Context (Read-Only)\n{project_snippet}")

        lessons_snippet = self.config.memory_lessons_snippet.strip()[:1_500]
        if lessons_snippet:
            sections.append(f"## Recalled Nyx Lessons (Read-Only)\n{lessons_snippet}")

        ws_path = Path(thread.workspace_root).resolve() if thread.workspace_root else None
        discovered_skills = discover_project_skills(
            ws_path,
            nyx_skills_dir=self.config.nyx_skills_dir,
        )
        skills_index = format_project_skills_index(discovered_skills)
        if skills_index:
            sections.append(f"## Project Playbooks & Skills (Read-Only)\n{skills_index}")

        effective_orchestrator_active = (
            self._worker_orchestrator is not None
            or (self.config.enable_worker_orchestration and bool(thread.workspace_root))
            if orchestrator_active is None
            else orchestrator_active
        )
        effective_include_deprecated = (
            (not effective_orchestrator_active)
            if include_deprecated is None
            else include_deprecated
        )
        if effective_orchestrator_active:
            builtin_pstack_index = format_builtin_pstack_skills_index(
                discover_builtin_pstack_skills()
            )
            if builtin_pstack_index:
                sections.append(
                    f"## Built-in Rail->Fence Playbook Skills (pstack/*.md)\n{builtin_pstack_index}"
                )
            if route_hint:
                mode = str(route_hint.get("mode") or "rail_to_fence")
                skills_hint = ", ".join(str(s) for s in route_hint.get("recommended_skills") or ())
                prims_hint = ", ".join(
                    str(p) for p in route_hint.get("recommended_primitives") or ()
                )
                hint_lines = [f"mode: {mode}"]
                if route_hint.get("task_kind"):
                    hint_lines.append(f"task_kind: {route_hint['task_kind']}")
                if skills_hint:
                    hint_lines.append(f"recommended_skills: {skills_hint}")
                if prims_hint:
                    hint_lines.append(f"recommended_primitives: {prims_hint}")
                if route_hint.get("explicit_workflows"):
                    hint_lines.append(
                        "explicit_opt_in_workflows: "
                        + ", ".join(str(w) for w in route_hint["explicit_workflows"])
                    )
                sections.append(
                    "## Active Turn Route Hint (Rail -> Fence)\n" + "\n".join(hint_lines)
                )
            sections.append(
                _render_hermes_orchestrator_addendum(
                    include_deprecated=effective_include_deprecated
                )
            )

        if self.config.caller_mode == "zeus_supervised":
            sections.append(
                "## Supervision Mode (Zeus-Supervised)\n"
                "You are operating under Global Zeus supervision. Resolve repository-verifiable "
                "facts locally using read-only repo tools. Separate internal engineering choices "
                "from user-level decisions: decide internal implementation details autonomously "
                "using repo conventions or the recommended default (e.g., internal JSON field "
                "names like `{ active, count }` vs `{ liked, *Count }`, internal route "
                "deduplication, code style/refactoring preferences, test layout)—NEVER escalate "
                "those to the user. Only escalate to Global Zeus for genuine user-level "
                "product/scope/UX trade-offs, breaking external contracts, gate approvals, or "
                "real blockers. When you must escalate (including blocked runs):\n"
                "1. Ask ONE core decision per escalation card (never mix two unrelated choices).\n"
                "2. Write `question` in 1-2 plain sentences explaining what happened and what "
                "decision is needed (NO stack traces, NO absolute paths, NO node:internal, NO "
                "raw file paths, JSON braces/field lists, test counts, or Markdown backtick "
                "dumps in the headline).\n"
                "3. Provide 2-3 balanced clickable options with short natural-language `label` "
                "(<= 12-16 Chinese chars or concise phrase), one-sentence `summary`, concrete "
                "`failure_cost`, at least one `is_do_nothing_baseline=true` safe baseline, and "
                "optional `recommended_option_id`.\n"
                "4. Push technical details (file paths, JSON field names, routes, test counts) "
                "into the `evidence` array instead of the headline. Never rewrite `raw_error`; "
                "the control plane preserves raw error evidence verbatim.\n"
                '[ESCALATION]{"category":"decision|clarification|approval|blocked|emergency",'
                '"risk_tier":"low|medium|high","question":"...","recommended_option_id":"...",'
                '"options":[{"option_id":"...","label":"...","summary":"...",'
                '"failure_cost":"...","is_do_nothing_baseline":false}],'
                '"evidence":["path:line ..."]}[/ESCALATION]'
            )

        if preturn_recall_xml.strip():
            sections.append(f"## Nyx Pre-Turn Recall\n{preturn_recall_xml.strip()}")

        return "\n\n".join(sections)

    @staticmethod
    def _is_failed_empty_assistant_turn(msg: HermesMessage) -> bool:
        return (
            msg.role == "assistant"
            and not msg.dispatched_runs
            and (
                msg.content.startswith("Hermes stopped (provider_error:")
                or msg.content.startswith("Zeus stopped (provider_error:")
            )
        )

    def _build_turn_messages(
        self,
        *,
        thread: HermesThread,
        history: Sequence[HermesMessage],
        user_message: str,
        catalog_summary: Sequence[Mapping[str, Any]],
        constraints: Sequence[str],
        orchestrator_active: bool | None = None,
        include_deprecated: bool | None = None,
        route_hint: Mapping[str, Any] | None = None,
        locale: str | None = None,
        preturn_recall_xml: str = "",
    ) -> list[ChatMessage]:
        effective_orchestrator_active = (
            self._worker_orchestrator is not None
            or (self.config.enable_worker_orchestration and bool(thread.workspace_root))
            if orchestrator_active is None
            else orchestrator_active
        )
        effective_include_deprecated = (
            (not effective_orchestrator_active)
            if include_deprecated is None
            else include_deprecated
        )
        preamble = self._build_context_preamble(
            thread=thread,
            catalog_summary=catalog_summary,
            constraints=constraints,
            orchestrator_active=effective_orchestrator_active,
            include_deprecated=effective_include_deprecated,
            route_hint=route_hint,
            preturn_recall_xml=preturn_recall_xml,
        )
        # Group cleaned history into complete (user, assistant) turn pairs so Q&A pairs are
        # never split or orphaned when sliced by history_limit, and enforce one unified
        # history_char_budget across verbatim tail + dispatched run ledger + folded summary.
        turn_units: list[list[HermesMessage]] = []
        idx = 0
        raw_recent = (
            list(history[-self.config.history_limit :])
            if self.config.history_limit > 0
            else []
        )
        while idx < len(raw_recent):
            cur = raw_recent[idx]
            if cur.role == "user":
                if idx + 1 < len(raw_recent) and raw_recent[idx + 1].role == "assistant":
                    nxt = raw_recent[idx + 1]
                    if not self._is_failed_empty_assistant_turn(nxt):
                        turn_units.append([cur, nxt])
                    idx += 2
                    continue
                idx += 1
                continue
            # Drop orphaned assistant messages whose user prompt was sliced off or missing.
            idx += 1

        def _render_msg(msg: HermesMessage) -> ChatMessage:
            content = msg.content
            if msg.dispatched_runs:
                tags = ", ".join(
                    f"{r.workflow_name}:{r.run_id}({r.status})" for r in msg.dispatched_runs
                )
                content = f"{content}\n[dispatched: {tags}]"
            role: Literal["user", "assistant"] = "user" if msg.role == "user" else "assistant"
            return ChatMessage(role=role, content=content)

        budget = max(0, self.config.history_char_budget)
        recent_cap = max(2, self.config.history_recent_messages)

        # 1) Build pinned dispatched-runs ledger strictly within budget.
        all_dispatched_lines: list[str] = []
        seen_runs: set[str] = set()
        for unit in turn_units:
            for msg in unit:
                for run in msg.dispatched_runs:
                    if run.run_id in seen_runs:
                        continue
                    seen_runs.add(run.run_id)
                    scope_note = (
                        f" scope={','.join(run.scope_paths[:4])}" if run.scope_paths else ""
                    )
                    all_dispatched_lines.append(
                        f"- {run.run_id}: {run.workflow_name} [{run.status}] "
                        f"{run.title}{scope_note}"
                    )

        # Deduplicate repeated [ACCEPTED_SPEC_HANDOFF] turns with the same handoff_key,
        # keeping only the latest occurrence (so retried handoffs do not balloon the prompt).
        deduped_units: list[list[HermesMessage]] = []
        seen_handoff_keys: set[str] = set()
        current_handoff_key = _extract_accepted_spec_handoff_key(user_message)
        if current_handoff_key is not None:
            seen_handoff_keys.add(current_handoff_key)
        for unit in reversed(turn_units):
            unit_handoff_key = _extract_accepted_spec_handoff_key(unit[0].content)
            if unit_handoff_key is not None:
                if unit_handoff_key in seen_handoff_keys:
                    continue
                seen_handoff_keys.add(unit_handoff_key)
            deduped_units.append(unit)
        deduped_units.reverse()
        turn_units = deduped_units

        ledger_header = "## Thread Dispatched Runs Ledger\n"
        summary_header = "## Folded Earlier Conversation Summary\n"
        used_chars = 0
        dispatched_ledger: list[str] = []
        if all_dispatched_lines and budget > len(ledger_header):
            ledger_cap = min(budget, max(len(ledger_header), budget // 2))
            ledger_used = len(ledger_header)
            for line in reversed(all_dispatched_lines[-20:]):
                cost = len(line) + (1 if dispatched_ledger else 0)
                if ledger_used + cost > ledger_cap:
                    break
                dispatched_ledger.append(line)
                ledger_used += cost
            dispatched_ledger.reverse()
            if dispatched_ledger:
                used_chars += ledger_used

        # 2) Pack newest whole turn units verbatim without splitting any user+assistant pair.
        selected_units: list[list[ChatMessage]] = []
        selected_msg_count = 0
        split_at = 0
        for u_idx in range(len(turn_units) - 1, -1, -1):
            unit_msgs = [_render_msg(m) for m in turn_units[u_idx]]
            unit_chars = sum(len(m.content) for m in unit_msgs)
            if (
                selected_msg_count + len(unit_msgs) > recent_cap
                or used_chars + unit_chars > budget
            ):
                split_at = u_idx + 1
                break
            selected_units.append(unit_msgs)
            selected_msg_count += len(unit_msgs)
            used_chars += unit_chars
        selected_units.reverse()
        verbatim_tail = [m for unit in selected_units for m in unit]

        # 3) Fold earlier turns strictly within remaining budget.
        folded_lines: list[str] = []
        folded_source = [m for unit in turn_units[:split_at] for m in unit]
        remaining = budget - used_chars
        if folded_source and remaining > len(summary_header) + 16:
            folded_used = len(summary_header)
            for msg in folded_source:
                snippet = " ".join(msg.content.split())[:100]
                line = f"- [{msg.role}] {snippet}"
                cost = len(line) + (1 if folded_lines else 0)
                if folded_used + cost > remaining:
                    avail = remaining - folded_used - (1 if folded_lines else 0)
                    if avail >= 16:
                        folded_lines.append(line[:avail])
                    break
                folded_lines.append(line)
                folded_used += cost

        system_parts = [
            _render_hermes_system_prompt(
                orchestrator_active=effective_orchestrator_active,
                include_deprecated=effective_include_deprecated,
            ),
            preamble,
        ]
        locale_hint = build_assistant_locale_hint(locale)
        if locale_hint is not None:
            system_parts.append(locale_hint)
        if dispatched_ledger:
            system_parts.append(ledger_header + "\n".join(dispatched_ledger))
        if folded_lines:
            system_parts.append(summary_header + "\n".join(folded_lines))

        messages: list[ChatMessage] = [
            ChatMessage(role="system", content="\n\n".join(system_parts))
        ]
        messages.extend(verbatim_tail)
        messages.append(ChatMessage(role="user", content=user_message))
        return messages

    def _resolve_native_driver(self) -> tuple[AgentDriver, dict[str, Any]] | None:
        """Return ``(driver, driver_opts)`` when ``self.provider`` wraps a read-only MCP driver."""
        if not getattr(self.provider, "supports_external_driver", False):
            return None
        unwrapped = getattr(self.provider, "driver", None)
        if unwrapped is None:
            return None
        if not getattr(unwrapped, "supports_read_only", True):
            return None
        if not getattr(unwrapped, "supports_mcp_servers", False):
            return None
        target = getattr(self.provider, "target", None)
        effective_pi = (
            target.effective_pi_provider()
            if target is not None and hasattr(target, "effective_pi_provider")
            else self.config.pi_provider
        )
        raw_model = getattr(target, "model", None)
        if not raw_model and hasattr(self.provider, "model_name"):
            raw_model = getattr(self.provider, "model_name", None)
        thinking_level = (
            getattr(target, "thinking_level", None)
            or getattr(self.provider, "thinking_level", None)
            or self.config.thinking_level
        )
        context_window = getattr(target, "context_window", None)
        wrapped_driver = wrap_driver_with_optional_quota_fallback(
            unwrapped,
            primary_model=raw_model,
            fallback_driver=self.config.fallback_driver,
            fallback_model=self.config.fallback_model,
            target=target,
            execution_drivers=self.config.execution_drivers,
            thinking_level=thinking_level,
            pi_provider=effective_pi,
            context_window=context_window,
            store=self.store,
        )
        return wrapped_driver, {
            "model": raw_model,
            "pi_provider": effective_pi,
            "thinking_level": thinking_level,
            "context_window": context_window,
        }

    def _emit_live_tool_event(
        self,
        *,
        thread: HermesThread,
        toolkit: HermesToolkit,
        orchestrator: WorkerOrchestrator | None,
        tool_name: str,
        arguments: Mapping[str, Any],
        output: str,
        ok: bool,
        tool_call_index: int,
    ) -> None:
        """Persist a live ``hermes.tool_called`` SQLite event and invoke optional callback."""
        compact_args: dict[str, Any] = {}
        for key, value in arguments.items():
            if isinstance(value, str) and len(value) > 200:
                compact_args[key] = value[:200] + "..."
            else:
                compact_args[key] = value
        payload: dict[str, Any] = {
            "thread_id": thread.thread_id,
            "tool_name": tool_name,
            "ok": ok,
            "arguments": compact_args,
            "summary": redact_secrets(output)[:240],
            "tool_call_index": tool_call_index,
        }
        bg_telemetry = extract_benchmark_guard_telemetry(tool_name, output)
        if bg_telemetry is not None:
            payload["benchmark_guard"] = bg_telemetry
        plan_telemetry = extract_plan_update_telemetry(tool_name, output)
        if plan_telemetry is not None:
            payload["plan_update"] = plan_telemetry

        orch_run_id: str | None = None
        for card in reversed(toolkit.dispatched_runs):
            if card.workflow_name == "hermes_orchestrator" and card.run_id:
                orch_run_id = card.run_id
                break
        if orch_run_id is None and orchestrator is not None:
            with contextlib.suppress(Exception):
                orch_run_id = orchestrator._find_persisted_run_id(thread.thread_id)
            if orch_run_id is None and self.config.caller_mode == "zeus_supervised":
                with contextlib.suppress(Exception):
                    orch_run_id = orchestrator._ensure_backing_run(thread.thread_id)

        if orch_run_id is not None:
            payload["run_id"] = orch_run_id
            with contextlib.suppress(Exception):
                self.store.append_event(
                    run_id=orch_run_id,
                    stage="hermes_orchestrator",
                    event_type="hermes.tool_called",
                    actor="hermes",
                    payload=payload,
                )

        if self.config.on_tool_event is not None:
            with contextlib.suppress(Exception):
                self.config.on_tool_event(dict(payload))

    def _run_hermes_driver_turn(
        self,
        *,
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
        return run_hermes_driver_turn(
            config=self.config,
            emit_live_tool_event=self._emit_live_tool_event,
            driver=driver,
            driver_opts=driver_opts,
            toolkit=toolkit,
            orchestrator=orchestrator,
            thread=thread,
            effective_ws_root=effective_ws_root,
            initial_messages=initial_messages,
            incremental_user_prompt=incremental_user_prompt,
            max_steps=max_steps,
            on_handle=on_handle,
            cancel_event=cancel_event,
        )

    def send_message(
        self,
        message: str,
        *,
        thread_id: str | None = None,
        delegation_id: str | None = None,
        constraints: Sequence[str] = (),
        hillclimb_config: Mapping[str, Any] | None = None,
        run_dispatcher: HermesRunDispatcher | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
        cancel_event: threading.Event | None = None,
        locale: str | None = None,
    ) -> tuple[HermesTurnResult, list[HermesDispatchRequest]]:
        """Process one user turn through Hermes and persist both turns in SQLite.

        Enforces workspace binding against the resolved thread and fences assistant
        commits against concurrent turns or mid-turn thread resets via ``generation``
        and ``expected_prev_seq``.
        """
        clean_message = message.strip()
        if not clean_message:
            raise ValueError("Hermes message must be non-empty")

        if thread_id is not None:
            existing = self.store.get_hermes_thread(thread_id)
            if existing is None:
                raise NotFoundError(f"Hermes thread '{thread_id}' not found")
            self._assert_thread_matches_config(existing)
            thread = existing
        else:
            thread = self.get_or_create_thread()

        explicit_locale = normalize_locale(locale)
        if explicit_locale is not None:
            updated_thread = self.store.update_hermes_thread_locale(
                thread.thread_id, explicit_locale
            )
            if updated_thread is not None:
                thread = updated_thread
        effective_locale = explicit_locale or normalize_locale(thread.locale)

        turn_generation = thread.generation
        prior_history = self.store.list_hermes_messages(thread.thread_id)
        expected_before_user = prior_history[-1].seq if prior_history else 0
        user_msg = self.store.append_hermes_message(
            thread.thread_id,
            role="user",
            content=clean_message,
            expected_generation=turn_generation,
            expected_prev_seq=expected_before_user,
        )

        effective_ws_root = (
            Path(thread.workspace_root).resolve() if thread.workspace_root else None
        )
        orchestrator = self._resolve_worker_orchestrator(effective_ws_root)
        include_deprecated = (
            (orchestrator is None)
            if self.config.include_deprecated_workflows is None
            else self.config.include_deprecated_workflows
        )
        include_legacy = (
            (orchestrator is None or bool(self.config.include_deprecated_workflows))
            if self.config.include_legacy_workflows is None
            else self.config.include_legacy_workflows
        )
        catalog = load_workflow_catalog(self.config.custom_workflows)
        explicit_opt_in = detect_explicit_workflow_opt_in(clean_message, catalog.keys())
        route_hint = (
            classify_rail_to_fence_route(clean_message, available_workflows=catalog.keys())
            if orchestrator is not None
            else None
        )
        catalog_summary = summarize_workflow_catalog(
            catalog,
            include_deprecated=include_deprecated,
            include_legacy=include_legacy,
            explicit_opt_in=explicit_opt_in,
        )
        dispatcher = (
            run_dispatcher
            or self._run_dispatcher
            or self._default_dispatcher(thread)
        )
        def _check_turn_fresh() -> None:
            self.store.assert_hermes_turn_fresh(
                thread.thread_id,
                expected_generation=turn_generation,
                expected_prev_seq=user_msg.seq,
            )

        effective_delegation_id = (
            delegation_id if delegation_id is not None else _ACTIVE_HERMES_DELEGATION_ID.get()
        )
        turn_fence = (thread.thread_id, turn_generation, user_msg.seq)
        toolkit = HermesToolkit(
            store=self.store,
            catalog=catalog,
            run_dispatcher=dispatcher,
            workspace_root=effective_ws_root,
            workspace_id=thread.workspace_id,
            default_workspace_mode=self.config.default_workspace_mode,
            default_base_ref=self.config.default_base_ref,
            default_scope_paths=self.config.default_scope_paths,
            default_scope_enforcement=self.config.default_scope_enforcement,
            inherited_constraints=constraints,
            default_hillclimb_config=hillclimb_config,
            max_dispatches_per_turn=self.config.max_dispatches_per_turn,
            require_explicit_hillclimb_config=self.config.require_explicit_hillclimb_config,
            freshness_check=_check_turn_fresh,
            turn_fence=turn_fence,
            thread_id=thread.thread_id,
            delegation_id=effective_delegation_id,
            execution_tracker=self._execution_tracker,
            worker_orchestrator=orchestrator,
            include_deprecated_workflows=include_deprecated,
            include_legacy_workflows=include_legacy,
            explicit_opt_in_workflows=explicit_opt_in,
            locale=effective_locale,
        )
        preturn_result = self._run_hermes_preturn_recall(
            thread=thread,
            query=clean_message,
            orchestrator=orchestrator,
            toolkit=toolkit,
        )
        preturn_xml = preturn_result.rendered_xml if preturn_result is not None else ""
        initial_messages = self._build_turn_messages(
            thread=thread,
            history=prior_history,
            user_message=clean_message,
            catalog_summary=catalog_summary,
            constraints=constraints,
            orchestrator_active=orchestrator is not None,
            include_deprecated=include_deprecated,
            route_hint=route_hint,
            locale=explicit_locale,
            preturn_recall_xml=preturn_xml,
        )
        native_driver_info = self._resolve_native_driver()
        if native_driver_info is not None:
            native_driver, native_driver_opts = native_driver_info
            warm_user_prompt = (
                f"{preturn_xml}\n\n{clean_message}" if preturn_xml else clean_message
            )
            loop_result = self._run_hermes_driver_turn(
                driver=native_driver,
                driver_opts=native_driver_opts,
                toolkit=toolkit,
                orchestrator=orchestrator,
                thread=thread,
                effective_ws_root=effective_ws_root,
                initial_messages=initial_messages,
                incremental_user_prompt=warm_user_prompt,
                max_steps=self.config.max_steps,
                on_handle=on_handle,
                cancel_event=cancel_event,
            )
        else:
            loop_result = _run_hermes_router_turn(
                provider=self.provider,
                toolkit=toolkit,
                initial_messages=initial_messages,
                max_steps=self.config.max_steps,
                temperature=self.config.temperature,
            )
        reply_text = loop_result.final_content.strip()
        stop_reason = loop_result.stop_reason
        total_in = loop_result.total_input_tokens
        total_out = loop_result.total_output_tokens
        total_steps = loop_result.steps_taken

        unverified_claims = _detect_unverified_action_claims(
            reply_text,
            tool_trace=toolkit.tool_trace,
            dispatched_runs=toolkit.dispatched_runs,
        )
        if unverified_claims and not stop_reason.startswith("provider_error"):
            correction_prompt = (
                "[UNVERIFIED CLAIM BLOCKED] Your reply asserted side-effect completion "
                f"({', '.join(unverified_claims)}), but no execution tool "
                "(spawn_worker / dispatch_run / promote_worker_changes) succeeded in this "
                "turn. Either call the required tool now (use spawn_worker with "
                "worker_role='ops' and workspace_isolation='shared' for git commits, "
                "starting servers, or local diagnostics) or honestly state that the "
                "action has NOT been executed."
            )
            correction_messages = [
                *initial_messages,
                ChatMessage(role="assistant", content=reply_text),
                ChatMessage(role="user", content=correction_prompt),
            ]
            if native_driver_info is not None:
                native_driver, native_driver_opts = native_driver_info
                retry_result = self._run_hermes_driver_turn(
                    driver=native_driver,
                    driver_opts=native_driver_opts,
                    toolkit=toolkit,
                    orchestrator=orchestrator,
                    thread=thread,
                    effective_ws_root=effective_ws_root,
                    initial_messages=correction_messages,
                    incremental_user_prompt=correction_prompt,
                    max_steps=min(4, self.config.max_steps),
                    on_handle=on_handle,
                    cancel_event=cancel_event,
                )
            else:
                retry_result = _run_hermes_router_turn(
                    provider=self.provider,
                    toolkit=toolkit,
                    initial_messages=correction_messages,
                    max_steps=min(4, self.config.max_steps),
                    temperature=self.config.temperature,
                )
            total_in += retry_result.total_input_tokens
            total_out += retry_result.total_output_tokens
            total_steps += retry_result.steps_taken
            retry_text = retry_result.final_content.strip()
            still_unverified = _detect_unverified_action_claims(
                retry_text,
                tool_trace=toolkit.tool_trace,
                dispatched_runs=toolkit.dispatched_runs,
            )
            if still_unverified:
                stop_reason = "unverified_claim_blocked"
                reply_text = (
                    "[UNVERIFIED — NOT EXECUTED] Hermes attempted to report completed "
                    f"actions ({', '.join(still_unverified)}) without any verified execution "
                    "tool call in this turn. No commit, service launch, or workflow run was "
                    "performed."
                )
            else:
                reply_text = retry_text
                stop_reason = retry_result.stop_reason
        has_pending_escalation = False
        if orchestrator is not None:
            pending_escalation = orchestrator.pop_pending_escalation_draft(thread.thread_id)
            if pending_escalation is not None:
                has_pending_escalation = True
                # Deterministic escalations (2-round stop-loss, holdout mutation approval)
                # always supersede any LLM-authored [ESCALATION] block (Invariant #1).
                stripped = re.sub(
                    r"\[ESCALATION\].*?\[/ESCALATION\]",
                    "",
                    reply_text,
                    flags=re.DOTALL,
                ).strip()
                block = (
                    "[ESCALATION]\n"
                    + json.dumps(pending_escalation, ensure_ascii=False)
                    + "\n[/ESCALATION]"
                )
                reply_text = f"{stripped}\n\n{block}" if stripped else block
        if (
            orchestrator is not None
            and "[ESCALATION]" in reply_text
            and orchestrator.active_worker_ids(thread_id=thread.thread_id)
        ):
            orchestrator.cancel_all_active(
                thread_id=thread.thread_id,
                reason="Stopped active workers before escalating to Zeus/user",
            )
        if not reply_text:
            if stop_reason.startswith("provider_error"):
                if toolkit.dispatched_runs:
                    latest = toolkit.dispatched_runs[-1]
                    reply_text = (
                        f"Hermes stopped ({stop_reason}) after dispatching "
                        f"{latest.workflow_name} ({latest.run_id})."
                    )
                else:
                    reply_text = f"Hermes stopped ({stop_reason}) without a response."
            elif toolkit.dispatched_runs:
                latest = toolkit.dispatched_runs[-1]
                reply_text = (
                    f"Dispatched {latest.workflow_name} ({latest.run_id}): {latest.title}"
                )
            elif stop_reason.startswith("stalled:"):
                reply_text = (
                    f"Hermes paused due to progress stall ({stop_reason}) without a summary."
                )
            elif stop_reason == "safety_circuit_breaker":
                reply_text = "Hermes reached the safety circuit-breaker ceiling without a summary."
            else:
                reply_text = f"Hermes stopped ({stop_reason}) without a response."

        if orchestrator is not None and toolkit.dispatched_runs:
            active_worker_ids = set(
                orchestrator.active_worker_ids(thread_id=thread.thread_id)
            )
            if has_pending_escalation:
                orch_status = "awaiting_human"
            elif active_worker_ids:
                orch_status = "running"
            elif stop_reason.startswith("provider_error"):
                orch_status = "paused"
            else:
                orch_status = "completed"
            if orch_status == "paused":
                for card in toolkit.dispatched_runs:
                    if card.workflow_name == "hermes_orchestrator" and card.run_id:
                        self._mark_orchestrator_run_paused(
                            card.run_id,
                            reason=stop_reason,
                        )
            elif orch_status == "awaiting_human":
                for card in toolkit.dispatched_runs:
                    if card.workflow_name == "hermes_orchestrator" and card.run_id:
                        self._mark_orchestrator_run_status(
                            card.run_id,
                            RunStatus.AWAITING_HUMAN,
                            reason="awaiting_user_escalation",
                            allowed_from=(RunStatus.CREATED, RunStatus.RUNNING, RunStatus.PAUSED),
                        )
            elif orch_status == "completed":
                for card in toolkit.dispatched_runs:
                    if card.workflow_name == "hermes_orchestrator" and card.run_id:
                        self._mark_orchestrator_run_status(
                            card.run_id,
                            RunStatus.COMPLETED,
                            reason="hermes_turn_completed",
                            allowed_from=(
                                RunStatus.CREATED,
                                RunStatus.RUNNING,
                                RunStatus.PAUSED,
                                RunStatus.AWAITING_HUMAN,
                            ),
                        )
            toolkit.dispatched_runs = [
                (
                    card.model_copy(update={"status": orch_status})
                    if card.workflow_name == "hermes_orchestrator"
                    else card
                )
                for card in toolkit.dispatched_runs
            ]

        usage = {
            "input_tokens": total_in,
            "output_tokens": total_out,
        }
        assistant_msg = self.store.append_hermes_message(
            thread.thread_id,
            role="assistant",
            content=reply_text,
            dispatched_runs=toolkit.dispatched_runs,
            tool_trace=toolkit.tool_trace,
            token_usage=usage,
            expected_generation=turn_generation,
            expected_prev_seq=user_msg.seq,
        )
        updated_thread = self.store.get_hermes_thread(thread.thread_id) or thread
        turn_result = HermesTurnResult(
            thread=updated_thread,
            user_message=user_msg,
            assistant_message=assistant_msg,
            dispatched_runs=list(toolkit.dispatched_runs),
            steps_taken=total_steps,
            stop_reason=stop_reason,
            input_tokens=total_in,
            output_tokens=total_out,
        )
        return turn_result, list(toolkit.dispatch_requests)

    def apply_escalation_ruling(
        self,
        *,
        thread_id: str,
        expected_artifact_hash: str = "",
        ruling_message: str = "",
        approve_gate: bool | None = None,
        selected_option_id: str | None = None,
        is_bounce: bool = False,
        delegation_id: str | None = None,
        constraints: Sequence[str] = (),
        run_dispatcher: HermesRunDispatcher | None = None,
        grant_key: str | None = None,
        backing_run_id: str | None = None,
        locale: str | None = None,
    ) -> tuple[Literal["applied", "fenced"], HermesTurnResult | None]:
        """Resume a paused Hermes thread with a Zeus/User ruling after artifact-hash fencing."""
        import hashlib

        existing = self.store.get_hermes_thread(thread_id)
        if existing is None:
            return "fenced", None
        history = self.store.list_hermes_messages(thread_id)
        last_assistant = next((msg for msg in reversed(history) if msg.role == "assistant"), None)
        if last_assistant is None and expected_artifact_hash:
            return "fenced", None
        marker = (
            _parse_structured_escalation_marker(last_assistant.content)
            if last_assistant is not None
            else None
        )
        if expected_artifact_hash and last_assistant is not None:
            current_hash = hashlib.sha256(
                f"{thread_id}:{last_assistant.message_id}".encode()
            ).hexdigest()[:16]
            marker_hash = (
                str(marker.get("artifact_hash") or "").strip()
                if isinstance(marker, Mapping)
                else ""
            )
            if expected_artifact_hash not in {current_hash, marker_hash}:
                return "fenced", None
        parts: list[str] = []
        if selected_option_id:
            parts.append(f"Selected option: {selected_option_id}")
        if ruling_message.strip():
            parts.append(ruling_message.strip())
        if not parts and approve_gate is True:
            parts.append("Approved. Proceed with the proposed action.")
        clean_ruling = " | ".join(parts).strip()
        if not clean_ruling:
            return "fenced", None
        ws_root = Path(existing.workspace_root).resolve() if existing.workspace_root else None
        orchestrator = self._resolve_worker_orchestrator(ws_root)
        backing_run_ids: list[str] = []
        if last_assistant is not None:
            backing_run_ids = [
                card.run_id
                for card in last_assistant.dispatched_runs
                if card.workflow_name == "hermes_orchestrator" and card.run_id
            ]
        if not backing_run_ids and orchestrator is not None:
            persisted_rid = orchestrator._find_persisted_run_id(thread_id)
            if persisted_rid:
                backing_run_ids = [persisted_rid]
        if backing_run_id and backing_run_id not in backing_run_ids:
            backing_run_ids.append(backing_run_id)

        if not is_bounce and selected_option_id in {
            "takeover_or_pause",
            "human_takeover",
            "abort_delivery",
            "abort_and_rollback",
        }:
            is_abort = selected_option_id in {"abort_delivery", "abort_and_rollback"}
            if orchestrator is not None:
                orchestrator.pop_pending_escalation_draft(thread_id)
                if orchestrator.active_worker_ids(thread_id=thread_id):
                    orchestrator.cancel_all_active(
                        thread_id=thread_id,
                        reason=(
                            "User aborted delivery after verification stop-loss"
                            if is_abort
                            else "User paused for manual takeover after verification stop-loss"
                        ),
                    )
            target_run_status = RunStatus.CANCELLED if is_abort else RunStatus.PAUSED
            for rid in backing_run_ids:
                self._mark_orchestrator_run_status(
                    rid,
                    target_run_status,
                    reason=(
                        "user_selected_abort_delivery"
                        if is_abort
                        else "user_selected_takeover_or_pause"
                    ),
                )
            user_msg = self.store.append_hermes_message(
                thread_id,
                role="user",
                content=f"[Zeus Ruling] {clean_ruling}",
            )
            ack_text = (
                "Delivery aborted per user ruling. Active workers stopped and unverified "
                "changes were kept unpromoted."
                if is_abort
                else "Orchestration paused per user ruling. Worktree and verification evidence "
                "have been preserved for manual takeover."
            )
            assistant_msg = self.store.append_hermes_message(
                thread_id,
                role="assistant",
                content=ack_text,
            )
            updated_thread = self.store.get_hermes_thread(thread_id) or existing
            return (
                "applied",
                HermesTurnResult(
                    thread=updated_thread,
                    user_message=user_msg,
                    assistant_message=assistant_msg,
                    dispatched_runs=[],
                    steps_taken=0,
                    stop_reason="aborted_by_user" if is_abort else "paused_for_human_takeover",
                    input_tokens=0,
                    output_tokens=0,
                ),
            )

        if (
            orchestrator is not None
            and not is_bounce
            and selected_option_id in {"unlock_extra_round", "grant_extra_round"}
        ):
            orchestrator.unlock_extra_verification_round(
                thread_id,
                extra_rounds=1,
                grant_key=grant_key or expected_artifact_hash or None,
            )
        if not is_bounce:
            for rid in backing_run_ids:
                self._mark_orchestrator_run_status(
                    rid,
                    RunStatus.RUNNING,
                    reason="resumed_by_escalation_ruling",
                    allowed_from=(RunStatus.AWAITING_HUMAN, RunStatus.PAUSED),
                )
        if is_bounce:
            ruling_prompt = (
                f"[Zeus Repo Check Request] {clean_ruling}\n"
                "Inspect the repository read-only and report the concrete file evidence "
                "concisely without asking unnecessary follow-up questions."
            )
        else:
            ruling_prompt = (
                f"[Zeus Ruling] {clean_ruling}\n"
                "Accept and apply this ruling directly. Report concisely without asking "
                "confirmation or follow-up questions unless genuinely blocked by a new "
                "unresolved decision."
            )
        effective_delegation_id = (
            delegation_id if delegation_id is not None else _ACTIVE_HERMES_DELEGATION_ID.get()
        )
        with active_delegation_scope(effective_delegation_id):
            ruling_send_kwargs: dict[str, Any] = {
                "thread_id": thread_id,
                "constraints": constraints,
                "run_dispatcher": run_dispatcher,
            }
            if locale is not None:
                ruling_send_kwargs["locale"] = locale
            turn, _ = self.send_message(ruling_prompt, **ruling_send_kwargs)
        return "applied", turn

"""Synchronous headless session driver over the existing workflow graph runtime.

The runner owns no harness-specific concepts: it composes ``RunStore``,
``RunControl``, declarative workflows, the wave graph, and stage handlers exactly
as the Web supervisor does, but exposes one blocking call per CLI invocation.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from olympus.core.contracts import (
    ApprovalTarget,
    BudgetLedger,
    DeliberationSummary,
    DesignSpec,
    GoalSpec,
    HermesDispatchedRun,
    RunEvent,
    RunMode,
    RunStatus,
    SpecBlockersUnresolvedError,
    TaskNode,
    TaskPlan,
    TaskStatus,
)
from olympus.core.control import (
    RunControl,
    is_design_bound_to_spec,
    is_plan_bound_to_upstream,
)
from olympus.core.four_agent_bridge import (
    build_four_agent_spec_preview,
    project_four_agent_progress,
)
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    PostApproveAction,
    SymmetricOption,
    build_deterministic_escalation_fallback,
    classify_escalation_risk_and_category,
)
from olympus.core.global_store import GlobalStore, open_sqlite_readonly, resolve_olympus_home
from olympus.core.locale import extract_locale_from_events, normalize_locale
from olympus.core.store import ConcurrencyConflictError, NotFoundError, RunStore
from olympus.graph.engine import END, run_graph
from olympus.graph.loader import (
    WorkflowDefinition,
    WorkflowRuntime,
    build_graph,
    load_workflow,
    scope_entry_within_bounds,
)
from olympus.graph.progress import GATE_SPECS, resolve_resume_node
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverRegistry,
    ExecutionDriversConfig,
    default_driver_factories,
)
from olympus.providers.base import LLMProvider, MockLLMProvider
from olympus.providers.factory import build_provider
from olympus.session.contracts import (
    ActorTokenUsage,
    GatePolicyName,
    PauseKind,
    SessionEnvelope,
    SessionStatus,
    StepMode,
    TokenUsageSummary,
)
from olympus.session.policy import InteractiveMinimalPolicy
from olympus.session.router import ReplyIntent, parse_reply
from olympus.stages.align import (
    AlignStage,
    _normalize_clarification_text,
    has_pending_resynthesis,
    unconsumed_clarification_notes,
)

ProviderBuilder = Callable[..., LLMProvider]

_ENGINE_EVENT_TO_STORE: dict[str, str] = {
    "graph_started": "graph.started",
    "node_started": "graph.node_started",
    "node_finished": "graph.node_finished",
    "node_error": "graph.node_error",
    "node_paused": "graph.node_paused",
    "routed": "graph.routed",
    "graph_paused": "graph.paused",
    "graph_finished": "graph.finished",
}

_GATE_BY_NODE: dict[str, str] = {spec["node"]: gate for gate, spec in GATE_SPECS.items()}
_EXECUTE_TYPES = frozenset(
    {
        "execute_task_dag",
        "build_direct",
        "hygiene_pass",
        "interrogate_review",
        "verify_surface",
        "hillclimb_loop",
    }
)
_PLAN_ONLY_STOP = "plan"
_MAX_IN_PLACE_RECOVERIES = 2
_MAX_PLAN_RECOVERIES = 3
_EXPLICIT_REVISION_RE = re.compile(
    r"^\s*(?:revise|reopen)\s*[:：]\s*(.+)$", re.IGNORECASE | re.DOTALL
)


def _parse_explicit_revision_directive(text: str) -> str | None:
    """Return the revision body when the human explicitly issued ``revise:`` or ``reopen:``."""
    match = _EXPLICIT_REVISION_RE.match(text)
    if match is None:
        return None
    body = match.group(1).strip()
    return body or None


_PURE_RETRY_TOKENS = frozenset(
    {
        "retry",
        "try again",
        "continue",
        "proceed",
        "resume",
        "go ahead",
        "重试",
        "继续",
        "恢复",
        "再试一次",
    }
)


def _is_pure_retry_message(text: str) -> bool:
    normalized = _normalize_clarification_text(text).strip(".!。！？")
    return normalized in _PURE_RETRY_TOKENS


def _workflow_strict_canonical(definition: WorkflowDefinition) -> bool:
    return definition.align_strict_canonical()


@dataclass(frozen=True)
class SessionConfig:
    """Everything one session invocation needs; providers stay injectable."""

    workspace_root: Path
    state_dir: Path | None = None
    workflow: str = "full_sdlc_tdd"
    workflow_explicit: bool = True
    gate_policy: GatePolicyName | None = None
    step_mode: StepMode = StepMode.EXECUTE
    step_mode_explicit: bool = True
    provider: str = "auto"
    model: str | None = None
    base_url: str | None = None
    stage_driver: str | None = None
    worker_driver: str | None = None
    reviewer_driver: str | None = None
    role_drivers: dict[str, str] = field(default_factory=dict)
    monitor_model: str | None = None
    pi_provider: str | None = None
    thinking_level: str | None = None
    context_window: int | None = None
    execution_drivers: ExecutionDriversConfig | None = None
    worker_max_steps: int | None = 40
    workspace_id: str | None = None
    workspace_mode: str = "brownfield"
    task_type: str = "feature"
    base_ref: str | None = None
    workspace_isolation: Literal["worktree", "shared"] | None = None
    scope_paths: list[str] = field(default_factory=list)
    scope_enforcement: Literal["advisory", "strict"] = "advisory"
    on_driver_handle: Callable[[ActiveTurnHandle], None] | None = None
    provider_builder: ProviderBuilder | None = None
    extra_provider_kwargs: dict[str, Any] = field(default_factory=dict)
    hillclimb_config: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    locale: str | None = None


def _assert_state_outside_workspace(
    workspace: Path | str, state_dir: Path | str
) -> Path:
    root = Path(workspace).expanduser().resolve()
    candidate = Path(state_dir).expanduser().resolve()
    toplevel = _git_toplevel(root)
    targets = (
        ("--state-dir", candidate),
        ("--state-dir/sandboxes", (candidate / "sandboxes").resolve()),
        ("--state-dir/runs", (candidate / "runs").resolve()),
        ("--state-dir/olympus.db", (candidate / "olympus.db").resolve()),
    )
    for boundary in (root, toplevel):
        if boundary is None:
            continue
        scope = (
            "the target workspace"
            if boundary == root
            else f"the enclosing git repository {boundary} of the target workspace"
        )
        for label, resolved in targets:
            if resolved == boundary or resolved.is_relative_to(boundary):
                raise ValueError(
                    f"{label} {resolved} is inside {scope}; "
                    "headless session state must live outside the repository"
                )
    return candidate


def _lookup_registered_project_state_dir(workspace_root: Path) -> Path | None:
    """Resolve an active project's persistent state_dir without auto-creating global.db."""
    global_db = resolve_olympus_home() / "global.db"
    if not global_db.is_file():
        return None
    return GlobalStore.find_active_project_state_dir_readonly(global_db, workspace_root)


def resolve_state_dir(workspace: Path | str, state_dir: Path | str | None) -> Path:
    """Return an external state directory, never nested inside the target repo."""
    root = Path(workspace).resolve()
    if state_dir is None:
        candidate = _lookup_registered_project_state_dir(root)
        if candidate is None:
            digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
            candidate = Path(tempfile.gettempdir()) / "olympus-session" / digest
    else:
        candidate = Path(state_dir).expanduser().resolve()
    candidate = _assert_state_outside_workspace(root, candidate)
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def _git_toplevel(path: Path | str) -> Path | None:
    """Return the enclosing git work tree root for ``path``, when there is one."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=path,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    if not raw:
        return None
    return Path(raw).resolve()


def _yaml_workflow_path(value: str | Path) -> Path | None:
    """Return the absolute path of a custom ``.yaml``/``.yml`` workflow argument."""
    candidate = Path(value).expanduser()
    if candidate.suffix.lower() in (".yaml", ".yml"):
        return candidate.resolve()
    return None


_ACTIONABLE_CHARS = re.compile(r"[0-9A-Za-z\u3400-\u9fff]")


def _looks_actionable(text: str) -> bool:
    """True when a completed-run reply carries a concrete follow-up request."""
    return len(_ACTIONABLE_CHARS.findall(text)) >= 3


def resolve_workspace_binding(
    *,
    requested: Path | str | None,
    state_dir: Path | str | None,
    run_id: str | None,
) -> Path | None:
    """Bind one CLI invocation to the repository that owns the run.

    ``start`` has no recorded run yet and just resolves ``--workspace``. A ``reply``
    must never resume inside a different repository: when ``--workspace`` is omitted
    the recorded root wins, and an explicit mismatch raises ``ValueError`` before any
    runner, database, or trace file is created.
    """
    requested_path = (
        Path(requested).expanduser().resolve() if requested is not None else None
    )
    if requested_path is not None and state_dir is not None:
        _assert_state_outside_workspace(requested_path, state_dir)
    if run_id is None:
        return requested_path
    recorded = _recorded_workspace(state_dir, run_id)
    if recorded is None:
        return requested_path
    if state_dir is not None:
        _assert_state_outside_workspace(recorded, state_dir)
    if requested_path is None:
        return recorded
    if requested_path != recorded:
        raise ValueError(
            f"--workspace {requested_path} does not match the run's recorded workspace "
            f"{recorded}; a reply must resume in the repository that started the run"
        )
    return recorded


def _recorded_workspace(state_dir: Path | str | None, run_id: str) -> Path | None:
    if state_dir is None:
        return None
    db_path = Path(state_dir).expanduser().resolve() / "olympus.db"
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return None
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute(
            "SELECT workspace_root FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            with suppress(sqlite3.Error):
                row = conn.execute(
                    "SELECT workspace_root FROM hermes_threads WHERE thread_id = ?",
                    (run_id,),
                ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            conn.close()
    if row is None or not row[0]:
        return None
    return Path(str(row[0])).resolve()


def plan_only_definition(definition: WorkflowDefinition) -> WorkflowDefinition:
    """Drop execution nodes/edges so a plan-only run can never mutate the repo."""
    execute_nodes = {node.name for node in definition.nodes if node.type in _EXECUTE_TYPES}
    nodes = [node for node in definition.nodes if node.name not in execute_nodes]
    edges = []
    for edge in definition.edges:
        if edge.source in execute_nodes:
            continue
        target = END if edge.target in execute_nodes else edge.target
        edges.append(edge.model_copy(update={"target": target}))
    routers = []
    for router in definition.routers:
        if router.at in execute_nodes:
            continue
        rules = {
            key: (END if target in execute_nodes else target)
            for key, target in router.rules.items()
        }
        default = END if router.default in execute_nodes else router.default
        routers.append(router.model_copy(update={"rules": rules, "default": default}))
    return definition.model_copy(
        update={"nodes": nodes, "edges": edges, "routers": routers, "stop_after": _PLAN_ONLY_STOP}
    )


class SessionRunner:
    """Drive one ``olympus session start`` / ``reply`` invocation to an envelope."""

    def __init__(self, config: SessionConfig) -> None:
        self.config = config
        self.workspace_root = Path(config.workspace_root).resolve()
        self.state_dir = resolve_state_dir(self.workspace_root, config.state_dir)
        self.artifacts_root = self.state_dir / "runs"
        self.sandbox_root = self.state_dir / "sandboxes"
        self.store = RunStore(self.state_dir / "olympus.db")
        self.control = RunControl(self.store)

    # ------------------------------------------------------------------ public API

    def start(
        self,
        *,
        goal: str,
        title: str | None = None,
        constraints: list[str] | None = None,
        hillclimb_config: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        hermes_turn_fence: tuple[str, int, int] | None = None,
    ) -> SessionEnvelope:
        """Create a run and drive it until a pause or completion."""
        clean_goal = goal.strip()
        if not clean_goal:
            return SessionEnvelope.failure(
                error="session start requires a non-empty goal",
                step_mode=self.config.step_mode,
            )
        if self.config.workflow.strip().lower() == "auto":
            return self._start_via_hermes(
                goal=clean_goal,
                title=title,
                constraints=constraints,
                hillclimb_config=hillclimb_config,
                metadata=metadata,
            )
        return self._start_with_workflow(
            workflow=self.config.workflow,
            goal=clean_goal,
            title=title,
            constraints=constraints,
            hillclimb_config=hillclimb_config,
            metadata=metadata,
            hermes_turn_fence=hermes_turn_fence,
        )

    def _start_via_hermes(
        self,
        *,
        goal: str,
        title: str | None = None,
        constraints: list[str] | None = None,
        hillclimb_config: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        thread_id: str | None = None,
    ) -> SessionEnvelope:
        from dataclasses import replace

        from olympus.session.hermes import (
            HermesConfig,
            HermesDispatchRequest,
            HermesService,
            WorkspaceModeName,
        )

        provider = self._provider()
        effective_caller_hc = (
            dict(hillclimb_config)
            if hillclimb_config is not None
            else (
                dict(self.config.hillclimb_config)
                if self.config.hillclimb_config is not None
                else None
            )
        )
        ws_mode: WorkspaceModeName = (
            "greenfield"
            if self.config.workspace_mode == "greenfield"
            else "spec_only"
            if self.config.workspace_mode == "spec_only"
            else "brownfield"
        )
        created_runs: list[tuple[str, WorkflowDefinition, str]] = []

        if thread_id is not None:
            resolved_thread = self.store.get_hermes_thread(thread_id)
            if resolved_thread is None:
                return SessionEnvelope.failure(
                    error=f"Hermes thread '{thread_id}' not found",
                    run_id=thread_id,
                    step_mode=self.config.step_mode,
                    workflow="auto",
                )
        else:
            resolved_thread = self.store.get_or_create_hermes_thread(
                workspace_id=self.config.workspace_id,
                workspace_root=self.workspace_root,
            )

        def _dispatch_and_create(req: HermesDispatchRequest) -> HermesDispatchedRun:
            merged_constraints = list(dict.fromkeys([*(constraints or []), *req.constraints]))
            effective_enforcement: Literal["advisory", "strict"] = (
                "strict"
                if self.config.scope_enforcement == "strict" or req.scope_enforcement == "strict"
                else "advisory"
            )
            caller_strict_scope = (
                list(self.config.scope_paths)
                if self.config.scope_enforcement == "strict" and self.config.scope_paths
                else []
            )
            if caller_strict_scope:
                if req.scope_paths:
                    escaped = [
                        p
                        for p in req.scope_paths
                        if not scope_entry_within_bounds(p, caller_strict_scope)
                    ]
                    if escaped:
                        raise ValueError(
                            f"Dispatched scope_paths {escaped} escapes caller-locked strict "
                            f"scope_paths {caller_strict_scope}"
                        )
                    merged_scope = list(dict.fromkeys(req.scope_paths))
                else:
                    merged_scope = list(caller_strict_scope)
            else:
                merged_scope = list(dict.fromkeys([*self.config.scope_paths, *req.scope_paths]))
            effective_hc = (
                effective_caller_hc
                if effective_caller_hc is not None
                else req.hillclimb_config
            )
            if (
                caller_strict_scope
                and isinstance(effective_hc, dict)
                and isinstance(effective_hc.get("write_scope"), list)
            ):
                escaped_hc = [
                    str(p)
                    for p in effective_hc["write_scope"]
                    if not scope_entry_within_bounds(str(p), caller_strict_scope)
                ]
                if escaped_hc:
                    raise ValueError(
                        f"Hillclimb write_scope {escaped_hc} escapes caller-locked strict "
                        f"scope_paths {caller_strict_scope}"
                    )
            merged_meta: dict[str, Any] = {
                **dict(metadata or {}),
                "dispatched_by": "hermes",
                "hermes_thread_id": resolved_thread.thread_id,
                "hermes_rationale": req.rationale,
                "scope_enforcement": effective_enforcement,
            }
            effective_hermes_locale = normalize_locale(
                merged_meta.get("locale")
            ) or normalize_locale(self.config.locale)
            if effective_hermes_locale is not None:
                merged_meta["locale"] = effective_hermes_locale
            run_id, definition, clean_goal = self._create_run_record(
                workflow=req.workflow_name,
                goal=req.raw_input,
                title=title or req.title,
                constraints=merged_constraints,
                hillclimb_config=effective_hc,
                metadata=merged_meta,
                workspace_mode_override=req.workspace_mode,
                task_type_override=req.task_type,
                base_ref_override=req.base_ref,
                scope_paths_override=merged_scope,
                hermes_turn_fence=req.turn_fence,
            )
            created_runs.append((run_id, definition, clean_goal))
            return HermesDispatchedRun(
                run_id=run_id,
                title=title or req.title,
                workflow_name=definition.name,
                workflow_family=req.workflow_family,
                dispatch_mode=req.dispatch_mode,
                status="created",
                scope_paths=merged_scope,
                rationale=req.rationale,
            )

        hermes = HermesService(
            store=self.store,
            provider=provider,
            config=HermesConfig(
                workspace_root=self.workspace_root,
                workspace_id=self.config.workspace_id,
                default_workspace_mode=ws_mode,
                default_base_ref=self.config.base_ref,
                default_scope_paths=tuple(self.config.scope_paths),
                default_scope_enforcement=(
                    "strict" if self.config.scope_enforcement == "strict" else None
                ),
                stage_driver=self.config.stage_driver,
                worker_driver=self.config.worker_driver,
                reviewer_driver=self.config.reviewer_driver,
                pi_provider=self.config.pi_provider,
                thinking_level=self.config.thinking_level,
                execution_drivers=self.config.execution_drivers,
                max_dispatches_per_turn=1,
            ),
            run_dispatcher=_dispatch_and_create,
        )
        hermes_locale = normalize_locale(
            (metadata or {}).get("locale")
        ) or normalize_locale(self.config.locale)
        hermes_send_kwargs: dict[str, Any] = {
            "thread_id": resolved_thread.thread_id,
            "constraints": list(constraints or []),
            "hillclimb_config": effective_caller_hc,
        }
        if hermes_locale is not None:
            hermes_send_kwargs["locale"] = hermes_locale
        turn, _ = hermes.send_message(goal, **hermes_send_kwargs)
        hermes_usage = TokenUsageSummary(
            llm_calls=turn.steps_taken,
            input_tokens=turn.input_tokens,
            output_tokens=turn.output_tokens,
            total_tokens=turn.input_tokens + turn.output_tokens,
            by_actor={
                "hermes": ActorTokenUsage(
                    llm_calls=turn.steps_taken,
                    input_tokens=turn.input_tokens,
                    output_tokens=turn.output_tokens,
                    total_tokens=turn.input_tokens + turn.output_tokens,
                )
            },
        )
        if not created_runs:
            pending_ctx: dict[str, Any] = {
                "title": title,
                "constraints": list(constraints or []),
                "step_mode": self.config.step_mode.value,
                "gate_policy": (
                    self.config.gate_policy.value
                    if self.config.gate_policy is not None
                    else None
                ),
                "hillclimb_config": effective_caller_hc,
                "workspace_mode": ws_mode,
                "task_type": self.config.task_type,
                "base_ref": self.config.base_ref,
                "scope_paths": list(self.config.scope_paths),
                "metadata": {**dict(self.config.metadata), **dict(metadata or {})},
            }
            self.store.set_hermes_pending_session_context(turn.thread.thread_id, pending_ctx)
            return SessionEnvelope(
                run_id=turn.thread.thread_id,
                status=SessionStatus.NEEDS_INPUT,
                pause_kind=PauseKind.CLARIFY,
                step_mode=self.config.step_mode,
                workflow="auto",
                message=turn.assistant_message.content,
                token_usage=hermes_usage,
            )

        self.store.set_hermes_pending_session_context(turn.thread.thread_id, None)
        run_id, definition, clean_goal = created_runs[0]
        del replace
        return self._drive(
            run_id=run_id,
            raw_input=clean_goal,
            start_from=None,
            definition=definition,
        )

    def _create_run_record(
        self,
        *,
        workflow: str,
        goal: str,
        title: str | None = None,
        constraints: list[str] | None = None,
        hillclimb_config: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        workspace_mode_override: str | None = None,
        task_type_override: str | None = None,
        base_ref_override: str | None = None,
        scope_paths_override: list[str] | None = None,
        hermes_turn_fence: tuple[str, int, int] | None = None,
    ) -> tuple[str, WorkflowDefinition, str]:
        clean_goal = goal.strip()
        definition = load_workflow(workflow)
        workflow_path = _yaml_workflow_path(workflow)
        clean_constraints = [str(item).strip() for item in (constraints or []) if str(item).strip()]
        explicit_meta = dict(metadata or {})
        merged_metadata: dict[str, Any] = {
            **dict(self.config.metadata),
            **explicit_meta,
        }
        effective_locale = normalize_locale(
            merged_metadata.get("locale")
        ) or normalize_locale(self.config.locale)
        if effective_locale is not None:
            merged_metadata["locale"] = effective_locale
        effective_hillclimb_cfg = (
            dict(hillclimb_config)
            if hillclimb_config is not None
            else (
                dict(explicit_meta["hillclimb_config"])
                if isinstance(explicit_meta.get("hillclimb_config"), dict)
                else (
                    dict(self.config.hillclimb_config)
                    if self.config.hillclimb_config is not None
                    else (
                        dict(self.config.metadata["hillclimb_config"])
                        if isinstance(self.config.metadata.get("hillclimb_config"), dict)
                        else None
                    )
                )
            )
        )
        if effective_hillclimb_cfg is not None:
            merged_metadata["hillclimb_config"] = effective_hillclimb_cfg
        if "scope_enforcement" not in merged_metadata:
            merged_metadata["scope_enforcement"] = self.config.scope_enforcement
        if "workspace_isolation" not in merged_metadata:
            if self.config.workspace_isolation in ("worktree", "shared"):
                merged_metadata["workspace_isolation"] = self.config.workspace_isolation
            else:
                wf_ws_iso = next(
                    (
                        str(node.params.get("workspace_isolation"))
                        for node in definition.nodes
                        if node.params.get("workspace_isolation") in ("worktree", "shared")
                    ),
                    None,
                )
                if wf_ws_iso is not None:
                    merged_metadata["workspace_isolation"] = wf_ws_iso
        drivers = self._drivers_config()
        provider_config = self._provider_config()
        effective_scope = (
            list(scope_paths_override)
            if scope_paths_override is not None
            else list(self.config.scope_paths)
        )
        run_id = self.store.create_run(
            title=title or clean_goal[:60],
            mode=RunMode.EXECUTION,
            workflow_name=definition.name,
            provider_config=provider_config,
            execution_drivers=drivers.model_dump(mode="json"),
            workspace_root=self.workspace_root,
            workspace_id=self.config.workspace_id,
            workspace_mode=workspace_mode_override or self.config.workspace_mode,
            task_type=task_type_override or self.config.task_type,
            base_ref=base_ref_override if base_ref_override is not None else self.config.base_ref,
            scope_paths=effective_scope,
            actor="session",
            hermes_turn_fence=hermes_turn_fence,
        )
        toplevel = _git_toplevel(self.workspace_root)
        started_payload: dict[str, Any] = {
            "raw_input": clean_goal,
            "constraints": clean_constraints,
            "workflow": definition.name,
            "workflow_path": str(workflow_path) if workflow_path is not None else None,
            "workflow_hash": definition.execution_hash(),
            "workspace_root": str(self.workspace_root),
            "git_toplevel": str(toplevel) if toplevel is not None else None,
            "step_mode": self.config.step_mode.value,
            "gate_policy": self._resolved_gate_policy(run_id).value,
        }
        if effective_hillclimb_cfg is not None:
            started_payload["hillclimb_config"] = effective_hillclimb_cfg
        if effective_locale is not None:
            started_payload["locale"] = effective_locale
        if merged_metadata:
            started_payload["metadata"] = merged_metadata
        self.store.append_event(
            run_id=run_id,
            stage="session",
            event_type="session.started",
            actor="session",
            payload=started_payload,
        )
        return run_id, definition, clean_goal

    def create_run(
        self,
        *,
        workflow: str | None = None,
        goal: str,
        title: str | None = None,
        constraints: list[str] | None = None,
        hillclimb_config: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        workspace_mode_override: str | None = None,
        task_type_override: str | None = None,
        base_ref_override: str | None = None,
        scope_paths_override: list[str] | None = None,
        hermes_turn_fence: tuple[str, int, int] | None = None,
    ) -> tuple[str, WorkflowDefinition, str]:
        """Persist a new run record and ``session.started`` event without blocking on execution."""
        return self._create_run_record(
            workflow=workflow or self.config.workflow,
            goal=goal,
            title=title,
            constraints=constraints,
            hillclimb_config=hillclimb_config,
            metadata=metadata,
            workspace_mode_override=workspace_mode_override,
            task_type_override=task_type_override,
            base_ref_override=base_ref_override,
            scope_paths_override=scope_paths_override,
            hermes_turn_fence=hermes_turn_fence,
        )

    def execute_created_run(
        self,
        run_id: str,
        *,
        definition: WorkflowDefinition | None = None,
        raw_input: str | None = None,
    ) -> SessionEnvelope:
        """Drive a previously created run record from its persisted ``session.started`` payload."""
        snap = self.store.get_run(run_id)
        started_payload: dict[str, Any] = {}
        for event in self.store.list_events(run_id):
            if event.event_type == "session.started" and isinstance(event.payload, dict):
                started_payload.update(event.payload)
        resolved_input = (
            raw_input
            if raw_input is not None
            else str(started_payload.get("raw_input") or "")
        )
        if definition is None:
            workflow_ref = (
                started_payload.get("workflow_path")
                or started_payload.get("workflow")
                or snap.get("workflow_name")
                or self.config.workflow
            )
            definition = load_workflow(str(workflow_ref))
        return self._drive(
            run_id=run_id,
            raw_input=resolved_input,
            start_from=None,
            definition=definition,
        )

    def _start_with_workflow(
        self,
        *,
        workflow: str,
        goal: str,
        title: str | None = None,
        constraints: list[str] | None = None,
        hillclimb_config: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        workspace_mode_override: str | None = None,
        task_type_override: str | None = None,
        base_ref_override: str | None = None,
        scope_paths_override: list[str] | None = None,
        hermes_turn_fence: tuple[str, int, int] | None = None,
    ) -> SessionEnvelope:
        try:
            run_id, definition, clean_goal = self._create_run_record(
                workflow=workflow,
                goal=goal,
                title=title,
                constraints=constraints,
                hillclimb_config=hillclimb_config,
                metadata=metadata,
                workspace_mode_override=workspace_mode_override,
                task_type_override=task_type_override,
                base_ref_override=base_ref_override,
                scope_paths_override=scope_paths_override,
                hermes_turn_fence=hermes_turn_fence,
            )
        except ConcurrencyConflictError:
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced as a stable failed envelope
            return SessionEnvelope.failure(
                error=str(exc), step_mode=self.config.step_mode, workflow=workflow
            )
        return self._drive(
            run_id=run_id,
            raw_input=clean_goal,
            start_from=None,
            definition=definition,
        )

    def reply(
        self,
        *,
        run_id: str,
        message: str,
        accept_risk: bool = False,
        risk_reason: str = "",
    ) -> SessionEnvelope:
        """Route one free-form reply and continue the same workflow."""
        text = message.strip()
        hermes_thread = self.store.get_hermes_thread(run_id)
        if hermes_thread is not None:
            if hermes_thread.workspace_root:
                recorded_root = Path(hermes_thread.workspace_root).resolve()
                if recorded_root != self.workspace_root:
                    return SessionEnvelope.failure(
                        error=(
                            f"--workspace {self.workspace_root} does not match the Hermes thread's "
                            f"recorded workspace {recorded_root}; refusing to continue in a "
                            "different repository"
                        ),
                        run_id=run_id,
                        step_mode=self.config.step_mode,
                        workflow="auto",
                    )
            pending_ctx = (
                self.store.get_hermes_pending_session_context(hermes_thread.thread_id) or {}
            )
            restored_step_mode = self.config.step_mode
            if not self.config.step_mode_explicit and isinstance(
                pending_ctx.get("step_mode"), str
            ):
                with suppress(ValueError):
                    restored_step_mode = StepMode(pending_ctx["step_mode"])
            restored_gate_policy = self.config.gate_policy
            if restored_gate_policy is None and isinstance(pending_ctx.get("gate_policy"), str):
                with suppress(ValueError):
                    restored_gate_policy = GatePolicyName(pending_ctx["gate_policy"])
            if not text:
                return SessionEnvelope(
                    run_id=run_id,
                    status=SessionStatus.NEEDS_INPUT,
                    pause_kind=PauseKind.CLARIFY,
                    step_mode=restored_step_mode,
                    workflow="auto",
                    message="Reply was empty; please answer Hermes's clarifying question.",
                )
            from dataclasses import replace

            restored_cfg = replace(
                self.config,
                step_mode=restored_step_mode,
                gate_policy=restored_gate_policy,
                workspace_mode=str(
                    pending_ctx.get("workspace_mode") or self.config.workspace_mode
                ),
                task_type=str(pending_ctx.get("task_type") or self.config.task_type),
                base_ref=(
                    self.config.base_ref
                    if self.config.base_ref is not None
                    else pending_ctx.get("base_ref")
                ),
                scope_paths=list(
                    self.config.scope_paths or pending_ctx.get("scope_paths") or []
                ),
                hillclimb_config=(
                    self.config.hillclimb_config
                    if self.config.hillclimb_config is not None
                    else (
                        dict(pending_ctx["hillclimb_config"])
                        if isinstance(pending_ctx.get("hillclimb_config"), dict)
                        else None
                    )
                ),
                metadata={
                    **(
                        dict(pending_ctx["metadata"])
                        if isinstance(pending_ctx.get("metadata"), dict)
                        else {}
                    ),
                    **dict(self.config.metadata),
                },
            )
            restored_runner = SessionRunner(restored_cfg)
            restored_constraints = (
                [str(c) for c in pending_ctx["constraints"]]
                if isinstance(pending_ctx.get("constraints"), list)
                else None
            )
            restored_title = (
                str(pending_ctx["title"])
                if isinstance(pending_ctx.get("title"), str) and pending_ctx["title"].strip()
                else None
            )
            return restored_runner._start_via_hermes(
                goal=text,
                title=restored_title,
                constraints=restored_constraints,
                hillclimb_config=restored_cfg.hillclimb_config,
                metadata=restored_cfg.metadata,
                thread_id=hermes_thread.thread_id,
            )
        try:
            snap = self.store.get_run(run_id)
        except NotFoundError as exc:
            return SessionEnvelope.failure(
                error=str(exc), run_id=run_id, step_mode=self.config.step_mode
            )
        recorded = snap.get("workspace_root")
        if recorded:
            recorded_root = Path(str(recorded)).resolve()
            if recorded_root != self.workspace_root:
                return SessionEnvelope.failure(
                    error=(
                        f"--workspace {self.workspace_root} does not match the run's recorded "
                        f"workspace {recorded_root}; refusing to continue in a different "
                        "repository"
                    ),
                    run_id=run_id,
                    step_mode=self.config.step_mode,
                    workflow=snap["workflow_name"],
                    token_usage=self._token_usage(run_id),
                )
        try:
            definition = self._workflow_for_run(run_id, snap)
        except Exception as exc:  # noqa: BLE001 -- surface workflow load failure as SessionEnvelope
            return SessionEnvelope.failure(
                error=str(exc),
                run_id=run_id,
                step_mode=self.config.step_mode,
                workflow=snap["workflow_name"],
                token_usage=self._token_usage(run_id),
            )
        if snap["status"] == RunStatus.COMPLETED:
            return self._incremental_reopen(run_id, definition, snap, text)
        if not text:
            return self._current_pause_envelope(
                snap, message="Reply was empty; please answer the pending question."
            )

        pause_kind, gate, node = self._pause_state(run_id)
        explicit_revision = _parse_explicit_revision_directive(text)
        if explicit_revision is not None:
            return self._revise(run_id, definition, snap, explicit_revision)
        resolved_gate = gate or self._gate_from_node(node, definition=definition)
        if (
            accept_risk
            or (text.casefold() == "approve" and pause_kind != PauseKind.CLARIFY)
        ) and (resolved_gate is not None or pause_kind == PauseKind.PLAN_HANDOFF):
            intent = ReplyIntent(
                action="approve", message="Deterministic explicit gate approval"
            )
        else:
            intent = parse_reply(
                provider=self._provider(run_id),
                message=text,
                snapshot=snap,
                pause_kind=pause_kind,
                gate=gate,
                completed=False,
            )
        if intent.action == "clarify":
            if snap.get("spec") is None:
                clarify_text = intent.feedback.strip() or text
                self.store.append_event(
                    run_id=run_id,
                    stage="craft",
                    event_type="craft.clarification_recorded",
                    actor="human",
                    payload={"note": clarify_text, "answers": dict(intent.answers)},
                )
                return self._continue(run_id, definition)
            try:
                self.control.clarify_spec(
                    run_id=run_id,
                    answers=intent.answers,
                    resolutions=intent.resolutions,
                    clarification_note=intent.feedback.strip(),
                    actor="human",
                )
            except (ValueError, ConcurrencyConflictError) as exc:
                return self._emit_pause(
                    run_id,
                    pause_kind or PauseKind.CLARIFY,
                    node=node,
                    gate=gate,
                    reason=str(exc),
                    message=str(exc),
                )
            return self._continue(run_id, definition)

        if intent.action == "approve":
            if pause_kind == PauseKind.PLAN_HANDOFF:
                if self.config.step_mode == StepMode.EXECUTE:
                    return self._continue(run_id, definition)
                return self._emit_pause(
                    run_id,
                    PauseKind.PLAN_HANDOFF,
                    node=node,
                    gate=gate,
                    reason="Plan already approved; re-run with --step-mode execute to implement.",
                )
            pending_gate = gate or self._gate_from_node(node, definition=definition)
            if pending_gate is None:
                if pause_kind == PauseKind.BLOCKED:
                    return self._recover_blocked(run_id, definition, snap, text)
                return self._emit_pause(
                    run_id,
                    PauseKind.APPROVAL,
                    node=node,
                    reason="No pending approval gate to confirm.",
                    message=(
                        "No pending approval gate to confirm; send clarification or "
                        "revision feedback."
                    ),
                )
            latest_snap = self.store.get_run(run_id)
            if pending_gate == "spec" and self._has_pending_resynthesis(
                run_id, latest_snap.get("spec"), definition=definition
            ):
                paused = self._ensure_clarified_spec_resynthesized(run_id, definition)
                if paused is not None:
                    return paused
                return self._continue(run_id, definition)
            try:
                if pending_gate == "spec" and (accept_risk or risk_reason):
                    self._approve_gate(
                        run_id,
                        pending_gate,
                        expected_revision=int(latest_snap["state_revision"]),
                        accept_risk=accept_risk,
                        reason=risk_reason,
                    )
                else:
                    self._approve_gate(
                        run_id,
                        pending_gate,
                        expected_revision=(
                            int(latest_snap["state_revision"]) if pending_gate == "spec" else None
                        ),
                    )
            except (ValueError, ConcurrencyConflictError) as exc:
                return self._emit_pause(
                    run_id,
                    pause_kind or PauseKind.APPROVAL,
                    node=node,
                    gate=pending_gate,
                    reason=str(exc),
                    message=str(exc),
                )
            return self._continue(run_id, definition)

        if intent.action in ("revise", "reopen"):
            feedback = intent.feedback or text
            if pause_kind == PauseKind.BLOCKED and intent.action == "revise":
                return self._recover_blocked(run_id, definition, snap, feedback)
            return self._revise(run_id, definition, snap, feedback)

        fallback_kind = pause_kind or PauseKind.APPROVAL
        focus = self._pause_message(
            fallback_kind,
            snap,
            node=node,
            gate=gate,
            reason="Could not map the reply to a safe session action.",
        )
        return self._emit_pause(
            run_id,
            fallback_kind,
            node=node,
            gate=gate,
            reason="Could not map the reply to a safe session action.",
            message=(
                "I could not map that reply to a safe action. Please answer the pending "
                "question IDs explicitly, or say 'revise: <change>' / 'approve'.\n"
                f"{focus}"
            ),
        )

    # ------------------------------------------------------------------ internals

    def _drivers_config(self) -> ExecutionDriversConfig:
        base = self.config.execution_drivers
        return ExecutionDriversConfig.resolve(
            stage_driver=self.config.stage_driver or (base.stage_driver if base else None),
            worker_driver=self.config.worker_driver or (base.worker_driver if base else None),
            reviewer_driver=(
                self.config.reviewer_driver or (base.reviewer_driver if base else None)
            ),
            role_drivers=(
                self.config.role_drivers
                or (base.role_drivers if base and base.role_drivers else None)
            ),
            stage_target=base.stage_target if base else None,
            worker_target=base.worker_target if base else None,
            reviewer_target=base.reviewer_target if base else None,
            role_targets=base.role_targets if base and base.role_targets else None,
            monitor_model=self.config.monitor_model or (base.monitor_model if base else None),
            pi_provider=self.config.pi_provider or (base.pi_provider if base else None),
            thinking_level=(
                self.config.thinking_level or (base.thinking_level if base else None)
            ),
            context_window=(
                self.config.context_window or (base.context_window if base else None)
            ),
        )

    def _resolved_gate_policy(self, run_id: str | None) -> GatePolicyName:
        if self.config.gate_policy is not None:
            return self.config.gate_policy
        if run_id is not None:
            try:
                events = self.store.list_events(run_id)
            except NotFoundError:
                events = []
            for event in reversed(events):
                if event.event_type != "session.started":
                    continue
                raw = event.payload.get("gate_policy")
                if raw:
                    try:
                        return GatePolicyName(str(raw))
                    except ValueError:
                        break
                break
        return GatePolicyName.INTERACTIVE_MINIMAL

    def _provider_config(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in {
                "provider": self.config.provider,
                "model": self.config.model,
                "base_url": self.config.base_url,
            }.items()
            if value not in (None, "")
        }

    def _provider(self, run_id: str | None = None) -> LLMProvider:
        provider = self.config.provider
        model = self.config.model
        base_url = self.config.base_url
        if (
            run_id is not None
            and provider in (None, "", "auto")
            and model is None
            and base_url is None
        ):
            try:
                recorded = self.store.get_run(run_id).get("provider_config") or {}
            except NotFoundError:
                recorded = {}
            provider = str(recorded.get("provider") or provider or "auto")
            model = recorded.get("model", model)
            base_url = recorded.get("base_url", base_url)
        if self.config.provider_builder is not None:
            return self.config.provider_builder(
                provider=provider or "auto",
                model=model,
                base_url=base_url,
            )
        if (provider or "").strip().lower() == "mock":
            return MockLLMProvider(model_name=model) if model else MockLLMProvider()
        from olympus.harness.driver_provider import build_driver_provider_if_prefixed

        driver_prov = build_driver_provider_if_prefixed(
            provider,
            model=model,
            workspace_root=self.workspace_root,
            pi_provider=self.config.pi_provider,
            thinking_level=self.config.thinking_level,
            context_window=self.config.context_window,
        )
        if driver_prov is not None:
            return driver_prov
        return build_provider(
            provider=provider or "auto",
            model=model,
            base_url=base_url,
            **self.config.extra_provider_kwargs,
        )

    def _model_provider(self, model: str | None) -> LLMProvider:
        if self.config.provider_builder is None:
            from olympus.harness.driver_provider import build_driver_provider_if_prefixed

            driver_prov = build_driver_provider_if_prefixed(
                self.config.provider,
                model=model or self.config.model,
                workspace_root=self.workspace_root,
                pi_provider=self.config.pi_provider,
                thinking_level=self.config.thinking_level,
                context_window=self.config.context_window,
            )
            if driver_prov is not None:
                return driver_prov
        builder = self.config.provider_builder or build_provider
        kwargs: dict[str, Any] = {}
        if self.config.provider_builder is None:
            kwargs.update(self.config.extra_provider_kwargs)
        return builder(
            provider=self.config.provider or "auto",
            model=model or self.config.model,
            base_url=self.config.base_url,
            **kwargs,
        )

    def _runtime(self, run_id: str, definition: WorkflowDefinition) -> WorkflowRuntime:
        snap = self.store.get_run(run_id)
        recorded_drivers = snap.get("execution_drivers")
        explicit_overrides = {
            field: value
            for field, value in (
                ("stage_driver", self.config.stage_driver),
                ("worker_driver", self.config.worker_driver),
                ("reviewer_driver", self.config.reviewer_driver),
                ("monitor_model", self.config.monitor_model),
                ("pi_provider", self.config.pi_provider),
                ("thinking_level", self.config.thinking_level),
                ("context_window", self.config.context_window),
            )
            if value is not None
        }
        if recorded_drivers:
            if isinstance(recorded_drivers, dict):
                merged_recorded = {**recorded_drivers, **explicit_overrides}
                if self.config.role_drivers:
                    base_roles = merged_recorded.get("role_drivers")
                    normalized_base = (
                        {
                            (k.strip().lower() if isinstance(k, str) else k): v
                            for k, v in base_roles.items()
                        }
                        if isinstance(base_roles, dict)
                        else {}
                    )
                    normalized_override = {
                        (k.strip().lower() if isinstance(k, str) else k): v
                        for k, v in self.config.role_drivers.items()
                    }
                    merged_recorded["role_drivers"] = {
                        **normalized_base,
                        **normalized_override,
                    }
            else:
                merged_recorded = recorded_drivers
            drivers = ExecutionDriversConfig.model_validate(merged_recorded)
        else:
            base_drivers = self._drivers_config()
            drivers = (
                ExecutionDriversConfig.model_validate(
                    {**base_drivers.model_dump(mode="json"), **explicit_overrides}
                )
                if explicit_overrides
                else base_drivers
            )
        policy_name = self._resolved_gate_policy(run_id)
        policy = (
            InteractiveMinimalPolicy()
            if policy_name == GatePolicyName.INTERACTIVE_MINIMAL
            else None
        )
        active_provider = self._provider(run_id)
        return WorkflowRuntime(
            store=self.store,
            workspace_root=self.workspace_root,
            artifacts_root=self.artifacts_root,
            provider=active_provider,
            auto_approve=False,
            approver=f"session:{policy_name.value}",
            topology=definition.topology,
            worker_max_steps=self.config.worker_max_steps,
            apply_to_workspace=self.config.step_mode == StepMode.EXECUTE,
            gate_policy=policy,
            sandbox_root=self.sandbox_root,
            execution_drivers=drivers,
            driver_registry=DriverRegistry().with_factories(
                default_driver_factories(
                    store=self.store,
                    run_id=run_id,
                    provider=active_provider,
                    execution_drivers=drivers,
                )
            ),
            model_provider=self._model_provider,
            on_driver_handle=self.config.on_driver_handle,
        )

    def _effective_definition(self, definition: WorkflowDefinition) -> WorkflowDefinition:
        if self.config.step_mode == StepMode.PLAN_ONLY:
            return plan_only_definition(definition)
        return definition

    def _drive(
        self,
        *,
        run_id: str,
        raw_input: str,
        start_from: str | None,
        definition: WorkflowDefinition,
        latest_followup: str | None = None,
    ) -> SessionEnvelope:
        effective = self._effective_definition(definition)
        try:
            runtime = self._runtime(run_id, effective)
            graph = build_graph(effective)
        except Exception as exc:  # noqa: BLE001 -- surface graph/runtime setup failure as SessionEnvelope
            return self._fail(run_id, exc)
        snap = self.store.get_run(run_id)
        # Prefer the authoritative configuration persisted in session.started for this run_id
        # over self.config defaults so explicit start() overrides stay consistent across resume.
        started_meta: dict[str, Any] = {}
        started_hc: dict[str, Any] | None = None
        run_events = self.store.list_events(run_id)
        norm_cfg_locale = normalize_locale(self.config.locale)
        if norm_cfg_locale is not None:
            latest_event_locale, _ = extract_locale_from_events(run_events)
            if latest_event_locale != norm_cfg_locale:
                self.store.append_event(
                    run_id=run_id,
                    stage="session",
                    event_type="session.locale_updated",
                    actor="session",
                    payload={"locale": norm_cfg_locale},
                )
        for event in run_events:
            if event.event_type != "session.started":
                continue
            ev_meta = event.payload.get("metadata")
            if isinstance(ev_meta, dict):
                started_meta.update(ev_meta)
            ev_hc = event.payload.get("hillclimb_config")
            if isinstance(ev_hc, dict):
                started_hc = dict(ev_hc)
        session_metadata: dict[str, Any] = {**dict(self.config.metadata), **started_meta}
        hillclimb_cfg: dict[str, Any] | None = (
            started_hc
            if started_hc is not None
            else (
                dict(started_meta["hillclimb_config"])
                if isinstance(started_meta.get("hillclimb_config"), dict)
                else (
                    dict(self.config.hillclimb_config)
                    if self.config.hillclimb_config is not None
                    else (
                        dict(session_metadata["hillclimb_config"])
                        if isinstance(session_metadata.get("hillclimb_config"), dict)
                        else None
                    )
                )
            )
        )
        raw_scope_enforcement = session_metadata.get("scope_enforcement")
        effective_scope_enforcement: Literal["advisory", "strict"] = (
            "strict"
            if raw_scope_enforcement == "strict" or self.config.scope_enforcement == "strict"
            else "advisory"
        )
        state: dict[str, Any] = {
            "run_id": run_id,
            "raw_input": raw_input,
            "constraints": self._constraints(run_id),
            "topology": effective.topology,
            "route": None,
            "workspace_id": snap.get("workspace_id") or self.config.workspace_id,
            "workspace_mode": snap.get("workspace_mode") or self.config.workspace_mode,
            "task_type": snap.get("task_type") or self.config.task_type,
            "base_ref": snap.get("base_ref") or self.config.base_ref,
            "scope_paths": list(snap.get("scope_paths") or self.config.scope_paths),
            "scope_enforcement": effective_scope_enforcement,
            "_runtime": runtime,
        }
        if session_metadata:
            state["metadata"] = session_metadata
            if isinstance(session_metadata.get("verification_commands"), list):
                state["verification_commands"] = list(session_metadata["verification_commands"])
        ws_isolation = (
            session_metadata.get("workspace_isolation") or self.config.workspace_isolation
        )
        if ws_isolation in ("worktree", "shared"):
            state["workspace_isolation"] = ws_isolation
        if latest_followup and latest_followup.strip():
            state["latest_followup"] = latest_followup.strip()
        if hillclimb_cfg is not None:
            state["hillclimb_config"] = hillclimb_cfg
        for key in ("spec", "design", "plan"):
            artifact = snap.get(key)
            if artifact is not None:
                state[key] = artifact.model_dump(mode="json")
        last_started_node: list[str | None] = [None]
        try:
            result = run_graph(
                graph,
                state,
                observer=self._graph_observer(
                    run_id,
                    last_started_node=last_started_node,
                ),
                max_steps=max(12, runtime.max_steps * 3),
                start_from=start_from,
            )
        except Exception as exc:  # noqa: BLE001 - unrecoverable infrastructure error
            error = str(exc) or exc.__class__.__name__
            fail_payload: dict[str, Any] = {"error": error}
            if last_started_node[0] is not None:
                fail_payload["node"] = last_started_node[0]
            with suppress(Exception):
                cur_status = self.store.get_run(run_id)["status"]
                if cur_status not in (RunStatus.PAUSED, RunStatus.CANCELLED):
                    self.store.append_event(
                        run_id=run_id,
                        stage="graph",
                        event_type="graph.failed",
                        actor="session",
                        payload=fail_payload,
                    )
            return self._fail(run_id, exc)

        paused_node = result.get("_paused_node")
        pause_reason = str(result.get("_pause_reason") or "")
        pause_gate = self._gate_from_node(
            str(paused_node) if paused_node else None,
            definition=effective,
            explicit_gate=result.get("pause_gate"),
        )
        final = self.store.get_run(run_id)
        if paused_node:
            kind = self._coerce_pause_kind(
                result.get("pause_kind"),
                str(paused_node),
                final,
                gate=pause_gate,
            )
            self._mark_awaiting_human(run_id, final, str(paused_node), pause_reason)
            return self._emit_pause(
                run_id,
                kind,
                node=str(paused_node),
                gate=pause_gate,
                reason=pause_reason,
            )

        spec: GoalSpec | None = final["spec"]
        plan: TaskPlan | None = final["plan"]
        spec_approved = spec is not None and self.store.is_approved(
            run_id=run_id,
            target=ApprovalTarget.GOAL_SPEC,
            target_id=spec.spec_id,
            target_hash=spec.content_hash,
        )
        if spec is not None and spec.unresolved_blockers() and not spec_approved:
            self._mark_awaiting_human(run_id, final, "gate_spec", "unresolved blockers")
            return self._emit_pause(
                run_id, PauseKind.CLARIFY, node="gate_spec", reason="unresolved blockers"
            )
        if self.config.step_mode == StepMode.PLAN_ONLY:
            return self._emit_plan_handoff(run_id, final, plan)
        blocked = [
            task
            for task in (plan.tasks if plan is not None else [])
            if task.status == TaskStatus.BLOCKED
        ]
        if (
            effective.stop_after in ("goal", "design", "plan")
            and not blocked
            and plan is not None
            and self.store.is_approved(
                run_id=run_id,
                target=ApprovalTarget.TASK_PLAN,
                target_id=plan.plan_id,
                target_hash=plan.content_hash,
            )
            and final["status"] != RunStatus.COMPLETED
        ):
            # Blueprint workflows intentionally stop after the approved plan.
            with suppress(ConcurrencyConflictError):
                self.store.set_run_status(
                    run_id,
                    RunStatus.COMPLETED,
                    expected_revision=int(final["state_revision"]),
                    actor="session",
                    stage="graph",
                    detail={"workflow": effective.name, "stop_after": effective.stop_after},
                )
            return self._completed_envelope(run_id, self.store.get_run(run_id))
        if blocked or final["status"] in (RunStatus.AWAITING_HUMAN, RunStatus.PAUSED):
            reason = self._blocked_reason(blocked)
            self._mark_awaiting_human(run_id, final, None, reason)
            return self._emit_pause(run_id, PauseKind.BLOCKED, node=None, reason=reason)
        if final["status"] != RunStatus.COMPLETED:
            with suppress(ConcurrencyConflictError):
                self.store.set_run_status(
                    run_id,
                    RunStatus.COMPLETED,
                    expected_revision=int(final["state_revision"]),
                    actor="session",
                    stage="graph",
                    detail={"workflow": effective.name, "step_mode": self.config.step_mode.value},
                )
            final = self.store.get_run(run_id)
        return self._completed_envelope(run_id, final)

    def _continue(self, run_id: str, definition: WorkflowDefinition) -> SessionEnvelope:
        paused = self._ensure_clarified_spec_resynthesized(run_id, definition)
        if paused is not None:
            return paused
        snap = self.store.get_run(run_id)
        effective = self._effective_definition(definition)
        entry = resolve_resume_node(effective, snap, store=self.store)
        if entry is None:
            if self.config.step_mode == StepMode.PLAN_ONLY:
                return self._emit_plan_handoff(run_id, snap, snap["plan"])
            if snap["status"] != RunStatus.COMPLETED:
                self.store.set_run_status(
                    run_id,
                    RunStatus.COMPLETED,
                    expected_revision=int(snap["state_revision"]),
                    actor="session",
                    stage="graph",
                    detail={"workflow": effective.name, "reason": "no_resume_entry"},
                )
                snap = self.store.get_run(run_id)
            return self._completed_envelope(run_id, snap)
        if snap["status"] == RunStatus.AWAITING_HUMAN:
            with suppress(ConcurrencyConflictError):
                self.store.set_run_status(
                    run_id,
                    RunStatus.RUNNING,
                    expected_revision=int(snap["state_revision"]),
                    actor="session",
                    stage="session",
                    detail={"resumed_at": entry},
                )
            snap = self.store.get_run(run_id)
        return self._drive(
            run_id=run_id,
            raw_input=self._current_input(run_id, snap),
            start_from=entry,
            definition=definition,
        )

    def _revise(
        self,
        run_id: str,
        definition: WorkflowDefinition,
        snap: dict[str, Any],
        feedback: str,
    ) -> SessionEnvelope:
        clean = feedback.strip()
        if not clean:
            return self._emit_pause(
                run_id,
                PauseKind.BLOCKED,
                node=None,
                reason="Revision feedback was empty.",
                message="Revision feedback was empty; describe the change you want.",
            )
        try:
            if snap["status"] == RunStatus.COMPLETED:
                self.control.reopen_run(run_id=run_id, feedback=clean, actor="human")
            else:
                self.control.request_revision(run_id=run_id, feedback=clean, actor="human")
        except (ValueError, ConcurrencyConflictError) as exc:
            return self._emit_pause(
                run_id, PauseKind.BLOCKED, node=None, reason=str(exc), message=str(exc)
            )
        augmented = self._augment_input(run_id, snap, clean, "User revision feedback")
        self.store.append_event(
            run_id=run_id,
            stage="session",
            event_type="session.continued",
            actor="session",
            payload={"raw_input": augmented, "feedback": clean},
        )
        return self._drive(
            run_id=run_id,
            raw_input=augmented,
            start_from=self._stage_node_name(definition, "align_goal"),
            definition=definition,
        )

    def _recover_blocked(
        self,
        run_id: str,
        definition: WorkflowDefinition,
        snap: dict[str, Any],
        hint: str,
    ) -> SessionEnvelope:
        """Apply a human hint received while blocked and resume at a safe node."""
        clean = hint.strip()
        if not clean:
            return self._emit_pause(
                run_id,
                PauseKind.BLOCKED,
                node=None,
                reason="Recovery hint was empty.",
                message="Recovery hint was empty; describe the path, symbol, or correction.",
            )
        spec: GoalSpec | None = snap.get("spec")
        if spec is not None and self._has_pending_resynthesis(
            run_id, spec, definition=definition
        ):
            existing_notes = self._clarification_notes(run_id, spec_id=spec.spec_id)
            if not _is_pure_retry_message(clean) and _normalize_clarification_text(clean) not in {
                _normalize_clarification_text(note) for note in existing_notes
            }:
                self.control.clarify_spec(
                    run_id=run_id,
                    answers={},
                    clarification_note=clean,
                    actor="human",
                )
            return self._continue(run_id, definition)
        blocked = self._execution_blocked_tasks(run_id, snap)
        if blocked:
            return self._recover_blocked_in_place(run_id, definition, snap, clean, blocked)
        if not definition.uses_sdlc_artifacts() and snap.get("plan") is None:
            return self._recover_blocked_craft(run_id, definition, snap, clean)
        if self._has_bound_approved_plan(run_id, snap):
            plan: TaskPlan | None = snap["plan"]
            pending = [
                task
                for task in (plan.tasks if plan is not None else [])
                if task.status
                in (
                    TaskStatus.READY,
                    TaskStatus.WAITING,
                    TaskStatus.RUNNING,
                    TaskStatus.VERIFYING,
                )
            ]
            if pending:
                return self._resume_execution_in_place(run_id, definition, snap, clean)
        return self._recover_blocked_planning(run_id, definition, snap, clean)

    def _recover_blocked_craft(
        self,
        run_id: str,
        definition: WorkflowDefinition,
        snap: dict[str, Any],
        hint: str,
    ) -> SessionEnvelope:
        """Resume a blocked non-SDLC craft run without re-running explore or stale cycles."""
        _kind, _gate, paused_node = self._pause_state(run_id)
        self.store.append_event(
            run_id=run_id,
            stage="craft",
            event_type="craft.clarification_recorded",
            actor="human",
            payload={"note": hint, "recovery": True},
        )
        self.store.append_event(
            run_id=run_id,
            stage="craft",
            event_type="craft.recovery_reset",
            actor="human",
            payload={"hint": hint, "paused_node": paused_node},
        )
        build_def = next((n for n in definition.nodes if n.type == "build_direct"), None)
        build_node = build_def.name if build_def is not None else None
        has_architect = any(
            ev.event_type == "craft.architect_recorded"
            for ev in self.store.list_events(run_id)
        )
        sketchless_build = build_def is not None and not bool(
            build_def.params.get("require_sketch", True)
        )
        if build_node is not None and (has_architect or sketchless_build):
            entry: str | None = build_node
        elif paused_node is not None and definition.node(paused_node) is not None:
            entry = paused_node
        else:
            entry = resolve_resume_node(definition, snap, store=self.store)
        if snap["status"] == RunStatus.AWAITING_HUMAN:
            with suppress(ConcurrencyConflictError):
                self.store.set_run_status(
                    run_id,
                    RunStatus.RUNNING,
                    expected_revision=int(snap["state_revision"]),
                    actor="session",
                    stage="session",
                    detail={"resumed_at": entry},
                )
            snap = self.store.get_run(run_id)
        augmented = self._augment_input(run_id, snap, hint, "User recovery hint")
        return self._drive(
            run_id=run_id,
            raw_input=augmented,
            start_from=entry,
            definition=definition,
        )

    def _has_bound_approved_plan(self, run_id: str, snap: dict[str, Any]) -> bool:
        """Return True when the run has an approved TaskPlan bound to approved upstream specs."""
        plan: TaskPlan | None = snap["plan"]
        if plan is None:
            return False
        if not self.store.is_approved(
            run_id=run_id,
            target=ApprovalTarget.TASK_PLAN,
            target_id=plan.plan_id,
            target_hash=plan.content_hash,
        ):
            return False
        return is_plan_bound_to_upstream(self.store, run_id, snap)

    def _execution_blocked_tasks(
        self, run_id: str, snap: dict[str, Any]
    ) -> list[TaskNode]:
        """Return BLOCKED tasks only for an approved, upstream-bound executable plan."""
        if not self._has_bound_approved_plan(run_id, snap):
            return []
        plan: TaskPlan | None = snap["plan"]
        if plan is None:
            return []
        return [task for task in plan.tasks if task.status == TaskStatus.BLOCKED]

    def _requeue_stranded_in_flight(
        self, run_id: str, snap: dict[str, Any]
    ) -> list[str]:
        """Reset any stranded RUNNING/VERIFYING tasks back to READY before resuming."""
        plan: TaskPlan | None = snap["plan"]
        requeued: list[str] = []
        if plan is None:
            return requeued
        for task in plan.tasks:
            if task.status not in (TaskStatus.RUNNING, TaskStatus.VERIFYING):
                continue
            with suppress(ValueError, ConcurrencyConflictError, NotFoundError):
                self.store.update_task_with_lease(
                    run_id,
                    task.task_id,
                    expected_lease_generation=task.lease_generation,
                    mutator=lambda node: node.model_copy(
                        update={"status": TaskStatus.READY}
                    ),
                    actor="session",
                    event_type="task.requeued",
                )
                requeued.append(task.task_id)
        return requeued

    def _resume_execution_in_place(
        self,
        run_id: str,
        definition: WorkflowDefinition,
        snap: dict[str, Any],
        hint: str,
    ) -> SessionEnvelope:
        """Resume an execution pause (e.g. budget pause or crash recovery) in place."""
        requeued = self._requeue_stranded_in_flight(run_id, snap)
        if requeued:
            snap = self.store.get_run(run_id)
        if snap["status"] in (RunStatus.AWAITING_HUMAN, RunStatus.PAUSED):
            with suppress(ValueError, ConcurrencyConflictError):
                self.store.set_run_status(
                    run_id,
                    RunStatus.RUNNING,
                    expected_revision=int(snap["state_revision"]),
                    actor="human",
                    stage="session",
                    detail={"recovery_mode": "resume_execution", "feedback": hint},
                )
        execute_node = self._stage_node_name(definition, "execute_task_dag")
        self.store.append_event(
            run_id=run_id,
            stage="session",
            event_type="session.continued",
            actor="session",
            payload={
                "feedback": hint,
                "recovery_mode": "resume_execution",
                "recovery_node": execute_node,
                **({"requeued_task_ids": requeued} if requeued else {}),
            },
        )
        return self._drive(
            run_id=run_id,
            raw_input=self._current_input(run_id, snap),
            start_from=execute_node,
            definition=definition,
        )

    def _recover_blocked_in_place(
        self,
        run_id: str,
        definition: WorkflowDefinition,
        snap: dict[str, Any],
        hint: str,
        blocked: list[TaskNode],
    ) -> SessionEnvelope:
        """Retry blocked tasks on their retained worktrees and resume at ``execute``."""
        recoverable = [
            task for task in blocked if task.in_place_recoveries < _MAX_IN_PLACE_RECOVERIES
        ]
        if not recoverable:
            reason = (
                "Task execution is still blocked and the in-place recovery budget "
                f"(max_in_place_recoveries = {_MAX_IN_PLACE_RECOVERIES}) is exhausted for "
                f"{', '.join(task.task_id for task in blocked)}. The run stays paused without "
                "re-planning or retrying again; send 'revise: <change>' to request a requirement "
                "revision, or resolve the blocker manually."
            )
            self._mark_awaiting_human(run_id, snap, None, reason)
            return self._emit_pause(run_id, PauseKind.BLOCKED, node=None, reason=reason)

        requeued = self._requeue_stranded_in_flight(run_id, snap)
        retried: list[str] = []
        revision = int(self.store.get_run(run_id)["state_revision"])
        try:
            for task in recoverable:
                result = self.control.retry_task(
                    run_id,
                    task.task_id,
                    operation_id=(
                        f"in-place-recovery:{run_id}:{task.task_id}:"
                        f"{task.in_place_recoveries + 1}"
                    ),
                    expected_state_revision=revision,
                    hint=hint,
                    actor="human",
                )
                revision = int(result["state_revision"])
                retried.append(task.task_id)
        except (ValueError, ConcurrencyConflictError) as exc:
            return self._emit_pause(
                run_id, PauseKind.BLOCKED, node=None, reason=str(exc), message=str(exc)
            )

        execute_node = self._stage_node_name(definition, "execute_task_dag")
        self.store.append_event(
            run_id=run_id,
            stage="session",
            event_type="session.continued",
            actor="session",
            payload={
                "feedback": hint,
                "recovery_mode": "in_place",
                "recovery_node": execute_node,
                "retried_task_ids": retried,
                **({"requeued_task_ids": requeued} if requeued else {}),
            },
        )
        return self._drive(
            run_id=run_id,
            raw_input=self._current_input(run_id, snap),
            start_from=execute_node,
            definition=definition,
        )

    def _recover_blocked_planning(
        self,
        run_id: str,
        definition: WorkflowDefinition,
        snap: dict[str, Any],
        hint: str,
    ) -> SessionEnvelope:
        """Regenerate the plan (or alignment) for a block that happened before execution."""
        prior_recoveries = self._planning_recovery_count(run_id)
        if prior_recoveries >= _MAX_PLAN_RECOVERIES:
            reason = (
                "Planning is still blocked and the planning recovery budget "
                f"(max_plan_recoveries = {_MAX_PLAN_RECOVERIES}) is exhausted. The run stays "
                "paused without generating another plan; send 'revise: <change>' with a concrete "
                "requirement change, or resolve the blocker manually."
            )
            self._mark_awaiting_human(run_id, snap, None, reason)
            return self._emit_pause(run_id, PauseKind.BLOCKED, node=None, reason=reason)
        try:
            self.control.request_revision(run_id=run_id, feedback=hint, actor="human")
        except (ValueError, ConcurrencyConflictError) as exc:
            return self._emit_pause(
                run_id, PauseKind.BLOCKED, node=None, reason=str(exc), message=str(exc)
            )
        entry = self._recovery_entry(run_id, definition, snap)
        augmented = self._augment_input(run_id, snap, hint, "User recovery hint")
        self.store.append_event(
            run_id=run_id,
            stage="session",
            event_type="session.continued",
            actor="session",
            payload={"raw_input": augmented, "feedback": hint, "recovery_node": entry},
        )
        return self._drive(
            run_id=run_id,
            raw_input=augmented,
            start_from=entry,
            definition=definition,
        )

    def _planning_recovery_count(self, run_id: str) -> int:
        count = 0
        for event in self.store.list_events(run_id):
            if event.event_type != "session.continued":
                continue
            payload = event.payload
            if "recovery_node" not in payload:
                continue
            if payload.get("recovery_mode") in ("in_place", "resume_execution"):
                continue
            count += 1
        return count

    @staticmethod
    def _find_node_by_type(definition: WorkflowDefinition, node_type: str) -> str | None:
        return next((node.name for node in definition.nodes if node.type == node_type), None)

    @classmethod
    def _stage_node_name(cls, definition: WorkflowDefinition, node_type: str) -> str:
        found = cls._find_node_by_type(definition, node_type)
        if found is not None:
            return found
        return definition.nodes[0].name

    def _recovery_entry(
        self, run_id: str, definition: WorkflowDefinition, snap: dict[str, Any]
    ) -> str:
        """Resume from the plan node when upstream spec/design bindings are valid."""
        spec: GoalSpec | None = snap["spec"]
        design: DesignSpec | None = snap["design"]
        align_node = self._stage_node_name(definition, "align_goal")
        plan_node = self._find_node_by_type(definition, "pm_decompose")
        has_design_stage = self._find_node_by_type(definition, "design_spec") is not None
        if (
            plan_node is None
            or spec is None
            or not self.store.is_approved(
                run_id=run_id,
                target=ApprovalTarget.GOAL_SPEC,
                target_id=spec.spec_id,
                target_hash=spec.content_hash,
            )
        ):
            return align_node
        if has_design_stage and (
            design is None or not is_design_bound_to_spec(self.store, run_id, snap)
        ):
            return align_node
        return plan_node

    def _workflow_for_run(
        self, run_id: str, snap: dict[str, Any]
    ) -> WorkflowDefinition:
        """Reload the workflow the run was started with, custom YAML included.

        ``reply`` accepts an explicit ``--workflow`` path; it must name the same
        workflow the run recorded. When the flag is omitted, the workflow persisted by
        ``start`` (custom YAML path or built-in name) wins across pause/resume.
        """
        recorded_name = str(snap["workflow_name"])
        requested_path = _yaml_workflow_path(self.config.workflow)
        if requested_path is not None:
            candidate: str | Path = requested_path
        elif not self.config.workflow_explicit:
            recorded_path = self._recorded_workflow_path(run_id)
            candidate = recorded_path if recorded_path is not None else recorded_name
        else:
            candidate = self.config.workflow
        definition = load_workflow(candidate)
        if definition.name != recorded_name:
            raise ValueError(
                f"Workflow '{definition.name}' does not match the run's workflow "
                f"'{recorded_name}'"
            )
        recorded_hash = self._recorded_workflow_hash(run_id)
        if recorded_hash is not None:
            valid_hashes = definition.compatible_hashes()
            if recorded_hash not in valid_hashes:
                raise ValueError(
                    f"Workflow definition for '{definition.name}' does not match the "
                    "workflow that started this run"
                )
        return definition

    def _recorded_workflow_path(self, run_id: str) -> Path | None:
        try:
            events = self.store.list_events(run_id)
        except NotFoundError:
            return None
        path_val: Path | None = None
        for event in events:
            if event.event_type == "session.started":
                raw = event.payload.get("workflow_path")
                if raw:
                    p = Path(str(raw))
                    path_val = p if p.is_file() else None
            elif (
                event.event_type == "run.workflow_promoted"
                and event.payload.get("to_workflow") != event.payload.get("from_workflow")
            ):
                path_val = None
        return path_val

    def _recorded_workflow_hash(self, run_id: str) -> str | None:
        try:
            events = self.store.list_events(run_id)
        except NotFoundError:
            return None
        hash_val: str | None = None
        for event in events:
            if event.event_type == "session.started":
                raw = event.payload.get("workflow_hash")
                hash_val = str(raw) if raw else None
            elif (
                event.event_type == "run.workflow_promoted"
                and event.payload.get("to_workflow") != event.payload.get("from_workflow")
            ):
                hash_val = None
        return hash_val

    def _incremental_reopen(
        self,
        run_id: str,
        definition: WorkflowDefinition,
        snap: dict[str, Any],
        message: str,
    ) -> SessionEnvelope:
        if not message:
            return self._completed_envelope(run_id, snap)
        if definition.continuation_mode == "conversational":
            feedback = message.strip()
            actionable = any(ch.isalnum() for ch in feedback)
        else:
            intent = parse_reply(
                provider=self._provider(run_id),
                message=message,
                snapshot=snap,
                pause_kind=None,
                gate=None,
                completed=True,
            )
            feedback = intent.feedback.strip() or message
            actionable = intent.action in ("reopen", "revise") and _looks_actionable(feedback)
        if not actionable:
            # Empty, punctuation-only, or unparseable replies must never reopen a
            # finished run: keep the completed status and ask for a concrete request.
            return SessionEnvelope(
                run_id=run_id,
                status=SessionStatus.NEEDS_INPUT,
                pause_kind=None,
                step_mode=self.config.step_mode,
                workflow=snap["workflow_name"],
                message=(
                    "This run is already completed, and the reply did not describe a "
                    "concrete follow-up change. Send a specific correction (for example "
                    "'revise: <change>') to reopen it."
                ),
                unresolved_blockers=[],
                changed_files=self._changed_files(),
                error=None,
                token_usage=self._token_usage(run_id),
            )
        try:
            self.control.reopen_run(run_id=run_id, feedback=feedback, actor="human")
        except (ValueError, ConcurrencyConflictError) as exc:
            return SessionEnvelope.failure(
                error=str(exc),
                run_id=run_id,
                step_mode=self.config.step_mode,
                workflow=snap["workflow_name"],
                token_usage=self._token_usage(run_id),
            )
        augmented = self._augment_input(run_id, snap, feedback, "Follow-up instruction from user")
        self.store.append_event(
            run_id=run_id,
            stage="session",
            event_type="session.continued",
            actor="session",
            payload={"raw_input": augmented, "feedback": feedback, "reopened": True},
        )
        return self._drive(
            run_id=run_id,
            raw_input=augmented,
            start_from=self._stage_node_name(definition, "align_goal"),
            definition=definition,
            latest_followup=feedback,
        )

    def _approve_gate(
        self,
        run_id: str,
        gate: str,
        *,
        expected_revision: int | None = None,
        accept_risk: bool = False,
        reason: str = "",
    ) -> None:
        if gate == "spec":
            self.control.confirm_spec(
                run_id=run_id,
                approver="human",
                accept_risk=accept_risk,
                reason=reason,
                expected_revision=expected_revision,
            )
        elif gate == "design":
            self.control.approve_design(run_id=run_id, approver="human")
        elif gate == "plan":
            self.control.approve_plan(run_id=run_id, approver="human")
        else:
            raise ValueError(f"Unknown approval gate: {gate}")

    # ------------------------------------------------------------------ envelope

    def _token_usage(self, run_id: str) -> TokenUsageSummary:
        """Run-wide token accounting from the BudgetLedger plus per-actor settled events."""
        try:
            ledger: BudgetLedger = self.store.get_run(run_id)["budget_ledger"]
        except NotFoundError:
            return TokenUsageSummary()
        summary = TokenUsageSummary(
            llm_calls=ledger.llm_calls_used,
            input_tokens=ledger.input_tokens,
            output_tokens=ledger.output_tokens,
            reasoning_tokens=ledger.reasoning_tokens,
            cache_read_tokens=ledger.cache_read_tokens,
            cache_write_tokens=ledger.cache_write_tokens,
            total_tokens=ledger.total_tokens,
            cache_hit_rate=ledger.cache_hit_rate,
        )
        try:
            events = self.store.list_events(run_id)
        except NotFoundError:
            return summary
        by_actor: dict[str, ActorTokenUsage] = {}
        for event in events:
            if event.event_type != "budget.settled":
                continue
            usage = by_actor.setdefault(event.actor, ActorTokenUsage())
            payload = event.payload
            usage.llm_calls += 1
            usage.input_tokens += max(0, int(payload.get("input_tokens") or 0))
            usage.output_tokens += max(0, int(payload.get("output_tokens") or 0))
            usage.reasoning_tokens += max(0, int(payload.get("reasoning_tokens") or 0))
            usage.cache_read_tokens += max(0, int(payload.get("cache_read_tokens") or 0))
            usage.cache_write_tokens += max(0, int(payload.get("cache_write_tokens") or 0))
        for usage in by_actor.values():
            usage.total_tokens = (
                usage.input_tokens
                + usage.output_tokens
                + usage.cache_read_tokens
                + usage.cache_write_tokens
            )
        summary.by_actor = by_actor
        return summary

    def _emit_pause(
        self,
        run_id: str,
        kind: PauseKind,
        *,
        node: str | None,
        gate: str | None = None,
        reason: str,
        message: str | None = None,
    ) -> SessionEnvelope:
        snap = self.store.get_run(run_id)
        spec: GoalSpec | None = snap["spec"]
        blockers = spec.unresolved_blockers() if spec is not None else []
        resolved_gate = gate if gate is not None else self._gate_from_node(node)
        text = message or self._pause_message(
            kind, snap, node=node, gate=resolved_gate, reason=reason
        )
        self.store.append_event(
            run_id=run_id,
            stage="session",
            event_type="session.paused",
            actor="session",
            payload={
                "pause_kind": kind.value,
                "node": node,
                "gate": resolved_gate,
                "reason": reason,
                "message": text,
                "unresolved_blockers": blockers,
            },
        )
        return SessionEnvelope(
            run_id=run_id,
            status=SessionStatus.NEEDS_INPUT,
            pause_kind=kind,
            step_mode=self.config.step_mode,
            workflow=snap["workflow_name"],
            message=text,
            unresolved_blockers=blockers,
            changed_files=self._changed_files(),
            error=None,
            token_usage=self._token_usage(run_id),
        )

    def _emit_plan_handoff(
        self,
        run_id: str,
        snap: dict[str, Any],
        plan: TaskPlan | None,
    ) -> SessionEnvelope:
        self._mark_awaiting_human(run_id, snap, "gate_plan", "plan_only handoff")
        return self._emit_pause(
            run_id,
            PauseKind.PLAN_HANDOFF,
            node="gate_plan",
            reason="plan_only step reached its terminal handoff",
            message=self._plan_message(plan),
        )

    def _current_pause_envelope(
        self, snap: dict[str, Any], *, message: str
    ) -> SessionEnvelope:
        pause_kind, gate, node = self._pause_state(str(snap["run_id"]))
        return self._emit_pause(
            str(snap["run_id"]),
            pause_kind or PauseKind.BLOCKED,
            node=node,
            gate=gate,
            reason=message,
            message=message,
        )

    def _completed_envelope(self, run_id: str, snap: dict[str, Any]) -> SessionEnvelope:
        changed = self._changed_files()
        direct_reply = ""
        direct_changed: list[str] | None = None
        direct_ws_isolation: str | None = None
        try:
            for event in reversed(self.store.list_events(run_id)):
                if event.event_type != "craft.build_completed":
                    continue
                payload = event.payload if isinstance(event.payload, dict) else {}
                if payload.get("direct_mode") == "general":
                    raw_iso = payload.get("workspace_isolation")
                    if isinstance(raw_iso, str) and raw_iso in ("worktree", "shared"):
                        direct_ws_isolation = raw_iso
                    last_reply_file = self.artifacts_root / run_id / "craft" / "last_reply.md"
                    if last_reply_file.is_file():
                        with suppress(OSError):
                            direct_reply = last_reply_file.read_text(encoding="utf-8").strip()
                    if not direct_reply:
                        raw_reply = payload.get("assistant_reply")
                        if isinstance(raw_reply, str) and raw_reply.strip():
                            direct_reply = raw_reply.strip()
                    raw_paths = payload.get("changed_paths")
                    if isinstance(raw_paths, list):
                        direct_changed = [str(p).strip() for p in raw_paths if str(p).strip()]
                break
        except NotFoundError:
            pass
        if direct_changed is not None:
            if direct_ws_isolation == "worktree":
                changed = sorted(dict.fromkeys(direct_changed))
            else:
                changed = sorted(dict.fromkeys([*changed, *direct_changed]))
        if direct_reply:
            message = direct_reply
        else:
            message = (
                f"Session completed with {len(changed)} changed file(s)."
                if changed
                else "Session completed with no workspace changes."
            )
        self.store.append_event(
            run_id=run_id,
            stage="session",
            event_type="session.completed",
            actor="session",
            payload={"changed_files": changed, "message": message},
        )
        return SessionEnvelope(
            run_id=run_id,
            status=SessionStatus.COMPLETED,
            pause_kind=None,
            step_mode=self.config.step_mode,
            workflow=snap["workflow_name"],
            message=message,
            unresolved_blockers=[],
            changed_files=changed,
            error=None,
            token_usage=self._token_usage(run_id),
        )

    def _fail(self, run_id: str, exc: BaseException) -> SessionEnvelope:
        error = str(exc) or exc.__class__.__name__
        try:
            snap = self.store.get_run(run_id)
        except NotFoundError:
            return SessionEnvelope.failure(
                error=error, run_id=run_id, step_mode=self.config.step_mode
            )
        if snap["status"] not in (RunStatus.PAUSED, RunStatus.CANCELLED):
            with suppress(ConcurrencyConflictError):
                self.store.set_run_status(
                    run_id,
                    RunStatus.FAILED,
                    expected_revision=int(snap["state_revision"]),
                    actor="session",
                    stage="session",
                    detail={"error": error},
                )
        self.store.append_event(
            run_id=run_id,
            stage="session",
            event_type="session.failed",
            actor="session",
            payload={"error": error},
        )
        return SessionEnvelope(
            run_id=run_id,
            status=SessionStatus.FAILED,
            pause_kind=None,
            step_mode=self.config.step_mode,
            workflow=snap["workflow_name"],
            message=error,
            unresolved_blockers=[],
            changed_files=self._changed_files(),
            error=error,
            token_usage=self._token_usage(run_id),
        )

    # ------------------------------------------------------------------ helpers

    def _graph_observer(
        self,
        run_id: str,
        *,
        last_started_node: list[str | None] | None = None,
    ) -> Callable[[str, dict[str, Any]], None]:
        """Bridge GraphEngine lifecycle callbacks into RunStore ``graph.*`` events."""

        def _observe(event: str, payload: dict[str, Any]) -> None:
            event_type = _ENGINE_EVENT_TO_STORE.get(event)
            if event_type is None:
                return
            if last_started_node is not None:
                node = payload.get("node")
                if event == "node_started" and isinstance(node, str):
                    last_started_node[0] = node
                elif event in ("node_finished", "node_paused"):
                    if isinstance(node, str) and last_started_node[0] == node:
                        last_started_node[0] = None
                elif event in ("graph_paused", "graph_finished"):
                    last_started_node[0] = None
            try:
                self.store.append_event(
                    run_id=run_id,
                    stage="graph",
                    event_type=event_type,
                    actor="session",
                    payload=dict(payload),
                )
            except Exception:  # noqa: BLE001 - best-effort lifecycle telemetry
                return

        return _observe

    def _mark_awaiting_human(
        self,
        run_id: str,
        snap: dict[str, Any],
        node: str | None,
        reason: str,
    ) -> None:
        if snap["status"] in (RunStatus.PAUSED, RunStatus.CANCELLED):
            return
        if snap["status"] == RunStatus.AWAITING_HUMAN:
            return
        with suppress(ConcurrencyConflictError):
            self.store.set_run_status(
                run_id,
                RunStatus.AWAITING_HUMAN,
                expected_revision=int(snap["state_revision"]),
                actor="session",
                stage="session",
                detail={"paused_node": node, "pause_reason": reason},
            )

    def _pause_state(self, run_id: str) -> tuple[PauseKind | None, str | None, str | None]:
        try:
            events = self.store.list_events(run_id)
        except NotFoundError:
            return None, None, None
        for event in reversed(events):
            if event.event_type == "session.paused":
                kind_raw = event.payload.get("pause_kind")
                try:
                    kind = PauseKind(str(kind_raw)) if kind_raw else None
                except ValueError:
                    kind = None
                gate_raw = event.payload.get("gate")
                node_raw = event.payload.get("node")
                return (
                    kind,
                    str(gate_raw) if gate_raw else None,
                    str(node_raw) if node_raw else None,
                )
            if event.event_type in ("session.completed", "session.failed"):
                return None, None, None
        return None, None, None

    def _coerce_pause_kind(
        self,
        raw: Any,
        paused_node: str,
        snap: dict[str, Any],
        *,
        gate: str | None = None,
    ) -> PauseKind:
        if isinstance(raw, str):
            try:
                return PauseKind(raw)
            except ValueError:
                pass
        return self._infer_pause_kind(paused_node, snap, gate=gate)

    def _infer_pause_kind(
        self, paused_node: str, snap: dict[str, Any], *, gate: str | None = None
    ) -> PauseKind:
        resolved_gate = gate if gate is not None else self._gate_from_node(paused_node)
        if resolved_gate is not None:
            if resolved_gate == "spec":
                spec: GoalSpec | None = snap["spec"]
                if spec is not None and spec.unresolved_blockers():
                    return PauseKind.CLARIFY
                return PauseKind.APPROVAL
            return PauseKind.APPROVAL
        return PauseKind.BLOCKED

    @staticmethod
    def _gate_from_node(
        node: str | None,
        *,
        definition: WorkflowDefinition | None = None,
        explicit_gate: Any = None,
    ) -> str | None:
        if isinstance(explicit_gate, str) and explicit_gate in GATE_SPECS:
            return explicit_gate
        if node is None:
            return None
        if definition is not None:
            node_def = definition.node(node)
            if node_def is not None and node_def.type == "human_gate":
                declared = str(node_def.params.get("gate", "spec"))
                if declared in GATE_SPECS:
                    return declared
        return _GATE_BY_NODE.get(node)

    def _pause_message(
        self,
        kind: PauseKind,
        snap: dict[str, Any],
        *,
        node: str | None,
        gate: str | None = None,
        reason: str,
    ) -> str:
        spec: GoalSpec | None = snap["spec"]
        if kind == PauseKind.CLARIFY:
            lines: list[str] = []
            if spec is not None:
                for ambiguity in spec.open_ambiguities:
                    if ambiguity.blocking and not ambiguity.answer:
                        options = (
                            f" (options: {', '.join(ambiguity.options)})"
                            if ambiguity.options
                            else ""
                        )
                        lines.append(f"{ambiguity.id}: {ambiguity.question}{options}")
                for note in spec.minority_notes:
                    if note.severity.value == "blocking" and not note.resolved:
                        lines.append(f"{note.id}: {note.summary}")
            if lines:
                return "\n".join(lines)
            return reason or "Additional clarification is required."
        if kind == PauseKind.APPROVAL:
            resolved_gate = gate if gate is not None else self._gate_from_node(node)
            if resolved_gate is not None:
                label = GATE_SPECS[resolved_gate]["label"]
                return reason or f"{label} is awaiting human approval."
            return reason or "The run is awaiting human approval."
        if kind == PauseKind.PLAN_HANDOFF:
            return self._plan_message(snap["plan"])
        return reason or "The run is blocked and needs human guidance."

    @staticmethod
    def _plan_message(plan: TaskPlan | None) -> str:
        if plan is None:
            return "Plan step finished without a TaskPlan."
        tasks = "; ".join(f"{task.task_id}: {task.title}" for task in plan.tasks)
        return (
            f"Plan {plan.plan_id} is approved with {len(plan.tasks)} task(s): {tasks}. "
            "Re-run with --step-mode execute to implement it."
        )

    @staticmethod
    def _blocked_reason(blocked: list[TaskNode]) -> str:
        if not blocked:
            return "The workflow paused and needs human review."
        details = "; ".join(
            f"{task.task_id}: {task.last_error or 'blocked'}" for task in blocked
        )
        return f"Task execution blocked: {details}"

    def _unconsumed_clarification_note_events(
        self, run_id: str, *, spec_id: str
    ) -> list[tuple[str, str]]:
        """Return ``(event_id, feedback)`` pairs not yet consumed by ``spec.resynthesized``."""
        return unconsumed_clarification_notes(self.store.list_events(run_id), spec_id=spec_id)

    def _has_pending_resynthesis(
        self,
        run_id: str,
        spec: GoalSpec | None,
        *,
        definition: WorkflowDefinition | None = None,
    ) -> bool:
        """True when a clarified GoalSpec still needs body-level resynthesis before gate_spec."""
        if spec is None:
            return False
        strict_canonical = (
            _workflow_strict_canonical(self._effective_definition(definition))
            if definition is not None
            else False
        )
        return has_pending_resynthesis(
            self.store.list_events(run_id),
            spec,
            spec_approved=self.store.is_approved(
                run_id=run_id,
                target=ApprovalTarget.GOAL_SPEC,
                target_id=spec.spec_id,
                target_hash=spec.content_hash,
            ),
            strict_canonical=strict_canonical,
        )

    def _ensure_clarified_spec_resynthesized(
        self,
        run_id: str,
        definition: WorkflowDefinition,
    ) -> SessionEnvelope | None:
        """Complete any pending post-clarification resynthesis before entering gate_spec."""
        for _ in range(2):
            snap = self.store.get_run(run_id)
            spec: GoalSpec | None = snap.get("spec")
            if spec is None or not self._has_pending_resynthesis(
                run_id, spec, definition=definition
            ):
                return None
            note_events = self._unconsumed_clarification_note_events(run_id, spec_id=spec.spec_id)
            extra_notes = [feedback for _, feedback in note_events]
            consumed_ids = [event_id for event_id, _ in note_events]
            try:
                self._resynthesize_clarified_spec(
                    run_id,
                    definition,
                    snap,
                    extra_feedback="\n\n".join(extra_notes),
                    consumed_note_ids=consumed_ids,
                )
            except Exception as exc:  # noqa: BLE001 -- preserve resumable pause on stage/validation error
                latest = self.store.get_run(run_id)
                reason = f"Spec resynthesis failed: {exc}"
                self._mark_awaiting_human(run_id, latest, "align_resynthesize", reason)
                return self._emit_pause(
                    run_id,
                    PauseKind.BLOCKED,
                    node="align_resynthesize",
                    reason=reason,
                    message=(
                        f"Spec resynthesis failed ({exc}). Reply 'retry' to try again in place, "
                        "or add extra clarification guidance."
                    ),
                )
        snap = self.store.get_run(run_id)
        if self._has_pending_resynthesis(run_id, snap.get("spec"), definition=definition):
            reason = "New clarification notes arrived during resynthesis; retry to fuse them."
            self._mark_awaiting_human(run_id, snap, "align_resynthesize", reason)
            return self._emit_pause(
                run_id,
                PauseKind.BLOCKED,
                node="align_resynthesize",
                reason=reason,
                message=reason,
            )
        return None

    def _clarification_notes(self, run_id: str, *, spec_id: str) -> list[str]:
        """Collect unconsumed human clarification notes recorded for the active spec."""
        return [
            feedback
            for _, feedback in self._unconsumed_clarification_note_events(run_id, spec_id=spec_id)
        ]

    def _resynthesize_clarified_spec(
        self,
        run_id: str,
        definition: WorkflowDefinition,
        snap: dict[str, Any],
        *,
        extra_feedback: str,
        consumed_note_ids: list[str] | None = None,
    ) -> GoalSpec:
        effective = self._effective_definition(definition)
        runtime = self._runtime(run_id, effective)
        stage = AlignStage(
            store=runtime.store,
            provider=runtime.provider,
            workspace_root=runtime.workspace_root,
            trace_dir=runtime.artifacts_root,
            execution_drivers=runtime.execution_drivers,
            driver_registry=runtime.driver_registry,
        )
        return stage.resynthesize_after_clarification(
            run_id=run_id,
            raw_goal=self._current_input(run_id, snap),
            constraints=self._constraints(run_id),
            extra_feedback=extra_feedback,
            consumed_note_ids=consumed_note_ids,
            strict_canonical=_workflow_strict_canonical(effective),
        )

    def _current_input(self, run_id: str, snap: dict[str, Any]) -> str:
        for event in reversed(self.store.list_events(run_id)):
            if event.event_type in ("session.started", "session.continued"):
                raw = event.payload.get("raw_input")
                if isinstance(raw, str) and raw.strip():
                    return raw
        return str(snap["title"])

    def _constraints(self, run_id: str) -> list[str]:
        for event in reversed(self.store.list_events(run_id)):
            if event.event_type in ("session.started", "session.continued"):
                items = event.payload.get("constraints")
                if isinstance(items, list):
                    return [str(item).strip() for item in items if str(item).strip()]
        return []

    def _augment_input(
        self,
        run_id: str,
        snap: dict[str, Any],
        feedback: str,
        heading: str,
    ) -> str:
        base = self._current_input(run_id, snap)
        return f"{base}\n\n{heading}:\n{feedback}"

    def _changed_files(self) -> list[str]:
        if self.config.step_mode == StepMode.PLAN_ONLY:
            return []
        try:
            proc = subprocess.run(
                [
                    "git",
                    "-c",
                    "core.quotepath=false",
                    "status",
                    "--porcelain",
                    "--untracked-files=all",
                ],
                cwd=self.workspace_root,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            return []
        if proc.returncode != 0:
            return []
        paths: list[str] = []
        for line in proc.stdout.splitlines():
            if not line.strip():
                continue
            payload = line[3:].strip() if len(line) > 3 else ""
            if " -> " in payload:
                payload = payload.split(" -> ", 1)[1]
            payload = payload.strip().strip('"')
            if payload:
                paths.append(payload)
        return sorted(dict.fromkeys(paths))


    def apply_escalation_ruling(
        self,
        *,
        run_id: str,
        expected_artifact_hash: str = "",
        ruling_message: str = "",
        approve_gate: bool | None = None,
        selected_option_id: str | None = None,
        fork_rulings: Mapping[str, str] | None = None,
        post_approve_action: PostApproveAction | None = None,
        accept_risk: bool = False,
        risk_reason: str = "",
    ) -> tuple[Literal["applied", "fenced"], SessionEnvelope | None]:
        """Deterministically push a Zeus/User ruling into a paused run with hash fencing."""
        if self.config.workflow_explicit and _yaml_workflow_path(self.config.workflow) is None:
            try:
                persisted_snap = self.store.get_run(run_id)
            except NotFoundError:
                return "fenced", None
            persisted_workflow = str(persisted_snap.get("workflow_name") or "")
            if persisted_workflow and persisted_workflow != self.config.workflow:
                delegated = SessionRunner(
                    dataclasses.replace(self.config, workflow_explicit=False)
                )
                return delegated.apply_escalation_ruling(
                    run_id=run_id,
                    expected_artifact_hash=expected_artifact_hash,
                    ruling_message=ruling_message,
                    approve_gate=approve_gate,
                    selected_option_id=selected_option_id,
                    fork_rulings=fork_rulings,
                    post_approve_action=post_approve_action,
                    accept_risk=accept_risk,
                    risk_reason=risk_reason,
                )

        snapshot = extract_run_pause_snapshot(self.store, run_id)
        if snapshot is None:
            return "fenced", None
        current_hash = str(snapshot.get("artifact_hash") or "")
        if expected_artifact_hash and current_hash and expected_artifact_hash != current_hash:
            return "fenced", None

        if snapshot.get("pause_kind") == FOUR_AGENT_SPEC_RULING_PAUSE_KIND:
            return self._apply_four_agent_spec_ruling(
                run_id=run_id,
                snapshot=snapshot,
                ruling_message=ruling_message,
                approve_gate=approve_gate,
                selected_option_id=selected_option_id,
                fork_rulings=fork_rulings,
                post_approve_action=post_approve_action,
                accept_risk=accept_risk,
                risk_reason=risk_reason,
            )

        is_clean_approval_gate = bool(
            approve_gate is True
            and snapshot.get("gate") is not None
            and (
                snapshot.get("pause_kind") == "approval"
                or not snapshot.get("unresolved_blockers")
                or accept_risk
            )
        )
        if is_clean_approval_gate:
            effective_message = "approve"
        else:
            effective_message = ruling_message.strip()
            if not effective_message and selected_option_id:
                raw_opts = snapshot.get("options") or []
                matched = next(
                    (
                        opt
                        for opt in raw_opts
                        if isinstance(opt, dict) and opt.get("option_id") == selected_option_id
                    ),
                    None,
                )
                effective_message = (
                    str(matched.get("label") or selected_option_id)
                    if matched is not None
                    else selected_option_id
                )
            if not effective_message and approve_gate is True:
                effective_message = "approve"
        if not effective_message:
            return "fenced", None
        initial_snap = self.store.get_run(run_id)
        initial_spec: GoalSpec | None = initial_snap.get("spec")
        initial_spec_hash = initial_spec.content_hash if initial_spec is not None else ""
        if (
            snapshot.get("gate") == "spec"
            and not accept_risk
            and approve_gate is True
            and effective_message.casefold() == "approve"
            and initial_spec is not None
            and initial_spec.unresolved_blockers()
        ):
            raise SpecBlockersUnresolvedError(
                f"Cannot confirm spec with unresolved blockers: "
                f"{', '.join(initial_spec.unresolved_blockers())}. "
                "Resolve them via clarify or explicitly pass accept_risk=True with a reason.",
                blockers=initial_spec.unresolved_blocker_items(),
            )
        effective_risk_reason = risk_reason.strip() or (
            ruling_message.strip()
            if accept_risk and ruling_message.strip().lower() != "approve"
            else ""
        )
        if accept_risk and not effective_risk_reason:
            effective_risk_reason = "用户一键确认按当前规格与默认假设推进"
        envelope = self.reply(
            run_id=run_id,
            message=effective_message,
            accept_risk=accept_risk,
            risk_reason=effective_risk_reason,
        )
        if (
            snapshot.get("gate") == "spec"
            and not accept_risk
            and envelope.status == SessionStatus.NEEDS_INPUT
            and envelope.unresolved_blockers
        ):
            latest_spec: GoalSpec | None = self.store.get_run(run_id).get("spec")
            if latest_spec is not None and (
                not initial_spec_hash or latest_spec.content_hash == initial_spec_hash
            ):
                raise SpecBlockersUnresolvedError(
                    envelope.message
                    or f"Cannot confirm spec with unresolved blockers: "
                    f"{', '.join(envelope.unresolved_blockers)}",
                    blockers=latest_spec.unresolved_blocker_items(),
                )
        return "applied", envelope

    def _apply_four_agent_spec_ruling(
        self,
        *,
        run_id: str,
        snapshot: Mapping[str, Any],
        ruling_message: str,
        approve_gate: bool | None,
        selected_option_id: str | None,
        fork_rulings: Mapping[str, str] | None,
        post_approve_action: PostApproveAction | None,
        accept_risk: bool = False,
        risk_reason: str = "",
    ) -> tuple[Literal["applied", "fenced"], SessionEnvelope | None]:
        """Handle one-card Stage 1 four-agent GoalSpec ruling, revision, or promotion."""
        effective_action: PostApproveAction
        if post_approve_action in ("handoff_hermes", "promote_design", "revise_only"):
            effective_action = post_approve_action
        elif selected_option_id in ("handoff_hermes", "promote_design", "revise_only"):
            effective_action = cast(PostApproveAction, selected_option_id)
        elif approve_gate is True:
            effective_action = "handoff_hermes"
        else:
            effective_action = "revise_only"

        snap = self.store.get_run(run_id)
        ws_mode = str(snap.get("workspace_mode") or "")
        ws_root = str(snap.get("workspace_root") or "").strip()
        if (
            effective_action in ("handoff_hermes", "promote_design")
            and ws_mode == "spec_only"
            and not ws_root
        ):
            return "fenced", None

        clean_forks: dict[str, str] = {}
        for k, v in (fork_rulings or {}).items():
            ck = str(k).strip()
            cv = str(v).strip()
            if not ck or not cv:
                continue
            if cv.lower().startswith("custom:") and not cv[7:].strip():
                continue
            clean_forks[ck] = cv
        raw_msg = ruling_message.strip()
        clean_msg = "" if raw_msg.lower() == "approve" else raw_msg

        if effective_action == "revise_only" and not clean_forks and not clean_msg:
            return "fenced", None

        gate_node = str(snapshot.get("node") or "gate_spec")
        initial_spec: GoalSpec | None = snap.get("spec")
        initial_spec_hash = initial_spec.content_hash if initial_spec is not None else ""

        if clean_forks or clean_msg:
            definition = self._workflow_for_run(run_id, snap)
            effective_def = self._effective_definition(definition)
            runtime = self._runtime(run_id, effective_def)
            stage = AlignStage(
                store=runtime.store,
                provider=runtime.provider,
                workspace_root=runtime.workspace_root,
                trace_dir=runtime.artifacts_root,
                execution_drivers=runtime.execution_drivers,
                driver_registry=runtime.driver_registry,
            )
            ruling_obj: dict[str, Any] = {}
            if clean_forks:
                # Map option_ids to structured {option_id, answer} when they match known forks.
                preview_raw = snapshot.get("spec_preview")
                fork_option_labels: dict[str, dict[str, str]] = {}
                if isinstance(preview_raw, Mapping):
                    for fork_item in preview_raw.get("decision_forks") or ():
                        if not isinstance(fork_item, Mapping):
                            continue
                        did = str(fork_item.get("decision_id") or "").strip()
                        if not did:
                            continue
                        opts_map: dict[str, str] = {}
                        for opt_item in fork_item.get("options") or ():
                            if isinstance(opt_item, Mapping):
                                oid = str(opt_item.get("option_id") or "").strip()
                                olabel = str(opt_item.get("label") or "").strip()
                                if oid and olabel:
                                    opts_map[oid] = olabel
                        if opts_map:
                            fork_option_labels[did] = opts_map
                formatted_rulings: dict[str, Any] = {}
                for did, val in clean_forks.items():
                    known_opts = fork_option_labels.get(did, {})
                    if val.lower().startswith("custom:"):
                        custom_text = val[7:].strip()
                        if custom_text:
                            formatted_rulings[did] = {
                                "option_id": "custom",
                                "answer": custom_text,
                            }
                    elif val in known_opts:
                        formatted_rulings[did] = {
                            "option_id": val,
                            "answer": known_opts[val],
                        }
                    else:
                        formatted_rulings[did] = {
                            "option_id": "custom",
                            "answer": val,
                        }
                ruling_obj["rulings"] = formatted_rulings
            if clean_msg:
                ruling_obj["note"] = clean_msg
                ruling_obj["user_followup"] = clean_msg
                if effective_action in ("handoff_hermes", "promote_design"):
                    ruling_obj["resolve_unselected_with_note"] = True
            try:
                stage.handle_four_agent_ask_and_repair(
                    run_id=run_id,
                    raw_goal=self._current_input(run_id, snap),
                    constraints=self._constraints(run_id),
                    workspace_mode=ws_mode or None,
                    target_id="human_rulings",
                    message=json.dumps(ruling_obj, ensure_ascii=False),
                    strict_canonical=_workflow_strict_canonical(effective_def),
                )
            except ConcurrencyConflictError:
                return "fenced", None
            except Exception as exc:  # noqa: BLE001 - emit refreshed card on repair/driver error
                err_msg = str(exc).strip() or type(exc).__name__
                envelope = self._emit_pause(
                    run_id,
                    PauseKind.APPROVAL,
                    node=gate_node,
                    gate="spec",
                    reason=err_msg,
                    message=err_msg,
                )
                return "applied", envelope

        if effective_action == "revise_only":
            envelope = self._emit_pause(
                run_id,
                PauseKind.APPROVAL,
                node=gate_node,
                gate="spec",
                reason="GoalSpec updated from four-agent ruling; awaiting user confirmation.",
            )
            return "applied", envelope

        latest_snap = self.store.get_run(run_id)
        latest_spec: GoalSpec | None = latest_snap.get("spec")
        if latest_spec is None:
            return "fenced", None

        remaining_blockers = list(latest_spec.unresolved_blockers())
        remaining_blocker_items = latest_spec.unresolved_blocker_items()
        effective_risk_reason = ""
        if remaining_blockers:
            blocker_ids = ", ".join(
                b.removeprefix("ambiguity:") for b in remaining_blockers
            )
            if accept_risk:
                effective_risk_reason = (
                    risk_reason.strip()
                    or clean_msg
                    or f"用户一键确认按当前规格与默认假设推进（跳过未决分歧：{blocker_ids}）"
                )
            elif not initial_spec_hash or latest_spec.content_hash == initial_spec_hash:
                raise SpecBlockersUnresolvedError(
                    f"仍有未裁决的阻断分歧（{blocker_ids}），请先补答或明确选择按当前规格与默认假设直接开跑。"
                    f" (unresolved blockers: {', '.join(remaining_blockers)})",
                    blockers=remaining_blocker_items,
                )
            else:
                envelope = self._emit_pause(
                    run_id,
                    PauseKind.APPROVAL,
                    node=gate_node,
                    gate="spec",
                    reason="GoalSpec updated with new pending decisions; awaiting user ruling.",
                )
                return "applied", envelope

        if effective_action == "handoff_hermes":
            envelope = self.reply(
                run_id=run_id,
                message="approve",
                accept_risk=accept_risk,
                risk_reason=effective_risk_reason,
            )
            if (
                envelope.status == SessionStatus.NEEDS_INPUT
                and envelope.unresolved_blockers
                and (not initial_spec_hash or latest_spec.content_hash == initial_spec_hash)
            ):
                refreshed_spec = self.store.get_run(run_id).get("spec")
                refreshed_items = (
                    refreshed_spec.unresolved_blocker_items()
                    if refreshed_spec is not None
                    else remaining_blocker_items
                )
                raise SpecBlockersUnresolvedError(
                    envelope.message
                    or f"Cannot confirm spec with unresolved blockers: "
                    f"{', '.join(envelope.unresolved_blockers)}",
                    blockers=refreshed_items,
                )
            return "applied", envelope

        # effective_action == "promote_design"
        try:
            self._approve_gate(
                run_id,
                "spec",
                expected_revision=int(latest_snap["state_revision"]),
                accept_risk=accept_risk,
                reason=effective_risk_reason,
            )
        except ConcurrencyConflictError:
            return "fenced", None
        except ValueError as exc:
            if not initial_spec_hash or latest_spec.content_hash == initial_spec_hash:
                raise
            envelope = self._emit_pause(
                run_id,
                PauseKind.APPROVAL,
                node=gate_node,
                gate="spec",
                reason=str(exc),
                message=str(exc),
            )
            return "applied", envelope

        approved_snap = self.store.get_run(run_id)
        approved_spec: GoalSpec | None = approved_snap.get("spec")
        latest_hash = (
            approved_spec.content_hash if approved_spec is not None else latest_spec.content_hash
        )
        try:
            self.control.promote_to_design(
                run_id,
                target_workflow="full_sdlc_tdd",
                operation_id=f"promote-design:{run_id}:{latest_hash}",
                expected_state_revision=int(approved_snap["state_revision"]),
                auto_advance=True,
                actor="zeus",
            )
        except ConcurrencyConflictError:
            return "fenced", None
        except ValueError as exc:
            envelope = self._emit_pause(
                run_id,
                PauseKind.APPROVAL,
                node=gate_node,
                gate="spec",
                reason=str(exc),
                message=str(exc),
            )
            return "applied", envelope

        promoted_def = load_workflow("full_sdlc_tdd")
        envelope = self._continue(run_id, promoted_def)
        return "applied", envelope


def _load_deliberation_align_summary_readonly(
    base_dir: Path,
    run_id: str,
) -> DeliberationSummary | None:
    """Load persisted Stage 1 deliberation-align.json in strict read-only mode."""
    for subdir in ("runs", "artifacts"):
        candidate = base_dir / subdir / run_id / "deliberation-align.json"
        if not candidate.is_file():
            continue
        try:
            return DeliberationSummary.model_validate_json(
                candidate.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None
    return None


def extract_run_four_agent_progress_readonly(
    db_path: Path,
    run_id: str,
) -> dict[str, Any] | None:
    """Strictly read-only projection of Stage 1 four-agent progress for active runs."""
    resolved = db_path.expanduser().resolve()
    if not resolved.is_file():
        return None
    try:
        conn = open_sqlite_readonly(resolved)
    except sqlite3.OperationalError:
        return None
    try:
        rows = conn.execute(
            """
            SELECT event_seq, event_id, run_id, stage, event_type, actor,
                   payload_json, state_revision, created_at
            FROM events
            WHERE run_id = ?
            ORDER BY event_seq ASC
            """,
            (run_id,),
        ).fetchall()
        events: list[RunEvent] = []
        for row in rows:
            raw_payload = json.loads(str(row["payload_json"] or "{}"))
            events.append(
                RunEvent(
                    event_seq=int(row["event_seq"]),
                    event_id=str(row["event_id"]),
                    run_id=str(row["run_id"]),
                    stage=str(row["stage"]),
                    event_type=str(row["event_type"]),
                    actor=str(row["actor"]),
                    payload=raw_payload if isinstance(raw_payload, dict) else {},
                    state_revision=int(row["state_revision"]),
                    created_at=row["created_at"],
                )
            )
    except (sqlite3.Error, ValueError):
        return None
    finally:
        conn.close()

    delib_summary = _load_deliberation_align_summary_readonly(resolved.parent, run_id)
    persisted = delib_summary.four_agent if delib_summary is not None else None
    progress = project_four_agent_progress(
        run_id=run_id,
        events=events,
        persisted=persisted,
    )
    return progress.model_dump(mode="json") if progress is not None else None


_COLD_RECONCILE_REASON = "service_restarted_without_live_executor"


def extract_run_pause_snapshot_readonly(
    db_path: Path,
    run_id: str,
) -> dict[str, Any] | None:
    """Strictly read-only pause snapshot extraction using SQLite mode=ro without WAL writes."""
    resolved = db_path.expanduser().resolve()
    if not resolved.is_file():
        return None
    try:
        conn = open_sqlite_readonly(resolved)
    except sqlite3.OperationalError:
        return None
    try:
        col_names = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(runs)").fetchall()
        }
        ws_mode_col = (
            "workspace_mode" if "workspace_mode" in col_names else "'brownfield' AS workspace_mode"
        )
        ws_root_col = (
            "workspace_root" if "workspace_root" in col_names else "NULL AS workspace_root"
        )
        reconcile_col = (
            "reconcile_reason" if "reconcile_reason" in col_names else "NULL AS reconcile_reason"
        )
        run_row = conn.execute(
            f"SELECT run_id, workflow_name, status, {ws_mode_col}, {ws_root_col}, "
            f"{reconcile_col}, spec_json, design_json, plan_json "
            "FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if run_row is None:
            return None
        raw_status = str(run_row["status"] or "").lower()
        if raw_status in ("completed", "cancelled", "failed"):
            return None
        if str(run_row["reconcile_reason"] or "").strip() == _COLD_RECONCILE_REASON:
            return None

        event_rows = conn.execute(
            "SELECT event_type, payload_json FROM events WHERE run_id = ? ORDER BY event_seq DESC",
            (run_id,),
        ).fetchall()
        pause_event_payload: dict[str, Any] | None = None
        for ev in event_rows:
            ev_type = str(ev["event_type"])
            if ev_type == "run.reconciled":
                if pause_event_payload is None:
                    loaded = json.loads(str(ev["payload_json"] or "{}"))
                    if (
                        isinstance(loaded, dict)
                        and str(loaded.get("reconcile_reason") or "").strip()
                        == _COLD_RECONCILE_REASON
                    ):
                        return None
                continue
            if ev_type == "session.paused":
                loaded = json.loads(str(ev["payload_json"] or "{}"))
                if isinstance(loaded, dict):
                    pause_event_payload = dict(loaded)
                break
            if ev_type in ("session.completed", "session.failed"):
                break
            if ev_type in ("graph.paused", "run.awaiting_human") and pause_event_payload is None:
                loaded = json.loads(str(ev["payload_json"] or "{}"))
                if isinstance(loaded, dict):
                    pause_event_payload = dict(loaded)

        if (
            raw_status not in ("awaiting_human", "paused", "blocked")
            and pause_event_payload is None
        ):
            return None

        spec: GoalSpec | None = (
            GoalSpec.model_validate_json(str(run_row["spec_json"]))
            if run_row["spec_json"]
            else None
        )
        design: DesignSpec | None = (
            DesignSpec.model_validate_json(str(run_row["design_json"]))
            if run_row["design_json"]
            else None
        )
        plan: TaskPlan | None = (
            TaskPlan.model_validate_json(str(run_row["plan_json"]))
            if run_row["plan_json"]
            else None
        )
        delib_summary = _load_deliberation_align_summary_readonly(resolved.parent, run_id)
        return _build_pause_snapshot_dict(
            run_id=run_id,
            workflow_name=str(run_row["workflow_name"] or ""),
            raw_status=raw_status,
            payload=pause_event_payload or {},
            spec=spec,
            design=design,
            plan=plan,
            workspace_mode=str(run_row["workspace_mode"] or "brownfield"),
            workspace_root=(
                str(run_row["workspace_root"]) if run_row["workspace_root"] is not None else None
            ),
            deliberation_summary=delib_summary,
        )
    except (sqlite3.Error, ValueError):
        return None
    finally:
        conn.close()


def _build_pause_snapshot_dict(
    *,
    run_id: str,
    workflow_name: str,
    raw_status: str,
    payload: dict[str, Any],
    spec: GoalSpec | None,
    design: DesignSpec | None,
    plan: TaskPlan | None,
    workspace_mode: str = "brownfield",
    workspace_root: str | None = None,
    deliberation_summary: DeliberationSummary | None = None,
) -> dict[str, Any]:
    pause_kind = str(payload.get("pause_kind") or "")
    gate = str(payload.get("gate")) if payload.get("gate") else None
    node = str(payload.get("node") or payload.get("paused_node") or "") or None
    if gate is None and node == "gate_spec":
        gate = "spec"
    elif gate is None and node == "gate_design":
        gate = "design"
    elif gate is None and node == "gate_plan":
        gate = "plan"
    if not pause_kind:
        pause_kind = "approval" if gate else ("blocked" if raw_status == "blocked" else "clarify")

    unresolved_blockers: list[str] = (
        [str(b) for b in payload.get("unresolved_blockers", []) if str(b).strip()]
        if isinstance(payload.get("unresolved_blockers"), list)
        else []
    )
    if not unresolved_blockers and spec is not None:
        unresolved_blockers = list(spec.unresolved_blockers())

    message = str(payload.get("message") or payload.get("reason") or "").strip()
    if not message:
        if unresolved_blockers:
            message = "; ".join(unresolved_blockers[:3])
        elif gate:
            message = f"Run {run_id} is paused at gate '{gate}' awaiting approval."
        else:
            message = f"Run {run_id} is paused ({pause_kind}) awaiting input."

    artifact_hash = ""
    if gate == "design" and design is not None:
        artifact_hash = design.content_hash
    elif gate == "plan" and plan is not None:
        artifact_hash = plan.content_hash
    elif spec is not None:
        artifact_hash = spec.content_hash
    if not artifact_hash:
        digest_src = f"{run_id}:{gate or ''}:{pause_kind}:{message}".encode()
        artifact_hash = hashlib.sha256(digest_src).hexdigest()[:16]

    raw_payload_error = str(payload.get("raw_error") or "").strip()
    is_four_agent_spec_gate = (
        gate == "spec"
        and spec is not None
        and not raw_payload_error
        and (
            (deliberation_summary is not None and deliberation_summary.four_agent is not None)
            or workflow_name == "spec_deliberate"
        )
    )
    if is_four_agent_spec_gate and spec is not None:
        spec_only_no_workspace = (
            workspace_mode == "spec_only" and not (workspace_root or "").strip()
        )
        can_handoff = not spec_only_no_workspace
        blocked_reason = (
            "当前运行处于 spec_only 且未绑定本地工作区，无法交接给 Hermes 编码或升级架构设计。"
            if spec_only_no_workspace
            else ""
        )
        preview = build_four_agent_spec_preview(
            run_id=run_id,
            goal_spec=spec,
            deliberation_summary=deliberation_summary,
            can_handoff_to_hermes=can_handoff,
            handoff_blocked_reason=blocked_reason,
        )
        pause_kind = FOUR_AGENT_SPEC_RULING_PAUSE_KIND
        four_agent_options = [
            SymmetricOption(
                option_id="handoff_hermes",
                label="确认验货单并开始实现",
                summary="冻结当前验货单并自动交由 Hermes 编排实现与独立验货",
                failure_cost="若仍有未澄清的关键需求边界，编码阶段可能返工",
            ).model_dump(mode="json"),
            SymmetricOption(
                option_id="promote_design",
                label="先出架构设计与任务拆解再编码",
                summary="批准当前验货单后先产出 DesignSpec 与 TaskPlan，再进入编码",
                failure_cost="多经 Design/Plan 审批门禁，交付周期与 Token 消耗更高",
            ).model_dump(mode="json"),
            SymmetricOption(
                option_id="revise_only",
                label="补充修改意见，再讨论一轮",
                summary="保留在需求对齐阶段，按你的意见更新验货单后再确认",
                failure_cost="推迟进入编码，多消耗一轮对齐调用",
            ).model_dump(mode="json"),
        ]
        recommended_id = "handoff_hermes" if can_handoff else "revise_only"
        goal_excerpt = preview.goal_summary.strip()[:180]
        is_revised_round = preview.round_index > 0 or preview.spec_version > 1
        if preview.decision_forks:
            if is_revised_round:
                four_agent_summary = (
                    f"已按你的意见更新验货单（v{preview.spec_version}，待裁决分歧 "
                    f"{len(preview.decision_forks)} 项），请审阅并确认下一步：{goal_excerpt}"
                )
            else:
                four_agent_summary = (
                    f"四体需求对齐已完成（待裁决分歧 {len(preview.decision_forks)} 项），"
                    f"请审阅验货单并选择下一步：{goal_excerpt}"
                )
        elif is_revised_round:
            four_agent_summary = (
                f"已按你的意见更新验货单（v{preview.spec_version}，当前无未决分歧），"
                f"确认即可开工：{goal_excerpt}"
            )
        else:
            four_agent_summary = (
                f"四体需求对齐已完成，请审阅验货单并确认下一步：{goal_excerpt}"
            )
        category, risk_tier = classify_escalation_risk_and_category(
            pause_kind=pause_kind,
            gate=gate,
            question_summary=four_agent_summary,
            raw_error="",
        )
        evidence_lines: list[str] = []
        if preview.executive_summary:
            evidence_lines.append(preview.executive_summary[:220])
        if preview.resolved_conflict_count:
            evidence_lines.append(f"已自动收敛分歧 {preview.resolved_conflict_count} 项")
        return {
            "run_id": run_id,
            "workflow_name": workflow_name,
            "status": raw_status,
            "pause_kind": pause_kind,
            "gate": gate,
            "node": node or "gate_spec",
            "artifact_hash": artifact_hash,
            "category": category,
            "risk_tier": risk_tier,
            "question_summary": four_agent_summary[:800],
            "raw_error": "",
            "recommended_option_id": recommended_id,
            "unresolved_blockers": unresolved_blockers,
            "options": four_agent_options,
            "spec_preview": preview.model_dump(mode="json"),
            "hermes_evidence": evidence_lines[:5],
            "known_limitations": (
                [blocked_reason] if blocked_reason else []
            ),
            "residual_risk": (
                f"存在 {len(preview.decision_forks)} 项待拍板需求分歧，确认前请一并裁决。"
                if preview.decision_forks
                else "验货单确认冻结后将进入下一阶段交付。"
            ),
        }

    options: list[dict[str, Any]] = []
    known_limitations: list[str] = []
    if spec is not None and spec.open_ambiguities:
        for amb in spec.open_ambiguities[:3]:
            if amb.options:
                for idx, opt_label in enumerate(amb.options[:3], start=1):
                    options.append(
                        SymmetricOption(
                            option_id=f"{amb.id}-opt{idx}",
                            label=str(opt_label),
                            summary=f"{amb.question} -> {opt_label}",
                            failure_cost=(
                                amb.impact
                                or "May diverge from unstated user preference; verify first."
                            ),
                        ).model_dump(mode="json")
                    )
            if amb.impact:
                known_limitations.append(amb.impact)

    fallback_source = raw_payload_error or message
    sanitized = build_deterministic_escalation_fallback(
        raw_text=fallback_source,
        pause_kind=pause_kind,
        gate=gate,
        run_id=run_id,
        existing_options=options,
    )
    final_raw_error = raw_payload_error or sanitized.raw_error
    final_summary = (
        sanitized.question_summary
        if (sanitized.used_fallback or bool(final_raw_error))
        else message[:800]
    )
    final_options = [opt.model_dump(mode="json") for opt in sanitized.options]

    category, risk_tier = classify_escalation_risk_and_category(
        pause_kind=pause_kind,
        gate=gate,
        question_summary=final_summary,
        raw_error=final_raw_error,
    )
    return {
        "run_id": run_id,
        "workflow_name": workflow_name,
        "status": raw_status,
        "pause_kind": pause_kind,
        "gate": gate,
        "node": node,
        "artifact_hash": artifact_hash,
        "category": category,
        "risk_tier": risk_tier,
        "question_summary": final_summary,
        "raw_error": final_raw_error,
        "recommended_option_id": sanitized.recommended_option_id,
        "unresolved_blockers": unresolved_blockers,
        "options": final_options,
        "hermes_evidence": list(sanitized.evidence_highlights),
        "known_limitations": known_limitations[:4],
        "residual_risk": (
            f"Unresolved blockers ({len(unresolved_blockers)}) may invalidate downstream work."
            if unresolved_blockers
            else (f"Gate '{gate}' awaits confirmation before proceeding." if gate else "")
        ),
    }


def extract_run_pause_snapshot(store: RunStore, run_id: str) -> dict[str, Any] | None:
    """Read-only extraction of a paused workflow run's escalation metadata and artifact hash."""
    try:
        snap = store.get_run(run_id)
        events = store.list_events(run_id)
    except NotFoundError:
        return None

    raw_status = str(snap.get("status") or "").lower()
    if store.get_run_reconcile_reason(run_id) == _COLD_RECONCILE_REASON:
        return None
    pause_event_payload: dict[str, Any] | None = None
    for event in reversed(events):
        if event.event_type == "run.reconciled":
            if (
                pause_event_payload is None
                and isinstance(event.payload, dict)
                and str(event.payload.get("reconcile_reason") or "").strip()
                == _COLD_RECONCILE_REASON
            ):
                return None
            continue
        if event.event_type == "session.paused":
            if isinstance(event.payload, dict):
                pause_event_payload = dict(event.payload)
            break
        if event.event_type in ("session.completed", "session.failed"):
            break
        if (
            event.event_type in ("graph.paused", "run.awaiting_human")
            and pause_event_payload is None
            and isinstance(event.payload, dict)
        ):
            pause_event_payload = dict(event.payload)

    if raw_status not in ("awaiting_human", "paused", "blocked") and pause_event_payload is None:
        return None
    if raw_status in ("completed", "cancelled", "failed"):
        return None

    delib_summary = _load_deliberation_align_summary_readonly(store.db_path.parent, run_id)
    return _build_pause_snapshot_dict(
        run_id=run_id,
        workflow_name=str(snap.get("workflow_name") or ""),
        raw_status=raw_status,
        payload=pause_event_payload or {},
        spec=snap.get("spec"),
        design=snap.get("design"),
        plan=snap.get("plan"),
        workspace_mode=str(snap.get("workspace_mode") or "brownfield"),
        workspace_root=(
            str(snap["workspace_root"]) if snap.get("workspace_root") is not None else None
        ),
        deliberation_summary=delib_summary,
    )


__all__ = [
    "SessionConfig",
    "SessionRunner",
    "extract_run_four_agent_progress_readonly",
    "extract_run_pause_snapshot",
    "extract_run_pause_snapshot_readonly",
    "plan_only_definition",
    "resolve_state_dir",
    "resolve_workspace_binding",
]

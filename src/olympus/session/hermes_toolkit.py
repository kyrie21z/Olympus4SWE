"""HermesToolkit: read-only workspace tools composed with deterministic control tools."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from olympus.core.contracts import (
    HermesDispatchedRun,
    HillclimbConfig,
)
from olympus.core.locale import normalize_locale
from olympus.core.store import ConcurrencyConflictError, NotFoundError, RunStore
from olympus.graph.loader import WorkflowDefinition, scope_entry_within_bounds
from olympus.providers.base import ToolSpec
from olympus.session.hermes_catalog import (
    _default_scope_enforcement,
    _default_task_type,
    _extract_receipt_evidence,
    _normalize_scope_paths,
    _validate_hillclimb_command_safety,
    _validate_hillclimb_workspace_paths,
    _workflow_dispatch_mode,
    _workflow_mutates_workspace,
    _workflow_requires_hillclimb_config,
    _workflow_requires_workspace,
    summarize_workflow_catalog,
)
from olympus.session.hermes_orchestrator_tools import _HermesOrchestratorToolsMixin
from olympus.session.hermes_prompts import (
    _ALLOWED_HERMES_TOOLS,
    _ORCHESTRATOR_CONTROL_TOOLS,
    _READ_ONLY_WORKSPACE_TOOLS,
    HermesDispatchRequest,
    HermesRunDispatcher,
    RunExecutionTracker,
    ScopeEnforcement,
    TaskTypeName,
    WorkspaceModeName,
    build_hermes_control_specs,
    build_hermes_orchestrator_specs,
)
from olympus.session.router import LEGACY_STATIC_WORKFLOWS
from olympus.session.worker_orchestrator import WorkerOrchestrator
from olympus.tools.aci import WorkspaceToolkit


class HermesToolkit(_HermesOrchestratorToolsMixin):
    """Read-only workspace tools composed with Hermes's 4 deterministic control tools."""

    def __init__(
        self,
        *,
        store: RunStore,
        catalog: Mapping[str, WorkflowDefinition],
        run_dispatcher: HermesRunDispatcher,
        workspace_root: Path | None = None,
        workspace_id: str | None = None,
        default_workspace_mode: WorkspaceModeName = "brownfield",
        default_base_ref: str | None = None,
        default_scope_paths: Sequence[str] = (),
        default_scope_enforcement: ScopeEnforcement | None = None,
        inherited_constraints: Sequence[str] = (),
        default_hillclimb_config: Mapping[str, Any] | None = None,
        max_dispatches_per_turn: int | None = None,
        require_explicit_hillclimb_config: bool = False,
        freshness_check: Callable[[], None] | None = None,
        turn_fence: tuple[str, int, int] | None = None,
        thread_id: str | None = None,
        delegation_id: str | None = None,
        execution_tracker: RunExecutionTracker | None = None,
        worker_orchestrator: WorkerOrchestrator | None = None,
        include_deprecated_workflows: bool | None = None,
        include_legacy_workflows: bool | None = None,
        explicit_opt_in_workflows: Collection[str] = (),
        locale: str | None = None,
    ) -> None:
        self.store = store
        self.locale = normalize_locale(locale)
        self.catalog = dict(catalog)
        self.run_dispatcher = run_dispatcher
        self.workspace_root = workspace_root.resolve() if workspace_root is not None else None
        self.workspace_id = workspace_id
        self.default_workspace_mode = default_workspace_mode
        self.default_base_ref = default_base_ref
        norm_default_scope, _ = _normalize_scope_paths(
            list(default_scope_paths) if default_scope_paths else None,
            workspace_root=self.workspace_root,
        )
        self.default_scope_paths = norm_default_scope
        self.default_scope_enforcement = default_scope_enforcement
        self.inherited_constraints = [
            str(item).strip() for item in inherited_constraints if str(item).strip()
        ]
        self.default_hillclimb_config = (
            dict(default_hillclimb_config) if default_hillclimb_config is not None else None
        )
        self.max_dispatches_per_turn = max_dispatches_per_turn
        self.require_explicit_hillclimb_config = require_explicit_hillclimb_config
        self._freshness_check = freshness_check
        self._turn_fence = turn_fence
        self.thread_id = thread_id
        self.delegation_id = (
            delegation_id.strip()
            if isinstance(delegation_id, str) and delegation_id.strip()
            else None
        )
        self._execution_tracker = execution_tracker
        self._worker_orchestrator = worker_orchestrator
        self._include_deprecated_workflows = (
            (worker_orchestrator is None)
            if include_deprecated_workflows is None
            else include_deprecated_workflows
        )
        self._include_legacy_workflows = (
            (worker_orchestrator is None or bool(include_deprecated_workflows))
            if include_legacy_workflows is None
            else include_legacy_workflows
        )
        self._explicit_opt_in_workflows: frozenset[str] = frozenset(
            str(x).strip() for x in explicit_opt_in_workflows if str(x).strip()
        )
        self._allowed_tools: frozenset[str] = (
            _ALLOWED_HERMES_TOOLS | _ORCHESTRATOR_CONTROL_TOOLS
            if worker_orchestrator is not None
            else _ALLOWED_HERMES_TOOLS
        )
        self._workspace_toolkit: WorkspaceToolkit | None = None
        if self.workspace_root is not None and self.workspace_root.exists():
            self._workspace_toolkit = WorkspaceToolkit(
                self.workspace_root,
                allowed_write_scope=(),
                read_only=True,
            )
        self.dispatched_runs: list[HermesDispatchedRun] = []
        self.dispatch_requests: list[HermesDispatchRequest] = []
        self.tool_trace: list[dict[str, Any]] = []
        self._last_passed_verification: dict[str, Any] | None = None
        self._control_specs = self._build_control_specs()

    def _build_control_specs(self) -> dict[str, ToolSpec]:
        specs = build_hermes_control_specs(include_orchestrator=False)
        if self._worker_orchestrator is not None:
            specs.update(self._build_orchestrator_specs())
        return specs

    def _build_orchestrator_specs(self) -> dict[str, ToolSpec]:
        return build_hermes_orchestrator_specs()

    def tool_specs(self) -> list[ToolSpec]:
        specs: list[ToolSpec] = []
        if self._workspace_toolkit is not None:
            for spec in self._workspace_toolkit.tool_specs():
                if spec.name in _READ_ONLY_WORKSPACE_TOOLS:
                    specs.append(spec)
        for name in sorted(self._control_specs):
            specs.append(self._control_specs[name])
        return specs

    def as_pre_tool_hook(self) -> Callable[[str, dict[str, Any]], tuple[bool, str]]:
        workspace_hook = (
            self._workspace_toolkit.as_pre_tool_hook()
            if self._workspace_toolkit is not None
            else None
        )
        root_resolved = self.workspace_root

        def _hook(tool_name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
            if tool_name not in self._allowed_tools:
                return (
                    False,
                    f"Hermes is strictly read-only and may not call '{tool_name}'. "
                    f"Allowed tools: {', '.join(sorted(self._allowed_tools))}.",
                )
            if tool_name in _READ_ONLY_WORKSPACE_TOOLS:
                if workspace_hook is None or root_resolved is None:
                    return False, "No workspace directory is bound for read-only inspection."
                raw_path = arguments.get("path")
                if raw_path is not None:
                    if not isinstance(raw_path, str) or not raw_path.strip():
                        return False, "path must be a non-empty absolute path inside workspace."
                    candidate = Path(raw_path)
                    if not candidate.is_absolute():
                        return (
                            False,
                            f"path '{raw_path}' must be an absolute path inside workspace.",
                        )
                    try:
                        resolved = candidate.resolve()
                        resolved.relative_to(root_resolved)
                    except ValueError:
                        return (
                            False,
                            f"path '{raw_path}' escapes workspace root '{root_resolved}'.",
                        )
                return workspace_hook(tool_name, arguments)
            return True, ""

        return _hook

    def _run_in_scope(self, run_record: Mapping[str, Any]) -> bool:
        if self.workspace_id is not None:
            run_ws_id = run_record.get("workspace_id")
            if run_ws_id is not None:
                return str(run_ws_id) == self.workspace_id
            if self.workspace_root is not None and run_record.get("workspace_root"):
                return Path(str(run_record["workspace_root"])).resolve() == self.workspace_root
            return False
        if self.workspace_root is not None:
            raw_root = run_record.get("workspace_root")
            if not raw_root:
                return False
            return Path(str(raw_root)).resolve() == self.workspace_root
        # Unbound Hermes thread may only view unbound runs, never leak bound repos.
        return run_record.get("workspace_id") is None and not run_record.get("workspace_root")

    def execute(self, name: str, arguments: dict[str, Any]) -> str:
        if name not in self._allowed_tools:
            output = (
                f"Error: Hermes is strictly read-only and cannot execute '{name}'. "
                f"Allowed tools: {', '.join(sorted(self._allowed_tools))}"
            )
            self._record_trace(name, arguments, ok=False, summary=output)
            return output

        if name in _READ_ONLY_WORKSPACE_TOOLS:
            if self._workspace_toolkit is None:
                output = "Error: no workspace directory is bound for read-only inspection."
                self._record_trace(name, arguments, ok=False, summary=output)
                return output
            output = self._workspace_toolkit.execute(name, arguments)
            self._record_trace(
                name,
                arguments,
                ok=not output.startswith("Error:"),
                summary=output[:240],
            )
            return output

        if name == "list_workflows":
            return self._exec_list_workflows(arguments)
        if name == "dispatch_run":
            return self._exec_dispatch_run(arguments)
        if name == "list_runs":
            return self._exec_list_runs(arguments)
        if name == "get_run_receipt":
            return self._exec_get_run_receipt(arguments)
        if name == "update_plan":
            return self._exec_update_plan(arguments)
        if name == "spawn_worker":
            return self._exec_spawn_worker(arguments)
        if name == "check_workers":
            return self._exec_check_workers(arguments)
        if name == "cancel_worker":
            return self._exec_cancel_worker(arguments)
        if name == "promote_worker_changes":
            return self._exec_promote_worker_changes(arguments)
        if name == "deliver_worker_branch":
            return self._exec_deliver_worker_branch(arguments)
        if name == "watch_pr_ci":
            return self._exec_watch_pr_ci(arguments)
        if name == "prepare_acceptance_spec":
            return self._exec_prepare_acceptance_spec(arguments)
        if name == "run_local_fast_checks":
            return self._exec_run_local_fast_checks(arguments)
        if name == "run_independent_verification":
            return self._exec_run_independent_verification(arguments)
        if name == "benchmark_guard_freeze":
            return self._exec_benchmark_guard_freeze(arguments)
        if name == "benchmark_guard_evaluate":
            return self._exec_benchmark_guard_evaluate(arguments)
        return f"Error: unknown tool '{name}'."

    def _record_trace(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        ok: bool,
        summary: str,
    ) -> None:
        compact_args: dict[str, Any] = {}
        for key, value in arguments.items():
            if isinstance(value, str) and len(value) > 200:
                compact_args[key] = value[:200] + "..."
            else:
                compact_args[key] = value
        self.tool_trace.append(
            {
                "tool": name,
                "ok": ok,
                "arguments": compact_args,
                "summary": summary[:300],
            }
        )

    @staticmethod
    def _check_json_schema_value(
        key: str, value: Any, prop_schema: Mapping[str, Any]
    ) -> str | None:
        expected_type = prop_schema.get("type")
        if expected_type == "string":
            if not isinstance(value, str):
                return f"argument '{key}' must be a string."
        elif expected_type == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                return f"argument '{key}' must be an integer."
            minimum = prop_schema.get("minimum")
            maximum = prop_schema.get("maximum")
            if isinstance(minimum, int) and value < minimum:
                return f"argument '{key}' must be >= {minimum}."
            if isinstance(maximum, int) and value > maximum:
                return f"argument '{key}' must be <= {maximum}."
        elif expected_type == "number":
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return f"argument '{key}' must be a number."
            minimum = prop_schema.get("minimum")
            maximum = prop_schema.get("maximum")
            if isinstance(minimum, (int, float)) and value < minimum:
                return f"argument '{key}' must be >= {minimum}."
            if isinstance(maximum, (int, float)) and value > maximum:
                return f"argument '{key}' must be <= {maximum}."
        elif expected_type == "boolean":
            if not isinstance(value, bool):
                return f"argument '{key}' must be a boolean."
        elif expected_type == "object":
            if not isinstance(value, Mapping):
                return f"argument '{key}' must be a JSON object."
        elif expected_type == "array":
            if not isinstance(value, list):
                return f"argument '{key}' must be a list."
            item_schema = prop_schema.get("items")
            if isinstance(item_schema, Mapping) and item_schema.get("type") == "string":
                for idx, item in enumerate(value):
                    if not isinstance(item, str):
                        return f"argument '{key}[{idx}]' must be a string."
        allowed_enum = prop_schema.get("enum")
        if isinstance(allowed_enum, list) and value not in allowed_enum:
            return f"argument '{key}' must be one of {allowed_enum}."
        return None

    def _validate_control_arguments(
        self, tool_name: str, arguments: Mapping[str, Any]
    ) -> str | None:
        spec = self._control_specs.get(tool_name)
        if spec is None:
            return f"unknown tool '{tool_name}'."
        if not isinstance(arguments, Mapping):
            return f"{tool_name} arguments must be a JSON object."
        props = spec.parameters.get("properties", {})
        allowed = set(props.keys())
        unexpected = sorted(str(key) for key in arguments if str(key) not in allowed)
        if unexpected:
            return (
                f"{tool_name} received unsupported argument(s): {', '.join(unexpected)}. "
                f"Allowed keys: {', '.join(sorted(allowed)) or '(none)'}."
            )
        for key, value in arguments.items():
            prop_schema = props.get(key)
            if isinstance(prop_schema, Mapping):
                type_err = self._check_json_schema_value(str(key), value, prop_schema)
                if type_err is not None:
                    return f"{tool_name} invalid argument: {type_err}"
        return None

    def _exec_list_workflows(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("list_workflows", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("list_workflows", arguments, ok=False, summary=err)
            return err
        workflows = summarize_workflow_catalog(
            self.catalog,
            include_deprecated=self._include_deprecated_workflows,
            include_legacy=self._include_legacy_workflows,
            explicit_opt_in=self._explicit_opt_in_workflows,
        )
        payload = {"workflows": workflows}
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        self._record_trace(
            "list_workflows",
            arguments,
            ok=True,
            summary=f"listed {len(workflows)} workflows",
        )
        return text

    def _exec_dispatch_run(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("dispatch_run", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err
        workflow_dispatches = [
            r for r in self.dispatched_runs if r.workflow_name != "hermes_orchestrator"
        ]
        if (
            self.max_dispatches_per_turn is not None
            and len(workflow_dispatches) >= self.max_dispatches_per_turn
        ):
            prior = workflow_dispatches[-1]
            err = (
                f"Error: dispatch limit ({self.max_dispatches_per_turn}) already reached for this "
                f"turn (dispatched {prior.workflow_name} -> {prior.run_id}). Summarize the "
                "dispatched run instead of dispatching again."
            )
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err

        workflow_name = str(arguments.get("workflow_name") or "").strip()
        visible_names = sorted(
            name
            for name, wf_def in self.catalog.items()
            if (self._include_deprecated_workflows or wf_def.family != "direct")
            and (
                self._include_legacy_workflows
                or name not in LEGACY_STATIC_WORKFLOWS
                or name in self._explicit_opt_in_workflows
            )
        )
        if workflow_name not in self.catalog:
            available = ", ".join(visible_names)
            err = (
                f"Error: unknown workflow '{workflow_name}'. "
                f"Choose one of: {available}"
            )
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err

        definition = self.catalog[workflow_name]
        if not self._include_deprecated_workflows and definition.family == "direct":
            available = ", ".join(visible_names)
            alternative = (
                "Use `spawn_worker` for local ops or narrow ad-hoc tasks, or choose a "
                f"specialized workflow from: {available}"
                if self._worker_orchestrator is not None
                else f"Choose a specialized workflow from: {available}"
            )
            err = (
                f"Error: workflow '{workflow_name}' is deprecated and disabled in this session "
                f"(include_deprecated_workflows=False). {alternative}"
            )
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err
        if (
            not self._include_legacy_workflows
            and workflow_name in LEGACY_STATIC_WORKFLOWS
            and workflow_name not in self._explicit_opt_in_workflows
        ):
            skill_hint = {
                "pstack_hillclimb": (
                    "pstack/hillclimb + benchmark_guard_freeze / spawn_worker / "
                    "promote_worker_changes / benchmark_guard_evaluate / "
                    "run_independent_verification"
                ),
                "pstack_bugfix": (
                    "pstack/bugfix + spawn_worker / promote_worker_changes / "
                    "run_independent_verification"
                ),
                "pstack_arena": (
                    "pstack/arena + parallel spawn_worker / pstack/interrogate / "
                    "run_independent_verification"
                ),
            }.get(
                workflow_name,
                "pstack/craft + prepare_acceptance_spec / spawn_worker / "
                "promote_worker_changes / run_independent_verification",
            )
            err = (
                f"Error: legacy static workflow '{workflow_name}' is opt-in only under "
                f"Rail->Fence default routing. Execute directly using {skill_hint} "
                f"(or explicitly name '{workflow_name}' in the user request to opt in)."
            )
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err
        title = str(arguments.get("title") or "").strip()
        raw_input = str(arguments.get("raw_input") or "").strip()
        if not title or not raw_input:
            err = "Error: dispatch_run requires non-empty 'title' and 'raw_input'."
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err

        # Caller-authorized spec_only / unbound workspace restrictions cannot be relaxed by LLM.
        caller_spec_only = self.default_workspace_mode == "spec_only" or self.workspace_root is None
        raw_mode = arguments.get("workspace_mode")
        workspace_mode: WorkspaceModeName
        if caller_spec_only:
            workspace_mode = "spec_only"
        elif raw_mode in ("brownfield", "greenfield", "spec_only"):
            workspace_mode = raw_mode
        else:
            workspace_mode = self.default_workspace_mode

        mutates = _workflow_mutates_workspace(definition)
        requires_ws = _workflow_requires_workspace(definition)
        if workspace_mode == "spec_only" and mutates:
            err = (
                f"Error: workflow '{workflow_name}' mutates the workspace and cannot run in "
                "spec_only mode. Use 'product_blueprint' for spec-only work or ask the user to "
                "bind an editable workspace."
            )
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err
        if self.workspace_root is None and requires_ws:
            err = (
                f"Error: workflow '{workflow_name}' requires a bound workspace directory. "
                "Use 'product_blueprint' for unbound spec-only work or ask the user for a path."
            )
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err

        scope_paths, scope_err = _normalize_scope_paths(
            arguments.get("scope_paths"),
            workspace_root=self.workspace_root,
        )
        if scope_err is not None:
            err = f"Error: {scope_err}"
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err

        workflow_default_enforcement = _default_scope_enforcement(definition)
        raw_enforcement = arguments.get("scope_enforcement")
        if raw_enforcement is not None and raw_enforcement not in ("advisory", "strict"):
            err = "Error: scope_enforcement must be 'advisory' or 'strict'."
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err
        if self.default_scope_enforcement == "strict" or workflow_default_enforcement == "strict":
            scope_enforcement: ScopeEnforcement = "strict"
        elif raw_enforcement in ("advisory", "strict"):
            scope_enforcement = raw_enforcement
        else:
            scope_enforcement = self.default_scope_enforcement or workflow_default_enforcement

        caller_locked_scope = (
            list(self.default_scope_paths)
            if self.default_scope_enforcement == "strict" and self.default_scope_paths
            else []
        )
        if caller_locked_scope:
            if not scope_paths:
                scope_paths = list(caller_locked_scope)
            else:
                escaped = [
                    p
                    for p in scope_paths
                    if not scope_entry_within_bounds(p, caller_locked_scope)
                ]
                if escaped:
                    err = (
                        f"Error: scope_paths {escaped} escapes caller-locked strict scope "
                        f"{caller_locked_scope}."
                    )
                    self._record_trace("dispatch_run", arguments, ok=False, summary=err)
                    return err

        raw_constraints = arguments.get("constraints")
        merged_constraints: list[str] = list(self.inherited_constraints)
        if isinstance(raw_constraints, list):
            for item in raw_constraints:
                cleaned = str(item).strip()
                if cleaned and cleaned not in merged_constraints:
                    merged_constraints.append(cleaned)

        raw_task_type = arguments.get("task_type")
        task_type: TaskTypeName = (
            raw_task_type
            if raw_task_type in ("feature", "fix", "refactor", "blueprint")
            else _default_task_type(definition)
        )

        raw_base_ref = arguments.get("base_ref")
        base_ref = (
            self.default_base_ref
            if self.default_base_ref is not None
            else (
                str(raw_base_ref).strip()
                if isinstance(raw_base_ref, str) and raw_base_ref.strip()
                else None
            )
        )

        # Caller-authorized hillclimb_config always takes precedence over model proposals.
        validated_hc: dict[str, Any] | None = None
        if _workflow_requires_hillclimb_config(definition):
            if self.default_hillclimb_config is not None:
                source_hc: Any = self.default_hillclimb_config
            elif self.require_explicit_hillclimb_config:
                err = (
                    "Error: workflow 'pstack_hillclimb' requires an explicit caller-confirmed "
                    "'hillclimb_config'. Ask the user to supply/confirm frozen_harness_paths, "
                    "metric_command, metric_regex, direction, and write_scope, or dispatch "
                    "'pstack_craft' instead."
                )
                self._record_trace("dispatch_run", arguments, ok=False, summary=err)
                return err
            else:
                source_hc = arguments.get("hillclimb_config")

            if not isinstance(source_hc, Mapping) or not source_hc:
                err = (
                    "Error: workflow 'pstack_hillclimb' requires a valid 'hillclimb_config' "
                    "object with frozen_harness_paths (list[str]), metric_command (str), "
                    "metric_regex (str), direction ('minimize'|'maximize'), and write_scope "
                    "(list[str], disjoint from frozen_harness_paths). Ask the user for these "
                    "benchmark details or dispatch 'pstack_craft' instead."
                )
                self._record_trace("dispatch_run", arguments, ok=False, summary=err)
                return err
            try:
                validated = HillclimbConfig.model_validate(dict(source_hc))
            except ValidationError as exc:
                err = (
                    f"Error: invalid hillclimb_config for 'pstack_hillclimb': {exc}. "
                    "Fix the configuration with user-provided values or dispatch 'pstack_craft'."
                )
                self._record_trace("dispatch_run", arguments, ok=False, summary=err)
                return err
            if self.default_hillclimb_config is None:
                path_err = _validate_hillclimb_workspace_paths(
                    validated,
                    workspace_root=self.workspace_root,
                )
                if path_err is not None:
                    err = f"Error: {path_err}"
                    self._record_trace("dispatch_run", arguments, ok=False, summary=err)
                    return err
                cmd_err = _validate_hillclimb_command_safety(validated.metric_command)
                if cmd_err is not None:
                    err = f"Error: {cmd_err}"
                    self._record_trace("dispatch_run", arguments, ok=False, summary=err)
                    return err
            validated_hc = validated.model_dump(mode="json")
        elif self.default_hillclimb_config is not None:
            validated_hc = HillclimbConfig.model_validate(
                dict(self.default_hillclimb_config)
            ).model_dump(mode="json")
        else:
            raw_hc = arguments.get("hillclimb_config")
            if isinstance(raw_hc, Mapping) and raw_hc:
                try:
                    parsed_hc = HillclimbConfig.model_validate(dict(raw_hc))
                except ValidationError as exc:
                    err = f"Error: invalid hillclimb_config: {exc}"
                    self._record_trace("dispatch_run", arguments, ok=False, summary=err)
                    return err
                cmd_err = _validate_hillclimb_command_safety(parsed_hc.metric_command)
                if cmd_err is not None:
                    err = f"Error: {cmd_err}"
                    self._record_trace("dispatch_run", arguments, ok=False, summary=err)
                    return err
                validated_hc = parsed_hc.model_dump(mode="json")

        if validated_hc is not None:
            hc_scope = list(validated_hc.get("write_scope") or [])
            strict_bound = caller_locked_scope or (
                scope_paths if scope_enforcement == "strict" and scope_paths else []
            )
            if strict_bound and self.default_hillclimb_config is None:
                escaped_hc = [
                    p for p in hc_scope if not scope_entry_within_bounds(p, strict_bound)
                ]
                if escaped_hc:
                    err = (
                        f"Error: hillclimb_config.write_scope {escaped_hc} escapes strict "
                        f"authorized scope_paths {strict_bound}."
                    )
                    self._record_trace("dispatch_run", arguments, ok=False, summary=err)
                    return err

        request = HermesDispatchRequest(
            workflow_name=definition.name,
            title=title,
            raw_input=raw_input,
            scope_paths=scope_paths,
            scope_enforcement=scope_enforcement,
            constraints=merged_constraints,
            workspace_mode=workspace_mode,
            task_type=task_type,
            base_ref=base_ref,
            hillclimb_config=validated_hc,
            rationale=str(arguments.get("rationale") or "").strip(),
            workflow_family=definition.family,
            dispatch_mode=_workflow_dispatch_mode(definition),
            turn_fence=self._turn_fence,
        )
        if self._freshness_check is not None:
            self._freshness_check()
        try:
            dispatched = self.run_dispatcher(request)
        except ConcurrencyConflictError:
            raise
        except Exception as exc:  # noqa: BLE001 - surface dispatcher error cleanly to model
            err = f"Error: failed to dispatch '{definition.name}': {exc}"
            self._record_trace("dispatch_run", arguments, ok=False, summary=err)
            return err

        self.dispatch_requests.append(request)
        self.dispatched_runs.append(dispatched)
        payload = {
            "ok": True,
            **dispatched.model_dump(mode="json"),
        }
        self._record_trace(
            "dispatch_run",
            arguments,
            ok=True,
            summary=f"dispatched {dispatched.workflow_name} -> {dispatched.run_id}",
        )
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def _thread_dispatched_run_ids(self) -> list[str]:
        run_ids: list[str] = []
        seen: set[str] = set()
        if self.thread_id is not None:
            for msg in self.store.list_hermes_messages(self.thread_id):
                for run in msg.dispatched_runs:
                    if run.run_id and run.run_id not in seen:
                        seen.add(run.run_id)
                        run_ids.append(run.run_id)
        for run in self.dispatched_runs:
            if run.run_id and run.run_id not in seen:
                seen.add(run.run_id)
                run_ids.append(run.run_id)
        return run_ids

    def _build_single_receipt(self, run_id: str) -> tuple[dict[str, Any] | None, str | None]:
        try:
            snap = self.store.get_run(run_id)
        except NotFoundError:
            return None, f"run '{run_id}' not found."
        if not self._run_in_scope(snap):
            return None, f"run '{run_id}' is outside this Hermes thread's workspace."

        events = self.store.list_events(run_id)
        recent_events = [
            {
                "seq": ev.event_seq,
                "stage": ev.stage,
                "event_type": ev.event_type,
                "actor": ev.actor,
            }
            for ev in events[-10:]
        ]
        spec = snap.get("spec")
        blockers = spec.unresolved_blockers() if spec is not None else []
        evidence = _extract_receipt_evidence(snap, events)
        live_state: Mapping[str, Any] | None = (
            self._execution_tracker.get_state(run_id)
            if self._execution_tracker is not None
            else None
        )
        receipt: dict[str, Any] = {
            "run_id": snap["run_id"],
            "title": snap["title"],
            "workflow_name": snap["workflow_name"],
            "status": snap["status"].value,
            "workspace_mode": snap.get("workspace_mode"),
            "task_type": snap.get("task_type"),
            "scope_paths": list(snap.get("scope_paths") or []),
            "unresolved_blockers": blockers[:10],
            "pending_gates": evidence["pending_gates"],
            "latest_pause": evidence["latest_pause"],
            "changed_files": evidence["changed_files"],
            "verification_summary": evidence["verification_summary"],
            "token_usage": evidence["token_usage"],
            "event_count": len(events),
            "recent_events": recent_events,
        }
        if live_state is not None:
            receipt["live_execution"] = dict(live_state)
        return receipt, None

    def _exec_list_runs(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("list_runs", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("list_runs", arguments, ok=False, summary=err)
            return err
        raw_limit = arguments.get("limit", 10)
        limit = (
            max(1, min(50, int(raw_limit)))
            if isinstance(raw_limit, int) and not isinstance(raw_limit, bool)
            else 10
        )
        thread_only = bool(arguments.get("thread_only", False))
        thread_run_ids = set(self._thread_dispatched_run_ids()) if thread_only else None
        runs = self.store.list_runs(
            limit=max(limit, 50) if thread_only else limit,
            workspace_id=self.workspace_id,
            workspace_root=(self.workspace_root if self.workspace_id is None else None),
            unbound_only=(self.workspace_id is None and self.workspace_root is None),
        )
        compact: list[dict[str, Any]] = []
        for r in runs:
            if thread_run_ids is not None and r["run_id"] not in thread_run_ids:
                continue
            entry: dict[str, Any] = {
                "run_id": r["run_id"],
                "title": r["title"],
                "workflow_name": r["workflow_name"],
                "status": r["status"],
                "task_type": r.get("task_type"),
                "updated_at": r.get("updated_at"),
            }
            if self._execution_tracker is not None:
                live = self._execution_tracker.get_state(r["run_id"])
                if live is not None:
                    entry["live_state"] = live.get("state")
            compact.append(entry)
            if len(compact) >= limit:
                break
        self._record_trace(
            "list_runs",
            arguments,
            ok=True,
            summary=f"listed {len(compact)} runs",
        )
        return json.dumps({"runs": compact}, ensure_ascii=False, indent=2)

    def _exec_get_run_receipt(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("get_run_receipt", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("get_run_receipt", arguments, ok=False, summary=err)
            return err

        raw_run_id = str(arguments.get("run_id") or "").strip()
        raw_run_ids = arguments.get("run_ids")
        thread_only = bool(arguments.get("thread_only", False))
        raw_limit = arguments.get("limit")
        receipt_limit = (
            max(1, min(200, int(raw_limit)))
            if isinstance(raw_limit, int) and not isinstance(raw_limit, bool)
            else 50
        )

        # Backward-compatible single run lookup
        if raw_run_id and raw_run_ids is None and not thread_only:
            receipt, rec_err = self._build_single_receipt(raw_run_id)
            if rec_err is not None or receipt is None:
                err = f"Error: {rec_err}"
                self._record_trace("get_run_receipt", arguments, ok=False, summary=err)
                return err
            self._record_trace(
                "get_run_receipt",
                arguments,
                ok=True,
                summary=f"read receipt for {raw_run_id} ({receipt['status']})",
            )
            return json.dumps(receipt, ensure_ascii=False, indent=2)

        target_ids: list[str] = []
        seen_ids: set[str] = set()
        if raw_run_id:
            seen_ids.add(raw_run_id)
            target_ids.append(raw_run_id)
        if raw_run_ids is not None:
            if not isinstance(raw_run_ids, list):
                err = "Error: run_ids must be a list of run ID strings."
                self._record_trace("get_run_receipt", arguments, ok=False, summary=err)
                return err
            for item in raw_run_ids:
                cleaned = str(item).strip()
                if cleaned and cleaned not in seen_ids:
                    seen_ids.add(cleaned)
                    target_ids.append(cleaned)
        if thread_only:
            # Order newest-first so recent dispatches are never silently dropped behind old runs.
            for tid_run in reversed(self._thread_dispatched_run_ids()):
                if tid_run not in seen_ids:
                    seen_ids.add(tid_run)
                    target_ids.append(tid_run)

        if not target_ids and not thread_only:
            err = (
                "Error: get_run_receipt requires 'run_id', 'run_ids', or 'thread_only=true'."
            )
            self._record_trace("get_run_receipt", arguments, ok=False, summary=err)
            return err

        receipts: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        by_status: dict[str, int] = {}
        active_run_ids: list[str] = []
        awaiting_human_run_ids: list[str] = []
        completed_run_ids: list[str] = []
        failed_run_ids: list[str] = []
        total_matching = len(target_ids)
        for rid in target_ids:
            rec, rec_err = self._build_single_receipt(rid)
            if rec_err is not None or rec is None:
                errors[rid] = rec_err or "unknown error"
                continue
            status_val = str(rec["status"])
            by_status[status_val] = by_status.get(status_val, 0) + 1
            live_status = (
                str(rec["live_execution"].get("state"))
                if isinstance(rec.get("live_execution"), Mapping)
                else None
            )
            if live_status in ("queued", "running") or status_val in ("running", "created"):
                active_run_ids.append(rid)
            elif status_val == "awaiting_human":
                awaiting_human_run_ids.append(rid)
            elif status_val == "completed":
                completed_run_ids.append(rid)
            elif status_val in ("failed", "cancelled", "halted"):
                failed_run_ids.append(rid)
            if len(receipts) < receipt_limit:
                receipts.append(rec)

        aggregate = {
            "summary": {
                "total": sum(by_status.values()),
                "total_matching": total_matching,
                "returned": len(receipts),
                "limit": receipt_limit,
                "truncated": len(receipts) < sum(by_status.values()),
                "by_status": by_status,
                "active_run_ids": active_run_ids,
                "awaiting_human_run_ids": awaiting_human_run_ids,
                "completed_run_ids": completed_run_ids,
                "failed_run_ids": failed_run_ids,
            },
            "receipts": receipts,
            "errors": errors,
        }
        self._record_trace(
            "get_run_receipt",
            arguments,
            ok=True,
            summary=(
                f"aggregated {sum(by_status.values())} runs "
                f"(returned {len(receipts)}, {len(errors)} errors)"
            ),
        )
        return json.dumps(aggregate, ensure_ascii=False, indent=2)

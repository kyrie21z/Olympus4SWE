"""Hermes: workspace-scoped, read-only Project Chief-of-Staff intake agent and router.

Hermes mirrors the T3 Chief-of-Staff workflow natively inside Olympus4SWE:
- Strictly read-only workspace inspection (``write_scope=[]``, zero write/bash tools)
- Dynamic manifest discovery over builtin and custom YAML workflows
- Deterministic control-plane boundary on ``dispatch_run`` (workflow registry,
  reachable-node capability checks, caller-locked ``spec_only`` & ``HillclimbConfig``
  authority, and symlink-safe ``scope_paths`` validation)
- Workspace-scoped persistent threads and messages stored in ``RunStore`` with
  generation-fenced turn commits for CLI, headless sessions, evals, and Phase 2 Web UI
"""

from __future__ import annotations

import time as time

from olympus.core.contracts import HermesTurnResult as HermesTurnResult
from olympus.session.hermes_catalog import (
    _FORBIDDEN_HILLCLIMB_BINARIES as _FORBIDDEN_HILLCLIMB_BINARIES,
)
from olympus.session.hermes_catalog import (
    _MUTATING_NODE_TYPES as _MUTATING_NODE_TYPES,
)
from olympus.session.hermes_catalog import (
    _MUTATING_STOP_AFTERS as _MUTATING_STOP_AFTERS,
)
from olympus.session.hermes_catalog import (
    _SHELL_METACHAR_RE as _SHELL_METACHAR_RE,
)
from olympus.session.hermes_catalog import (
    _STRICT_SCOPE_WORKFLOWS as _STRICT_SCOPE_WORKFLOWS,
)
from olympus.session.hermes_catalog import (
    _WORKSPACE_NODE_TYPES as _WORKSPACE_NODE_TYPES,
)
from olympus.session.hermes_catalog import (
    _default_scope_enforcement as _default_scope_enforcement,
)
from olympus.session.hermes_catalog import (
    _default_task_type as _default_task_type,
)
from olympus.session.hermes_catalog import (
    _extract_receipt_evidence as _extract_receipt_evidence,
)
from olympus.session.hermes_catalog import (
    _normalize_scope_paths as _normalize_scope_paths,
)
from olympus.session.hermes_catalog import (
    _normalize_single_repo_path as _normalize_single_repo_path,
)
from olympus.session.hermes_catalog import (
    _reachable_nodes as _reachable_nodes,
)
from olympus.session.hermes_catalog import (
    _validate_hillclimb_command_safety as _validate_hillclimb_command_safety,
)
from olympus.session.hermes_catalog import (
    _validate_hillclimb_workspace_paths as _validate_hillclimb_workspace_paths,
)
from olympus.session.hermes_catalog import (
    _workflow_cost_tier as _workflow_cost_tier,
)
from olympus.session.hermes_catalog import (
    _workflow_dispatch_mode as _workflow_dispatch_mode,
)
from olympus.session.hermes_catalog import (
    _workflow_mutates_workspace as _workflow_mutates_workspace,
)
from olympus.session.hermes_catalog import (
    _workflow_requires_hillclimb_config as _workflow_requires_hillclimb_config,
)
from olympus.session.hermes_catalog import (
    _workflow_requires_workspace as _workflow_requires_workspace,
)
from olympus.session.hermes_catalog import (
    load_workflow_catalog as load_workflow_catalog,
)
from olympus.session.hermes_catalog import (
    resolve_hermes_context_snippets as resolve_hermes_context_snippets,
)
from olympus.session.hermes_catalog import (
    resolve_hermes_memory_lessons as resolve_hermes_memory_lessons,
)
from olympus.session.hermes_catalog import (
    resolve_hermes_nyx_skills_dir as resolve_hermes_nyx_skills_dir,
)
from olympus.session.hermes_catalog import (
    summarize_workflow_catalog as summarize_workflow_catalog,
)
from olympus.session.hermes_escalation import (
    _looks_like_decision_question as _looks_like_decision_question,
)
from olympus.session.hermes_escalation import (
    _parse_json_object_from_text as _parse_json_object_from_text,
)
from olympus.session.hermes_escalation import (
    _parse_structured_escalation_marker as _parse_structured_escalation_marker,
)
from olympus.session.hermes_escalation import (
    extract_hermes_escalation_draft as extract_hermes_escalation_draft,
)
from olympus.session.hermes_escalation import (
    summarize_escalation_with_hermes as summarize_escalation_with_hermes,
)
from olympus.session.hermes_orchestrator_tools import (
    _SPAWN_WORKER_IGNORED_LLM_KEYS as _SPAWN_WORKER_IGNORED_LLM_KEYS,
)
from olympus.session.hermes_prompts import (
    _ACTIVE_HERMES_DELEGATION_ID as _ACTIVE_HERMES_DELEGATION_ID,
)
from olympus.session.hermes_prompts import (
    _ALLOWED_HERMES_TOOLS as _ALLOWED_HERMES_TOOLS,
)
from olympus.session.hermes_prompts import (
    _COLD_RECONCILE_REASON as _COLD_RECONCILE_REASON,
)
from olympus.session.hermes_prompts import (
    _HERMES_CONTROL_TOOLS as _HERMES_CONTROL_TOOLS,
)
from olympus.session.hermes_prompts import (
    _HERMES_LEGACY_DIRECT_AGENT_BULLET as _HERMES_LEGACY_DIRECT_AGENT_BULLET,
)
from olympus.session.hermes_prompts import (
    _HERMES_NATIVE_MCP_ADDENDUM as _HERMES_NATIVE_MCP_ADDENDUM,
)
from olympus.session.hermes_prompts import (
    _HERMES_ORCHESTRATOR_DIRECT_AGENT_COMPAT as _HERMES_ORCHESTRATOR_DIRECT_AGENT_COMPAT,
)
from olympus.session.hermes_prompts import (
    _HERMES_ORCHESTRATOR_DIRECT_AGENT_DISABLED as _HERMES_ORCHESTRATOR_DIRECT_AGENT_DISABLED,
)
from olympus.session.hermes_prompts import (
    _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM as _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM,
)
from olympus.session.hermes_prompts import (
    _HERMES_SYSTEM_PROMPT as _HERMES_SYSTEM_PROMPT,
)
from olympus.session.hermes_prompts import (
    _HERMES_SYSTEM_PROMPT_HEAD as _HERMES_SYSTEM_PROMPT_HEAD,
)
from olympus.session.hermes_prompts import (
    _HERMES_SYSTEM_PROMPT_TAIL as _HERMES_SYSTEM_PROMPT_TAIL,
)
from olympus.session.hermes_prompts import (
    _ORCHESTRATOR_CONTROL_TOOLS as _ORCHESTRATOR_CONTROL_TOOLS,
)
from olympus.session.hermes_prompts import (
    _READ_ONLY_WORKSPACE_TOOLS as _READ_ONLY_WORKSPACE_TOOLS,
)
from olympus.session.hermes_prompts import (
    HermesConfig as HermesConfig,
)
from olympus.session.hermes_prompts import (
    HermesDispatchRequest as HermesDispatchRequest,
)
from olympus.session.hermes_prompts import (
    HermesRunDispatcher as HermesRunDispatcher,
)
from olympus.session.hermes_prompts import (
    RunExecutionTracker as RunExecutionTracker,
)
from olympus.session.hermes_prompts import (
    ScopeEnforcement as ScopeEnforcement,
)
from olympus.session.hermes_prompts import (
    TaskTypeName as TaskTypeName,
)
from olympus.session.hermes_prompts import (
    WorkspaceModeName as WorkspaceModeName,
)
from olympus.session.hermes_prompts import (
    _compact_workflow_description as _compact_workflow_description,
)
from olympus.session.hermes_prompts import (
    _render_hermes_orchestrator_addendum as _render_hermes_orchestrator_addendum,
)
from olympus.session.hermes_prompts import (
    _render_hermes_system_prompt as _render_hermes_system_prompt,
)
from olympus.session.hermes_prompts import (
    active_delegation_scope as active_delegation_scope,
)
from olympus.session.hermes_prompts import (
    build_hermes_control_specs as build_hermes_control_specs,
)
from olympus.session.hermes_prompts import (
    build_hermes_orchestrator_specs as build_hermes_orchestrator_specs,
)
from olympus.session.hermes_runtime import (
    _ACCEPTED_SPEC_HANDOFF_PREFIX as _ACCEPTED_SPEC_HANDOFF_PREFIX,
)
from olympus.session.hermes_runtime import (
    _ACTION_HERMES_TOOLS as _ACTION_HERMES_TOOLS,
)
from olympus.session.hermes_runtime import (
    _HANDOFF_KEY_LINE_RE as _HANDOFF_KEY_LINE_RE,
)
from olympus.session.hermes_runtime import (
    _HERMES_CANCELLED_STOP_REASONS as _HERMES_CANCELLED_STOP_REASONS,
)
from olympus.session.hermes_runtime import (
    _HERMES_SESSION_META_FILE as _HERMES_SESSION_META_FILE,
)
from olympus.session.hermes_runtime import (
    _NEGATION_CLAUSE_RE as _NEGATION_CLAUSE_RE,
)
from olympus.session.hermes_runtime import (
    _PERMANENT_HTTP_CODE_RE as _PERMANENT_HTTP_CODE_RE,
)
from olympus.session.hermes_runtime import (
    _PERMANENT_PROVIDER_ERROR_MARKERS as _PERMANENT_PROVIDER_ERROR_MARKERS,
)
from olympus.session.hermes_runtime import (
    _SIDE_EFFECT_HERMES_TOOLS as _SIDE_EFFECT_HERMES_TOOLS,
)
from olympus.session.hermes_runtime import (
    _STATUS_RECEIPT_HERMES_TOOLS as _STATUS_RECEIPT_HERMES_TOOLS,
)
from olympus.session.hermes_runtime import (
    _TRANSIENT_EOF_RE as _TRANSIENT_EOF_RE,
)
from olympus.session.hermes_runtime import (
    _TRANSIENT_HTTP_CODE_RE as _TRANSIENT_HTTP_CODE_RE,
)
from olympus.session.hermes_runtime import (
    _TRANSIENT_HTTP_STATUS_CODES as _TRANSIENT_HTTP_STATUS_CODES,
)
from olympus.session.hermes_runtime import (
    _TRANSIENT_PROVIDER_ERROR_MARKERS as _TRANSIENT_PROVIDER_ERROR_MARKERS,
)
from olympus.session.hermes_runtime import (
    _UNVERIFIED_CLAIM_PATTERNS as _UNVERIFIED_CLAIM_PATTERNS,
)
from olympus.session.hermes_runtime import (
    _clause_around as _clause_around,
)
from olympus.session.hermes_runtime import (
    _detect_unverified_action_claims as _detect_unverified_action_claims,
)
from olympus.session.hermes_runtime import (
    _driver_accepts_on_handle as _driver_accepts_on_handle,
)
from olympus.session.hermes_runtime import (
    _extract_accepted_spec_handoff_key as _extract_accepted_spec_handoff_key,
)
from olympus.session.hermes_runtime import (
    _HermesRouterOutcome as _HermesRouterOutcome,
)
from olympus.session.hermes_runtime import (
    _is_permanent_provider_failure as _is_permanent_provider_failure,
)
from olympus.session.hermes_runtime import (
    _is_transient_provider_error as _is_transient_provider_error,
)
from olympus.session.hermes_runtime import (
    _is_transient_stop_reason as _is_transient_stop_reason,
)
from olympus.session.hermes_runtime import (
    _is_transient_timeout as _is_transient_timeout,
)
from olympus.session.hermes_runtime import (
    _PreFailedPrimaryDriver as _PreFailedPrimaryDriver,
)
from olympus.session.hermes_runtime import (
    _render_hermes_history_prompt as _render_hermes_history_prompt,
)
from olympus.session.hermes_runtime import (
    _resolve_hermes_session_dir as _resolve_hermes_session_dir,
)
from olympus.session.hermes_runtime import (
    _run_hermes_router_turn as _run_hermes_router_turn,
)
from olympus.session.hermes_runtime import (
    _sanitize_session_segment as _sanitize_session_segment,
)
from olympus.session.hermes_runtime import (
    _session_artifacts_healthy as _session_artifacts_healthy,
)
from olympus.session.hermes_runtime import (
    _sleep_transient_retry as _sleep_transient_retry,
)
from olympus.session.hermes_runtime import (
    _validate_or_reset_hermes_session_dir as _validate_or_reset_hermes_session_dir,
)
from olympus.session.hermes_runtime import (
    _write_hermes_session_meta as _write_hermes_session_meta,
)
from olympus.session.hermes_runtime import (
    run_driver_turn_with_quota_history_guard as run_driver_turn_with_quota_history_guard,
)
from olympus.session.hermes_runtime import (
    run_hermes_driver_turn as run_hermes_driver_turn,
)
from olympus.session.hermes_runtime import (
    wrap_driver_with_optional_quota_fallback as wrap_driver_with_optional_quota_fallback,
)
from olympus.session.hermes_service import HermesService as HermesService
from olympus.session.hermes_toolkit import HermesToolkit as HermesToolkit

__all__ = [
    "summarize_escalation_with_hermes",
    "HermesConfig",
    "HermesDispatchRequest",
    "HermesRunDispatcher",
    "HermesService",
    "HermesToolkit",
    "RunExecutionTracker",
    "ScopeEnforcement",
    "extract_hermes_escalation_draft",
    "load_workflow_catalog",
    "resolve_hermes_context_snippets",
    "resolve_hermes_memory_lessons",
    "run_driver_turn_with_quota_history_guard",
    "summarize_workflow_catalog",
    "wrap_driver_with_optional_quota_fallback",
]

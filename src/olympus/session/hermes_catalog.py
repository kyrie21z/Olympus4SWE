"""Hermes workflow catalog, context/Nyx loaders, scope validation, and receipt evidence."""

from __future__ import annotations

import re
import shlex
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from olympus.core.contracts import (
    BudgetLedger,
    HermesDispatchMode,
    HillclimbConfig,
    RunStatus,
    TaskStatus,
)
from olympus.core.global_context import GlobalContextError, GlobalContextStore
from olympus.core.global_store import GlobalStore, GlobalStoreError, resolve_olympus_home
from olympus.graph.loader import (
    WorkflowDefinition,
    list_builtin_workflows,
    load_workflow,
)
from olympus.memory import (
    NyxMemoryError,
    NyxVault,
    build_gated_recall_bundle,
    build_recall_bundle,
)
from olympus.session.hermes_prompts import ScopeEnforcement, TaskTypeName
from olympus.session.router import LEGACY_STATIC_WORKFLOWS

_MUTATING_STOP_AFTERS: frozenset[str] = frozenset({"execute", "verify"})
_MUTATING_NODE_TYPES: frozenset[str] = frozenset(
    {
        "execute_task_dag",
        "build_direct",
        "hygiene_pass",
        "arena_race",
        "hillclimb_loop",
    }
)
_WORKSPACE_NODE_TYPES: frozenset[str] = _MUTATING_NODE_TYPES | frozenset(
    {
        "explore_reproduce",
        "architect_sketch",
        "interrogate_review",
        "verify_surface",
    }
)

_STRICT_SCOPE_WORKFLOWS: frozenset[str] = frozenset({"repo_fast_patch", "pstack_hillclimb"})
_SHELL_METACHAR_RE = re.compile(r"[;&|`$><\r\n]")
_FORBIDDEN_HILLCLIMB_BINARIES: frozenset[str] = frozenset(
    {"rm", "sudo", "curl", "wget", "chmod", "chown", "dd", "mkfs", "kill", "pkill", "shutdown"}
)


def resolve_hermes_context_snippets(
    workspace_root: Path | str | None,
    *,
    olympus_home: Path | str | None = None,
    profile_max_chars: int = 3_000,
    project_max_chars: int = 2_000,
) -> tuple[str, str]:
    """Read bounded global profile and project Markdown snippets without creating any files."""
    home = resolve_olympus_home(olympus_home)
    ctx_store = GlobalContextStore(
        home,
        profile_max_chars=max(1, profile_max_chars),
        project_max_chars=max(1, project_max_chars),
    )

    profile_snippet = ""
    try:
        profile_snippet = ctx_store.read_profile(max_chars=max(1, profile_max_chars)).strip()
    except (GlobalContextError, OSError):
        profile_snippet = ""

    project_snippet = ""
    global_db = home / "global.db"
    if workspace_root is not None and global_db.is_file():
        try:
            global_store = GlobalStore(global_db, read_only=True)
            project = global_store.get_project_by_root(workspace_root)
        except (GlobalStoreError, sqlite3.Error, OSError):
            project = None
        if project is not None and project.status == "active":
            try:
                project_snippet = ctx_store.read_project_context(
                    project.slug,
                    max_chars=max(1, project_max_chars),
                ).strip()
            except (GlobalContextError, OSError):
                project_snippet = ""

    return profile_snippet, project_snippet


def resolve_hermes_nyx_skills_dir(
    workspace_root: Path | str | None,
    *,
    olympus_home: Path | str | None = None,
) -> Path | None:
    """Resolve optional out-of-repo Nyx project skills dir (read-only; never creates dirs)."""
    if workspace_root is None:
        return None
    home = resolve_olympus_home(olympus_home)
    global_db = home / "global.db"
    if not global_db.is_file():
        return None
    try:
        global_store = GlobalStore(global_db, read_only=True)
        project = global_store.get_project_by_root(workspace_root)
    except (GlobalStoreError, sqlite3.Error, OSError):
        return None
    if project is None or project.status != "active":
        return None
    skills_dir = home / "projects" / project.slug / "skills"
    return skills_dir if skills_dir.is_dir() else None


def resolve_hermes_memory_lessons(
    workspace_root: Path | str | None,
    *,
    query: str = "",
    olympus_home: Path | str | None = None,
    max_lessons: int = 4,
    max_chars: int = 1_200,
) -> str:
    """Read-only Nyx lesson recall scoped to (project_slug, global); never writes to disk."""
    home = resolve_olympus_home(olympus_home)
    vault = NyxVault(home)
    if (
        vault.context_dir.is_symlink()
        or vault.lessons_dir.is_symlink()
        or not vault.lessons_dir.is_dir()
    ):
        return ""

    project_slug: str | None = None
    global_db = home / "global.db"
    if workspace_root is not None and global_db.is_file():
        try:
            global_store = GlobalStore(global_db, read_only=True)
            project = global_store.get_project_by_root(workspace_root)
        except (GlobalStoreError, sqlite3.Error, OSError):
            project = None
        if project is not None and project.status == "active":
            project_slug = project.slug

    try:
        if query.strip():
            gated = build_gated_recall_bundle(
                vault,
                query=query,
                has_open_escalations=False,
                project_slug=project_slug,
                global_only=(project_slug is None),
                max_lessons=max(1, max_lessons),
                max_chars=max(1, max_chars),
                lessons_map_max_chars=min(600, max(1, max_chars)),
                read_only=True,
            )
            recalled = gated.rendered_lessons_markdown(max_chars=max(1, max_chars)).strip()
            if recalled:
                return recalled
            return gated.lessons_map_snippet.strip()[: max(1, max_chars)]
        bundle = build_recall_bundle(
            vault,
            query="",
            project_slug=project_slug,
            max_lessons=max(1, max_lessons),
            max_chars=max(1, max_chars),
            include_profile=False,
            include_project=False,
            fallback_recent_lessons=True,
            read_only=True,
            global_only=(project_slug is None),
        )
        return bundle.rendered_lessons_markdown(max_chars=max(1, max_chars)).strip()
    except (NyxMemoryError, sqlite3.Error, OSError):
        return ""


def _reachable_nodes(definition: WorkflowDefinition) -> list[Any]:
    by_name = {node.name: node for node in definition.nodes}
    outgoing: dict[str, list[str]] = {}
    for edge in definition.edges:
        outgoing.setdefault(edge.source, []).append(edge.target)
    for router in definition.routers:
        targets = [*router.rules.values(), router.default]
        outgoing.setdefault(router.at, []).extend(targets)
    for node in definition.nodes:
        if node.on_error:
            outgoing.setdefault(node.name, []).append(node.on_error)

    seeds = outgoing.get("START") or ([definition.nodes[0].name] if definition.nodes else [])
    visited: set[str] = set()
    stack = list(seeds)
    while stack:
        cur = stack.pop()
        if cur in visited or cur not in by_name:
            continue
        visited.add(cur)
        stack.extend(outgoing.get(cur, ()))
    return [node for node in definition.nodes if node.name in visited]


def _workflow_requires_hillclimb_config(definition: WorkflowDefinition) -> bool:
    return any(node.type == "hillclimb_loop" for node in _reachable_nodes(definition))


def _workflow_mutates_workspace(definition: WorkflowDefinition) -> bool:
    # Reachable mutating nodes always win over a misleading descriptive autonomy label.
    if any(node.type in _MUTATING_NODE_TYPES for node in _reachable_nodes(definition)):
        return True
    if definition.autonomy == "read_only":
        return False
    return definition.stop_after in _MUTATING_STOP_AFTERS


def _workflow_requires_workspace(definition: WorkflowDefinition) -> bool:
    if _workflow_mutates_workspace(definition):
        return True
    return any(node.type in _WORKSPACE_NODE_TYPES for node in _reachable_nodes(definition))


def _workflow_dispatch_mode(definition: WorkflowDefinition) -> HermesDispatchMode:
    return "collaborative" if definition.autonomy == "gated" else "autonomous"


def _workflow_cost_tier(definition: WorkflowDefinition) -> str:
    if definition.cost_tier is not None:
        return definition.cost_tier
    if definition.autonomy == "read_only" or definition.family == "minimal":
        return "low"
    if definition.name in ("deliberative_blueprint", "pstack_arena"):
        return "very_high"
    if definition.stop_after in ("execute", "verify"):
        return "high"
    return "medium"


def _default_scope_enforcement(definition: WorkflowDefinition) -> ScopeEnforcement:
    if definition.name in _STRICT_SCOPE_WORKFLOWS or _workflow_requires_hillclimb_config(
        definition
    ):
        return "strict"
    return "advisory"


def load_workflow_catalog(
    custom_workflows: Sequence[Path] = (),
) -> dict[str, WorkflowDefinition]:
    """Load all builtin YAML workflows plus any registered custom YAML templates."""
    catalog: dict[str, WorkflowDefinition] = {}
    for name in list_builtin_workflows():
        definition = load_workflow(name)
        catalog[definition.name] = definition
    for path in custom_workflows:
        definition = load_workflow(path)
        catalog[definition.name] = definition
    return catalog


def summarize_workflow_catalog(
    catalog: Mapping[str, WorkflowDefinition],
    *,
    include_deprecated: bool = True,
    include_legacy: bool = True,
    explicit_opt_in: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Render deterministic manifest metadata exposed to Hermes and Web/CLI callers."""
    opt_in_set = frozenset(str(x).strip() for x in explicit_opt_in if str(x).strip())
    entries: list[dict[str, Any]] = []
    ordered_names = sorted(
        catalog,
        key=lambda wf_name: (1 if catalog[wf_name].family == "direct" else 0, wf_name),
    )
    for name in ordered_names:
        definition = catalog[name]
        if not include_deprecated and definition.family == "direct":
            continue
        if (
            not include_legacy
            and definition.name in LEGACY_STATIC_WORKFLOWS
            and definition.name not in opt_in_set
        ):
            continue
        entries.append(
            {
                "name": definition.name,
                "family": definition.family,
                "autonomy": definition.autonomy,
                "cost_tier": _workflow_cost_tier(definition),
                "routing_cue": definition.routing_cue,
                "stop_after": definition.stop_after,
                "topology": definition.topology,
                "dispatch_mode": _workflow_dispatch_mode(definition),
                "default_scope_enforcement": _default_scope_enforcement(definition),
                "mutates_workspace": _workflow_mutates_workspace(definition),
                "requires_workspace": _workflow_requires_workspace(definition),
                "requires_hillclimb_config": _workflow_requires_hillclimb_config(definition),
                "applicable_scenarios": list(definition.applicable_scenarios),
                "anti_patterns": list(definition.anti_patterns),
                "description": definition.description,
            }
        )
    return entries


def _normalize_single_repo_path(
    raw_text: str,
    *,
    field_name: str,
    workspace_root: Path | None,
) -> tuple[str | None, str | None]:
    text = raw_text.strip()
    if not text:
        return None, None
    candidate = Path(text)
    root_resolved = workspace_root.resolve() if workspace_root is not None else None
    if candidate.is_absolute():
        if ".." in candidate.parts:
            return None, f"{field_name} entry '{text}' must not contain '..' segments."
        if root_resolved is None:
            return (
                None,
                f"{field_name} entry '{text}' must be relative when no workspace is bound.",
            )
        try:
            rel = candidate.resolve().relative_to(root_resolved).as_posix()
        except ValueError:
            return None, f"{field_name} entry '{text}' escapes workspace root '{root_resolved}'."
        return (None if rel == "." else rel), None

    posix = text.replace("\\", "/")
    while posix.startswith("./"):
        posix = posix[2:]
    posix = posix.rstrip("/")
    if not posix or posix == ".":
        return None, None
    parts = PurePosixPath(posix).parts
    if ".." in parts or (parts and parts[0] == "/"):
        return None, f"{field_name} entry '{text}' must not traverse outside workspace root."

    if root_resolved is not None:
        resolved = (root_resolved / posix).resolve()
        try:
            rel = resolved.relative_to(root_resolved).as_posix()
        except ValueError:
            return None, f"{field_name} entry '{text}' escapes workspace root '{root_resolved}'."
        return (None if rel == "." else rel), None

    return posix, None


def _normalize_scope_paths(
    raw_paths: Any,
    *,
    workspace_root: Path | None,
) -> tuple[list[str], str | None]:
    if raw_paths is None:
        return [], None
    if not isinstance(raw_paths, list):
        return [], "scope_paths must be a list of repo-relative file or directory paths."
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_paths:
        clean, err = _normalize_single_repo_path(
            str(item),
            field_name="scope_paths",
            workspace_root=workspace_root,
        )
        if err is not None:
            return [], err
        if clean and clean not in seen:
            seen.add(clean)
            normalized.append(clean)
    return normalized, None


def _validate_hillclimb_workspace_paths(
    config: HillclimbConfig,
    *,
    workspace_root: Path | None,
) -> str | None:
    if workspace_root is None:
        return "pstack_hillclimb requires a bound workspace."
    root_resolved = workspace_root.resolve()
    for path_str in config.frozen_harness_paths:
        clean, err = _normalize_single_repo_path(
            path_str,
            field_name="frozen_harness_paths",
            workspace_root=root_resolved,
        )
        if err is not None or not clean:
            return err or f"Invalid frozen_harness_paths entry '{path_str}'."
        resolved = (root_resolved / clean).resolve()
        if not resolved.is_file():
            return (
                f"frozen_harness_paths entry '{clean}' does not exist as a file in workspace. "
                "Do not fabricate benchmark paths; ask the user for the real benchmark script "
                "or dispatch 'pstack_craft' instead."
            )
    for path_str in config.write_scope:
        clean, err = _normalize_single_repo_path(
            path_str,
            field_name="write_scope",
            workspace_root=root_resolved,
        )
        if err is not None or not clean:
            return err or f"Invalid write_scope entry '{path_str}'."
    return None


def _validate_hillclimb_command_safety(metric_command: str) -> str | None:
    """Reject shell chaining, redirection, and destructive/network binaries in LLM-proposed cmds."""
    cmd = metric_command.strip()
    if not cmd:
        return "hillclimb_config.metric_command must be non-empty."
    if _SHELL_METACHAR_RE.search(cmd):
        return (
            "hillclimb_config.metric_command must be a single direct benchmark command without "
            "shell chaining, pipes, redirection, or command substitution."
        )
    try:
        tokens = shlex.split(cmd)
    except ValueError as exc:
        return f"hillclimb_config.metric_command has invalid shell quoting: {exc}"
    if not tokens:
        return "hillclimb_config.metric_command must be non-empty."
    binary = Path(tokens[0]).name.lower()
    if binary in _FORBIDDEN_HILLCLIMB_BINARIES:
        return (
            f"hillclimb_config.metric_command binary '{binary}' is not permitted in "
            "model-proposed benchmark commands."
        )
    return None


def _default_task_type(definition: WorkflowDefinition) -> TaskTypeName:
    if definition.stop_after in ("goal", "design", "plan"):
        return "blueprint"
    if definition.name in ("pstack_bugfix", "repo_fast_patch"):
        return "fix"
    if definition.name in ("pstack_arena", "pstack_hillclimb"):
        return "refactor"
    return "feature"


def _extract_receipt_evidence(snap: Mapping[str, Any], events: Sequence[Any]) -> dict[str, Any]:
    changed_files: list[str] = []
    seen_files: set[str] = set()

    def _add_files(items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            cleaned = str(item).strip()
            if cleaned and cleaned not in seen_files:
                seen_files.add(cleaned)
                changed_files.append(cleaned)

    plan = snap.get("plan")
    accepted_tasks = 0
    failed_tasks = 0
    blocked_tasks = 0
    total_tasks = 0
    if plan is not None:
        tasks = getattr(plan, "tasks", ())
        total_tasks = len(tasks)
        for task in tasks:
            if task.status == TaskStatus.ACCEPTED:
                accepted_tasks += 1
                _add_files(list(task.write_scope))
            elif task.status == TaskStatus.FAILED:
                failed_tasks += 1
            elif task.status == TaskStatus.BLOCKED:
                blocked_tasks += 1

    latest_verification: dict[str, Any] | None = None
    latest_completion: dict[str, Any] | None = None
    latest_pause: dict[str, Any] | None = None
    pending_gates: list[str] = []
    hermes_thread_id: str | None = None
    token_usage: dict[str, int] = {
        "llm_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "total_tokens": 0,
    }
    has_token_usage = False

    ledger = snap.get("budget_ledger")
    if isinstance(ledger, BudgetLedger) and (
        ledger.total_tokens > 0 or ledger.llm_calls_used > 0
    ):
        token_usage = {
            "llm_calls": ledger.llm_calls_used,
            "input_tokens": ledger.input_tokens,
            "output_tokens": ledger.output_tokens,
            "reasoning_tokens": ledger.reasoning_tokens,
            "cache_read_tokens": ledger.cache_read_tokens,
            "cache_write_tokens": ledger.cache_write_tokens,
            "total_tokens": ledger.total_tokens,
        }
        has_token_usage = True

    for ev in events:
        payload = ev.payload if isinstance(ev.payload, Mapping) else {}
        raw_meta = payload.get("metadata")
        meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
        if hermes_thread_id is None:
            raw_tid = (
                payload.get("hermes_thread_id")
                or meta.get("hermes_thread_id")
                or payload.get("zeus_thread_id")
                or meta.get("zeus_thread_id")
            )
            if isinstance(raw_tid, str) and raw_tid.strip():
                hermes_thread_id = raw_tid.strip()
        for key in (
            "promoted_files",
            "applied_paths",
            "changed_paths",
            "changed_files",
            "modified_files",
        ):
            _add_files(payload.get(key))
        if not has_token_usage:
            raw_usage = payload.get("token_usage") or payload.get("usage")
            if isinstance(raw_usage, Mapping):
                in_tok = raw_usage.get("input_tokens")
                out_tok = raw_usage.get("output_tokens")
                tot_tok = raw_usage.get("total_tokens")
                if isinstance(in_tok, int) and isinstance(out_tok, int):
                    token_usage["llm_calls"] += 1
                    token_usage["input_tokens"] += in_tok
                    token_usage["output_tokens"] += out_tok
                    token_usage["total_tokens"] += (
                        tot_tok if isinstance(tot_tok, int) else (in_tok + out_tok)
                    )
                    has_token_usage = True
        summary = {
            k: payload[k]
            for k in (
                "status",
                "passed",
                "check_count",
                "summary",
                "best_metric",
                "baseline_metric",
                "stopped_reason",
                "winner",
                "workflow",
                "message",
                "assistant_reply",
                "workspace_path",
                "workspace_isolation",
                "turn_index",
            )
            if k in payload
        }
        if ev.event_type in (
            "craft.verify_recorded",
            "craft.investigation_report_recorded",
            "hillclimb.completed",
            "arena.judged",
            "arena.grafted",
            "task.accepted",
            "task.verified",
        ):
            latest_verification = {
                "event_type": ev.event_type,
                "stage": ev.stage,
                "seq": ev.event_seq,
                "summary": summary,
            }
        elif ev.event_type in ("session.completed", "craft.build_completed"):
            merged_summary = dict(summary)
            if (
                ev.event_type == "session.completed"
                and latest_completion is not None
                and latest_completion.get("event_type") == "craft.build_completed"
                and isinstance(latest_completion.get("summary"), Mapping)
            ):
                for key, value in latest_completion["summary"].items():
                    merged_summary.setdefault(key, value)
            latest_completion = {
                "event_type": ev.event_type,
                "stage": ev.stage,
                "seq": ev.event_seq,
                "summary": merged_summary,
            }
        elif ev.event_type in ("session.paused", "session.awaiting_human", "graph.paused"):
            gate_name = payload.get("gate") or payload.get("pause_gate")
            latest_pause = {
                "event_type": ev.event_type,
                "node": payload.get("node") or payload.get("paused_node"),
                "pause_kind": payload.get("pause_kind"),
                "gate": gate_name,
                "reason": str(payload.get("reason") or "")[:240],
            }
            if isinstance(gate_name, str) and gate_name and gate_name not in pending_gates:
                pending_gates.append(gate_name)

    run_status = snap.get("status")
    if run_status != RunStatus.AWAITING_HUMAN:
        pending_gates = []
    elif latest_pause is not None:
        latest_gate = latest_pause.get("gate")
        pending_gates = [latest_gate] if isinstance(latest_gate, str) and latest_gate else []

    return {
        "changed_files": changed_files[:50],
        "hermes_thread_id": hermes_thread_id,
        "latest_pause": latest_pause,
        "pending_gates": pending_gates,
        "token_usage": token_usage if has_token_usage else None,
        "verification_summary": {
            "total_tasks": total_tasks,
            "accepted_tasks": accepted_tasks,
            "failed_tasks": failed_tasks,
            "blocked_tasks": blocked_tasks,
            "latest_verification": latest_verification,
            "latest_completion": latest_completion,
        },
    }

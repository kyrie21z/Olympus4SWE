"""Contract tests for the modularized ``olympus.session.hermes*`` layout."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from olympus.session import (
    hermes,
    hermes_catalog,
    hermes_escalation,
    hermes_mcp,
    hermes_orchestrator_tools,
    hermes_prompts,
    hermes_runtime,
    hermes_service,
    hermes_toolkit,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SESSION_DIR = REPO_ROOT / "src" / "olympus" / "session"
MAX_MODULE_LOC = 1800


def _hermes_module_files() -> list[Path]:
    files = [SESSION_DIR / "hermes.py", *sorted(SESSION_DIR.glob("hermes_*.py"))]
    return [p for p in files if p.is_file()]


def test_hermes_modules_stay_within_loc_budget() -> None:
    files = _hermes_module_files()
    assert len(files) >= 6
    oversized = []
    for path in files:
        loc = len(path.read_text(encoding="utf-8").splitlines())
        if loc > MAX_MODULE_LOC:
            oversized.append(f"{path.name}: {loc} LOC (> {MAX_MODULE_LOC})")
    assert not oversized, f"Hermes modules exceed {MAX_MODULE_LOC} LOC ceiling: {oversized}"


def test_hermes_submodule_import_graph_is_acyclic_and_never_imports_facade() -> None:
    files = _hermes_module_files()
    module_names = {f"olympus.session.{p.stem}" for p in files}
    edges: dict[str, set[str]] = {name: set() for name in module_names}

    for path in files:
        mod_name = f"olympus.session.{path.stem}"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            target: str | None = None
            if isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    target = node.module
                elif node.level == 1 and node.module:
                    target = f"olympus.session.{node.module}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in module_names:
                        edges[mod_name].add(alias.name)
            if target in module_names:
                edges[mod_name].add(target)

    # Submodules must never depend back on the facade module.
    facade_importers = [
        mod
        for mod, deps in edges.items()
        if mod != "olympus.session.hermes" and "olympus.session.hermes" in deps
    ]
    assert not facade_importers, f"Submodules must not import facade hermes.py: {facade_importers}"

    # Verify strict DAG (no cycles) via DFS three-color check.
    state: dict[str, int] = {}

    def _visit(node: str, trail: list[str]) -> None:
        state[node] = 1
        for nxt in sorted(edges[node]):
            st = state.get(nxt, 0)
            if st == 1:
                cycle = " -> ".join([*trail, nxt])
                raise AssertionError(f"Circular import detected in hermes modules: {cycle}")
            if st == 0:
                _visit(nxt, [*trail, nxt])
        state[node] = 2

    for mod in sorted(edges):
        if state.get(mod, 0) == 0:
            _visit(mod, [mod])


def test_hermes_facade_reexports_all_expected_symbols() -> None:
    expected_identity = {
        "HermesService": hermes_service.HermesService,
        "HermesToolkit": hermes_toolkit.HermesToolkit,
        "HermesConfig": hermes_prompts.HermesConfig,
        "HermesDispatchRequest": hermes_prompts.HermesDispatchRequest,
        "RunExecutionTracker": hermes_prompts.RunExecutionTracker,
        "active_delegation_scope": hermes_prompts.active_delegation_scope,
        "_ACTIVE_HERMES_DELEGATION_ID": hermes_prompts._ACTIVE_HERMES_DELEGATION_ID,
        "_HERMES_ORCHESTRATOR_PROMPT_ADDENDUM": hermes_prompts._HERMES_ORCHESTRATOR_PROMPT_ADDENDUM,
        "load_workflow_catalog": hermes_catalog.load_workflow_catalog,
        "summarize_workflow_catalog": hermes_catalog.summarize_workflow_catalog,
        "resolve_hermes_context_snippets": hermes_catalog.resolve_hermes_context_snippets,
        "resolve_hermes_memory_lessons": hermes_catalog.resolve_hermes_memory_lessons,
        "resolve_hermes_nyx_skills_dir": hermes_catalog.resolve_hermes_nyx_skills_dir,
        "_detect_unverified_action_claims": hermes_runtime._detect_unverified_action_claims,
        "_is_transient_provider_error": hermes_runtime._is_transient_provider_error,
        "_is_transient_timeout": hermes_runtime._is_transient_timeout,
        "_run_hermes_router_turn": hermes_runtime._run_hermes_router_turn,
        "_sleep_transient_retry": hermes_runtime._sleep_transient_retry,
        "run_driver_turn_with_quota_history_guard": (
            hermes_runtime.run_driver_turn_with_quota_history_guard
        ),
        "wrap_driver_with_optional_quota_fallback": (
            hermes_runtime.wrap_driver_with_optional_quota_fallback
        ),
        "_looks_like_decision_question": hermes_escalation._looks_like_decision_question,
        "summarize_escalation_with_hermes": hermes_escalation.summarize_escalation_with_hermes,
        "extract_hermes_escalation_draft": hermes_escalation.extract_hermes_escalation_draft,
        "_SPAWN_WORKER_IGNORED_LLM_KEYS": hermes_orchestrator_tools._SPAWN_WORKER_IGNORED_LLM_KEYS,
    }
    for name, expected in expected_identity.items():
        assert getattr(hermes, name) is expected

    for exported in hermes.__all__:
        assert hasattr(hermes, exported), f"Missing __all__ symbol on facade: {exported}"
    assert hasattr(hermes, "HermesTurnResult")
    assert hasattr(hermes, "WorkspaceModeName")
    assert hasattr(hermes, "ScopeEnforcement")
    assert hasattr(hermes_mcp, "HermesMcpBridge")


def test_hermes_facade_sleep_monkeypatch_compatibility(monkeypatch: pytest.MonkeyPatch) -> None:
    facade_calls: list[int] = []
    monkeypatch.setattr(hermes, "_sleep_transient_retry", facade_calls.append)
    hermes_runtime._invoke_sleep_transient_retry(2)
    assert facade_calls == [2]


def test_hermes_facade_time_sleep_monkeypatch_compatibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep_durations: list[float] = []
    monkeypatch.setattr("olympus.session.hermes.time.sleep", sleep_durations.append)
    hermes_runtime._invoke_sleep_transient_retry(1)
    hermes_runtime._invoke_sleep_transient_retry(3)
    assert sleep_durations == [2.0, 4.0]


def test_hermes_runtime_sleep_monkeypatch_compatibility(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime_calls: list[int] = []
    monkeypatch.setattr(hermes_runtime, "_sleep_transient_retry", runtime_calls.append)
    hermes_runtime._invoke_sleep_transient_retry(4)
    assert runtime_calls == [4]

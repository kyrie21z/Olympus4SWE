"""Structural and contract tests for modularized olympus.session.zeus* modules."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

from olympus.session import zeus as zeus_mod
from olympus.session import (
    zeus_bridges,
    zeus_contracts,
    zeus_escalation_bridge,
    zeus_readonly,
    zeus_runtime,
    zeus_toolkit,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SESSION_DIR = REPO_ROOT / "src" / "olympus" / "session"
MAX_MODULE_LINES = 1800

FORBIDDEN_SUBPACKAGES = frozenset({"tools", "web", "cli"})
FORBIDDEN_TOP_LEVELS = frozenset({"fastapi", "uvicorn", "typer", "openai", "anthropic", "tests"})


def _zeus_module_files() -> list[Path]:
    files = sorted(SESSION_DIR.glob("zeus_*.py"))
    zeus_facade = SESSION_DIR / "zeus.py"
    assert zeus_facade.is_file(), "src/olympus/session/zeus.py must remain a .py file"
    return [zeus_facade, *files]


def _collect_runtime_zeus_edges(py_file: Path) -> set[str]:
    """Return runtime (non-TYPE_CHECKING) imports targeting olympus.session.zeus*."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    targets: set[str] = set()

    def _is_type_checking_if(node: ast.AST) -> bool:
        if not isinstance(node, ast.If):
            return False
        test = node.test
        return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
            isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
        )

    def _visit(node: ast.AST) -> None:
        if _is_type_checking_if(node):
            return
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "olympus.session.zeus" or node.module.startswith(
                "olympus.session.zeus_"
            ):
                targets.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "olympus.session.zeus" or alias.name.startswith(
                    "olympus.session.zeus_"
                ):
                    targets.add(alias.name)
        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(tree)
    return targets


def test_zeus_submodules_respect_loc_budget() -> None:
    """Every zeus.py / zeus_*.py module must stay within the 1,800 LOC ceiling."""
    oversized: list[str] = []
    for path in _zeus_module_files():
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        if line_count > MAX_MODULE_LINES:
            oversized.append(f"{path.relative_to(REPO_ROOT)}: {line_count} lines")
    assert not oversized, f"Modules exceeding {MAX_MODULE_LINES} LOC:\n" + "\n".join(oversized)


def test_zeus_submodules_have_no_forbidden_imports() -> None:
    """All zeus*.py submodules must honor Zeus isolation invariants."""
    offenders: list[str] = []
    for path in _zeus_module_files():
        rel = path.relative_to(REPO_ROOT)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    parts = alias.name.split(".")
                    if top in FORBIDDEN_TOP_LEVELS or (
                        len(parts) >= 2
                        and parts[0] == "olympus"
                        and parts[1] in FORBIDDEN_SUBPACKAGES
                    ):
                        offenders.append(f"{rel}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                parts = node.module.split(".")
                if parts[0] in FORBIDDEN_TOP_LEVELS or (
                    len(parts) >= 2 and parts[0] == "olympus" and parts[1] in FORBIDDEN_SUBPACKAGES
                ):
                    offenders.append(f"{rel}:{node.lineno}: from {node.module} import ...")
                for alias in node.names:
                    if alias.name == "WorkspaceToolkit":
                        offenders.append(f"{rel}:{node.lineno}: imports WorkspaceToolkit")
            elif isinstance(node, ast.Name) and node.id == "WorkspaceToolkit":
                offenders.append(f"{rel}:{node.lineno}: references WorkspaceToolkit")
    assert not offenders, "Forbidden imports/references in zeus*.py:\n" + "\n".join(offenders)


def test_zeus_submodules_runtime_import_graph_is_acyclic() -> None:
    """Runtime imports across olympus.session.zeus* must form a strict DAG."""
    graph: dict[str, set[str]] = {}
    for path in _zeus_module_files():
        mod_name = f"olympus.session.{path.stem}"
        graph[mod_name] = _collect_runtime_zeus_edges(path)

    visiting: set[str] = set()
    visited: set[str] = set()

    def _dfs(node: str, trail: list[str]) -> None:
        if node in visiting:
            cycle = " -> ".join([*trail, node])
            raise AssertionError(f"Circular runtime import detected: {cycle}")
        if node in visited:
            return
        visiting.add(node)
        for nxt in sorted(graph.get(node, ())):
            _dfs(nxt, [*trail, node])
        visiting.remove(node)
        visited.add(node)

    for mod in sorted(graph):
        _dfs(mod, [])


def test_zeus_facade_preserves_public_and_internal_reexports() -> None:
    """All __all__ and caller-imported symbols remain importable from olympus.session.zeus."""
    for name in zeus_mod.__all__:
        assert hasattr(zeus_mod, name), f"Missing __all__ export: {name}"

    expected_identity_map = {
        "ZEUS_TOOL_NAMES": zeus_contracts.ZEUS_TOOL_NAMES,
        "ZeusConfig": zeus_contracts.ZeusConfig,
        "ZeusProjectDelegationResult": zeus_contracts.ZeusProjectDelegationResult,
        "ZeusEscalationResumeResult": zeus_contracts.ZeusEscalationResumeResult,
        "ZeusScratchResult": zeus_contracts.ZeusScratchResult,
        "ZeusHandoffResult": zeus_contracts.ZeusHandoffResult,
        "ZeusTurnCancelledError": zeus_contracts.ZeusTurnCancelledError,
        "_ZEUS_SYSTEM_PROMPT": zeus_contracts._ZEUS_SYSTEM_PROMPT,
        "_build_align_nyx_metadata": zeus_contracts._build_align_nyx_metadata,
        "_sanitize_user_facing_ids": zeus_contracts._sanitize_user_facing_ids,
        "_sleep_transient_retry": zeus_contracts._sleep_transient_retry,
        "aggregate_delegation_status": zeus_contracts.aggregate_delegation_status,
        "match_project_deterministically": zeus_contracts.match_project_deterministically,
        "discover_hermes_orchestrator_run_ids_readonly": (
            zeus_readonly.discover_hermes_orchestrator_run_ids_readonly
        ),
        "ProjectHermesBridgeRunner": zeus_bridges.ProjectHermesBridgeRunner,
        "build_default_project_hermes_bridge": zeus_bridges.build_default_project_hermes_bridge,
        "build_default_scratch_runner": zeus_bridges.build_default_scratch_runner,
        "_build_hermes_handoff_retry_escalation": (
            zeus_escalation_bridge._build_hermes_handoff_retry_escalation
        ),
        "_handoff_approved_spec_to_hermes": zeus_escalation_bridge._handoff_approved_spec_to_hermes,
        "build_default_escalation_resume_bridge": (
            zeus_escalation_bridge.build_default_escalation_resume_bridge
        ),
        "ZeusToolkit": zeus_toolkit.ZeusToolkit,
        "_run_zeus_turn_loop": zeus_runtime._run_zeus_turn_loop,
    }
    for name, expected_obj in expected_identity_map.items():
        assert getattr(zeus_mod, name) is expected_obj, f"Re-export identity mismatch for {name}"

    # Verify each submodule can be imported independently without errors
    for path in _zeus_module_files():
        importlib.import_module(f"olympus.session.{path.stem}")


def test_zeus_facade_monkeypatch_hooks_resolve_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Monkeypatching facade hooks on olympus.session.zeus intercepts submodule callers."""
    called_attempts: list[int] = []

    def _fake_sleep(attempt: int) -> None:
        called_attempts.append(attempt)

    monkeypatch.setattr(zeus_mod, "_sleep_transient_retry", _fake_sleep)
    resolved_sleep = zeus_contracts._resolve_zeus_facade_callable(
        "_sleep_transient_retry", zeus_contracts._sleep_transient_retry
    )
    resolved_sleep(3)
    assert called_attempts == [3]

    sentinel = object()

    def _fake_handoff(**_kwargs: object) -> object:
        return sentinel

    monkeypatch.setattr("olympus.session.zeus._handoff_approved_spec_to_hermes", _fake_handoff)
    resolved_handoff = zeus_contracts._resolve_zeus_facade_callable(
        "_handoff_approved_spec_to_hermes",
        zeus_escalation_bridge._handoff_approved_spec_to_hermes,
    )
    assert resolved_handoff() is sentinel

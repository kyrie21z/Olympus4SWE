"""Structural and contract tests for the modularized ``olympus.web.projection`` facade."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

from olympus.web import demos, projection
from olympus.web.openapi import OPENAPI_SNAPSHOT_PATH, build_openapi_schema, render_openapi_schema

WEB_DIR = Path(__file__).resolve().parents[2] / "src" / "olympus" / "web"
MAX_PROJECTION_MODULE_LOC = 1800

EXPECTED_SUBMODULES = (
    "projection_common",
    "projection_deliberation",
    "projection_delivery",
    "projection_timeline",
    "projection_dynamic_graph",
    "projection_board",
)

EXPECTED_FACADE_SYMBOLS = (
    "FederatedWorkspaceIndex",
    "aggregate_pantheon",
    "build_board_payload",
    "build_federated_workspace_index",
    "build_run_projection",
    "build_run_summary",
    "build_workspace_counts",
    "read_delivery_log",
    "read_recorded_attempt",
    "seed_demo_runs",
    "_diff_line_stats",
    "_hermes_progress_summary",
    "_synthesize_tool_stream",
)


def _projection_module_paths() -> list[Path]:
    return sorted([WEB_DIR / "projection.py", *WEB_DIR.glob("projection_*.py")])


def _defined_top_level_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_projection_modules_respect_loc_budget() -> None:
    paths = _projection_module_paths()
    names = {p.stem for p in paths}
    assert {"projection", *EXPECTED_SUBMODULES} == names
    for path in paths:
        loc = len(path.read_text(encoding="utf-8").splitlines())
        assert loc <= MAX_PROJECTION_MODULE_LOC, (
            f"{path.name} has {loc} LOC, exceeding ceiling {MAX_PROJECTION_MODULE_LOC}"
        )


def test_projection_submodules_form_strict_acyclic_dag() -> None:
    paths = _projection_module_paths()
    projection_mods = {p.stem for p in paths}
    graph: dict[str, set[str]] = {mod: set() for mod in projection_mods}

    for path in paths:
        src_mod = path.stem
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("olympus.web."):
                    targets.append(node.module.removeprefix("olympus.web.").split(".", 1)[0])
                elif node.level == 1:
                    targets.append(node.module.split(".", 1)[0])
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("olympus.web."):
                        targets.append(alias.name.removeprefix("olympus.web.").split(".", 1)[0])
            for target in targets:
                if target in projection_mods:
                    graph[src_mod].add(target)

    # No submodule may import back from the facade.
    for sub in EXPECTED_SUBMODULES:
        assert "projection" not in graph[sub], f"{sub} must not import facade projection.py"

    # Verify acyclicity via DFS three-color marking.
    state: dict[str, int] = {}

    def _visit(node: str) -> None:
        state[node] = 1
        for dep in graph[node]:
            dep_state = state.get(dep, 0)
            assert dep_state != 1, f"Circular dependency detected: {node} -> {dep}"
            if dep_state == 0:
                _visit(dep)
        state[node] = 2

    for mod in sorted(graph):
        if state.get(mod, 0) == 0:
            _visit(mod)


def test_projection_facade_reexports_all_submodule_symbols() -> None:
    for symbol in EXPECTED_FACADE_SYMBOLS:
        assert hasattr(projection, symbol), f"projection facade missing {symbol}"
    assert projection.seed_demo_runs is demos.seed_demo_runs

    for sub in EXPECTED_SUBMODULES:
        sub_mod = importlib.import_module(f"olympus.web.{sub}")
        for name in _defined_top_level_names(WEB_DIR / f"{sub}.py"):
            assert hasattr(projection, name), f"projection facade missing {sub}.{name}"
            assert getattr(projection, name) is getattr(sub_mod, name), (
                f"projection.{name} identity drifted from {sub}.{name}"
            )


def test_openapi_snapshot_unchanged_after_projection_modularization() -> None:
    rendered = render_openapi_schema(build_openapi_schema())
    checked_in = OPENAPI_SNAPSHOT_PATH.read_text(encoding="utf-8")
    assert rendered == checked_in

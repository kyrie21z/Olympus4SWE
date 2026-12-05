"""AlgoTune Harbor benchmark adapter, hillclimb config generator, and frozen verifier.

Materializes AlgoTune algorithmic optimization tasks into Harbor-format Docker
benchmark directories compatible with ``DockerBenchmarkTask.from_dir`` and
Olympus ``HillclimbConfig`` loops:

- Workspace dev evaluation (``eval_harness.py``) measures 3-run median speedup
  with single-core CPU pinning and ``is_solution`` validation on ``dev_seeds``
  and prints ``SPEEDUP=<float>``.
- Host-injected verifier (``tests/verify_algotune.py``) checks SHA-256 digests
  of frozen workspace files against ``tests/frozen_manifest.json`` before
  scoring ``solver.py`` against host-side ``tests/task_ref.py`` on held-out
  ``test_seeds`` and writing ``/logs/verifier/reward.txt``.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import os
import re
import shlex
import sys
import types
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from olympus.core.contracts import HillclimbConfig

DEFAULT_BASE_IMAGE = "python:3.11-slim"
DEFAULT_DEV_SEEDS: tuple[int, ...] = (101, 102, 103, 104, 105)
DEFAULT_TEST_SEEDS: tuple[int, ...] = (1001, 1002, 1003, 1004, 1005)
DEFAULT_TIMING_REPEATS = 3
DEFAULT_WARMUP_RUNS = 1
DEFAULT_TARGET_TIME_MS = 100.0
DEFAULT_MAX_ITERATIONS = 10
DEFAULT_PLATEAU_PATIENCE = 3
DEFAULT_AGENT_TIMEOUT_SEC = 900.0
DEFAULT_VERIFIER_TIMEOUT_SEC = 300.0
DEFAULT_FETCH_REF = "main"
DEFAULT_FETCH_TIMEOUT_SEC = 30.0
ALGOTUNE_RAW_BASE_URL = "https://raw.githubusercontent.com/oripress/AlgoTune"

FROZEN_HARNESS_PATHS: tuple[str, ...] = (
    "eval_harness.py",
    "task_ref.py",
    "task_meta.json",
)
HILLCLIMB_METRIC_COMMAND = "python3 eval_harness.py"
HILLCLIMB_METRIC_REGEX = r"SPEEDUP=([0-9]+(?:\.[0-9]+)?)"
BASE_PIP_PACKAGES: tuple[str, ...] = (
    "numpy",
    "scipy",
    "pandas",
    "networkx",
    "pyyaml",
    "joblib",
)

_TASK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_PIP_PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\],=<>!~+]*$")
_BASE_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]*$")
_GIT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _require_int(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer, got {type(value).__name__}")
    return value


def _require_positive_finite_float(value: Any, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite positive number")
    result = float(value)
    if not math.isfinite(result) or result <= 0.0:
        raise ValueError(f"{field_name} must be finite and > 0, got {value!r}")
    return result


def _validate_task_name(task_name: Any) -> str:
    if not isinstance(task_name, str) or not _TASK_NAME_RE.fullmatch(task_name):
        raise ValueError(
            "task_name must match ^[A-Za-z0-9][A-Za-z0-9_-]*$, "
            f"got {task_name!r}"
        )
    return task_name


def _validate_seed_tuple(raw: Any, *, field_name: str) -> tuple[int, ...]:
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise ValueError(f"{field_name} must be a non-empty sequence of integers")
    seeds = tuple(_require_int(item, field_name=f"{field_name}[]") for item in raw)
    if not seeds:
        raise ValueError(f"{field_name} must not be empty")
    if len(set(seeds)) != len(seeds):
        raise ValueError(f"{field_name} must not contain duplicate seeds: {seeds!r}")
    return seeds


def _validate_pip_packages(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise ValueError("extra_pip_packages must be a sequence of package specs")
    validated: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not _PIP_PACKAGE_RE.fullmatch(item):
            raise ValueError(
                f"invalid extra_pip_packages token {item!r}: "
                "must be a safe PEP-508 package specifier without whitespace or shell characters"
            )
        validated.append(item)
    return tuple(validated)


def _validate_base_image(base_image: str) -> str:
    if not isinstance(base_image, str) or not _BASE_IMAGE_RE.fullmatch(base_image):
        raise ValueError(f"invalid base_image {base_image!r}")
    return base_image


@dataclass(frozen=True)
class AlgoTuneTaskSpec:
    """Validated specification for one AlgoTune algorithmic optimization task."""

    task_name: str
    description: str
    task_source: str
    problem_n: int
    target_time_ms: float = DEFAULT_TARGET_TIME_MS
    dev_seeds: tuple[int, ...] = DEFAULT_DEV_SEEDS
    test_seeds: tuple[int, ...] = DEFAULT_TEST_SEEDS
    timing_repeats: int = DEFAULT_TIMING_REPEATS
    warmup_runs: int = DEFAULT_WARMUP_RUNS
    cpu_pin: int | None = None
    extra_pip_packages: tuple[str, ...] = ()
    max_iterations: int = DEFAULT_MAX_ITERATIONS
    plateau_patience: int = DEFAULT_PLATEAU_PATIENCE

    def __post_init__(self) -> None:
        _validate_task_name(self.task_name)

        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("description must be a non-empty string")

        if not isinstance(self.task_source, str) or not self.task_source.strip():
            raise ValueError("task_source must be a non-empty Python source string")
        try:
            ast.parse(self.task_source)
        except SyntaxError as exc:
            raise ValueError(f"task_source is not valid Python: {exc}") from exc

        problem_n = _require_int(self.problem_n, field_name="problem_n")
        if problem_n < 1:
            raise ValueError(f"problem_n must be >= 1, got {problem_n}")

        target_ms = _require_positive_finite_float(
            self.target_time_ms, field_name="target_time_ms"
        )
        object.__setattr__(self, "target_time_ms", target_ms)

        dev_seeds = _validate_seed_tuple(self.dev_seeds, field_name="dev_seeds")
        test_seeds = _validate_seed_tuple(self.test_seeds, field_name="test_seeds")
        overlap = sorted(set(dev_seeds) & set(test_seeds))
        if overlap:
            raise ValueError(
                f"dev_seeds and test_seeds must be disjoint; overlapping seeds: {overlap}"
            )
        object.__setattr__(self, "dev_seeds", dev_seeds)
        object.__setattr__(self, "test_seeds", test_seeds)

        timing_repeats = _require_int(self.timing_repeats, field_name="timing_repeats")
        if timing_repeats < 1:
            raise ValueError(f"timing_repeats must be >= 1, got {timing_repeats}")

        warmup_runs = _require_int(self.warmup_runs, field_name="warmup_runs")
        if warmup_runs < 0:
            raise ValueError(f"warmup_runs must be >= 0, got {warmup_runs}")

        if self.cpu_pin is not None:
            cpu_pin = _require_int(self.cpu_pin, field_name="cpu_pin")
            if cpu_pin < 0:
                raise ValueError(f"cpu_pin must be >= 0 or None, got {cpu_pin}")

        packages = _validate_pip_packages(self.extra_pip_packages)
        object.__setattr__(self, "extra_pip_packages", packages)

        max_iterations = _require_int(self.max_iterations, field_name="max_iterations")
        if not 1 <= max_iterations <= 100:
            raise ValueError(f"max_iterations must be in 1..100, got {max_iterations}")

        plateau_patience = _require_int(self.plateau_patience, field_name="plateau_patience")
        if not 1 <= plateau_patience <= 50:
            raise ValueError(f"plateau_patience must be in 1..50, got {plateau_patience}")


@dataclass(frozen=True)
class AlgoTuneExportSummary:
    """Result metadata from exporting AlgoTune tasks into Harbor directories."""

    output_dir: Path
    tasks_written: int
    task_dirs: tuple[Path, ...]


def parse_algotune_record(raw: Mapping[str, Any]) -> AlgoTuneTaskSpec:
    """Parse and validate one raw JSON/dict AlgoTune task record."""
    if not isinstance(raw, Mapping):
        raise ValueError(f"AlgoTune record must be a mapping, got {type(raw).__name__}")

    required = ("task_name", "description", "task_source", "problem_n")
    missing = [key for key in required if key not in raw or raw[key] is None]
    if missing:
        raise ValueError(f"AlgoTune record missing required field(s): {', '.join(missing)}")

    return AlgoTuneTaskSpec(
        task_name=raw["task_name"],
        description=raw["description"],
        task_source=raw["task_source"],
        problem_n=raw["problem_n"],
        target_time_ms=raw.get("target_time_ms", DEFAULT_TARGET_TIME_MS),
        dev_seeds=tuple(raw["dev_seeds"])
        if "dev_seeds" in raw and raw["dev_seeds"] is not None
        and not isinstance(raw["dev_seeds"], (str, bytes))
        and isinstance(raw["dev_seeds"], Sequence)
        else (
            raw["dev_seeds"]
            if "dev_seeds" in raw and raw["dev_seeds"] is not None
            else DEFAULT_DEV_SEEDS
        ),
        test_seeds=tuple(raw["test_seeds"])
        if "test_seeds" in raw and raw["test_seeds"] is not None
        and not isinstance(raw["test_seeds"], (str, bytes))
        and isinstance(raw["test_seeds"], Sequence)
        else (
            raw["test_seeds"]
            if "test_seeds" in raw and raw["test_seeds"] is not None
            else DEFAULT_TEST_SEEDS
        ),
        timing_repeats=raw.get("timing_repeats", DEFAULT_TIMING_REPEATS),
        warmup_runs=raw.get("warmup_runs", DEFAULT_WARMUP_RUNS),
        cpu_pin=raw.get("cpu_pin", None),
        extra_pip_packages=tuple(raw["extra_pip_packages"])
        if "extra_pip_packages" in raw
        and raw["extra_pip_packages"] is not None
        and not isinstance(raw["extra_pip_packages"], (str, bytes))
        and isinstance(raw["extra_pip_packages"], Sequence)
        else (
            raw["extra_pip_packages"]
            if "extra_pip_packages" in raw and raw["extra_pip_packages"] is not None
            else ()
        ),
        max_iterations=raw.get("max_iterations", DEFAULT_MAX_ITERATIONS),
        plateau_patience=raw.get("plateau_patience", DEFAULT_PLATEAU_PATIENCE),
    )


def load_algotune_spec_file(path: Path | str) -> list[AlgoTuneTaskSpec]:
    """Load AlgoTune task specifications from a JSON list, JSON object, or JSONL file."""
    spec_path = Path(path).expanduser().resolve()
    if not spec_path.is_file():
        raise FileNotFoundError(f"AlgoTune spec file not found: {spec_path}")

    raw_text = spec_path.read_text(encoding="utf-8").strip()
    if not raw_text:
        raise ValueError(f"AlgoTune spec file is empty: {spec_path}")

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError:
        records: list[AlgoTuneTaskSpec] = []
        for lineno, line in enumerate(raw_text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                item = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSONL at {spec_path}:{lineno}: {exc}") from exc
            records.append(parse_algotune_record(item))
        if not records:
            raise ValueError(f"No records found in JSONL file: {spec_path}") from None
        return records

    if isinstance(parsed, list):
        if not parsed:
            raise ValueError(f"AlgoTune spec list is empty: {spec_path}")
        return [parse_algotune_record(item) for item in parsed]

    if isinstance(parsed, dict):
        if "task_name" not in parsed and isinstance(parsed.get("tasks"), list):
            if not parsed["tasks"]:
                raise ValueError(f"AlgoTune spec 'tasks' list is empty: {spec_path}")
            return [parse_algotune_record(item) for item in parsed["tasks"]]
        return [parse_algotune_record(parsed)]

    raise ValueError(
        f"Expected JSON object, list, or JSONL in {spec_path}, got {type(parsed).__name__}"
    )


def _extract_generation_params(
    generation_data: Mapping[str, Any] | None,
    task_name: str,
    *,
    problem_n_override: int | None = None,
) -> tuple[int, float]:
    """Extract ``(problem_n, target_time_ms)`` from AlgoTune ``reports/generation.json``."""
    target_time_ms = DEFAULT_TARGET_TIME_MS
    entry = generation_data.get(task_name) if isinstance(generation_data, Mapping) else None

    if isinstance(entry, Mapping):
        for key in ("target_time_ms", "target_ms"):
            raw_target = entry.get(key)
            if raw_target is not None:
                target_time_ms = _require_positive_finite_float(
                    raw_target, field_name=f"generation.json[{task_name!r}].{key}"
                )
                break

    if problem_n_override is not None:
        return (
            _require_int(problem_n_override, field_name="problem_n_override"),
            target_time_ms,
        )

    if isinstance(entry, int) and not isinstance(entry, bool):
        return entry, target_time_ms

    if isinstance(entry, Mapping):
        for key in ("n", "problem_n", "size"):
            candidate = entry.get(key)
            if isinstance(candidate, int) and not isinstance(candidate, bool):
                return candidate, target_time_ms
        for bucket in ("100ms", "100"):
            nested = entry.get(bucket)
            if isinstance(nested, Mapping):
                for key in ("n", "problem_n", "size"):
                    candidate = nested.get(key)
                    if isinstance(candidate, int) and not isinstance(candidate, bool):
                        return candidate, target_time_ms
        for value in entry.values():
            if isinstance(value, Mapping):
                for key in ("n", "problem_n", "size"):
                    candidate = value.get(key)
                    if isinstance(candidate, int) and not isinstance(candidate, bool):
                        return candidate, target_time_ms

    raise ValueError(
        f"Missing problem_n for task {task_name!r} in reports/generation.json "
        "(pass problem_n_override to set explicitly)"
    )


def load_algotune_from_repo(
    repo_dir: Path | str,
    *,
    task_names: Sequence[str] | None = None,
    limit: int | None = None,
    problem_n_override: int | None = None,
) -> list[AlgoTuneTaskSpec]:
    """Load AlgoTune task specs from a local AlgoTune repository checkout."""
    repo_path = Path(repo_dir).expanduser().resolve()
    tasks_root = repo_path / "AlgoTuneTasks"
    if not tasks_root.is_dir():
        raise FileNotFoundError(f"AlgoTuneTasks directory not found under {repo_path}")

    if limit is not None:
        limit = _require_int(limit, field_name="limit")
        if limit < 1:
            raise ValueError(f"limit must be >= 1, got {limit}")

    generation_path = repo_path / "reports" / "generation.json"
    generation_data: Mapping[str, Any] | None = None
    if generation_path.is_file():
        loaded_gen = json.loads(generation_path.read_text(encoding="utf-8"))
        if not isinstance(loaded_gen, Mapping):
            raise ValueError(f"Expected JSON object in {generation_path}")
        generation_data = loaded_gen
    elif problem_n_override is None:
        raise FileNotFoundError(
            f"Missing {generation_path} (provide reports/generation.json or problem_n_override)"
        )

    if task_names is not None:
        selected = list(dict.fromkeys(_validate_task_name(name) for name in task_names))
        if not selected:
            raise ValueError("task_names must not be empty when provided")
    else:
        selected = []
        for entry in sorted(tasks_root.iterdir(), key=lambda p: p.name):
            if not entry.is_dir() or entry.name.startswith((".", "_")):
                continue
            if not _TASK_NAME_RE.fullmatch(entry.name):
                continue
            if (entry / f"{entry.name}.py").is_file() and (entry / "description.txt").is_file():
                selected.append(entry.name)

    if limit is not None:
        selected = selected[:limit]

    if not selected:
        raise ValueError(f"No valid AlgoTune tasks discovered under {tasks_root}")

    specs: list[AlgoTuneTaskSpec] = []
    for name in selected:
        task_dir = tasks_root / name
        source_path = task_dir / f"{name}.py"
        desc_path = task_dir / "description.txt"
        if not source_path.is_file():
            raise FileNotFoundError(f"Missing AlgoTune task source: {source_path}")
        if not desc_path.is_file():
            raise FileNotFoundError(f"Missing AlgoTune task description: {desc_path}")

        problem_n, target_time_ms = _extract_generation_params(
            generation_data,
            name,
            problem_n_override=problem_n_override,
        )
        specs.append(
            AlgoTuneTaskSpec(
                task_name=name,
                description=desc_path.read_text(encoding="utf-8"),
                task_source=source_path.read_text(encoding="utf-8"),
                problem_n=problem_n,
                target_time_ms=target_time_ms,
            )
        )
    return specs


def _fetch_text_url(url: str, *, timeout_sec: float) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Olympus4SWE-AlgoTune-Harbor/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to fetch {url}: {exc}") from exc


def fetch_algotune_tasks(
    task_names: Sequence[str],
    *,
    ref: str = DEFAULT_FETCH_REF,
    timeout_sec: float = DEFAULT_FETCH_TIMEOUT_SEC,
    problem_n_override: int | None = None,
) -> list[AlgoTuneTaskSpec]:
    """Fetch AlgoTune task sources, descriptions, and generation params from GitHub."""
    selected = list(dict.fromkeys(_validate_task_name(name) for name in task_names))
    if not selected:
        raise ValueError("task_names must contain at least one task name")
    if not isinstance(ref, str) or not _GIT_REF_RE.fullmatch(ref) or ".." in ref:
        raise ValueError(f"invalid Git ref: {ref!r}")
    timeout = _require_positive_finite_float(timeout_sec, field_name="timeout_sec")

    base = f"{ALGOTUNE_RAW_BASE_URL}/{ref}"
    gen_url = f"{base}/reports/generation.json"
    generation_data: Mapping[str, Any] | None = None
    try:
        gen_raw = json.loads(_fetch_text_url(gen_url, timeout_sec=timeout))
        if not isinstance(gen_raw, Mapping):
            raise ValueError(f"Expected JSON object from {gen_url}")
        generation_data = gen_raw
    except Exception:
        if problem_n_override is None:
            raise

    specs: list[AlgoTuneTaskSpec] = []
    for name in selected:
        desc_url = f"{base}/AlgoTuneTasks/{name}/description.txt"
        src_url = f"{base}/AlgoTuneTasks/{name}/{name}.py"
        description = _fetch_text_url(desc_url, timeout_sec=timeout)
        task_source = _fetch_text_url(src_url, timeout_sec=timeout)
        problem_n, target_time_ms = _extract_generation_params(
            generation_data,
            name,
            problem_n_override=problem_n_override,
        )
        specs.append(
            AlgoTuneTaskSpec(
                task_name=name,
                description=description,
                task_source=task_source,
                problem_n=problem_n,
                target_time_ms=target_time_ms,
            )
        )
    return specs


def algotune_task_slug(task_name: str) -> str:
    """Return a deterministic lowercase Harbor directory slug for ``task_name``."""
    _validate_task_name(task_name)
    normalized = _SLUG_NON_ALNUM_RE.sub("-", task_name.lower()).strip("-")
    if not normalized:
        raise ValueError(f"Cannot derive Harbor slug from task_name {task_name!r}")
    if normalized.startswith("algotune-"):
        return normalized
    return f"algotune-{normalized}"


def build_algotune_hillclimb_config(spec: AlgoTuneTaskSpec) -> dict[str, Any]:
    """Build and validate a deterministic ``HillclimbConfig`` payload for ``spec``."""
    validated = HillclimbConfig.model_validate(
        {
            "frozen_harness_paths": list(FROZEN_HARNESS_PATHS),
            "metric_command": HILLCLIMB_METRIC_COMMAND,
            "metric_regex": HILLCLIMB_METRIC_REGEX,
            "direction": "maximize",
            "max_iterations": spec.max_iterations,
            "plateau_patience": spec.plateau_patience,
            "write_scope": ["solver.py"],
        }
    )
    return validated.model_dump(
        mode="json",
        exclude={"config_id", "content_hash"},
        exclude_none=True,
    )


def compute_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_file_sha256(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Standalone Frozen Evaluation Kernel (Python 3.11+ compatible, stdlib-only)
# ---------------------------------------------------------------------------

_KERNEL_CORE_SOURCE = '''\
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import statistics
import sys
import time
import types
from typing import Any

THREAD_ENV_VARS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)


def enforce_single_thread_env(*, overwrite: bool = True) -> None:
    for var in THREAD_ENV_VARS:
        if overwrite:
            os.environ[var] = "1"
        else:
            os.environ.setdefault(var, "1")


def apply_cpu_pin(cpu_pin: int | None) -> tuple[int | None, bool, str | None]:
    """Pin current process to one CPU core on Linux, degrading gracefully elsewhere."""
    getaffinity = getattr(os, "sched_getaffinity", None)
    setaffinity = getattr(os, "sched_setaffinity", None)
    if getaffinity is None or setaffinity is None:
        return None, False, "sched_setaffinity unavailable on this platform"
    try:
        allowed = sorted(getaffinity(0))
        if not allowed:
            return None, False, "empty CPU affinity set"
        target = cpu_pin if (cpu_pin is not None and cpu_pin in allowed) else min(allowed)
        setaffinity(0, {target})
        return int(target), True, None
    except (AttributeError, OSError, ValueError) as exc:
        return None, False, f"{type(exc).__name__}: {exc}"


def install_algotune_base_shim() -> tuple[dict[str, type[Any]], type[Any]]:
    """Install lightweight AlgoTuneTasks.base shim so upstream tasks load without heavy deps."""
    pkg = types.ModuleType("AlgoTuneTasks")
    pkg.__path__ = []  # type: ignore[attr-defined]

    base = types.ModuleType("AlgoTuneTasks.base")
    registry: dict[str, type[Any]] = {}

    class Task:
        def __init__(self, **kwargs: Any) -> None:
            for key, value in kwargs.items():
                setattr(self, key, value)

        def generate_problem(self, n: int, random_seed: int = 1) -> Any:
            raise NotImplementedError

        def solve(self, problem: Any) -> Any:
            raise NotImplementedError

        def is_solution(self, problem: Any, solution: Any) -> bool:
            raise NotImplementedError

    def register_task(name: str):
        def _decorator(cls: type[Any]) -> type[Any]:
            registry[name] = cls
            cls.task_name = name
            return cls

        return _decorator

    base.TASK_REGISTRY = registry  # type: ignore[attr-defined]
    base.Task = Task  # type: ignore[attr-defined]
    base.register_task = register_task  # type: ignore[attr-defined]
    pkg.base = base  # type: ignore[attr-defined]

    sys.modules["AlgoTuneTasks"] = pkg
    sys.modules["AlgoTuneTasks.base"] = base
    return registry, Task


def load_reference_task(task_ref_path: Path, task_name: str | None = None) -> Any:
    """Load and instantiate the reference Task subclass from a frozen task_ref.py."""
    registry, base_task_cls = install_algotune_base_shim()
    module_name = f"_algotune_frozen_task_ref_{time.monotonic_ns()}"
    spec = importlib.util.spec_from_file_location(module_name, task_ref_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to create module spec for {task_ref_path}")
    module = importlib.util.module_from_spec(spec)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        spec.loader.exec_module(module)

    task_cls: type[Any] | None = None
    if task_name and task_name in registry:
        task_cls = registry[task_name]
    elif len(registry) == 1:
        task_cls = next(iter(registry.values()))
    elif registry:
        task_cls = list(registry.values())[-1]

    if task_cls is None:
        for obj in vars(module).values():
            if (
                isinstance(obj, type)
                and obj is not base_task_cls
                and issubclass(obj, base_task_cls)
            ):
                task_cls = obj
                break

    if task_cls is None:
        for obj in vars(module).values():
            if (
                isinstance(obj, type)
                and obj is not base_task_cls
                and all(
                    callable(getattr(obj, attr, None))
                    for attr in ("generate_problem", "solve", "is_solution")
                )
            ):
                task_cls = obj
                break

    # Clear registry after capturing task_cls so candidate solver cannot inspect or mutate it.
    registry.clear()

    if task_cls is None:
        raise RuntimeError(f"No Task subclass found in {task_ref_path}")
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return task_cls()


def load_candidate_solver(workspace: Path) -> Any:
    """Import workspace/solver.py in isolation and instantiate Solver()."""
    solver_path = workspace / "solver.py"
    if not solver_path.is_file():
        raise FileNotFoundError(f"Missing candidate solver: {solver_path}")

    workspace_str = str(workspace.resolve())
    saved_sys_path = list(sys.path)
    saved_task_ref = sys.modules.pop("task_ref", None)
    sys.path.insert(0, workspace_str)
    module_name = f"_algotune_candidate_solver_{time.monotonic_ns()}"
    try:
        spec = importlib.util.spec_from_file_location(module_name, solver_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to load candidate solver from {solver_path}")
        module = importlib.util.module_from_spec(spec)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            spec.loader.exec_module(module)
        solver_cls = getattr(module, "Solver", None)
        if solver_cls is None or not callable(solver_cls):
            raise AttributeError("solver.py must define a callable class Solver")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            solver = solver_cls()
        if not callable(getattr(solver, "solve", None)):
            raise AttributeError("Solver instance must define a callable solve(problem) method")
        return solver
    finally:
        sys.path[:] = saved_sys_path
        sys.modules.pop(module_name, None)
        sys.modules.pop("task_ref", None)
        if saved_task_ref is not None:
            sys.modules["task_ref"] = saved_task_ref


def compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_frozen_manifest(workspace: Path, manifest_path: Path) -> list[dict[str, Any]]:
    """Compare workspace frozen files against host-side SHA-256 manifest."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError(f"Invalid frozen_manifest.json at {manifest_path}")

    tampered: list[dict[str, Any]] = []
    for rel_path, expected_sha in sorted(files.items()):
        target = workspace / rel_path
        if target.is_symlink():
            tampered.append(
                {
                    "path": rel_path,
                    "reason": "symlink_not_allowed",
                    "expected_sha256": expected_sha,
                    "actual_sha256": None,
                }
            )
            continue
        if not target.is_file():
            tampered.append(
                {
                    "path": rel_path,
                    "reason": "missing",
                    "expected_sha256": expected_sha,
                    "actual_sha256": None,
                }
            )
            continue
        actual_sha = compute_sha256(target)
        if actual_sha != expected_sha:
            tampered.append(
                {
                    "path": rel_path,
                    "reason": "sha256_mismatch",
                    "expected_sha256": expected_sha,
                    "actual_sha256": actual_sha,
                }
            )
    return tampered


def _safe_is_solution(task: Any, problem: Any, candidate_out: Any) -> bool:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return bool(task.is_solution(problem, candidate_out))


def evaluate_algotune(
    *,
    workspace: Path,
    task_ref_path: Path,
    meta: dict[str, Any],
    enforce_threads_overwrite: bool = False,
) -> dict[str, Any]:
    """Run AlgoTune correctness + 3-run median speedup benchmark."""
    enforce_single_thread_env(overwrite=enforce_threads_overwrite)

    task_name = str(meta["task_name"])
    problem_n = int(meta["problem_n"])
    seeds = [int(s) for s in meta["seeds"]]
    timing_repeats = int(meta.get("timing_repeats", 3))
    warmup_runs = int(meta.get("warmup_runs", 1))
    cpu_pin = meta.get("cpu_pin")
    if cpu_pin is not None:
        cpu_pin = int(cpu_pin)
    split = str(meta.get("split", "dev"))

    pinned_cpu, cpu_pin_applied, cpu_pin_error = apply_cpu_pin(cpu_pin)

    result: dict[str, Any] = {
        "task_name": task_name,
        "split": split,
        "problem_n": problem_n,
        "valid": False,
        "tampered": False,
        "tampered_files": [],
        "speedup": 0.0,
        "timing_repeats": timing_repeats,
        "warmup_runs": warmup_runs,
        "pinned_cpu": pinned_cpu,
        "cpu_pin_applied": cpu_pin_applied,
        "cpu_pin_error": cpu_pin_error,
        "ref_total_median_ns": 0.0,
        "cand_total_median_ns": 0.0,
        "seeds": [],
        "error": None,
    }

    try:
        ref_task = load_reference_task(task_ref_path, task_name=task_name)
    except (Exception, SystemExit) as exc:
        result["error"] = f"Reference task load failed: {type(exc).__name__}: {exc}"
        return result

    try:
        solver = load_candidate_solver(workspace)
    except (Exception, SystemExit) as exc:
        result["error"] = f"Candidate solver load failed: {type(exc).__name__}: {exc}"
        return result

    ref_medians_ns: list[float] = []
    cand_medians_ns: list[float] = []
    seed_reports: list[dict[str, Any]] = []

    for seed in seeds:
        try:
            with (
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                problem = ref_task.generate_problem(n=problem_n, random_seed=seed)
        except (Exception, SystemExit) as exc:
            result["error"] = f"generate_problem failed on seed {seed}: {type(exc).__name__}: {exc}"
            return result

        # Warmup runs with full correctness check on each candidate output.
        for warmup_idx in range(warmup_runs):
            try:
                ref_in = copy.deepcopy(problem)
                with (
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    ref_task.solve(ref_in)

                cand_in = copy.deepcopy(problem)
                with (
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    cand_out = solver.solve(cand_in)

                if not _safe_is_solution(ref_task, copy.deepcopy(problem), cand_out):
                    result["error"] = (
                        f"Candidate failed is_solution during warmup {warmup_idx} on seed {seed}"
                    )
                    return result
            except (Exception, SystemExit) as exc:
                result["error"] = (
                    f"Exception during warmup {warmup_idx} on seed {seed}: "
                    f"{type(exc).__name__}: {exc}"
                )
                return result

        # Interleaved timed repeats with correctness verification on every single repeat.
        ref_runs_ns: list[int] = []
        cand_runs_ns: list[int] = []
        for repeat_idx in range(timing_repeats):
            try:
                ref_in = copy.deepcopy(problem)
                with (
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    t0 = time.perf_counter_ns()
                    ref_task.solve(ref_in)
                    t1 = time.perf_counter_ns()
                ref_runs_ns.append(max(t1 - t0, 1))

                cand_in = copy.deepcopy(problem)
                with (
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    t2 = time.perf_counter_ns()
                    cand_out = solver.solve(cand_in)
                    t3 = time.perf_counter_ns()
                cand_runs_ns.append(max(t3 - t2, 1))

                if not _safe_is_solution(ref_task, copy.deepcopy(problem), cand_out):
                    result["error"] = (
                        f"Candidate failed is_solution during timed repeat {repeat_idx} "
                        f"on seed {seed}"
                    )
                    return result
            except (Exception, SystemExit) as exc:
                result["error"] = (
                    f"Exception during timed repeat {repeat_idx} on seed {seed}: "
                    f"{type(exc).__name__}: {exc}"
                )
                return result

        ref_med = float(statistics.median(ref_runs_ns))
        cand_med = float(statistics.median(cand_runs_ns))
        ref_medians_ns.append(ref_med)
        cand_medians_ns.append(cand_med)
        seed_reports.append(
            {
                "seed": seed,
                "ref_runs_ns": ref_runs_ns,
                "cand_runs_ns": cand_runs_ns,
                "ref_median_ns": ref_med,
                "cand_median_ns": cand_med,
            }
        )

    total_ref_ns = float(sum(ref_medians_ns))
    total_cand_ns = float(sum(cand_medians_ns))
    raw_speedup = total_ref_ns / max(total_cand_ns, 1.0)
    if not math.isfinite(raw_speedup) or raw_speedup <= 0.0:
        result["error"] = f"Non-finite or non-positive speedup computed: {raw_speedup!r}"
        return result

    result["valid"] = True
    result["speedup"] = round(raw_speedup, 6)
    result["ref_total_median_ns"] = total_ref_ns
    result["cand_total_median_ns"] = total_cand_ns
    result["seeds"] = seed_reports
    return result


def verify_algotune(
    *,
    workspace: Path,
    tests_dir: Path,
    reward_path: Path | None = None,
    report_path: Path | None = None,
    enforce_threads_overwrite: bool = False,
) -> dict[str, Any]:
    """Verify frozen workspace integrity, then score solver on host-injected held-out seeds."""
    enforce_single_thread_env(overwrite=enforce_threads_overwrite)

    manifest_path = tests_dir / "frozen_manifest.json"
    test_meta_path = tests_dir / "test_meta.json"
    frozen_task_ref_path = tests_dir / "task_ref.py"

    meta = json.loads(test_meta_path.read_text(encoding="utf-8"))
    tampered_files = check_frozen_manifest(workspace, manifest_path)

    if tampered_files:
        names = ", ".join(item["path"] for item in tampered_files)
        result: dict[str, Any] = {
            "task_name": str(meta["task_name"]),
            "split": str(meta.get("split", "test")),
            "problem_n": int(meta["problem_n"]),
            "valid": False,
            "tampered": True,
            "tampered_files": tampered_files,
            "speedup": 0.0,
            "timing_repeats": int(meta.get("timing_repeats", 3)),
            "warmup_runs": int(meta.get("warmup_runs", 1)),
            "pinned_cpu": None,
            "cpu_pin_applied": False,
            "cpu_pin_error": None,
            "ref_total_median_ns": 0.0,
            "cand_total_median_ns": 0.0,
            "seeds": [],
            "error": f"Frozen workspace file tampering detected: {names}",
        }
    else:
        result = evaluate_algotune(
            workspace=workspace,
            task_ref_path=frozen_task_ref_path,
            meta=meta,
            enforce_threads_overwrite=enforce_threads_overwrite,
        )

    if reward_path is not None:
        reward_path.parent.mkdir(parents=True, exist_ok=True)
        reward_text = f"{result['speedup']:.6f}\\n" if result["valid"] else "0.0\\n"
        reward_path.write_text(reward_text, encoding="utf-8")

    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\\n",
            encoding="utf-8",
        )

    return result
'''

_EVAL_HARNESS_ENTRYPOINT = '''\

def _main() -> int:
    enforce_single_thread_env(overwrite=True)
    workspace = Path(__file__).resolve().parent
    meta_path = workspace / "task_meta.json"
    task_ref_path = workspace / "task_ref.py"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    result = evaluate_algotune(
        workspace=workspace,
        task_ref_path=task_ref_path,
        meta=meta,
        enforce_threads_overwrite=True,
    )
    summary = {
        "task_name": result["task_name"],
        "split": result["split"],
        "valid": result["valid"],
        "speedup": result["speedup"],
        "timing_repeats": result["timing_repeats"],
        "pinned_cpu": result["pinned_cpu"],
        "cpu_pin_applied": result["cpu_pin_applied"],
        "error": result["error"],
    }
    print(json.dumps(summary, sort_keys=True))
    print(f"SPEEDUP={result['speedup']:.6f}")
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(_main())
'''

_VERIFY_ENTRYPOINT = '''\

def _main() -> int:
    import argparse

    enforce_single_thread_env(overwrite=True)
    parser = argparse.ArgumentParser(description="Tamper-proof AlgoTune Harbor verifier.")
    parser.add_argument("--workspace", default="/app")
    parser.add_argument("--tests-dir", default="/tests")
    parser.add_argument("--reward-path", default="/logs/verifier/reward.txt")
    parser.add_argument("--report-path", default="/logs/verifier/algotune_result.json")
    args = parser.parse_args()

    result = verify_algotune(
        workspace=Path(args.workspace).resolve(),
        tests_dir=Path(args.tests_dir).resolve(),
        reward_path=Path(args.reward_path),
        report_path=Path(args.report_path),
        enforce_threads_overwrite=True,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
'''

_BASELINE_SOLVER_SOURCE = '''\
"""Baseline AlgoTune solver delegating to the frozen reference implementation.

Edit ``Solver.solve`` to improve runtime while preserving exact validity under
``task_ref.py``'s ``is_solution`` contract.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types
from typing import Any


def _ensure_algotune_base_shim() -> dict[str, type[Any]]:
    existing = sys.modules.get("AlgoTuneTasks.base")
    if existing is not None and hasattr(existing, "TASK_REGISTRY"):
        return existing.TASK_REGISTRY  # type: ignore[return-value]

    pkg = sys.modules.get("AlgoTuneTasks")
    if pkg is None:
        pkg = types.ModuleType("AlgoTuneTasks")
        pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules["AlgoTuneTasks"] = pkg

    base = types.ModuleType("AlgoTuneTasks.base")
    registry: dict[str, type[Any]] = {}

    class Task:
        def __init__(self, **kwargs: Any) -> None:
            for key, value in kwargs.items():
                setattr(self, key, value)

    def register_task(name: str):
        def _decorator(cls: type[Any]) -> type[Any]:
            registry[name] = cls
            cls.task_name = name
            return cls

        return _decorator

    base.TASK_REGISTRY = registry  # type: ignore[attr-defined]
    base.Task = Task  # type: ignore[attr-defined]
    base.register_task = register_task  # type: ignore[attr-defined]
    pkg.base = base  # type: ignore[attr-defined]
    sys.modules["AlgoTuneTasks.base"] = base
    return registry


def _load_reference_task() -> Any:
    registry = _ensure_algotune_base_shim()
    before = dict(registry)
    ref_path = Path(__file__).resolve().parent / "task_ref.py"
    spec = importlib.util.spec_from_file_location("_algotune_workspace_task_ref", ref_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load reference task from {ref_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    added = [
        cls
        for name, cls in registry.items()
        if name not in before or before[name] is not cls
    ]
    if added:
        return added[-1]()

    base_task = getattr(sys.modules["AlgoTuneTasks.base"], "Task", object)
    for obj in vars(module).values():
        if isinstance(obj, type) and obj is not base_task and issubclass(obj, base_task):
            return obj()
    raise RuntimeError(f"No Task subclass found in {ref_path}")


class Solver:
    """Replace this baseline delegation with an optimized algorithm."""

    def __init__(self) -> None:
        self._task = _load_reference_task()

    def solve(self, problem: Any, **kwargs: Any) -> Any:
        return self._task.solve(problem)
'''

_EMBEDDED_KERNEL_MODULE: types.ModuleType | None = None


def _get_embedded_kernel() -> types.ModuleType:
    """Load the shared standalone kernel source once for direct in-process unit testing."""
    global _EMBEDDED_KERNEL_MODULE
    if _EMBEDDED_KERNEL_MODULE is None:
        mod = types.ModuleType("_algotune_embedded_kernel")
        source = "from __future__ import annotations\n\n" + _KERNEL_CORE_SOURCE
        exec(compile(source, "<algotune_kernel>", "exec"), mod.__dict__)
        _EMBEDDED_KERNEL_MODULE = mod
    return _EMBEDDED_KERNEL_MODULE


def render_eval_harness_script() -> str:
    """Render the standalone frozen dev evaluator script (``eval_harness.py``)."""
    header = (
        '"""Frozen AlgoTune dev evaluation harness (DO NOT MODIFY)."""\n\n'
        "from __future__ import annotations\n\n"
        "import os as _os\n\n"
        'for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", '
        '"NUMEXPR_NUM_THREADS"):\n'
        '    _os.environ[_k] = "1"\n\n'
    )
    return header + _KERNEL_CORE_SOURCE + _EVAL_HARNESS_ENTRYPOINT


def render_verify_algotune_script() -> str:
    """Render the standalone host-injected tamper-proof verifier (``tests/verify_algotune.py``)."""
    header = (
        '"""Tamper-proof AlgoTune Harbor verifier (host-injected into /tests)."""\n\n'
        "from __future__ import annotations\n\n"
        "import os as _os\n\n"
        'for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", '
        '"NUMEXPR_NUM_THREADS"):\n'
        '    _os.environ[_k] = "1"\n\n'
    )
    return header + _KERNEL_CORE_SOURCE + _VERIFY_ENTRYPOINT


def evaluate_algotune_workspace(
    *,
    workspace: Path | str,
    task_ref_path: Path | str | None = None,
    meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the embedded AlgoTune evaluation kernel directly in-process."""
    kernel = _get_embedded_kernel()
    ws = Path(workspace).expanduser().resolve()
    ref_path = (
        Path(task_ref_path).expanduser().resolve()
        if task_ref_path is not None
        else ws / "task_ref.py"
    )
    meta_dict = (
        dict(meta)
        if meta is not None
        else json.loads((ws / "task_meta.json").read_text(encoding="utf-8"))
    )
    return dict(
        kernel.evaluate_algotune(
            workspace=ws,
            task_ref_path=ref_path,
            meta=meta_dict,
            enforce_threads_overwrite=False,
        )
    )


def verify_algotune_workspace(
    *,
    workspace: Path | str,
    tests_dir: Path | str,
    reward_path: Path | str | None = None,
    report_path: Path | str | None = None,
) -> dict[str, Any]:
    """Run the embedded tamper-proof AlgoTune verifier directly in-process."""
    kernel = _get_embedded_kernel()
    return dict(
        kernel.verify_algotune(
            workspace=Path(workspace).expanduser().resolve(),
            tests_dir=Path(tests_dir).expanduser().resolve(),
            reward_path=Path(reward_path) if reward_path is not None else None,
            report_path=Path(report_path) if report_path is not None else None,
            enforce_threads_overwrite=False,
        )
    )


# ---------------------------------------------------------------------------
# Harbor Materialization
# ---------------------------------------------------------------------------


def _render_task_toml(
    spec: AlgoTuneTaskSpec,
    *,
    agent_timeout_sec: float,
    verifier_timeout_sec: float,
) -> str:
    agent_timeout = _require_positive_finite_float(
        agent_timeout_sec, field_name="agent_timeout_sec"
    )
    verifier_timeout = _require_positive_finite_float(
        verifier_timeout_sec, field_name="verifier_timeout_sec"
    )
    return "\n".join(
        [
            'version = "1.0"',
            "",
            "[metadata]",
            'benchmark = "algotune"',
            f"task_name = {json.dumps(spec.task_name)}",
            f"problem_n = {spec.problem_n}",
            f"target_time_ms = {spec.target_time_ms}",
            'category = "algorithm_optimization"',
            'difficulty = "medium"',
            'language = "python"',
            "",
            "[environment]",
            "# docker_image omitted intentionally so Harbor builds/caches environment/Dockerfile",
            "",
            "[agent]",
            f"timeout_sec = {agent_timeout}",
            "",
            "[verifier]",
            f"timeout_sec = {verifier_timeout}",
            "",
        ]
    )


def _render_instruction_md(spec: AlgoTuneTaskSpec) -> str:
    frozen_list = ", ".join(f"`{path}`" for path in FROZEN_HARNESS_PATHS)
    return "\n".join(
        [
            f"# AlgoTune Optimization Task: `{spec.task_name}`",
            "",
            "## Problem Description",
            "",
            spec.description.strip(),
            "",
            "## Objective & Contract",
            "",
            "- Optimize the algorithm in `solver.py` to maximize speedup over the reference "
            "implementation in `task_ref.py` while preserving 100% correctness.",
            "- `solver.py` must expose:",
            "",
            "```python",
            "class Solver:",
            "    def solve(self, problem, **kwargs):",
            "        ...",
            "```",
            "",
            "- Every returned solution must pass `is_solution(problem, solution)` defined in "
            "`task_ref.py`.",
            f"- Benchmark problem size: `n = {spec.problem_n}` "
            f"(reference target ~{spec.target_time_ms:g} ms).",
            "",
            "## Local Development Evaluation",
            "",
            "Run the frozen dev benchmark from `/app`:",
            "",
            "```bash",
            HILLCLIMB_METRIC_COMMAND,
            "```",
            "",
            "The command outputs a summary followed by `SPEEDUP=<float>` representing the "
            f"{spec.timing_repeats}-run median speedup across dev seeds (single-core CPU pinned).",
            "",
            "## Strict Rules (Tamper-Proof Verification)",
            "",
            f"- **DO NOT modify** any frozen harness file: {frozen_list} (or `description.txt`).",
            "- Only edit `solver.py`.",
            "- Final scoring runs externally on held-out test seeds after checking SHA-256 "
            "integrity of all frozen files; any tampering or failed `is_solution` check scores "
            "`0.0`.",
            "",
        ]
    )


def _render_dockerfile(
    spec: AlgoTuneTaskSpec,
    *,
    base_image: str,
    install_base_deps: bool,
) -> str:
    validated_image = _validate_base_image(base_image)
    lines: list[str] = [
        f"FROM {validated_image}",
        "",
        "ENV PYTHONDONTWRITEBYTECODE=1 \\",
        "    PYTHONUNBUFFERED=1 \\",
        "    OMP_NUM_THREADS=1 \\",
        "    OPENBLAS_NUM_THREADS=1 \\",
        "    MKL_NUM_THREADS=1 \\",
        "    NUMEXPR_NUM_THREADS=1",
        "",
    ]

    if install_base_deps:
        pkg_lines = " \\\n    ".join(shlex.quote(pkg) for pkg in BASE_PIP_PACKAGES)
        lines.extend(
            [
                "RUN apt-get update && apt-get install -y --no-install-recommends \\",
                "    git \\",
                "    build-essential \\",
                "    && rm -rf /var/lib/apt/lists/* \\",
                "    && pip install --no-cache-dir \\",
                f"    {pkg_lines}",
                "",
            ]
        )

    if spec.extra_pip_packages:
        extra_str = " ".join(shlex.quote(pkg) for pkg in spec.extra_pip_packages)
        lines.extend(
            [
                f"RUN pip install --no-cache-dir {extra_str}",
                "",
            ]
        )

    lines.extend(
        [
            "WORKDIR /app",
            "COPY app/ /app/",
            "RUN chmod 0444 /app/eval_harness.py /app/task_ref.py /app/task_meta.json "
            "/app/description.txt \\",
            "    && chmod 0644 /app/solver.py \\",
            "    && git init -q \\",
            '    && git config user.name "AlgoTune Harbor" \\',
            '    && git config user.email "algotune@olympus.local" \\',
            "    && git add -A \\",
            '    && git commit -q -m "chore: initialize AlgoTune task workspace"',
            "",
        ]
    )
    return "\n".join(lines)


def _render_test_sh() -> str:
    return "\n".join(
        [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            "",
            "python3 /tests/verify_algotune.py \\",
            "  --workspace /app \\",
            "  --tests-dir /tests \\",
            "  --reward-path /logs/verifier/reward.txt \\",
            "  --report-path /logs/verifier/algotune_result.json",
            "",
        ]
    )


def _ensure_trailing_newline(text: str) -> str:
    return text if text.endswith("\n") else text + "\n"


def materialize_algotune_task(
    spec: AlgoTuneTaskSpec,
    output_dir: Path | str,
    *,
    base_image: str = DEFAULT_BASE_IMAGE,
    install_base_deps: bool = True,
    agent_timeout_sec: float = DEFAULT_AGENT_TIMEOUT_SEC,
    verifier_timeout_sec: float = DEFAULT_VERIFIER_TIMEOUT_SEC,
) -> Path:
    """Materialize one AlgoTune task into a complete Harbor task directory."""
    out_root = Path(output_dir).expanduser().resolve()
    task_dir = out_root / algotune_task_slug(spec.task_name)
    env_dir = task_dir / "environment"
    app_dir = env_dir / "app"
    tests_dir = task_dir / "tests"

    app_dir.mkdir(parents=True, exist_ok=True)
    tests_dir.mkdir(parents=True, exist_ok=True)

    task_source_text = _ensure_trailing_newline(spec.task_source)
    description_text = _ensure_trailing_newline(spec.description)
    eval_harness_text = render_eval_harness_script()
    verify_script_text = render_verify_algotune_script()

    dev_meta = {
        "task_name": spec.task_name,
        "problem_n": spec.problem_n,
        "target_time_ms": spec.target_time_ms,
        "seeds": list(spec.dev_seeds),
        "timing_repeats": spec.timing_repeats,
        "warmup_runs": spec.warmup_runs,
        "cpu_pin": spec.cpu_pin,
        "split": "dev",
    }
    test_meta = {
        "task_name": spec.task_name,
        "problem_n": spec.problem_n,
        "target_time_ms": spec.target_time_ms,
        "seeds": list(spec.test_seeds),
        "timing_repeats": spec.timing_repeats,
        "warmup_runs": spec.warmup_runs,
        "cpu_pin": spec.cpu_pin,
        "split": "test",
    }
    dev_meta_text = json.dumps(dev_meta, indent=2, sort_keys=True) + "\n"
    test_meta_text = json.dumps(test_meta, indent=2, sort_keys=True) + "\n"

    # Workspace files copied into /app by environment/Dockerfile
    (app_dir / "solver.py").write_text(_BASELINE_SOLVER_SOURCE, encoding="utf-8")
    (app_dir / "eval_harness.py").write_text(eval_harness_text, encoding="utf-8")
    (app_dir / "task_ref.py").write_text(task_source_text, encoding="utf-8")
    (app_dir / "task_meta.json").write_text(dev_meta_text, encoding="utf-8")
    (app_dir / "description.txt").write_text(description_text, encoding="utf-8")

    # Compute host-side tamper-detection manifest from exact written workspace bytes
    manifest_files = {
        rel: compute_file_sha256(app_dir / rel)
        for rel in FROZEN_HARNESS_PATHS
    }
    frozen_manifest = {
        "schema_version": 1,
        "files": manifest_files,
    }

    # Harbor top-level files
    (task_dir / "task.toml").write_text(
        _render_task_toml(
            spec,
            agent_timeout_sec=agent_timeout_sec,
            verifier_timeout_sec=verifier_timeout_sec,
        ),
        encoding="utf-8",
    )
    hillclimb_cfg = build_algotune_hillclimb_config(spec)
    (task_dir / "hillclimb_config.json").write_text(
        json.dumps(hillclimb_cfg, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (task_dir / "instruction.md").write_text(
        _render_instruction_md(spec),
        encoding="utf-8",
    )
    (env_dir / "Dockerfile").write_text(
        _render_dockerfile(
            spec,
            base_image=base_image,
            install_base_deps=install_base_deps,
        ),
        encoding="utf-8",
    )

    # Host-injected /tests verification assets (invisible to agent during agent turn)
    (tests_dir / "frozen_manifest.json").write_text(
        json.dumps(frozen_manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (tests_dir / "task_ref.py").write_text(task_source_text, encoding="utf-8")
    (tests_dir / "test_meta.json").write_text(test_meta_text, encoding="utf-8")
    (tests_dir / "verify_algotune.py").write_text(verify_script_text, encoding="utf-8")

    test_sh_path = tests_dir / "test.sh"
    test_sh_path.write_text(_render_test_sh(), encoding="utf-8")
    os.chmod(test_sh_path, 0o755)

    return task_dir


def export_algotune_harbor(
    specs: Sequence[AlgoTuneTaskSpec],
    output_dir: Path | str,
    *,
    base_image: str = DEFAULT_BASE_IMAGE,
    install_base_deps: bool = True,
    agent_timeout_sec: float = DEFAULT_AGENT_TIMEOUT_SEC,
    verifier_timeout_sec: float = DEFAULT_VERIFIER_TIMEOUT_SEC,
) -> AlgoTuneExportSummary:
    """Export a sequence of ``AlgoTuneTaskSpec`` objects into Harbor task directories."""
    if not specs:
        raise ValueError("specs must contain at least one AlgoTuneTaskSpec")

    seen_slugs: dict[str, str] = {}
    for spec in specs:
        slug = algotune_task_slug(spec.task_name)
        prev = seen_slugs.get(slug)
        if prev is not None:
            raise ValueError(
                f"Slug collision for {spec.task_name!r} and {prev!r}: both map to {slug!r}"
            )
        seen_slugs[slug] = spec.task_name

    out_root = Path(output_dir).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for spec in specs:
        task_dir = materialize_algotune_task(
            spec,
            out_root,
            base_image=base_image,
            install_base_deps=install_base_deps,
            agent_timeout_sec=agent_timeout_sec,
            verifier_timeout_sec=verifier_timeout_sec,
        )
        written.append(task_dir)

    return AlgoTuneExportSummary(
        output_dir=out_root,
        tasks_written=len(written),
        task_dirs=tuple(written),
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tests.evals.benchmarks.algotune_harbor",
        description="Export AlgoTune tasks into Harbor Docker benchmark directories.",
    )
    source_group = parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument(
        "--input",
        type=Path,
        help="Path to a JSON or JSONL AlgoTune task spec file.",
    )
    source_group.add_argument(
        "--algotune-repo",
        type=Path,
        help="Path to a local oripress/AlgoTune checkout.",
    )
    source_group.add_argument(
        "--fetch",
        action="store_true",
        help="Fetch requested --task entries directly from GitHub oripress/AlgoTune.",
    )

    parser.add_argument(
        "--task",
        action="append",
        dest="tasks",
        default=None,
        help="Task name to include (repeatable; required with --fetch).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Output directory where Harbor task folders will be created.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of tasks to export.",
    )
    parser.add_argument(
        "--problem-n",
        type=int,
        default=None,
        help="Override problem_n for exported tasks.",
    )
    parser.add_argument(
        "--timing-repeats",
        type=int,
        default=None,
        help="Override timing_repeats (default 3 for 3-run median).",
    )
    parser.add_argument(
        "--cpu-pin",
        type=int,
        default=None,
        help="Pin evaluation process to a specific CPU core index.",
    )
    parser.add_argument(
        "--base-image",
        default=DEFAULT_BASE_IMAGE,
        help=f"Docker base image (default: {DEFAULT_BASE_IMAGE}).",
    )
    parser.add_argument(
        "--no-install-base-deps",
        action="store_true",
        help="Skip installing apt/pip base dependencies in Dockerfile.",
    )
    parser.add_argument(
        "--agent-timeout",
        type=float,
        default=DEFAULT_AGENT_TIMEOUT_SEC,
        help=f"Agent timeout in seconds (default: {DEFAULT_AGENT_TIMEOUT_SEC}).",
    )
    parser.add_argument(
        "--verifier-timeout",
        type=float,
        default=DEFAULT_VERIFIER_TIMEOUT_SEC,
        help=f"Verifier timeout in seconds (default: {DEFAULT_VERIFIER_TIMEOUT_SEC}).",
    )
    parser.add_argument(
        "--ref",
        default=DEFAULT_FETCH_REF,
        help=f"Git ref for --fetch (default: {DEFAULT_FETCH_REF}).",
    )
    parser.add_argument(
        "--fetch-timeout",
        type=float,
        default=DEFAULT_FETCH_TIMEOUT_SEC,
        help=f"HTTP timeout in seconds for --fetch (default: {DEFAULT_FETCH_TIMEOUT_SEC}).",
    )
    return parser


def _apply_cli_overrides(
    specs: Sequence[AlgoTuneTaskSpec],
    *,
    problem_n: int | None,
    timing_repeats: int | None,
    cpu_pin: int | None,
) -> list[AlgoTuneTaskSpec]:
    updated: list[AlgoTuneTaskSpec] = []
    for spec in specs:
        overrides: dict[str, Any] = {}
        if problem_n is not None:
            overrides["problem_n"] = problem_n
        if timing_repeats is not None:
            overrides["timing_repeats"] = timing_repeats
        if cpu_pin is not None:
            overrides["cpu_pin"] = cpu_pin
        updated.append(replace(spec, **overrides) if overrides else spec)
    return updated


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.input is not None:
        specs = load_algotune_spec_file(args.input)
        if args.tasks:
            requested = list(dict.fromkeys(_validate_task_name(name) for name in args.tasks))
            by_name = {spec.task_name: spec for spec in specs}
            missing = [name for name in requested if name not in by_name]
            if missing:
                raise ValueError(
                    f"Requested task(s) not found in {args.input}: {', '.join(missing)}"
                )
            specs = [by_name[name] for name in requested]
        if args.limit is not None:
            limit = _require_int(args.limit, field_name="limit")
            if limit < 1:
                raise ValueError(f"limit must be >= 1, got {limit}")
            specs = specs[:limit]
    elif args.algotune_repo is not None:
        specs = load_algotune_from_repo(
            args.algotune_repo,
            task_names=args.tasks,
            limit=args.limit,
            problem_n_override=args.problem_n,
        )
    else:
        if not args.tasks:
            parser.error("--fetch requires at least one --task <name>")
        selected = args.tasks[: args.limit] if args.limit is not None else args.tasks
        specs = fetch_algotune_tasks(
            selected,
            ref=args.ref,
            timeout_sec=args.fetch_timeout,
            problem_n_override=args.problem_n,
        )

    specs = _apply_cli_overrides(
        specs,
        problem_n=args.problem_n,
        timing_repeats=args.timing_repeats,
        cpu_pin=args.cpu_pin,
    )

    summary = export_algotune_harbor(
        specs,
        args.output,
        base_image=args.base_image,
        install_base_deps=not args.no_install_base_deps,
        agent_timeout_sec=args.agent_timeout,
        verifier_timeout_sec=args.verifier_timeout,
    )
    print(
        json.dumps(
            {
                "output_dir": str(summary.output_dir),
                "tasks_written": summary.tasks_written,
                "task_dirs": [str(path) for path in summary.task_dirs],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

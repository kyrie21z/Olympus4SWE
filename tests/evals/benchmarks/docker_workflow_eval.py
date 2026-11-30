"""End-to-end local Docker evaluator comparing Olympus declarative workflows.

Drives Harbor-format benchmark tasks (``task.toml`` / ``environment/Dockerfile``,
``instruction.md``, deterministic ``tests/test.sh -> /logs/verifier/reward.txt``)
against one or more Olympus workflow arms (e.g. ``pstack_bugfix`` vs.
``repo_fast_patch``, with extension hooks for ``pstack_arena``,
``pstack_hillclimb``, and ``pstack_craft``).

Strict Evaluation Independence: this module lives exclusively under
``tests/evals/benchmarks/`` and reuses existing eval primitives from
``local_docker_judge.py``, ``harbor_together.py``, and ``token_usage.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import posixpath
import re
import shlex
import statistics
import subprocess
import tempfile
import time
import tomllib
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tests.evals.benchmarks.harbor_together import (
    SessionEnvelopeView,
    build_install_script,
    build_repo_discovery_command,
    default_project_root,
    parse_session_envelope,
    stage_source_archive,
)
from tests.evals.benchmarks.local_docker_judge import (
    CmdResult,
    DockerCli,
    _write_env_file,
    task_docker_image,
)
from tests.evals.benchmarks.token_usage import (
    build_budget_settled_command,
    merge_token_usage,
    normalize_token_usage,
    parse_budget_settled_stdout,
    zero_token_usage,
)

log = logging.getLogger(__name__)

DEFAULT_STATE_DIR = "/tmp/olympus-eval-state"
DEFAULT_PROVIDERS_CONTAINER_PATH = "/tmp/olympus-providers.json"
DEFAULT_INSTRUCTION_CONTAINER_PATH = "/tmp/olympus-instruction.txt"
DEFAULT_HILLCLIMB_CONTAINER_PATH = "/tmp/olympus-hillclimb-config.json"
DEFAULT_ARCHIVE_CONTAINER_PATH = "/tmp/olympus-src.tar.gz"
DEFAULT_REWARD_PATH = "/logs/verifier/reward.txt"

_NODE_TRACE_MARKER = "# OLYMPUS_NODE_TRACE"
_UNTRACKED_DIFF_MAX_FILES = 64
_TRACE_MAX_EVENTS = 80
_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)(api[_-]?key|token|secret|authorization)(\s*[:=]\s*)(['\"]?)([^\s'\",}]+)\3"
)


def _slug(value: str) -> str:
    cleaned = _SLUG_RE.sub("-", value.strip()).strip("-")
    return cleaned or "item"


def _redact_text(text: str, secrets: Sequence[str] = ()) -> str:
    redacted = _SECRET_ASSIGN_RE.sub(r"\1\2\3<REDACTED>\3", text)
    for secret in secrets:
        if secret and len(secret) >= 6:
            redacted = redacted.replace(secret, "<REDACTED>")
    return redacted


def _tail(text: str, *, max_lines: int = 25, max_chars: int = 1600) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    snippet = "\n".join(lines[-max_lines:])
    if len(snippet) > max_chars:
        snippet = snippet[-max_chars:]
    return snippet


def _patch_stats(patch_text: str) -> tuple[int, list[str]]:
    files: list[str] = []
    changed_lines = 0
    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                path = parts[3]
                if path.startswith("b/"):
                    path = path[2:]
                if path not in files:
                    files.append(path)
        elif (line.startswith("+") and not line.startswith("+++")) or (
            line.startswith("-") and not line.startswith("---")
        ):
            changed_lines += 1
    return changed_lines, files


@dataclass(frozen=True)
class ModelPricing:
    """Per-million-token pricing table for cost estimation."""

    input_per_1m: float = 0.0
    output_per_1m: float = 0.0
    cached_input_per_1m: float = 0.0
    cache_write_per_1m: float = 0.0
    currency: str = "CNY"

    def estimate(self, usage: Mapping[str, Any] | None) -> float | None:
        if not usage:
            return None
        if (
            self.input_per_1m == 0.0
            and self.output_per_1m == 0.0
            and self.cached_input_per_1m == 0.0
            and self.cache_write_per_1m == 0.0
        ):
            return None
        cost = (
            (int(usage.get("input_tokens") or 0) / 1_000_000.0) * self.input_per_1m
            + (int(usage.get("output_tokens") or 0) / 1_000_000.0) * self.output_per_1m
            + (int(usage.get("cache_read_tokens") or 0) / 1_000_000.0) * self.cached_input_per_1m
            + (int(usage.get("cache_write_tokens") or 0) / 1_000_000.0) * self.cache_write_per_1m
        )
        return round(cost, 6)


@dataclass(frozen=True)
class DockerBenchmarkTask:
    """One Harbor-format Docker benchmark task with a deterministic test script."""

    task_id: str
    task_dir: Path
    instruction: str
    category: str = "unknown"
    difficulty: str = "unknown"
    language: str = "unknown"
    docker_image: str | None = None
    agent_timeout_sec: float = 900.0
    verifier_timeout_sec: float = 600.0
    hillclimb_config_path: Path | None = None

    @classmethod
    def from_dir(cls, task_dir: Path | str) -> DockerBenchmarkTask:
        root = Path(task_dir).expanduser().resolve()
        instruction_path = root / "instruction.md"
        if not instruction_path.is_file():
            raise FileNotFoundError(f"missing instruction.md under {root}")
        test_script = root / "tests" / "test.sh"
        if not test_script.is_file():
            raise FileNotFoundError(f"missing tests/test.sh under {root}")

        config: dict[str, Any] = {}
        task_toml = root / "task.toml"
        if task_toml.is_file():
            config = tomllib.loads(task_toml.read_text(encoding="utf-8"))

        meta = config.get("metadata") or {}
        env_cfg = config.get("environment") or {}
        agent_cfg = config.get("agent") or {}
        verifier_cfg = config.get("verifier") or {}

        raw_image = env_cfg.get("docker_image")
        docker_image = raw_image.strip() or None if isinstance(raw_image, str) else None

        hillclimb_candidate = root / "hillclimb_config.json"
        return cls(
            task_id=root.name,
            task_dir=root,
            instruction=instruction_path.read_text(encoding="utf-8").strip(),
            category=str(meta.get("category") or "unknown"),
            difficulty=str(meta.get("difficulty") or "unknown"),
            language=str(meta.get("language") or "unknown"),
            docker_image=docker_image,
            agent_timeout_sec=float(agent_cfg.get("timeout_sec") or 900.0),
            verifier_timeout_sec=float(verifier_cfg.get("timeout_sec") or 600.0),
            hillclimb_config_path=hillclimb_candidate if hillclimb_candidate.is_file() else None,
        )


@dataclass(frozen=True)
class WorkflowArmSpec:
    """Configuration for one Olympus workflow arm under comparison."""

    label: str
    workflow: str
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    gate_policy: str | None = None
    stage_driver: str | None = None
    worker_driver: str | None = None
    reviewer_driver: str | None = None
    hillclimb_config: str | None = None
    extra_cli_args: tuple[str, ...] = ()

    @classmethod
    def parse(
        cls,
        raw: str,
        *,
        default_provider: str | None = None,
        default_model: str | None = None,
        default_base_url: str | None = None,
        default_hillclimb_config: str | None = None,
    ) -> WorkflowArmSpec:
        """Parse ``workflow`` or ``label=workflow`` or ``label=workflow@model``."""
        text = raw.strip()
        if not text:
            raise ValueError("workflow arm specification cannot be empty")
        if "=" in text:
            label, rhs = text.split("=", 1)
            label = label.strip()
            rhs = rhs.strip()
        else:
            label, rhs = "", text
        model = default_model
        if "@" in rhs:
            workflow, model_part = rhs.split("@", 1)
            workflow = workflow.strip()
            model = model_part.strip() or default_model
        else:
            workflow = rhs.strip()
        if not workflow:
            raise ValueError(f"missing workflow name in arm spec {raw!r}")
        final_label = label or workflow
        return cls(
            label=final_label,
            workflow=workflow,
            provider=default_provider,
            model=model,
            base_url=default_base_url,
            hillclimb_config=default_hillclimb_config if "hillclimb" in workflow else None,
        )


@dataclass(frozen=True)
class EvalRunOptions:
    """Execution controls for a local Docker workflow evaluation run."""

    output_dir: Path
    source_root: Path = field(default_factory=default_project_root)
    providers_file: Path | None = None
    network: str = "host"
    uv_cache_dir: Path | None = None
    agent_timeout_override_sec: float | None = None
    verifier_timeout_override_sec: float | None = None
    setup_timeout_sec: float = 300.0
    build_missing_images: bool = True
    resume: bool = True
    retry_infra_errors: bool = True
    keep_containers: bool = False
    pricing_by_model: Mapping[str, ModelPricing] = field(default_factory=dict)
    extra_envs: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TrialResult:
    """Recorded outcome of running one workflow arm on one Docker task."""

    task_id: str
    category: str
    arm: str
    workflow: str
    model: str
    image: str
    resolved: bool
    reward: float
    status: str
    failure_category: str
    run_id: str
    setup_duration_sec: float
    agent_duration_sec: float
    verifier_duration_sec: float
    total_duration_sec: float
    token_usage: dict[str, Any]
    estimated_cost: float | None
    cost_currency: str | None
    patch_lines: int
    patch_files: list[str]
    node_trace: list[dict[str, Any]]
    last_node: str
    failure_excerpt: str
    verifier_tail: str
    artifact_dir: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> TrialResult:
        return cls(
            task_id=str(payload["task_id"]),
            category=str(payload.get("category") or "unknown"),
            arm=str(payload["arm"]),
            workflow=str(payload["workflow"]),
            model=str(payload.get("model") or ""),
            image=str(payload.get("image") or ""),
            resolved=bool(payload.get("resolved")),
            reward=float(payload.get("reward") or 0.0),
            status=str(payload.get("status") or "unknown"),
            failure_category=str(payload.get("failure_category") or "unknown"),
            run_id=str(payload.get("run_id") or ""),
            setup_duration_sec=float(payload.get("setup_duration_sec") or 0.0),
            agent_duration_sec=float(payload.get("agent_duration_sec") or 0.0),
            verifier_duration_sec=float(payload.get("verifier_duration_sec") or 0.0),
            total_duration_sec=float(payload.get("total_duration_sec") or 0.0),
            token_usage=dict(payload.get("token_usage") or zero_token_usage()),
            estimated_cost=(
                None
                if payload.get("estimated_cost") is None
                else float(payload["estimated_cost"])
            ),
            cost_currency=(
                None if payload.get("cost_currency") is None else str(payload["cost_currency"])
            ),
            patch_lines=int(payload.get("patch_lines") or 0),
            patch_files=[str(item) for item in payload.get("patch_files") or []],
            node_trace=[dict(item) for item in payload.get("node_trace") or []],
            last_node=str(payload.get("last_node") or ""),
            failure_excerpt=str(payload.get("failure_excerpt") or ""),
            verifier_tail=str(payload.get("verifier_tail") or ""),
            artifact_dir=str(payload.get("artifact_dir") or ""),
        )


def discover_tasks(
    tasks_root: Path | str,
    *,
    task_ids: Sequence[str] = (),
    categories: Sequence[str] = (),
    prefix: str | None = None,
    limit: int | None = None,
) -> list[DockerBenchmarkTask]:
    """Discover Harbor-format tasks sorted deterministically by ``task_id``."""
    root = Path(tasks_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"tasks root does not exist: {root}")

    if task_ids:
        selected: list[DockerBenchmarkTask] = []
        for task_id in task_ids:
            candidate = root / task_id
            if not candidate.is_dir():
                raise FileNotFoundError(f"requested task directory not found: {candidate}")
            selected.append(DockerBenchmarkTask.from_dir(candidate))
        return selected[:limit] if limit is not None else selected

    wanted_categories = {item.strip().lower() for item in categories if item.strip()}
    tasks: list[DockerBenchmarkTask] = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if not child.is_dir():
            continue
        if prefix and not child.name.startswith(prefix):
            continue
        if not (child / "instruction.md").is_file() or not (child / "tests" / "test.sh").is_file():
            continue
        task = DockerBenchmarkTask.from_dir(child)
        if wanted_categories and task.category.lower() not in wanted_categories:
            continue
        tasks.append(task)
        if limit is not None and len(tasks) >= limit:
            break
    return tasks


def load_key_ledger_pricing(config_path: Path | str | None = None) -> dict[str, ModelPricing]:
    """Read optional per-model pricing from ``~/.config/olympus-key-ledger/config.yaml``."""
    path = (
        Path(config_path).expanduser()
        if config_path
        else Path.home() / ".config" / "olympus-key-ledger" / "config.yaml"
    )
    if not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    pricing: dict[str, ModelPricing] = {}
    in_pricing = False
    pricing_indent = -1
    current_model: str | None = None
    model_indent = -1
    bucket: dict[str, Any] = {}

    def _flush() -> None:
        nonlocal current_model, bucket
        if current_model and bucket:
            pricing[current_model] = ModelPricing(
                input_per_1m=float(bucket.get("input_per_1m") or 0.0),
                output_per_1m=float(bucket.get("output_per_1m") or 0.0),
                cached_input_per_1m=float(bucket.get("cached_input_per_1m") or 0.0),
                cache_write_per_1m=float(bucket.get("cache_write_per_1m") or 0.0),
                currency=str(bucket.get("currency") or "CNY"),
            )
        current_model = None
        bucket = {}

    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if stripped == "pricing:":
            _flush()
            in_pricing = True
            pricing_indent = indent
            continue
        if not in_pricing:
            continue
        if indent <= pricing_indent:
            _flush()
            in_pricing = False
            continue
        if stripped.endswith(":") and ":" not in stripped[:-1]:
            if current_model is None or indent <= model_indent:
                _flush()
                current_model = stripped[:-1].strip()
                model_indent = indent
            continue
        if current_model and ":" in stripped:
            key, val = stripped.split(":", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key in {
                "currency",
                "input_per_1m",
                "output_per_1m",
                "cached_input_per_1m",
                "cache_write_per_1m",
            }:
                bucket[key] = val
    _flush()
    return pricing


def build_node_trace_command(
    db_path: str,
    run_id: str | None = None,
    *,
    max_events: int = _TRACE_MAX_EVENTS,
) -> str:
    """Build a stdlib-only command that extracts a compact event trace from ``olympus.db``."""
    script = "\n".join(
        [
            "import json, sqlite3, sys",
            "db_path, run_id, limit = sys.argv[1], sys.argv[2], int(sys.argv[3])",
            "conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)",
            "try:",
            "    if run_id:",
            "        rows = conn.execute(",
            "            'SELECT event_seq, stage, event_type, actor, created_at, payload_json '",
            "            'FROM events WHERE run_id = ? ORDER BY event_seq ASC',",
            "            (run_id,),",
            "        ).fetchall()",
            "    else:",
            "        rows = conn.execute(",
            "            'SELECT event_seq, stage, event_type, actor, created_at, payload_json '",
            "            'FROM events ORDER BY event_seq ASC'",
            "        ).fetchall()",
            "finally:",
            "    conn.close()",
            "out = []",
            "for seq, stage, etype, actor, created_at, payload_json in rows:",
            "    if etype == 'budget.settled':",
            "        continue",
            "    summary = {}",
            "    try:",
            "        data = json.loads(payload_json) if payload_json else {}",
            "    except Exception:",
            "        data = {}",
            "    if isinstance(data, dict):",
            "        for k in ('node', 'node_name', 'status', 'route', 'passed', 'summary', "
            "'reason', 'error', 'pause_kind', 'check_count', 'findings_count', 'workflow'):",
            "            if k in data and data[k] is not None:",
            "                val = data[k]",
            "                if isinstance(val, str) and len(val) > 220:",
            "                    val = val[:217] + '...'",
            "                summary[k] = val",
            "    out.append({'seq': seq, 'stage': stage, 'event_type': etype, "
            "'actor': actor, 'created_at': created_at, 'summary': summary})",
            "if len(out) > limit:",
            "    out = out[: limit // 2] + out[-(limit - limit // 2) :]",
            "print(json.dumps(out))",
        ]
    )
    return (
        f"{_NODE_TRACE_MARKER}\n"
        f"if [ -f {shlex.quote(db_path)} ]; then "
        "PY=$(command -v python3 || command -v python || true); "
        'if [ -n "$PY" ]; then '
        f'"$PY" -c {shlex.quote(script)} '
        f"{shlex.quote(db_path)} {shlex.quote(run_id or '')} {int(max_events)}; "
        "fi; fi"
    )


def parse_node_trace_stdout(stdout: str | None) -> list[dict[str, Any]]:
    if not stdout or not stdout.strip():
        return []
    for line in reversed(stdout.splitlines()):
        stripped = line.strip()
        if not stripped.startswith("["):
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    return []


def build_patch_capture_command(repo_dir: str, base_sha: str) -> str:
    """Capture tracked and untracked changes vs. ``base_sha`` without mutating git state."""
    quoted_repo = shlex.quote(repo_dir)
    quoted_base = shlex.quote(base_sha)
    return "\n".join(
        [
            "set +e",
            f"cd {quoted_repo} || exit 0",
            'git -c safe.directory="$PWD" --no-pager diff '
            f"{quoted_base} -- 2>/dev/null",
            'git -c safe.directory="$PWD" ls-files --others --exclude-standard -z '
            "2>/dev/null | "
            f"python3 -c 'import subprocess, sys; "
            f"raw = sys.stdin.buffer.read().split(b\"\\0\"); "
            f"paths = [p.decode(\"utf-8\", \"replace\") for p in raw if p]"
            f"[:{_UNTRACKED_DIFF_MAX_FILES}]; "
            'for p in paths: '
            'res = subprocess.run(["git", "-c", "safe.directory=*", "--no-pager", '
            '"diff", "--no-index", "--", "/dev/null", p], '
            'capture_output=True, text=True); '
            'sys.stdout.write(res.stdout or "")\'',
        ]
    )


def build_session_start_command(
    *,
    olympus_bin: str,
    workspace: str,
    state_dir: str,
    arm: WorkflowArmSpec,
    instruction_path: str = DEFAULT_INSTRUCTION_CONTAINER_PATH,
    hillclimb_config_container_path: str | None = None,
) -> str:
    """Build the ``olympus session start`` shell command for one workflow arm."""
    args: list[str] = [
        olympus_bin,
        "session",
        "start",
        "--workspace",
        workspace,
        "--state-dir",
        state_dir,
        "--workflow",
        arm.workflow,
    ]
    for flag, value in (
        ("--gate-policy", arm.gate_policy),
        ("--provider", arm.provider),
        ("--model", arm.model),
        ("--base-url", arm.base_url),
        ("--stage-driver", arm.stage_driver),
        ("--worker-driver", arm.worker_driver),
        ("--reviewer-driver", arm.reviewer_driver),
        ("--hillclimb-config", hillclimb_config_container_path),
    ):
        if value:
            args.extend([flag, value])
    if arm.extra_cli_args:
        args.extend(arm.extra_cli_args)
    joined = shlex.join(args)
    return (
        f"set -o pipefail; "
        f'MSG=$(cat {shlex.quote(instruction_path)}); '
        f'{joined} --message "$MSG"'
    )


def parse_reward_text(text: str | None) -> float:
    if not text:
        return 0.0
    for token in text.strip().split():
        try:
            value = float(token)
        except ValueError:
            continue
        if math.isfinite(value):
            return value
    return 0.0


def classify_failure(
    *,
    resolved: bool,
    status: str,
    patch_lines: int,
    timed_out: bool,
    infra_error: bool,
) -> str:
    if resolved:
        return "passed"
    if infra_error:
        return "infra_error"
    if timed_out or status == "timeout":
        return "timeout"
    if status == "needs_input":
        return "needs_input"
    if status == "failed":
        return "agent_failed"
    if patch_lines == 0:
        return "empty_patch"
    return "verifier_failed"


def _last_trace_node(trace: Sequence[Mapping[str, Any]]) -> str:
    for event in reversed(trace):
        summary = event.get("summary")
        if isinstance(summary, Mapping):
            node = summary.get("node") or summary.get("node_name")
            if node:
                return f"{node} ({event.get('event_type', '')})"
        etype = str(event.get("event_type") or "")
        if etype:
            stage = str(event.get("stage") or "")
            return f"{stage}:{etype}" if stage else etype
    return ""


class DockerWorkflowContainer:
    """Long-lived local Docker container for running one workflow trial + verifier."""

    def __init__(self, *, name: str, image: str, cli: DockerCli | None = None) -> None:
        self.container_id = name
        self.image = image
        self._cli = cli or DockerCli()

    @classmethod
    async def create(
        cls,
        *,
        image: str,
        name: str | None = None,
        envs: Mapping[str, str] | None = None,
        mounts: Sequence[tuple[Path, str, bool]] = (),
        network: str | None = "host",
        cli: DockerCli | None = None,
        ready_timeout_sec: float = 30.0,
    ) -> DockerWorkflowContainer:
        docker = cli or DockerCli()
        container = name or f"olympus-eval-{uuid.uuid4().hex[:12]}"
        args = ["run", "-d", "--name", container]
        if network:
            args.extend(["--network", network])
        for host_path, container_path, read_only in mounts:
            spec = f"{host_path}:{container_path}" + (":ro" if read_only else "")
            args.extend(["-v", spec])
        env_file = _write_env_file(envs or {})
        if env_file is not None:
            args.extend(["--env-file", env_file])
        args.extend(["--entrypoint", "/bin/sh", image, "-c", "sleep infinity"])
        try:
            proc = await docker.arun(args, timeout=180)
        finally:
            if env_file is not None:
                with suppress(OSError):
                    os.unlink(env_file)
        if proc.returncode != 0:
            raise RuntimeError(
                f"docker run failed for {image!r}: "
                f"{(proc.stderr or proc.stdout or '').strip()[-1200:]}"
            )
        instance = cls(name=container, image=image, cli=docker)
        deadline = time.monotonic() + ready_timeout_sec
        while True:
            probe = await docker.arun(["exec", container, "/bin/sh", "-c", "true"], timeout=15)
            if probe.returncode == 0:
                return instance
            if time.monotonic() >= deadline:
                with suppress(RuntimeError):
                    await instance.kill()
                raise RuntimeError(
                    f"container {container!r} did not become ready within {ready_timeout_sec:.0f}s"
                )
            await asyncio.sleep(0.5)

    async def exec(
        self,
        cmd: str,
        *,
        timeout: float,
        cwd: str | None = None,
        shell: str = "/bin/bash",
    ) -> CmdResult:
        args = ["exec"]
        if cwd:
            args.extend(["-w", cwd])
        args.extend([self.container_id, shell, "-c", cmd])
        try:
            proc = await self._cli.arun(args, timeout=timeout)
        except subprocess.TimeoutExpired:
            return CmdResult(
                stdout="",
                stderr=f"docker exec timed out after {timeout:.0f}s",
                exit_code=124,
            )
        return CmdResult(
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            exit_code=proc.returncode,
        )

    async def copy_bytes(self, container_path: str, payload: bytes | str) -> None:
        target_dir = posixpath.dirname(container_path) or "/"
        mk = await self.exec(
            f"mkdir -p {shlex.quote(target_dir)}", timeout=30, shell="/bin/sh"
        )
        if mk.exit_code != 0:
            raise RuntimeError(f"failed to create {target_dir}: {mk.stderr or mk.stdout}")
        raw = payload.encode("utf-8") if isinstance(payload, str) else payload
        fd, temp_path = tempfile.mkstemp(prefix="olympus-eval-cp-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            proc = await self._cli.arun(
                ["cp", temp_path, f"{self.container_id}:{container_path}"], timeout=120
            )
        finally:
            with suppress(OSError):
                os.unlink(temp_path)
        if proc.returncode != 0:
            raise RuntimeError(
                f"docker cp to {container_path} failed: {(proc.stderr or proc.stdout).strip()}"
            )

    async def copy_host_path(self, host_path: Path, container_path: str) -> None:
        proc = await self._cli.arun(
            ["cp", str(host_path), f"{self.container_id}:{container_path}"], timeout=180
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"docker cp {host_path} -> {container_path} failed: "
                f"{(proc.stderr or proc.stdout).strip()}"
            )

    async def kill(self) -> None:
        proc = await self._cli.arun(["rm", "-f", self.container_id], timeout=60)
        if proc.returncode != 0:
            stderr = (proc.stderr or "").lower()
            if "no such container" not in stderr:
                detail = (proc.stderr or proc.stdout).strip()
                raise RuntimeError(f"docker rm -f {self.container_id} failed: {detail}")


class DockerWorkflowEvaluator:
    """Runs Olympus workflow arms inside local Docker benchmark containers."""

    def __init__(
        self,
        options: EvalRunOptions,
        *,
        cli: DockerCli | None = None,
    ) -> None:
        self.options = options
        self.cli = cli or DockerCli()
        self._archive_path: Path | None = None

    def _ensure_source_archive(self) -> Path:
        if self._archive_path is None or not self._archive_path.is_file():
            self.options.output_dir.mkdir(parents=True, exist_ok=True)
            archive = self.options.output_dir / ".olympus-src.tar.gz"
            stage_source_archive(self.options.source_root, archive)
            self._archive_path = archive
        return self._archive_path

    def _trial_dir(self, task: DockerBenchmarkTask, arm: WorkflowArmSpec) -> Path:
        return self.options.output_dir / "trials" / _slug(task.task_id) / _slug(arm.label)

    def _resolve_pricing(self, model: str | None) -> ModelPricing | None:
        if not model:
            return None
        if model in self.options.pricing_by_model:
            return self.options.pricing_by_model[model]
        bare = model.split("/", 1)[-1]
        return self.options.pricing_by_model.get(bare)

    async def _discover_workspace(self, container: DockerWorkflowContainer) -> str:
        probe = await container.exec(
            build_repo_discovery_command() + "\n",
            timeout=30,
            shell="/bin/sh",
        )
        discovered = (probe.stdout or "").strip().splitlines()
        if discovered and discovered[-1].strip().startswith("/"):
            return discovered[-1].strip()
        fallback = await container.exec(
            'for d in /app /testbed /workspace/repo /workspace; do '
            'if [ -d "$d/.git" ]; then echo "$d"; exit 0; fi; done; pwd',
            timeout=30,
            shell="/bin/sh",
        )
        lines = [line.strip() for line in fallback.stdout.splitlines() if line.strip()]
        return lines[-1] if lines else "/app"

    async def _install_olympus(
        self,
        container: DockerWorkflowContainer,
        archive_path: Path,
    ) -> str:
        await container.copy_host_path(archive_path, DEFAULT_ARCHIVE_CONTAINER_PATH)
        install_cmd = "\n".join(
            [
                "set -eu",
                "rm -rf /tmp/olympus-src && mkdir -p /tmp/olympus-src",
                f"tar -xzf {shlex.quote(DEFAULT_ARCHIVE_CONTAINER_PATH)} -C /tmp/olympus-src",
                "export UV_LINK_MODE=copy",
                build_install_script(install_target="/tmp/olympus-src", olympus_bin="olympus"),
            ]
        )
        outcome = await container.exec(
            install_cmd,
            timeout=self.options.setup_timeout_sec,
            shell="/bin/sh",
        )
        if outcome.exit_code != 0:
            raise RuntimeError(
                "failed to install olympus in container: "
                f"{_tail(outcome.stderr or outcome.stdout)}"
            )
        lines = [line.strip() for line in outcome.stdout.splitlines() if line.strip()]
        for line in reversed(lines):
            if line.endswith("/olympus") or line == "olympus":
                return line
        return "olympus"

    async def _prepare_hillclimb_config(
        self,
        container: DockerWorkflowContainer,
        task: DockerBenchmarkTask,
        arm: WorkflowArmSpec,
    ) -> str | None:
        raw = arm.hillclimb_config
        if raw:
            candidate = Path(raw).expanduser()
            if candidate.is_file():
                await container.copy_host_path(candidate, DEFAULT_HILLCLIMB_CONTAINER_PATH)
                return DEFAULT_HILLCLIMB_CONTAINER_PATH
            await container.copy_bytes(DEFAULT_HILLCLIMB_CONTAINER_PATH, raw)
            return DEFAULT_HILLCLIMB_CONTAINER_PATH
        if "hillclimb" in arm.workflow and task.hillclimb_config_path is not None:
            await container.copy_host_path(
                task.hillclimb_config_path, DEFAULT_HILLCLIMB_CONTAINER_PATH
            )
            return DEFAULT_HILLCLIMB_CONTAINER_PATH
        return None

    async def run_trial(
        self,
        task: DockerBenchmarkTask,
        arm: WorkflowArmSpec,
    ) -> TrialResult:
        trial_dir = self._trial_dir(task, arm)
        result_path = trial_dir / "result.json"
        if self.options.resume and result_path.is_file():
            with suppress(OSError, json.JSONDecodeError, KeyError, ValueError):
                cached = TrialResult.from_dict(
                    json.loads(result_path.read_text(encoding="utf-8"))
                )
                if cached.failure_category != "infra_error" or not self.options.retry_infra_errors:
                    log.info("Reusing cached trial %s / %s", task.task_id, arm.label)
                    return cached

        trial_dir.mkdir(parents=True, exist_ok=True)
        total_start = time.monotonic()
        setup_duration = 0.0
        agent_duration = 0.0
        verifier_duration = 0.0
        image = task.docker_image or ""
        container: DockerWorkflowContainer | None = None

        try:
            setup_start = time.monotonic()
            image = await asyncio.to_thread(
                task_docker_image,
                task.task_dir,
                image=task.docker_image,
                build=self.options.build_missing_images,
                cli=self.cli,
            )
            archive_path = self._ensure_source_archive()

            mounts: list[tuple[Path, str, bool]] = []
            envs: dict[str, str] = {
                "UV_LINK_MODE": "copy",
                "OLYMPUS_NON_INTERACTIVE": "1",
                **dict(self.options.extra_envs),
            }
            if self.options.providers_file and self.options.providers_file.is_file():
                mounts.append(
                    (
                        self.options.providers_file.expanduser().resolve(),
                        DEFAULT_PROVIDERS_CONTAINER_PATH,
                        True,
                    )
                )
                envs["OLYMPUS_PROVIDERS_FILE"] = DEFAULT_PROVIDERS_CONTAINER_PATH
            if self.options.uv_cache_dir and self.options.uv_cache_dir.is_dir():
                mounts.append(
                    (self.options.uv_cache_dir.expanduser().resolve(), "/root/.cache/uv", False)
                )
                envs["UV_CACHE_DIR"] = "/root/.cache/uv"

            container = await DockerWorkflowContainer.create(
                image=image,
                envs=envs,
                mounts=mounts,
                network=self.options.network,
                cli=self.cli,
            )
            olympus_bin = await self._install_olympus(container, archive_path)
            workspace = await self._discover_workspace(container)

            quoted_state = shlex.quote(DEFAULT_STATE_DIR)
            await container.exec(
                "\n".join(
                    [
                        "git config --global --add safe.directory '*'",
                        'git config --global user.name "${GIT_AUTHOR_NAME:-Olympus Eval}"',
                        'git config --global user.email "${GIT_AUTHOR_EMAIL:-eval@olympus.local}"',
                        f"rm -rf {quoted_state} && mkdir -p {quoted_state}",
                    ]
                ),
                timeout=30,
                cwd=workspace,
                shell="/bin/sh",
            )
            base_sha_res = await container.exec(
                'git -c safe.directory="$PWD" rev-parse HEAD 2>/dev/null || echo HEAD',
                timeout=20,
                cwd=workspace,
                shell="/bin/sh",
            )
            sha_lines = [line.strip() for line in base_sha_res.stdout.splitlines() if line.strip()]
            base_sha = sha_lines[-1] if sha_lines else "HEAD"

            await container.copy_bytes(DEFAULT_INSTRUCTION_CONTAINER_PATH, task.instruction)
            hillclimb_path = await self._prepare_hillclimb_config(container, task, arm)
            setup_duration = round(time.monotonic() - setup_start, 3)

            agent_timeout = (
                self.options.agent_timeout_override_sec
                if self.options.agent_timeout_override_sec is not None
                else task.agent_timeout_sec
            )
            session_cmd = build_session_start_command(
                olympus_bin=olympus_bin,
                workspace=workspace,
                state_dir=DEFAULT_STATE_DIR,
                arm=arm,
                instruction_path=DEFAULT_INSTRUCTION_CONTAINER_PATH,
                hillclimb_config_container_path=hillclimb_path,
            )
            agent_start = time.monotonic()
            agent_res = await container.exec(
                session_cmd,
                timeout=agent_timeout,
                cwd=workspace,
                shell="/bin/bash",
            )
            agent_duration = round(time.monotonic() - agent_start, 3)

            (trial_dir / "agent_stdout.log").write_text(
                _redact_text(agent_res.stdout), encoding="utf-8"
            )
            (trial_dir / "agent_stderr.log").write_text(
                _redact_text(agent_res.stderr), encoding="utf-8"
            )

            timed_out = agent_res.exit_code == 124 and "timed out" in agent_res.stderr.lower()
            envelope = parse_session_envelope(agent_res.stdout)
            if envelope is None:
                err_detail = _tail(agent_res.stderr or agent_res.stdout)
                envelope = SessionEnvelopeView.failure(
                    "olympus session timed out"
                    if timed_out
                    else (err_detail or "olympus session produced no JSON envelope")
                )
            (trial_dir / "envelope.json").write_text(
                json.dumps(dict(envelope.raw), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            usage = normalize_token_usage(envelope.raw.get("token_usage"))
            db_path = f"{DEFAULT_STATE_DIR}/olympus.db"
            budget_res = await container.exec(
                build_budget_settled_command(db_path, envelope.run_id or None),
                timeout=30,
                shell="/bin/sh",
            )
            db_usage = parse_budget_settled_stdout(budget_res.stdout)
            usage = merge_token_usage(usage, db_usage) or zero_token_usage()

            trace_res = await container.exec(
                build_node_trace_command(db_path, envelope.run_id or None),
                timeout=30,
                shell="/bin/sh",
            )
            node_trace = parse_node_trace_stdout(trace_res.stdout)
            (trial_dir / "node_trace.json").write_text(
                json.dumps(node_trace, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            patch_res = await container.exec(
                build_patch_capture_command(workspace, base_sha),
                timeout=60,
                cwd=workspace,
                shell="/bin/sh",
            )
            patch_text = patch_res.stdout or ""
            (trial_dir / "final.patch").write_text(patch_text, encoding="utf-8")
            patch_lines, patch_files = _patch_stats(patch_text)

            verifier_start = time.monotonic()
            await container.exec(
                "rm -rf /tests /logs/verifier && mkdir -p /logs/verifier /logs/artifacts",
                timeout=30,
                shell="/bin/sh",
            )
            await container.copy_host_path(task.task_dir / "tests", "/tests")
            verifier_timeout = (
                self.options.verifier_timeout_override_sec
                if self.options.verifier_timeout_override_sec is not None
                else task.verifier_timeout_sec
            )
            verifier_res = await container.exec(
                "chmod +x /tests/test.sh 2>/dev/null || true; bash /tests/test.sh",
                timeout=verifier_timeout,
                cwd=workspace,
                shell="/bin/bash",
            )
            reward_res = await container.exec(
                f"cat {shlex.quote(DEFAULT_REWARD_PATH)} 2>/dev/null || true",
                timeout=20,
                shell="/bin/sh",
            )
            verifier_duration = round(time.monotonic() - verifier_start, 3)

            verifier_log = (
                f"exit_code={verifier_res.exit_code}\n"
                f"--- STDOUT ---\n{verifier_res.stdout}\n"
                f"--- STDERR ---\n{verifier_res.stderr}\n"
            )
            (trial_dir / "verifier.log").write_text(
                _redact_text(verifier_log), encoding="utf-8"
            )
            reward = parse_reward_text(reward_res.stdout)
            resolved = reward >= 1.0

            status = "timeout" if timed_out else envelope.status
            failure_category = classify_failure(
                resolved=resolved,
                status=status,
                patch_lines=patch_lines,
                timed_out=timed_out,
                infra_error=False,
            )
            verifier_tail = _tail(
                f"{verifier_res.stdout}\n{verifier_res.stderr}",
                max_lines=18,
                max_chars=1000,
            )
            failure_excerpt = ""
            if not resolved:
                parts: list[str] = []
                if envelope.error:
                    parts.append(envelope.error.strip()[:400])
                elif envelope.message and status != "completed":
                    parts.append(envelope.message.strip()[:400])
                if envelope.unresolved_blockers:
                    parts.append("blockers=" + "; ".join(envelope.unresolved_blockers)[:300])
                if not parts and patch_lines == 0:
                    parts.append("no workspace diff produced")
                if not parts:
                    parts.append(f"verifier reward={reward:.2f} (exit={verifier_res.exit_code})")
                failure_excerpt = _redact_text(" | ".join(parts))

            pricing = self._resolve_pricing(arm.model)
            estimated_cost = pricing.estimate(usage) if pricing else None
            cost_currency = pricing.currency if (pricing and estimated_cost is not None) else None

            result = TrialResult(
                task_id=task.task_id,
                category=task.category,
                arm=arm.label,
                workflow=arm.workflow,
                model=arm.model or "",
                image=image,
                resolved=resolved,
                reward=reward,
                status=status,
                failure_category=failure_category,
                run_id=envelope.run_id,
                setup_duration_sec=setup_duration,
                agent_duration_sec=agent_duration,
                verifier_duration_sec=verifier_duration,
                total_duration_sec=round(time.monotonic() - total_start, 3),
                token_usage=usage,
                estimated_cost=estimated_cost,
                cost_currency=cost_currency,
                patch_lines=patch_lines,
                patch_files=patch_files,
                node_trace=node_trace,
                last_node=_last_trace_node(node_trace),
                failure_excerpt=failure_excerpt,
                verifier_tail=_redact_text(verifier_tail),
                artifact_dir=str(trial_dir),
            )
        except Exception as exc:
            log.exception("Trial failed with infra error: %s / %s", task.task_id, arm.label)
            result = TrialResult(
                task_id=task.task_id,
                category=task.category,
                arm=arm.label,
                workflow=arm.workflow,
                model=arm.model or "",
                image=image,
                resolved=False,
                reward=0.0,
                status="infra_error",
                failure_category="infra_error",
                run_id="",
                setup_duration_sec=setup_duration,
                agent_duration_sec=agent_duration,
                verifier_duration_sec=verifier_duration,
                total_duration_sec=round(time.monotonic() - total_start, 3),
                token_usage=zero_token_usage(),
                estimated_cost=None,
                cost_currency=None,
                patch_lines=0,
                patch_files=[],
                node_trace=[],
                last_node="",
                failure_excerpt=_redact_text(f"{type(exc).__name__}: {exc}")[:800],
                verifier_tail="",
                artifact_dir=str(trial_dir),
            )
        finally:
            if container is not None and not self.options.keep_containers:
                with suppress(RuntimeError):
                    await container.kill()

        result_path.write_text(
            json.dumps(result.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return result

    async def run_matrix(
        self,
        tasks: Sequence[DockerBenchmarkTask],
        arms: Sequence[WorkflowArmSpec],
        *,
        concurrency: int = 1,
    ) -> list[TrialResult]:
        semaphore = asyncio.Semaphore(max(1, concurrency))

        async def _guarded(task: DockerBenchmarkTask, arm: WorkflowArmSpec) -> TrialResult:
            async with semaphore:
                return await self.run_trial(task, arm)

        coros = [_guarded(task, arm) for task in tasks for arm in arms]
        return list(await asyncio.gather(*coros))


def summarize_scorecard(
    results: Sequence[TrialResult],
    *,
    arm_order: Sequence[str] | None = None,
    task_order: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Aggregate TrialResults into a structured A/B comparison scorecard."""
    arms = list(arm_order) if arm_order else list(dict.fromkeys(r.arm for r in results))
    tasks = list(task_order) if task_order else list(dict.fromkeys(r.task_id for r in results))
    by_key = {(r.task_id, r.arm): r for r in results}

    arm_summaries: dict[str, dict[str, Any]] = {}
    for arm in arms:
        arm_rows = [r for r in results if r.arm == arm]
        total = len(arm_rows)
        resolved = sum(1 for r in arm_rows if r.resolved)
        tokens = [int(r.token_usage.get("total_tokens") or 0) for r in arm_rows]
        input_tokens = sum(int(r.token_usage.get("input_tokens") or 0) for r in arm_rows)
        output_tokens = sum(int(r.token_usage.get("output_tokens") or 0) for r in arm_rows)
        cache_read = sum(int(r.token_usage.get("cache_read_tokens") or 0) for r in arm_rows)
        agent_secs = [r.agent_duration_sec for r in arm_rows]
        verifier_secs = [r.verifier_duration_sec for r in arm_rows]
        setup_secs = [r.setup_duration_sec for r in arm_rows]
        costs = [r.estimated_cost for r in arm_rows if r.estimated_cost is not None]
        currencies = {r.cost_currency for r in arm_rows if r.cost_currency}
        failures = dict(Counter(r.failure_category for r in arm_rows))

        denom = input_tokens + cache_read
        arm_summaries[arm] = {
            "workflow": arm_rows[0].workflow if arm_rows else arm,
            "model": arm_rows[0].model if arm_rows else "",
            "total": total,
            "resolved": resolved,
            "resolve_rate": round(resolved / total, 4) if total else 0.0,
            "total_tokens": sum(tokens),
            "avg_tokens": round(sum(tokens) / total, 1) if total else 0.0,
            "median_tokens": round(statistics.median(tokens), 1) if tokens else 0.0,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read,
            "cache_hit_rate": round(cache_read / denom, 4) if denom > 0 else 0.0,
            "avg_agent_sec": round(sum(agent_secs) / total, 2) if total else 0.0,
            "median_agent_sec": round(statistics.median(agent_secs), 2) if agent_secs else 0.0,
            "avg_verifier_sec": round(sum(verifier_secs) / total, 2) if total else 0.0,
            "avg_setup_sec": round(sum(setup_secs) / total, 2) if total else 0.0,
            "total_cost": round(sum(costs), 6) if costs else None,
            "cost_currency": next(iter(currencies)) if len(currencies) == 1 else None,
            "failure_breakdown": failures,
        }

    head_to_head: dict[str, Any] | None = None
    if len(arms) == 2:
        arm_a, arm_b = arms
        both_pass: list[str] = []
        only_a: list[str] = []
        only_b: list[str] = []
        both_fail: list[str] = []
        for task_id in tasks:
            ra = by_key.get((task_id, arm_a))
            rb = by_key.get((task_id, arm_b))
            if ra is None or rb is None:
                continue
            if ra.resolved and rb.resolved:
                both_pass.append(task_id)
            elif ra.resolved:
                only_a.append(task_id)
            elif rb.resolved:
                only_b.append(task_id)
            else:
                both_fail.append(task_id)
        sum_a = arm_summaries[arm_a]
        sum_b = arm_summaries[arm_b]
        head_to_head = {
            "arm_a": arm_a,
            "arm_b": arm_b,
            "both_pass": both_pass,
            "only_arm_a": only_a,
            "only_arm_b": only_b,
            "both_fail": both_fail,
            "resolve_rate_delta": round(sum_a["resolve_rate"] - sum_b["resolve_rate"], 4),
            "token_ratio_a_over_b": (
                round(sum_a["avg_tokens"] / sum_b["avg_tokens"], 3)
                if sum_b["avg_tokens"] > 0
                else None
            ),
            "agent_time_ratio_a_over_b": (
                round(sum_a["avg_agent_sec"] / sum_b["avg_agent_sec"], 3)
                if sum_b["avg_agent_sec"] > 0
                else None
            ),
        }

    failure_traces = [
        {
            "task_id": r.task_id,
            "arm": r.arm,
            "failure_category": r.failure_category,
            "status": r.status,
            "reward": r.reward,
            "patch_lines": r.patch_lines,
            "total_tokens": int(r.token_usage.get("total_tokens") or 0),
            "agent_duration_sec": r.agent_duration_sec,
            "last_node": r.last_node,
            "failure_excerpt": r.failure_excerpt,
            "verifier_tail": r.verifier_tail,
            "artifact_dir": r.artifact_dir,
        }
        for r in results
        if not r.resolved
    ]

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "arms": arms,
        "tasks": tasks,
        "arm_summaries": arm_summaries,
        "head_to_head": head_to_head,
        "trials": [r.to_dict() for r in results],
        "failure_traces": failure_traces,
    }


def render_scorecard_markdown(scorecard: Mapping[str, Any]) -> str:
    """Render a concise, decision-ready Markdown scorecard."""
    arms: list[str] = list(scorecard["arms"])
    tasks: list[str] = list(scorecard["tasks"])
    summaries: Mapping[str, Mapping[str, Any]] = scorecard["arm_summaries"]
    trials = {(t["task_id"], t["arm"]): t for t in scorecard["trials"]}

    lines = [
        "# Olympus Docker Workflow Eval Scorecard",
        "",
        f"- Generated: `{scorecard['generated_at']}`",
        f"- Tasks: `{len(tasks)}` | Arms: `{', '.join(arms)}`",
        "",
        "## Arm Summary",
        "",
        (
            "| Arm | Workflow | Model | Resolve Rate | Avg Tokens (Med) "
            "| Cache Hit | Avg Agent (s) | Avg Setup (s) | Est. Cost | Failures |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for arm in arms:
        s = summaries[arm]
        rate = f"{s['resolved']}/{s['total']} ({s['resolve_rate'] * 100:.1f}%)"
        tok = f"{s['avg_tokens']:,.0f} ({s['median_tokens']:,.0f})"
        cache = f"{s['cache_hit_rate'] * 100:.1f}%"
        cost_str = (
            f"{s['total_cost']:.4f} {s['cost_currency'] or ''}".strip()
            if s["total_cost"] is not None
            else "-"
        )
        fail_str = ", ".join(
            f"{k}:{v}" for k, v in sorted(s["failure_breakdown"].items()) if k != "passed"
        ) or "-"
        lines.append(
            f"| `{arm}` | `{s['workflow']}` | `{s['model'] or '-'}` | {rate} | {tok} | "
            f"{cache} | {s['avg_agent_sec']:.1f} | {s['avg_setup_sec']:.1f} "
            f"| {cost_str} | {fail_str} |"
        )

    h2h = scorecard.get("head_to_head")
    if isinstance(h2h, Mapping):
        lines.extend(
            [
                "",
                f"## Head-to-Head (`{h2h['arm_a']}` vs `{h2h['arm_b']}`)",
                "",
                f"- Resolve Rate Delta (`{h2h['arm_a']} - {h2h['arm_b']}`): "
                f"`{h2h['resolve_rate_delta'] * 100:+.1f} pp`",
                f"- Both Pass: `{len(h2h['both_pass'])}` | "
                f"Only `{h2h['arm_a']}`: `{len(h2h['only_arm_a'])}` | "
                f"Only `{h2h['arm_b']}`: `{len(h2h['only_arm_b'])}` | "
                f"Both Fail: `{len(h2h['both_fail'])}`",
                f"- Token Ratio (`A/B`): `{h2h['token_ratio_a_over_b']}` | "
                f"Agent Time Ratio (`A/B`): `{h2h['agent_time_ratio_a_over_b']}`",
            ]
        )

    header = "| Task | " + " | ".join(f"`{arm}`" for arm in arms) + " |"
    sep = "| --- | " + " | ".join("---" for _ in arms) + " |"
    lines.extend(["", "## Per-Task Matrix", "", header, sep])
    for task_id in tasks:
        cells = []
        for arm in arms:
            row = trials.get((task_id, arm))
            if not row:
                cells.append("-")
                continue
            badge = "PASS" if row["resolved"] else f"FAIL({row['failure_category']})"
            tok_k = int((row["token_usage"] or {}).get("total_tokens") or 0) / 1000.0
            cells.append(
                f"{badge} · {tok_k:.1f}k tok · {row['agent_duration_sec']:.0f}s · "
                f"{row['patch_lines']}L"
            )
        lines.append(f"| `{task_id}` | " + " | ".join(cells) + " |")

    failure_traces = scorecard.get("failure_traces") or []
    if failure_traces:
        lines.extend(
            [
                "",
                "## Failure Trace Slices",
                "",
                "| Task | Arm | Category | Last Node | Patch | Excerpt |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for item in failure_traces:
            excerpt = str(item.get("failure_excerpt") or "").replace("\n", " ").replace("|", "\\|")
            if len(excerpt) > 160:
                excerpt = excerpt[:157] + "..."
            last_node = str(item.get("last_node") or "-").replace("|", "\\|")
            lines.append(
                f"| `{item['task_id']}` | `{item['arm']}` | `{item['failure_category']}` | "
                f"`{last_node}` | {item['patch_lines']}L | {excerpt} |"
            )

    return "\n".join(lines) + "\n"


def write_scorecard_artifacts(
    output_dir: Path,
    results: Sequence[TrialResult],
    *,
    arm_order: Sequence[str] | None = None,
    task_order: Sequence[str] | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    scorecard = summarize_scorecard(results, arm_order=arm_order, task_order=task_order)
    json_path = output_dir / "scorecard.json"
    md_path = output_dir / "scorecard.md"
    json_path.write_text(
        json.dumps(scorecard, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_scorecard_markdown(scorecard), encoding="utf-8")
    return json_path, md_path, scorecard


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run end-to-end Docker workflow A/B evaluation for Olympus4SWE."
    )
    parser.add_argument(
        "--tasks-root",
        type=Path,
        required=True,
        help="Root directory containing Harbor-format benchmark task subdirectories.",
    )
    parser.add_argument(
        "--task",
        action="append",
        default=[],
        help="Specific task directory name under --tasks-root (repeatable).",
    )
    parser.add_argument(
        "--category",
        action="append",
        default=[],
        help="Filter tasks by [metadata].category (repeatable, e.g. debugging).",
    )
    parser.add_argument(
        "--prefix",
        default=None,
        help="Filter tasks by directory name prefix (e.g. swebenchpro_ or deepswe_).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of tasks to run after filtering.",
    )
    parser.add_argument(
        "--arm",
        action="append",
        default=[],
        help="Workflow arm spec: workflow, label=workflow, or label=workflow@model (repeatable).",
    )
    parser.add_argument("--provider", default=None, help="Olympus --provider override.")
    parser.add_argument("--model", default=None, help="Olympus --model override.")
    parser.add_argument("--base-url", default=None, help="Olympus --base-url override.")
    parser.add_argument(
        "--providers-file",
        type=Path,
        default=Path.home() / ".olympus" / "providers.json",
        help="Host providers.json mounted read-only into containers.",
    )
    parser.add_argument(
        "--hillclimb-config",
        default=None,
        help="Optional HillclimbConfig JSON string or path for pstack_hillclimb arms.",
    )
    parser.add_argument(
        "--network",
        default="host",
        help="Docker network mode (default: host for local key-ledger proxy access).",
    )
    parser.add_argument(
        "--uv-cache-dir",
        type=Path,
        default=Path.home() / ".cache" / "uv",
        help="Host uv cache directory mounted into containers to speed up installation.",
    )
    parser.add_argument(
        "--no-uv-cache",
        action="store_true",
        help="Disable mounting host uv cache into containers.",
    )
    parser.add_argument(
        "--agent-timeout",
        type=float,
        default=None,
        help="Override per-task agent timeout in seconds.",
    )
    parser.add_argument(
        "--verifier-timeout",
        type=float,
        default=None,
        help="Override per-task verifier timeout in seconds.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="Number of concurrent Docker trials.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="Directory for per-trial artifacts and scorecard.{json,md}.",
    )
    parser.add_argument(
        "--no-resume",
        action="store_true",
        help="Re-run trials even when result.json already exists.",
    )
    parser.add_argument(
        "--keep-containers",
        action="store_true",
        help="Do not remove containers after completion (for debugging).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List discovered tasks and arms without launching containers.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    tasks = discover_tasks(
        args.tasks_root,
        task_ids=args.task,
        categories=args.category,
        prefix=args.prefix,
        limit=args.limit,
    )
    if not tasks:
        raise SystemExit("No matching Harbor-format tasks found.")

    raw_arms = args.arm or ["pstack_bugfix", "repo_fast_patch"]
    arms = [
        WorkflowArmSpec.parse(
            item,
            default_provider=args.provider,
            default_model=args.model,
            default_base_url=args.base_url,
            default_hillclimb_config=args.hillclimb_config,
        )
        for item in raw_arms
    ]

    if args.dry_run:
        plan = {
            "tasks": [
                {
                    "task_id": t.task_id,
                    "category": t.category,
                    "difficulty": t.difficulty,
                    "docker_image": t.docker_image,
                }
                for t in tasks
            ],
            "arms": [asdict(a) for a in arms],
        }
        print(json.dumps(plan, indent=2, ensure_ascii=False))
        return 0

    providers_file = (
        args.providers_file.expanduser().resolve()
        if args.providers_file and args.providers_file.expanduser().is_file()
        else None
    )
    uv_cache_dir = (
        None
        if args.no_uv_cache
        else (
            args.uv_cache_dir.expanduser().resolve()
            if args.uv_cache_dir and args.uv_cache_dir.expanduser().is_dir()
            else None
        )
    )
    options = EvalRunOptions(
        output_dir=args.output_dir.expanduser().resolve(),
        providers_file=providers_file,
        network=args.network,
        uv_cache_dir=uv_cache_dir,
        agent_timeout_override_sec=args.agent_timeout,
        verifier_timeout_override_sec=args.verifier_timeout,
        resume=not args.no_resume,
        keep_containers=args.keep_containers,
        pricing_by_model=load_key_ledger_pricing(),
    )
    evaluator = DockerWorkflowEvaluator(options)
    results = asyncio.run(evaluator.run_matrix(tasks, arms, concurrency=args.concurrency))
    json_path, md_path, _ = write_scorecard_artifacts(
        options.output_dir,
        results,
        arm_order=[a.label for a in arms],
        task_order=[t.task_id for t in tasks],
    )
    print(f"Scorecard written to:\n  {md_path}\n  {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

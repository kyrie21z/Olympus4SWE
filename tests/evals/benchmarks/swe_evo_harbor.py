"""SWE-EVO to Harbor benchmark adapter, anti-leakage sanitizer, and offline verifier.

Converts ``Fsoft-AIC/SWE-EVO`` release-to-release software evolution records into
Harbor-format Docker benchmark tasks compatible with
``tests.evals.benchmarks.docker_workflow_eval`` while enforcing strict host-side
anti-leakage boundaries:

- Checks out ``base_commit`` inside ``/testbed``, strips future git commits,
  branches, tags, remotes, reflogs, and Python bytecode caches, and fails closed
  if ``end_version_commit`` remains reachable in ``.git``.
- Reuses ``docker_workflow_eval.build_git_sanitize_command`` and
  ``parse_git_sanitize_stdout`` for host-side git anti-leakage verification.
- Keeps ``test_patch.diff``, ``spec.json``, ``verify_swe_evo.py``, and ``test.sh``
  strictly on the host under ``tests/`` so they are injected into the container
  only during the post-agent verification phase.
- Implements upstream ``FSoft-AI4Code/SWE-EVO`` pytest log parsers and the
  canonical ``Fix Rate`` metric (``f2p_passed / f2p_total`` iff ``p2p_failed == 0``,
  else ``0.0``) alongside ``Resolved Rate``, ``F2P Pass Rate``, and ``P2P`` full
  regression pass rate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shlex
import stat
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from tests.evals.benchmarks.docker_workflow_eval import (
    build_git_sanitize_command,
    parse_git_sanitize_stdout,
)

DEFAULT_TEST_CMD = "pytest --continue-on-collection-errors -rA"
DEFAULT_LOG_PARSER = "parse_log_pytest"
DEFAULT_ENV_NAME = "testbed"
DEFAULT_AGENT_TIMEOUT_SEC = 0.0  # Unlimited wall-clock; rely on StallMonitor progress detection.
DEFAULT_VERIFIER_TIMEOUT_SEC = 1800.0
MIN_VERIFIER_TIMEOUT_SEC = 600.0

HF_DATASETS_SERVER_URL = "https://datasets-server.huggingface.co/rows"
HF_SWE_EVO_DATASET = "Fsoft-AIC/SWE-EVO"
HF_SWE_EVO_CONFIG = "default"
HF_SWE_EVO_SPLIT = "test"
HF_FETCH_BATCH_SIZE = 50

TIER2_MANIFEST_SCHEMA_VERSION = "olympus.tier2_manifest.v1"
DEFAULT_TIER2_MANIFEST_PATH = (
    Path(__file__).resolve().parents[1] / "datasets" / "swe_evo_tier2_v1.json"
)
OLYMPUS_BENCHMARK_METRICS_PREFIX = "OLYMPUS_BENCHMARK_METRICS="

_ALLOWED_DIFFICULTIES = frozenset({"compact", "medium", "hard"})
_INSTANCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@+-]*$")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_DOCKER_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@:+-]*$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SPLIT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SHELL_UNSAFE_CHARS = frozenset(";|&$`<>(){}\\'\"!#~*?\n\r\t\x00")
_TEST_CMD_FORBIDDEN_CHARS = frozenset(";|&$`<>()\n\r\x00")
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9-]+")
_SLUG_DASH_RUN_RE = re.compile(r"-{2,}")

_TEST_STATUS_VALUES = ("PASSED", "FAILED", "ERROR", "SKIPPED", "XFAIL", "XPASS")
_PASS_STATUSES = frozenset({"PASSED", "XFAIL"})
_NON_TEST_EXTS = (
    ".json",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".txt",
    ".md",
    ".rst",
    ".yml",
    ".yaml",
    ".toml",
    ".cfg",
    ".ini",
    ".csv",
    ".tsv",
    ".xml",
    ".html",
    ".css",
    ".lock",
)


def _validate_identifier(value: Any, *, field_name: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field_name} must be a non-empty string, got {value!r}")
    if value.strip() != value or not pattern.fullmatch(value):
        raise ValueError(f"invalid {field_name}: {value!r}")
    if ".." in value:
        raise ValueError(f"{field_name} must not contain '..': {value!r}")
    return value


def _validate_commit_sha(value: Any, *, field_name: str, allow_empty: bool = False) -> str:
    if value is None or value == "":
        if allow_empty:
            return ""
        raise ValueError(f"{field_name} must be a non-empty git commit SHA")
    if not isinstance(value, str) or not _COMMIT_SHA_RE.fullmatch(value.strip()):
        raise ValueError(f"invalid {field_name} SHA: {value!r}")
    return value.strip()


def _validate_image_name(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"image must be a non-empty string, got {value!r}")
    if value.strip() != value or not _DOCKER_IMAGE_RE.fullmatch(value):
        raise ValueError(f"unsafe Docker image: {value!r}")
    if any(ch in _SHELL_UNSAFE_CHARS or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"unsafe Docker image: {value!r}")
    return value


def _validate_relative_posix_file(path: Any, *, field_name: str) -> str:
    if not isinstance(path, str) or not path:
        raise ValueError(f"{field_name} must be a non-empty string, got {path!r}")
    if path.strip() != path:
        raise ValueError(f"{field_name} must not have leading/trailing whitespace: {path!r}")
    if any(ch in _SHELL_UNSAFE_CHARS or ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise ValueError(f"{field_name} contains unsafe characters: {path!r}")
    if path.startswith("/"):
        raise ValueError(f"{field_name} must be a relative POSIX path: {path!r}")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"{field_name} contains invalid path segment: {path!r}")
    return path


def _validate_test_node_id(node_id: Any, *, field_name: str) -> str:
    if not isinstance(node_id, str) or not node_id.strip():
        raise ValueError(f"{field_name} entries must be non-empty strings, got {node_id!r}")
    if any(ch in "\n\r\x00" or (ord(ch) < 32 and ch != "\t") for ch in node_id):
        raise ValueError(f"{field_name} entry contains control characters: {node_id!r}")
    file_part = node_id.split("::", 1)[0]
    _validate_relative_posix_file(file_part, field_name=f"{field_name} file path")
    return node_id


def _validate_timeout_sec(value: Any, *, field_name: str, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number, got {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0 or (not allow_zero and numeric == 0):
        raise ValueError(f"{field_name} out of range: {value!r}")
    return 0.0 if numeric == 0 else numeric


def _validate_test_cmds(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        joined = " ".join(str(part).strip() for part in value if str(part).strip())
        value = joined
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"test_cmds must be a non-empty string, got {value!r}")
    cleaned = value.strip()
    if any(ch in _TEST_CMD_FORBIDDEN_CHARS or (ord(ch) < 32 and ch != "\t") for ch in cleaned):
        raise ValueError(f"test_cmds contains unsafe or control characters: {cleaned!r}")
    try:
        tokens = shlex.split(cleaned)
    except ValueError as exc:
        raise ValueError(f"test_cmds has invalid shell quoting: {cleaned!r}") from exc
    if not tokens:
        raise ValueError("test_cmds must contain at least one token")
    return cleaned


_DIFF_GIT_RE = re.compile(r"^diff --git a/(.+) b/(.+)$")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _validate_patch_targets(patch_text: str, *, field_name: str) -> None:
    if not patch_text:
        return
    old_rem = 0
    new_rem = 0
    in_hunk = False
    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
            old_rem = 0
            new_rem = 0
            match = _DIFF_GIT_RE.match(line)
            if not match:
                raise ValueError(f"{field_name} has malformed diff header: {line!r}")
            for rel in (match.group(1), match.group(2)):
                _validate_relative_posix_file(rel, field_name=field_name)
            continue

        if in_hunk:
            if line.startswith("\\ No newline at end of file"):
                continue
            if line.startswith(" "):
                old_rem = max(0, old_rem - 1)
                new_rem = max(0, new_rem - 1)
                if old_rem == 0 and new_rem == 0:
                    in_hunk = False
                continue
            if line.startswith("-"):
                old_rem = max(0, old_rem - 1)
                if old_rem == 0 and new_rem == 0:
                    in_hunk = False
                continue
            if line.startswith("+"):
                new_rem = max(0, new_rem - 1)
                if old_rem == 0 and new_rem == 0:
                    in_hunk = False
                continue
            in_hunk = False

        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            old_rem = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            new_rem = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            in_hunk = old_rem > 0 or new_rem > 0
            continue

        if line.startswith(("--- ", "+++ ")):
            raw_path = line[4:].split("\t", 1)[0].strip()
            if raw_path == "/dev/null":
                continue
            rel = raw_path[2:] if raw_path.startswith(("a/", "b/")) else raw_path
            _validate_relative_posix_file(rel, field_name=field_name)
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            raw_path = line.split(" ", 2)[2].strip()
            _validate_relative_posix_file(raw_path, field_name=field_name)


def parse_log_pytest(log: str) -> dict[str, str]:
    """Parse standard ``pytest -rA`` summary lines (upstream ``parse_log_pytest``)."""
    test_status_map: dict[str, str] = {}
    for line in log.splitlines():
        if any(line.startswith(status) for status in _TEST_STATUS_VALUES):
            if line.startswith("FAILED"):
                line = line.replace(" - ", " ")
            parts = line.split()
            if len(parts) <= 1:
                continue
            test_status_map[parts[1]] = parts[0]
    return test_status_map


def parse_log_pytest_options(log: str) -> dict[str, str]:
    """Parse pytest logs with parametrized option paths (upstream ``parse_log_pytest_options``)."""
    option_pattern = re.compile(r"(.*?)\[(.*)\]")
    test_status_map: dict[str, str] = {}
    for line in log.splitlines():
        if any(line.startswith(status) for status in _TEST_STATUS_VALUES):
            if line.startswith("FAILED"):
                line = line.replace(" - ", " ")
            parts = line.split()
            if len(parts) <= 1:
                continue
            has_option = option_pattern.search(parts[1])
            if has_option:
                main_part, option = has_option.groups()
                if option.startswith("/") and not option.startswith("//") and "*" not in option:
                    option = "/" + option.split("/")[-1]
                test_name = f"{main_part}[{option}]"
            else:
                test_name = parts[1]
            test_status_map[test_name] = parts[0]
    return test_status_map


def parse_log_pytest_v2(log: str) -> dict[str, str]:
    """Parse pytest logs stripping ANSI escapes and legacy suffix statuses."""
    test_status_map: dict[str, str] = {}
    escapes = "".join(chr(char) for char in range(1, 32))
    translator = str.maketrans("", "", escapes)
    for line in log.splitlines():
        cleaned = re.sub(r"\[(\d+)m", "", line).translate(translator)
        if any(cleaned.startswith(status) for status in _TEST_STATUS_VALUES):
            if cleaned.startswith("FAILED"):
                cleaned = cleaned.replace(" - ", " ")
            parts = cleaned.split()
            if len(parts) >= 2:
                test_status_map[parts[1]] = parts[0]
        elif any(cleaned.endswith(status) for status in _TEST_STATUS_VALUES):
            parts = cleaned.split()
            if len(parts) >= 2:
                test_status_map[parts[0]] = parts[1]
    return test_status_map


def parse_log_pytest_pydantic(log: str) -> dict[str, str]:
    """Parse Pydantic pytest logs stripping ``FAILED [...]`` brackets before node IDs."""
    test_status_map: dict[str, str] = {}
    escapes = "".join(chr(char) for char in range(1, 32))
    translator = str.maketrans("", "", escapes)
    for line in log.splitlines():
        cleaned = re.sub(r"\[(\d+)m", "", line).translate(translator)
        cleaned = re.sub(r"FAILED\s*\[.*?\]", "FAILED", cleaned)
        if any(cleaned.startswith(status) for status in _TEST_STATUS_VALUES):
            if cleaned.startswith("FAILED"):
                cleaned = cleaned.replace(" - ", " ")
            parts = cleaned.split()
            if len(parts) >= 2:
                test_status_map[parts[1]] = parts[0]
        elif any(cleaned.endswith(status) for status in _TEST_STATUS_VALUES):
            parts = cleaned.split()
            if len(parts) >= 2:
                test_status_map[parts[0]] = parts[1]
    return test_status_map


LOG_PARSERS: dict[str, Callable[[str], dict[str, str]]] = {
    "parse_log_pytest": parse_log_pytest,
    "parse_log_pytest_options": parse_log_pytest_options,
    "parse_log_pytest_v2": parse_log_pytest_v2,
    "parse_log_pytest_pydantic": parse_log_pytest_pydantic,
}
SUPPORTED_LOG_PARSERS = frozenset(LOG_PARSERS.keys())


def _validate_log_parser(value: Any) -> str:
    if not isinstance(value, str) or value.strip() not in SUPPORTED_LOG_PARSERS:
        raise ValueError(
            f"unsupported log_parser {value!r}; expected one of {sorted(SUPPORTED_LOG_PARSERS)}"
        )
    return value.strip()


def parse_swe_evo_log(log: str, *, log_parser: str = DEFAULT_LOG_PARSER) -> dict[str, str]:
    """Dispatch pytest output parsing to the named upstream SWE-EVO log parser."""
    parser_name = _validate_log_parser(log_parser)
    return LOG_PARSERS[parser_name](log)


@dataclass(frozen=True)
class SweEvoInstance:
    """Validated SWE-EVO release-to-release evolution record."""

    instance_id: str
    repo: str
    base_commit: str
    problem_statement: str
    image: str
    fail_to_pass: tuple[str, ...]
    pass_to_pass: tuple[str, ...] = ()
    patch: str = ""
    test_patch: str = ""
    start_version: str = ""
    end_version: str = ""
    end_version_commit: str = ""
    environment_setup_commit: str = ""
    test_cmds: str = DEFAULT_TEST_CMD
    log_parser: str = DEFAULT_LOG_PARSER
    env_name: str = DEFAULT_ENV_NAME

    def __post_init__(self) -> None:
        _validate_identifier(self.instance_id, field_name="instance_id", pattern=_INSTANCE_ID_RE)
        if not isinstance(self.repo, str) or not self.repo.strip():
            raise ValueError(f"repo must be a non-empty string, got {self.repo!r}")
        _validate_commit_sha(self.base_commit, field_name="base_commit")
        _validate_commit_sha(
            self.end_version_commit, field_name="end_version_commit", allow_empty=True
        )
        _validate_commit_sha(
            self.environment_setup_commit,
            field_name="environment_setup_commit",
            allow_empty=True,
        )
        if not isinstance(self.problem_statement, str) or not self.problem_statement.strip():
            raise ValueError("problem_statement must be a non-empty string")
        _validate_image_name(self.image)
        if not self.fail_to_pass:
            raise ValueError("fail_to_pass must contain at least one test node id")
        for node_id in self.fail_to_pass:
            _validate_test_node_id(node_id, field_name="fail_to_pass")
        for node_id in self.pass_to_pass:
            _validate_test_node_id(node_id, field_name="pass_to_pass")
        if not isinstance(self.patch, str):
            raise ValueError(f"patch must be a string, got {type(self.patch).__name__}")
        if not isinstance(self.test_patch, str):
            raise ValueError(f"test_patch must be a string, got {type(self.test_patch).__name__}")
        _validate_patch_targets(self.patch, field_name="patch")
        _validate_patch_targets(self.test_patch, field_name="test_patch")
        _validate_test_cmds(self.test_cmds)
        _validate_log_parser(self.log_parser)
        _validate_identifier(self.env_name, field_name="env_name", pattern=_ENV_NAME_RE)


@dataclass(frozen=True)
class SweEvoManifestEntry:
    """One frozen task specification inside a Tier 2 SWE-EVO slice manifest."""

    instance_id: str
    task_slug: str
    repo: str
    start_version: str
    end_version: str
    difficulty: str
    base_commit: str
    end_version_commit: str
    image: str
    log_parser: str
    test_cmds: str
    patch_file_count: int
    test_patch_file_count: int
    fail_to_pass_count: int
    pass_to_pass_count: int

    def __post_init__(self) -> None:
        _validate_identifier(self.instance_id, field_name="instance_id", pattern=_INSTANCE_ID_RE)
        expected_slug = swe_evo_task_slug(self.instance_id)
        if self.task_slug != expected_slug:
            raise ValueError(
                f"manifest task_slug mismatch for {self.instance_id!r}: "
                f"expected {expected_slug!r}, got {self.task_slug!r}"
            )
        if not isinstance(self.repo, str) or not self.repo.strip():
            raise ValueError(f"repo must be a non-empty string, got {self.repo!r}")
        if not isinstance(self.start_version, str) or not self.start_version.strip():
            raise ValueError(f"start_version must be non-empty, got {self.start_version!r}")
        if not isinstance(self.end_version, str) or not self.end_version.strip():
            raise ValueError(f"end_version must be non-empty, got {self.end_version!r}")
        if self.difficulty not in _ALLOWED_DIFFICULTIES:
            allowed = sorted(_ALLOWED_DIFFICULTIES)
            raise ValueError(f"difficulty must be one of {allowed}, got {self.difficulty!r}")
        _validate_commit_sha(self.base_commit, field_name="base_commit")
        _validate_commit_sha(self.end_version_commit, field_name="end_version_commit")
        if self.base_commit == self.end_version_commit:
            raise ValueError(
                f"base_commit and end_version_commit must differ for {self.instance_id!r}"
            )
        _validate_image_name(self.image)
        _validate_log_parser(self.log_parser)
        _validate_test_cmds(self.test_cmds)
        for name, val in (
            ("patch_file_count", self.patch_file_count),
            ("test_patch_file_count", self.test_patch_file_count),
            ("fail_to_pass_count", self.fail_to_pass_count),
        ):
            if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                raise ValueError(f"{name} must be a positive int, got {val!r}")
        if (
            isinstance(self.pass_to_pass_count, bool)
            or not isinstance(self.pass_to_pass_count, int)
            or self.pass_to_pass_count < 0
        ):
            raise ValueError(
                f"pass_to_pass_count must be >= 0 int, got {self.pass_to_pass_count!r}"
            )


@dataclass(frozen=True)
class SweEvoManifest:
    """Versioned, reproducible Tier 2 SWE-EVO slice manifest."""

    schema_version: str
    benchmark: str
    slice_id: str
    dataset: str
    config: str
    split: str
    license: str
    selection_policy: str
    tasks: tuple[SweEvoManifestEntry, ...]
    source_path: Path | None = None

    def __post_init__(self) -> None:
        if self.schema_version != TIER2_MANIFEST_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported manifest schema_version {self.schema_version!r}; "
                f"expected {TIER2_MANIFEST_SCHEMA_VERSION!r}"
            )
        if self.benchmark != "swe_evo":
            raise ValueError(f"expected benchmark='swe_evo', got {self.benchmark!r}")
        if not self.slice_id.strip():
            raise ValueError("slice_id must be a non-empty string")
        if not self.tasks:
            raise ValueError("manifest must contain at least one task")
        seen_ids: set[str] = set()
        seen_slugs: set[str] = set()
        for entry in self.tasks:
            if entry.instance_id in seen_ids:
                raise ValueError(f"duplicate instance_id in manifest: {entry.instance_id!r}")
            if entry.task_slug in seen_slugs:
                raise ValueError(f"duplicate task_slug in manifest: {entry.task_slug!r}")
            seen_ids.add(entry.instance_id)
            seen_slugs.add(entry.task_slug)

    @property
    def instance_ids(self) -> tuple[str, ...]:
        return tuple(entry.instance_id for entry in self.tasks)

    @property
    def task_slugs(self) -> tuple[str, ...]:
        return tuple(entry.task_slug for entry in self.tasks)


@dataclass(frozen=True)
class SweEvoExportSummary:
    """Summary returned after materializing SWE-EVO Harbor task directories."""

    output_dir: Path
    tasks_written: int
    task_dirs: tuple[Path, ...]


@dataclass(frozen=True)
class SweEvoScoreBreakdown:
    """Canonical SWE-EVO evaluation breakdown for a single instance."""

    resolved: bool
    fix_rate: float
    f2p_passed: int
    f2p_failed: int
    f2p_total: int
    f2p_pass_rate: float
    p2p_passed: int
    p2p_failed: int
    p2p_total: int
    p2p_pass_rate: float
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "benchmark": "swe_evo",
            "resolved": self.resolved,
            "fix_rate": self.fix_rate,
            "f2p_passed": self.f2p_passed,
            "f2p_failed": self.f2p_failed,
            "f2p_total": self.f2p_total,
            "f2p_pass_rate": self.f2p_pass_rate,
            "p2p_passed": self.p2p_passed,
            "p2p_failed": self.p2p_failed,
            "p2p_total": self.p2p_total,
            "p2p_pass_rate": self.p2p_pass_rate,
            "status": self.status,
        }


@dataclass(frozen=True)
class SweEvoAntiLeakageReport:
    """Result of host-side anti-leakage checks on a materialized SWE-EVO Harbor task."""

    ok: bool
    violations: tuple[str, ...] = ()


def swe_evo_task_slug(instance_id: str) -> str:
    """Convert a SWE-EVO ``instance_id`` to a deterministic Harbor directory slug."""
    _validate_identifier(instance_id, field_name="instance_id", pattern=_INSTANCE_ID_RE)
    digest = hashlib.sha256(instance_id.encode("utf-8")).hexdigest()[:8]
    normalized = _SLUG_NON_ALNUM_RE.sub("-", instance_id.lower())
    normalized = _SLUG_DASH_RUN_RE.sub("-", normalized).strip("-")
    prefix = (normalized[:47].rstrip("-")) or "evo"
    return f"swe-evo-{prefix}-{digest}"


def _parse_test_list(raw_value: Any, *, field_name: str) -> tuple[str, ...]:
    if raw_value is None or raw_value == "":
        return ()
    if isinstance(raw_value, str):
        try:
            decoded = json.loads(raw_value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{field_name} string must be a valid JSON list: {exc}") from exc
        raw_value = decoded
    if not isinstance(raw_value, (list, tuple)):
        raise ValueError(f"{field_name} must be a list of test ids, got {type(raw_value).__name__}")
    return tuple(_validate_test_node_id(item, field_name=field_name) for item in raw_value)


def parse_swe_evo_record(record: Mapping[str, Any]) -> SweEvoInstance:
    """Parse one raw ``Fsoft-AIC/SWE-EVO`` mapping into a validated ``SweEvoInstance``."""
    if not isinstance(record, Mapping):
        raise ValueError(f"SWE-EVO record must be a mapping, got {type(record).__name__}")

    instance_id = _validate_identifier(
        record.get("instance_id"), field_name="instance_id", pattern=_INSTANCE_ID_RE
    )
    repo = str(record.get("repo") or "").strip()
    if not repo:
        raise ValueError(f"SWE-EVO record {instance_id!r} is missing repo")
    base_commit = _validate_commit_sha(record.get("base_commit"), field_name="base_commit")
    end_version_commit = _validate_commit_sha(
        record.get("end_version_commit"), field_name="end_version_commit", allow_empty=True
    )
    environment_setup_commit = _validate_commit_sha(
        record.get("environment_setup_commit"),
        field_name="environment_setup_commit",
        allow_empty=True,
    )
    raw_problem = record.get("problem_statement")
    if not isinstance(raw_problem, str) or not raw_problem.strip():
        raise ValueError(f"SWE-EVO record {instance_id!r} is missing problem_statement")
    image = _validate_image_name(record.get("image") or record.get("image_name"))

    raw_f2p = record.get("FAIL_TO_PASS")
    if raw_f2p is None:
        raw_f2p = record.get("fail_to_pass")
    raw_p2p = record.get("PASS_TO_PASS")
    if raw_p2p is None:
        raw_p2p = record.get("pass_to_pass")

    fail_to_pass = _parse_test_list(raw_f2p, field_name="FAIL_TO_PASS")
    pass_to_pass = _parse_test_list(raw_p2p, field_name="PASS_TO_PASS")

    raw_patch = record.get("patch")
    patch_text = "" if raw_patch is None else raw_patch
    raw_test_patch = record.get("test_patch")
    test_patch_text = "" if raw_test_patch is None else raw_test_patch

    raw_test_cmds = record.get("test_cmds")
    test_cmds = (
        DEFAULT_TEST_CMD
        if raw_test_cmds is None or raw_test_cmds == ""
        else _validate_test_cmds(raw_test_cmds)
    )
    raw_parser = record.get("log_parser")
    log_parser = (
        DEFAULT_LOG_PARSER
        if raw_parser is None or raw_parser == ""
        else _validate_log_parser(raw_parser)
    )
    raw_env_name = record.get("env_name")
    env_name = (
        DEFAULT_ENV_NAME
        if raw_env_name is None or raw_env_name == ""
        else _validate_identifier(raw_env_name, field_name="env_name", pattern=_ENV_NAME_RE)
    )

    return SweEvoInstance(
        instance_id=instance_id,
        repo=repo,
        base_commit=base_commit,
        problem_statement=raw_problem,
        image=image,
        fail_to_pass=fail_to_pass,
        pass_to_pass=pass_to_pass,
        patch=patch_text,
        test_patch=test_patch_text,
        start_version=str(record.get("start_version") or "").strip(),
        end_version=str(record.get("end_version") or "").strip(),
        end_version_commit=end_version_commit,
        environment_setup_commit=environment_setup_commit,
        test_cmds=test_cmds,
        log_parser=log_parser,
        env_name=env_name,
    )


def _unwrap_hf_row(item: Any) -> Mapping[str, Any]:
    if isinstance(item, Mapping):
        inner = item.get("row")
        if isinstance(inner, Mapping):
            return inner
        return item
    raise ValueError(f"expected JSON object row, got {type(item).__name__}")


def load_swe_evo_file(
    path: Path | str,
    *,
    instance_ids: Sequence[str] | None = None,
) -> list[SweEvoInstance]:
    """Load SWE-EVO instances from local JSONL, JSON array, or HF ``rows`` JSON."""
    file_path = Path(path).expanduser().resolve()
    raw_text = file_path.read_text(encoding="utf-8").strip()
    if not raw_text:
        return []
    if file_path.suffix.lower() == ".jsonl":
        records = [
            _unwrap_hf_row(json.loads(line))
            for line in raw_text.splitlines()
            if line.strip()
        ]
    else:
        decoded = json.loads(raw_text)
        if isinstance(decoded, list):
            records = [_unwrap_hf_row(item) for item in decoded]
        elif isinstance(decoded, Mapping) and isinstance(decoded.get("rows"), list):
            records = [_unwrap_hf_row(item) for item in decoded["rows"]]
        elif isinstance(decoded, Mapping):
            records = [_unwrap_hf_row(decoded)]
        else:
            raise ValueError(f"unsupported SWE-EVO JSON payload in {file_path}")
    id_filter = set(instance_ids) if instance_ids is not None else None
    parsed: list[SweEvoInstance] = []
    for record in records:
        if id_filter is not None and record.get("instance_id") not in id_filter:
            continue
        parsed.append(parse_swe_evo_record(record))
    return parsed


def fetch_swe_evo_split(
    split: str = HF_SWE_EVO_SPLIT,
    *,
    dataset: str = HF_SWE_EVO_DATASET,
    config: str = HF_SWE_EVO_CONFIG,
    instance_ids: Sequence[str] | None = None,
    limit: int | None = None,
    offset: int = 0,
    timeout_sec: float = 30.0,
) -> list[SweEvoInstance]:
    """Fetch SWE-EVO rows from the public HuggingFace datasets-server API."""
    _validate_identifier(split, field_name="split", pattern=_SPLIT_NAME_RE)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError(f"offset must be >= 0, got {offset!r}")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
        raise ValueError(f"limit must be >= 0 or None, got {limit!r}")
    if limit == 0:
        return []

    id_filter = set(instance_ids) if instance_ids is not None else None
    instances: list[SweEvoInstance] = []
    cursor = offset
    while True:
        remaining = None if limit is None else (limit - len(instances))
        if remaining is not None and remaining <= 0:
            break
        batch_len = (
            HF_FETCH_BATCH_SIZE
            if (remaining is None or id_filter is not None)
            else min(HF_FETCH_BATCH_SIZE, remaining)
        )
        query = urllib.parse.urlencode(
            {
                "dataset": dataset,
                "config": config,
                "split": split,
                "offset": cursor,
                "length": batch_len,
            }
        )
        url = f"{HF_DATASETS_SERVER_URL}?{query}"
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "olympus4swe-swe-evo/1.0"},
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows = payload.get("rows") if isinstance(payload, Mapping) else None
        if not isinstance(rows, list) or not rows:
            break
        for row_item in rows:
            raw = _unwrap_hf_row(row_item)
            if id_filter is not None and raw.get("instance_id") not in id_filter:
                continue
            instances.append(parse_swe_evo_record(raw))
            if limit is not None and len(instances) >= limit:
                return instances
        cursor += len(rows)
        if len(rows) < batch_len:
            break
    return instances


def load_swe_evo_manifest(path: Path | str = DEFAULT_TIER2_MANIFEST_PATH) -> SweEvoManifest:
    """Load and strictly validate a frozen Tier 2 SWE-EVO manifest JSON file."""
    manifest_path = Path(path).expanduser().resolve()
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError(f"SWE-EVO manifest must be a JSON object: {manifest_path}")
    raw_tasks = payload.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ValueError(f"SWE-EVO manifest tasks must be a non-empty list: {manifest_path}")
    entries: list[SweEvoManifestEntry] = []
    for raw_entry in raw_tasks:
        if not isinstance(raw_entry, Mapping):
            raise ValueError("SWE-EVO manifest task entry must be a JSON object")
        entries.append(
            SweEvoManifestEntry(
                instance_id=str(raw_entry.get("instance_id") or ""),
                task_slug=str(raw_entry.get("task_slug") or ""),
                repo=str(raw_entry.get("repo") or ""),
                start_version=str(raw_entry.get("start_version") or ""),
                end_version=str(raw_entry.get("end_version") or ""),
                difficulty=str(raw_entry.get("difficulty") or ""),
                base_commit=str(raw_entry.get("base_commit") or ""),
                end_version_commit=str(raw_entry.get("end_version_commit") or ""),
                image=str(raw_entry.get("image") or ""),
                log_parser=str(raw_entry.get("log_parser") or ""),
                test_cmds=str(raw_entry.get("test_cmds") or ""),
                patch_file_count=raw_entry.get("patch_file_count", 0),
                test_patch_file_count=raw_entry.get("test_patch_file_count", 0),
                fail_to_pass_count=raw_entry.get("fail_to_pass_count", 0),
                pass_to_pass_count=raw_entry.get("pass_to_pass_count", 0),
            )
        )
    return SweEvoManifest(
        schema_version=str(payload.get("schema_version") or ""),
        benchmark=str(payload.get("benchmark") or ""),
        slice_id=str(payload.get("slice_id") or ""),
        dataset=str(payload.get("dataset") or ""),
        config=str(payload.get("config") or HF_SWE_EVO_CONFIG),
        split=str(payload.get("split") or HF_SWE_EVO_SPLIT),
        license=str(payload.get("license") or ""),
        selection_policy=str(payload.get("selection_policy") or ""),
        tasks=tuple(entries),
        source_path=manifest_path,
    )


def verify_swe_evo_slice_matches_manifest(
    instances: Sequence[SweEvoInstance],
    manifest: SweEvoManifest,
    *,
    strict: bool = True,
) -> tuple[SweEvoInstance, ...]:
    """Filter and order instances to match ``manifest``, validating commits, image, and parser."""
    by_id = {instance.instance_id: instance for instance in instances}
    ordered: list[SweEvoInstance] = []
    missing: list[str] = []
    mismatches: list[str] = []
    for entry in manifest.tasks:
        instance = by_id.get(entry.instance_id)
        if instance is None:
            missing.append(entry.instance_id)
            continue
        if instance.base_commit != entry.base_commit:
            mismatches.append(
                f"{entry.instance_id}: base_commit "
                f"{instance.base_commit!r} != {entry.base_commit!r}"
            )
        if instance.end_version_commit and instance.end_version_commit != entry.end_version_commit:
            mismatches.append(
                f"{entry.instance_id}: end_version_commit "
                f"{instance.end_version_commit!r} != {entry.end_version_commit!r}"
            )
        elif not instance.end_version_commit and entry.end_version_commit:
            instance = replace(instance, end_version_commit=entry.end_version_commit)
        if instance.image != entry.image:
            mismatches.append(f"{entry.instance_id}: image {instance.image!r} != {entry.image!r}")
        if instance.log_parser != entry.log_parser:
            mismatches.append(
                f"{entry.instance_id}: log_parser {instance.log_parser!r} != {entry.log_parser!r}"
            )
        ordered.append(instance)
    if mismatches:
        raise ValueError("SWE-EVO manifest contract mismatch: " + "; ".join(mismatches))
    if strict and missing:
        raise ValueError(
            f"SWE-EVO input is missing {len(missing)} manifest task(s): {', '.join(missing)}"
        )
    return tuple(ordered)


def extract_test_directives_from_patch(
    test_patch: str,
    *,
    fail_to_pass: Sequence[str] = (),
    pass_to_pass: Sequence[str] = (),
) -> tuple[str, ...]:
    """Derive pytest file targets from ``test_patch`` and test lists."""
    hdr_re = re.compile(r"^diff --git a/(.*?) b/(.*?)$", re.M)
    matches = list(hdr_re.finditer(test_patch or ""))
    deleted_paths: set[str] = set()
    directives: list[str] = []
    seen: set[str] = set()

    for idx, match in enumerate(matches):
        bpath = match.group(2)
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(test_patch)
        block = test_patch[start:end]
        if re.search(r"(?m)^deleted file mode \d+", block) or re.search(
            r"(?m)^\+\+\+ /dev/null", block
        ):
            deleted_paths.add(bpath)
            continue
        if any(bpath.lower().endswith(ext) for ext in _NON_TEST_EXTS):
            continue
        _validate_relative_posix_file(bpath, field_name="test_directive")
        if bpath not in seen:
            seen.add(bpath)
            directives.append(bpath)

    for node_id in (*fail_to_pass, *pass_to_pass):
        file_part = node_id.split("::", 1)[0]
        if file_part in deleted_paths or file_part in seen:
            continue
        if any(file_part.lower().endswith(ext) for ext in _NON_TEST_EXTS):
            continue
        _validate_relative_posix_file(file_part, field_name="test_directive")
        seen.add(file_part)
        directives.append(file_part)

    return tuple(directives)


def compute_swe_evo_score(
    test_status_map: Mapping[str, str],
    *,
    fail_to_pass: Sequence[str],
    pass_to_pass: Sequence[str],
) -> SweEvoScoreBreakdown:
    """Compute official SWE-EVO Fix Rate, F2P Pass Rate, P2P Pass Rate, and Resolved status.

    Follows ``FSoft-AI4Code/SWE-EVO`` ``SWE-bench/evaluate_instance.py``:
    - ``fix_rate = f2p_passed / f2p_total`` iff ``p2p_failed == 0`` and ``f2p_total > 0``.
    - ``resolved = True`` iff ``f2p_total > 0``, ``f2p_failed == 0``, and ``p2p_failed == 0``.
    - Any test absent from ``test_status_map`` counts as failed (fail closed).
    """
    f2p_total = len(fail_to_pass)
    p2p_total = len(pass_to_pass)
    if f2p_total == 0:
        return SweEvoScoreBreakdown(
            resolved=False,
            fix_rate=0.0,
            f2p_passed=0,
            f2p_failed=0,
            f2p_total=0,
            f2p_pass_rate=0.0,
            p2p_passed=0,
            p2p_failed=p2p_total,
            p2p_total=p2p_total,
            p2p_pass_rate=0.0 if p2p_total > 0 else 1.0,
            status="empty_fail_to_pass",
        )

    f2p_passed = sum(
        1 for test_id in fail_to_pass if test_status_map.get(test_id) in _PASS_STATUSES
    )
    f2p_failed = f2p_total - f2p_passed
    p2p_passed = sum(
        1 for test_id in pass_to_pass if test_status_map.get(test_id) in _PASS_STATUSES
    )
    p2p_failed = p2p_total - p2p_passed

    f2p_pass_rate = round(f2p_passed / f2p_total, 6)
    p2p_pass_rate = round(p2p_passed / p2p_total, 6) if p2p_total > 0 else 1.0
    fix_rate = f2p_pass_rate if p2p_failed == 0 else 0.0
    resolved = f2p_failed == 0 and p2p_failed == 0

    if resolved:
        status = "passed"
    elif p2p_failed > 0:
        status = "regression_failed"
    elif f2p_passed > 0:
        status = "partial_fix"
    else:
        status = "failed"

    return SweEvoScoreBreakdown(
        resolved=resolved,
        fix_rate=fix_rate,
        f2p_passed=f2p_passed,
        f2p_failed=f2p_failed,
        f2p_total=f2p_total,
        f2p_pass_rate=f2p_pass_rate,
        p2p_passed=p2p_passed,
        p2p_failed=p2p_failed,
        p2p_total=p2p_total,
        p2p_pass_rate=p2p_pass_rate,
        status=status,
    )


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _infer_difficulty(instance: SweEvoInstance) -> str:
    patch_files = len(re.findall(r"^diff --git ", instance.patch, re.M))
    total_tests = len(instance.fail_to_pass) + len(instance.pass_to_pass)
    if patch_files <= 6 and total_tests < 500:
        return "compact"
    if patch_files <= 18 and total_tests < 1000:
        return "medium"
    return "hard"


def _render_task_toml(
    instance: SweEvoInstance,
    *,
    agent_timeout_sec: float,
    verifier_timeout_sec: float,
) -> str:
    lines = [
        "[metadata]",
        f"benchmark = {_toml_string('swe_evo')}",
        f"instance_id = {_toml_string(instance.instance_id)}",
        f"repo = {_toml_string(instance.repo)}",
        f"base_commit = {_toml_string(instance.base_commit)}",
        f"start_version = {_toml_string(instance.start_version)}",
        f"end_version = {_toml_string(instance.end_version)}",
        f"category = {_toml_string('release_evolution')}",
        f"difficulty = {_toml_string(_infer_difficulty(instance))}",
        f"language = {_toml_string('python')}",
        f"source_image = {_toml_string(instance.image)}",
        f"log_parser = {_toml_string(instance.log_parser)}",
        f"fail_to_pass_count = {len(instance.fail_to_pass)}",
        f"pass_to_pass_count = {len(instance.pass_to_pass)}",
        "",
        "[environment]",
        "# docker_image omitted intentionally so environment/Dockerfile is built and cached.",
        "",
        "[agent]",
        f"timeout_sec = {agent_timeout_sec:g}",
        "",
        "[verifier]",
        f"timeout_sec = {verifier_timeout_sec:g}",
        "",
    ]
    return "\n".join(lines)


def _render_instruction_md(instance: SweEvoInstance) -> str:
    """Render agent instructions strictly from ``problem_statement`` (zero test/gold leakage)."""
    version_line = (
        f"- Release transition: `{instance.start_version}` -> `{instance.end_version}`"
        if instance.start_version and instance.end_version
        else ""
    )
    parts = [
        f"# SWE-EVO Task: {instance.instance_id}",
        "",
        f"- Repository: `{instance.repo}`",
        f"- Base commit: `{instance.base_commit}`",
    ]
    if version_line:
        parts.append(version_line)
    parts.extend(
        [
            "- Workspace: `/testbed`",
            "",
            "Implement the software evolution requirements described below directly inside "
            "`/testbed` while preserving backward compatibility with existing tests.",
            "",
            "## Software Requirements Specification",
            "",
            instance.problem_statement.strip(),
            "",
        ]
    )
    return "\n".join(parts)


def _render_dockerfile(instance: SweEvoInstance) -> str:
    """Build an anti-leakage image pinned to ``base_commit`` with future git history stripped."""
    q_base = shlex.quote(instance.base_commit)
    steps: list[str] = [
        "set -eu",
        "cd /testbed",
        f"git -c safe.directory=/testbed checkout --force {q_base}",
        "git -c safe.directory=/testbed clean -fdx",
        "BASE=$(git -c safe.directory=/testbed rev-parse --verify HEAD^{commit})",
        f'if [ "$BASE" != {q_base} ]; then echo "base_commit mismatch: $BASE" >&2; exit 1; fi',
        "TMPGIT=$(mktemp -d /tmp/swe-evo-git.XXXXXX)",
        'git -C "$TMPGIT" init -q --bare',
        'git -c safe.directory=/testbed update-ref refs/heads/__swe_evo_base "$BASE"',
        'git -C "$TMPGIT" -c safe.directory=\'*\''
        ' fetch -q --depth=1 --no-tags file:///testbed'
        ' refs/heads/__swe_evo_base:refs/heads/__swe_evo_tmp',
        "rm -rf /testbed/.git",
        'mv "$TMPGIT" /testbed/.git',
        "git -c safe.directory=/testbed config --bool core.bare false",
        'git -c safe.directory=/testbed update-ref --no-deref HEAD "$BASE"',
        "git -c safe.directory=/testbed update-ref -d refs/heads/__swe_evo_tmp 2>/dev/null || true",
        "rm -rf /testbed/.git/logs /testbed/.git/FETCH_HEAD /testbed/.git/ORIG_HEAD",
        'git -c safe.directory=/testbed reset --mixed -q "$BASE"',
        'COMMIT_COUNT=$(git -c safe.directory=/testbed rev-list --all --count | tr -d " ")',
        'REF_COUNT=$(git -c safe.directory=/testbed for-each-ref | wc -l | tr -d " ")',
        'REMOTE_COUNT=$(git -c safe.directory=/testbed remote | wc -l | tr -d " ")',
        'if [ "$COMMIT_COUNT" != "1" ] || [ "$REF_COUNT" != "0" ] || [ "$REMOTE_COUNT" != "0" ]; '
        'then echo "anti-leakage strip failed" >&2; exit 1; fi',
    ]
    if instance.end_version_commit and instance.end_version_commit != instance.base_commit:
        q_end = shlex.quote(instance.end_version_commit)
        steps.append(
            f'if git -c safe.directory=/testbed cat-file -e {q_end}^{{commit}} 2>/dev/null; '
            'then echo "future end_version_commit still present" >&2; exit 1; fi'
        )
    steps.extend(
        [
            "find /testbed -type d -name '__pycache__' -exec rm -rf {} +",
            r"find /testbed -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete",
        ]
    )
    joined = " \\\n    && ".join(steps)
    return "\n".join(
        [
            f"FROM {instance.image}",
            "",
            f"RUN {joined}",
            "",
            "WORKDIR /testbed",
            "",
        ]
    )


def _render_spec_dict(
    instance: SweEvoInstance,
    *,
    timeout_run: int,
) -> dict[str, Any]:
    directives = extract_test_directives_from_patch(
        instance.test_patch,
        fail_to_pass=instance.fail_to_pass,
        pass_to_pass=instance.pass_to_pass,
    )
    return {
        "base_commit": instance.base_commit,
        "env_name": instance.env_name,
        "fail_to_pass": list(instance.fail_to_pass),
        "instance_id": instance.instance_id,
        "log_parser": instance.log_parser,
        "pass_to_pass": list(instance.pass_to_pass),
        "repo": instance.repo,
        "test_cmds": instance.test_cmds,
        "test_directives": list(directives),
        "timeout_run": timeout_run,
    }


def _render_test_sh(instance: SweEvoInstance) -> str:
    env_name = shlex.quote(instance.env_name or DEFAULT_ENV_NAME)
    return "\n".join(
        [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            "",
            "mkdir -p /logs/verifier",
            "",
            "if [ -f /opt/miniconda3/etc/profile.d/conda.sh ]; then",
            "  # shellcheck disable=SC1091",
            "  source /opt/miniconda3/etc/profile.d/conda.sh",
            f"  conda activate {env_name} >/dev/null 2>&1 || true",
            "elif [ -f /opt/conda/etc/profile.d/conda.sh ]; then",
            "  # shellcheck disable=SC1091",
            "  source /opt/conda/etc/profile.d/conda.sh",
            f"  conda activate {env_name} >/dev/null 2>&1 || true",
            "fi",
            "",
            'PYTHON_BIN="$(command -v python3 || command -v python || true)"',
            'if [ -z "$PYTHON_BIN" ]; then',
            '  printf "0.000000\\n" > /logs/verifier/reward.txt',
            '  echo "error: neither python3 nor python found in PATH" >&2',
            "  exit 1",
            "fi",
            "",
            '"$PYTHON_BIN" /tests/verify_swe_evo.py \\',
            "  --spec /tests/spec.json \\",
            "  --test-patch /tests/test_patch.diff \\",
            "  --repo-dir /testbed \\",
            "  --reward-file /logs/verifier/reward.txt \\",
            "  --result-file /logs/verifier/swe_evo_result.json",
            "",
        ]
    )


def render_verify_swe_evo_script() -> str:
    """Return the standalone Python 3.6+ stdlib-only SWE-EVO container verifier script."""
    return '''#!/usr/bin/env python3
"""Standalone SWE-EVO verifier executed inside the Harbor container (Python 3.6+ compatible)."""

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SHELL_UNSAFE_CHARS = frozenset(";|&$`<>(){}\\\\'\\"!#~*?\\n\\r\\t\\x00")
_TEST_STATUS_VALUES = ("PASSED", "FAILED", "ERROR", "SKIPPED", "XFAIL", "XPASS")
_PASS_STATUSES = frozenset({"PASSED", "XFAIL"})
_METRICS_PREFIX = "OLYMPUS_BENCHMARK_METRICS="


def _tail(text: str, *, max_chars: int = 4000) -> str:
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _safe_repo_target(
    repo_dir: Path, raw_path: str, *, allow_terminal_symlink: bool = False
) -> Path:
    if not raw_path or raw_path.strip() != raw_path:
        raise ValueError(f"invalid test path: {raw_path!r}")
    if any(ch in _SHELL_UNSAFE_CHARS or ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
        raise ValueError(f"unsafe test path: {raw_path!r}")
    if raw_path.startswith("/"):
        raise ValueError(f"test path must be relative: {raw_path!r}")
    parts = raw_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"test path contains invalid segment: {raw_path!r}")
    repo_root = repo_dir.resolve()
    lexical = repo_root / raw_path
    if not _is_within(lexical.parent.resolve(), repo_root):
        raise ValueError(f"test path parent escapes repo root: {raw_path!r}")
    if allow_terminal_symlink and lexical.is_symlink():
        return lexical
    candidate = lexical.resolve()
    if not _is_within(candidate, repo_root):
        raise ValueError(f"test path escapes repo root: {raw_path!r}")
    return candidate


def _parse_log_pytest(log: str) -> Dict[str, str]:
    status_map: Dict[str, str] = {}
    for line in log.splitlines():
        if any(line.startswith(status) for status in _TEST_STATUS_VALUES):
            if line.startswith("FAILED"):
                line = line.replace(" - ", " ")
            parts = line.split()
            if len(parts) <= 1:
                continue
            status_map[parts[1]] = parts[0]
    return status_map


def _parse_log_pytest_options(log: str) -> Dict[str, str]:
    option_pattern = re.compile(r"(.*?)\\[(.*)\\]")
    status_map: Dict[str, str] = {}
    for line in log.splitlines():
        if any(line.startswith(status) for status in _TEST_STATUS_VALUES):
            if line.startswith("FAILED"):
                line = line.replace(" - ", " ")
            parts = line.split()
            if len(parts) <= 1:
                continue
            match = option_pattern.search(parts[1])
            if match:
                main_part, option = match.groups()
                if option.startswith("/") and not option.startswith("//") and "*" not in option:
                    option = "/" + option.split("/")[-1]
                name = f"{main_part}[{option}]"
            else:
                name = parts[1]
            status_map[name] = parts[0]
    return status_map


def _parse_log_pytest_v2(log: str) -> Dict[str, str]:
    status_map: Dict[str, str] = {}
    escapes = "".join(chr(char) for char in range(1, 32))
    translator = str.maketrans("", "", escapes)
    for line in log.splitlines():
        cleaned = re.sub(r"\\[(\\d+)m", "", line).translate(translator)
        if any(cleaned.startswith(status) for status in _TEST_STATUS_VALUES):
            if cleaned.startswith("FAILED"):
                cleaned = cleaned.replace(" - ", " ")
            parts = cleaned.split()
            if len(parts) >= 2:
                status_map[parts[1]] = parts[0]
        elif any(cleaned.endswith(status) for status in _TEST_STATUS_VALUES):
            parts = cleaned.split()
            if len(parts) >= 2:
                status_map[parts[0]] = parts[1]
    return status_map


def _parse_log_pytest_pydantic(log: str) -> Dict[str, str]:
    status_map: Dict[str, str] = {}
    escapes = "".join(chr(char) for char in range(1, 32))
    translator = str.maketrans("", "", escapes)
    for line in log.splitlines():
        cleaned = re.sub(r"\\[(\\d+)m", "", line).translate(translator)
        cleaned = re.sub(r"FAILED\\s*\\[.*?\\]", "FAILED", cleaned)
        if any(cleaned.startswith(status) for status in _TEST_STATUS_VALUES):
            if cleaned.startswith("FAILED"):
                cleaned = cleaned.replace(" - ", " ")
            parts = cleaned.split()
            if len(parts) >= 2:
                status_map[parts[1]] = parts[0]
        elif any(cleaned.endswith(status) for status in _TEST_STATUS_VALUES):
            parts = cleaned.split()
            if len(parts) >= 2:
                status_map[parts[0]] = parts[1]
    return status_map


_PARSERS = {
    "parse_log_pytest": _parse_log_pytest,
    "parse_log_pytest_options": _parse_log_pytest_options,
    "parse_log_pytest_v2": _parse_log_pytest_v2,
    "parse_log_pytest_pydantic": _parse_log_pytest_pydantic,
}


def _extract_patch_file_ops(patch_text: str) -> Tuple[List[str], List[str]]:
    hdr_re = re.compile(r"^diff --git a/(.*?) b/(.*?)$", re.M)
    matches = list(hdr_re.finditer(patch_text))
    paths_to_remove: List[str] = []
    modified_or_deleted: List[str] = []
    for idx, match in enumerate(matches):
        apath, bpath = match.group(1), match.group(2)
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(patch_text)
        block = patch_text[start:end]
        is_new = bool(
            re.search(r"(?m)^new file mode \\d+", block)
            or re.search(r"(?m)^--- /dev/null", block)
        )
        is_deleted = bool(
            re.search(r"(?m)^deleted file mode \\d+", block)
            or re.search(r"(?m)^\\+\\+\\+ /dev/null", block)
        )
        if is_new:
            paths_to_remove.append(bpath)
        else:
            modified_or_deleted.append(apath)
            if not is_deleted and bpath != apath:
                paths_to_remove.append(bpath)
    return paths_to_remove, modified_or_deleted


def _build_test_argv(test_cmds: str, directives: List[str]) -> List[str]:
    tokens = shlex.split(test_cmds)
    if not tokens:
        raise ValueError("test_cmds is empty")
    if tokens[0] == "pytest" and shutil.which("pytest") is None:
        tokens = [sys.executable, "-m", "pytest", *tokens[1:]]
    return [*tokens, *directives]


def _write_outputs(
    reward_file: Path,
    result_file: Path,
    reward: float,
    payload: Dict[str, Any],
) -> None:
    reward_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.parent.mkdir(parents=True, exist_ok=True)
    reward_file.write_text(f"{reward:.6f}\\n", encoding="utf-8")
    result_file.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\\n",
        encoding="utf-8",
    )
    metrics = payload.get("metrics") or {}
    print(f"{_METRICS_PREFIX}{json.dumps(metrics, sort_keys=True, ensure_ascii=False)}")


def _score(
    status_map: Dict[str, str],
    fail_to_pass: List[str],
    pass_to_pass: List[str],
) -> Dict[str, Any]:
    f2p_total = len(fail_to_pass)
    p2p_total = len(pass_to_pass)
    if f2p_total == 0:
        return {
            "benchmark": "swe_evo",
            "resolved": False,
            "fix_rate": 0.0,
            "f2p_passed": 0,
            "f2p_failed": 0,
            "f2p_total": 0,
            "f2p_pass_rate": 0.0,
            "p2p_passed": 0,
            "p2p_failed": p2p_total,
            "p2p_total": p2p_total,
            "p2p_pass_rate": 0.0 if p2p_total > 0 else 1.0,
            "status": "empty_fail_to_pass",
        }
    f2p_passed = sum(1 for item in fail_to_pass if status_map.get(item) in _PASS_STATUSES)
    f2p_failed = f2p_total - f2p_passed
    p2p_passed = sum(1 for item in pass_to_pass if status_map.get(item) in _PASS_STATUSES)
    p2p_failed = p2p_total - p2p_passed
    f2p_pass_rate = round(f2p_passed / f2p_total, 6)
    p2p_pass_rate = round(p2p_passed / p2p_total, 6) if p2p_total > 0 else 1.0
    fix_rate = f2p_pass_rate if p2p_failed == 0 else 0.0
    resolved = f2p_failed == 0 and p2p_failed == 0
    if resolved:
        status = "passed"
    elif p2p_failed > 0:
        status = "regression_failed"
    elif f2p_passed > 0:
        status = "partial_fix"
    else:
        status = "failed"
    return {
        "benchmark": "swe_evo",
        "resolved": resolved,
        "fix_rate": fix_rate,
        "f2p_passed": f2p_passed,
        "f2p_failed": f2p_failed,
        "f2p_total": f2p_total,
        "f2p_pass_rate": f2p_pass_rate,
        "p2p_passed": p2p_passed,
        "p2p_failed": p2p_failed,
        "p2p_total": p2p_total,
        "p2p_pass_rate": p2p_pass_rate,
        "status": status,
    }


def _resolve_restore_ref(repo_dir: Path, base_commit: str) -> str:
    if base_commit:
        check = subprocess.run(
            [
                "git",
                "-c",
                f"safe.directory={repo_dir.resolve()}",
                "cat-file",
                "-e",
                f"{base_commit}^{{commit}}",
            ],
            cwd=str(repo_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=30,
            check=False,
        )
        if check.returncode == 0:
            return base_commit
    return "HEAD"


def verify(
    *,
    spec_path: Path,
    test_patch_path: Path,
    repo_dir: Path,
    reward_file: Path,
    result_file: Path,
) -> int:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    instance_id = str(spec.get("instance_id") or "")
    base_commit = str(spec.get("base_commit") or "").strip()
    fail_to_pass = [str(item) for item in (spec.get("fail_to_pass") or [])]
    pass_to_pass = [str(item) for item in (spec.get("pass_to_pass") or [])]
    test_directives = [str(item) for item in (spec.get("test_directives") or [])]
    test_cmds = str(spec.get("test_cmds") or "pytest --continue-on-collection-errors -rA")
    log_parser_name = str(spec.get("log_parser") or "parse_log_pytest")
    timeout_run = max(60, int(spec.get("timeout_run") or 1800))

    zero_metrics = _score({}, fail_to_pass, pass_to_pass)
    result: Dict[str, Any] = {
        "instance_id": instance_id,
        "reward": 0.0,
        "status": "failed",
        "log_parser": log_parser_name,
        "metrics": zero_metrics,
        "error": None,
    }

    if log_parser_name not in _PARSERS:
        result["status"] = "unsupported_log_parser"
        result["error"] = f"unsupported log_parser: {log_parser_name!r}"
        result["metrics"] = {**zero_metrics, "status": "unsupported_log_parser"}
        _write_outputs(reward_file, result_file, 0.0, result)
        return 0

    if not fail_to_pass:
        result["status"] = "empty_fail_to_pass"
        result["error"] = "spec.json has no fail_to_pass test targets."
        _write_outputs(reward_file, result_file, 0.0, result)
        return 0

    try:
        for rel in test_directives:
            _safe_repo_target(repo_dir, rel)
    except ValueError as exc:
        result["status"] = "invalid_spec_path"
        result["error"] = str(exc)
        result["metrics"] = {**zero_metrics, "status": "invalid_spec_path"}
        _write_outputs(reward_file, result_file, 0.0, result)
        return 0

    patch_text = test_patch_path.read_text(encoding="utf-8") if test_patch_path.is_file() else ""
    if patch_text.strip():
        paths_to_remove, modified_files = _extract_patch_file_ops(patch_text)
        try:
            for rel in paths_to_remove:
                target = _safe_repo_target(repo_dir, rel, allow_terminal_symlink=True)
                if target.is_symlink() or target.is_file():
                    target.unlink()
                elif target.is_dir():
                    shutil.rmtree(target)
            for rel in modified_files:
                mod_target = _safe_repo_target(repo_dir, rel, allow_terminal_symlink=True)
                if mod_target.is_symlink():
                    mod_target.unlink()
                else:
                    _safe_repo_target(repo_dir, rel)
        except ValueError as exc:
            result["status"] = "invalid_patch_path"
            result["error"] = str(exc)
            result["metrics"] = {**zero_metrics, "status": "invalid_patch_path"}
            _write_outputs(reward_file, result_file, 0.0, result)
            return 0

        if modified_files:
            restore_ref = _resolve_restore_ref(repo_dir, base_commit)
            subprocess.run(
                [
                    "git",
                    "-c",
                    f"safe.directory={repo_dir.resolve()}",
                    "checkout",
                    restore_ref,
                    "--",
                    *modified_files,
                ],
                cwd=str(repo_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=60,
                check=False,
            )

        apply_cmd = [
            "git",
            "-c",
            f"safe.directory={repo_dir.resolve()}",
            "apply",
            "--whitespace=fix",
            str(test_patch_path.resolve()),
        ]
        apply_proc = subprocess.run(
            apply_cmd,
            cwd=str(repo_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=120,
            check=False,
        )
        result["test_patch_apply"] = {
            "command": apply_cmd,
            "exit_code": apply_proc.returncode,
            "stdout_tail": _tail(apply_proc.stdout or ""),
            "stderr_tail": _tail(apply_proc.stderr or ""),
        }
        if apply_proc.returncode != 0:
            result["status"] = "test_patch_apply_failed"
            result["error"] = f"git apply failed with exit code {apply_proc.returncode}"
            result["metrics"] = {**zero_metrics, "status": "test_patch_apply_failed"}
            _write_outputs(reward_file, result_file, 0.0, result)
            return 0

    argv = _build_test_argv(test_cmds, test_directives)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(repo_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout_run,
            check=False,
        )
        duration = round(time.monotonic() - started, 3)
        combined_output = f"{proc.stdout or ''}\\n{proc.stderr or ''}"
        status_map = _PARSERS[log_parser_name](combined_output)
        metrics = _score(status_map, fail_to_pass, pass_to_pass)
        result["test_run"] = {
            "command": argv,
            "exit_code": proc.returncode,
            "timed_out": False,
            "duration_sec": duration,
            "parsed_tests": len(status_map),
            "stdout_tail": _tail(proc.stdout or ""),
            "stderr_tail": _tail(proc.stderr or ""),
        }
        result["metrics"] = metrics
        result["reward"] = float(metrics["fix_rate"])
        result["status"] = str(metrics["status"])
        _write_outputs(reward_file, result_file, float(metrics["fix_rate"]), result)
        return 0
    except subprocess.TimeoutExpired as exc:
        duration = round(time.monotonic() - started, 3)
        stdout = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        stderr = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        result["test_run"] = {
            "command": argv,
            "exit_code": 124,
            "timed_out": True,
            "duration_sec": duration,
            "parsed_tests": 0,
            "stdout_tail": _tail(stdout),
            "stderr_tail": _tail(stderr),
        }
        result["status"] = "verifier_timeout"
        result["error"] = f"test command timed out after {timeout_run}s"
        result["metrics"] = {**zero_metrics, "status": "verifier_timeout"}
        _write_outputs(reward_file, result_file, 0.0, result)
        return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verify a SWE-EVO task inside Harbor.")
    parser.add_argument("--spec", type=Path, default=Path("/tests/spec.json"))
    parser.add_argument("--test-patch", type=Path, default=Path("/tests/test_patch.diff"))
    parser.add_argument("--repo-dir", type=Path, default=Path("/testbed"))
    parser.add_argument("--reward-file", type=Path, default=Path("/logs/verifier/reward.txt"))
    parser.add_argument(
        "--result-file",
        type=Path,
        default=Path("/logs/verifier/swe_evo_result.json"),
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    return verify(
        spec_path=args.spec,
        test_patch_path=args.test_patch,
        repo_dir=args.repo_dir,
        reward_file=args.reward_file,
        result_file=args.result_file,
    )


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _ensure_trailing_newline(text: str) -> str:
    if not text:
        return ""
    return text if text.endswith("\n") else f"{text}\n"


def materialize_swe_evo_task(
    instance: SweEvoInstance,
    task_dir: Path | str,
    *,
    agent_timeout_sec: float = DEFAULT_AGENT_TIMEOUT_SEC,
    verifier_timeout_sec: float | None = None,
) -> Path:
    """Materialize one ``SweEvoInstance`` into an anti-leakage Harbor task directory."""
    validated_agent_timeout = _validate_timeout_sec(
        agent_timeout_sec, field_name="agent_timeout_sec", allow_zero=True
    )
    resolved_verifier_timeout = (
        _validate_timeout_sec(
            verifier_timeout_sec, field_name="verifier_timeout_sec", allow_zero=False
        )
        if verifier_timeout_sec is not None
        else DEFAULT_VERIFIER_TIMEOUT_SEC
    )
    resolved_verifier_timeout = max(MIN_VERIFIER_TIMEOUT_SEC, resolved_verifier_timeout)

    root = Path(task_dir).expanduser().resolve()
    env_dir = root / "environment"
    tests_dir = root / "tests"
    env_dir.mkdir(parents=True, exist_ok=True)
    tests_dir.mkdir(parents=True, exist_ok=True)

    (root / "task.toml").write_text(
        _render_task_toml(
            instance,
            agent_timeout_sec=validated_agent_timeout,
            verifier_timeout_sec=resolved_verifier_timeout,
        ),
        encoding="utf-8",
    )
    (root / "instruction.md").write_text(_render_instruction_md(instance), encoding="utf-8")
    (env_dir / "Dockerfile").write_text(_render_dockerfile(instance), encoding="utf-8")

    (tests_dir / "test_patch.diff").write_text(
        _ensure_trailing_newline(instance.test_patch),
        encoding="utf-8",
    )
    (tests_dir / "spec.json").write_text(
        json.dumps(
            _render_spec_dict(instance, timeout_run=int(resolved_verifier_timeout)),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    verify_py = tests_dir / "verify_swe_evo.py"
    verify_py.write_text(render_verify_swe_evo_script(), encoding="utf-8")
    verify_py.chmod(stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)

    test_sh = tests_dir / "test.sh"
    test_sh.write_text(_render_test_sh(instance), encoding="utf-8")
    test_sh.chmod(stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)

    return root


def verify_swe_evo_task_anti_leakage(
    task_dir: Path | str,
    instance: SweEvoInstance,
) -> SweEvoAntiLeakageReport:
    """Host-side anti-leakage audit of a materialized SWE-EVO Harbor task directory."""
    root = Path(task_dir).expanduser().resolve()
    env_dir = root / "environment"
    tests_dir = root / "tests"
    violations: list[str] = []

    if not env_dir.is_dir():
        violations.append("missing environment/ directory")
    else:
        env_files = sorted(
            p.relative_to(env_dir).as_posix() for p in env_dir.rglob("*") if p.is_file()
        )
        if env_files != ["Dockerfile"]:
            violations.append(
                f"environment/ must contain only Dockerfile, found: {env_files}"
            )
        dockerfile_text = (env_dir / "Dockerfile").read_text(encoding="utf-8")
        if instance.base_commit not in dockerfile_text:
            violations.append("Dockerfile does not pin base_commit")
        if (
            "rev-list --all --count" not in dockerfile_text
            or "--depth=1 --no-tags" not in dockerfile_text
        ):
            violations.append("Dockerfile does not enforce single-commit shallow .git strip")
        if (
            instance.end_version_commit
            and instance.end_version_commit != instance.base_commit
            and f"cat-file -e {shlex.quote(instance.end_version_commit)}" not in dockerfile_text
        ):
            violations.append("Dockerfile does not verify absence of end_version_commit")

    instruction_path = root / "instruction.md"
    if not instruction_path.is_file():
        violations.append("missing instruction.md")
    else:
        instruction_text = instruction_path.read_text(encoding="utf-8")
        if instance.end_version_commit and instance.end_version_commit in instruction_text:
            violations.append("instruction.md leaks end_version_commit")
        if instance.test_patch.strip() and instance.test_patch.strip() in instruction_text:
            violations.append("instruction.md leaks test_patch")
        if instance.patch.strip() and instance.patch.strip() in instruction_text:
            violations.append("instruction.md leaks gold patch")

    for required in ("test.sh", "verify_swe_evo.py", "spec.json", "test_patch.diff"):
        if not (tests_dir / required).is_file():
            violations.append(f"missing host-only verifier artifact tests/{required}")

    return SweEvoAntiLeakageReport(ok=not violations, violations=tuple(violations))


def sanitize_swe_evo_repo_git(
    repo_dir: Path | str,
    *,
    expected_base_sha: str,
    forbidden_commits: Sequence[str] = (),
    forbidden_tags: Sequence[str] = (),
) -> dict[str, Any]:
    """Run ``docker_workflow_eval`` git sanitization on ``repo_dir`` and prove no future leak."""
    resolved_base = _validate_commit_sha(expected_base_sha, field_name="expected_base_sha")
    repo_path = Path(repo_dir).expanduser().resolve()
    cmd = build_git_sanitize_command(resolved_base)
    proc = subprocess.run(
        ["/bin/sh", "-c", cmd],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"SWE-EVO git anti-leakage sanitization failed (exit={proc.returncode}): "
            f"{(proc.stderr or proc.stdout).strip()}"
        )
    summary = parse_git_sanitize_stdout(proc.stdout, expected_base_sha=resolved_base)

    for raw_commit in forbidden_commits:
        commit_sha = _validate_commit_sha(raw_commit, field_name="forbidden_commit")
        if commit_sha == resolved_base:
            continue
        check = subprocess.run(
            [
                "git",
                "-c",
                f"safe.directory={repo_path}",
                "cat-file",
                "-e",
                f"{commit_sha}^{{commit}}",
            ],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if check.returncode == 0:
            raise RuntimeError(
                f"anti-leakage violation: future commit {commit_sha} is still reachable"
            )

    if forbidden_tags:
        tag_proc = subprocess.run(
            ["git", "-c", f"safe.directory={repo_path}", "tag", "-l"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        remaining_tags = {line.strip() for line in tag_proc.stdout.splitlines() if line.strip()}
        leaked_tags = sorted(tag for tag in forbidden_tags if tag in remaining_tags)
        if leaked_tags:
            raise RuntimeError(
                f"anti-leakage violation: forbidden tags still present: {leaked_tags}"
            )

    return summary


def run_materialized_swe_evo_verifier(
    task_dir: Path | str,
    *,
    repo_dir: Path | str,
    reward_file: Path | str,
    result_file: Path | str,
    python_executable: str | None = None,
    timeout_sec: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    """Execute a materialized Harbor task's ``tests/verify_swe_evo.py`` offline."""
    root = Path(task_dir).expanduser().resolve()
    argv = [
        python_executable or sys.executable,
        str(root / "tests" / "verify_swe_evo.py"),
        "--spec",
        str(root / "tests" / "spec.json"),
        "--test-patch",
        str(root / "tests" / "test_patch.diff"),
        "--repo-dir",
        str(Path(repo_dir).expanduser().resolve()),
        "--reward-file",
        str(Path(reward_file).expanduser().resolve()),
        "--result-file",
        str(Path(result_file).expanduser().resolve()),
    ]
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )


def export_swe_evo_harbor(
    instances: Sequence[SweEvoInstance],
    output_dir: Path | str,
    *,
    instance_ids: Sequence[str] | None = None,
    limit: int | None = None,
    agent_timeout_sec: float = DEFAULT_AGENT_TIMEOUT_SEC,
    verifier_timeout_sec: float | None = None,
    verify_anti_leakage: bool = True,
) -> SweEvoExportSummary:
    """Export SWE-EVO instances into Harbor task directories under ``output_dir``."""
    if limit is not None and (isinstance(limit, bool) or limit < 0):
        raise ValueError(f"limit must be >= 0 or None, got {limit!r}")
    out_root = Path(output_dir).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    id_filter = set(instance_ids) if instance_ids is not None else None
    written_dirs: list[Path] = []
    seen_slugs: set[str] = set()

    for instance in instances:
        if id_filter is not None and instance.instance_id not in id_filter:
            continue
        if limit is not None and len(written_dirs) >= limit:
            break
        slug = swe_evo_task_slug(instance.instance_id)
        if slug in seen_slugs:
            raise ValueError(
                f"duplicate SWE-EVO task slug {slug!r} for instance {instance.instance_id!r}"
            )
        seen_slugs.add(slug)
        task_dir = materialize_swe_evo_task(
            instance,
            out_root / slug,
            agent_timeout_sec=agent_timeout_sec,
            verifier_timeout_sec=verifier_timeout_sec,
        )
        if verify_anti_leakage:
            report = verify_swe_evo_task_anti_leakage(task_dir, instance)
            if not report.ok:
                raise RuntimeError(
                    f"SWE-EVO anti-leakage check failed for {instance.instance_id!r}: "
                    + "; ".join(report.violations)
                )
        written_dirs.append(task_dir)

    return SweEvoExportSummary(
        output_dir=out_root,
        tasks_written=len(written_dirs),
        task_dirs=tuple(written_dirs),
    )


def build_arg_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for exporting SWE-EVO Harbor tasks."""
    parser = argparse.ArgumentParser(
        prog="python -m tests.evals.benchmarks.swe_evo_harbor",
        description="Convert Fsoft-AIC/SWE-EVO records into Harbor Docker benchmark tasks.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Path to local SWE-EVO JSONL, JSON array, or HF rows JSON file.",
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Fetch rows from HuggingFace datasets-server (Fsoft-AIC/SWE-EVO).",
    )
    parser.add_argument(
        "--split",
        type=str,
        default=HF_SWE_EVO_SPLIT,
        help=(
            "HuggingFace dataset split to fetch when --fetch is used "
            f"(default: {HF_SWE_EVO_SPLIT})."
        ),
    )
    parser.add_argument(
        "--offset",
        type=int,
        default=0,
        help="Starting row offset when --fetch is used (default: 0).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=(
            "Destination directory for materialized Harbor task subdirectories "
            "(required unless --dry-run)."
        ),
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Path to a frozen SWE-EVO manifest JSON file.",
    )
    parser.add_argument(
        "--tier2-slice",
        action="store_true",
        help=f"Use the frozen Tier 2 SWE-EVO manifest ({DEFAULT_TIER2_MANIFEST_PATH.name}).",
    )
    parser.add_argument(
        "--strict-manifest",
        action="store_true",
        help="Fail if any manifest instance_id is missing from the input or fetched split.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of Harbor tasks to export.",
    )
    parser.add_argument(
        "--instance-id",
        action="append",
        dest="instance_ids",
        default=None,
        help="Filter to specific instance_id (repeatable).",
    )
    parser.add_argument(
        "--agent-timeout",
        type=float,
        default=DEFAULT_AGENT_TIMEOUT_SEC,
        help=(
            f"Agent timeout in seconds; 0 disables wall-clock kill and relies on StallMonitor "
            f"(default: {DEFAULT_AGENT_TIMEOUT_SEC:g})."
        ),
    )
    parser.add_argument(
        "--verifier-timeout",
        type=float,
        default=None,
        help=f"Verifier timeout in seconds (default: {DEFAULT_VERIFIER_TIMEOUT_SEC:g}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate manifest/inputs and print the resolved export plan without writing files.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for exporting SWE-EVO tasks to Harbor format."""
    args = build_arg_parser().parse_args(argv)
    if args.limit is not None and args.limit < 0:
        print(f"error: --limit must be >= 0, got {args.limit}", file=sys.stderr)
        return 2
    if args.tier2_slice and args.manifest is not None:
        print("error: specify at most one of --tier2-slice or --manifest", file=sys.stderr)
        return 2
    manifest_path = (
        DEFAULT_TIER2_MANIFEST_PATH
        if args.tier2_slice
        else (args.manifest if args.manifest is not None else None)
    )
    manifest = load_swe_evo_manifest(manifest_path) if manifest_path is not None else None

    if args.dry_run and args.input is None and not args.fetch:
        if manifest is None:
            print(
                "error: --dry-run without --input/--fetch requires --manifest or --tier2-slice",
                file=sys.stderr,
            )
            return 2
        entries = list(manifest.tasks)
        if args.instance_ids:
            wanted = set(args.instance_ids)
            entries = [e for e in entries if e.instance_id in wanted]
        if args.limit is not None:
            entries = entries[: args.limit]
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "benchmark": manifest.benchmark,
                    "slice_id": manifest.slice_id,
                    "dataset": manifest.dataset,
                    "split": manifest.split,
                    "task_count": len(entries),
                    "instance_ids": [e.instance_id for e in entries],
                    "task_slugs": [e.task_slug for e in entries],
                },
                ensure_ascii=False,
            )
        )
        return 0

    if not args.dry_run and args.output is None:
        print("error: --output is required unless --dry-run is set", file=sys.stderr)
        return 2

    if (args.input is None) == (not args.fetch):
        print("error: provide exactly one of --input or --fetch", file=sys.stderr)
        return 2

    selected_instance_ids: list[str] | None = list(args.instance_ids) if args.instance_ids else None
    if manifest is not None and selected_instance_ids is None:
        selected_instance_ids = list(manifest.instance_ids)

    if args.input is not None:
        instances = load_swe_evo_file(args.input, instance_ids=selected_instance_ids)
    else:
        fetch_split = (
            manifest.split
            if (manifest is not None and args.split == HF_SWE_EVO_SPLIT)
            else args.split
        )
        fetch_limit = args.limit if not selected_instance_ids else None
        instances = fetch_swe_evo_split(
            fetch_split,
            instance_ids=selected_instance_ids,
            limit=fetch_limit,
            offset=args.offset,
        )

    if manifest is not None:
        instances = list(
            verify_swe_evo_slice_matches_manifest(
                instances,
                manifest,
                strict=bool(args.strict_manifest),
            )
        )

    if args.dry_run:
        filtered = [
            inst
            for inst in instances
            if selected_instance_ids is None or inst.instance_id in set(selected_instance_ids)
        ]
        if args.limit is not None:
            filtered = filtered[: args.limit]
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "benchmark": "swe_evo",
                    "slice_id": manifest.slice_id if manifest is not None else None,
                    "task_count": len(filtered),
                    "instance_ids": [inst.instance_id for inst in filtered],
                    "task_slugs": [swe_evo_task_slug(inst.instance_id) for inst in filtered],
                },
                ensure_ascii=False,
            )
        )
        return 0

    summary = export_swe_evo_harbor(
        instances,
        args.output,
        instance_ids=selected_instance_ids,
        limit=args.limit,
        agent_timeout_sec=args.agent_timeout,
        verifier_timeout_sec=args.verifier_timeout,
    )
    print(
        json.dumps(
            {
                "output_dir": str(summary.output_dir),
                "slice_id": manifest.slice_id if manifest is not None else None,
                "tasks_written": summary.tasks_written,
                "task_dirs": [str(path) for path in summary.task_dirs],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

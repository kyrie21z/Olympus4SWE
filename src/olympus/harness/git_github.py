"""Deterministic Git & GitHub CLI integration service for Olympus4SWE.

Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.):
- ``gitHubCliProcess.ts``: WSL/headless ``DBUS_SESSION_BUS_ADDRESS=disabled:`` guard
  preventing ``godbus`` from leaking ``dbus-launch`` daemons and exhausting inotify.
- ``gitHubPullRequests.ts`` & ``PullRequestChecksPopover.tsx``: PR state normalization
  and ``attention`` / ``running`` / ``completed`` CI checks grouping.
- ``GitActionsControl.logic.ts``: ``requires_default_branch_confirmation`` guardrail.

Pure Python standard library + Pydantic contracts (zero extra dependencies, zero web/CLI
imports, zero shell string concatenation).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

from pydantic import Field

from olympus.core.contracts import StrictModel

SESSION_ADDRESS_PREFIX = "DBUS_SESSION_BUS_ADDRESS="
DEFAULT_READ_TIMEOUT_SECONDS = 15.0
DEFAULT_WRITE_TIMEOUT_SECONDS = 30.0
DEFAULT_STATUS_CACHE_TTL_SECONDS = 20.0
DEFAULT_CHECKS_CACHE_TTL_SECONDS = 15.0

_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@-]{0,127}$")
_SAFE_OWNER_OR_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_SSH_REMOTE_RE = re.compile(
    r"^(?:git@|ssh://git@)github\.com(?::\d+)?[:/](?P<owner>[^/]+)/(?P<name>[^/]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_ACTIONS_RUN_ID_RE = re.compile(r"/actions/runs/(?P<run_id>\d+)(?:/|$)")
_PR_URL_NUMBER_RE = re.compile(r"/pull/(?P<number>\d+)(?:/|$)")
_MERGE_TREE_CONFLICT_IN_RE = re.compile(
    r"^CONFLICT\s*\([^)]*\):\s*.*?\bin\s+(?P<path>.+?)\s*$"
)
_MERGE_TREE_MODIFY_DELETE_RE = re.compile(
    r"^CONFLICT\s*\(modify/delete\):\s*(?P<path>.+?)\s+deleted\s+in\b"
)
_MERGE_TREE_STAGE_LINE_RE = re.compile(
    r"^[0-7]{6}\s+[0-9a-f]{40,64}\s+[123]\t(?P<path>.+)$"
)

_AUTH_ERROR_MARKERS = (
    "not logged into any github hosts",
    "gh auth login",
    "authentication failed",
    "http 401",
    "bad credentials",
    "requires authentication",
    "no oauth token",
    "set the gh_token",
)

_ATTENTION_CONCLUSIONS = frozenset(
    {
        "FAILURE",
        "TIMED_OUT",
        "CANCELLED",
        "ACTION_REQUIRED",
        "STARTUP_FAILURE",
        "ERROR",
        "STALE",
    }
)
_RUNNING_STATES = frozenset(
    {
        "IN_PROGRESS",
        "QUEUED",
        "PENDING",
        "WAITING",
        "REQUESTED",
        "EXPECTED",
    }
)
_COMPLETED_CONCLUSIONS = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})

GitHubUnavailableReason = Literal[
    "not_a_git_repo",
    "no_github_remote",
    "gh_not_installed",
    "gh_not_authenticated",
    "gh_error",
]
PullRequestState = Literal["open", "draft", "merged", "closed"]
PullRequestMergeable = Literal["MERGEABLE", "CONFLICTING", "UNKNOWN"]
ChecksSummaryState = Literal["passed", "pending", "failed", "none"]
CheckGroup = Literal["attention", "running", "completed"]
CheckBucket = Literal["pass", "fail", "pending", "skipping", "cancel"]
GitHubActionKind = Literal[
    "commit",
    "push",
    "create_pr",
    "merge_pr",
    "rerun_failed_checks",
]
MergeMethod = Literal["squash", "merge", "rebase"]
PullRequestWatchStatus = Literal["passed", "failed", "conflicting", "timeout"]


class PullRequestChecksSummary(StrictModel):
    """Aggregated CI checks counts for a pull request."""

    passed: int = Field(default=0, ge=0)
    pending: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)
    state: ChecksSummaryState = "none"


class PullRequestSummary(StrictModel):
    """Compact pull request summary shown in the topbar and PR switcher."""

    number: int = Field(ge=1)
    title: str
    url: str
    state: PullRequestState
    is_draft: bool = False
    base_ref: str = ""
    head_ref: str = ""
    head_sha: str | None = None
    mergeable: PullRequestMergeable = "UNKNOWN"
    updated_at: str | None = None
    checks_summary: PullRequestChecksSummary = Field(default_factory=PullRequestChecksSummary)


class GitHubRepoInfo(StrictModel):
    """Resolved GitHub repository coordinates from git remotes."""

    owner: str
    name: str
    full_name: str
    url: str
    remote_name: str = "origin"


class ProjectGitHubStatus(StrictModel):
    """Read-only Git & GitHub snapshot for a registered project."""

    project_slug: str
    is_git_repo: bool
    branch: str | None = None
    default_branch: str | None = None
    is_default_branch: bool = False
    dirty_files_count: int = Field(default=0, ge=0)
    ahead: int = Field(default=0, ge=0)
    behind: int = Field(default=0, ge=0)
    has_upstream: bool = False
    available: bool = False
    unavailable_reason: GitHubUnavailableReason | None = None
    unavailable_message: str | None = None
    repo: GitHubRepoInfo | None = None
    current_pr: PullRequestSummary | None = None
    recent_open_prs: list[PullRequestSummary] = Field(default_factory=list)
    fetched_at: float
    cached: bool = False


class PullRequestCheckItem(StrictModel):
    """Single normalized CI check row."""

    name: str
    workflow: str | None = None
    status: str
    conclusion: str | None = None
    group: CheckGroup
    bucket: CheckBucket
    url: str | None = None
    description: str | None = None
    started_at: str | None = None
    completed_at: str | None = None


class PullRequestChecksResponse(StrictModel):
    """Lazy-loaded detailed CI checks grouped like T3 Code's PullRequestChecksPopover."""

    project_slug: str
    pr_number: int = Field(ge=1)
    repo: GitHubRepoInfo | None = None
    available: bool = True
    unavailable_reason: GitHubUnavailableReason | None = None
    unavailable_message: str | None = None
    summary: PullRequestChecksSummary = Field(default_factory=PullRequestChecksSummary)
    attention: list[PullRequestCheckItem] = Field(default_factory=list)
    running: list[PullRequestCheckItem] = Field(default_factory=list)
    completed: list[PullRequestCheckItem] = Field(default_factory=list)
    fetched_at: float
    cached: bool = False


class GitHubActionRequest(StrictModel):
    """Validated payload for controlled Git/GitHub write operations."""

    action: GitHubActionKind
    commit_message: str | None = Field(default=None, max_length=2000)
    pr_title: str | None = Field(default=None, max_length=256)
    pr_body: str | None = Field(default=None, max_length=20000)
    pr_base: str | None = Field(default=None, max_length=128)
    draft: bool = False
    pr_number: int | None = Field(default=None, ge=1)
    merge_method: MergeMethod = "squash"
    confirm_default_branch: bool = False
    confirm_merge_override: bool = False


class GitHubActionResponse(StrictModel):
    """Structured outcome of a controlled Git/GitHub write action."""

    ok: bool
    action: GitHubActionKind
    message: str
    duration_ms: int = Field(ge=0)
    commit_sha: str | None = None
    branch: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    stdout: str = ""
    status: ProjectGitHubStatus | None = None


class PullRequestFailureLog(StrictModel):
    """Bounded failure log excerpt extracted from a failed GitHub Actions run or check."""

    run_id: str | None = None
    job_name: str | None = None
    workflow: str | None = None
    conclusion: str | None = None
    log_excerpt: str


class PullRequestConflictInfo(StrictModel):
    """Read-only merge conflict diagnostics computed via ``git merge-tree --write-tree``."""

    base_ref: str
    head_ref: str
    mergeable: str | None = None
    merge_state_status: str | None = None
    conflicting_files: list[str] = Field(default_factory=list)
    summary: str


class PullRequestWatchResult(StrictModel):
    """Deterministic terminal outcome of polling a pull request's mergeability and CI checks."""

    pr_number: int
    pr_url: str = ""
    head_ref: str = ""
    base_ref: str = ""
    head_sha: str = ""
    status: PullRequestWatchStatus
    mergeable: str | None = None
    merge_state_status: str | None = None
    checks_summary: PullRequestChecksSummary
    failed_checks: list[PullRequestCheckItem] = Field(default_factory=list)
    failure_logs: list[PullRequestFailureLog] = Field(default_factory=list)
    conflict_info: PullRequestConflictInfo | None = None
    polls: int = 1
    elapsed_seconds: float = 0.0
    timed_out: bool = False
    summary: str = ""


class GitHubActionGuardError(Exception):
    """Deterministic guardrail or validation rejection with HTTP-friendly metadata."""

    def __init__(self, *, status_code: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CliResult:
    """Outcome of one non-shell subprocess invocation."""

    ok: bool
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    missing_binary: bool = False


class CliRunner(Protocol):
    """Minimal injectable interface for executing ``git`` and ``gh`` commands."""

    def is_available(self, binary: str) -> bool: ...

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        timeout_seconds: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> CliResult: ...


def should_disable_dbus_session_bus(
    env: Mapping[str, str],
    *,
    platform: str | None = None,
    uid: int | None = None,
    runtime_dir_base: Path = Path("/run/user"),
) -> bool:
    """Mirror T3 Code's ``gitHubCliProcess.ts`` D-Bus detection for ``gh``.

    ``gh`` probes the system keyring through ``godbus``. When no D-Bus session bus is
    configured or discoverable on Linux/WSL, ``godbus`` autolaunches a ``dbus-launch``
    daemon that outlives ``gh`` and eventually exhausts inotify instances. Setting
    ``DBUS_SESSION_BUS_ADDRESS=disabled:`` prevents that leak without breaking hosts
    that actually have a working desktop bus.
    """
    address = env.get("DBUS_SESSION_BUS_ADDRESS")
    if address and address != "autolaunch:":
        return False

    resolved_platform = sys.platform if platform is None else platform
    if resolved_platform == "darwin":
        return False

    resolved_uid = uid
    if resolved_uid is None:
        getuid = getattr(os, "getuid", None)
        if callable(getuid):
            resolved_uid = int(getuid())
        else:
            return False

    runtime_dir = runtime_dir_base / str(resolved_uid)
    try:
        if (runtime_dir / "bus").exists():
            return False
    except OSError:
        return False

    try:
        session = (runtime_dir / "dbus-session").read_text(encoding="utf-8")
    except OSError:
        return True

    if not session.startswith(SESSION_ADDRESS_PREFIX):
        return True

    end = len(session)
    while end > len(SESSION_ADDRESS_PREFIX) and session[end - 1] in ("\n", "\r"):
        end -= 1
    return end == len(SESSION_ADDRESS_PREFIX)


def build_gh_env(
    base_env: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
    uid: int | None = None,
    runtime_dir_base: Path = Path("/run/user"),
) -> dict[str, str]:
    """Build non-interactive subprocess env with WSL D-Bus leak protection."""
    env = dict(os.environ if base_env is None else base_env)
    env.setdefault("GH_PROMPT_DISABLED", "1")
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    if should_disable_dbus_session_bus(
        env,
        platform=platform,
        uid=uid,
        runtime_dir_base=runtime_dir_base,
    ):
        env["DBUS_SESSION_BUS_ADDRESS"] = "disabled:"
    return env


class SubprocessCliRunner:
    """Default ``CliRunner`` using ``subprocess.run(..., shell=False)``."""

    def is_available(self, binary: str) -> bool:
        return shutil.which(binary) is not None

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        timeout_seconds: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> CliResult:
        cmd = [str(part) for part in argv]
        try:
            completed = subprocess.run(
                cmd,
                cwd=str(cwd),
                env=dict(env) if env is not None else None,
                shell=False,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            return CliResult(
                ok=completed.returncode == 0,
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
            )
        except FileNotFoundError:
            return CliResult(
                ok=False,
                returncode=127,
                stdout="",
                stderr=f"command not found: {cmd[0] if cmd else ''}",
                missing_binary=True,
            )
        except subprocess.TimeoutExpired as exc:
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
            return CliResult(
                ok=False,
                returncode=124,
                stdout=stdout,
                stderr=stderr or f"command timed out after {timeout_seconds:.1f}s",
                timed_out=True,
            )


def requires_default_branch_confirmation(
    action: GitHubActionKind,
    is_default_branch: bool,
) -> bool:
    """Port of T3 Code's ``requiresDefaultBranchConfirmation`` guard."""
    if not is_default_branch:
        return False
    return action in ("commit", "push", "create_pr")


def parse_github_remote_url(raw_url: str, *, remote_name: str = "origin") -> GitHubRepoInfo | None:
    """Extract ``owner/name`` if ``raw_url`` points to ``github.com``."""
    candidate = raw_url.strip()
    if not candidate:
        return None

    owner: str | None = None
    name: str | None = None

    ssh_match = _SSH_REMOTE_RE.match(candidate)
    if ssh_match is not None:
        owner = ssh_match.group("owner")
        name = ssh_match.group("name")
    else:
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").lower()
        if parsed.scheme in ("http", "https") and host == "github.com":
            segments = [seg for seg in parsed.path.split("/") if seg]
            if len(segments) >= 2:
                owner = segments[0]
                name = segments[1][:-4] if segments[1].endswith(".git") else segments[1]

    if not owner or not name:
        return None
    if not _SAFE_OWNER_OR_REPO_RE.match(owner) or not _SAFE_OWNER_OR_REPO_RE.match(name):
        return None

    full_name = f"{owner}/{name}"
    return GitHubRepoInfo(
        owner=owner,
        name=name,
        full_name=full_name,
        url=f"https://github.com/{full_name}",
        remote_name=remote_name,
    )


def _is_safe_git_ref(ref: str) -> bool:
    cleaned = ref.strip()
    return bool(
        cleaned
        and not cleaned.startswith("-")
        and ".." not in cleaned
        and not any(
            ch in cleaned
            for ch in ("\x00", "\n", "\r", "\t", " ", "~", "^", ":", "?", "*", "[", "\\")
        )
        and _SAFE_REF_RE.match(cleaned) is not None
    )


def _validate_safe_ref(ref: str, *, field_name: str) -> str:
    cleaned = ref.strip()
    if not _is_safe_git_ref(cleaned):
        raise GitHubActionGuardError(
            status_code=400,
            code="invalid_git_ref",
            detail=f"Invalid git ref for {field_name}: {ref!r}",
        )
    return cleaned


def _validate_text_input(
    value: str | None,
    *,
    field_name: str,
    required: bool,
    single_line: bool = False,
    max_len: int = 2000,
) -> str:
    if value is None:
        if required:
            raise GitHubActionGuardError(
                status_code=400,
                code=f"missing_{field_name}",
                detail=f"{field_name} is required",
            )
        return ""
    if "\x00" in value or "\x1b" in value:
        raise GitHubActionGuardError(
            status_code=400,
            code="invalid_control_character",
            detail=f"{field_name} must not contain control characters",
        )
    cleaned = value.strip()
    if single_line and ("\n" in cleaned or "\r" in cleaned):
        raise GitHubActionGuardError(
            status_code=400,
            code="invalid_multiline_value",
            detail=f"{field_name} must be a single line",
        )
    if required and not cleaned:
        raise GitHubActionGuardError(
            status_code=400,
            code=f"empty_{field_name}",
            detail=f"{field_name} cannot be empty",
        )
    if len(cleaned) > max_len:
        raise GitHubActionGuardError(
            status_code=400,
            code="input_too_long",
            detail=f"{field_name} exceeds maximum length ({max_len})",
        )
    return cleaned


def _is_auth_error(stderr: str) -> bool:
    lowered = stderr.lower()
    return any(marker in lowered for marker in _AUTH_ERROR_MARKERS)


def _normalize_check_item(raw: Mapping[str, Any]) -> PullRequestCheckItem:
    name = str(raw.get("name") or raw.get("context") or "unnamed check").strip() or "unnamed check"
    workflow_raw = raw.get("workflow") or raw.get("workflowName")
    workflow = (
        str(workflow_raw).strip()
        if isinstance(workflow_raw, str) and workflow_raw.strip()
        else None
    )

    url_raw = raw.get("link") or raw.get("detailsUrl") or raw.get("targetUrl")
    url = (
        str(url_raw).strip()
        if isinstance(url_raw, str) and url_raw.strip().startswith(("http://", "https://"))
        else None
    )

    desc_raw = raw.get("description")
    description = str(desc_raw).strip() if isinstance(desc_raw, str) and desc_raw.strip() else None

    started_raw = raw.get("startedAt")
    completed_raw = raw.get("completedAt")
    started_at = str(started_raw) if isinstance(started_raw, str) and started_raw else None
    completed_at = str(completed_raw) if isinstance(completed_raw, str) and completed_raw else None

    bucket_raw = str(raw.get("bucket") or "").strip().lower()
    state_raw = str(raw.get("state") or raw.get("status") or "").strip().upper()
    conclusion_raw = str(raw.get("conclusion") or "").strip().upper()

    group: CheckGroup
    bucket: CheckBucket
    status: str
    conclusion: str | None = conclusion_raw or None

    if bucket_raw in ("fail", "cancel"):
        group = "attention"
        bucket = "cancel" if bucket_raw == "cancel" else "fail"
        status = "completed"
        conclusion = conclusion or (state_raw or ("CANCELLED" if bucket == "cancel" else "FAILURE"))
    elif bucket_raw == "pending":
        group = "running"
        bucket = "pending"
        status = "in_progress" if state_raw == "IN_PROGRESS" else "pending"
        conclusion = None
    elif bucket_raw in ("pass", "skipping"):
        group = "completed"
        bucket = "skipping" if bucket_raw == "skipping" else "pass"
        status = "completed"
        conclusion = conclusion or ("SKIPPED" if bucket == "skipping" else "SUCCESS")
    elif conclusion_raw in _ATTENTION_CONCLUSIONS or state_raw in _ATTENTION_CONCLUSIONS:
        group = "attention"
        effective = conclusion_raw or state_raw
        bucket = "cancel" if effective == "CANCELLED" else "fail"
        status = "completed"
        conclusion = effective
    elif state_raw in _RUNNING_STATES or (
        state_raw and state_raw != "COMPLETED" and not conclusion_raw
    ):
        group = "running"
        bucket = "pending"
        status = state_raw.lower()
        conclusion = None
    elif conclusion_raw in _COMPLETED_CONCLUSIONS or state_raw in _COMPLETED_CONCLUSIONS:
        group = "completed"
        effective = conclusion_raw or state_raw
        bucket = "skipping" if effective == "SKIPPED" else "pass"
        status = "completed"
        conclusion = effective
    else:
        # Unknown status defaults to running/pending so we never falsely report green.
        group = "running"
        bucket = "pending"
        status = (state_raw or "pending").lower()

    return PullRequestCheckItem(
        name=name,
        workflow=workflow,
        status=status,
        conclusion=conclusion,
        group=group,
        bucket=bucket,
        url=url,
        description=description,
        started_at=started_at,
        completed_at=completed_at,
    )


def summarize_checks(items: Sequence[PullRequestCheckItem]) -> PullRequestChecksSummary:
    """Compute counts and overall state from normalized check items."""
    failed = sum(1 for item in items if item.group == "attention")
    pending = sum(1 for item in items if item.group == "running")
    passed = sum(1 for item in items if item.group == "completed")
    total = failed + pending + passed
    state: ChecksSummaryState
    if failed > 0:
        state = "failed"
    elif pending > 0:
        state = "pending"
    elif total > 0:
        state = "passed"
    else:
        state = "none"
    return PullRequestChecksSummary(
        passed=passed,
        pending=pending,
        failed=failed,
        total=total,
        state=state,
    )


def group_checks(
    raw_items: Sequence[Mapping[str, Any]],
) -> tuple[
    list[PullRequestCheckItem],
    list[PullRequestCheckItem],
    list[PullRequestCheckItem],
    PullRequestChecksSummary,
]:
    """Normalize and partition checks into ``attention``, ``running``, ``completed``."""
    attention: list[PullRequestCheckItem] = []
    running: list[PullRequestCheckItem] = []
    completed: list[PullRequestCheckItem] = []
    normalized: list[PullRequestCheckItem] = []
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        item = _normalize_check_item(raw)
        normalized.append(item)
        if item.group == "attention":
            attention.append(item)
        elif item.group == "running":
            running.append(item)
        else:
            completed.append(item)
    return attention, running, completed, summarize_checks(normalized)


def normalize_pull_request(raw: Mapping[str, Any]) -> PullRequestSummary:
    """Normalize ``gh pr list`` / ``gh pr view`` JSON into ``PullRequestSummary``."""
    raw_state = str(raw.get("state") or "OPEN").strip().upper()
    merged_at = raw.get("mergedAt")
    is_draft = bool(raw.get("isDraft") is True)

    state: PullRequestState
    if (isinstance(merged_at, str) and merged_at.strip()) or raw_state == "MERGED":
        state = "merged"
    elif raw_state == "CLOSED":
        state = "closed"
    elif is_draft:
        state = "draft"
    else:
        state = "open"

    raw_mergeable = str(raw.get("mergeable") or "UNKNOWN").strip().upper()
    mergeable: PullRequestMergeable
    if raw_mergeable == "MERGEABLE":
        mergeable = "MERGEABLE"
    elif raw_mergeable == "CONFLICTING":
        mergeable = "CONFLICTING"
    else:
        mergeable = "UNKNOWN"

    rollup = raw.get("statusCheckRollup")
    if isinstance(rollup, list):
        _, _, _, checks_summary = group_checks(rollup)
    else:
        checks_summary = PullRequestChecksSummary()

    head_oid = raw.get("headRefOid")
    updated_at = raw.get("updatedAt")

    return PullRequestSummary(
        number=int(raw["number"]),
        title=str(raw.get("title") or "").strip(),
        url=str(raw.get("url") or "").strip(),
        state=state,
        is_draft=is_draft,
        base_ref=str(raw.get("baseRefName") or "").strip(),
        head_ref=str(raw.get("headRefName") or "").strip(),
        head_sha=str(head_oid).strip() if isinstance(head_oid, str) and head_oid.strip() else None,
        mergeable=mergeable,
        updated_at=str(updated_at) if isinstance(updated_at, str) and updated_at else None,
        checks_summary=checks_summary,
    )


def _parse_merge_tree_conflicts(output: str) -> list[str]:
    """Extract unique conflicting file paths from ``git merge-tree --write-tree`` output."""
    paths: list[str] = []
    seen: set[str] = set()

    def _add(raw_path: str) -> None:
        cleaned = raw_path.strip().strip('"').strip("'")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            paths.append(cleaned)

    for line in output.splitlines():
        md_match = _MERGE_TREE_MODIFY_DELETE_RE.match(line)
        if md_match is not None:
            _add(md_match.group("path"))
            continue
        in_match = _MERGE_TREE_CONFLICT_IN_RE.match(line)
        if in_match is not None:
            _add(in_match.group("path"))
            continue
        stage_match = _MERGE_TREE_STAGE_LINE_RE.match(line)
        if stage_match is not None:
            _add(stage_match.group("path"))
    return paths


@dataclass
class _CacheEntry:
    expires_at: float
    value: Any


class GitHubProjectService:
    """Thread-safe, short-TTL cached Git + GitHub service for project repositories."""

    def __init__(
        self,
        *,
        runner: CliRunner | None = None,
        status_ttl_seconds: float = DEFAULT_STATUS_CACHE_TTL_SECONDS,
        checks_ttl_seconds: float = DEFAULT_CHECKS_CACHE_TTL_SECONDS,
        base_env: Mapping[str, str] | None = None,
    ) -> None:
        self._runner: CliRunner = runner or SubprocessCliRunner()
        self._status_ttl = max(0.0, float(status_ttl_seconds))
        self._checks_ttl = max(0.0, float(checks_ttl_seconds))
        self._base_env = base_env
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, ...], _CacheEntry] = {}

    def invalidate_project(self, project_slug: str) -> None:
        """Drop all cached status and checks entries for ``project_slug``."""
        with self._lock:
            keys = [key for key in self._cache if len(key) >= 2 and key[1] == project_slug]
            for key in keys:
                self._cache.pop(key, None)

    def _get_cached(self, key: tuple[str, ...]) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                self._cache.pop(key, None)
                return None
            return entry.value

    def _set_cached(self, key: tuple[str, ...], value: Any, ttl_seconds: float) -> None:
        if ttl_seconds <= 0:
            return
        with self._lock:
            self._cache[key] = _CacheEntry(
                expires_at=time.monotonic() + ttl_seconds,
                value=value,
            )

    def _gh_env(self) -> dict[str, str]:
        return build_gh_env(self._base_env)

    def _git_env(self) -> dict[str, str]:
        env = dict(os.environ if self._base_env is None else self._base_env)
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        return env

    def _inspect_local_git(
        self,
        repo_root: Path,
    ) -> tuple[bool, str | None, str | None, int, int, int, bool, GitHubRepoInfo | None]:
        """Inspect local git branch, dirty state, ahead/behind, and GitHub remote."""
        if not repo_root.is_dir() or not self._runner.is_available("git"):
            return False, None, None, 0, 0, 0, False, None

        git_env = self._git_env()
        inside = self._runner.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=repo_root,
            env=git_env,
        )
        if not inside.ok or inside.stdout.strip().lower() != "true":
            return False, None, None, 0, 0, 0, False, None

        branch: str | None = None
        has_upstream = False
        ahead = 0
        behind = 0
        dirty_files_count = 0

        status_res = self._runner.run(
            ["git", "status", "--porcelain=v2", "--branch"],
            cwd=repo_root,
            env=git_env,
        )
        if status_res.ok:
            for line in status_res.stdout.splitlines():
                if line.startswith("# branch.head "):
                    raw_head = line[len("# branch.head ") :].strip()
                    branch = None if raw_head in ("", "(detached)") else raw_head
                elif line.startswith("# branch.upstream "):
                    has_upstream = bool(line[len("# branch.upstream ") :].strip())
                elif line.startswith("# branch.ab "):
                    parts = line[len("# branch.ab ") :].strip().split()
                    for part in parts:
                        if part.startswith("+") and part[1:].isdigit():
                            ahead = int(part[1:])
                        elif part.startswith("-") and part[1:].isdigit():
                            behind = int(part[1:])
                elif line and not line.startswith("#"):
                    dirty_files_count += 1

        default_branch: str | None = None
        sym = self._runner.run(
            ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
            cwd=repo_root,
            env=git_env,
        )
        if sym.ok and sym.stdout.strip():
            raw_default = sym.stdout.strip()
            default_branch = raw_default.split("/", 1)[1] if "/" in raw_default else raw_default
        else:
            for candidate in ("main", "master"):
                verify = self._runner.run(
                    ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{candidate}"],
                    cwd=repo_root,
                    env=git_env,
                )
                if verify.ok:
                    default_branch = candidate
                    break

        if not has_upstream and branch and default_branch:
            remote_default_ref = f"refs/remotes/origin/{default_branch}"
            verify_remote = self._runner.run(
                ["git", "rev-parse", "--verify", "--quiet", remote_default_ref],
                cwd=repo_root,
                env=git_env,
            )
            if verify_remote.ok:
                counts = self._runner.run(
                    [
                        "git",
                        "rev-list",
                        "--left-right",
                        "--count",
                        f"HEAD...origin/{default_branch}",
                    ],
                    cwd=repo_root,
                    env=git_env,
                )
                if counts.ok:
                    parts = counts.stdout.strip().split()
                    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                        ahead = int(parts[0])
                        behind = int(parts[1])

        repo_info: GitHubRepoInfo | None = None
        origin_url = self._runner.run(
            ["git", "remote", "get-url", "origin"],
            cwd=repo_root,
            env=git_env,
        )
        if origin_url.ok and origin_url.stdout.strip():
            repo_info = parse_github_remote_url(origin_url.stdout.strip(), remote_name="origin")
        if repo_info is None:
            remotes = self._runner.run(
                ["git", "remote", "-v"],
                cwd=repo_root,
                env=git_env,
            )
            if remotes.ok:
                for line in remotes.stdout.splitlines():
                    tokens = line.split()
                    if len(tokens) >= 2:
                        parsed = parse_github_remote_url(tokens[1], remote_name=tokens[0])
                        if parsed is not None:
                            repo_info = parsed
                            break

        return (
            True,
            branch,
            default_branch,
            dirty_files_count,
            ahead,
            behind,
            has_upstream,
            repo_info,
        )

    def get_status(
        self,
        *,
        project_slug: str,
        repo_root: Path,
        refresh: bool = False,
    ) -> ProjectGitHubStatus:
        """Return cached or fresh Git & GitHub status with graceful degradation."""
        cache_key = ("status", project_slug, str(repo_root))
        if not refresh:
            cached = self._get_cached(cache_key)
            if isinstance(cached, ProjectGitHubStatus):
                return cached.model_copy(update={"cached": True})

        now = time.time()
        (
            is_git_repo,
            branch,
            default_branch,
            dirty_files_count,
            ahead,
            behind,
            has_upstream,
            repo_info,
        ) = self._inspect_local_git(repo_root)

        is_default_branch = bool(branch and default_branch and branch == default_branch)

        if not is_git_repo:
            result = ProjectGitHubStatus(
                project_slug=project_slug,
                is_git_repo=False,
                available=False,
                unavailable_reason="not_a_git_repo",
                unavailable_message="当前项目目录不是 Git 仓库",
                fetched_at=now,
                cached=False,
            )
            self._set_cached(cache_key, result, self._status_ttl)
            return result

        if repo_info is None:
            result = ProjectGitHubStatus(
                project_slug=project_slug,
                is_git_repo=True,
                branch=branch,
                default_branch=default_branch,
                is_default_branch=is_default_branch,
                dirty_files_count=dirty_files_count,
                ahead=ahead,
                behind=behind,
                has_upstream=has_upstream,
                available=False,
                unavailable_reason="no_github_remote",
                unavailable_message="未检测到 GitHub 远程仓库（仅展示本地分支状态）",
                repo=None,
                fetched_at=now,
                cached=False,
            )
            self._set_cached(cache_key, result, self._status_ttl)
            return result

        if not self._runner.is_available("gh"):
            result = ProjectGitHubStatus(
                project_slug=project_slug,
                is_git_repo=True,
                branch=branch,
                default_branch=default_branch,
                is_default_branch=is_default_branch,
                dirty_files_count=dirty_files_count,
                ahead=ahead,
                behind=behind,
                has_upstream=has_upstream,
                available=False,
                unavailable_reason="gh_not_installed",
                unavailable_message="未安装 GitHub CLI (gh)，已降级为本地 Git 状态",
                repo=repo_info,
                fetched_at=now,
                cached=False,
            )
            self._set_cached(cache_key, result, self._status_ttl)
            return result

        gh_env = self._gh_env()
        pr_list_res = self._runner.run(
            [
                "gh",
                "pr",
                "list",
                "--repo",
                repo_info.full_name,
                "--state",
                "open",
                "--limit",
                "10",
                "--json",
                "number,title,url,state,isDraft,baseRefName,headRefName,headRefOid,mergeable,updatedAt,statusCheckRollup",
            ],
            cwd=repo_root,
            env=gh_env,
        )

        if not pr_list_res.ok:
            if pr_list_res.missing_binary:
                reason: GitHubUnavailableReason = "gh_not_installed"
                msg = "未安装 GitHub CLI (gh)，已降级为本地 Git 状态"
            elif _is_auth_error(pr_list_res.stderr):
                reason = "gh_not_authenticated"
                msg = "GitHub CLI 尚未登录（请运行 gh auth login）"
            else:
                reason = "gh_error"
                msg = (pr_list_res.stderr.strip() or "GitHub CLI 查询失败")[:240]
            result = ProjectGitHubStatus(
                project_slug=project_slug,
                is_git_repo=True,
                branch=branch,
                default_branch=default_branch,
                is_default_branch=is_default_branch,
                dirty_files_count=dirty_files_count,
                ahead=ahead,
                behind=behind,
                has_upstream=has_upstream,
                available=False,
                unavailable_reason=reason,
                unavailable_message=msg,
                repo=repo_info,
                fetched_at=now,
                cached=False,
            )
            self._set_cached(cache_key, result, self._status_ttl)
            return result

        recent_open_prs: list[PullRequestSummary] = []
        try:
            parsed_prs = json.loads(pr_list_res.stdout or "[]")
            if isinstance(parsed_prs, list):
                for item in parsed_prs:
                    if isinstance(item, Mapping) and "number" in item:
                        recent_open_prs.append(normalize_pull_request(item))
        except json.JSONDecodeError:
            recent_open_prs = []

        current_pr: PullRequestSummary | None = None
        if branch:
            for pr in recent_open_prs:
                if pr.head_ref == branch:
                    current_pr = pr
                    break
            if current_pr is None and not is_default_branch and _is_safe_git_ref(branch):
                view_res = self._runner.run(
                    [
                        "gh",
                        "pr",
                        "view",
                        branch,
                        "--repo",
                        repo_info.full_name,
                        "--json",
                        "number,title,url,state,isDraft,baseRefName,headRefName,headRefOid,mergeable,updatedAt,mergedAt,closedAt,statusCheckRollup",
                    ],
                    cwd=repo_root,
                    env=gh_env,
                )
                if view_res.ok and view_res.stdout.strip():
                    try:
                        parsed_current = json.loads(view_res.stdout)
                        if isinstance(parsed_current, Mapping) and "number" in parsed_current:
                            current_pr = normalize_pull_request(parsed_current)
                    except json.JSONDecodeError:
                        current_pr = None

        result = ProjectGitHubStatus(
            project_slug=project_slug,
            is_git_repo=True,
            branch=branch,
            default_branch=default_branch,
            is_default_branch=is_default_branch,
            dirty_files_count=dirty_files_count,
            ahead=ahead,
            behind=behind,
            has_upstream=has_upstream,
            available=True,
            unavailable_reason=None,
            unavailable_message=None,
            repo=repo_info,
            current_pr=current_pr,
            recent_open_prs=recent_open_prs,
            fetched_at=now,
            cached=False,
        )
        self._set_cached(cache_key, result, self._status_ttl)
        return result

    def get_pr_checks(
        self,
        *,
        project_slug: str,
        repo_root: Path,
        pr_number: int,
        refresh: bool = False,
    ) -> PullRequestChecksResponse:
        """Lazy-load detailed CI checks for one PR and group them into 3 buckets."""
        if pr_number < 1:
            raise GitHubActionGuardError(
                status_code=400,
                code="invalid_pr_number",
                detail="PR number must be a positive integer",
            )

        cache_key = ("checks", project_slug, str(repo_root), str(pr_number))
        if not refresh:
            cached = self._get_cached(cache_key)
            if isinstance(cached, PullRequestChecksResponse):
                return cached.model_copy(update={"cached": True})

        now = time.time()
        is_git_repo, _, _, _, _, _, _, repo_info = self._inspect_local_git(repo_root)
        if not is_git_repo:
            return PullRequestChecksResponse(
                project_slug=project_slug,
                pr_number=pr_number,
                available=False,
                unavailable_reason="not_a_git_repo",
                unavailable_message="当前项目目录不是 Git 仓库",
                fetched_at=now,
            )
        if repo_info is None:
            return PullRequestChecksResponse(
                project_slug=project_slug,
                pr_number=pr_number,
                available=False,
                unavailable_reason="no_github_remote",
                unavailable_message="未检测到 GitHub 远程仓库",
                fetched_at=now,
            )
        if not self._runner.is_available("gh"):
            return PullRequestChecksResponse(
                project_slug=project_slug,
                pr_number=pr_number,
                repo=repo_info,
                available=False,
                unavailable_reason="gh_not_installed",
                unavailable_message="未安装 GitHub CLI (gh)",
                fetched_at=now,
            )

        gh_env = self._gh_env()
        checks_res = self._runner.run(
            [
                "gh",
                "pr",
                "checks",
                str(pr_number),
                "--repo",
                repo_info.full_name,
                "--json",
                "name,state,bucket,workflow,link,description,startedAt,completedAt",
            ],
            cwd=repo_root,
            env=gh_env,
        )

        raw_checks: list[Mapping[str, Any]] = []
        # Note: `gh pr checks` returns exit code 8 when checks are pending and 1 when failed
        # on some versions even with `--json`; inspect stdout JSON first before treating as error.
        parsed_ok = False
        if checks_res.stdout.strip().startswith("["):
            try:
                loaded = json.loads(checks_res.stdout)
                if isinstance(loaded, list):
                    raw_checks = [item for item in loaded if isinstance(item, Mapping)]
                    parsed_ok = True
            except json.JSONDecodeError:
                parsed_ok = False

        if not parsed_ok:
            if checks_res.missing_binary:
                return PullRequestChecksResponse(
                    project_slug=project_slug,
                    pr_number=pr_number,
                    repo=repo_info,
                    available=False,
                    unavailable_reason="gh_not_installed",
                    unavailable_message="未安装 GitHub CLI (gh)",
                    fetched_at=now,
                )
            if _is_auth_error(checks_res.stderr):
                return PullRequestChecksResponse(
                    project_slug=project_slug,
                    pr_number=pr_number,
                    repo=repo_info,
                    available=False,
                    unavailable_reason="gh_not_authenticated",
                    unavailable_message="GitHub CLI 尚未登录",
                    fetched_at=now,
                )
            # Fallback to `gh pr view --json statusCheckRollup` for older gh versions.
            fallback_res = self._runner.run(
                [
                    "gh",
                    "pr",
                    "view",
                    str(pr_number),
                    "--repo",
                    repo_info.full_name,
                    "--json",
                    "statusCheckRollup",
                ],
                cwd=repo_root,
                env=gh_env,
            )
            if fallback_res.ok and fallback_res.stdout.strip():
                try:
                    loaded_view = json.loads(fallback_res.stdout)
                    rollup = (
                        loaded_view.get("statusCheckRollup")
                        if isinstance(loaded_view, Mapping)
                        else None
                    )
                    if isinstance(rollup, list):
                        raw_checks = [item for item in rollup if isinstance(item, Mapping)]
                        parsed_ok = True
                except json.JSONDecodeError:
                    parsed_ok = False
            elif not checks_res.ok and "no checks reported" in checks_res.stderr.lower():
                parsed_ok = True

        if not parsed_ok:
            return PullRequestChecksResponse(
                project_slug=project_slug,
                pr_number=pr_number,
                repo=repo_info,
                available=False,
                unavailable_reason="gh_error",
                unavailable_message=(checks_res.stderr.strip() or "获取 PR Checks 失败")[:240],
                fetched_at=now,
            )

        attention, running, completed, summary = group_checks(raw_checks)
        response = PullRequestChecksResponse(
            project_slug=project_slug,
            pr_number=pr_number,
            repo=repo_info,
            available=True,
            summary=summary,
            attention=attention,
            running=running,
            completed=completed,
            fetched_at=now,
            cached=False,
        )
        self._set_cached(cache_key, response, self._checks_ttl)
        return response

    def run_action(
        self,
        *,
        project_slug: str,
        repo_root: Path,
        payload: GitHubActionRequest,
    ) -> GitHubActionResponse:
        """Execute one controlled, validated Git/GitHub write action."""
        started = time.monotonic()
        status = self.get_status(project_slug=project_slug, repo_root=repo_root, refresh=True)
        if not status.is_git_repo:
            raise GitHubActionGuardError(
                status_code=400,
                code="not_a_git_repo",
                detail="当前项目目录不是 Git 仓库，无法执行 Git 操作",
            )

        if (
            requires_default_branch_confirmation(payload.action, status.is_default_branch)
            and not payload.confirm_default_branch
        ):
            raise GitHubActionGuardError(
                status_code=409,
                code="default_branch_confirmation_required",
                detail=(
                    f"当前处于默认分支 ({status.branch})，执行 {payload.action} "
                    "需要显式二次确认 (confirm_default_branch=true)"
                ),
            )

        git_env = self._git_env()
        gh_env = self._gh_env()

        try:
            if payload.action == "commit":
                response = self._action_commit(
                    project_slug=project_slug,
                    repo_root=repo_root,
                    status=status,
                    payload=payload,
                    git_env=git_env,
                    started=started,
                )
            elif payload.action == "push":
                response = self._action_push(
                    project_slug=project_slug,
                    repo_root=repo_root,
                    status=status,
                    git_env=git_env,
                    started=started,
                )
            elif payload.action == "create_pr":
                response = self._action_create_pr(
                    project_slug=project_slug,
                    repo_root=repo_root,
                    status=status,
                    payload=payload,
                    git_env=git_env,
                    gh_env=gh_env,
                    started=started,
                )
            elif payload.action == "merge_pr":
                response = self._action_merge_pr(
                    project_slug=project_slug,
                    repo_root=repo_root,
                    status=status,
                    payload=payload,
                    gh_env=gh_env,
                    started=started,
                )
            elif payload.action == "rerun_failed_checks":
                response = self._action_rerun_failed_checks(
                    project_slug=project_slug,
                    repo_root=repo_root,
                    status=status,
                    payload=payload,
                    gh_env=gh_env,
                    started=started,
                )
            else:
                raise GitHubActionGuardError(
                    status_code=400,
                    code="unsupported_action",
                    detail=f"Unsupported action: {payload.action}",
                )
        finally:
            self.invalidate_project(project_slug)

        fresh_status = self.get_status(project_slug=project_slug, repo_root=repo_root, refresh=True)
        return response.model_copy(
            update={
                "duration_ms": int((time.monotonic() - started) * 1000),
                "status": fresh_status,
            }
        )

    def _action_commit(
        self,
        *,
        project_slug: str,
        repo_root: Path,
        status: ProjectGitHubStatus,
        payload: GitHubActionRequest,
        git_env: Mapping[str, str],
        started: float,
    ) -> GitHubActionResponse:
        del project_slug
        message = _validate_text_input(
            payload.commit_message,
            field_name="commit_message",
            required=True,
            single_line=False,
            max_len=2000,
        )
        if status.dirty_files_count <= 0:
            raise GitHubActionGuardError(
                status_code=400,
                code="nothing_to_commit",
                detail="工作区没有可提交的改动",
            )

        add_res = self._runner.run(
            ["git", "add", "-A"],
            cwd=repo_root,
            env=git_env,
            timeout_seconds=DEFAULT_WRITE_TIMEOUT_SECONDS,
        )
        if not add_res.ok:
            raise GitHubActionGuardError(
                status_code=500,
                code="git_add_failed",
                detail=(add_res.stderr.strip() or "git add 失败")[:300],
            )

        commit_res = self._runner.run(
            ["git", "commit", "-m", message],
            cwd=repo_root,
            env=git_env,
            timeout_seconds=DEFAULT_WRITE_TIMEOUT_SECONDS,
        )
        if not commit_res.ok:
            raise GitHubActionGuardError(
                status_code=400,
                code="git_commit_failed",
                detail=(
                    commit_res.stderr.strip() or commit_res.stdout.strip() or "git commit 失败"
                )[:300],
            )

        sha_res = self._runner.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=repo_root, env=git_env
        )
        commit_sha = sha_res.stdout.strip() if sha_res.ok and sha_res.stdout.strip() else None
        return GitHubActionResponse(
            ok=True,
            action="commit",
            message=f"已提交改动{f' ({commit_sha})' if commit_sha else ''}",
            duration_ms=int((time.monotonic() - started) * 1000),
            commit_sha=commit_sha,
            branch=status.branch,
            stdout=commit_res.stdout.strip()[:500],
        )

    def _action_push(
        self,
        *,
        project_slug: str,
        repo_root: Path,
        status: ProjectGitHubStatus,
        git_env: Mapping[str, str],
        started: float,
    ) -> GitHubActionResponse:
        del project_slug
        if not status.branch:
            raise GitHubActionGuardError(
                status_code=400,
                code="detached_head",
                detail="当前处于游离 HEAD 状态，无法推送分支",
            )
        safe_branch = _validate_safe_ref(status.branch, field_name="branch")
        remote_name = _validate_safe_ref(
            status.repo.remote_name if status.repo else "origin",
            field_name="remote",
        )
        argv = (
            ["git", "push", remote_name, "--", safe_branch]
            if status.has_upstream
            else ["git", "push", "-u", remote_name, "--", safe_branch]
        )
        push_res = self._runner.run(
            argv,
            cwd=repo_root,
            env=git_env,
            timeout_seconds=DEFAULT_WRITE_TIMEOUT_SECONDS,
        )
        if not push_res.ok:
            raise GitHubActionGuardError(
                status_code=400,
                code="git_push_failed",
                detail=(push_res.stderr.strip() or push_res.stdout.strip() or "git push 失败")[
                    :300
                ],
            )
        return GitHubActionResponse(
            ok=True,
            action="push",
            message=f"已推送分支 {safe_branch} 到 {remote_name}",
            duration_ms=int((time.monotonic() - started) * 1000),
            branch=safe_branch,
            stdout=(push_res.stdout.strip() or push_res.stderr.strip())[:500],
        )

    def _action_create_pr(
        self,
        *,
        project_slug: str,
        repo_root: Path,
        status: ProjectGitHubStatus,
        payload: GitHubActionRequest,
        git_env: Mapping[str, str],
        gh_env: Mapping[str, str],
        started: float,
    ) -> GitHubActionResponse:
        del project_slug
        if not status.available or status.repo is None:
            raise GitHubActionGuardError(
                status_code=400,
                code=status.unavailable_reason or "github_unavailable",
                detail=status.unavailable_message or "当前项目未启用 GitHub CLI 集成",
            )
        if not status.branch:
            raise GitHubActionGuardError(
                status_code=400,
                code="detached_head",
                detail="游离 HEAD 状态无法创建 PR",
            )
        if status.is_default_branch:
            raise GitHubActionGuardError(
                status_code=400,
                code="cannot_create_pr_from_default_branch",
                detail=f"不能从默认分支 ({status.branch}) 直接向自身创建 PR，请先切换功能分支",
            )

        safe_head = _validate_safe_ref(status.branch, field_name="branch")
        safe_base = _validate_safe_ref(
            payload.pr_base or status.default_branch or "main",
            field_name="pr_base",
        )
        if safe_head == safe_base:
            raise GitHubActionGuardError(
                status_code=400,
                code="same_base_and_head_branch",
                detail="PR 的源分支与目标分支相同",
            )

        title = _validate_text_input(
            payload.pr_title,
            field_name="pr_title",
            required=True,
            single_line=True,
            max_len=256,
        )
        body = _validate_text_input(
            payload.pr_body,
            field_name="pr_body",
            required=False,
            single_line=False,
            max_len=20000,
        )

        # Ensure the feature branch is published to the remote before creating the PR.
        if not status.has_upstream or status.ahead > 0:
            remote_name = _validate_safe_ref(status.repo.remote_name, field_name="remote")
            push_res = self._runner.run(
                ["git", "push", "-u", remote_name, "--", safe_head],
                cwd=repo_root,
                env=git_env,
                timeout_seconds=DEFAULT_WRITE_TIMEOUT_SECONDS,
            )
            if not push_res.ok:
                raise GitHubActionGuardError(
                    status_code=400,
                    code="git_push_failed",
                    detail=(push_res.stderr.strip() or "推送分支失败，无法创建 PR")[:300],
                )

        argv = [
            "gh",
            "pr",
            "create",
            "--repo",
            status.repo.full_name,
            "--head",
            safe_head,
            "--base",
            safe_base,
            "--title",
            title,
            "--body",
            body,
        ]
        if payload.draft:
            argv.append("--draft")

        create_res = self._runner.run(
            argv,
            cwd=repo_root,
            env=gh_env,
            timeout_seconds=DEFAULT_WRITE_TIMEOUT_SECONDS,
        )
        if not create_res.ok:
            raise GitHubActionGuardError(
                status_code=400,
                code="gh_pr_create_failed",
                detail=(create_res.stderr.strip() or create_res.stdout.strip() or "创建 PR 失败")[
                    :300
                ],
            )

        pr_url: str | None = None
        pr_number: int | None = None
        for line in reversed(create_res.stdout.splitlines()):
            candidate = line.strip()
            if candidate.startswith(("https://", "http://")):
                pr_url = candidate
                match = _PR_URL_NUMBER_RE.search(candidate)
                if match is not None:
                    pr_number = int(match.group("number"))
                break

        return GitHubActionResponse(
            ok=True,
            action="create_pr",
            message=f"已创建 PR{f' #{pr_number}' if pr_number else ''}",
            duration_ms=int((time.monotonic() - started) * 1000),
            branch=safe_head,
            pr_number=pr_number,
            pr_url=pr_url,
            stdout=create_res.stdout.strip()[:500],
        )

    def _action_merge_pr(
        self,
        *,
        project_slug: str,
        repo_root: Path,
        status: ProjectGitHubStatus,
        payload: GitHubActionRequest,
        gh_env: Mapping[str, str],
        started: float,
    ) -> GitHubActionResponse:
        del project_slug
        if not status.available or status.repo is None:
            raise GitHubActionGuardError(
                status_code=400,
                code=status.unavailable_reason or "github_unavailable",
                detail=status.unavailable_message or "当前项目未启用 GitHub CLI 集成",
            )

        target_number = payload.pr_number or (
            status.current_pr.number if status.current_pr else None
        )
        if target_number is None:
            raise GitHubActionGuardError(
                status_code=400,
                code="missing_pr_number",
                detail="未指定要合并的 PR 编号，且当前分支无关联 PR",
            )

        view_res = self._runner.run(
            [
                "gh",
                "pr",
                "view",
                str(target_number),
                "--repo",
                status.repo.full_name,
                "--json",
                "number,title,url,state,isDraft,baseRefName,headRefName,headRefOid,mergeable,updatedAt,mergedAt,closedAt,statusCheckRollup",
            ],
            cwd=repo_root,
            env=gh_env,
        )
        if not view_res.ok or not view_res.stdout.strip():
            raise GitHubActionGuardError(
                status_code=400,
                code="gh_pr_view_failed",
                detail=(view_res.stderr.strip() or f"无法读取 PR #{target_number} 状态")[:300],
            )

        try:
            pr = normalize_pull_request(json.loads(view_res.stdout))
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise GitHubActionGuardError(
                status_code=500,
                code="gh_pr_parse_failed",
                detail=f"解析 PR #{target_number} 状态失败: {exc}",
            ) from exc

        if pr.state == "draft" or pr.is_draft:
            raise GitHubActionGuardError(
                status_code=409,
                code="pr_is_draft",
                detail=f"PR #{pr.number} 仍为 Draft 状态，不允许合并",
            )
        if pr.state != "open":
            raise GitHubActionGuardError(
                status_code=409,
                code="pr_not_open",
                detail=f"PR #{pr.number} 当前状态为 {pr.state}，无法合并",
            )
        if pr.mergeable == "CONFLICTING":
            raise GitHubActionGuardError(
                status_code=409,
                code="pr_has_conflicts",
                detail=f"PR #{pr.number} 存在合并冲突，请先解决冲突后再合并",
            )

        blockers: list[str] = []
        if pr.mergeable != "MERGEABLE":
            blockers.append(f"可合并状态尚未就绪 ({pr.mergeable})")
        if pr.checks_summary.failed > 0:
            blockers.append(f"{pr.checks_summary.failed} 项 CI 检查失败")
        if pr.checks_summary.pending > 0:
            blockers.append(f"{pr.checks_summary.pending} 项 CI 检查仍在运行")

        if blockers and not payload.confirm_merge_override:
            raise GitHubActionGuardError(
                status_code=409,
                code="pr_merge_guard_blocked",
                detail=f"PR #{pr.number} 尚未满足自动合并护栏：{'；'.join(blockers)}",
            )

        method_flag = {
            "squash": "--squash",
            "merge": "--merge",
            "rebase": "--rebase",
        }[payload.merge_method]

        merge_res = self._runner.run(
            [
                "gh",
                "pr",
                "merge",
                str(pr.number),
                "--repo",
                status.repo.full_name,
                method_flag,
            ],
            cwd=repo_root,
            env=gh_env,
            timeout_seconds=DEFAULT_WRITE_TIMEOUT_SECONDS,
        )
        if not merge_res.ok:
            raise GitHubActionGuardError(
                status_code=400,
                code="gh_pr_merge_failed",
                detail=(merge_res.stderr.strip() or merge_res.stdout.strip() or "合并 PR 失败")[
                    :300
                ],
            )

        method_label = {"squash": "Squash", "merge": "Merge", "rebase": "Rebase"}[
            payload.merge_method
        ]
        return GitHubActionResponse(
            ok=True,
            action="merge_pr",
            message=f"已完成 PR #{pr.number} {method_label} 合并",
            duration_ms=int((time.monotonic() - started) * 1000),
            branch=status.branch,
            pr_number=pr.number,
            pr_url=pr.url,
            stdout=merge_res.stdout.strip()[:500],
        )

    def _action_rerun_failed_checks(
        self,
        *,
        project_slug: str,
        repo_root: Path,
        status: ProjectGitHubStatus,
        payload: GitHubActionRequest,
        gh_env: Mapping[str, str],
        started: float,
    ) -> GitHubActionResponse:
        if not status.available or status.repo is None:
            raise GitHubActionGuardError(
                status_code=400,
                code=status.unavailable_reason or "github_unavailable",
                detail=status.unavailable_message or "当前项目未启用 GitHub CLI 集成",
            )
        target_number = payload.pr_number or (
            status.current_pr.number if status.current_pr else None
        )
        if target_number is None:
            raise GitHubActionGuardError(
                status_code=400,
                code="missing_pr_number",
                detail="未指定要重跑检查的 PR 编号",
            )

        checks = self.get_pr_checks(
            project_slug=project_slug,
            repo_root=repo_root,
            pr_number=target_number,
            refresh=True,
        )
        run_ids: list[str] = []
        seen: set[str] = set()
        for item in checks.attention:
            if not item.url:
                continue
            match = _ACTIONS_RUN_ID_RE.search(item.url)
            if match is not None:
                run_id = match.group("run_id")
                if run_id not in seen:
                    seen.add(run_id)
                    run_ids.append(run_id)

        if not run_ids:
            raise GitHubActionGuardError(
                status_code=400,
                code="no_rerunnable_failed_runs",
                detail=f"PR #{target_number} 没有可重跑的失败 GitHub Actions 运行记录",
            )

        outputs: list[str] = []
        for run_id in run_ids:
            rerun_res = self._runner.run(
                [
                    "gh",
                    "run",
                    "rerun",
                    run_id,
                    "--failed",
                    "--repo",
                    status.repo.full_name,
                ],
                cwd=repo_root,
                env=gh_env,
                timeout_seconds=DEFAULT_WRITE_TIMEOUT_SECONDS,
            )
            if not rerun_res.ok:
                raise GitHubActionGuardError(
                    status_code=400,
                    code="gh_run_rerun_failed",
                    detail=(rerun_res.stderr.strip() or f"重跑 workflow run {run_id} 失败")[:300],
                )
            if rerun_res.stdout.strip():
                outputs.append(rerun_res.stdout.strip())

        return GitHubActionResponse(
            ok=True,
            action="rerun_failed_checks",
            message=f"已触发重跑 {len(run_ids)} 个失败的 CI 工作流",
            duration_ms=int((time.monotonic() - started) * 1000),
            branch=status.branch,
            pr_number=target_number,
            stdout="\n".join(outputs)[:500],
        )

    def find_open_pr_for_branch(
        self,
        repo_root: Path,
        branch_name: str,
    ) -> PullRequestSummary | None:
        """Return the open PR targeting ``branch_name`` as head branch, if any."""
        safe_branch = _validate_safe_ref(branch_name, field_name="branch_name")
        is_git_repo, _, _, _, _, _, _, repo_info = self._inspect_local_git(repo_root)
        if not is_git_repo or repo_info is None or not self._runner.is_available("gh"):
            return None

        argv = [
            "gh",
            "pr",
            "list",
            "--repo",
            repo_info.full_name,
            "--head",
            safe_branch,
            "--state",
            "open",
            "--limit",
            "5",
            "--json",
            (
                "number,title,url,state,isDraft,baseRefName,headRefName,"
                "headRefOid,mergeable,updatedAt,statusCheckRollup"
            ),
        ]
        res = self._runner.run(argv, cwd=repo_root, env=self._gh_env())
        if not res.ok or not res.stdout.strip():
            return None
        try:
            loaded = json.loads(res.stdout)
        except json.JSONDecodeError:
            return None
        if not isinstance(loaded, list):
            return None

        fallback: PullRequestSummary | None = None
        for entry in loaded:
            if not isinstance(entry, Mapping) or "number" not in entry:
                continue
            pr = normalize_pull_request(entry)
            if pr.head_ref == safe_branch:
                return pr
            if fallback is None:
                fallback = pr
        return fallback

    def _inspect_pr_conflicts(
        self,
        repo_root: Path,
        *,
        base_ref: str,
        head_ref: str,
        mergeable: str | None,
        merge_state_status: str | None,
    ) -> PullRequestConflictInfo:
        """Compute conflicting files via read-only ``git merge-tree --write-tree``."""
        git_env = self._git_env()
        conflicting_files: list[str] = []
        if base_ref and head_ref and _is_safe_git_ref(base_ref) and _is_safe_git_ref(head_ref):
            # Best-effort fetch to refresh origin/<base> and origin/<head> without mutating WT.
            self._runner.run(
                ["git", "fetch", "origin"],
                cwd=repo_root,
                env=git_env,
                timeout_seconds=DEFAULT_WRITE_TIMEOUT_SECONDS,
            )
            merge_tree = self._runner.run(
                [
                    "git",
                    "merge-tree",
                    "--write-tree",
                    f"origin/{base_ref}",
                    f"origin/{head_ref}",
                ],
                cwd=repo_root,
                env=git_env,
                timeout_seconds=DEFAULT_READ_TIMEOUT_SECONDS,
            )
            combined_output = "\n".join(
                part for part in (merge_tree.stdout, merge_tree.stderr) if part
            )
            conflicting_files = _parse_merge_tree_conflicts(combined_output)

        if conflicting_files:
            files_preview = ", ".join(conflicting_files[:10])
            extra = (
                f" (+{len(conflicting_files) - 10} more)"
                if len(conflicting_files) > 10
                else ""
            )
            summary = (
                f"PR branch '{head_ref}' conflicts with '{base_ref}' on "
                f"{len(conflicting_files)} file(s): {files_preview}{extra}."
            )
        else:
            summary = (
                f"PR branch '{head_ref}' is not cleanly mergeable into '{base_ref}' "
                f"(mergeable={mergeable or 'UNKNOWN'}, "
                f"mergeStateStatus={merge_state_status or 'UNKNOWN'})."
            )
        return PullRequestConflictInfo(
            base_ref=base_ref,
            head_ref=head_ref,
            mergeable=mergeable,
            merge_state_status=merge_state_status,
            conflicting_files=conflicting_files,
            summary=summary,
        )

    def _collect_failed_run_logs(
        self,
        repo_root: Path,
        *,
        repo_full_name: str,
        failed_checks: Sequence[PullRequestCheckItem],
        max_log_chars: int,
        gh_env: Mapping[str, str],
    ) -> list[PullRequestFailureLog]:
        """Extract deduplicated bounded failure logs from failed GitHub Actions runs."""
        logs: list[PullRequestFailureLog] = []
        seen_runs: set[str] = set()
        non_action_checks: list[PullRequestCheckItem] = []

        for check in failed_checks:
            match = _ACTIONS_RUN_ID_RE.search(check.url) if check.url else None
            if match is None:
                non_action_checks.append(check)
                continue
            run_id = match.group("run_id")
            if run_id in seen_runs:
                continue
            seen_runs.add(run_id)
            run_res = self._runner.run(
                [
                    "gh",
                    "run",
                    "view",
                    run_id,
                    "--repo",
                    repo_full_name,
                    "--log-failed",
                ],
                cwd=repo_root,
                env=gh_env,
                timeout_seconds=DEFAULT_WRITE_TIMEOUT_SECONDS,
            )
            raw_log = (run_res.stdout or run_res.stderr or "").strip()
            if not raw_log:
                raw_log = (
                    f"No failed log output returned for run {run_id} "
                    f"(exit_code={run_res.returncode})."
                )
            excerpt = raw_log[-max_log_chars:] if len(raw_log) > max_log_chars else raw_log
            logs.append(
                PullRequestFailureLog(
                    run_id=run_id,
                    job_name=check.name,
                    workflow=check.workflow,
                    conclusion=check.conclusion,
                    log_excerpt=excerpt,
                )
            )

        if not logs:
            for check in non_action_checks:
                raw_detail = (
                    check.description
                    or f"Check '{check.name}' failed ({check.conclusion or check.status})."
                ).strip()
                excerpt = (
                    raw_detail[-max_log_chars:]
                    if len(raw_detail) > max_log_chars
                    else raw_detail
                )
                logs.append(
                    PullRequestFailureLog(
                        run_id=None,
                        job_name=check.name,
                        workflow=check.workflow,
                        conclusion=check.conclusion,
                        log_excerpt=excerpt,
                    )
                )
        return logs

    def watch_pr_ci(
        self,
        project_slug: str,
        repo_root: Path,
        pr_number: int,
        *,
        poll_interval_s: float = 10.0,
        timeout_s: float = 600.0,
        wait_for_checks_grace_s: float = 20.0,
        max_log_chars: int = 3000,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> PullRequestWatchResult:
        """Deterministically poll PR mergeability and CI checks until a terminal state."""
        if pr_number < 1:
            raise GitHubActionGuardError(
                status_code=400,
                code="invalid_pr_number",
                detail="PR number must be a positive integer",
            )

        is_git_repo, _, _, _, _, _, _, repo_info = self._inspect_local_git(repo_root)
        if not is_git_repo:
            raise GitHubActionGuardError(
                status_code=400,
                code="not_a_git_repo",
                detail="当前项目目录不是 Git 仓库",
            )
        if repo_info is None:
            raise GitHubActionGuardError(
                status_code=400,
                code="no_github_remote",
                detail="未检测到 GitHub 远程仓库",
            )
        if not self._runner.is_available("gh"):
            raise GitHubActionGuardError(
                status_code=400,
                code="gh_not_installed",
                detail="未安装 GitHub CLI (gh)",
            )

        effective_poll = max(0.0, float(poll_interval_s))
        effective_timeout = max(0.0, float(timeout_s))
        effective_grace = max(0.0, float(wait_for_checks_grace_s))
        effective_log_chars = max(100, int(max_log_chars))
        gh_env = self._gh_env()
        started = monotonic_fn()
        polls = 0

        pr_url = ""
        head_ref = ""
        base_ref = ""
        head_sha = ""
        mergeable: str | None = None
        merge_state_status: str | None = None
        checks_summary = PullRequestChecksSummary()
        failed_checks: list[PullRequestCheckItem] = []

        while True:
            polls += 1
            view_res = self._runner.run(
                [
                    "gh",
                    "pr",
                    "view",
                    str(pr_number),
                    "--repo",
                    repo_info.full_name,
                    "--json",
                    (
                        "number,title,url,state,isDraft,baseRefName,headRefName,"
                        "headRefOid,mergeable,mergeStateStatus,updatedAt,statusCheckRollup"
                    ),
                ],
                cwd=repo_root,
                env=gh_env,
            )
            if not view_res.ok or not view_res.stdout.strip():
                if view_res.missing_binary:
                    raise GitHubActionGuardError(
                        status_code=400,
                        code="gh_not_installed",
                        detail="未安装 GitHub CLI (gh)",
                    )
                if _is_auth_error(view_res.stderr):
                    raise GitHubActionGuardError(
                        status_code=400,
                        code="gh_not_authenticated",
                        detail="GitHub CLI 尚未登录",
                    )
                raise GitHubActionGuardError(
                    status_code=400,
                    code="gh_pr_view_failed",
                    detail=(view_res.stderr.strip() or f"无法读取 PR #{pr_number}")[:300],
                )

            try:
                pr_data = json.loads(view_res.stdout)
            except json.JSONDecodeError as exc:
                raise GitHubActionGuardError(
                    status_code=400,
                    code="gh_pr_view_invalid_json",
                    detail=f"PR #{pr_number} 返回了无效 JSON",
                ) from exc

            if not isinstance(pr_data, Mapping):
                raise GitHubActionGuardError(
                    status_code=400,
                    code="gh_pr_view_invalid_json",
                    detail=f"PR #{pr_number} 返回格式异常",
                )

            pr_url = str(pr_data.get("url") or "").strip()
            base_ref = str(pr_data.get("baseRefName") or "").strip()
            head_ref = str(pr_data.get("headRefName") or "").strip()
            head_sha = str(pr_data.get("headRefOid") or "").strip()
            raw_mergeable = str(pr_data.get("mergeable") or "").strip().upper()
            mergeable = raw_mergeable or None
            raw_merge_state = str(pr_data.get("mergeStateStatus") or "").strip().upper()
            merge_state_status = raw_merge_state or None

            checks_resp = self.get_pr_checks(
                project_slug=project_slug,
                repo_root=repo_root,
                pr_number=pr_number,
                refresh=True,
            )
            if checks_resp.available:
                checks_summary = checks_resp.summary
                failed_checks = list(checks_resp.attention)
            else:
                rollup = pr_data.get("statusCheckRollup")
                if isinstance(rollup, list):
                    attention, _, _, rollup_summary = group_checks(rollup)
                    checks_summary = rollup_summary
                    failed_checks = list(attention)
                else:
                    checks_summary = PullRequestChecksSummary()
                    failed_checks = []

            elapsed = max(0.0, monotonic_fn() - started)

            # 1. Terminal conflicting state
            if mergeable == "CONFLICTING" or merge_state_status == "DIRTY":
                conflict_info = self._inspect_pr_conflicts(
                    repo_root,
                    base_ref=base_ref,
                    head_ref=head_ref,
                    mergeable=mergeable,
                    merge_state_status=merge_state_status,
                )
                return PullRequestWatchResult(
                    pr_number=pr_number,
                    pr_url=pr_url,
                    head_ref=head_ref,
                    base_ref=base_ref,
                    head_sha=head_sha,
                    status="conflicting",
                    mergeable=mergeable,
                    merge_state_status=merge_state_status,
                    checks_summary=checks_summary,
                    failed_checks=failed_checks,
                    conflict_info=conflict_info,
                    polls=polls,
                    elapsed_seconds=elapsed,
                    timed_out=False,
                    summary=conflict_info.summary,
                )

            # 2. Terminal failed CI checks state (only once no checks remain pending)
            if checks_summary.failed > 0 and checks_summary.pending == 0:
                failure_logs = self._collect_failed_run_logs(
                    repo_root,
                    repo_full_name=repo_info.full_name,
                    failed_checks=failed_checks,
                    max_log_chars=effective_log_chars,
                    gh_env=gh_env,
                )
                failed_names = ", ".join(c.name for c in failed_checks[:6])
                summary = (
                    f"PR #{pr_number} CI failed ({checks_summary.failed} failed, "
                    f"{checks_summary.passed} passed): {failed_names}."
                )
                return PullRequestWatchResult(
                    pr_number=pr_number,
                    pr_url=pr_url,
                    head_ref=head_ref,
                    base_ref=base_ref,
                    head_sha=head_sha,
                    status="failed",
                    mergeable=mergeable,
                    merge_state_status=merge_state_status,
                    checks_summary=checks_summary,
                    failed_checks=failed_checks,
                    failure_logs=failure_logs,
                    polls=polls,
                    elapsed_seconds=elapsed,
                    timed_out=False,
                    summary=summary,
                )

            # 3. Terminal passed state
            if (
                checks_summary.passed > 0
                and checks_summary.pending == 0
                and checks_summary.failed == 0
                and mergeable != "CONFLICTING"
                and merge_state_status != "DIRTY"
                and (mergeable != "UNKNOWN" or elapsed >= effective_grace)
            ):
                if mergeable == "UNKNOWN":
                    summary = (
                        f"PR #{pr_number} passed all {checks_summary.passed} CI check(s) "
                        "(mergeable remained UNKNOWN past grace window)."
                    )
                else:
                    summary = (
                        f"PR #{pr_number} is {mergeable or 'MERGEABLE'} and passed all "
                        f"{checks_summary.passed} CI check(s)."
                    )
                return PullRequestWatchResult(
                    pr_number=pr_number,
                    pr_url=pr_url,
                    head_ref=head_ref,
                    base_ref=base_ref,
                    head_sha=head_sha,
                    status="passed",
                    mergeable=mergeable,
                    merge_state_status=merge_state_status,
                    checks_summary=checks_summary,
                    failed_checks=[],
                    polls=polls,
                    elapsed_seconds=elapsed,
                    timed_out=False,
                    summary=summary,
                )

            # 3b. Repos with no CI workflows: past grace window and explicitly MERGEABLE
            if (
                checks_summary.total == 0
                and elapsed >= effective_grace
                and mergeable == "MERGEABLE"
                and merge_state_status != "DIRTY"
            ):
                return PullRequestWatchResult(
                    pr_number=pr_number,
                    pr_url=pr_url,
                    head_ref=head_ref,
                    base_ref=base_ref,
                    head_sha=head_sha,
                    status="passed",
                    mergeable=mergeable,
                    merge_state_status=merge_state_status,
                    checks_summary=checks_summary,
                    failed_checks=[],
                    polls=polls,
                    elapsed_seconds=elapsed,
                    timed_out=False,
                    summary=(
                        f"PR #{pr_number} is MERGEABLE with no CI checks reported after "
                        f"{effective_grace:.0f}s grace window."
                    ),
                )

            # 4. Timeout check before sleeping again
            remaining = effective_timeout - elapsed
            if remaining <= 0:
                return PullRequestWatchResult(
                    pr_number=pr_number,
                    pr_url=pr_url,
                    head_ref=head_ref,
                    base_ref=base_ref,
                    head_sha=head_sha,
                    status="timeout",
                    mergeable=mergeable,
                    merge_state_status=merge_state_status,
                    checks_summary=checks_summary,
                    failed_checks=failed_checks,
                    polls=polls,
                    elapsed_seconds=elapsed,
                    timed_out=True,
                    summary=(
                        f"Timed out after {elapsed:.1f}s waiting for PR #{pr_number} "
                        f"(mergeable={mergeable or 'UNKNOWN'}, pending={checks_summary.pending}, "
                        f"failed={checks_summary.failed}, total={checks_summary.total})."
                    ),
                )

            sleep_fn(max(0.0, min(effective_poll, remaining)))


__all__ = [
    "CheckBucket",
    "CheckGroup",
    "ChecksSummaryState",
    "CliResult",
    "CliRunner",
    "DEFAULT_CHECKS_CACHE_TTL_SECONDS",
    "DEFAULT_READ_TIMEOUT_SECONDS",
    "DEFAULT_STATUS_CACHE_TTL_SECONDS",
    "DEFAULT_WRITE_TIMEOUT_SECONDS",
    "GitHubActionGuardError",
    "GitHubActionKind",
    "GitHubActionRequest",
    "GitHubActionResponse",
    "GitHubProjectService",
    "GitHubRepoInfo",
    "MergeMethod",
    "ProjectGitHubStatus",
    "PullRequestCheckItem",
    "PullRequestChecksResponse",
    "PullRequestChecksSummary",
    "PullRequestConflictInfo",
    "PullRequestFailureLog",
    "PullRequestMergeable",
    "PullRequestState",
    "PullRequestSummary",
    "PullRequestWatchResult",
    "PullRequestWatchStatus",
    "SubprocessCliRunner",
    "build_gh_env",
    "group_checks",
    "normalize_pull_request",
    "parse_github_remote_url",
    "requires_default_branch_confirmation",
    "should_disable_dbus_session_bus",
    "summarize_checks",
]

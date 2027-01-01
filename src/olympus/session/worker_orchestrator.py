"""Deterministic external-worker orchestration control plane for Hermes (Phase A).

Enforces concurrency limits, recursion-depth locks, parallel write-scope mutual
exclusion, monotonic SQLite budget accounting, wall-clock timeouts, DiffGate
scope validation, and atomic transactional promotion back to the workspace.
All actual coding/shell turns run strictly via external ``AgentDriver`` harnesses.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from olympus.core.contracts import (
    DEFAULT_WORKER_TIMEOUT_S,
    BudgetLedger,
    BudgetPolicy,
    HermesPlanPayload,
    HermesPlanStep,
    PromotionReceipt,
    RunMode,
    RunStatus,
    WorkerRecord,
    WorkerSpec,
    WorkerStatus,
    new_id,
    utc_now,
)
from olympus.core.global_context import GlobalContextError
from olympus.core.host_exec_policy import redact_secrets
from olympus.core.locale import normalize_locale
from olympus.core.provisioning_rules import validate_project_slug
from olympus.core.scope_paths import normalize_scope_path, scopes_overlap
from olympus.core.store import ConcurrencyConflictError, NotFoundError, RunStore
from olympus.core.verification_contracts import (
    MAX_VERIFICATION_ROUNDS,
    VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED,
    VERIFICATION_EVENT_FAST_CHECK_COMPLETED,
    VERIFICATION_EVENT_ROUND_COMPLETED,
    VERIFICATION_EVENT_ROUND_STARTED,
    VERIFICATION_EVENT_SCHEMA_VERSION,
    VERIFICATION_EVENT_SPEC_FROZEN,
    VERIFICATION_EVENT_STOP_LOSS_ESCALATED,
    AcceptanceCriterion,
    AcceptanceSpec,
    FastCheckSpec,
    LocalFastCheckReport,
    VerificationFinding,
    VerificationReceipt,
    VerificationRiskTier,
    infer_verification_risk_tier,
)
from olympus.harness.benchmark_guard import (
    BenchmarkDirection,
    BenchmarkGuardError,
    BenchmarkGuardSession,
)
from olympus.harness.diff_gate import (
    detect_escaping_symlinks,
    evaluate_sandbox_changes,
    extract_test_diff_audit,
    run_diff_gate,
)
from olympus.harness.driver import (
    ActiveTurnHandle,
    AgentDriver,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
    default_driver_factories,
    resolve_driver_spec,
)
from olympus.harness.git_github import (
    GitHubActionGuardError,
    GitHubActionRequest,
    GitHubProjectService,
    _validate_safe_ref,
)
from olympus.harness.holdout_isolation import (
    HoldoutIsolationError,
    build_holdout_isolation_plan,
    collect_mask_targets,
)
from olympus.harness.holdout_vault import (
    HoldoutIntegrityError,
    HoldoutVault,
)
from olympus.harness.verification_runner import (
    build_stop_loss_escalation_draft,
    build_verifier_prompts,
    parse_verifier_receipt_output,
    run_deterministic_holdout_commands,
    select_holdout_cases_for_tier,
)
from olympus.harness.verification_runner import (
    run_local_fast_checks as execute_local_fast_checks,
)
from olympus.harness.vision_qa.client import reap_active_vision_qa_sessions
from olympus.harness.worktree import (
    SandboxBaseline,
    SandboxHandle,
    _workspace_fingerprints,
    capture_sandbox_diff,
    collect_sandbox_changes,
    create_sandbox,
    is_git_repo,
    load_sandbox_baseline,
    promote_sandbox_changes,
    remove_sandbox,
    save_sandbox_baseline,
    snapshot_sandbox_state,
    sync_workspace_dirty_state_to_sandbox,
)
from olympus.memory.contracts import (
    WORKER_NYX_DEFAULT_MAX_CHARS,
    NyxMemoryError,
    PreTurnRecallResult,
    WorkerNyxContextBundle,
)
from olympus.memory.harvester import (
    capture_verified_delivery,
    is_passing_verification_verdict,
)
from olympus.memory.preturn import render_preturn_recall_xml, run_preturn_recall
from olympus.memory.retrieval import build_worker_nyx_context
from olympus.memory.vault import NyxVault
from olympus.providers.base import LLMProvider
from olympus.session.skills import load_skill_ref_contents
from olympus.tools.aci import IGNORED_DIR_NAMES, WorkspacePolicy

logger = logging.getLogger(__name__)

ORCHESTRATION_DEPTH_ENV = "OLYMPUS_ORCHESTRATION_DEPTH"
MAX_PR_REMEDIATION_ROUNDS = 2
_WORKSPACE_SCOPED_VERIFIER_DRIVERS: frozenset[str] = frozenset(
    {"claude_code", "opencode", "codex"}
)
_TERMINAL_STATUSES: frozenset[WorkerStatus] = frozenset(
    {"completed", "failed", "cancelled", "timed_out"}
)
_MAX_SUMMARY_CHARS = 4_000
_MAX_LAST_ACTION_CHARS = 160
_TEXT_DELTA_BUFFER_CHARS = 512
_BEARER_TOKEN_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_TOOL_NAME_RE = re.compile(r"^[a-zA-Z][\w.-]{0,63}$", re.ASCII)
_MASKED_RECEIPTS_PATH_RE = re.compile(r"verification[/\\]receipts\b", re.IGNORECASE)
_WORKSPACE_PATH_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
_POST_PASS_VERIFY_INSPECT_RE = re.compile(
    r"(?:verification[/\\]receipts|"
    r"verification[_ -]receipts?|"
    r"verify[_ -]receipts?|"
    r"run_independent_verification|"
    r"independent[_ -]verif(?:y|ication)|"
    r"\bargus\b|"
    r"\bholdout\b|"
    r"\bvision_qa\b|"
    r"\bre-?verify\b|"
    r"double[- ]check\s+(?:the\s+)?(?:verif(?:y|ication)|argus|pass(?:ed)?\s+verdict)|"
    r"inspect\s+(?:the\s+)?(?:verif(?:y|ication)\s+(?:receipt|artifact|result|output)s?|argus)|"
    r"验货(?:回执|收据|产物|结果)|"
    r"复核(?:验货|argus|通过结果|独立验收))",
    re.IGNORECASE,
)


def _references_existing_workspace_path(text: str, workspace_root: Path) -> bool:
    """Return True if ``text`` names an existing relative file/directory inside workspace_root."""
    ws_resolved = workspace_root.resolve()
    for match in _WORKSPACE_PATH_TOKEN_RE.finditer(text):
        token = match.group(0).strip("./")
        if not token:
            continue
        candidate = (ws_resolved / token).resolve()
        if candidate == ws_resolved or ws_resolved not in candidate.parents:
            continue
        if candidate.exists():
            return True
    return False
_TOOL_ACTION_HINTS: dict[str, str] = {
    "read_file": "workspace file",
    "write_file": "workspace file",
    "edit_file": "workspace file",
    "glob_files": "workspace search",
    "grep_files": "workspace search",
    "run_bash": "shell command",
    "read": "workspace file",
    "write": "workspace file",
    "edit": "workspace file",
    "find": "workspace search",
    "grep": "workspace search",
    "ls": "workspace search",
    "bash": "shell command",
}


def _redact_worker_text(text: str) -> str:
    """Scrub API keys, credential assignments, URL passwords, PEM keys, and Bearer tokens."""
    return _BEARER_TOKEN_RE.sub("Bearer [REDACTED]", redact_secrets(text))


def _sanitize_worker_action(text: str, *, max_chars: int = _MAX_LAST_ACTION_CHARS) -> str:
    """Redact secrets, flatten whitespace, and bound length for live worker previews."""
    cleaned = _redact_worker_text(text)
    cleaned = " ".join(cleaned.replace("\r", " ").replace("\n", " ").split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(1, max_chars - 1)].rstrip() + "…"


def _extract_last_action_line(text: str) -> str | None:
    """Redact full accumulated text first, then return the bounded last non-empty line."""
    redacted = _redact_worker_text(text)
    lines = [line.strip() for line in redacted.splitlines() if line.strip()]
    if not lines:
        return None
    return _sanitize_worker_action(lines[-1])


def _summarize_worker_activity(
    kind: str, payload: Mapping[str, Any]
) -> tuple[str | None, int | None, bool]:
    """Extract (sanitized_action, live_step_hint, is_structural_event) from a driver event."""
    raw_step = payload.get("step")
    step_hint = raw_step if type(raw_step) is int and raw_step > 0 else None

    if kind == "agent.tool_started":
        raw_tool = payload.get("tool")
        tool = (
            raw_tool
            if isinstance(raw_tool, str) and _TOOL_NAME_RE.fullmatch(raw_tool)
            else "tool"
        )
        raw_target = payload.get("target_hint") or payload.get("target") or payload.get("path")
        target = (
            _sanitize_worker_action(str(raw_target), max_chars=96)
            if isinstance(raw_target, str) and raw_target.strip()
            else _TOOL_ACTION_HINTS.get(tool, "")
        )
        summary = f"{tool} · {target}" if target else f"{tool} (running)"
        return _sanitize_worker_action(summary), step_hint, True

    if kind == "agent.tool_finished":
        raw_tool = payload.get("tool")
        tool = (
            raw_tool
            if isinstance(raw_tool, str) and _TOOL_NAME_RE.fullmatch(raw_tool)
            else "tool"
        )
        status = payload.get("status")
        if not isinstance(status, str) or status not in ("ok", "error", "denied"):
            status = "error" if payload.get("is_error") is True else "ok"
        dur = payload.get("duration_ms")
        dur_suffix = f" ({dur}ms)" if type(dur) is int and dur > 0 else ""
        return _sanitize_worker_action(f"{tool} · {status}{dur_suffix}"), step_hint, True

    if kind == "agent.compaction":
        phase = payload.get("phase")
        label = f"compaction · {phase}" if phase in ("start", "end") else "compaction"
        return label, step_hint, True

    if kind == "agent.steered":
        return "received guidance", step_hint, True

    if kind == "text_delta":
        raw_text = payload.get("text")
        if isinstance(raw_text, str) and raw_text.strip():
            return _extract_last_action_line(raw_text), step_hint, False
        return None, step_hint, False

    if kind == "llm":
        return "model turn active", step_hint, False

    return None, step_hint, False


class WorkerGuardrailError(ValueError):
    """Raised when a deterministic orchestration guardrail blocks an operation."""


@dataclass(frozen=True)
class WorkerOrchestratorConfig:
    """Deterministic guardrails and runtime settings for Hermes worker orchestration."""

    max_concurrent_workers: int = 3
    max_orchestration_depth: int = 1
    current_depth: int | None = None
    default_timeout_s: int = DEFAULT_WORKER_TIMEOUT_S
    max_wait_s: float = 120.0
    budget_policy: BudgetPolicy = field(
        default_factory=lambda: BudgetPolicy(
            max_llm_calls=40,
        )
    )
    default_forbidden_globs: tuple[str, ...] = ()
    cleanup_sandbox_on_promote: bool = True
    cleanup_sandbox_on_cancel: bool = True
    sandbox_root: Path | None = None
    artifacts_root: Path | None = None
    enable_holdout_isolation: bool = True
    bwrap_bin_override: str | None = None
    use_bwrap_probe: bool = True
    activity_flush_interval_s: float = 1.5

    def clamped_concurrency(self) -> int:
        return max(1, min(self.max_concurrent_workers, 6))

    def effective_current_depth(self) -> int:
        if self.current_depth is not None:
            return max(0, self.current_depth)
        raw = os.getenv(ORCHESTRATION_DEPTH_ENV, "").strip()
        if not raw:
            return 0
        try:
            return max(0, int(raw))
        except ValueError:
            # Fail closed on malformed depth env.
            return max(1, self.max_orchestration_depth)


@dataclass
class _LiveWorker:
    worker_id: str
    thread_id: str
    run_id: str
    read_only: bool
    write_scope: list[str]
    sandbox: SandboxHandle
    baseline: SandboxBaseline
    handle: ActiveTurnHandle | None = None
    future: Future[None] | None = None
    timer: threading.Timer | None = None
    cancel_requested: bool = False
    timed_out: bool = False
    cancel_reason: str = ""


@dataclass
class _ThreadBenchmarkGuard:
    guard_id: str
    thread_id: str
    workspace: Path
    direction: BenchmarkDirection
    session: BenchmarkGuardSession
    worker_id: str | None = None


@dataclass
class _PrRemediationState:
    pr_number: int
    branch_name: str = ""
    pr_url: str = ""
    initial_head_sha: str = ""
    last_status: str = ""
    last_watched_head_sha: str = ""
    remediated_shas: list[str] = field(default_factory=list)


def _build_diff_stat(changed_files: Sequence[str], diff_text: str) -> str:
    if not changed_files:
        return "0 files changed"
    added = 0
    removed = 0
    for line in diff_text.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return f"{len(changed_files)} file(s) changed, +{added}/-{removed} lines"


def _truncate_summary(text: str, *, limit: int = _MAX_SUMMARY_CHARS) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 15].rstrip() + "\n...(truncated)"


def _normalize_worker_scope(
    scope_paths: Sequence[str], *, workspace_root: Path
) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    root = workspace_root.resolve()
    for raw in scope_paths:
        text = str(raw).strip()
        if not text:
            continue
        candidate = Path(text)
        if candidate.is_absolute():
            resolved = candidate.resolve(strict=False)
            if not resolved.is_relative_to(root):
                raise WorkerGuardrailError(
                    f"write_scope path '{text}' escapes workspace root '{root}'."
                )
            rel = resolved.relative_to(root).as_posix()
            if rel == ".":
                continue
            text = rel
        norm = normalize_scope_path(text)
        if not norm or norm == "." or norm.startswith("..") or "/../" in f"/{norm}/":
            raise WorkerGuardrailError(
                f"Invalid write_scope path '{raw}': must stay inside workspace root."
            )
        if norm not in seen:
            seen.add(norm)
            normalized.append(norm)
    return normalized


def _derive_project_slug(workspace_root: Path, explicit_slug: str | None) -> str:
    if explicit_slug and explicit_slug.strip():
        return validate_project_slug(explicit_slug.strip())
    raw = re.sub(r"[^a-z0-9-]+", "-", workspace_root.name.lower()).strip("-")
    candidate = raw[:48].strip("-") or "project"
    if not candidate[0].isalnum():
        candidate = f"p-{candidate}"
    try:
        return validate_project_slug(candidate)
    except Exception:  # noqa: BLE001
        return "project"


class WorkerOrchestrator:
    """Deterministic control plane managing external AgentDriver workers for Hermes."""

    def __init__(
        self,
        *,
        store: RunStore,
        workspace_root: Path,
        state_dir: Path,
        execution_drivers: ExecutionDriversConfig | None = None,
        driver_registry: DriverRegistry | None = None,
        provider: LLMProvider | None = None,
        nyx_skills_dir: Path | None = None,
        config: WorkerOrchestratorConfig | None = None,
        on_worker_event: Callable[[str, dict[str, Any]], None] | None = None,
        project_slug: str | None = None,
        olympus_home: Path | str | None = None,
        github_service: GitHubProjectService | None = None,
    ) -> None:
        self.store = store
        self.workspace_root = workspace_root.resolve()
        self.state_dir = state_dir.resolve()
        self.execution_drivers = execution_drivers or ExecutionDriversConfig.resolve()
        self._explicit_driver_registry = driver_registry
        self._provider = provider
        self.nyx_skills_dir = nyx_skills_dir.resolve() if nyx_skills_dir is not None else None
        self.config = config or WorkerOrchestratorConfig()
        self._on_worker_event = on_worker_event
        self.project_slug = _derive_project_slug(self.workspace_root, project_slug)
        self.holdout_vault = HoldoutVault(self.project_slug, olympus_home=olympus_home)
        self._github_service: GitHubProjectService = (
            github_service if github_service is not None else GitHubProjectService()
        )

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._promotion_lock = threading.Lock()
        self._active: dict[str, _LiveWorker] = {}
        self._retained: dict[str, tuple[SandboxHandle, SandboxBaseline]] = {}
        self._thread_runs: dict[str, str] = {}
        self._thread_specs: dict[str, AcceptanceSpec] = {}
        self._thread_verification_rounds: dict[str, int] = {}
        self._thread_failed_verification_rounds: dict[str, int] = {}
        self._thread_extra_rounds: dict[str, int] = {}
        self._thread_unlock_keys: dict[str, dict[str, int]] = {}
        self._thread_last_verdicts: dict[str, str] = {}
        self._thread_last_passed_receipts: dict[str, dict[str, Any]] = {}
        self._thread_escalation_drafts: dict[str, dict[str, Any]] = {}
        self._worker_vault_baselines: dict[str, str] = {}
        self._benchmark_guards: dict[str, _ThreadBenchmarkGuard] = {}
        self._thread_latest_guard_id: dict[str, str] = {}
        self._pr_remediation_states: dict[tuple[str, int], _PrRemediationState] = {}
        self._thread_branch_prs: dict[tuple[str, str], int] = {}
        self._hydrated_threads: set[str] = set()
        self._pool = ThreadPoolExecutor(
            max_workers=self.config.clamped_concurrency(),
            thread_name_prefix="hermes-worker",
        )
        self._closed = False

    def _sandbox_root(self) -> Path:
        if self.config.sandbox_root is not None:
            return self.config.sandbox_root.resolve()
        return self.state_dir / "worker_sandboxes"

    def _artifacts_dir(self, worker_id: str) -> Path:
        root = (
            self.config.artifacts_root.resolve()
            if self.config.artifacts_root is not None
            else (self.state_dir / "worker_artifacts")
        )
        return root / worker_id

    def latest_passed_verification_summary(self, thread_id: str) -> dict[str, Any] | None:
        """Return the latest passing verification summary cached or persisted for ``thread_id``."""
        with self._lock:
            cached = self._thread_last_passed_receipts.get(thread_id)
            if cached is not None:
                return dict(cached)
            self._hydrate_verification_state(thread_id)
            if self._thread_last_verdicts.get(thread_id) != "pass":
                return None
            run_id = self._thread_runs.get(thread_id)
        if not run_id:
            return None
        receipts = self.holdout_vault.list_receipts(run_id)
        passing = [item for item in receipts if item.verdict == "pass"]
        if not passing:
            return None
        latest = passing[-1]
        receipt_file = (
            self.holdout_vault.run_receipts_dir(run_id)
            / f"round_{latest.round_index}_{latest.receipt_id}.json"
        )
        summary: dict[str, Any] = {
            "round_index": latest.round_index,
            "verdict": latest.verdict,
            "receipt_path": str(receipt_file),
            "receipt_hash": latest.content_hash,
            "receipt_summary": latest.summary,
            "artifact_paths": list(latest.artifact_paths),
            "acceptance_passed": latest.acceptance_passed,
            "acceptance_total": latest.acceptance_total,
            "holdout_passed": latest.holdout_passed,
            "holdout_total": latest.holdout_total,
        }
        with self._lock:
            self._thread_last_passed_receipts[thread_id] = summary
        return dict(summary)

    def check_redundant_verification_inspect(
        self,
        spec: WorkerSpec,
        *,
        thread_id: str,
        recent_passed_verification: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Deflect redundant post-PASS read-only inspect workers targeting verification receipts.

        Only active when the current turn already has a passing independent verification
        (``recent_passed_verification is not None``). Explicitly exempts legitimate in-repo
        source inspections (existing workspace files/directories or explicit in-repo
        ``write_scope``) so business paths and self-hosting repo checks are never false-positived.
        """
        if recent_passed_verification is None:
            return None

        is_inspect_like = bool(
            spec.read_only
            or spec.worker_role == "explorer"
            or (spec.worker_role == "ops" and not spec.write_scope)
        )
        if not is_inspect_like:
            return None

        ws_resolved = self.workspace_root.resolve()
        vault_root_resolved = self.holdout_vault.root.resolve()

        # Explicit write_scope entries inside the workspace indicate targeted in-repo work.
        if spec.write_scope:
            all_in_workspace = True
            for raw_entry in spec.write_scope:
                entry = str(raw_entry).strip()
                if not entry:
                    continue
                candidate = (
                    Path(entry).expanduser().resolve()
                    if Path(entry).is_absolute()
                    else (ws_resolved / entry).resolve()
                )
                if candidate != ws_resolved and ws_resolved not in candidate.parents:
                    all_in_workspace = False
                    break
            if all_in_workspace:
                return None

        latest_pass = dict(recent_passed_verification)
        prompt_text = f"{spec.title}\n{spec.prompt}"
        combined_text = "\n".join([spec.title, spec.prompt, *spec.write_scope])

        masked_markers: list[str] = [
            str(self.holdout_vault.receipts_dir),
            str(self.holdout_vault.receipts_dir.resolve()),
        ]
        if not str(ws_resolved).startswith(str(vault_root_resolved)):
            masked_markers.append(str(self.holdout_vault.root))
            masked_markers.append(str(vault_root_resolved))
        known_receipt_path = str(latest_pass.get("receipt_path") or "").strip()
        if known_receipt_path:
            masked_markers.append(known_receipt_path)

        targets_host_vault_literal = any(
            marker and marker in combined_text for marker in masked_markers
        )
        # Exempt genuine in-repo source/directory inspections unless they explicitly point at
        # the out-of-repo masked holdout vault path.
        if not targets_host_vault_literal and _references_existing_workspace_path(
            prompt_text, ws_resolved
        ):
            return None

        has_in_repo_receipts_dir = (ws_resolved / "verification" / "receipts").exists()
        targets_masked_receipts = targets_host_vault_literal or (
            bool(_MASKED_RECEIPTS_PATH_RE.search(combined_text))
            and not has_in_repo_receipts_dir
        )

        reason: str | None = None
        message: str | None = None
        if targets_masked_receipts:
            reason = "masked_verification_receipts"
            message = (
                "Skipped spawning redundant read-only inspect worker: host "
                "'verification/receipts' (and the out-of-repo verification vault) is masked "
                "by os_bwrap tmpfs inside worker sandboxes, so spawned workers cannot read it. "
                "Use the authoritative receipt payload already returned by "
                "run_independent_verification directly."
            )
        elif (
            (spec.read_only or spec.worker_role == "explorer")
            and _POST_PASS_VERIFY_INSPECT_RE.search(prompt_text)
        ):
            reason = "redundant_post_pass_inspect"
            message = (
                "Skipped spawning redundant post-PASS read-only inspect worker: "
                "run_independent_verification already returned verdict='pass' with the "
                "authoritative receipt summary and artifact paths in this turn. Spawning an "
                "extra post-PASS worker would create a spurious Fix Wave on the L2 graph."
            )

        if reason is None or message is None:
            return None

        return {
            "skipped": True,
            "spawned": False,
            "reason": reason,
            "message": message,
            "next_action": (
                "Proceed directly to your final delivery summary using the authoritative "
                "verification receipt already returned by run_independent_verification. "
                "Do not spawn another worker to inspect verification/receipts."
            ),
            "latest_verification": latest_pass,
        }

    def _list_persisted_run_ids(self, thread_id: str) -> list[str]:
        """Return all persisted backing ``hermes_orchestrator`` run IDs in chronological order."""
        expected_title = f"Hermes orchestration ({thread_id})"
        ordered: list[str] = []
        seen: set[str] = set()
        try:
            runs = self.store.list_runs(limit=100, workspace_root=self.workspace_root)
        except Exception:  # noqa: BLE001
            runs = []
        # list_runs returns newest-first; reverse so event replay runs oldest -> newest.
        for row in reversed(runs):
            if (
                row.get("workflow_name") == "hermes_orchestrator"
                and row.get("title") == expected_title
                and row.get("run_id")
            ):
                rid = str(row["run_id"])
                if rid not in seen:
                    seen.add(rid)
                    ordered.append(rid)
        try:
            existing_workers = self.store.list_hermes_workers(thread_id=thread_id, limit=200)
        except Exception:  # noqa: BLE001
            existing_workers = []
        for worker in reversed(existing_workers):
            rid = worker.run_id
            if rid and rid not in seen:
                try:
                    self.store.get_run(rid)
                except Exception:  # noqa: BLE001
                    continue
                seen.add(rid)
                ordered.append(rid)
        return ordered

    def _find_persisted_run_id(self, thread_id: str) -> str | None:
        persisted = self._list_persisted_run_ids(thread_id)
        return persisted[-1] if persisted else None

    def _ensure_backing_run(self, thread_id: str) -> str:
        terminal_statuses = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED)
        with self._lock:
            has_active = any(w.thread_id == thread_id for w in self._active.values())
            existing = self._thread_runs.get(thread_id)
            if existing is not None:
                if has_active:
                    return existing
                try:
                    snap_existing = self.store.get_run(existing)
                    if snap_existing.get("status") not in terminal_statuses:
                        return existing
                except NotFoundError:
                    pass
                self._thread_runs.pop(thread_id, None)
            persisted = self._find_persisted_run_id(thread_id)
            if persisted is not None:
                # Never permanently brick future delegations by reusing an already-exhausted
                # or terminal historical backing run once all prior workers have finished;
                # within an active orchestrator instance ``self._thread_runs`` keeps monotonic
                # enforcement intact.
                rotate = False
                if not has_active:
                    try:
                        snap = self.store.get_run(persisted)
                        ledger = snap.get("budget_ledger")
                        policy = snap.get("budget_policy")
                        if snap.get("status") in terminal_statuses or (
                            isinstance(ledger, BudgetLedger)
                            and isinstance(policy, BudgetPolicy)
                            and not ledger.can_reserve(policy)
                        ):
                            rotate = True
                    except NotFoundError:
                        rotate = True
                if not rotate:
                    self._thread_runs[thread_id] = persisted
                    return persisted
            run_id = new_id("orch")
            self.store.create_run(
                title=f"Hermes orchestration ({thread_id})",
                mode=RunMode.EXECUTION,
                budget_policy=self.config.budget_policy,
                run_id=run_id,
                workflow_name="hermes_orchestrator",
                workspace_root=str(self.workspace_root),
            )
            self._thread_runs[thread_id] = run_id
            return run_id

    def _mark_backing_run_running(
        self,
        run_id: str,
        *,
        worker_id: str | None = None,
        worker_role: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Advance a newly created or paused backing run to RUNNING.

        Terminal or other non-resumable statuses are left untouched.
        """
        for _ in range(2):
            try:
                snap = self.store.get_run(run_id)
            except NotFoundError:
                return
            if snap["status"] not in (
                RunStatus.CREATED,
                RunStatus.PAUSED,
                RunStatus.AWAITING_HUMAN,
            ):
                return
            detail: dict[str, Any] = {}
            if worker_id is not None:
                detail["worker_id"] = worker_id
            if worker_role is not None:
                detail["worker_role"] = worker_role
            if reason is not None:
                detail["reason"] = reason
            try:
                self.store.set_run_status(
                    run_id,
                    RunStatus.RUNNING,
                    expected_revision=int(snap["state_revision"]),
                    actor="hermes",
                    stage="hermes_orchestrator",
                    detail=detail,
                )
                return
            except ConcurrencyConflictError:
                continue
            except Exception:  # noqa: BLE001 - never fail caller on non-fatal status transition
                return

    def _mark_backing_run_paused(self, run_id: str, *, reason: str) -> None:
        """Pause a RUNNING backing run when active workers are interrupted by shutdown."""
        for _ in range(2):
            try:
                snap = self.store.get_run(run_id)
            except NotFoundError:
                return
            if snap["status"] != RunStatus.RUNNING:
                return
            try:
                self.store.set_run_status(
                    run_id,
                    RunStatus.PAUSED,
                    expected_revision=int(snap["state_revision"]),
                    actor="hermes",
                    stage="hermes_orchestrator",
                    detail={"reason": _sanitize_worker_action(reason, max_chars=120)},
                )
                return
            except ConcurrencyConflictError:
                continue
            except Exception:  # noqa: BLE001 - shutdown must never raise on status persistence
                return

    def _driver_registry_for(self, run_id: str) -> DriverRegistry:
        if self._explicit_driver_registry is not None:
            return self._explicit_driver_registry
        # Pass store=None so WorkerOrchestrator owns deterministic reserve/settle
        # accounting cleanly without inner-driver self-lock on the final budget slot.
        return DriverRegistry(
            factories=default_driver_factories(
                store=None,
                run_id=None,
                provider=self._provider,
                execution_drivers=self.execution_drivers,
            )
        )

    def _resolve_driver(
        self, spec: WorkerSpec, *, run_id: str
    ) -> tuple[AgentDriver, str | None]:
        driver, resolved_model, _ = self._resolve_driver_target(spec, run_id=run_id)
        return driver, resolved_model

    def _resolve_driver_target(
        self, spec: WorkerSpec, *, run_id: str
    ) -> tuple[AgentDriver, str | None, Any]:
        from olympus.harness.driver import DriverTarget

        registry = self._driver_registry_for(run_id)
        needs_read_only = bool(spec.read_only)
        if spec.worker_role == "verifier":
            role_slot = "reviewer"
        elif spec.read_only:
            worker_slot_target = self.execution_drivers.resolve_target_for_role("worker")
            reviewer_slot_target = self.execution_drivers.resolve_target_for_role("reviewer")
            use_reviewer = (
                reviewer_slot_target.driver != "auto"
                or worker_slot_target.driver in {"auto", "antigravity", "agy"}
            )
            role_slot = "reviewer" if use_reviewer else "worker"
        else:
            role_slot = "worker"
        slot_target = self.execution_drivers.resolve_target_for_role(role_slot)
        if spec.driver and spec.driver.strip():
            raw_spec = spec.driver.strip()
            target = DriverTarget.from_spec(
                raw_spec,
                pi_provider=slot_target.effective_pi_provider(),
                thinking_level=slot_target.thinking_level,
                context_window=(
                    slot_target.context_window or self.execution_drivers.context_window
                ),
            )
        else:
            target = slot_target
            raw_spec = target.to_driver_spec()
            if needs_read_only and target.driver in {"antigravity", "agy"}:
                raw_spec = "auto"
        driver_spec = resolve_driver_spec(
            raw_spec,
            provider=self._provider,
            require_read_only=needs_read_only,
        )
        driver, model_override = registry.resolve(driver_spec)
        resolved_model = spec.model.strip() if spec.model and spec.model.strip() else model_override
        if resolved_model != target.model or driver.name != target.driver:
            target = DriverTarget(
                driver=driver.name,
                model=resolved_model,
                pi_provider=(
                    target.effective_pi_provider()
                    if driver.name == "pi" and resolved_model == target.model
                    else None
                ),
                thinking_level=target.thinking_level,
                context_window=target.context_window,
            )
        return driver, resolved_model, target

    def _emit_event(
        self,
        run_id: str,
        *,
        event_type: str,
        actor: str,
        payload: Mapping[str, Any],
    ) -> None:
        self.store.append_event(
            run_id=run_id,
            stage="hermes_orchestrator",
            event_type=event_type,
            actor=actor,
            payload=dict(payload),
        )
        if self._on_worker_event is not None:
            with suppress(Exception):
                self._on_worker_event(event_type, dict(payload))

    def _resolve_worker_nyx_with_preturn(
        self,
        spec: WorkerSpec,
        *,
        normalized_scope: Sequence[str],
        run_id: str | None = None,
        worker_id: str | None = None,
    ) -> tuple[WorkerNyxContextBundle | None, PreTurnRecallResult | None]:
        """Resolve read-only scoped lessons + pre-turn recall for non-verifier workers."""
        if spec.worker_role == "verifier":
            return None, None
        try:
            vault = NyxVault(self.holdout_vault.olympus_home)
            if vault.context_dir.is_symlink() or not vault.lessons_dir.is_dir():
                return None, None
            base_bundle: WorkerNyxContextBundle | None = None
            try:
                candidate = build_worker_nyx_context(
                    vault,
                    project_slug=self.project_slug,
                    task_prompt=spec.prompt,
                    task_title=spec.title,
                    write_scope=normalized_scope,
                    skill_refs=spec.skill_refs,
                )
                if candidate.rendered_brief:
                    base_bundle = candidate
            except (NyxMemoryError, GlobalContextError, OSError):
                base_bundle = None

            query_parts = [
                part.strip()
                for part in (spec.title, spec.prompt)
                if part and part.strip()
            ]
            combined_worker_query = "\n".join(query_parts)

            preturn_result: PreTurnRecallResult | None = None
            try:
                session_token = spec.plan_step_id or worker_id or "worker"
                preturn_result = run_preturn_recall(
                    vault,
                    query=combined_worker_query,
                    session_id=f"worker:{run_id or 'adhoc'}:{session_token}",
                    scope="worker",
                    project_slug=self.project_slug or None,
                    read_only=True,
                )
            except (NyxMemoryError, GlobalContextError, sqlite3.Error, OSError):
                preturn_result = None
        except (NyxMemoryError, GlobalContextError, OSError):
            return None, None

        base_brief = base_bundle.rendered_brief.strip() if base_bundle is not None else ""
        base_lesson_ids = list(base_bundle.lesson_ids) if base_bundle is not None else []
        base_lesson_lines = list(base_bundle.lesson_lines) if base_bundle is not None else []
        seen_ids = set(base_lesson_ids)

        extra_hits = (
            [hit for hit in preturn_result.hits if hit.entry_id not in seen_ids]
            if preturn_result is not None
            else []
        )
        if not extra_hits:
            return base_bundle, preturn_result

        remaining_chars = (
            WORKER_NYX_DEFAULT_MAX_CHARS - len(base_brief) - (2 if base_brief else 0)
        )
        if remaining_chars < 120:
            return base_bundle, preturn_result

        extra_xml, final_extra_hits, extra_truncated = render_preturn_recall_xml(
            extra_hits,
            scope="worker",
            max_chars=remaining_chars,
            per_item_max_chars=min(240, max(80, remaining_chars - 60)),
        )
        if not extra_xml or not final_extra_hits:
            return base_bundle, preturn_result

        merged_brief = f"{base_brief}\n\n{extra_xml}" if base_brief else extra_xml
        merged_ids = [*base_lesson_ids, *(hit.entry_id for hit in final_extra_hits)]
        merged_bundle = WorkerNyxContextBundle(
            project_slug=self.project_slug or "",
            lesson_ids=merged_ids,
            lesson_lines=base_lesson_lines,
            rendered_brief=merged_brief,
            total_chars=len(merged_brief),
            truncated=bool(
                (base_bundle.truncated if base_bundle is not None else False)
                or extra_truncated
            ),
        )
        return merged_bundle, preturn_result

    def _resolve_worker_nyx_context(
        self,
        spec: WorkerSpec,
        *,
        normalized_scope: Sequence[str],
    ) -> WorkerNyxContextBundle | None:
        """Resolve read-only, project-scoped coding lessons for non-verifier workers."""
        if spec.worker_role == "verifier":
            return None
        bundle, _ = self._resolve_worker_nyx_with_preturn(
            spec,
            normalized_scope=normalized_scope,
        )
        return bundle

    def _build_worker_system_prompt(
        self,
        spec: WorkerSpec,
        *,
        normalized_scope: Sequence[str],
        merged_forbidden: Sequence[str],
        loaded_skills: Sequence[tuple[str, str]],
        next_depth: int,
        worker_nyx_brief: str = "",
    ) -> str:
        lines: list[str] = [
            f"You are an isolated external worker (role={spec.worker_role}) "
            "dispatched by the Hermes project orchestrator.",
            f"{ORCHESTRATION_DEPTH_ENV}={next_depth}: do NOT spawn nested Olympus "
            "orchestrators or recursive sub-workers.",
        ]
        if spec.read_only:
            lines.append(
                "READ-ONLY MODE: inspect and report findings only using read/grep/find/ls; "
                "no bash/shell tool is available and do NOT modify any files."
            )
        elif normalized_scope:
            lines.append(
                "Allowed write_scope: "
                + ", ".join(normalized_scope)
                + (" (strict enforcement enabled)." if spec.strict_scope else " (advisory).")
            )
        if merged_forbidden:
            lines.append(
                "Forbidden paths (never read/write): " + ", ".join(merged_forbidden)
            )
        if loaded_skills:
            lines.append("\n--- Project Playbook / Skill Instructions ---")
            for display_path, content in loaded_skills:
                lines.append(f"\n### Skill: {display_path}\n{content}")
        if worker_nyx_brief.strip() and spec.worker_role != "verifier":
            lines.append(f"\n{worker_nyx_brief.strip()}")
        return "\n".join(lines)

    def update_plan(
        self,
        steps: Sequence[HermesPlanStep | Mapping[str, Any]],
        *,
        thread_id: str,
        run_id: str | None = None,
        delegation_id: str | None = None,
        summary: str | None = None,
    ) -> dict[str, Any]:
        """Record a non-blocking declarative soft plan snapshot on the backing run.

        Strictly observational (`Rail -> Fence`): never locks concurrency slots,
        never blocks `spawn_worker` or `run_independent_verification`, and can be
        called repeatedly as Hermes adapts its route mid-flight.
        """
        if self._closed:
            raise WorkerGuardrailError("WorkerOrchestrator has been shut down.")
        plan = HermesPlanPayload.model_validate({"steps": list(steps)})
        target_run_id = run_id or self._ensure_backing_run(thread_id)
        self._mark_backing_run_running(target_run_id, reason="plan_updated")
        clean_delegation_id = (
            delegation_id.strip()
            if isinstance(delegation_id, str) and delegation_id.strip()
            else None
        )
        clean_summary = (
            _sanitize_worker_action(summary, max_chars=240)
            if isinstance(summary, str) and summary.strip()
            else ""
        )
        serialized_steps = [step.model_dump(mode="json") for step in plan.steps]
        self._emit_event(
            target_run_id,
            event_type="hermes.plan_updated",
            actor="hermes",
            payload={
                "thread_id": thread_id,
                "delegation_id": clean_delegation_id,
                "steps": serialized_steps,
                "step_count": len(serialized_steps),
                "summary": clean_summary,
            },
        )
        return {
            "ok": True,
            "run_id": target_run_id,
            "step_count": len(serialized_steps),
            "step_ids": [step.id for step in plan.steps],
            "steps": serialized_steps,
            "summary": clean_summary,
        }

    def spawn_worker(
        self,
        spec: WorkerSpec,
        *,
        thread_id: str,
        run_id: str | None = None,
        delegation_id: str | None = None,
    ) -> WorkerRecord:
        """Validate guardrails, provision an isolated sandbox, and launch an external worker."""
        if self._closed:
            raise WorkerGuardrailError("WorkerOrchestrator has been shut down.")

        # 1. Recursion-depth lock (fail-closed)
        current_depth = self.config.effective_current_depth()
        if current_depth >= self.config.max_orchestration_depth:
            raise WorkerGuardrailError(
                f"Recursion depth limit reached ({ORCHESTRATION_DEPTH_ENV}={current_depth} "
                f">= max_orchestration_depth={self.config.max_orchestration_depth}). "
                "Nested worker spawning is forbidden."
            )
        next_depth = current_depth + 1

        if not self.workspace_root.is_dir():
            raise WorkerGuardrailError(
                f"Workspace root does not exist: '{self.workspace_root}'."
            )
        if (
            spec.workspace_isolation == "shared"
            and not spec.read_only
            and spec.worker_role != "ops"
        ):
            raise WorkerGuardrailError(
                "workspace_isolation='shared' is only permitted when read_only=True "
                "or worker_role='ops'; writable code workers must use 'worktree' isolation."
            )

        # 2. Validate write_scope & skill_refs deterministically
        normalized_scope = _normalize_worker_scope(
            spec.write_scope, workspace_root=self.workspace_root
        )
        try:
            loaded_skills = load_skill_ref_contents(
                spec.skill_refs,
                workspace_root=self.workspace_root,
                nyx_skills_dir=self.nyx_skills_dir,
            )
        except ValueError as exc:
            raise WorkerGuardrailError(str(exc)) from exc

        merged_forbidden = list(
            dict.fromkeys([*self.config.default_forbidden_globs, *spec.forbidden_globs])
        )
        target_run_id = run_id or self._ensure_backing_run(thread_id)
        worker_id = new_id("wrk")
        timeout_s = (
            spec.timeout_s
            if spec.timeout_s is not None
            else max(5, min(int(self.config.default_timeout_s), 3600))
        )

        # 3. Atomic concurrency, write-scope mutual exclusion, driver resolution & budget lock
        # Lock hierarchy invariant: ALWAYS acquire _promotion_lock before _lock.
        promo_guard = (
            self._promotion_lock
            if (spec.workspace_isolation == "worktree" or not spec.read_only)
            else nullcontext()
        )
        with promo_guard, self._lock:
            cap = self.config.clamped_concurrency()
            if len(self._active) >= cap:
                active_ids = sorted(self._active.keys())
                raise WorkerGuardrailError(
                    f"Max concurrent workers limit ({cap}) reached. "
                    f"Active workers: {', '.join(active_ids)}. "
                    "Call check_workers(wait=true) or cancel_worker first."
                )

            if not spec.read_only:
                for active in self._active.values():
                    if active.read_only:
                        continue
                    if (
                        not normalized_scope
                        or not active.write_scope
                        or scopes_overlap(normalized_scope, active.write_scope)
                    ):
                        scope_hint = active.write_scope or ["<workspace>"]
                        raise WorkerGuardrailError(
                            f"Concurrent write_scope conflict with active worker "
                            f"'{active.worker_id}' (scope={scope_hint}). "
                            "Assign disjoint write_scope paths or wait/promote "
                            "the active worker first."
                        )

            driver, resolved_model, resolved_target = self._resolve_driver_target(
                spec, run_id=target_run_id
            )
            self._hydrate_verification_state(thread_id)

            # Pre-flight holdout isolation & integrity check BEFORE reserving budget,
            # creating a git worktree, or writing a 'running' record (zero leak on fail-closed).
            masked_host_paths: list[str] = []
            strip_olympus_home = spec.worker_role != "verifier"
            frozen_spec: AcceptanceSpec | None = None
            pre_flight_vault_hash: str | None = None
            if spec.worker_role not in ("verifier", "ops"):
                if spec.acceptance_spec_hash:
                    frozen_spec = self._resolve_acceptance_spec(
                        thread_id, spec.acceptance_spec_hash
                    )
                if self.config.enable_holdout_isolation and self.holdout_vault.root.is_dir():
                    try:
                        pre_flight_vault_hash = self.holdout_vault.snapshot_integrity_hash()
                        active_spec = frozen_spec or self._thread_specs.get(thread_id)
                        tier: VerificationRiskTier = (
                            active_spec.risk_tier if active_spec is not None else "standard"
                        )
                        card = self.holdout_vault.load_launch_card()
                        require_os_full = (
                            card.require_os_holdout_isolation_for_full
                            if card is not None
                            else True
                        )
                        iso_plan = build_holdout_isolation_plan(
                            self.holdout_vault.root,
                            risk_tier=tier,
                            require_os_isolation_for_full=require_os_full,
                            bwrap_bin_override=self.config.bwrap_bin_override,
                            use_probe=self.config.use_bwrap_probe,
                        )
                        masked_host_paths = list(iso_plan.masked_paths)
                    except (HoldoutIsolationError, HoldoutIntegrityError) as exc:
                        raise WorkerGuardrailError(str(exc)) from exc

            worker_actor = f"hermes_worker:{spec.worker_role}:{worker_id}"
            try:
                self.store.reserve_llm_call(
                    target_run_id,
                    actor=worker_actor,
                    purpose=f"spawn_worker:{worker_id}",
                )
            except ValueError as exc:
                raise WorkerGuardrailError(
                    f"Monotonic budget exhausted for orchestration run '{target_run_id}': {exc}"
                ) from exc

            # Provision sandbox inside try/except so budget reservation is never leaked.
            try:
                if spec.workspace_isolation == "worktree":
                    sandbox = create_sandbox(
                        self.workspace_root,
                        label=worker_id,
                        reuse=False,
                        sandbox_root=self._sandbox_root(),
                        base_ref=spec.base_ref,
                    )
                    if spec.base_ref is None:
                        sync_workspace_dirty_state_to_sandbox(sandbox)
                    baseline = snapshot_sandbox_state(sandbox)
                    save_sandbox_baseline(sandbox, baseline)
                else:
                    sandbox = SandboxHandle(
                        repo_root=self.workspace_root,
                        workspace_path=self.workspace_root,
                        base_commit=None,
                        is_git_worktree=is_git_repo(self.workspace_root),
                        reused=True,
                    )
                    baseline = snapshot_sandbox_state(sandbox)
            except Exception:
                self.store.settle_llm_call(
                    target_run_id,
                    actor=worker_actor,
                    cancelled=True,
                )
                raise

            eff_strict_spawn = (
                True
                if spec.read_only
                else (
                    False
                    if spec.worker_role == "ops"
                    else (spec.strict_scope if normalized_scope else False)
                )
            )
            clean_delegation_id = (
                delegation_id.strip()
                if isinstance(delegation_id, str) and delegation_id.strip()
                else None
            )
            if not spec.read_only:
                self._thread_last_passed_receipts.pop(thread_id, None)
            record = WorkerRecord(
                worker_id=worker_id,
                thread_id=thread_id,
                run_id=target_run_id,
                delegation_id=clean_delegation_id,
                title=spec.title,
                worker_role=spec.worker_role,
                status="running",
                workspace_isolation=spec.workspace_isolation,
                read_only=spec.read_only,
                driver_name=driver.name,
                model=resolved_model,
                worktree_path=str(sandbox.workspace_path),
                base_commit=sandbox.base_commit,
                write_scope=normalized_scope,
                forbidden_globs=merged_forbidden,
                strict_scope=eff_strict_spawn,
                skill_refs=list(spec.skill_refs),
                depth=next_depth,
                timeout_s=timeout_s,
                task_prompt=_sanitize_worker_action(spec.prompt, max_chars=2_000),
                last_activity_at=utc_now(),
                acceptance_spec_hash=spec.acceptance_spec_hash,
                verification_round=spec.verification_round,
                plan_step_id=spec.plan_step_id,
            )
            self.store.create_hermes_worker(record)
            self._mark_backing_run_running(
                target_run_id,
                worker_id=worker_id,
                worker_role=spec.worker_role,
            )
            worker_nyx_bundle: WorkerNyxContextBundle | None = None
            worker_preturn_result: PreTurnRecallResult | None = None
            if spec.worker_role != "verifier":
                worker_nyx_bundle, worker_preturn_result = (
                    self._resolve_worker_nyx_with_preturn(
                        spec,
                        normalized_scope=normalized_scope,
                        run_id=target_run_id,
                        worker_id=worker_id,
                    )
                )
                if worker_preturn_result is not None:
                    self._emit_event(
                        target_run_id,
                        event_type="nyx_preturn_recall",
                        actor=f"worker:{spec.worker_role}",
                        payload={
                            **worker_preturn_result.to_event_payload(),
                            "worker_id": worker_id,
                            "worker_role": spec.worker_role,
                        },
                    )
            self._emit_event(
                target_run_id,
                event_type="hermes.worker_spawned",
                actor="hermes",
                payload={
                    "worker_id": worker_id,
                    "thread_id": thread_id,
                    "title": spec.title,
                    "worker_role": spec.worker_role,
                    "driver_name": driver.name,
                    "model": resolved_model,
                    "workspace_isolation": spec.workspace_isolation,
                    "read_only": spec.read_only,
                    "write_scope": normalized_scope,
                    "depth": next_depth,
                    "plan_step_id": spec.plan_step_id,
                    "nyx_worker_lesson_ids": (
                        list(worker_nyx_bundle.lesson_ids)
                        if worker_nyx_bundle is not None
                        else []
                    ),
                    "nyx_worker_context_chars": (
                        worker_nyx_bundle.total_chars
                        if worker_nyx_bundle is not None
                        else 0
                    ),
                },
            )

            live = _LiveWorker(
                worker_id=worker_id,
                thread_id=thread_id,
                run_id=target_run_id,
                read_only=spec.read_only,
                write_scope=normalized_scope,
                sandbox=sandbox,
                baseline=baseline,
            )
            timer = threading.Timer(
                float(timeout_s),
                self._on_worker_timeout,
                args=(worker_id, timeout_s),
            )
            timer.daemon = True
            live.timer = timer
            self._active[worker_id] = live

            system_prompt = self._build_worker_system_prompt(
                spec,
                normalized_scope=normalized_scope,
                merged_forbidden=merged_forbidden,
                loaded_skills=loaded_skills,
                next_depth=next_depth,
                worker_nyx_brief=(
                    worker_nyx_bundle.rendered_brief
                    if worker_nyx_bundle is not None
                    else ""
                ),
            )
            if spec.worker_role not in ("verifier", "ops"):
                if frozen_spec is not None:
                    criteria_lines = "\n".join(
                        f"- [{c.criterion_id}] {c.title}: {c.description}"
                        for c in frozen_spec.criteria
                    )
                    system_prompt += (
                        "\n\n--- Frozen Acceptance Spec (Read-Only) ---\n"
                        f"spec_hash={frozen_spec.content_hash} "
                        f"risk_tier={frozen_spec.risk_tier}\n"
                        f"{criteria_lines}"
                    )
                if pre_flight_vault_hash is not None:
                    self._worker_vault_baselines[worker_id] = pre_flight_vault_hash
                    self._emit_event(
                        target_run_id,
                        event_type="hermes.worker_vault_baseline",
                        actor="hermes",
                        payload={
                            "worker_id": worker_id,
                            "thread_id": thread_id,
                            "vault_manifest_hash": pre_flight_vault_hash,
                        },
                    )

            trace_dir = self._artifacts_dir(worker_id)
            trace_dir.mkdir(parents=True, exist_ok=True)
            turn_request = DriverTurnRequest(
                workspace_path=sandbox.workspace_path,
                env_root=sandbox.workspace_path,
                system_prompt=system_prompt,
                user_prompt=spec.prompt,
                actor=worker_actor,
                task_id=worker_id,
                read_only=spec.read_only,
                strict_scope=eff_strict_spawn,
                write_scope=normalized_scope,
                forbidden_globs=merged_forbidden,
                max_steps=spec.max_steps,
                timeout_seconds=float(timeout_s) if timeout_s else None,
                trace_path=trace_dir / "trace.jsonl",
                model=resolved_model,
                pi_provider=resolved_target.effective_pi_provider(),
                thinking_level=resolved_target.thinking_level,
                context_window=(
                    resolved_target.context_window or self.execution_drivers.context_window
                ),
                masked_host_paths=masked_host_paths,
                strip_olympus_home=strip_olympus_home,
                isolation_profile="hermetic",
            )

            live.future = self._pool.submit(
                self._run_worker_background,
                live,
                driver,
                turn_request,
            )
            timer.start()
            return record

    def _on_worker_timeout(self, worker_id: str, timeout_s: int) -> None:
        handle_to_cancel: ActiveTurnHandle | None = None
        reason = f"Worker exceeded wall-clock timeout ({timeout_s}s)"
        with self._lock:
            live = self._active.get(worker_id)
            if live is None:
                return
            live.timed_out = True
            live.cancel_reason = reason
            handle_to_cancel = live.handle
        if handle_to_cancel is not None:
            with suppress(Exception):
                handle_to_cancel.cancel(reason=reason)

    def _run_worker_background(
        self,
        live: _LiveWorker,
        driver: AgentDriver,
        request: DriverTurnRequest,
    ) -> None:
        outcome: TurnOutcome | None = None
        error_msg = ""

        def _on_handle(handle: ActiveTurnHandle) -> None:
            should_cancel = False
            reason = ""
            with self._lock:
                live.handle = handle
                if live.cancel_requested or live.timed_out:
                    should_cancel = True
                    reason = live.cancel_reason or "cancelled"
            if should_cancel:
                with suppress(Exception):
                    handle.cancel(reason=reason)

        live_steps = 0
        tool_starts = 0
        text_buffer = ""
        last_action_text = ""
        last_flush_mono = 0.0
        last_flushed_action = ""
        last_flushed_steps = 0
        activity_lock = threading.Lock()
        flush_interval_s = max(0.0, float(self.config.activity_flush_interval_s))
        structural_min_interval_s = min(0.25, flush_interval_s)

        def _on_event(kind: str, payload: dict[str, Any]) -> None:
            nonlocal live_steps, tool_starts, text_buffer, last_action_text
            nonlocal last_flush_mono, last_flushed_action, last_flushed_steps
            now_mono = time.monotonic()
            should_flush = False
            steps_to_write = 0
            action_to_write: str | None = None
            with activity_lock:
                if kind == "text_delta":
                    raw_step = payload.get("step")
                    step_hint = raw_step if type(raw_step) is int and raw_step > 0 else None
                    is_structural = False
                    raw_text = payload.get("text")
                    if isinstance(raw_text, str):
                        if payload.get("replace") is True:
                            text_buffer = raw_text[-_TEXT_DELTA_BUFFER_CHARS:]
                        else:
                            text_buffer = (text_buffer + raw_text)[-_TEXT_DELTA_BUFFER_CHARS:]
                        action = _extract_last_action_line(text_buffer)
                    else:
                        action = None
                else:
                    action, step_hint, is_structural = _summarize_worker_activity(kind, payload)
                    if is_structural:
                        text_buffer = ""
                if step_hint is not None:
                    live_steps = max(live_steps, step_hint)
                if kind == "agent.tool_started":
                    tool_starts += 1
                    live_steps = max(live_steps, tool_starts)
                elif kind == "llm" and live_steps == 0:
                    live_steps = 1
                if action and (kind != "llm" or not last_action_text):
                    # Keep specific tool actions over generic model heartbeat text.
                    last_action_text = action
                elapsed = now_mono - last_flush_mono
                changed = (
                    live_steps != last_flushed_steps
                    or (last_action_text != last_flushed_action and bool(last_action_text))
                )
                should_flush = (
                    last_flush_mono == 0.0
                    or (is_structural and (changed or elapsed >= structural_min_interval_s))
                    or (
                        elapsed >= flush_interval_s
                        and (changed or action is not None or kind == "llm")
                    )
                )
                if should_flush:
                    last_flush_mono = now_mono
                    last_flushed_steps = live_steps
                    last_flushed_action = last_action_text
                    steps_to_write = live_steps
                    action_to_write = last_action_text or None
            if should_flush:
                with suppress(Exception):
                    self.store.touch_hermes_worker_activity(
                        live.worker_id,
                        steps_taken=steps_to_write,
                        last_action=action_to_write,
                        last_activity_at=utc_now(),
                    )

        try:
            outcome = driver.run_turn(request, on_event=_on_event, on_handle=_on_handle)
        except Exception as exc:  # noqa: BLE001 - capture worker failures deterministically
            error_msg = f"{type(exc).__name__}: {exc}"
        finally:
            if live.timer is not None:
                live.timer.cancel()

        with self._lock:
            was_timed_out = live.timed_out
            was_cancelled = live.cancel_requested
            cancel_reason = live.cancel_reason

        status: WorkerStatus
        if was_timed_out:
            status = "timed_out"
            error_msg = cancel_reason or error_msg or "timed out"
        elif was_cancelled:
            status = "cancelled"
            error_msg = cancel_reason or error_msg or "cancelled"
        elif error_msg:
            status = "failed"
        elif outcome is not None and outcome.completed:
            status = "completed"
        else:
            status = "failed"
            if outcome is not None and not error_msg:
                error_msg = f"Driver stopped without completion (stop_reason={outcome.stop_reason})"

        # Immediate post-flight holdout vault tamper check for non-verifier workers.
        expected_vault_hash = self._worker_vault_baselines.get(live.worker_id)
        if expected_vault_hash is not None and status == "completed":
            intact, integrity_detail = self.holdout_vault.verify_integrity(expected_vault_hash)
            if not intact:
                status = "failed"
                error_msg = integrity_detail

        # Inspect sandbox changes and write diff artifact if any.
        changed_files: list[str] = []
        diff_stat = "0 files changed"
        diff_patch_path: str | None = None
        if status in ("completed", "failed"):
            try:
                changed_files = collect_sandbox_changes(live.sandbox, live.baseline)
                if changed_files:
                    diff_text = capture_sandbox_diff(live.sandbox, live.baseline)
                    diff_stat = _build_diff_stat(changed_files, diff_text)
                    patch_file = self._artifacts_dir(live.worker_id) / "diff.patch"
                    patch_file.parent.mkdir(parents=True, exist_ok=True)
                    patch_file.write_text(diff_text, encoding="utf-8")
                    diff_patch_path = str(patch_file)
            except Exception as exc:  # noqa: BLE001
                if not error_msg:
                    error_msg = f"Failed to collect sandbox diff: {exc}"

        # Settle monotonic budget ledger per unique worker actor so parallel workers
        # never race or drop accounting, while still avoiding double-counting if an
        # injected custom driver explicitly settled under this worker's actor.
        in_tok = outcome.total_input_tokens if outcome is not None else 0
        out_tok = outcome.total_output_tokens if outcome is not None else 0
        cache_r = outcome.total_cache_read_tokens if outcome is not None else 0
        cache_w = outcome.total_cache_write_tokens if outcome is not None else 0
        reasoning_t = outcome.total_reasoning_tokens if outcome is not None else 0
        with activity_lock:
            observed_live_steps = live_steps
            observed_last_action = last_action_text
        steps_taken = max(
            outcome.steps_taken if outcome is not None else 0,
            observed_live_steps,
        )
        driver_already_settled = False
        with suppress(Exception):
            driver_already_settled = any(
                evt.actor == request.actor and evt.event_type == "budget.settled"
                for evt in self.store.list_events(live.run_id)
            )
        cancelled_before_tokens = status == "cancelled" and in_tok == 0 and out_tok == 0
        with suppress(Exception):
            if driver_already_settled or cancelled_before_tokens:
                self.store.settle_llm_call(
                    live.run_id,
                    actor=request.actor,
                    cancelled=True,
                )
            else:
                self.store.settle_llm_call(
                    live.run_id,
                    actor=request.actor,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cache_read_tokens=cache_r,
                    cache_write_tokens=cache_w,
                    reasoning_tokens=reasoning_t,
                    cancelled=False,
                )

        existing = self.store.get_hermes_worker(live.worker_id)
        finished_now = utc_now()
        if existing is not None:
            updated = existing.model_copy(
                update={
                    "status": status,
                    "steps_taken": steps_taken,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "changed_files": changed_files,
                    "diff_stat": diff_stat,
                    "diff_patch_path": diff_patch_path,
                    "final_summary": _truncate_summary(
                        outcome.final_content if outcome is not None else ""
                    ),
                    "error_message": error_msg,
                    "last_action": observed_last_action or existing.last_action,
                    "last_activity_at": finished_now,
                    "finished_at": finished_now,
                }
            )
            self.store.update_hermes_worker(updated)

        self._emit_event(
            live.run_id,
            event_type=f"hermes.worker_{status}",
            actor=request.actor,
            payload={
                "worker_id": live.worker_id,
                "thread_id": live.thread_id,
                "worker_role": existing.worker_role if existing is not None else "",
                "title": existing.title if existing is not None else "",
                "status": status,
                "steps_taken": steps_taken,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "changed_files": changed_files,
                "diff_stat": diff_stat,
                "error_message": error_msg,
            },
        )

        with self._lock:
            self._active.pop(live.worker_id, None)
            if status == "cancelled" and self.config.cleanup_sandbox_on_cancel:
                if live.sandbox.workspace_path.resolve() != self.workspace_root:
                    remove_sandbox(live.sandbox)
            else:
                self._retained[live.worker_id] = (live.sandbox, live.baseline)
            self._cond.notify_all()

    def check_workers(
        self,
        *,
        thread_id: str,
        worker_ids: Sequence[str] | None = None,
        wait: bool = False,
        wait_for: str = "any",
        wait_timeout_s: float | None = None,
    ) -> list[WorkerRecord]:
        """Inspect worker states, optionally blocking until any or all target workers finish."""
        target_ids = [wid.strip() for wid in (worker_ids or ()) if wid.strip()]
        if wait:
            cap_wait = min(
                float(wait_timeout_s) if wait_timeout_s is not None else self.config.max_wait_s,
                self.config.max_wait_s,
            )
            deadline = time.monotonic() + max(0.0, cap_wait)
            with self._lock:
                watched = (
                    [wid for wid in target_ids if wid in self._active]
                    if target_ids
                    else [
                        wid
                        for wid, item in self._active.items()
                        if item.thread_id == thread_id
                    ]
                )
                while watched:
                    still_active = [wid for wid in watched if wid in self._active]
                    if wait_for == "any" and len(still_active) < len(watched):
                        break
                    if not still_active:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(timeout=remaining)

        if target_ids:
            records: list[WorkerRecord] = []
            for wid in target_ids:
                rec = self.store.get_hermes_worker(wid)
                if rec is not None and rec.thread_id == thread_id:
                    records.append(rec)
            return records
        return self.store.list_hermes_workers(thread_id=thread_id, limit=50)

    def cancel_worker(
        self,
        worker_id: str,
        *,
        thread_id: str | None = None,
        reason: str = "Cancelled by Hermes orchestrator",
        wait_s: float = 2.0,
    ) -> WorkerRecord:
        """Cancel a running worker, terminate its external driver handle, and free its slot."""
        record = self.store.get_hermes_worker(worker_id)
        if record is None or (thread_id is not None and record.thread_id != thread_id):
            raise WorkerGuardrailError(f"Worker '{worker_id}' not found.")
        if record.status in _TERMINAL_STATUSES:
            return record

        handle_to_cancel: ActiveTurnHandle | None = None
        with self._lock:
            live = self._active.get(worker_id)
            if live is not None:
                live.cancel_requested = True
                live.cancel_reason = reason
                if live.timer is not None:
                    live.timer.cancel()
                handle_to_cancel = live.handle

        if handle_to_cancel is not None:
            with suppress(Exception):
                handle_to_cancel.cancel(reason=reason)

        # Wait briefly for background thread to persist terminal state.
        deadline = time.monotonic() + max(0.0, wait_s)
        with self._lock:
            while worker_id in self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)

        refreshed = self.store.get_hermes_worker(worker_id)
        if refreshed is not None and refreshed.status in _TERMINAL_STATUSES:
            return refreshed

        # If worker driver did not exit synchronously, mark cancelled in store right away
        # and evict from _active so concurrency & write_scope slots are immediately freed.
        forced = (refreshed or record).model_copy(
            update={
                "status": "cancelled",
                "error_message": reason,
                "finished_at": utc_now(),
            }
        )
        updated = self.store.update_hermes_worker(forced)
        with self._lock:
            self._active.pop(worker_id, None)
            self._cond.notify_all()
        return updated

    def cancel_all_active(
        self,
        *,
        thread_id: str | None = None,
        reason: str = "Cancelled before escalating to user",
    ) -> list[str]:
        """Cancel all active workers (optionally scoped to one thread)."""
        with self._lock:
            target_ids = [
                wid
                for wid, live in self._active.items()
                if thread_id is None or live.thread_id == thread_id
            ]
        cancelled: list[str] = []
        for wid in target_ids:
            self.cancel_worker(wid, thread_id=thread_id, reason=reason, wait_s=1.0)
            cancelled.append(wid)
        return cancelled

    def _resolve_sandbox_and_baseline(
        self, record: WorkerRecord
    ) -> tuple[SandboxHandle, SandboxBaseline]:
        with self._lock:
            cached = self._retained.get(record.worker_id)
        if cached is not None:
            return cached
        if not record.worktree_path:
            raise WorkerGuardrailError(
                f"Worker '{record.worker_id}' has no recorded worktree_path."
            )
        ws_path = Path(record.worktree_path)
        if not ws_path.is_dir():
            raise WorkerGuardrailError(
                f"Worker '{record.worker_id}' sandbox directory is missing: '{ws_path}'."
            )
        handle = SandboxHandle(
            repo_root=self.workspace_root,
            workspace_path=ws_path,
            base_commit=record.base_commit,
            is_git_worktree=record.workspace_isolation == "worktree" and is_git_repo(ws_path),
            reused=True,
        )
        baseline = load_sandbox_baseline(handle)
        if baseline is None:
            raise WorkerGuardrailError(
                f"Worker '{record.worker_id}' baseline snapshot is missing; cannot safely promote."
            )
        return handle, baseline

    def promote_worker_changes(
        self,
        worker_id: str,
        *,
        thread_id: str | None = None,
        allowed_write_scope: Sequence[str] | None = None,
        forbidden_globs: Sequence[str] | None = None,
        strict_scope: bool | None = None,
        dry_run: bool = False,
    ) -> PromotionReceipt:
        """Run DiffGate + baseline conflict check + atomic promotion for a completed worker."""
        with self._promotion_lock:
            record = self.store.get_hermes_worker(worker_id)
            if record is None or (thread_id is not None and record.thread_id != thread_id):
                raise WorkerGuardrailError(f"Worker '{worker_id}' not found.")
            if record.status != "completed":
                raise WorkerGuardrailError(
                    f"Cannot promote worker '{worker_id}' with status '{record.status}'; "
                    "worker must be 'completed'."
                )
            if record.promoted and not dry_run and record.promotion_receipt is not None:
                return record.promotion_receipt
            if record.workspace_isolation == "shared":
                return PromotionReceipt(
                    worker_id=worker_id,
                    promoted=False,
                    dry_run=dry_run,
                    base_commit=record.base_commit,
                    diff_gate_passed=True,
                    rejection_reason=(
                        "Shared read-only worker has no isolated worktree edits to promote."
                    ),
                    acceptance_spec_hash=record.acceptance_spec_hash,
                    verification_round=record.verification_round,
                )

            sandbox, baseline = self._resolve_sandbox_and_baseline(record)
            eff_scope = (
                _normalize_worker_scope(
                    allowed_write_scope, workspace_root=self.workspace_root
                )
                if allowed_write_scope is not None
                else list(record.write_scope)
            )
            eff_forbidden = list(
                dict.fromkeys(
                    [
                        *self.config.default_forbidden_globs,
                        *record.forbidden_globs,
                        *(forbidden_globs or ()),
                    ]
                )
            )
            if record.strict_scope and strict_scope is False:
                raise WorkerGuardrailError(
                    "Cannot relax strict_scope from True to False during promotion."
                )
            if record.strict_scope and record.write_scope and allowed_write_scope is not None:
                bound_policy = WorkspacePolicy(allowed_write_scope=list(record.write_scope))
                widened = [
                    entry
                    for entry in eff_scope
                    if not bound_policy.allows_relative_path(entry)
                ]
                if widened or not eff_scope:
                    raise WorkerGuardrailError(
                        "Cannot widen allowed_write_scope beyond worker's original "
                        f"write_scope ({record.write_scope}) during promotion: {widened}."
                    )
            if record.read_only:
                eff_scope = []
                eff_strict = True
            elif allowed_write_scope is not None:
                eff_strict = True if strict_scope is None else strict_scope
            else:
                eff_strict = (
                    (record.strict_scope if eff_scope else False)
                    if strict_scope is None
                    else strict_scope
                )

            # Stage 0: Verify out-of-repo holdout vault was not tampered with during builder turn.
            self._hydrate_verification_state(record.thread_id)
            if self.holdout_vault.root.is_dir():
                with suppress(HoldoutIntegrityError):
                    self.holdout_vault.snapshot_integrity_hash()
            expected_vault_hash = self._worker_vault_baselines.get(worker_id)
            if expected_vault_hash is not None:
                intact, integrity_detail = self.holdout_vault.verify_integrity(expected_vault_hash)
                if not intact:
                    receipt = PromotionReceipt(
                        worker_id=worker_id,
                        promoted=False,
                        dry_run=dry_run,
                        base_commit=record.base_commit,
                        diff_patch_path=record.diff_patch_path,
                        diff_stat=record.diff_stat,
                        diff_gate_passed=False,
                        rejection_reason=integrity_detail,
                        remediation_hint=(
                            "Out-of-repo holdout vault integrity check failed. "
                            "Do NOT promote changes; inspect tampering and restore holdout vault."
                        ),
                        acceptance_spec_hash=record.acceptance_spec_hash,
                        verification_round=record.verification_round,
                    )
                    self._emit_event(
                        record.run_id,
                        event_type="hermes.worker_promotion_rejected",
                        actor="hermes",
                        payload={
                            "worker_id": worker_id,
                            "reason": receipt.rejection_reason,
                            "changed_files": [],
                        },
                    )
                    return receipt

            # Stage 1: Deterministic DiffGate scope verification (including symlink escape check)
            forbidden_abs = (
                collect_mask_targets(self.holdout_vault.root)
                if self.holdout_vault.root.is_dir()
                else ()
            )
            gate = run_diff_gate(
                sandbox,
                baseline,
                allowed_write_scope=eff_scope,
                forbidden_globs=eff_forbidden,
                strict_scope=eff_strict,
                forbidden_abs_paths=forbidden_abs,
                check_escaping_symlinks=True,
            )
            if gate.rejected:
                receipt = PromotionReceipt(
                    worker_id=worker_id,
                    promoted=False,
                    dry_run=dry_run,
                    base_commit=record.base_commit,
                    changed_files=list(gate.changed_paths),
                    diff_patch_path=record.diff_patch_path,
                    diff_stat=record.diff_stat,
                    diff_gate_passed=False,
                    rejection_reason=gate.rejection_message(),
                    remediation_hint=(
                        "DiffGate rejected out-of-scope or forbidden file changes. "
                        "Re-spawn a worker restricted strictly to allowed_write_scope "
                        f"({eff_scope or ['<none>']}) or escalate scope expansion to user."
                    ),
                    acceptance_spec_hash=record.acceptance_spec_hash,
                    verification_round=record.verification_round,
                )
                self._emit_event(
                    record.run_id,
                    event_type="hermes.worker_promotion_rejected",
                    actor="hermes",
                    payload={
                        "worker_id": worker_id,
                        "reason": receipt.rejection_reason,
                        "changed_files": receipt.changed_files,
                    },
                )
                return receipt

            # Stage 2: Baseline conflict check + atomic promotion with rollback
            promo = promote_sandbox_changes(
                sandbox,
                baseline,
                changed_paths=gate.changed_paths,
                target_root=self.workspace_root,
                forbidden_write_scope=eff_forbidden,
                dry_run=dry_run,
            )
            if promo.conflict_paths:
                receipt = PromotionReceipt(
                    worker_id=worker_id,
                    promoted=False,
                    dry_run=dry_run,
                    base_commit=record.base_commit,
                    changed_files=list(gate.changed_paths),
                    diff_patch_path=record.diff_patch_path,
                    diff_stat=record.diff_stat,
                    diff_gate_passed=True,
                    conflict_paths=list(promo.conflict_paths),
                    rejection_reason=promo.error_message,
                    remediation_hint=(
                        "Target workspace changed since this worker's baseline on "
                        f"{list(promo.conflict_paths)}. Re-spawn the worker against the "
                        "latest workspace state or escalate the conflict to the user."
                    ),
                    acceptance_spec_hash=record.acceptance_spec_hash,
                    verification_round=record.verification_round,
                )
                self._emit_event(
                    record.run_id,
                    event_type="hermes.worker_promotion_rejected",
                    actor="hermes",
                    payload={
                        "worker_id": worker_id,
                        "reason": receipt.rejection_reason,
                        "conflict_paths": receipt.conflict_paths,
                    },
                )
                return receipt

            receipt = PromotionReceipt(
                worker_id=worker_id,
                promoted=promo.promoted,
                dry_run=dry_run,
                base_commit=record.base_commit,
                promoted_paths=list(promo.promoted_paths),
                deleted_paths=list(promo.deleted_paths),
                changed_files=list(gate.changed_paths),
                diff_patch_path=record.diff_patch_path,
                diff_stat=record.diff_stat,
                diff_gate_passed=True,
                acceptance_spec_hash=record.acceptance_spec_hash,
                verification_round=record.verification_round,
            )

            if not dry_run:
                updated = record.model_copy(
                    update={
                        "promoted": True,
                        "promotion_receipt": receipt,
                    }
                )
                self.store.update_hermes_worker(updated)
                self._emit_event(
                    record.run_id,
                    event_type="hermes.worker_promoted",
                    actor="hermes",
                    payload={
                        "worker_id": worker_id,
                        "promoted_paths": receipt.promoted_paths,
                        "deleted_paths": receipt.deleted_paths,
                        "diff_stat": receipt.diff_stat,
                    },
                )
                if (
                    self.config.cleanup_sandbox_on_promote
                    and sandbox.workspace_path.resolve() != self.workspace_root
                ):
                    remove_sandbox(sandbox)
                    with self._lock:
                        self._retained.pop(worker_id, None)

            return receipt

    def _branch_worktree_path(self, branch_name: str) -> Path:
        """Return deterministic isolated worktree path under ``state_dir/pr_sandboxes``."""
        try:
            safe_ref = _validate_safe_ref(branch_name, field_name="branch_name")
        except GitHubActionGuardError as exc:
            raise WorkerGuardrailError(str(exc)) from exc
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", safe_ref).strip("-.")
        if not slug:
            slug = "branch"
        slug = slug[:48]
        digest = hashlib.sha256(safe_ref.encode("utf-8")).hexdigest()[:10]
        return (self.state_dir / "pr_sandboxes" / f"{slug}-{digest}").resolve()

    def _resolve_existing_branch_worktree(self, branch_name: str) -> Path:
        """Resolve an existing isolated PR branch worktree or fail closed."""
        wt = self._branch_worktree_path(branch_name)
        if not wt.is_dir() or not is_git_repo(wt):
            raise WorkerGuardrailError(
                f"Isolated branch worktree for '{branch_name}' does not exist at '{wt}'. "
                "Call deliver_worker_branch first."
            )
        return wt

    @staticmethod
    def _run_git_cmd(
        args: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        timeout: float = 60.0,
    ) -> subprocess.CompletedProcess[str]:
        run_env = dict(os.environ if env is None else env)
        run_env.setdefault("GIT_TERMINAL_PROMPT", "0")
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=run_env,
            check=False,
        )

    def _resolve_branch_diff_context(self, branch_wt: Path) -> tuple[str, list[str]]:
        """Resolve merge-base audit ref and changed file list for an isolated branch worktree."""
        _, _, detected_default, _, _, _, _, _ = self._github_service._inspect_local_git(branch_wt)
        candidates: list[str] = []
        if detected_default:
            candidates.extend([f"origin/{detected_default}", detected_default])
        for fallback in ("origin/main", "main", "origin/master", "master"):
            if fallback not in candidates:
                candidates.append(fallback)

        audit_base_ref = "HEAD"
        for cand in candidates:
            mb = self._run_git_cmd(["merge-base", "HEAD", cand], cwd=branch_wt)
            if mb.returncode == 0 and mb.stdout.strip():
                audit_base_ref = mb.stdout.strip()
                break

        changed: list[str] = []
        seen: set[str] = set()
        diff_res = self._run_git_cmd(["diff", "--name-only", audit_base_ref], cwd=branch_wt)
        if diff_res.returncode == 0:
            for line in diff_res.stdout.splitlines():
                rel = line.strip()
                if rel and rel not in seen:
                    seen.add(rel)
                    changed.append(rel)
        untracked_res = self._run_git_cmd(
            ["ls-files", "--others", "--exclude-standard"], cwd=branch_wt
        )
        if untracked_res.returncode == 0:
            for line in untracked_res.stdout.splitlines():
                rel = line.strip()
                if rel and rel not in seen:
                    seen.add(rel)
                    changed.append(rel)
        return audit_base_ref, changed

    def _git_dirty_paths(self, repo_path: Path) -> list[str]:
        """Return modified, added, deleted, and untracked repo-relative paths."""
        res = self._run_git_cmd(["status", "--porcelain", "-uall"], cwd=repo_path)
        if res.returncode != 0:
            return []
        paths: list[str] = []
        seen: set[str] = set()
        for raw_line in res.stdout.splitlines():
            if len(raw_line) < 4:
                continue
            entry = raw_line[3:].strip()
            if " -> " in entry:
                old_p, new_p = entry.split(" -> ", 1)
                for candidate in (old_p.strip().strip('"'), new_p.strip().strip('"')):
                    if candidate and candidate not in seen:
                        seen.add(candidate)
                        paths.append(candidate)
            else:
                cleaned = entry.strip('"')
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    paths.append(cleaned)
        return paths

    def _holdout_forbidden_abs_paths(self) -> tuple[str, ...]:
        """Return absolute holdout vault paths that symlinks must never target."""
        if self.holdout_vault.root.is_dir():
            return collect_mask_targets(self.holdout_vault.root)
        resolved = str(self.holdout_vault.root.expanduser().resolve())
        lexical = str(self.holdout_vault.root.expanduser())
        return (resolved,) if lexical == resolved else (resolved, lexical)

    @staticmethod
    def _is_pr_remediation_stop_loss_locked(state: _PrRemediationState) -> bool:
        """Return True once remediation rounds are exhausted without a ``passed`` verdict."""
        return (
            len(state.remediated_shas) >= MAX_PR_REMEDIATION_ROUNDS
            and state.last_status != "passed"
        )

    def _assert_branch_worktree_symlinks_clean(
        self,
        branch_wt: Path,
        *,
        extra_paths: Sequence[str] = (),
    ) -> None:
        """Fail closed if any changed, untracked, or tracked symlink escapes ``branch_wt``."""
        candidates: list[str] = []
        seen: set[str] = set()

        def _add(paths: Sequence[str]) -> None:
            for item in paths:
                if item and item not in seen:
                    seen.add(item)
                    candidates.append(item)

        _add(extra_paths)
        _, branch_changed = self._resolve_branch_diff_context(branch_wt)
        _add(branch_changed)
        _add(self._git_dirty_paths(branch_wt))

        ls_res = self._run_git_cmd(
            ["-c", "core.quotepath=false", "ls-files", "-s"],
            cwd=branch_wt,
        )
        if ls_res.returncode == 0:
            for raw_line in ls_res.stdout.splitlines():
                if not raw_line.startswith("120000 ") or "\t" not in raw_line:
                    continue
                _, rel_path = raw_line.split("\t", 1)
                if rel_path and rel_path not in seen:
                    seen.add(rel_path)
                    candidates.append(rel_path)

        if not candidates:
            return
        symlink_violations = detect_escaping_symlinks(
            branch_wt,
            candidates,
            forbidden_abs_paths=self._holdout_forbidden_abs_paths(),
        )
        if symlink_violations:
            offending = ", ".join(
                f"{v.path} -> {v.matched_pattern}" for v in symlink_violations
            )
            raise WorkerGuardrailError(
                "Refusing operation on branch worktree with escaping/holdout-targeting "
                f"symlink(s): {offending}"
            )

    def _assert_committed_symlinks_clean(
        self,
        repo_path: Path,
        commit_sha: str,
        symlink_entries: Sequence[tuple[str, str]],
        *,
        workspace_roots: Sequence[Path],
        forbidden_abs_paths: Sequence[str],
    ) -> None:
        """Reject any committed git symlink blob escaping workspace roots or targeting vault."""
        if not symlink_entries:
            return
        resolved_roots = [root.resolve() for root in workspace_roots]
        masked_resolved = [Path(p).expanduser().resolve() for p in forbidden_abs_paths if p]
        offending: list[str] = []

        for rel_path, blob_sha in symlink_entries:
            blob_res = self._run_git_cmd(["cat-file", "-p", blob_sha], cwd=repo_path)
            if blob_res.returncode != 0:
                raise WorkerGuardrailError(
                    f"Failed to inspect committed symlink '{rel_path}' in commit "
                    f"{commit_sha[:12]}: {(blob_res.stderr or blob_res.stdout).strip()[:200]}"
                )
            raw_target = blob_res.stdout
            for ws_root, ws_resolved in zip(workspace_roots, resolved_roots, strict=True):
                candidate = ws_root / rel_path
                try:
                    target_path = Path(raw_target)
                    if not target_path.is_absolute():
                        target_path = candidate.parent / target_path
                    resolved_target = target_path.resolve()
                except OSError as exc:
                    offending.append(f"{rel_path} -> unresolvable symlink ({exc})")
                    break

                matched_masked = next(
                    (
                        str(masked)
                        for masked in masked_resolved
                        if resolved_target == masked or masked in resolved_target.parents
                    ),
                    None,
                )
                if matched_masked is not None:
                    offending.append(f"{rel_path} -> {matched_masked}")
                    break
                if resolved_target != ws_resolved and ws_resolved not in resolved_target.parents:
                    offending.append(f"{rel_path} -> {resolved_target}")
                    break

        if offending:
            raise WorkerGuardrailError(
                f"Diff Gate rejected commit {commit_sha[:12]} with escaping/holdout-targeting "
                f"symlink(s): {', '.join(offending)}"
            )

    def _validate_worker_commits_diff_gate(
        self,
        *,
        sandbox_path: Path,
        branch_wt: Path,
        branch_head: str,
        worker_head: str,
        detected_default: str | None,
        allowed_write_scope: Sequence[str],
        forbidden_globs: Sequence[str],
        strict_scope: bool,
        forbidden_abs_paths: Sequence[str],
    ) -> None:
        """Validate worker-authored commits in ``branch_head..worker_head`` via DiffGate."""
        upstream_excludes: list[str] = []
        upstream_candidates: list[str] = []
        if detected_default:
            upstream_candidates.extend([f"origin/{detected_default}", detected_default])
        for fallback in ("origin/main", "main", "origin/master", "master"):
            if fallback not in upstream_candidates:
                upstream_candidates.append(fallback)
        for ref in upstream_candidates:
            chk = self._run_git_cmd(
                ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                cwd=sandbox_path,
            )
            if chk.returncode == 0 and chk.stdout.strip():
                upstream_excludes.append(f"^{chk.stdout.strip()}")

        rev_args = [
            "rev-list",
            "--reverse",
            "--parents",
            worker_head,
            f"^{branch_head}",
            *upstream_excludes,
        ]
        rev_res = self._run_git_cmd(rev_args, cwd=sandbox_path)
        if rev_res.returncode != 0:
            raise WorkerGuardrailError(
                f"Failed to enumerate worker commits ({branch_head[:12]}..{worker_head[:12]}): "
                f"{(rev_res.stderr or rev_res.stdout).strip()[:300]}"
            )

        for raw_line in rev_res.stdout.splitlines():
            tokens = raw_line.strip().split()
            if not tokens:
                continue
            commit_sha = tokens[0]
            parents = tokens[1:]

            if not parents:
                tree_res = self._run_git_cmd(
                    ["-c", "core.quotepath=false", "ls-tree", "-r", commit_sha],
                    cwd=sandbox_path,
                )
                if tree_res.returncode != 0:
                    raise WorkerGuardrailError(
                        f"Failed to inspect root commit {commit_sha[:12]}: "
                        f"{(tree_res.stderr or tree_res.stdout).strip()[:300]}"
                    )
                root_paths: list[str] = []
                root_symlinks: list[tuple[str, str]] = []
                for entry in tree_res.stdout.splitlines():
                    if "\t" not in entry:
                        continue
                    meta, rel_path = entry.split("\t", 1)
                    parts = meta.split()
                    if len(parts) < 3 or not rel_path:
                        continue
                    mode, _, obj_sha = parts[0], parts[1], parts[2]
                    root_paths.append(rel_path)
                    if mode == "120000":
                        root_symlinks.append((rel_path, obj_sha))
                self._assert_committed_symlinks_clean(
                    sandbox_path,
                    commit_sha,
                    root_symlinks,
                    workspace_roots=(sandbox_path, branch_wt),
                    forbidden_abs_paths=forbidden_abs_paths,
                )
                gate = evaluate_sandbox_changes(
                    root_paths,
                    allowed_write_scope=allowed_write_scope,
                    forbidden_globs=forbidden_globs,
                    strict_scope=strict_scope,
                )
                if gate.rejected:
                    raise WorkerGuardrailError(gate.rejection_message())
                continue

            p1 = parents[0]
            other_parents = parents[1:]
            diff_res = self._run_git_cmd(
                [
                    "-c",
                    "core.quotepath=false",
                    "diff-tree",
                    "--no-commit-id",
                    "-r",
                    "--raw",
                    "--no-renames",
                    p1,
                    commit_sha,
                ],
                cwd=sandbox_path,
            )
            if diff_res.returncode != 0:
                raise WorkerGuardrailError(
                    f"Failed to inspect commit diff {p1[:12]}..{commit_sha[:12]}: "
                    f"{(diff_res.stderr or diff_res.stdout).strip()[:300]}"
                )

            diff_p1_paths: list[str] = []
            seen_p1: set[str] = set()
            symlink_entries: list[tuple[str, str]] = []
            for entry in diff_res.stdout.splitlines():
                if "\t" not in entry:
                    continue
                meta, rel_path = entry.split("\t", 1)
                parts = meta.lstrip(":").split()
                if len(parts) < 5 or not rel_path:
                    continue
                new_mode, new_sha, status = parts[1], parts[3], parts[4]
                if rel_path not in seen_p1:
                    seen_p1.add(rel_path)
                    diff_p1_paths.append(rel_path)
                if new_mode == "120000" and not status.startswith("D"):
                    symlink_entries.append((rel_path, new_sha))

            self._assert_committed_symlinks_clean(
                sandbox_path,
                commit_sha,
                symlink_entries,
                workspace_roots=(sandbox_path, branch_wt),
                forbidden_abs_paths=forbidden_abs_paths,
            )

            if not other_parents:
                paths_to_validate = diff_p1_paths
            else:
                other_diff_sets: list[set[str]] = []
                for other_p in other_parents:
                    other_res = self._run_git_cmd(
                        [
                            "-c",
                            "core.quotepath=false",
                            "diff",
                            "--name-only",
                            "--no-renames",
                            other_p,
                            commit_sha,
                        ],
                        cwd=sandbox_path,
                    )
                    if other_res.returncode != 0:
                        raise WorkerGuardrailError(
                            f"Failed to inspect merge diff {other_p[:12]}..{commit_sha[:12]}: "
                            f"{(other_res.stderr or other_res.stdout).strip()[:300]}"
                        )
                    other_diff_sets.append(
                        {ln for ln in other_res.stdout.splitlines() if ln}
                    )
                # Exclude pure upstream-only files identical to any merged parent P2..Pk;
                # validate conflict resolutions and any worker-authored edits introduced in C.
                paths_to_validate = [
                    rel for rel in diff_p1_paths if all(rel in s for s in other_diff_sets)
                ]

            if paths_to_validate:
                gate = evaluate_sandbox_changes(
                    paths_to_validate,
                    allowed_write_scope=allowed_write_scope,
                    forbidden_globs=forbidden_globs,
                    strict_scope=strict_scope,
                )
                if gate.rejected:
                    raise WorkerGuardrailError(gate.rejection_message())

    def deliver_worker_branch(
        self,
        thread_id: str,
        *,
        branch_name: str,
        commit_message: str | None = None,
        worker_ids: Sequence[str] = (),
        base_ref: str | None = None,
        push: bool = True,
        create_pr: bool = False,
        pr_title: str | None = None,
        pr_body: str | None = None,
        pr_base: str | None = None,
        pr_draft: bool = False,
        allowed_write_scope: Sequence[str] | None = None,
        forbidden_globs: Sequence[str] = (),
        strict_scope: bool = False,
    ) -> dict[str, Any]:
        """Deliver completed worker sandbox edits/commits onto an isolated feature branch.

        All branch checkouts, merges, commits, pushes, and PR creations happen strictly
        inside ``state_dir/pr_sandboxes/<slug>`` so ``self.workspace_root`` is never
        mutated or switched off its current branch.
        """
        if self._closed:
            raise WorkerGuardrailError("WorkerOrchestrator has been shut down.")

        try:
            safe_branch = _validate_safe_ref(branch_name, field_name="branch_name")
            safe_base_ref = (
                _validate_safe_ref(base_ref, field_name="base_ref")
                if base_ref is not None and base_ref.strip()
                else None
            )
            safe_pr_base = (
                _validate_safe_ref(pr_base, field_name="pr_base")
                if pr_base is not None and pr_base.strip()
                else None
            )
        except GitHubActionGuardError as exc:
            raise WorkerGuardrailError(str(exc)) from exc

        is_repo, _, detected_default, _, _, _, _, _ = self._github_service._inspect_local_git(
            self.workspace_root
        )
        if not is_repo:
            raise WorkerGuardrailError(
                "Workspace root is not a git repository; cannot deliver feature branch."
            )
        protected_defaults = {"main", "master"}
        if detected_default:
            protected_defaults.add(detected_default)
        if safe_branch in protected_defaults:
            raise WorkerGuardrailError(
                f"Refusing to deliver directly onto default branch '{safe_branch}'. "
                "Specify a non-default feature branch name."
            )

        # Hydrate persisted PR remediation state and enforce 2-round stop-loss BEFORE
        # mutating or committing to the isolated branch worktree.
        self._hydrate_verification_state(thread_id)
        if push:
            with self._lock:
                pre_tracked_pr = self._thread_branch_prs.get((thread_id, safe_branch))
                pre_rem_state = (
                    self._pr_remediation_states.get((thread_id, pre_tracked_pr))
                    if pre_tracked_pr is not None
                    else None
                )
                if pre_rem_state is not None and self._is_pr_remediation_stop_loss_locked(
                    pre_rem_state
                ):
                    raise WorkerGuardrailError(
                        f"PR #{pre_rem_state.pr_number} on branch '{safe_branch}' reached the "
                        f"deterministic {MAX_PR_REMEDIATION_ROUNDS}-round remediation stop-loss "
                        f"(last_status={pre_rem_state.last_status}). Refusing to push; escalate "
                        "to Zeus/user with PR URL and diagnostics."
                    )

        dedup_worker_ids: list[str] = []
        seen_wids: set[str] = set()
        for raw_wid in worker_ids:
            wid = str(raw_wid).strip()
            if wid and wid not in seen_wids:
                seen_wids.add(wid)
                dedup_worker_ids.append(wid)

        resolved_workers: list[tuple[WorkerRecord, SandboxHandle, SandboxBaseline]] = []
        for wid in dedup_worker_ids:
            record = self.store.get_hermes_worker(wid)
            if record is None or record.thread_id != thread_id:
                raise WorkerGuardrailError(f"Worker '{wid}' not found for thread '{thread_id}'.")
            if record.status != "completed":
                raise WorkerGuardrailError(
                    f"Cannot deliver worker '{wid}' with status '{record.status}'; "
                    "worker must be 'completed'."
                )
            if record.workspace_isolation == "shared":
                raise WorkerGuardrailError(
                    f"Worker '{wid}' ran in shared workspace mode and has no isolated worktree."
                )
            sandbox, baseline = self._resolve_sandbox_and_baseline(record)
            self._assert_vault_and_sandbox_clean(
                thread_id,
                worker_id=wid,
                sandbox=sandbox,
                baseline=baseline,
            )
            resolved_workers.append((record, sandbox, baseline))

        branch_wt = self._branch_worktree_path(safe_branch)
        changed_files: list[str] = []
        seen_changed: set[str] = set()

        def _add_changed(paths: Sequence[str]) -> None:
            for p in paths:
                if p and p not in seen_changed:
                    seen_changed.add(p)
                    changed_files.append(p)

        with self._promotion_lock:
            if branch_wt.is_dir() and is_git_repo(branch_wt):
                cur_branch_res = self._run_git_cmd(
                    ["rev-parse", "--abbrev-ref", "HEAD"], cwd=branch_wt
                )
                cur_branch = cur_branch_res.stdout.strip()
                if cur_branch != safe_branch:
                    raise WorkerGuardrailError(
                        f"Existing PR sandbox '{branch_wt}' is on branch '{cur_branch}', "
                        f"expected '{safe_branch}'."
                    )
            else:
                branch_wt.parent.mkdir(parents=True, exist_ok=True)
                local_branch_exists = (
                    self._run_git_cmd(
                        ["show-ref", "--verify", "--quiet", f"refs/heads/{safe_branch}"],
                        cwd=self.workspace_root,
                    ).returncode
                    == 0
                )
                if local_branch_exists:
                    wt_add = self._run_git_cmd(
                        ["worktree", "add", str(branch_wt), safe_branch],
                        cwd=self.workspace_root,
                    )
                else:
                    start_ref = safe_base_ref
                    if start_ref is None and resolved_workers:
                        base_commits = {
                            rec.base_commit for rec, _, _ in resolved_workers if rec.base_commit
                        }
                        if len(base_commits) == 1:
                            start_ref = next(iter(base_commits))
                    if not start_ref:
                        start_ref = "HEAD"
                    wt_add = self._run_git_cmd(
                        ["worktree", "add", "-b", safe_branch, str(branch_wt), start_ref],
                        cwd=self.workspace_root,
                    )
                if wt_add.returncode != 0:
                    raise WorkerGuardrailError(
                        f"Failed to create isolated worktree for branch '{safe_branch}': "
                        f"{(wt_add.stderr or wt_add.stdout).strip()[:300]}"
                    )

            pre_head_res = self._run_git_cmd(["rev-parse", "HEAD"], cwd=branch_wt)
            pre_branch_head = pre_head_res.stdout.strip() if pre_head_res.returncode == 0 else ""

            forbidden_abs = self._holdout_forbidden_abs_paths()

            for record, sandbox, baseline in resolved_workers:
                eff_scope = (
                    _normalize_worker_scope(
                        allowed_write_scope, workspace_root=self.workspace_root
                    )
                    if allowed_write_scope is not None
                    else list(record.write_scope)
                )
                eff_forbidden = list(
                    dict.fromkeys(
                        [
                            *self.config.default_forbidden_globs,
                            *record.forbidden_globs,
                            *forbidden_globs,
                        ]
                    )
                )
                if record.read_only:
                    eff_scope = []
                    eff_strict = True
                else:
                    eff_strict = bool(strict_scope)

                worker_head_res = self._run_git_cmd(
                    ["rev-parse", "HEAD"], cwd=sandbox.workspace_path
                )
                worker_head = (
                    worker_head_res.stdout.strip() if worker_head_res.returncode == 0 else ""
                )
                branch_head_res = self._run_git_cmd(["rev-parse", "HEAD"], cwd=branch_wt)
                branch_head = (
                    branch_head_res.stdout.strip() if branch_head_res.returncode == 0 else ""
                )

                has_commits = bool(
                    worker_head and record.base_commit and worker_head != record.base_commit
                )
                if has_commits:
                    anc = self._run_git_cmd(
                        ["merge-base", "--is-ancestor", branch_head, worker_head],
                        cwd=branch_wt,
                    )
                    if anc.returncode != 0:
                        raise WorkerGuardrailError(
                            f"Worker '{record.worker_id}' commit {worker_head[:12]} cannot be "
                            f"fast-forwarded onto branch '{safe_branch}' (HEAD {branch_head[:12]})."
                        )

                    # Enforce DiffGate + committed-symlink checks on every worker commit BEFORE
                    # fast-forwarding branch_wt.
                    self._validate_worker_commits_diff_gate(
                        sandbox_path=sandbox.workspace_path,
                        branch_wt=branch_wt,
                        branch_head=branch_head,
                        worker_head=worker_head,
                        detected_default=detected_default,
                        allowed_write_scope=eff_scope,
                        forbidden_globs=eff_forbidden,
                        strict_scope=eff_strict,
                        forbidden_abs_paths=forbidden_abs,
                    )

                    # Also validate any leftover uncommitted dirty edits BEFORE mutating branch_wt.
                    dirty_paths = self._git_dirty_paths(sandbox.workspace_path)
                    if dirty_paths:
                        dirty_symlink_violations = detect_escaping_symlinks(
                            sandbox.workspace_path,
                            dirty_paths,
                            forbidden_abs_paths=forbidden_abs,
                        )
                        if dirty_symlink_violations:
                            offending = ", ".join(
                                f"{v.path} -> {v.matched_pattern}"
                                for v in dirty_symlink_violations
                            )
                            raise WorkerGuardrailError(
                                f"Diff Gate rejected worker '{record.worker_id}' uncommitted "
                                f"escaping/holdout-targeting symlink(s): {offending}"
                            )
                        dirty_gate = evaluate_sandbox_changes(
                            dirty_paths,
                            allowed_write_scope=eff_scope,
                            forbidden_globs=eff_forbidden,
                            strict_scope=eff_strict,
                        )
                        if dirty_gate.rejected:
                            raise WorkerGuardrailError(dirty_gate.rejection_message())

                    diff_names = self._run_git_cmd(
                        ["diff", "--name-only", branch_head, worker_head],
                        cwd=branch_wt,
                    )
                    if diff_names.returncode == 0:
                        _add_changed([ln.strip() for ln in diff_names.stdout.splitlines()])
                    ff_res = self._run_git_cmd(
                        ["merge", "--ff-only", worker_head],
                        cwd=branch_wt,
                    )
                    if ff_res.returncode != 0:
                        raise WorkerGuardrailError(
                            f"Fast-forward merge of worker '{record.worker_id}' "
                            f"({worker_head[:12]}) into '{safe_branch}' failed: "
                            f"{(ff_res.stderr or ff_res.stdout).strip()[:300]}"
                        )

                    if dirty_paths:
                        post_commit_handle = SandboxHandle(
                            repo_root=self.workspace_root,
                            workspace_path=branch_wt,
                            base_commit=worker_head,
                            is_git_worktree=True,
                            reused=True,
                        )
                        post_commit_baseline = snapshot_sandbox_state(post_commit_handle)
                        promo = promote_sandbox_changes(
                            sandbox,
                            post_commit_baseline,
                            changed_paths=dirty_paths,
                            target_root=branch_wt,
                            forbidden_write_scope=eff_forbidden,
                            dry_run=False,
                        )
                        if promo.conflict_paths:
                            raise WorkerGuardrailError(
                                f"Dirty edits from worker '{record.worker_id}' conflict on "
                                f"{list(promo.conflict_paths)}: {promo.error_message}"
                            )
                        _add_changed(dirty_paths)
                else:
                    gate = run_diff_gate(
                        sandbox,
                        baseline,
                        allowed_write_scope=eff_scope,
                        forbidden_globs=eff_forbidden,
                        strict_scope=eff_strict,
                        forbidden_abs_paths=forbidden_abs,
                        check_escaping_symlinks=True,
                    )
                    if gate.rejected:
                        raise WorkerGuardrailError(gate.rejection_message())
                    if gate.changed_paths:
                        promo = promote_sandbox_changes(
                            sandbox,
                            baseline,
                            changed_paths=gate.changed_paths,
                            target_root=branch_wt,
                            forbidden_write_scope=eff_forbidden,
                            dry_run=False,
                        )
                        if promo.conflict_paths:
                            raise WorkerGuardrailError(
                                f"Branch '{safe_branch}' conflicts with worker "
                                f"'{record.worker_id}' on {list(promo.conflict_paths)}: "
                                f"{promo.error_message}"
                            )
                        _add_changed(gate.changed_paths)

            self._assert_branch_worktree_symlinks_clean(branch_wt, extra_paths=changed_files)

            committed = False
            wt_status = self._run_git_cmd(["status", "--porcelain"], cwd=branch_wt)
            if wt_status.returncode == 0 and wt_status.stdout.strip():
                resolved_msg = (
                    commit_message.strip()
                    if isinstance(commit_message, str) and commit_message.strip()
                    else f"chore(olympus): deliver updates on {safe_branch}"
                )
                add_res = self._run_git_cmd(["add", "-A"], cwd=branch_wt)
                if add_res.returncode != 0:
                    raise WorkerGuardrailError(
                        f"git add failed on '{safe_branch}': "
                        f"{(add_res.stderr or add_res.stdout).strip()[:300]}"
                    )
                commit_env = dict(os.environ)
                commit_env.setdefault("GIT_TERMINAL_PROMPT", "0")
                name_cfg = self._run_git_cmd(["config", "--get", "user.name"], cwd=branch_wt)
                if name_cfg.returncode != 0 or not name_cfg.stdout.strip():
                    commit_env.setdefault("GIT_AUTHOR_NAME", "Olympus4SWE")
                    commit_env.setdefault("GIT_COMMITTER_NAME", "Olympus4SWE")
                email_cfg = self._run_git_cmd(["config", "--get", "user.email"], cwd=branch_wt)
                if email_cfg.returncode != 0 or not email_cfg.stdout.strip():
                    commit_env.setdefault("GIT_AUTHOR_EMAIL", "olympus@local")
                    commit_env.setdefault("GIT_COMMITTER_EMAIL", "olympus@local")
                commit_res = self._run_git_cmd(
                    ["commit", "-m", resolved_msg],
                    cwd=branch_wt,
                    env=commit_env,
                )
                if commit_res.returncode != 0:
                    raise WorkerGuardrailError(
                        f"git commit failed on '{safe_branch}': "
                        f"{(commit_res.stderr or commit_res.stdout).strip()[:300]}"
                    )
                committed = True

            head_res = self._run_git_cmd(["rev-parse", "HEAD"], cwd=branch_wt)
            head_sha = head_res.stdout.strip() if head_res.returncode == 0 else ""
            if not changed_files and pre_branch_head and head_sha and head_sha != pre_branch_head:
                diff_after = self._run_git_cmd(
                    ["diff", "--name-only", pre_branch_head, head_sha], cwd=branch_wt
                )
                if diff_after.returncode == 0:
                    _add_changed([ln.strip() for ln in diff_after.stdout.splitlines()])

        # Re-check deterministic 2-round PR remediation stop-loss under lock BEFORE pushing.
        tracked_pr: int | None = None
        rem_state: _PrRemediationState | None = None
        with self._lock:
            tracked_pr = self._thread_branch_prs.get((thread_id, safe_branch))
            if tracked_pr is not None:
                rem_state = self._pr_remediation_states.get((thread_id, tracked_pr))
            if (
                push
                and rem_state is not None
                and self._is_pr_remediation_stop_loss_locked(rem_state)
            ):
                raise WorkerGuardrailError(
                    f"PR #{rem_state.pr_number} on branch '{safe_branch}' reached the "
                    f"deterministic {MAX_PR_REMEDIATION_ROUNDS}-round remediation stop-loss "
                    f"(last_status={rem_state.last_status}). Refusing to push; escalate to "
                    "Zeus/user with PR URL and diagnostics."
                )

        pushed = False
        if push:
            push_res = self._run_git_cmd(
                ["push", "-u", "origin", safe_branch],
                cwd=branch_wt,
                timeout=120.0,
            )
            if push_res.returncode != 0:
                raise WorkerGuardrailError(
                    f"git push failed for branch '{safe_branch}': "
                    f"{(push_res.stderr or push_res.stdout).strip()[:300]}"
                )
            pushed = True
            with self._lock:
                if (
                    rem_state is not None
                    and rem_state.last_status in ("conflicting", "failed")
                    and head_sha
                    and head_sha != rem_state.initial_head_sha
                    and head_sha not in rem_state.remediated_shas
                ):
                    rem_state.remediated_shas.append(head_sha)

        pr_number: int | None = tracked_pr
        pr_url: str = rem_state.pr_url if rem_state is not None else ""
        pr_reused = False
        if create_pr:
            existing_pr = self._github_service.find_open_pr_for_branch(branch_wt, safe_branch)
            if existing_pr is not None:
                pr_number = existing_pr.number
                pr_url = existing_pr.url
                pr_reused = True
            else:
                resolved_title = (
                    pr_title.strip()
                    if isinstance(pr_title, str) and pr_title.strip()
                    else (
                        commit_message.strip().splitlines()[0][:256]
                        if isinstance(commit_message, str) and commit_message.strip()
                        else f"feat: {safe_branch}"[:256]
                    )
                )
                resolved_body = pr_body if isinstance(pr_body, str) else ""
                resolved_base = safe_pr_base or detected_default or "main"
                try:
                    action_res = self._github_service.run_action(
                        project_slug=self.project_slug,
                        repo_root=branch_wt,
                        payload=GitHubActionRequest(
                            action="create_pr",
                            pr_title=resolved_title,
                            pr_body=resolved_body,
                            pr_base=resolved_base,
                            draft=bool(pr_draft),
                        ),
                    )
                except GitHubActionGuardError as exc:
                    raise WorkerGuardrailError(str(exc)) from exc
                pr_number = action_res.pr_number
                pr_url = action_res.pr_url or ""
                if pr_number is None:
                    created_lookup = self._github_service.find_open_pr_for_branch(
                        branch_wt, safe_branch
                    )
                    if created_lookup is not None:
                        pr_number = created_lookup.number
                        pr_url = created_lookup.url
                pr_reused = False

            if pr_number is not None:
                with self._lock:
                    self._thread_branch_prs[(thread_id, safe_branch)] = pr_number
                    state = self._pr_remediation_states.get((thread_id, pr_number))
                    if state is None:
                        self._pr_remediation_states[(thread_id, pr_number)] = (
                            _PrRemediationState(
                                pr_number=pr_number,
                                branch_name=safe_branch,
                                pr_url=pr_url,
                                initial_head_sha=head_sha,
                            )
                        )
                    else:
                        state.branch_name = safe_branch
                        if pr_url:
                            state.pr_url = pr_url
                        if not state.initial_head_sha and head_sha:
                            state.initial_head_sha = head_sha

        with self._lock:
            final_pr = pr_number if pr_number is not None else self._thread_branch_prs.get(
                (thread_id, safe_branch)
            )
            final_state = (
                self._pr_remediation_states.get((thread_id, final_pr))
                if final_pr is not None
                else None
            )
            remediation_round = len(final_state.remediated_shas) if final_state is not None else 0

        run_id = self._ensure_backing_run(thread_id)
        result = {
            "branch_name": safe_branch,
            "branch_worktree_path": str(branch_wt),
            "head_sha": head_sha,
            "committed": committed,
            "pushed": pushed,
            "pr_number": pr_number,
            "pr_url": pr_url,
            "pr_reused": pr_reused,
            "changed_files": changed_files,
            "remediation_round": remediation_round,
            "max_remediation_rounds": MAX_PR_REMEDIATION_ROUNDS,
        }
        self._emit_event(
            run_id,
            event_type="hermes.branch_delivered",
            actor="hermes",
            payload={
                "thread_id": thread_id,
                **result,
            },
        )
        return result

    def watch_pr_ci(
        self,
        thread_id: str,
        *,
        pr_number: int,
        branch_name: str | None = None,
        poll_interval_s: float = 10.0,
        timeout_s: float = 600.0,
        wait_for_checks_grace_s: float = 20.0,
        max_log_chars: int = 3000,
    ) -> dict[str, Any]:
        """Poll PR mergeability and CI checks with deterministic 2-round remediation stop-loss."""
        if self._closed:
            raise WorkerGuardrailError("WorkerOrchestrator has been shut down.")

        self._hydrate_verification_state(thread_id)

        try:
            watch_res = self._github_service.watch_pr_ci(
                self.project_slug,
                self.workspace_root,
                pr_number,
                poll_interval_s=poll_interval_s,
                timeout_s=timeout_s,
                wait_for_checks_grace_s=wait_for_checks_grace_s,
                max_log_chars=max_log_chars,
            )
        except GitHubActionGuardError as exc:
            raise WorkerGuardrailError(str(exc)) from exc

        resolved_branch = (
            branch_name.strip()
            if isinstance(branch_name, str) and branch_name.strip()
            else watch_res.head_ref
        )
        with self._lock:
            state = self._pr_remediation_states.get((thread_id, pr_number))
            if state is None:
                state = _PrRemediationState(
                    pr_number=pr_number,
                    branch_name=resolved_branch,
                    pr_url=watch_res.pr_url,
                    initial_head_sha=watch_res.head_sha,
                )
                self._pr_remediation_states[(thread_id, pr_number)] = state
            else:
                if resolved_branch and not state.branch_name:
                    state.branch_name = resolved_branch
                if watch_res.pr_url:
                    state.pr_url = watch_res.pr_url
                if not state.initial_head_sha and watch_res.head_sha:
                    state.initial_head_sha = watch_res.head_sha

            if state.branch_name:
                self._thread_branch_prs[(thread_id, state.branch_name)] = pr_number

            if (
                watch_res.status in ("conflicting", "failed")
                and watch_res.head_sha
                and state.initial_head_sha
                and watch_res.head_sha != state.initial_head_sha
                and watch_res.head_sha not in state.remediated_shas
            ):
                state.remediated_shas.append(watch_res.head_sha)

            # Never let an intermediate timeout clear an unresolved failure/conflict or a
            # previously passed verdict; only ``passed`` clears stop-loss.
            if watch_res.status in ("passed", "conflicting", "failed"):
                state.last_status = watch_res.status
            elif watch_res.status == "timeout" and state.last_status not in (
                "conflicting",
                "failed",
                "passed",
            ):
                state.last_status = "timeout"
            state.last_watched_head_sha = watch_res.head_sha
            remediation_round = len(state.remediated_shas)
            stop_loss_locked = self._is_pr_remediation_stop_loss_locked(state)

        is_actionable_failure = watch_res.status in ("conflicting", "failed")
        remediation_allowed = is_actionable_failure and not stop_loss_locked
        escalation_required = stop_loss_locked

        persisted_branch_name = resolved_branch or watch_res.head_ref
        target_branch_hint = persisted_branch_name or "<branch_name>"
        base_branch_hint = watch_res.base_ref or "main"
        if watch_res.status == "passed":
            recommended_action = (
                "PR checks passed and branch is mergeable. Proceed to final delivery summary "
                f"with PR URL ({watch_res.pr_url or f'#{pr_number}'})."
            )
        elif escalation_required:
            recommended_action = (
                f"2-round remediation stop-loss reached ({remediation_round}/"
                f"{MAX_PR_REMEDIATION_ROUNDS}). Stop pushing and escalate PR #{pr_number} "
                f"({watch_res.pr_url or target_branch_hint}) to Zeus/user with diagnostics."
            )
        elif watch_res.status == "conflicting":
            recommended_action = (
                f"Spawn a remediation worker with base_ref='{target_branch_hint}' and "
                f"write_scope=[] to run 'git fetch origin && git merge origin/{base_branch_hint}', "
                "resolve conflicts, run local tests, and commit; then call "
                f"deliver_worker_branch(worker_ids=[...], branch_name='{target_branch_hint}', "
                "push=True) and re-call watch_pr_ci."
            )
        elif watch_res.status == "failed":
            recommended_action = (
                f"Spawn a remediation worker with base_ref='{target_branch_hint}' to fix the "
                "failing CI checks shown in failure_logs, run local tests, and commit; then call "
                f"deliver_worker_branch(worker_ids=[...], branch_name='{target_branch_hint}', "
                "push=True) and re-call watch_pr_ci."
            )
        else:
            recommended_action = (
                f"PR #{pr_number} CI watch timed out while checks or mergeability remained "
                "pending. Re-call watch_pr_ci or escalate to Zeus/user."
            )

        payload: dict[str, Any] = {
            **watch_res.model_dump(mode="json"),
            "remediation_round": remediation_round,
            "max_remediation_rounds": MAX_PR_REMEDIATION_ROUNDS,
            "remediation_allowed": remediation_allowed,
            "escalation_required": escalation_required,
            "recommended_action": recommended_action,
        }
        run_id = self._ensure_backing_run(thread_id)
        self._emit_event(
            run_id,
            event_type="hermes.pr_ci_watched",
            actor="hermes",
            payload={
                "thread_id": thread_id,
                "pr_number": pr_number,
                "pr_url": watch_res.pr_url,
                "branch_name": persisted_branch_name,
                "head_sha": watch_res.head_sha,
                "status": watch_res.status,
                "remediation_round": remediation_round,
                "max_remediation_rounds": MAX_PR_REMEDIATION_ROUNDS,
                "remediation_allowed": remediation_allowed,
                "escalation_required": escalation_required,
                "summary": watch_res.summary,
            },
        )
        return payload

    def _hydrate_verification_state(self, thread_id: str) -> None:
        """Restore persisted verification rounds, unlocks, spec, and vault baselines from SQLite."""
        with self._lock:
            if thread_id in self._hydrated_threads:
                return
            run_ids = self._list_persisted_run_ids(thread_id)
            active_run = self._thread_runs.get(thread_id)
            if active_run and active_run not in run_ids:
                run_ids.append(active_run)
            if not run_ids:
                self._hydrated_threads.add(thread_id)
                return
            max_round = self._thread_verification_rounds.get(thread_id, 0)
            consecutive_non_pass = self._thread_failed_verification_rounds.get(thread_id, 0)
            extra_total = 0
            latest_spec_hash: str | None = None
            for run_id in run_ids:
                try:
                    events = self.store.list_events(run_id)
                except Exception:  # noqa: BLE001
                    continue
                for evt in events:
                    payload = evt.payload if isinstance(evt.payload, Mapping) else {}
                    ev_type = evt.event_type
                    if ev_type == VERIFICATION_EVENT_SPEC_FROZEN:
                        spec_hash = payload.get("spec_hash")
                        if isinstance(spec_hash, str) and spec_hash.strip():
                            latest_spec_hash = spec_hash.strip()
                    elif ev_type in (
                        VERIFICATION_EVENT_ROUND_STARTED,
                        VERIFICATION_EVENT_ROUND_COMPLETED,
                    ):
                        rnd = int(payload.get("round", 0) or 0)
                        if rnd > max_round:
                            max_round = rnd
                        if ev_type == VERIFICATION_EVENT_ROUND_COMPLETED:
                            raw_verdict = payload.get("verdict")
                            if isinstance(raw_verdict, str) and raw_verdict in {
                                "pass",
                                "fail",
                                "partial",
                                "unverified_only",
                            }:
                                self._thread_last_verdicts[thread_id] = raw_verdict
                            if raw_verdict == "pass":
                                consecutive_non_pass = 0
                                extra_total = 0
                            elif raw_verdict is None and rnd > 0:
                                consecutive_non_pass = max(consecutive_non_pass + 1, rnd)
                            else:
                                consecutive_non_pass += 1
                    elif ev_type == VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED:
                        extra_total += int(payload.get("extra_rounds", 0) or 0)
                        gkey = payload.get("grant_key")
                        if isinstance(gkey, str) and gkey.strip():
                            recorded_cap = int(
                                payload.get("new_max_rounds")
                                or (MAX_VERIFICATION_ROUNDS + extra_total)
                            )
                            self._thread_unlock_keys.setdefault(thread_id, {})[
                                gkey.strip()
                            ] = recorded_cap
                    elif ev_type == "hermes.worker_vault_baseline":
                        wid = payload.get("worker_id")
                        vhash = payload.get("vault_manifest_hash")
                        if isinstance(wid, str) and isinstance(vhash, str) and wid and vhash:
                            self._worker_vault_baselines[wid] = vhash
                    elif ev_type == "hermes.branch_delivered":
                        evt_tid = payload.get("thread_id")
                        if isinstance(evt_tid, str) and evt_tid and evt_tid != thread_id:
                            continue
                        raw_branch = payload.get("branch_name")
                        bname = raw_branch.strip() if isinstance(raw_branch, str) else ""
                        raw_pr = payload.get("pr_number")
                        pr_num: int | None = (
                            int(raw_pr)
                            if isinstance(raw_pr, int)
                            and not isinstance(raw_pr, bool)
                            and raw_pr > 0
                            else None
                        )
                        if pr_num is None and bname:
                            pr_num = self._thread_branch_prs.get((thread_id, bname))
                        if pr_num is None:
                            continue
                        if bname:
                            self._thread_branch_prs[(thread_id, bname)] = pr_num
                        raw_sha = payload.get("head_sha")
                        hsha = raw_sha.strip() if isinstance(raw_sha, str) else ""
                        raw_url = payload.get("pr_url")
                        purl = raw_url.strip() if isinstance(raw_url, str) else ""
                        pushed_flag = bool(payload.get("pushed"))
                        rem = self._pr_remediation_states.get((thread_id, pr_num))
                        if rem is None:
                            self._pr_remediation_states[(thread_id, pr_num)] = (
                                _PrRemediationState(
                                    pr_number=pr_num,
                                    branch_name=bname,
                                    pr_url=purl,
                                    initial_head_sha=hsha,
                                )
                            )
                        else:
                            if bname:
                                rem.branch_name = bname
                            if purl:
                                rem.pr_url = purl
                            if not rem.initial_head_sha and hsha:
                                rem.initial_head_sha = hsha
                            if (
                                pushed_flag
                                and rem.last_status in ("conflicting", "failed")
                                and hsha
                                and hsha != rem.initial_head_sha
                                and hsha not in rem.remediated_shas
                            ):
                                rem.remediated_shas.append(hsha)
                    elif ev_type == "hermes.pr_ci_watched":
                        evt_tid = payload.get("thread_id")
                        if isinstance(evt_tid, str) and evt_tid and evt_tid != thread_id:
                            continue
                        raw_pr = payload.get("pr_number")
                        if not (
                            isinstance(raw_pr, int)
                            and not isinstance(raw_pr, bool)
                            and raw_pr > 0
                        ):
                            continue
                        pr_num = int(raw_pr)
                        raw_branch = payload.get("branch_name")
                        bname = (
                            raw_branch.strip()
                            if isinstance(raw_branch, str)
                            and raw_branch.strip()
                            and raw_branch.strip() != "<branch_name>"
                            else ""
                        )
                        raw_sha = payload.get("head_sha")
                        hsha = raw_sha.strip() if isinstance(raw_sha, str) else ""
                        raw_url = payload.get("pr_url")
                        purl = raw_url.strip() if isinstance(raw_url, str) else ""
                        raw_status = payload.get("status")
                        status = raw_status.strip() if isinstance(raw_status, str) else ""
                        rem = self._pr_remediation_states.get((thread_id, pr_num))
                        if rem is None:
                            rem = _PrRemediationState(
                                pr_number=pr_num,
                                branch_name=bname,
                                pr_url=purl,
                                initial_head_sha=hsha,
                            )
                            self._pr_remediation_states[(thread_id, pr_num)] = rem
                        else:
                            if bname and not rem.branch_name:
                                rem.branch_name = bname
                            if purl:
                                rem.pr_url = purl
                            if not rem.initial_head_sha and hsha:
                                rem.initial_head_sha = hsha
                        if rem.branch_name:
                            self._thread_branch_prs[(thread_id, rem.branch_name)] = pr_num
                        if (
                            status in ("conflicting", "failed")
                            and hsha
                            and rem.initial_head_sha
                            and hsha != rem.initial_head_sha
                            and hsha not in rem.remediated_shas
                        ):
                            rem.remediated_shas.append(hsha)
                        if status in ("passed", "conflicting", "failed"):
                            rem.last_status = status
                        elif status == "timeout" and rem.last_status not in (
                            "conflicting",
                            "failed",
                            "passed",
                        ):
                            rem.last_status = "timeout"
                        if hsha:
                            rem.last_watched_head_sha = hsha

            if max_round > 0:
                self._thread_verification_rounds[thread_id] = max_round
            self._thread_failed_verification_rounds[thread_id] = consecutive_non_pass
            if extra_total > 0:
                self._thread_extra_rounds[thread_id] = max(
                    self._thread_extra_rounds.get(thread_id, 0),
                    extra_total,
                )
            if latest_spec_hash and thread_id not in self._thread_specs:
                loaded = self.holdout_vault.load_acceptance_spec(latest_spec_hash)
                if loaded is not None:
                    self._thread_specs[thread_id] = loaded
            self._hydrated_threads.add(thread_id)

    def _advance_worker_vault_baselines(self, prev_hash: str, new_hash: str) -> None:
        """Advance tracked worker vault baselines after a legitimate control-plane vault write."""
        if not prev_hash or not new_hash or prev_hash == new_hash:
            return
        # Ensure persisted workers across threads/restarts are hydrated before advancing.
        persisted_threads: set[str] = set()
        for rec in self.store.list_hermes_workers(limit=500):
            if rec.thread_id:
                persisted_threads.add(rec.thread_id)
        for tid in persisted_threads:
            self._hydrate_verification_state(tid)

        updated_workers: list[str] = []
        with self._lock:
            for wid, tracked in list(self._worker_vault_baselines.items()):
                if tracked == prev_hash:
                    self._worker_vault_baselines[wid] = new_hash
                    updated_workers.append(wid)
        for wid in updated_workers:
            record = self.store.get_hermes_worker(wid)
            if record is None:
                continue
            run_id = self._ensure_backing_run(record.thread_id)
            self._emit_event(
                run_id,
                event_type="hermes.worker_vault_baseline",
                actor="hermes",
                payload={
                    "worker_id": wid,
                    "thread_id": record.thread_id,
                    "vault_manifest_hash": new_hash,
                    "previous_manifest_hash": prev_hash,
                },
            )

    def _assert_vault_and_sandbox_clean(
        self,
        thread_id: str,
        *,
        worker_id: str | None = None,
        sandbox: SandboxHandle | None = None,
        baseline: SandboxBaseline | None = None,
        branch_worktree: Path | None = None,
        branch_changed_paths: Sequence[str] = (),
    ) -> None:
        """Fail closed before fast checks or verification if vault tampered or symlinks escape."""
        self._hydrate_verification_state(thread_id)
        if self.holdout_vault.root.is_dir():
            try:
                self.holdout_vault.snapshot_integrity_hash()
            except HoldoutIntegrityError as exc:
                raise WorkerGuardrailError(str(exc)) from exc
            if worker_id is not None:
                expected_hash = self._worker_vault_baselines.get(worker_id)
                if expected_hash is not None:
                    intact, detail = self.holdout_vault.verify_integrity(expected_hash)
                    if not intact:
                        raise WorkerGuardrailError(detail)
        if sandbox is not None and baseline is not None:
            changed = collect_sandbox_changes(sandbox, baseline)
            forbidden_abs = self._holdout_forbidden_abs_paths()
            symlink_violations = detect_escaping_symlinks(
                sandbox.workspace_path,
                changed,
                forbidden_abs_paths=forbidden_abs,
            )
            if symlink_violations:
                offending = ", ".join(
                    f"{v.path} -> {v.matched_pattern}" for v in symlink_violations
                )
                raise WorkerGuardrailError(
                    "Refusing verification on candidate worktree with escaping/holdout-targeting "
                    f"symlink(s): {offending}"
                )
        if branch_worktree is not None:
            self._assert_branch_worktree_symlinks_clean(
                branch_worktree,
                extra_paths=branch_changed_paths,
            )

    def _resolve_acceptance_spec(
        self, thread_id: str, spec_hash: str | None
    ) -> AcceptanceSpec | None:
        self._hydrate_verification_state(thread_id)
        cached = self._thread_specs.get(thread_id)
        if cached is not None and (spec_hash is None or cached.content_hash == spec_hash):
            return cached
        if spec_hash:
            return self.holdout_vault.load_acceptance_spec(spec_hash)
        return cached

    def _compute_budget_ratio(self, thread_id: str) -> float | None:
        summary = self.budget_summary(thread_id)
        if not summary:
            return None
        max_calls = int(summary.get("max_llm_calls") or 0)
        if max_calls <= 0:
            return None
        used_calls = int(summary.get("llm_calls_used") or 0) + int(
            summary.get("llm_calls_reserved") or 0
        )
        return round(min(1.0, max(0.0, used_calls / max_calls)), 4)

    def unlock_extra_verification_round(
        self,
        thread_id: str,
        *,
        extra_rounds: int = 1,
        grant_key: str | None = None,
    ) -> int:
        """Idempotently grant human-approved extra verification round(s) after stop-loss."""
        self._hydrate_verification_state(thread_id)
        grant = max(1, extra_rounds)
        clean_key = (grant_key or "").strip() or None
        with self._lock:
            existing_keys = self._thread_unlock_keys.setdefault(thread_id, {})
            if clean_key is not None and clean_key in existing_keys:
                return existing_keys[clean_key]
            self._thread_extra_rounds[thread_id] = (
                self._thread_extra_rounds.get(thread_id, 0) + grant
            )
            self._thread_escalation_drafts.pop(thread_id, None)
            passed_offset = max(
                0,
                self._thread_verification_rounds.get(thread_id, 0)
                - self._thread_failed_verification_rounds.get(thread_id, 0),
            )
            new_cap = passed_offset + MAX_VERIFICATION_ROUNDS + self._thread_extra_rounds[thread_id]
            if clean_key is not None:
                existing_keys[clean_key] = new_cap
        run_id = self._ensure_backing_run(thread_id)
        payload: dict[str, Any] = {
            "schema_version": VERIFICATION_EVENT_SCHEMA_VERSION,
            "thread_id": thread_id,
            "extra_rounds": grant,
            "new_max_rounds": new_cap,
        }
        if clean_key is not None:
            payload["grant_key"] = clean_key
        self._emit_event(
            run_id,
            event_type=VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED,
            actor="user",
            payload=payload,
        )
        return new_cap

    def _build_fallback_stop_loss_draft(
        self,
        *,
        run_id: str,
        used_rounds: int,
        max_allowed: int,
        verdict: str,
    ) -> dict[str, Any]:
        """Rebuild a deterministic stop-loss escalation draft if none is cached in memory."""
        run_dir = self.holdout_vault.run_receipts_dir(run_id)
        if run_dir.is_dir():
            receipt_files = sorted(
                run_dir.glob("round_*.json"),
                key=lambda p: (
                    int(p.stem.split("_", 1)[1]) if p.stem.split("_", 1)[1].isdigit() else -1,
                    p.name,
                ),
            )
            for candidate in reversed(receipt_files):
                try:
                    latest = VerificationReceipt.model_validate_json(
                        candidate.read_text(encoding="utf-8")
                    )
                    return build_stop_loss_escalation_draft(
                        latest,
                        receipt_path=candidate,
                        acceptance_spec_hash=latest.acceptance_spec_hash,
                    )
                except Exception:  # noqa: BLE001
                    continue
        return {
            "pause_kind": "verification_stop_loss",
            "category": "blocked",
            "risk_tier": "high",
            "consumed_rounds": used_rounds,
            "max_rounds": max_allowed,
            "verdict": verdict,
            "question_summary": (
                f"Independent verification hit the {max_allowed}-round stop-loss cap "
                f"(consumed {used_rounds}/{max_allowed} rounds, verdict={verdict})."
            ),
            "recommended_option_id": "unlock_extra_round",
            "options": [
                {
                    "option_id": "unlock_extra_round",
                    "label": "解锁再修 1 轮 (Unlock 1 extra remediation round)",
                    "summary": (
                        "Unlock one additional builder fix + independent verification round."
                    ),
                    "failure_cost": "Consumes additional token/time budget and may still fail.",
                    "is_do_nothing_baseline": False,
                },
                {
                    "option_id": "takeover_or_pause",
                    "label": "暂停保留现场人工接管 (Pause & preserve workspace for human takeover)",
                    "summary": "Freeze the current workspace and artifacts for manual inspection.",
                    "failure_cost": "Requires manual engineering time.",
                    "is_do_nothing_baseline": False,
                },
                {
                    "option_id": "abort_delivery",
                    "label": "终止本次交付 (Abort delivery & keep workspace unpromoted)",
                    "summary": "Halt retries and keep changes unpromoted.",
                    "failure_cost": "Task remains incomplete until manually redesigned.",
                    "is_do_nothing_baseline": True,
                },
            ],
            "hermes_evidence": [
                f"Consumed rounds: {used_rounds}/{max_allowed} (verdict={verdict})",
                f"Backing run: {run_id}",
            ],
            "known_limitations": [],
            "residual_risk": "Promoting unverified changes risks regressions or defects.",
        }

    def pop_pending_escalation_draft(self, thread_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._thread_escalation_drafts.pop(thread_id, None)

    def peek_pending_escalation_draft(self, thread_id: str) -> dict[str, Any] | None:
        with self._lock:
            draft = self._thread_escalation_drafts.get(thread_id)
            return dict(draft) if draft is not None else None

    def prepare_acceptance_spec(
        self,
        thread_id: str,
        *,
        task_summary: str,
        risk_tier: VerificationRiskTier | None = None,
        changed_paths: Sequence[str] = (),
        custom_criteria: Sequence[Mapping[str, Any]] = (),
        freeze: bool = False,
        frozen_by: str = "hermes_low_risk_auto",
    ) -> dict[str, Any]:
        """Build and optionally freeze a SHA-256 AcceptanceSpec from task-specific criteria."""
        self.holdout_vault.ensure_layout()
        resolved_tier = risk_tier or infer_verification_risk_tier(task_summary, changed_paths)
        criteria: list[AcceptanceCriterion] = []
        for raw in custom_criteria:
            title = str(raw.get("title") or "").strip()
            desc = str(raw.get("description") or title).strip()
            if not title:
                continue
            criteria.append(
                AcceptanceCriterion(
                    title=title,
                    description=desc,
                    category="custom",
                    must_verify=bool(raw.get("must_verify", True)),
                    external_dep_name=(
                        str(raw["external_dep_name"]).strip()
                        if raw.get("external_dep_name")
                        else None
                    ),
                )
            )
        if not criteria:
            clean_summary = task_summary.strip() or "Deliver requested task cleanly"
            criteria.append(
                AcceptanceCriterion(
                    title=clean_summary[:120],
                    description=clean_summary,
                    category="custom",
                )
            )

        if not freeze:
            return {
                "frozen": False,
                "needs_user_confirmation": resolved_tier == "full",
                "risk_tier": resolved_tier,
                "proposed_criteria": [c.model_dump(mode="json") for c in criteria],
                "note": (
                    "Confirm these task-specific acceptance criteria with the user before "
                    "freezing on high-risk tasks."
                    if resolved_tier == "full"
                    else "Call prepare_acceptance_spec with freeze=true to lock this spec."
                ),
            }

        effective_frozen_by: Literal["user", "hermes_low_risk_auto"] = (
            "user" if frozen_by == "user" else "hermes_low_risk_auto"
        )
        if resolved_tier == "full" and effective_frozen_by != "user":
            return {
                "frozen": False,
                "needs_user_confirmation": True,
                "risk_tier": resolved_tier,
                "proposed_criteria": [c.model_dump(mode="json") for c in criteria],
                "note": (
                    "High-risk ('full') tasks require user confirmation (frozen_by='user') "
                    "before freezing the AcceptanceSpec."
                ),
            }

        spec = AcceptanceSpec(
            project_slug=self.project_slug,
            task_summary=task_summary,
            risk_tier=resolved_tier,
            criteria=criteria,
            pilot_checklist_ids=[],
            frozen_by=effective_frozen_by,
        )
        prev_vault_hash = ""
        if self.holdout_vault.root.is_dir():
            try:
                prev_vault_hash = self.holdout_vault.snapshot_integrity_hash()
            except HoldoutIntegrityError as exc:
                raise WorkerGuardrailError(str(exc)) from exc
        spec_path = self.holdout_vault.save_acceptance_spec(spec)
        new_vault_hash = self.holdout_vault.snapshot_integrity_hash()
        self._advance_worker_vault_baselines(prev_vault_hash, new_vault_hash)
        with self._lock:
            self._thread_specs[thread_id] = spec
        run_id = self._ensure_backing_run(thread_id)
        self._emit_event(
            run_id,
            event_type=VERIFICATION_EVENT_SPEC_FROZEN,
            actor="hermes",
            payload={
                "schema_version": VERIFICATION_EVENT_SCHEMA_VERSION,
                "thread_id": thread_id,
                "spec_id": spec.spec_id,
                "spec_hash": spec.content_hash,
                "spec_path": str(spec_path),
                "risk_tier": spec.risk_tier,
                "total_criteria": len(spec.criteria),
                "pilot_checklist_ids": list(spec.pilot_checklist_ids),
                "frozen_by": spec.frozen_by,
            },
        )
        return {
            "frozen": True,
            "spec_hash": spec.content_hash,
            "spec_path": str(spec_path),
            "acceptance_spec": spec.model_dump(mode="json"),
        }

    def run_local_fast_checks(
        self,
        thread_id: str,
        *,
        worker_id: str | None = None,
        branch_name: str | None = None,
        extra_checks: Sequence[FastCheckSpec] = (),
    ) -> LocalFastCheckReport:
        """Run left-shifted local fast checks on a candidate worktree, branch, or workspace."""
        if worker_id and branch_name:
            raise WorkerGuardrailError(
                "Cannot specify both 'worker_id' and 'branch_name' for run_local_fast_checks."
            )
        target_ws = self.workspace_root
        sandbox: SandboxHandle | None = None
        baseline: SandboxBaseline | None = None
        if worker_id:
            record = self.store.get_hermes_worker(worker_id)
            if record is None or record.thread_id != thread_id:
                raise WorkerGuardrailError(f"Unknown worker_id '{worker_id}' for thread.")
            sandbox, baseline = self._resolve_sandbox_and_baseline(record)
            target_ws = sandbox.workspace_path
        elif branch_name:
            target_ws = self._resolve_existing_branch_worktree(branch_name)

        self._assert_vault_and_sandbox_clean(
            thread_id,
            worker_id=worker_id,
            sandbox=sandbox,
            baseline=baseline,
            branch_worktree=target_ws if branch_name else None,
        )

        card = self.holdout_vault.load_launch_card()
        report = execute_local_fast_checks(
            target_ws,
            launch_card=card,
            extra_checks=extra_checks,
            env_root=self.workspace_root,
        )
        run_id = self._ensure_backing_run(thread_id)
        current_round = self._thread_verification_rounds.get(thread_id, 0)
        self._emit_event(
            run_id,
            event_type=VERIFICATION_EVENT_FAST_CHECK_COMPLETED,
            actor="hermes",
            payload={
                "schema_version": VERIFICATION_EVENT_SCHEMA_VERSION,
                "thread_id": thread_id,
                "worker_id": worker_id,
                "branch_name": branch_name,
                "round": current_round,
                "passed": report.passed,
                "duration_ms": report.total_duration_ms,
                "failed_count": sum(1 for c in report.checks if not c.passed),
                "remediation_hints": [
                    c.remediation_hint for c in report.checks if not c.passed and c.remediation_hint
                ],
            },
        )
        return report

    def run_independent_verification(
        self,
        thread_id: str,
        *,
        worker_id: str | None = None,
        branch_name: str | None = None,
        risk_tier: VerificationRiskTier | None = None,
        focus_domains: Sequence[str] = (),
        acceptance_spec_hash: str | None = None,
        driver: str | None = None,
        model: str | None = None,
        timeout_s: int = 600,
        locale: str | None = None,
    ) -> dict[str, Any]:
        """Run fresh-context independent verification with deterministic 2-round stop-loss."""
        if self._closed:
            raise WorkerGuardrailError("WorkerOrchestrator has been shut down.")
        if worker_id and branch_name:
            raise WorkerGuardrailError(
                "Cannot specify both 'worker_id' and 'branch_name' for "
                "run_independent_verification."
            )

        self.holdout_vault.ensure_layout()
        run_id = self._ensure_backing_run(thread_id)
        self._hydrate_verification_state(thread_id)

        target_ws = self.workspace_root
        changed_files: list[str] = []
        sandbox: SandboxHandle | None = None
        baseline: SandboxBaseline | None = None
        audit_base_ref: str = "HEAD"
        if worker_id:
            record = self.store.get_hermes_worker(worker_id)
            if record is None or record.thread_id != thread_id:
                raise WorkerGuardrailError(f"Unknown worker_id '{worker_id}' for thread.")
            sandbox, baseline = self._resolve_sandbox_and_baseline(record)
            target_ws = sandbox.workspace_path
            changed_files = list(record.changed_files)
            if record.base_commit:
                audit_base_ref = record.base_commit
            elif baseline is not None and getattr(baseline, "base_commit", None):
                audit_base_ref = str(baseline.base_commit)
        elif branch_name:
            target_ws = self._resolve_existing_branch_worktree(branch_name)
            audit_base_ref, changed_files = self._resolve_branch_diff_context(target_ws)

        # Pre-verification vault integrity & escaping-symlink gate (blocks tampered vault or
        # symlink exfiltration BEFORE consuming a round or spawning an unmasked verifier).
        self._assert_vault_and_sandbox_clean(
            thread_id,
            worker_id=worker_id,
            sandbox=sandbox,
            baseline=baseline,
            branch_worktree=target_ws if branch_name else None,
            branch_changed_paths=changed_files if branch_name else (),
        )

        spec = self._resolve_acceptance_spec(thread_id, acceptance_spec_hash)
        if acceptance_spec_hash and acceptance_spec_hash.strip() and spec is None:
            raise WorkerGuardrailError(
                f"Unknown or missing frozen acceptance_spec_hash: {acceptance_spec_hash!r}"
            )

        with self._lock:
            used_rounds = self._thread_verification_rounds.get(thread_id, 0)
            failed_rounds = self._thread_failed_verification_rounds.get(thread_id, 0)
            stop_loss_cap = MAX_VERIFICATION_ROUNDS + self._thread_extra_rounds.get(thread_id, 0)
            passed_offset = max(0, used_rounds - failed_rounds)
            max_allowed = passed_offset + stop_loss_cap
            if failed_rounds >= stop_loss_cap:
                last_verdict = self._thread_last_verdicts.get(thread_id, "fail")
                blocked_verdict = last_verdict if last_verdict != "pass" else "fail"
                existing_draft = self._thread_escalation_drafts.get(thread_id)
                if existing_draft is None:
                    existing_draft = self._build_fallback_stop_loss_draft(
                        run_id=run_id,
                        used_rounds=used_rounds,
                        max_allowed=max_allowed,
                        verdict=blocked_verdict,
                    )
                    self._thread_escalation_drafts[thread_id] = existing_draft
                return {
                    "blocked_by_stop_loss": True,
                    "stop_loss_triggered": True,
                    "needs_rework": False,
                    "round_index": used_rounds,
                    "max_rounds": max_allowed,
                    "verdict": blocked_verdict,
                    "error": (
                        f"Independent verification stop-loss cap reached "
                        f"({failed_rounds}/{stop_loss_cap} consecutive non-pass rounds, "
                        f"last_verdict={blocked_verdict}). "
                        "Escalate to Zeus/user before spending more verification budget."
                    ),
                    "escalation_draft": existing_draft,
                }
            next_round = used_rounds + 1
            next_failed_rounds = failed_rounds + 1
            self._thread_verification_rounds[thread_id] = next_round
            self._thread_failed_verification_rounds[thread_id] = next_failed_rounds

        resolved_tier: VerificationRiskTier = (
            risk_tier or (spec.risk_tier if spec is not None else "standard")
        )
        card = self.holdout_vault.load_launch_card()
        require_os_full = (
            card.require_os_holdout_isolation_for_full if card is not None else True
        )
        try:
            iso_plan = build_holdout_isolation_plan(
                self.holdout_vault.root,
                risk_tier=resolved_tier,
                require_os_isolation_for_full=require_os_full,
                bwrap_bin_override=self.config.bwrap_bin_override,
                use_probe=self.config.use_bwrap_probe,
            )
        except HoldoutIsolationError as exc:
            raise WorkerGuardrailError(str(exc)) from exc

        manifest = self.holdout_vault.compute_live_manifest()
        all_holdout = self.holdout_vault.list_holdout_cases(active_only=True)
        selected_holdout = select_holdout_cases_for_tier(
            all_holdout,
            risk_tier=resolved_tier,
            focus_domains=focus_domains,
        )
        artifacts_dir = self.holdout_vault.run_artifacts_dir(run_id) / f"round_{next_round}"
        artifacts_dir.mkdir(parents=True, exist_ok=True)

        verifier_spec = WorkerSpec(
            title=f"Independent Verifier (round {next_round}/{max_allowed})",
            prompt="independent verification",
            worker_role="verifier",
            workspace_isolation="worktree",
            read_only=False,
            driver=driver,
            model=model,
            timeout_s=timeout_s,
            acceptance_spec_hash=spec.content_hash if spec is not None else acceptance_spec_hash,
            verification_round=next_round,
        )
        verifier_driver, resolved_model, verifier_target = self._resolve_driver_target(
            verifier_spec, run_id=run_id
        )

        test_diff_audit = extract_test_diff_audit(target_ws, audit_base_ref)
        test_diff_audit_payload = test_diff_audit.to_payload()

        self._emit_event(
            run_id,
            event_type=VERIFICATION_EVENT_ROUND_STARTED,
            actor="hermes",
            payload={
                "schema_version": VERIFICATION_EVENT_SCHEMA_VERSION,
                "thread_id": thread_id,
                "worker_id": worker_id,
                "branch_name": branch_name,
                "round": next_round,
                "max_rounds": max_allowed,
                "risk_tier": resolved_tier,
                "verifier_driver": verifier_driver.name,
                "verifier_model": resolved_model,
                "holdout_count": len(selected_holdout),
                "isolation_level": iso_plan.isolation_level,
                "test_diff_audit_files_count": test_diff_audit.total_modified_test_files,
                "has_existing_test_mutations": test_diff_audit.has_existing_test_mutations,
            },
        )

        use_staged_artifacts = verifier_driver.name in _WORKSPACE_SCOPED_VERIFIER_DRIVERS
        staging_rel = f".olympus/verifier_artifacts/{run_id}_round_{next_round}"
        staging_dir: Path | None = (
            (target_ws / staging_rel).resolve() if use_staged_artifacts else None
        )
        turn_artifacts_dir = staging_dir if staging_dir is not None else artifacts_dir
        turn_write_scope = (
            [staging_rel] if use_staged_artifacts else [str(artifacts_dir.resolve())]
        )

        started = time.monotonic()
        det_items, det_findings, det_artifacts = run_deterministic_holdout_commands(
            target_ws,
            selected_holdout,
            artifacts_dir=artifacts_dir,
            env_root=self.workspace_root,
        )
        resolved_locale = normalize_locale(locale)
        user_request_text: str | None = None
        try:
            if resolved_locale is None:
                thread_record = self.store.get_hermes_thread(thread_id)
                if thread_record is not None:
                    resolved_locale = normalize_locale(thread_record.locale)
            thread_messages = self.store.list_hermes_messages(thread_id)
            user_texts = [
                msg.content.strip()
                for msg in thread_messages
                if msg.role == "user" and msg.content.strip()
            ]
            if user_texts:
                user_request_text = "\n".join(user_texts[-10:])
        except Exception:  # noqa: BLE001 - verification still falls back to acceptance_spec
            pass

        sys_prompt, usr_prompt = build_verifier_prompts(
            project_slug=self.project_slug,
            run_id=run_id,
            round_index=next_round,
            risk_tier=resolved_tier,
            acceptance_spec=spec,
            launch_card=card,
            holdout_cases=selected_holdout,
            artifacts_dir=turn_artifacts_dir,
            changed_files=changed_files,
            deterministic_holdout_items=det_items,
            test_diff_audit=test_diff_audit_payload,
            locale=resolved_locale,
            user_request=user_request_text,
        )

        verifier_actor = f"hermes_verifier:round_{next_round}"
        self.store.reserve_llm_call(
            run_id,
            actor=verifier_actor,
            purpose=f"independent_verification_round_{next_round}",
        )
        raw_output = ""
        outcome: TurnOutcome | None = None
        pre_workspace_snapshot = _snapshot_verifier_workspace(target_ws)
        olympus_dir_existed = (target_ws / ".olympus").exists()
        if staging_dir is not None:
            staging_dir.mkdir(parents=True, exist_ok=True)
        try:
            turn_request = DriverTurnRequest(
                workspace_path=target_ws,
                env_root=self.workspace_root,
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                actor=verifier_actor,
                task_id=f"verify-{run_id}-r{next_round}",
                read_only=False,
                strict_scope=True,
                write_scope=turn_write_scope,
                forbidden_globs=[],
                timeout_seconds=float(timeout_s) if timeout_s else None,
                trace_path=artifacts_dir / "verifier_trace.jsonl",
                model=resolved_model,
                pi_provider=verifier_target.effective_pi_provider(),
                thinking_level=verifier_target.thinking_level,
                context_window=(
                    verifier_target.context_window or self.execution_drivers.context_window
                ),
                masked_host_paths=[],
                strip_olympus_home=False,
                # _snapshot_verifier_workspace + _check_and_restore_verifier_workspace_mutations
                # is the authoritative git-aware verifier workspace mutation gate (ignoring
                # gitignored runtime artifacts like SQLite -shm/-wal while deterministically
                # reverting and reporting real repo edits).
                skip_diff_gate=True,
            )
            outcome = verifier_driver.run_turn(turn_request)
            raw_output = outcome.final_content or ""
            if not raw_output and not outcome.completed and outcome.stop_reason:
                det_findings.append(
                    VerificationFinding(
                        severity="blocking",
                        title="Independent verifier driver did not complete",
                        description=(
                            "External verifier stopped without output "
                            f"(stop_reason={outcome.stop_reason})."
                        ),
                        repro_steps=[
                            (
                                f"Inspect verifier trace at "
                                f"'{artifacts_dir / 'verifier_trace.jsonl'}' "
                                f"for actor '{verifier_actor}'."
                            ),
                            f"Review external verifier stop_reason: {outcome.stop_reason}.",
                        ],
                        remediation_hint=(
                            "Resolve the external verifier driver error or timeout indicated by "
                            "stop_reason and re-run independent verification."
                        ),
                    )
                )
            self.store.settle_llm_call(
                run_id,
                actor=verifier_actor,
                input_tokens=outcome.total_input_tokens,
                output_tokens=outcome.total_output_tokens,
                cancelled=False,
            )
        except Exception as exc:  # noqa: BLE001
            self.store.settle_llm_call(run_id, actor=verifier_actor, cancelled=True)
            raw_output = ""
            det_findings.append(
                parse_verifier_receipt_output(
                    "",
                    run_id=run_id,
                    project_slug=self.project_slug,
                    round_index=next_round,
                    max_rounds=max_allowed,
                    risk_tier=resolved_tier,
                    acceptance_spec_hash=(
                        spec.content_hash if spec is not None else acceptance_spec_hash
                    ),
                    holdout_manifest_hash=manifest.content_hash,
                    isolation_level=iso_plan.isolation_level,
                    verifier_driver=verifier_driver.name,
                    verifier_model=resolved_model,
                    unavailable_dep_names=(),
                    artifacts_dir=artifacts_dir,
                )[0].findings[0].model_copy(
                    update={
                        "title": f"Independent verifier driver execution failed: {exc}",
                        "description": str(exc),
                    }
                )
            )
        finally:
            if staging_dir is not None:
                reap_active_vision_qa_sessions(staging_dir)
                _harvest_staged_verifier_artifacts(staging_dir, artifacts_dir)
                if raw_output:
                    raw_output = _rewrite_staged_artifact_paths(
                        raw_output,
                        target_ws=target_ws,
                        staging_rel=staging_rel,
                        staging_dir=staging_dir,
                        canonical_dir=artifacts_dir,
                    )
                _cleanup_verifier_staging_dir(
                    target_ws,
                    staging_dir,
                    olympus_existed=olympus_dir_existed,
                )
            reap_active_vision_qa_sessions(artifacts_dir)
            if pre_workspace_snapshot is not None:
                post_workspace_snapshot = _snapshot_verifier_workspace(target_ws)
                if post_workspace_snapshot is not None:
                    mutation_finding = _check_and_restore_verifier_workspace_mutations(
                        target_ws,
                        pre_snapshot=pre_workspace_snapshot,
                        post_snapshot=post_workspace_snapshot,
                    )
                    if mutation_finding is not None:
                        det_findings.append(mutation_finding)

        elapsed_ms = int((time.monotonic() - started) * 1000)
        unavail_names = (
            [d.name for d in card.unavailable_external_deps] if card is not None else []
        )
        budget_ratio = self._compute_budget_ratio(thread_id)
        receipt, warnings = parse_verifier_receipt_output(
            raw_output,
            run_id=run_id,
            project_slug=self.project_slug,
            round_index=next_round,
            max_rounds=max_allowed,
            risk_tier=resolved_tier,
            acceptance_spec_hash=spec.content_hash if spec is not None else acceptance_spec_hash,
            holdout_manifest_hash=manifest.content_hash,
            isolation_level=iso_plan.isolation_level,
            verifier_driver=verifier_driver.name,
            verifier_model=resolved_model,
            unavailable_dep_names=unavail_names,
            artifacts_dir=artifacts_dir,
            acceptance_spec=spec,
            required_holdout_cases=selected_holdout,
            deterministic_holdout_items=det_items,
            deterministic_holdout_findings=det_findings,
            deterministic_artifact_paths=det_artifacts,
            duration_ms=elapsed_ms,
            budget_ratio=budget_ratio,
        )
        receipt_path = self.holdout_vault.save_receipt(receipt)
        with self._lock:
            self._thread_last_verdicts[thread_id] = receipt.verdict
            if receipt.verdict == "pass":
                self._thread_failed_verification_rounds[thread_id] = 0
                self._thread_extra_rounds[thread_id] = 0
                self._thread_escalation_drafts.pop(thread_id, None)
                self._thread_last_passed_receipts[thread_id] = {
                    "round_index": next_round,
                    "verdict": receipt.verdict,
                    "receipt_path": str(receipt_path),
                    "receipt_hash": receipt.content_hash,
                    "receipt_summary": receipt.summary,
                    "artifact_paths": list(receipt.artifact_paths),
                    "acceptance_passed": receipt.acceptance_passed,
                    "acceptance_total": receipt.acceptance_total,
                    "holdout_passed": receipt.holdout_passed,
                    "holdout_total": receipt.holdout_total,
                }
            else:
                self._thread_last_passed_receipts.pop(thread_id, None)

        self._emit_event(
            run_id,
            event_type=VERIFICATION_EVENT_ROUND_COMPLETED,
            actor="hermes",
            payload={
                "schema_version": VERIFICATION_EVENT_SCHEMA_VERSION,
                "thread_id": thread_id,
                "worker_id": worker_id,
                "branch_name": branch_name,
                "round": next_round,
                "max_rounds": max_allowed,
                "verdict": receipt.verdict,
                "blocking_count": len(receipt.blocking_findings),
                "advisory_count": len(receipt.advisory_findings),
                "unverified_count": len(receipt.unverified_items),
                "acceptance_total": receipt.acceptance_total,
                "acceptance_passed": receipt.acceptance_passed,
                "acceptance_failed": receipt.acceptance_failed,
                "acceptance_unverified": receipt.acceptance_unverified,
                "holdout_passed": receipt.holdout_passed,
                "holdout_failed": receipt.holdout_failed,
                "holdout_total": receipt.holdout_total,
                "isolation_level": receipt.isolation_level,
                "isolation_mode": receipt.isolation_mode,
                "artifact_paths": list(receipt.artifact_paths),
                "receipt_path": str(receipt_path),
                "receipt_hash": receipt.content_hash,
                "duration_ms": elapsed_ms,
                "budget_ratio": budget_ratio,
            },
        )

        if is_passing_verification_verdict(receipt.verdict):
            self._capture_post_delivery_to_nyx(
                thread_id=thread_id,
                run_id=run_id,
                receipt=receipt,
                spec=spec,
                changed_files=changed_files,
            )

        stop_loss_triggered = False
        escalation_draft: dict[str, Any] | None = None
        if receipt.verdict != "pass" and next_failed_rounds >= stop_loss_cap:
            stop_loss_triggered = True
            if self.active_worker_ids(thread_id=thread_id):
                self.cancel_all_active(
                    thread_id=thread_id,
                    reason=(
                        "Independent verification 2-round stop-loss triggered "
                        f"(verdict={receipt.verdict})"
                    ),
                )
            escalation_draft = build_stop_loss_escalation_draft(
                receipt,
                receipt_path=receipt_path,
                acceptance_spec_hash=receipt.acceptance_spec_hash,
            )
            with self._lock:
                self._thread_escalation_drafts[thread_id] = escalation_draft
            self._emit_event(
                run_id,
                event_type=VERIFICATION_EVENT_STOP_LOSS_ESCALATED,
                actor="hermes",
                payload={
                    "schema_version": VERIFICATION_EVENT_SCHEMA_VERSION,
                    "thread_id": thread_id,
                    "round": next_round,
                    "max_rounds": max_allowed,
                    "verdict": receipt.verdict,
                    "escalation_id": None,
                    "receipt_path": str(receipt_path),
                    "receipt_hash": receipt.content_hash,
                    "blocking_summary": [f.title for f in receipt.blocking_findings[:5]],
                    "unverified_summary": [
                        f"{item.item_id}: {item.title}"
                        for item in receipt.unverified_items[:10]
                    ],
                    "artifact_paths": list(receipt.artifact_paths),
                },
            )

        return {
            "round_index": next_round,
            "max_rounds": max_allowed,
            "verdict": receipt.verdict,
            "needs_rework": receipt.verdict != "pass" and not stop_loss_triggered,
            "verification_complete": receipt.verdict == "pass",
            "receipt_summary": receipt.summary,
            "receipt_hash": receipt.content_hash,
            "artifact_paths": list(receipt.artifact_paths),
            "receipt": receipt.model_dump(mode="json"),
            "receipt_path": str(receipt_path),
            "warnings": warnings,
            "stop_loss_triggered": stop_loss_triggered,
            "escalation_draft": escalation_draft,
            "test_diff_audit": test_diff_audit_payload,
        }

    def _capture_post_delivery_to_nyx(
        self,
        *,
        thread_id: str,
        run_id: str,
        receipt: VerificationReceipt,
        spec: AcceptanceSpec | None,
        changed_files: Sequence[str],
    ) -> None:
        """Deterministically capture verified delivery + Argus red-to-green lessons into Nyx.

        Failures are caught and logged as structured warnings; never blocks main delivery.
        """
        try:
            resolved_files = list(changed_files)
            if not resolved_files:
                seen_files: set[str] = set()
                for worker in self.store.list_hermes_workers(thread_id=thread_id, limit=50):
                    for path_str in worker.changed_files:
                        if path_str and path_str not in seen_files:
                            seen_files.add(path_str)
                            resolved_files.append(path_str)

            goal_summary = ""
            if spec is not None and spec.task_summary.strip():
                goal_summary = spec.task_summary.strip()
            elif receipt.summary.strip():
                goal_summary = receipt.summary.strip()
            else:
                try:
                    run_rec = self.store.get_run(run_id)
                    goal_summary = str(
                        run_rec.get("user_prompt") or run_rec.get("goal") or ""
                    ).strip()
                except Exception:  # noqa: BLE001
                    goal_summary = ""

            commit_sha: str | None = None
            if _has_git_head(self.workspace_root):
                try:
                    proc = subprocess.run(
                        ["git", "rev-parse", "--short=12", "HEAD"],
                        cwd=str(self.workspace_root),
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=5,
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        commit_sha = proc.stdout.strip()
                except (OSError, subprocess.SubprocessError):
                    commit_sha = None

            prior_receipts = self.holdout_vault.list_receipts(run_id)
            vault = NyxVault(self.holdout_vault.olympus_home)
            capture_verified_delivery(
                vault,
                receipt=receipt,
                goal_summary=goal_summary,
                changed_files=resolved_files,
                commit_sha=commit_sha,
                project_name=self.workspace_root.name,
                project_root=self.workspace_root,
                prior_receipts=prior_receipts,
            )
        except Exception as exc:  # noqa: BLE001 - capture must never fail verification delivery
            logger.warning(
                "Nyx post-delivery capture failed (non-blocking) "
                "project=%s run=%s receipt=%s round=%d: %s",
                self.project_slug,
                run_id,
                receipt.receipt_id,
                receipt.round_index,
                exc,
            )

    def active_worker_ids(self, *, thread_id: str | None = None) -> list[str]:
        with self._lock:
            return sorted(
                wid
                for wid, live in self._active.items()
                if thread_id is None or live.thread_id == thread_id
            )

    def _resolve_benchmark_guard_workspace(
        self,
        thread_id: str,
        worker_id: str | None = None,
    ) -> tuple[Path, Path | None]:
        """Resolve a containment-checked workspace (and optional host_root) for benchmark_guard."""
        if not worker_id:
            with self._lock:
                for live in self._active.values():
                    if (
                        not live.read_only
                        and live.sandbox is not None
                        and live.sandbox.workspace_path.resolve() == self.workspace_root
                    ):
                        raise WorkerGuardrailError(
                            f"Cannot run benchmark_guard on workspace_root while mutable "
                            f"shared worker '{live.worker_id}' is active; "
                            "wait for completion first."
                        )
            return self.workspace_root, None
        cleaned_wid = worker_id.strip()
        worktree_path: Path | None = None
        with self._lock:
            if cleaned_wid in self._active:
                raise WorkerGuardrailError(
                    f"Worker '{cleaned_wid}' is still running; wait for completion before "
                    "running benchmark_guard."
                )
            if cleaned_wid in self._retained:
                handle, _baseline = self._retained[cleaned_wid]
                worktree_path = handle.workspace_path.resolve()
        record = self.store.get_hermes_worker(cleaned_wid)
        if record is None:
            raise WorkerGuardrailError(f"Worker '{cleaned_wid}' was not found.")
        if record.thread_id != thread_id:
            raise WorkerGuardrailError(
                f"Worker '{cleaned_wid}' does not belong to thread '{thread_id}'."
            )
        if worktree_path is None:
            if not record.worktree_path:
                raise WorkerGuardrailError(
                    f"Worker '{cleaned_wid}' does not have an isolated worktree."
                )
            worktree_path = Path(record.worktree_path).resolve()

        sandbox_root = self._sandbox_root().resolve()
        if worktree_path != self.workspace_root and not worktree_path.is_relative_to(sandbox_root):
            raise WorkerGuardrailError(
                f"Worker worktree '{worktree_path}' escapes sandbox root '{sandbox_root}'."
            )
        if not worktree_path.is_dir():
            raise WorkerGuardrailError(
                f"Worker worktree '{worktree_path}' does not exist."
            )
        host_root = self.workspace_root if worktree_path != self.workspace_root else None
        return worktree_path, host_root

    @staticmethod
    def _compute_speedup_pct(
        direction: BenchmarkDirection,
        baseline: float,
        current: float | None,
    ) -> float | None:
        if current is None or baseline == 0:
            return None
        delta = (baseline - current) if direction == "lower_is_better" else (current - baseline)
        return round(delta / abs(baseline) * 100.0, 4)

    def benchmark_guard_freeze(
        self,
        thread_id: str,
        *,
        frozen_paths: Sequence[str],
        command: str | Sequence[str],
        metric_regex: str,
        direction: BenchmarkDirection = "lower_is_better",
        equivalence_cmd: str | Sequence[str] | None = None,
        worker_id: str | None = None,
        timeout_s: int = 60,
        require_fs_isolation: bool = True,
    ) -> dict[str, Any]:
        """Freeze benchmark harness paths (SHA-256), create git checkpoint, and run baseline."""
        if direction not in ("lower_is_better", "higher_is_better"):
            raise ValueError(
                f"direction must be 'lower_is_better' or 'higher_is_better', got {direction!r}"
            )
        cleaned_paths = [str(p).strip() for p in frozen_paths if str(p).strip()]
        if not cleaned_paths:
            raise ValueError("frozen_paths must be a non-empty list of repo-relative paths.")
        clamped_timeout = max(1, min(int(timeout_s), 600))
        with self._promotion_lock:
            target_ws, host_root = self._resolve_benchmark_guard_workspace(
                thread_id, worker_id=worker_id
            )
            run_id = self._ensure_backing_run(thread_id)
            session = BenchmarkGuardSession(
                require_fs_isolation=require_fs_isolation,
                timeout_s=clamped_timeout,
            )
            try:
                receipt = session.freeze_baseline(
                    target_ws,
                    frozen_paths=cleaned_paths,
                    command=command,
                    direction=direction,
                    metric_regex=metric_regex,
                    host_root=host_root,
                    equivalence_cmd=equivalence_cmd,
                )
            except (BenchmarkGuardError, ValueError, OSError) as exc:
                raise WorkerGuardrailError(f"benchmark_guard_freeze failed: {exc}") from exc

            guard_id = new_id("bguard")
            entry = _ThreadBenchmarkGuard(
                guard_id=guard_id,
                thread_id=thread_id,
                workspace=target_ws,
                direction=direction,
                session=session,
                worker_id=worker_id.strip() if worker_id and worker_id.strip() else None,
            )
            with self._lock:
                self._benchmark_guards[guard_id] = entry
                self._thread_latest_guard_id[thread_id] = guard_id

        payload: dict[str, Any] = {
            "ok": True,
            "guard_id": guard_id,
            "run_id": run_id,
            "worker_id": entry.worker_id,
            **receipt.model_dump(mode="json"),
        }
        self._emit_event(
            run_id,
            event_type="benchmark_guard.frozen",
            actor="hermes_orchestrator",
            payload={
                "thread_id": thread_id,
                "guard_id": guard_id,
                "worker_id": entry.worker_id,
                "workspace": receipt.workspace,
                "baseline_commit": receipt.baseline_commit,
                "baseline_metric": receipt.baseline_metric,
                "direction": receipt.direction,
                "isolation_level": receipt.isolation_level,
                "frozen_paths": sorted(receipt.frozen_hashes.keys()),
            },
        )
        return payload

    def benchmark_guard_evaluate(
        self,
        thread_id: str,
        *,
        guard_id: str | None = None,
        equivalence_cmd: str | Sequence[str] | None = None,
        hypothesis: str = "",
    ) -> dict[str, Any]:
        """Run tamper check, equivalence tests, and benchmark; deterministically keep/revert."""
        with self._lock:
            resolved_id = (
                guard_id.strip()
                if guard_id and guard_id.strip()
                else self._thread_latest_guard_id.get(thread_id)
            )
            entry = self._benchmark_guards.get(resolved_id) if resolved_id else None
        if entry is None:
            raise WorkerGuardrailError(
                "No frozen benchmark guard session found for this thread. "
                "Call benchmark_guard_freeze first."
            )
        if entry.thread_id != thread_id:
            raise WorkerGuardrailError(
                f"Benchmark guard '{entry.guard_id}' does not belong to thread '{thread_id}'."
            )
        with self._promotion_lock:
            if not entry.workspace.is_dir():
                raise WorkerGuardrailError(
                    f"Benchmark guard workspace '{entry.workspace}' no longer exists "
                    "(it may have been cleaned up after worker promotion)."
                )
            with self._lock:
                if entry.worker_id and entry.worker_id in self._active:
                    raise WorkerGuardrailError(
                        f"Worker '{entry.worker_id}' is still running; wait for completion "
                        "before calling benchmark_guard_evaluate."
                    )
                for live in self._active.values():
                    if (
                        not live.read_only
                        and live.sandbox is not None
                        and live.sandbox.workspace_path.resolve() == entry.workspace
                    ):
                        raise WorkerGuardrailError(
                            f"Cannot evaluate benchmark_guard while mutable worker "
                            f"'{live.worker_id}' is active in '{entry.workspace}'."
                        )
            run_id = self._ensure_backing_run(thread_id)
            try:
                receipt = entry.session.evaluate_and_decide(
                    equivalence_cmd=equivalence_cmd,
                    hypothesis=hypothesis,
                )
            except (BenchmarkGuardError, ValueError, OSError) as exc:
                raise WorkerGuardrailError(f"benchmark_guard_evaluate failed: {exc}") from exc

        speedup_pct = self._compute_speedup_pct(
            entry.direction,
            receipt.baseline,
            receipt.current,
        )
        cleaned_hyp = hypothesis.strip()
        payload: dict[str, Any] = {
            "ok": receipt.decision != "tamper_rejected",
            "guard_id": entry.guard_id,
            "run_id": run_id,
            "worker_id": entry.worker_id,
            "direction": entry.direction,
            "hypothesis": cleaned_hyp,
            "speedup_pct": speedup_pct,
            **receipt.model_dump(mode="json"),
        }
        self._emit_event(
            run_id,
            event_type="benchmark_guard.evaluated",
            actor="hermes_orchestrator",
            payload={
                "thread_id": thread_id,
                "guard_id": entry.guard_id,
                "worker_id": entry.worker_id,
                "direction": entry.direction,
                "hypothesis": cleaned_hyp,
                "decision": receipt.decision,
                "round_index": receipt.round_index,
                "baseline": receipt.baseline,
                "best": receipt.best,
                "current": receipt.current,
                "delta_pct": receipt.delta_pct,
                "speedup_pct": speedup_pct,
                "checkpoint_commit": receipt.checkpoint_commit,
                "tampered_paths": list(receipt.tampered_paths),
                "equivalence_passed": receipt.equivalence_passed,
                "reason": receipt.reason,
            },
        )
        return payload

    def budget_summary(self, thread_id: str) -> dict[str, Any] | None:
        with self._lock:
            run_id = self._thread_runs.get(thread_id)
            if run_id is None:
                run_id = self._find_persisted_run_id(thread_id)
                if run_id is not None:
                    self._thread_runs[thread_id] = run_id
        if run_id is None:
            return None
        try:
            snap = self.store.get_run(run_id)
        except Exception:  # noqa: BLE001
            return None
        policy = snap["budget_policy"]
        ledger = snap["budget_ledger"]
        return {
            "run_id": run_id,
            "llm_calls_used": ledger.llm_calls_used,
            "llm_calls_reserved": ledger.llm_calls_reserved,
            "max_llm_calls": policy.max_llm_calls,
            "total_tokens": ledger.total_tokens,
        }

    def shutdown(self, *, wait: bool = True) -> None:
        handles_to_cancel: list[tuple[ActiveTurnHandle, str]] = []
        affected_runs: dict[str, str] = {}
        with self._lock:
            self._closed = True
            active_copy = list(self._active.values())
            for live in active_copy:
                live.cancel_requested = True
                if not live.cancel_reason:
                    live.cancel_reason = "WorkerOrchestrator shutting down"
                affected_runs.setdefault(live.run_id, live.cancel_reason)
                if live.timer is not None:
                    live.timer.cancel()
                if live.handle is not None:
                    handles_to_cancel.append((live.handle, live.cancel_reason))
        for handle, reason in handles_to_cancel:
            with suppress(Exception):
                handle.cancel(reason=reason)
        self._pool.shutdown(wait=wait, cancel_futures=not wait)
        for run_id, reason in affected_runs.items():
            self._mark_backing_run_paused(run_id, reason=reason)


def _file_sha256_or_none(path: Path) -> str | None:
    try:
        if path.is_symlink():
            return f"symlink:{os.readlink(path)}"
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


@dataclass(frozen=True)
class _VerifierWorkspaceSnapshot:
    mode: Literal["git", "fs"]
    entries: dict[str, tuple[str, str | None]]


def _is_ignored_verifier_rel(rel_path: str) -> bool:
    return any(part in IGNORED_DIR_NAMES for part in PurePosixPath(rel_path).parts)


def _has_git_head(workspace: Path) -> bool:
    if not is_git_repo(workspace):
        return False
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=workspace,
            capture_output=True,
            check=False,
            timeout=10,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _git_path_in_head(workspace: Path, rel_path: str) -> bool:
    try:
        proc = subprocess.run(
            ["git", "cat-file", "-e", f"HEAD:{rel_path}"],
            cwd=workspace,
            capture_output=True,
            check=False,
            timeout=10,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _unlink_and_prune_empty_parents(workspace: Path, rel_path: str) -> bool:
    """Remove a newly created file/symlink inside ``workspace`` and prune empty parent dirs."""
    ws_resolved = workspace.resolve()
    pure = PurePosixPath(rel_path.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts:
        return False
    target = workspace / rel_path
    try:
        parent_resolved = target.parent.resolve()
        if parent_resolved != ws_resolved and not parent_resolved.is_relative_to(ws_resolved):
            return False
    except OSError:
        return False
    removed = False
    try:
        if target.is_symlink() or target.is_file():
            target.unlink()
            removed = True
        elif target.is_dir():
            shutil.rmtree(target)
            removed = True
    except OSError:
        return False
    if removed:
        parent = target.parent
        while parent != workspace:
            try:
                if (
                    not parent.resolve().is_relative_to(ws_resolved)
                    or parent.resolve() == ws_resolved
                ):
                    break
                parent.rmdir()
                parent = parent.parent
            except OSError:
                break
    return removed


def _harvest_staged_verifier_artifacts(staging_dir: Path, canonical_dir: Path) -> None:
    """Move non-escaping regular files from workspace staging dir into canonical artifacts_dir."""
    if not staging_dir.exists():
        return
    staging_root = staging_dir.resolve()
    canonical_dir.mkdir(parents=True, exist_ok=True)
    for item in sorted(staging_root.rglob("*")):
        if item.is_symlink() or not item.is_file():
            continue
        try:
            resolved = item.resolve()
            if not resolved.is_relative_to(staging_root):
                continue
            rel = resolved.relative_to(staging_root)
        except OSError:
            continue
        dest = canonical_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with suppress(OSError):
            shutil.copy2(resolved, dest)


def _rewrite_staged_artifact_paths(
    raw_output: str,
    *,
    target_ws: Path,
    staging_rel: str,
    staging_dir: Path,
    canonical_dir: Path,
) -> str:
    """Rewrite staged artifact paths in verifier JSON/text output to canonical artifacts_dir."""
    canonical_str = str(canonical_dir.resolve())
    candidates = sorted(
        {str(staging_dir), str(target_ws / staging_rel), staging_rel},
        key=len,
        reverse=True,
    )
    updated = raw_output
    for candidate in candidates:
        if candidate:
            updated = updated.replace(candidate, canonical_str)
    return updated


def _cleanup_verifier_staging_dir(
    target_ws: Path,
    staging_dir: Path,
    *,
    olympus_existed: bool,
) -> None:
    """Remove temporary workspace-local verifier staging dir and empty parent scaffolding."""
    shutil.rmtree(staging_dir, ignore_errors=True)
    verifier_artifacts_root = target_ws / ".olympus" / "verifier_artifacts"
    with suppress(OSError):
        verifier_artifacts_root.rmdir()
    if not olympus_existed:
        with suppress(OSError):
            (target_ws / ".olympus").rmdir()


def _snapshot_verifier_workspace(workspace: Path) -> _VerifierWorkspaceSnapshot | None:
    """Snapshot tracked + untracked workspace state for git-HEAD, unborn-HEAD, and non-git repos."""
    if _has_git_head(workspace):
        try:
            proc = subprocess.run(
                ["git", "status", "--porcelain=v1", "-uall", "-z"],
                cwd=workspace,
                capture_output=True,
                check=False,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        raw_entries = proc.stdout.split(b"\x00")
        snapshot: dict[str, tuple[str, str | None]] = {}
        idx = 0
        while idx < len(raw_entries):
            entry = raw_entries[idx]
            idx += 1
            if not entry or len(entry) < 4:
                continue
            xy = entry[:2].decode("utf-8", errors="replace")
            rel_path = entry[3:].decode("utf-8", errors="replace")
            if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
                orig_path = (
                    raw_entries[idx].decode("utf-8", errors="replace")
                    if idx < len(raw_entries)
                    else ""
                )
                idx += 1
                if orig_path:
                    snapshot[orig_path] = (xy, _file_sha256_or_none(workspace / orig_path))
            if xy == "!!":
                continue
            if xy == "??" and _is_ignored_verifier_rel(rel_path):
                continue
            snapshot[rel_path] = (xy, _file_sha256_or_none(workspace / rel_path))
        return _VerifierWorkspaceSnapshot(mode="git", entries=snapshot)

    try:
        fps = _workspace_fingerprints(workspace)
    except OSError:
        return None
    return _VerifierWorkspaceSnapshot(
        mode="fs",
        entries={rel: ("FS", fp) for rel, fp in fps.items()},
    )


def _restore_verifier_workspace_paths(
    workspace: Path,
    newly_dirty_paths: Sequence[str],
    post_snapshot: _VerifierWorkspaceSnapshot,
) -> list[str]:
    """Restore files newly dirtied or created during verification without touching pre-dirty."""
    if not newly_dirty_paths:
        return []
    restored: list[str] = []
    if post_snapshot.mode == "fs":
        if is_git_repo(workspace):
            with suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    [
                        "git",
                        "rm",
                        "--cached",
                        "-f",
                        "--ignore-unmatch",
                        "--",
                        *newly_dirty_paths,
                    ],
                    cwd=workspace,
                    capture_output=True,
                    check=False,
                    timeout=15,
                )
        for rel_path in newly_dirty_paths:
            if _unlink_and_prune_empty_parents(workspace, rel_path):
                restored.append(rel_path)
        return restored

    post_entries = post_snapshot.entries
    newly_untracked = [
        p for p in newly_dirty_paths if p in post_entries and post_entries[p][0] == "??"
    ]
    newly_tracked = [
        p for p in newly_dirty_paths if p in post_entries and post_entries[p][0] != "??"
    ]
    staged_paths = [
        p for p in newly_tracked if post_entries[p][0][0] != " "
    ]
    if staged_paths:
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["git", "reset", "HEAD", "--", *staged_paths],
                cwd=workspace,
                capture_output=True,
                check=False,
                timeout=15,
            )
    for rel_path in newly_tracked:
        if _git_path_in_head(workspace, rel_path):
            try:
                proc = subprocess.run(
                    ["git", "checkout", "--", rel_path],
                    cwd=workspace,
                    capture_output=True,
                    check=False,
                    timeout=15,
                )
                if proc.returncode == 0:
                    restored.append(rel_path)
            except (OSError, subprocess.SubprocessError):
                continue
        elif _unlink_and_prune_empty_parents(workspace, rel_path):
            restored.append(rel_path)

    for rel_path in newly_untracked:
        if _unlink_and_prune_empty_parents(workspace, rel_path):
            restored.append(rel_path)
    return restored


def _check_and_restore_verifier_workspace_mutations(
    workspace: Path,
    *,
    pre_snapshot: _VerifierWorkspaceSnapshot,
    post_snapshot: _VerifierWorkspaceSnapshot,
) -> VerificationFinding | None:
    """Detect and restore tracked or untracked mutations introduced during verification."""
    pre_entries = pre_snapshot.entries
    post_entries = post_snapshot.entries
    newly_dirty = sorted(p for p in post_entries if p not in pre_entries)
    modified_dirty = sorted(
        p for p in post_entries if p in pre_entries and post_entries[p] != pre_entries[p]
    )
    reverted_dirty = sorted(p for p in pre_entries if p not in post_entries)
    mutated = sorted(set(newly_dirty) | set(modified_dirty) | set(reverted_dirty))
    if not mutated:
        return None

    restored = _restore_verifier_workspace_paths(workspace, newly_dirty, post_snapshot)
    parts = [
        "Independent verifier mutated repository workspace files during verification: "
        + ", ".join(mutated)
        + "."
    ]
    if restored:
        parts.append(
            "Automatically restored/removed newly mutated files: "
            + ", ".join(restored)
            + "."
        )
    if modified_dirty or reverted_dirty:
        pre_dirty_changed = sorted(set(modified_dirty) | set(reverted_dirty))
        parts.append(
            "Pre-existing files were altered and not overwritten by rollback: "
            + ", ".join(pre_dirty_changed)
            + "."
        )
    return VerificationFinding(
        severity="blocking",
        title="verifier_workspace_mutation: Independent verifier mutated workspace files",
        description=" ".join(parts),
        repro_steps=[
            f"Run independent verification against workspace '{workspace}'.",
            "Compare tracked and untracked workspace state before and after the verifier turn.",
        ],
        remediation_hint=(
            "The Independent Verifier must treat repository source files as strictly read-only "
            "and write runtime logs/screenshots only inside artifacts_dir."
        ),
        related_item_id="verifier_workspace_mutation",
    )

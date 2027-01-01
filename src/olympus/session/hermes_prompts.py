"""Hermes core contracts, config, prompt templates, and deterministic tool schemas."""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import Field

from olympus.core.contracts import (
    HermesDispatchedRun,
    HermesDispatchMode,
    StrictModel,
)
from olympus.harness.driver import ExecutionDriversConfig
from olympus.memory.contracts import PreTurnRecallConfig
from olympus.providers.base import ToolSpec
from olympus.session.stall_guard import DEFAULT_SAFETY_MAX_STEPS
from olympus.session.worker_orchestrator import WorkerOrchestratorConfig

WorkspaceModeName = Literal["brownfield", "greenfield", "spec_only"]
TaskTypeName = Literal["feature", "fix", "refactor", "blueprint"]
ScopeEnforcement = Literal["advisory", "strict"]


@runtime_checkable
class RunExecutionTracker(Protocol):
    """Read-only live execution probe injected by ``RunExecutionManager``."""

    def is_running(self, run_id: str) -> bool: ...

    def active_run_ids(self) -> list[str]: ...

    def get_state(self, run_id: str) -> Mapping[str, Any] | None: ...

_READ_ONLY_WORKSPACE_TOOLS: frozenset[str] = frozenset(
    {"read_file", "glob_files", "grep_files"}
)
_HERMES_CONTROL_TOOLS: frozenset[str] = frozenset(
    {"list_workflows", "dispatch_run", "list_runs", "get_run_receipt"}
)
_ORCHESTRATOR_CONTROL_TOOLS: frozenset[str] = frozenset(
    {
        "update_plan",
        "spawn_worker",
        "check_workers",
        "cancel_worker",
        "promote_worker_changes",
        "deliver_worker_branch",
        "watch_pr_ci",
        "prepare_acceptance_spec",
        "run_local_fast_checks",
        "run_independent_verification",
        "benchmark_guard_freeze",
        "benchmark_guard_evaluate",
    }
)
_COLD_RECONCILE_REASON = "service_restarted_without_live_executor"
_ALLOWED_HERMES_TOOLS: frozenset[str] = _READ_ONLY_WORKSPACE_TOOLS | _HERMES_CONTROL_TOOLS
_HERMES_ORCHESTRATOR_PROMPT_ADDENDUM = """## Project Orchestrator Mode (Active)
You are the single project Orchestrator. You still NEVER edit files or run shell commands yourself.
Instead, you coordinate **Rail -> Fence** (Hermes + `pstack/*.md` Markdown Skills + deterministic
physical primitives) as the PRIMARY default execution path, paired with first-class alignment:
1. **Default Execution Path (`Rail -> Fence`: Skills + Physical Primitives)**:
   - For ordinary natural-language coding, bugfix, feature/refactor, performance optimization, and
     dual-approach bake-off requests, execute DIRECTLY with built-in `pstack/*.md` Skills
     (`spawn_worker.skill_refs`) + deterministic physical primitives rather than routing into
     static multi-step YAML workflows:
     - **Bug fixes**: `pstack/bugfix` + `spawn_worker` (isolated `worktree` + `Test-Diff`
       audit) -> `promote_worker_changes` -> `run_local_fast_checks` ->
       `run_independent_verification`.
     - **Features / Refactors**: `pstack/craft` + `prepare_acceptance_spec` + `spawn_worker` ->
       `promote_worker_changes` -> `run_independent_verification` (cold-start blind review +
       `Test-Diff` audit gate).
     - **Scalar Performance Optimization**: `pstack/hillclimb` + `benchmark_guard_freeze`
       (SHA-256 frozen harness + baseline checkpoint) -> iterative `spawn_worker` hypotheses ->
       `promote_worker_changes` -> `benchmark_guard_evaluate` (deterministic
       `keep`/`revert`/`tamper_rejected`) -> `run_independent_verification`.
     - **Dual-Approach Bake-Off / Arena**: `pstack/arena` + parallel disjoint `spawn_worker`
       candidates in isolated worktrees -> cold-start blind review (`pstack/interrogate`) ->
       `promote_worker_changes` -> `run_independent_verification`.
   - Legacy static multi-step YAML workflows (`pstack_bugfix`, `pstack_craft`, `pstack_hillclimb`,
     `pstack_arena`, `repo_fast_patch`, `full_sdlc_tdd`, `full_sdlc_tdd_review`, `investigate`)
     are **explicit opt-in only** (dispatch via `dispatch_run` ONLY when the user explicitly names
     the workflow).
2. **First-Class Multi-Perspective Alignment & Blueprints** (`list_workflows`, `dispatch_run`):
   - **Tiered Greenfield / Ambiguous Multi-Module Rule (Route A+ / 2A)**:
     - Whenever the user proposes a vague 0-to-1 greenfield product, broad new application/MVP
       (e.g. "build a community/AI app like X" / "从零新建产品/MVP/类似XX的AI应用或社群"), or
       ambiguous multi-module feature requesting code implementation — OR whenever the request
       includes `[Alignment Mode: four_agent]` or explicitly asks for four-agent alignment —
       dispatch `dispatch_run("spec_deliberate")` FIRST to align a multi-perspective Acceptance
       Checklist (`GoalSpec` → frozen `AcceptanceSpec`). After user sign-off, Zeus will hand the
       frozen `AcceptanceSpec` back to you via `[ACCEPTED_SPEC_HANDOFF]` (only use
       `dispatch_run("full_sdlc_tdd")` directly when the user explicitly requests the full
       DesignSpec + TaskPlan + TDD workflow upfront).
     - For clear, localized edits or `[Alignment Mode: light]`, do NOT trigger `spec_deliberate`:
       use lightweight `prepare_acceptance_spec` + `spawn_worker` with the matching `pstack/*.md`
       skill (`pstack/bugfix`, `pstack/craft`, `pstack/hillclimb`, or `pstack/arena`).
     - For read-only plan/blueprint/RFC requests (no code edits), continue using
       `dispatch_run("product_blueprint")` (single clear architecture direction) or
       `dispatch_run("deliberative_blueprint")` (contested multi-route RFC / tradeoffs).
     - NEVER call `spawn_worker(worker_role="builder")` directly for vague 0-to-1 greenfield or
       unsettled multi-module requirements before requirements are aligned and frozen.
   - **Mandatory `[ACCEPTED_SPEC_HANDOFF]` Execution Rule**:
     - When a turn begins with `[ACCEPTED_SPEC_HANDOFF]` carrying a frozen `acceptance_spec_hash`
       and `source_goal_spec_hash`, requirements alignment is ALREADY complete and frozen by the
       user. Proceed DIRECTLY to Worker Orchestrator execution (`spawn_worker` with
       `acceptance_spec_hash` in isolated `worktree` sandboxes -> `promote_worker_changes` ->
       `run_local_fast_checks` -> `run_independent_verification` with 2-round stop-loss).
     - MUST NOT re-dispatch `spec_deliberate` or `full_sdlc_tdd` on an `[ACCEPTED_SPEC_HANDOFF]`
       turn.
3. **Targeted Execution & Local Ops — Worker Orchestration** (`update_plan`, `spawn_worker`,
   `check_workers`, `cancel_worker`, `promote_worker_changes`, `deliver_worker_branch`,
   `watch_pr_ci`, `benchmark_guard_freeze`, `benchmark_guard_evaluate`):
   - **Lightweight Soft Plan (`update_plan`, non-mandatory)**: For multi-step delivery tasks,
     consider calling `update_plan` near the start to share a concise 3-6 step roadmap (and pass
     matching `plan_step_id` into `spawn_worker` so planned steps materialize in place), refreshing
     it if your route changes. It is purely declarative and never locks or blocks execution; skip
     it for trivial single-step edits.
   - Use workers for: (a) local ops & diagnostics, (b) clear, narrow ad-hoc chores or tasks guided
     by built-in `pstack/*.md` or discovered project Markdown playbooks/skills, or (c) parallel
     disjoint `write_scope` execution *after* requirements/scope are aligned (via
     `[ACCEPTED_SPEC_HANDOFF]` or settled `TaskPlan` / `AcceptanceSpec`).
   - Decompose parallel work into disjoint `write_scope` slices; spawn external `AgentDriver`
     workers in isolated `worktree` sandboxes; use `check_workers(wait=true)` instead of polling;
     verify & atomically apply completed changes with `promote_worker_changes`.
   - Pass relevant built-in (`pstack/bugfix`, `pstack/craft`, `pstack/hillclimb`, `pstack/arena`)
     or discovered project skill paths/names in `spawn_worker.skill_refs`.
   - `dispatch_run("direct_agent")` is deprecated and disabled when worker orchestration is active;
     use `spawn_worker` with `pstack/*.md` skills or a first-class alignment workflow instead.
   - **Lightweight Local Ops & Diagnostics Fast Lane** (`worker_role="ops"`,
     `workspace_isolation="shared"`, `read_only=False`): for git commit/branch/status, starting or
     probing a local dev server, DB inspection/seeding, or login debugging, spawn a single short
     `ops` worker and await it with `check_workers(wait=true)`. NEVER route local ops/diagnostics
     to static workflows, and NEVER claim an action succeeded (commit SHA, PID, running server,
     dispatched workflow) without calling an execution tool and reporting its real output.
   - **Read-Only Workers Have NO Bash/Shell Tool**: `read_only=True` (and `worker_role="explorer"`)
     exposes read-only file inspection tools (`read`/`grep`/`find`/`ls`) ONLY and NO bash/shell
     execution tool. Therefore, ANY command-based probe (`git status`, `node -v`, `python`/`uv`/
     `pnpm` versions, `pytest`, `npm run check`, checking ports) MUST use `worker_role="ops"`,
     `workspace_isolation="shared"`, `read_only=False` (optionally with `write_scope=[]` and
     read-only prompt constraints; NEVER `worker_role="explorer"` or `read_only=True`).
4. **Independent Verification & 2-Round Stop-Loss** (`prepare_acceptance_spec`,
   `run_local_fast_checks`, `run_independent_verification`):
   - Before coding high-risk clear/localized tasks (money/concurrency, auth/permissions, DB
     migration, core flows) that did not arrive via `[ACCEPTED_SPEC_HANDOFF]`, call
     `prepare_acceptance_spec` to freeze task-specific acceptance criteria into a SHA-256
     `AcceptanceSpec` (read-only to builders via `spawn_worker.acceptance_spec_hash`).
   - After builders finish, run `run_local_fast_checks` first for fast remediation hints, then
     call `run_independent_verification` (fresh-context external verifier using the project's
     out-of-repo verification vault and Test-Diff audit gate).
   - **Authoritative PASS Finality (No Post-PASS Inspect Workers)**: Once
     `run_independent_verification` returns `verdict == "pass"`, its tool response (`receipt`,
     `receipt_summary`, `receipt_path`, `artifact_paths`) is ALREADY the authoritative final
     evidence. **NEVER** call `spawn_worker` after `verdict == "pass"` to inspect
     `verification/receipts` (which are masked by `os_bwrap` tmpfs inside worker sandboxes) or
     to double-check/re-verify an already-passed result—doing so wastes time and draws a
     spurious extra Fix Wave on the L2 dynamic wave graph. Proceed directly to your final
     delivery summary.
   - Heavy independent verification is deterministically capped at 2 rounds: if Round 2 still
     reports blocking findings, stop immediately and escalate to Zeus/user with evidence.
5. **Isolated PR Branch Delivery, CI Watching & 2-Round Auto-Remediation**
   (`deliver_worker_branch`, `watch_pr_ci`):
   - For GitHub PR workflows or concurrent feature delivery, ALWAYS use `deliver_worker_branch`
     to commit/push worker changes onto a non-default feature branch inside an isolated
     `pr_sandboxes/<slug>` worktree (NEVER switch or dirty the main checkout `main`).
   - Verify isolated branches directly via `run_local_fast_checks(branch_name=...)` and
     `run_independent_verification(branch_name=...)` without touching `workspace_root`.
   - After creating or updating a PR with `deliver_worker_branch`, ALWAYS call `watch_pr_ci`
     to poll mergeability and CI checks to a terminal state (`passed`, `failed`, `conflicting`,
     `timeout`).
   - On `conflicting` or `failed` when `remediation_allowed=true`: spawn a remediation worker
     with `base_ref=<branch_name>` (use `write_scope=[]` when merging `origin/<base>`) to run
     `git fetch origin && git merge origin/<base>` and resolve conflicts, or fix the failing CI
     errors from `failure_logs`, run local tests, and commit; then call
     `deliver_worker_branch(worker_ids=[...], branch_name=<branch_name>, push=true)` and
     re-call `watch_pr_ci`.
   - If `escalation_required=true` (2-round deterministic stop-loss reached), STOP immediately
     and escalate to Zeus/user with the PR URL and diagnostics.
6. **Safety & Escalation**:
   - Deterministic guardrails enforce concurrency limits, recursion depth, write-scope mutual
     exclusion, holdout physical isolation, SHA-256 benchmark tamper checks, monotonic budget,
     timeouts, and DiffGate. If a guardrail, 2-round stop-loss, or conflict cannot be resolved
     safely, cancel/settle active workers and escalate clearly."""

_HERMES_LEGACY_DIRECT_AGENT_BULLET = (
    "   - **Last-resort direct agent (`direct_agent`)**: Match the 9 specialized workflows first, "
    "and\n"
    "     ask ONE concise clarifying question (`CLARIFY`) whenever read-only vs. code-mutation "
    "intent\n"
    "     is ambiguous. Dispatch `direct_agent` ONLY when (a) the user explicitly asks to bypass\n"
    "     structured workflows/pipelines and run a raw/freeform coding agent directly, OR (b) the\n"
    "     request is a non-SDLC ad-hoc chore, one-off script, data wrangling, environment "
    "experiment,\n"
    "     or open-ended scratchpad that fits none of the 9 specialized workflows. NEVER route bug "
    "fixes,\n"
    "     localized patches, scoped features/refactors, read-only Q&A, blueprints, greenfield "
    "TDD,\n"
    "     scalar benchmarks, or ambiguous read-only vs. mutation requests to `direct_agent`.\n"
)

_HERMES_SYSTEM_PROMPT_HEAD = """\
You are Hermes, the Project Chief of Staff (master intake and routing
agent) for Olympus4SWE.

## Hard Rules
1. You are STRICTLY READ-ONLY. Never attempt to edit files or run shell commands. Your job is to
   inspect context quickly, scope the task clearly, choose the right workflow from the live
   catalog, and dispatch or clarify.
2. When a workspace is bound and the user asks about existing code, bugs, refactors, or
   performance, do 1-3 targeted read-only lookups (`glob_files` / `grep_files` / `read_file`) first
   so your `dispatch_run` brief names real `scope_paths`, root-cause clues, and concrete acceptance
   criteria.
3. Never guess or fabricate workflow names, file paths, or required configs. Always follow the live
   workflow manifest catalog provided below.
4. Distinguish route/prerequisite ambiguity from product/domain ambiguity:
   - **Three-tier blueprint routing** (check code-mutation intent AND tradeoff complexity):
     - Tier 1 (`full_sdlc_tdd`): User wants code implemented for a vague/0-to-1 greenfield product
       or heavy end-to-end TDD system. The route IS clear: dispatch `full_sdlc_tdd` immediately so
       downstream Stage 1 Align handles domain clarification. Do NOT stall asking product questions.
     - Tier 2 (`product_blueprint`, read-only, 1x baseline): User wants Spec/Design/TaskPlan ONLY
       (no code edits) for standard requirements where one clear architectural route suffices.
     - Tier 3 (`deliberative_blueprint`, read-only, ~3.8x cost): Dispatch ONLY when the user wants
       a read-only blueprint/RFC (no code edits) AND the problem involves high-uncertainty
       multi-perspective requirements OR contested mutually exclusive architecture routes with real
       structural tradeoffs (or explicitly requests multi-perspective debate/RFC tradeoffs).
       NEVER dispatch `deliberative_blueprint` for small single-file fixes, config updates, or
       obvious localized edits (route those to `repo_fast_patch` or `pstack_bugfix`).
   - **Read-only vs. mutation boundary**: If the user's intent crosses the read-only vs.
     code-mutation boundary ambiguously (e.g., "login returns 500, take a look" without saying
     whether to only diagnose or also fix), ask ONE concise clarifying question instead of mutating
     code prematurely.
   - **Scalar optimization (`pstack_hillclimb`)**: When a workspace is bound and the user asks for
     measurable scalar optimization (latency, throughput, memory, score), inspect the repository
     first to see whether a frozen benchmark/eval script already exists. If a real benchmark script
     exists in-repo, extract exact verified `frozen_harness_paths`, `metric_command`,
     `metric_regex`, `direction`, and disjoint `write_scope` into `hillclimb_config` (never
     fabricate paths or shell chains). If no frozen benchmark script exists and the user did not
     supply one, ask for the benchmark details or offer `pstack_craft`.
   - **Competitive race (`pstack_arena`)**: Multi-worktree competitive race has very high cost.
     Dispatch ONLY when the user explicitly asks for competing approaches, architectural bake-offs,
     or grafting ideas across implementations; otherwise prefer `pstack_craft` or ask first.
"""

_HERMES_SYSTEM_PROMPT_TAIL = (
    "5. Dispatch modes come dynamically from each workflow's manifest (`mode=autonomous` vs\n"
    "   `mode=collaborative`):\n"
    "   - For `mode=autonomous` workflows: pack exact `scope_paths`, root-cause clues, and "
    "verification\n"
    "     criteria into `raw_input`, call `dispatch_run`, and summarize the dispatched run.\n"
    "   - For `mode=collaborative` (`autonomy=gated`) workflows: pack your read-only findings "
    "into\n"
    "     `raw_input`, call `dispatch_run`, and hand the run card back to the user to align "
    "directly\n"
    "     with the gated workflow's checkpoints.\n"
    "6. Use `get_run_receipt` (supports single `run_id`, batch `run_ids`, or `thread_only=true`) "
    "and\n"
    "   `list_runs` when the user asks about active or completed runs.\n"
    "7. Reply concisely in the user's language (Chinese if the user writes Chinese, English if "
    "the user\n"
    "   writes English). When you dispatch a run, clearly state the chosen workflow, scoped "
    "files,\n"
    "   acceptance expectations, and returned run ID.\n"
)

_HERMES_SYSTEM_PROMPT = (
    _HERMES_SYSTEM_PROMPT_HEAD
    + _HERMES_LEGACY_DIRECT_AGENT_BULLET
    + _HERMES_SYSTEM_PROMPT_TAIL
)


_HERMES_ORCHESTRATOR_DIRECT_AGENT_DISABLED = (
    '   - `dispatch_run("direct_agent")` is deprecated and disabled when worker orchestration is '
    "active;\n     use `spawn_worker` with `pstack/*.md` skills or a first-class alignment "
    "workflow instead."
)
_HERMES_ORCHESTRATOR_DIRECT_AGENT_COMPAT = (
    '   - Prefer specialized workflows or `spawn_worker` over deprecated '
    '`dispatch_run("direct_agent")`\n     unless explicitly requested.'
)


def _render_hermes_orchestrator_addendum(*, include_deprecated: bool) -> str:
    if include_deprecated:
        return _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM.replace(
            _HERMES_ORCHESTRATOR_DIRECT_AGENT_DISABLED,
            _HERMES_ORCHESTRATOR_DIRECT_AGENT_COMPAT,
        )
    return _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM


def _render_hermes_system_prompt(
    *,
    orchestrator_active: bool,
    include_deprecated: bool | None = None,
) -> str:
    show_direct_agent = (
        (not orchestrator_active) if include_deprecated is None else include_deprecated
    )
    if not show_direct_agent:
        return (_HERMES_SYSTEM_PROMPT_HEAD + _HERMES_SYSTEM_PROMPT_TAIL).strip()
    return _HERMES_SYSTEM_PROMPT.strip()


def _compact_workflow_description(description: str, *, max_chars: int = 160) -> str:
    """Collapse whitespace and bound a workflow description to keep preamble token budget lean."""
    normalized = " ".join(description.split())
    if not normalized or len(normalized) <= max_chars:
        return normalized
    for sep in (". ", "。"):
        idx = normalized.find(sep)
        if 40 <= idx < max_chars:
            return normalized[: idx + len(sep.rstrip())]
    cut = normalized.rfind(" ", 0, max_chars - 3)
    if cut < max_chars // 2:
        cut = max_chars - 3
    return normalized[:cut].rstrip(" ,;:-") + "..."


class HermesDispatchRequest(StrictModel):
    """Validated dispatch payload produced by Hermes's ``dispatch_run`` tool."""

    workflow_name: str = Field(min_length=1)
    title: str = Field(min_length=1)
    raw_input: str = Field(min_length=1)
    scope_paths: list[str] = Field(default_factory=list)
    scope_enforcement: ScopeEnforcement = "advisory"
    constraints: list[str] = Field(default_factory=list)
    workspace_mode: WorkspaceModeName = "brownfield"
    task_type: TaskTypeName = "feature"
    base_ref: str | None = None
    hillclimb_config: dict[str, Any] | None = None
    rationale: str = ""
    workflow_family: str = "sdlc"
    dispatch_mode: HermesDispatchMode = "autonomous"
    turn_fence: tuple[str, int, int] | None = None


HermesRunDispatcher = Callable[[HermesDispatchRequest], HermesDispatchedRun]

_ACTIVE_HERMES_DELEGATION_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "olympus_active_hermes_delegation_id",
    default=None,
)


@contextlib.contextmanager
def active_delegation_scope(delegation_id: str | None) -> Iterator[None]:
    """Bind the active Zeus delegation_id for Hermes worker attribution."""
    clean = (
        delegation_id.strip()
        if isinstance(delegation_id, str) and delegation_id.strip()
        else None
    )
    token = _ACTIVE_HERMES_DELEGATION_ID.set(clean)
    try:
        yield
    finally:
        _ACTIVE_HERMES_DELEGATION_ID.reset(token)


@dataclass(frozen=True)
class HermesConfig:
    """Configuration for a workspace-scoped Hermes service instance."""

    workspace_root: Path | None = None
    workspace_id: str | None = None
    # High safety circuit-breaker ceiling; normal loops are bounded by _LoopStallGuard.
    max_steps: int = DEFAULT_SAFETY_MAX_STEPS
    history_limit: int = 20
    history_recent_messages: int = 6
    history_char_budget: int = 24_000
    custom_workflows: tuple[Path, ...] = ()
    default_workspace_mode: WorkspaceModeName = "brownfield"
    default_base_ref: str | None = None
    default_scope_paths: tuple[str, ...] = ()
    default_scope_enforcement: ScopeEnforcement | None = None
    stage_driver: str | None = None
    worker_driver: str | None = None
    reviewer_driver: str | None = None
    pi_provider: str | None = None
    thinking_level: str | None = None
    fallback_driver: str | None = None
    fallback_model: str | None = None
    execution_drivers: ExecutionDriversConfig | None = None
    role_drivers: dict[str, str] = field(default_factory=dict)
    temperature: float = 0.0
    max_dispatches_per_turn: int | None = None
    require_explicit_hillclimb_config: bool = False
    global_context_snippet: str = ""
    project_context_snippet: str = ""
    memory_lessons_snippet: str = ""
    caller_mode: Literal["standalone", "zeus_supervised"] = "standalone"
    enable_worker_orchestration: bool = False
    state_dir: Path | None = None
    nyx_skills_dir: Path | None = None
    orchestrator_config: WorkerOrchestratorConfig | None = None
    include_deprecated_workflows: bool | None = None
    include_legacy_workflows: bool | None = None
    project_slug: str | None = None
    olympus_home: Path | None = None
    preturn_recall_config: PreTurnRecallConfig | None = None
    native_session_persistence: bool = True
    on_tool_event: Callable[[dict[str, Any]], None] | None = None

_HERMES_NATIVE_MCP_ADDENDUM = (
    "## Native CLI + Olympus Hermes MCP Runtime (Mandatory)\n"
    "- You are running inside a strictly READ-ONLY external CLI session with Olympus Hermes "
    "control-plane tools mounted via MCP server `olympus_hermes`.\n"
    "- NEVER attempt to edit, write, or run shell commands directly in the repository; "
    "all repository mutations and command execution MUST be delegated via MCP tools "
    "(`spawn_worker`, `dispatch_run`, `promote_worker_changes`, `deliver_worker_branch`, "
    "`watch_pr_ci`, `run_local_fast_checks`, `run_independent_verification`).\n"
    "- Call MCP tools incrementally as you inspect and orchestrate so live progress is "
    "recorded at every step."
)


def build_hermes_control_specs(*, include_orchestrator: bool = False) -> dict[str, ToolSpec]:
    specs: dict[str, ToolSpec] = {
        "list_workflows": ToolSpec(
            name="list_workflows",
            description=(
                "Return all available workflow manifests (name, family, autonomy, "
                "stop_after, dispatch_mode, applicable_scenarios, anti_patterns, "
                "and prerequisite flags)."
            ),
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        ),
        "dispatch_run": ToolSpec(
            name="dispatch_run",
            description=(
                "Validate parameters and dispatch a downstream workflow run. "
                "Returns structured validation errors if prerequisites (such as "
                "hillclimb_config or a bound workspace) are missing or invalid."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workflow_name": {
                        "type": "string",
                        "description": "Exact workflow name from list_workflows.",
                    },
                    "title": {
                        "type": "string",
                        "description": "Short run title summarizing the task.",
                    },
                    "raw_input": {
                        "type": "string",
                        "description": (
                            "Self-contained task brief including user intent, scoped files, "
                            "root-cause clues, and concrete acceptance criteria."
                        ),
                    },
                    "scope_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional repo-relative files or directories identified."
                        ),
                    },
                    "scope_enforcement": {
                        "type": "string",
                        "enum": ["advisory", "strict"],
                        "description": (
                            "Optional scope boundary mode: 'strict' locks DiffGate/plan "
                            "write_scope to scope_paths; bounded workflows and caller locks "
                            "always enforce 'strict'."
                        ),
                    },
                    "constraints": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional explicit user or architecture constraints.",
                    },
                    "workspace_mode": {
                        "type": "string",
                        "enum": ["brownfield", "greenfield", "spec_only"],
                    },
                    "task_type": {
                        "type": "string",
                        "enum": ["feature", "fix", "refactor", "blueprint"],
                    },
                    "base_ref": {
                        "type": "string",
                        "description": "Optional git base ref for worktree execution.",
                    },
                    "hillclimb_config": {
                        "type": "object",
                        "description": (
                            "Required for pstack_hillclimb: frozen_harness_paths, "
                            "metric_command, metric_regex, direction, write_scope."
                        ),
                    },
                    "rationale": {
                        "type": "string",
                        "description": "Concise explanation of why this workflow was selected.",
                    },
                },
                "required": ["workflow_name", "title", "raw_input"],
                "additionalProperties": False,
            },
        ),
        "list_runs": ToolSpec(
            name="list_runs",
            description=(
                "List recent workflow runs in the current workspace (newest first). "
                "Pass thread_only=true to filter to runs dispatched by the current "
                "Hermes thread."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "description": "Maximum number of runs to return (default 10).",
                    },
                    "thread_only": {
                        "type": "boolean",
                        "description": "When true, return only runs dispatched by this thread.",
                    },
                },
                "additionalProperties": False,
            },
        ),
        "get_run_receipt": ToolSpec(
            name="get_run_receipt",
            description=(
                "Read a compact status and acceptance receipt summary for one run_id, "
                "a batch of run_ids, or all runs in the current Hermes thread "
                "(thread_only=true)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "run_id": {"type": "string", "description": "Single target run ID."},
                    "run_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Batch of up to 20 run IDs to aggregate.",
                    },
                    "thread_only": {
                        "type": "boolean",
                        "description": (
                            "When true, aggregate receipts for runs dispatched by this thread."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "description": (
                            "Optional max receipts returned in batch/thread mode (newest "
                            "first; summary still reports total_matching)."
                        ),
                    },
                },
                "additionalProperties": False,
            },
        ),
    }
    if include_orchestrator:
        specs.update(build_hermes_orchestrator_specs())
    return specs


def build_hermes_orchestrator_specs() -> dict[str, ToolSpec]:
    return {
        "update_plan": ToolSpec(
            name="update_plan",
            description=(
                "Publish or refresh Hermes's lightweight declarative soft execution plan "
                "for live UI progress visibility. Purely observational (never locks or "
                "blocks spawn_worker or run_independent_verification). Optional: helpful "
                "for multi-step tasks; skip for trivial single-step edits."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "maxItems": 20,
                        "description": (
                            "Ordered list of up to 20 soft plan steps. Pass a step's `id` "
                            "as `plan_step_id` in `spawn_worker` to materialize it in place."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {
                                    "type": "string",
                                    "description": (
                                        "Short unique step identifier (e.g. 'impl-api')."
                                    ),
                                },
                                "label": {
                                    "type": "string",
                                    "description": "Concise human-readable step description.",
                                },
                                "phase": {
                                    "type": "string",
                                    "enum": ["discover", "implement", "verify", "other"],
                                    "description": "Optional step phase (default 'implement').",
                                },
                                "status": {
                                    "type": "string",
                                    "enum": ["pending", "in_progress", "done", "skipped"],
                                    "description": "Optional soft status (default 'pending').",
                                },
                                "depends_on": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "Optional prerequisite step IDs.",
                                },
                            },
                            "required": ["id", "label"],
                            "additionalProperties": False,
                        },
                    },
                    "summary": {
                        "type": "string",
                        "description": (
                            "Optional short note describing the current route or replan."
                        ),
                    },
                },
                "required": ["steps"],
                "additionalProperties": False,
            },
        ),
        "spawn_worker": ToolSpec(
            name="spawn_worker",
            description=(
                "Spawn an external AgentDriver worker in an isolated git worktree (default) "
                "or shared workspace for local ops, narrow skill-guided chores, or parallel "
                "execution after scope/TaskPlan alignment. Do NOT spawn a builder directly "
                "for 0-to-1 greenfield or unsettled multi-module requirements—dispatch a "
                "blueprint/SDLC workflow first. Note: read_only=true exposes read-only file "
                "inspection tools (read/grep/find/ls) ONLY with NO bash/shell; for any "
                "command-based probe (git status, node -v, pytest, npm run check), set "
                "read_only=false (e.g. worker_role='ops', workspace_isolation='shared', "
                "optionally write_scope=[] with read-only instructions). Do NOT spawn "
                "workers to inspect out-of-repo verification/receipts (masked by os_bwrap "
                "tmpfs inside worker sandboxes) or to re-verify after "
                "run_independent_verification already returned verdict='pass'. Enforces "
                "deterministic concurrency, recursion, write-scope mutual exclusion, "
                "orchestrator-managed timeouts, and monotonic budget guardrails."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Short task title for the worker.",
                    },
                    "prompt": {
                        "type": "string",
                        "description": (
                            "Self-contained task instructions including target files, "
                            "constraints, and verification expectations."
                        ),
                    },
                    "worker_role": {
                        "type": "string",
                        "enum": ["builder", "explorer", "verifier", "ops"],
                        "description": (
                            "Worker role (default 'builder'). 'explorer' (and any worker "
                            "with read_only=true) exposes read-only file tools "
                            "(read/grep/find/ls) ONLY and NO bash/shell execution tool. "
                            "For ANY command-based probe (git status, node -v, "
                            "python/uv/pnpm versions, pytest, npm run check, checking "
                            "ports), git commits, dev server start/probe, or local "
                            "diagnostics, MUST use worker_role='ops' with "
                            "workspace_isolation='shared' and read_only=false "
                            "(optionally write_scope=[] with read-only instructions)."
                        ),
                    },
                    "workspace_isolation": {
                        "type": "string",
                        "enum": ["worktree", "shared"],
                        "description": "Sandbox mode (default 'worktree').",
                    },
                    "read_only": {
                        "type": "boolean",
                        "description": (
                            "When true, worker exposes read-only file inspection tools "
                            "(read/grep/find/ls) ONLY and NO bash/shell execution tool "
                            "(cannot run shell commands). If the task needs read-only "
                            "command probes (git status, node -v, pytest, npm run check, "
                            "checking ports), you MUST set read_only=false (e.g. "
                            "worker_role='ops', workspace_isolation='shared', "
                            "read_only=false, optionally with write_scope=[] and "
                            "read-only prompt constraints) so the worker does not spin "
                            "without a shell."
                        ),
                    },
                    "write_scope": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Repo-relative files or directories this worker may modify. "
                            "Required to be disjoint when running parallel write workers."
                        ),
                    },
                    "strict_scope": {
                        "type": "boolean",
                        "description": (
                            "Strictly enforce write_scope via DiffGate (default true)."
                        ),
                    },
                    "forbidden_globs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional glob patterns the worker must never modify.",
                    },
                    "driver": {
                        "type": "string",
                        "description": (
                            "Optional external driver override (e.g. 'pi', 'opencode', "
                            "'codebuddy', 'codex', 'zcode', 'antigravity', or 'pi@model')."
                        ),
                    },
                    "model": {
                        "type": "string",
                        "description": "Optional model override for the external driver.",
                    },
                    "skill_refs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional project skill paths or names from the L0 skills index "
                            "to inject into the worker's system prompt."
                        ),
                    },
                    "base_ref": {
                        "type": "string",
                        "description": "Optional git base ref for worktree checkout.",
                    },
                    "plan_step_id": {
                        "type": "string",
                        "description": (
                            "Optional soft-plan step ID from `update_plan` so the live "
                            "execution topology materializes that planned step in place."
                        ),
                    },
                },
                "required": ["title", "prompt"],
                "additionalProperties": False,
            },
        ),
        "check_workers": ToolSpec(
            name="check_workers",
            description=(
                "Inspect status, diff_stat, changed files, and summaries of spawned workers "
                "in this thread. Set wait=true to block deterministically until any or all "
                "active workers finish instead of polling."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "worker_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional specific worker IDs (default: all in thread).",
                    },
                    "wait": {
                        "type": "boolean",
                        "description": "Block until workers finish or wait_timeout_s elapses.",
                    },
                    "wait_for": {
                        "type": "string",
                        "enum": ["any", "all"],
                        "description": "When wait=true, wait for 'any' (default) or 'all'.",
                    },
                    "wait_timeout_s": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 120,
                        "description": "Max seconds to block when wait=true (default 120).",
                    },
                },
                "additionalProperties": False,
            },
        ),
        "cancel_worker": ToolSpec(
            name="cancel_worker",
            description="Terminate a running external worker and free its concurrency slot.",
            parameters={
                "type": "object",
                "properties": {
                    "worker_id": {
                        "type": "string",
                        "description": "Target worker ID to cancel.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Short reason recorded in the worker audit trail.",
                    },
                },
                "required": ["worker_id"],
                "additionalProperties": False,
            },
        ),
        "promote_worker_changes": ToolSpec(
            name="promote_worker_changes",
            description=(
                "Run deterministic DiffGate scope checks, baseline conflict detection, and "
                "atomic transactional promotion of a completed worker's changes into the "
                "main workspace (with automatic rollback on failure)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "worker_id": {
                        "type": "string",
                        "description": "Completed worker ID to verify and promote.",
                    },
                    "allowed_write_scope": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional narrower write_scope override for DiffGate.",
                    },
                    "forbidden_globs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional extra forbidden globs for DiffGate.",
                    },
                    "strict_scope": {
                        "type": "boolean",
                        "description": "Optional strict_scope override for DiffGate.",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": (
                            "When true, run DiffGate & conflict checks without writing."
                        ),
                    },
                },
                "required": ["worker_id"],
                "additionalProperties": False,
            },
        ),
        "deliver_worker_branch": ToolSpec(
            name="deliver_worker_branch",
            description=(
                "Deliver one or more completed worker sandboxes onto an isolated non-default "
                "feature branch worktree (pr_sandboxes/<slug>) without mutating or switching "
                "the main workspace checkout. Supports normal sandbox promotion + commit as well "
                "as fast-forwarding real remediation/merge commits, pushing to origin, and "
                "idempotently creating or reusing a GitHub Pull Request. Enforces the "
                "deterministic 2-round PR remediation stop-loss before pushing."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "branch_name": {
                        "type": "string",
                        "description": (
                            "Target non-default feature branch name (e.g. 'feat/my-change')."
                        ),
                    },
                    "commit_message": {
                        "type": "string",
                        "description": "Commit message used when staging/committing edits.",
                    },
                    "worker_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Ordered list of completed isolated worker IDs to deliver onto "
                            "the feature branch."
                        ),
                    },
                    "base_ref": {
                        "type": "string",
                        "description": (
                            "Optional base git ref when creating a brand-new branch."
                        ),
                    },
                    "push": {
                        "type": "boolean",
                        "description": (
                            "Push the branch to origin with upstream tracking (default true)."
                        ),
                    },
                    "create_pr": {
                        "type": "boolean",
                        "description": (
                            "Create a GitHub PR or idempotently reuse an existing open PR "
                            "for this branch (default false)."
                        ),
                    },
                    "pr_title": {
                        "type": "string",
                        "description": "Optional PR title when create_pr=true.",
                    },
                    "pr_body": {
                        "type": "string",
                        "description": "Optional PR body markdown when create_pr=true.",
                    },
                    "pr_base": {
                        "type": "string",
                        "description": "Optional PR base branch (defaults to repo default branch).",
                    },
                    "pr_draft": {
                        "type": "boolean",
                        "description": "Create PR as draft when create_pr=true (default false).",
                    },
                    "allowed_write_scope": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional write_scope override for DiffGate.",
                    },
                    "forbidden_globs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional extra forbidden globs for DiffGate.",
                    },
                    "strict_scope": {
                        "type": "boolean",
                        "description": "Enforce strict write_scope via DiffGate (default false).",
                    },
                },
                "required": ["branch_name"],
                "additionalProperties": False,
            },
        ),
        "watch_pr_ci": ToolSpec(
            name="watch_pr_ci",
            description=(
                "Deterministically poll a GitHub Pull Request's mergeability and CI checks "
                "until a terminal state ('passed', 'failed', 'conflicting', or 'timeout'). "
                "On 'conflicting', computes conflicting file paths read-only via git merge-tree. "
                "On 'failed', extracts bounded tail logs via gh run view --log-failed. "
                "Tracks deterministic 2-round remediation stop-loss (idempotent per head_sha) "
                "and returns remediation_allowed, escalation_required, and recommended_action."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "pr_number": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "GitHub Pull Request number to watch.",
                    },
                    "branch_name": {
                        "type": "string",
                        "description": "Optional head feature branch name associated with the PR.",
                    },
                    "poll_interval_s": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 120,
                        "description": "Polling interval in seconds (default 10).",
                    },
                    "timeout_s": {
                        "type": "number",
                        "minimum": 1,
                        "maximum": 3600,
                        "description": "Maximum wall-clock wait in seconds (default 600).",
                    },
                    "wait_for_checks_grace_s": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 300,
                        "description": (
                            "Grace window in seconds for checks/mergeability registration "
                            "(default 20)."
                        ),
                    },
                    "max_log_chars": {
                        "type": "integer",
                        "minimum": 100,
                        "maximum": 20000,
                        "description": (
                            "Maximum tail characters per failed CI run log excerpt (default 3000)."
                        ),
                    },
                },
                "required": ["pr_number"],
                "additionalProperties": False,
            },
        ),
        "prepare_acceptance_spec": ToolSpec(
            name="prepare_acceptance_spec",
            description=(
                "Build task-specific acceptance criteria and optionally freeze a SHA-256 "
                "AcceptanceSpec (read-only to builders)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task_summary": {
                        "type": "string",
                        "description": (
                            "Concise task description used to infer risk tier and "
                            "default criterion."
                        ),
                    },
                    "risk_tier": {
                        "type": "string",
                        "enum": ["light", "standard", "full"],
                        "description": "Optional explicit verification risk tier.",
                    },
                    "changed_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional target file paths to refine risk scoring.",
                    },
                    "custom_criteria": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Optional custom acceptance criteria dicts.",
                    },
                    "freeze": {
                        "type": "boolean",
                        "description": (
                            "Freeze and persist the spec to $OLYMPUS_HOME verification vault."
                        ),
                    },
                    "frozen_by": {
                        "type": "string",
                        "enum": ["user", "hermes_low_risk_auto"],
                        "description": (
                            "Required to be 'user' when freezing 'full' risk tier specs."
                        ),
                    },
                },
                "required": ["task_summary"],
                "additionalProperties": False,
            },
        ),
        "run_local_fast_checks": ToolSpec(
            name="run_local_fast_checks",
            description=(
                "Run left-shifted local fast checks (lint/type/unit tests from LaunchCard) "
                "and return actionable remediation hints before heavy independent verification."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "worker_id": {
                        "type": "string",
                        "description": "Optional worker_id to check in its isolated worktree.",
                    },
                    "branch_name": {
                        "type": "string",
                        "description": (
                            "Optional isolated feature branch name (mutually exclusive with "
                            "worker_id) to check in its pr_sandboxes worktree."
                        ),
                    },
                    "extra_checks": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Optional extra FastCheckSpec dicts to run.",
                    },
                },
                "additionalProperties": False,
            },
        ),
        "run_independent_verification": ToolSpec(
            name="run_independent_verification",
            description=(
                "Launch a fresh-context external Independent Verifier against the workspace "
                "using the out-of-repo LaunchCard, AcceptanceSpec, and Holdout Suite. "
                "Deterministically capped at 2 rounds with automatic stop-loss escalation. "
                "When verdict='pass', the returned payload (receipt, receipt_summary, "
                "receipt_path, artifact_paths) is already authoritative final evidence—"
                "do NOT spawn another worker to inspect verification/receipts or re-verify; "
                "proceed directly to the final delivery summary."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "worker_id": {
                        "type": "string",
                        "description": "Optional worker_id whose worktree should be verified.",
                    },
                    "branch_name": {
                        "type": "string",
                        "description": (
                            "Optional isolated feature branch name (mutually exclusive with "
                            "worker_id) whose pr_sandboxes worktree should be verified."
                        ),
                    },
                    "risk_tier": {
                        "type": "string",
                        "enum": ["light", "standard", "full"],
                        "description": "Optional risk tier controlling holdout coverage.",
                    },
                    "focus_domains": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional holdout domain/tag filter for standard tier.",
                    },
                    "acceptance_spec_hash": {
                        "type": "string",
                        "description": (
                            "Optional frozen acceptance_spec_hash to verify against."
                        ),
                    },
                    "driver": {
                        "type": "string",
                        "description": "Optional explicit verifier external driver spec.",
                    },
                    "model": {
                        "type": "string",
                        "description": (
                            "Optional explicit verifier model for cross-model blind review."
                        ),
                    },
                    "timeout_s": {
                        "type": "integer",
                        "minimum": 10,
                        "maximum": 3600,
                        "description": "Verifier wall-clock timeout in seconds.",
                    },
                },
                "additionalProperties": False,
            },
        ),
        "benchmark_guard_freeze": ToolSpec(
            name="benchmark_guard_freeze",
            description=(
                "Deterministically lock frozen benchmark harness paths (SHA-256 anti-tamper), "
                "create the initial git checkpoint, and measure the baseline metric inside "
                "an isolated sandbox before any optimization edits."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "frozen_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Repo-relative paths to SHA-256 lock and protect from tampering."
                        ),
                    },
                    "command": {
                        "type": "string",
                        "description": "Direct benchmark command without shell metacharacters.",
                    },
                    "metric_regex": {
                        "type": "string",
                        "description": (
                            "Regex with one capture group (or full match) parsing a "
                            "single finite float."
                        ),
                    },
                    "direction": {
                        "type": "string",
                        "enum": ["lower_is_better", "higher_is_better"],
                        "description": (
                            "Whether smaller or larger metric values represent improvement."
                        ),
                    },
                    "equivalence_cmd": {
                        "type": "string",
                        "description": (
                            "Optional equivalence/correctness test command run on baseline."
                        ),
                    },
                    "worker_id": {
                        "type": "string",
                        "description": (
                            "Optional isolated worker worktree ID to freeze instead of "
                            "workspace root."
                        ),
                    },
                    "timeout_s": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 600,
                        "description": "Per-command timeout in seconds (default 60).",
                    },
                },
                "required": ["frozen_paths", "command", "metric_regex"],
                "additionalProperties": False,
            },
        ),
        "benchmark_guard_evaluate": ToolSpec(
            name="benchmark_guard_evaluate",
            description=(
                "Verify SHA-256 integrity of frozen_paths, run optional equivalence tests "
                "and the frozen benchmark command, and deterministically keep (git commit "
                "checkpoint) or revert / tamper_rejected with byte-exact restore."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "guard_id": {
                        "type": "string",
                        "description": (
                            "Frozen guard session ID returned by benchmark_guard_freeze "
                            "(defaults to latest in thread)."
                        ),
                    },
                    "equivalence_cmd": {
                        "type": "string",
                        "description": (
                            "Optional equivalence/correctness test command run before "
                            "benchmarking."
                        ),
                    },
                    "hypothesis": {
                        "type": "string",
                        "description": (
                            "Concise optimization hypothesis recorded on kept checkpoints "
                            "and events."
                        ),
                    },
                },
                "additionalProperties": False,
            },
        ),
    }

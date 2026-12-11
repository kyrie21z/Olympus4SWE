"""Stage 1 (Align): Evidence-backed spec synthesis, optional critique, and human freeze."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pydantic import Field

from olympus.core.contracts import (
    AmbiguityItem,
    CodeConflictItem,
    ConsensusPoint,
    CritiqueNote,
    CritiquePerspective,
    CritiqueSeverity,
    DeliberationChoice,
    DeliberationSummary,
    GoalSpec,
    RebuttalExchange,
    RequirementDivergence,
    RequirementHighlight,
    RequirementOption,
    RequirementOptionAxis,
    RequirementSelection,
    ReverifyItem,
    RunEvent,
    RunStatus,
    SpecStatus,
    StrictModel,
    detect_requirement_implementation_leaks,
    merge_critique_notes,
    norm_alnum,
)
from olympus.core.control import (
    RunControl,
    latest_revision_event_seq,
)
from olympus.core.control import (
    has_unfulfilled_revision as has_unfulfilled_revision,
)
from olympus.core.dag import validate_goal_spec
from olympus.core.store import ConcurrencyConflictError, RunStore
from olympus.harness.driver import (
    AgentDriver,
    DriverRegistry,
    ExecutionDriversConfig,
    ModelProviderFactory,
    default_driver_factories,
    resolve_driver_spec,
)
from olympus.harness.structured import run_structured_turn
from olympus.providers.base import LLMProvider
from olympus.stages.common import (
    default_artifacts_root,
    format_workspace_inventory,
    resolve_stage_driver,
)
from olympus.tools.aci import WorkspaceToolkit


class CritiqueOutput(StrictModel):
    notes: list[CritiqueNote] = Field(default_factory=list)
    choices: list[DeliberationChoice] = Field(default_factory=list)
    code_conflicts: list[CodeConflictItem] = Field(default_factory=list)


class RequirementDivergenceOutput(StrictModel):
    divergences: list[RequirementDivergence] = Field(default_factory=list)


class RequirementRebuttalOutput(StrictModel):
    rebuttal_exchanges: list[RebuttalExchange] = Field(default_factory=list)
    consensus_points: list[ConsensusPoint] = Field(default_factory=list)
    divergences: list[RequirementDivergence] = Field(default_factory=list)


class ReverifyOutput(StrictModel):
    results: list[ReverifyItem] = Field(default_factory=list)


_REQ_REBUTTAL_SYSTEM_PROMPT = """You are facilitating ONE bounded Stage 1 Cross-Examination &
Consensus Convergence Round across the candidate `RequirementOption` proposals.
Rules:
1. Run 2-4 crisp cross-examinations (`rebuttal_exchanges`) between options. Each ends in either:
   - `outcome="converged"` -> record in `consensus_points` (baked automatically into fusion), OR
   - `outcome="irreducible_tradeoff"` -> keep in `divergences` for human selection.
2. Keep ONLY 2-4 truly irreducible value/scope tradeoffs in `divergences`.
3. NEVER vote for an overall winning option. Mirror the exact natural language of the proposals.
4. Output ONLY valid JSON matching `RequirementRebuttalOutput` with no extra keys."""

_REVERIFY_SYSTEM_PROMPT = """You are performing closed-loop targeted re-verification of adopted
Stage 1 blocking critique notes after `GoalSpec` resynthesis.
For EACH adopted blocking note, return one `ReverifyItem` with `note_id`, `perspective`,
`verdict` ("resolved" or "still_open"), a concise 1-sentence `explanation`, and `affected_refs`.
Mark "still_open" ONLY if the reported gap genuinely remains unaddressed.
Output ONLY valid JSON matching `ReverifyOutput` with no extra keys."""

_BROAD_GOAL_RE = re.compile(
    r"(小红书|抖音|微博|淘宝|京东|微信|知乎|美团|bilibili|b站|社区|电商|社交|平台|全栈|系统|"
    r"服务|应用|产品|搭建|构建|从零|"
    r"\b(?:clone|platform|social|marketplace|community|full[\s-]?stack|portal|suite|"
    r"service|modular|application|system|catalog|architecture|product|build\s+a)\b)",
    re.IGNORECASE,
)


def classify_requirement_complexity(raw_goal: str, spec: GoalSpec | None) -> tuple[str, str]:
    """Deterministically route narrow low-uncertainty goals to fast_track vs full_deliberation."""
    text = f"{raw_goal} {spec.goal if spec else ''}".strip()
    req_count = len(spec.requirements) if spec is not None else 0
    amb_count = len(spec.open_ambiguities) if spec is not None else 0
    if (
        spec is not None
        and not _BROAD_GOAL_RE.search(text)
        and 0 < req_count <= 2
        and amb_count == 0
        and len(raw_goal.strip()) <= 160
    ):
        return (
            "fast_track",
            f"需求范围清晰紧凑（仅 {req_count} 条核心需求且无开放歧义），"
            "自适应跳过三路方案拉扯，直接进入三视角轻量排雷。",
        )
    return (
        "full_deliberation",
        "需求范围较宽或存在多条产品切法，自动启用完整三路盲写 + 1 轮交锋收敛流程。",
    )


def _summarize_spec_changes(before: GoalSpec, after: GoalSpec) -> list[str]:
    """Return a concise human-readable diff summary between two GoalSpec versions."""
    changes: list[str] = []
    if before.goal.strip() != after.goal.strip():
        changes.append(f"更新总目标描述（v{before.version} → v{after.version}）")
    before_reqs = {r.id: r for r in before.requirements}
    after_reqs = {r.id: r for r in after.requirements}
    for rid, req in after_reqs.items():
        prev = before_reqs.get(rid)
        if prev is None:
            changes.append(f"新增需求 {rid}：{req.description[:48]}")
        elif prev.description != req.description or [a.outcome for a in prev.ears_criteria] != [
            a.outcome for a in req.ears_criteria
        ]:
            changes.append(f"修订需求 {rid} 及其验收标准（共 {len(req.ears_criteria)} 条 AC）")
    for rid in before_reqs:
        if rid not in after_reqs:
            changes.append(f"移出/合并旧需求 {rid}")
    new_oos = [o for o in after.out_of_scope if o not in before.out_of_scope]
    if new_oos:
        changes.append(f"新增排除项 {len(new_oos)} 条：{new_oos[0][:36]}")
    new_assump = [a for a in after.assumptions if a not in before.assumptions]
    if new_assump:
        changes.append(f"补充明确假设 {len(new_assump)} 条：{new_assump[0][:42]}")
    return changes[:8]


def _tier_critique_notes(
    notes: Sequence[CritiqueNote], *, max_advisory_notes: int = 6
) -> tuple[list[CritiqueNote], int]:
    """Preserve 100% of unique BLOCKING findings; cap only non-blocking advisory WARNINGs."""
    merged, dupes = merge_critique_notes(notes)
    blocking = [n for n in merged if n.severity == CritiqueSeverity.BLOCKING]
    advisory = [n for n in merged if n.severity != CritiqueSeverity.BLOCKING]
    kept_advisory = advisory[:max_advisory_notes]
    dropped_advisory = max(0, len(advisory) - len(kept_advisory))
    return [*blocking, *kept_advisory], dupes + dropped_advisory


_SOLUTION_FIRST_RE = re.compile(
    r"(?:实现|搭建|采用|使用|用[^\s，。,]{1,20}(?:做|实现|搭建)|"
    r"\b(?:implement|build|add|create|rewrite|migrate)\b.{0,40}\b(?:with|using|via|in)\b)",
    re.IGNORECASE,
)

_REQ_SYNTHESIZE_SYSTEM_PROMPT = """You are the Stage 1 Requirements Synthesis Architect.
The human has selected ONE primary `RequirementOption` plus optional absorbed peer highlights,
divergence overrides, and extra instructions. Synthesize ONE crisp, contradiction-free,
canonical `GoalSpec` JSON object.
Rules:
1. Authoritative Fusion: Use the selected primary option as the backbone and cleanly fuse every
   absorbed highlight, divergence override, and extra instruction into `goal`, `requirements`,
   `ears_criteria`, `constraints`, `assumptions`, and `out_of_scope` (no contradictions).
2. Hard Invariants for Risk/NFR Selections: Whenever the selected primary option or any absorbed
   highlight originates from `risk_nfr_first` (reliability, concurrency, idempotency, consistency,
   auth guards, or failure rollback), encode those requirements as explicit hard entries in
   `constraints` AND measurable `ears_criteria` — NEVER relegate them to optional notes only.
3. Pure Requirements & Language Mirroring: Never leak source paths or SQL DDL; write all human
   text in the exact natural language of the primary proposal (ASCII IDs/enums only).
4. Output ONLY valid JSON matching GoalSpec with no extra keys."""


def stage1_approval_block_reason(
    spec: GoalSpec | None,
    summary: DeliberationSummary | None,
    *,
    workflow_requires_deliberation: bool,
) -> str | None:
    """Deterministic headless pre-approval gate shared by server, projection, and callers."""
    if spec is None:
        return None
    if workflow_requires_deliberation and summary is None:
        return "Stage 1 multi-perspective deliberation has not completed yet."
    if summary is not None:
        if summary.phase == "proposal_selection" or (
            summary.requirement_options and summary.requirement_selection is None
        ):
            return (
                "Stage 1 requirement proposal selection is pending; run "
                "`select_requirement_option` before approving GoalSpec."
            )
        if summary.requirement_selection is not None:
            opt_axis = {opt.option_id: opt.axis for opt in summary.requirement_options}
            hl_axis = {
                hl.highlight_id: opt.axis
                for opt in summary.requirement_options
                for hl in opt.highlights
            }
            sel = summary.requirement_selection
            used_risk = opt_axis.get(sel.selected_option_id) == "risk_nfr_first" or any(
                hl_axis.get(hid) == "risk_nfr_first" for hid in sel.absorbed_highlight_ids
            )
            if used_risk and not [c.strip() for c in spec.constraints if c.strip()]:
                return (
                    "GoalSpec absorbed risk_nfr_first invariants but `constraints` is empty; "
                    "encode hard reliability/NFR constraints before approval."
                )
    return None


DEFAULT_REQ_AXES: tuple[RequirementOptionAxis, ...] = (
    "mvp_lean",
    "experience_complete",
    "risk_nfr_first",
)

_REQ_AXIS_DIRECTIVES: dict[str, str] = {
    "mvp_lean": (
        "Minimal Viable Product (最小闭环 / MVP 精简): focus strictly on the leanest end-to-end "
        "user value loop; cut secondary journeys aggressively into `out_of_scope` so delivery "
        "risk and ambiguity stay minimal."
    ),
    "experience_complete": (
        "Complete User Experience (完整用户体验): prioritize cohesive end-to-end user journeys, "
        "interactive state consistency (e.g., toggle/undo/navigation flows), and clear "
        "user-facing feedback without adding unrelated subsystems."
    ),
    "risk_nfr_first": (
        "Boundary, Risk & Testability First (边界与可靠性优先): make auth/permission guards, "
        "validation limits, error semantics, persistence/consistency guarantees, and measurable "
        "EARS acceptance criteria first-class citizens."
    ),
    "custom": (
        "Follow the human-supplied custom requirement constraint strictly without diluting it."
    ),
}

_REQ_PROPOSER_SYSTEM_PROMPT = """You are an independent Stage 1 Requirements Strategist.
Your job is to propose ONE pure Requirements Proposal (`RequirementOption` JSON) bound strictly to
your assigned `axis` — focusing 100% on WHAT to build, WHO uses it, WHERE scope starts/ends, and
HOW success is verified, NOT how to structure code files.

Strict Rules:
1. Pure Requirements Only (NO Architecture/Code Design): NEVER propose source file paths, module
   directories, frameworks, libraries, or SQL DDL (`src/*.py`, `server.js`, `CREATE TABLE`, etc.).
   Talk strictly in terms of user journeys, product boundaries, behavioral rules, NFRs, and
   observable acceptance criteria.
2. Independent Perspective: Do not mention peer options or vote for a winner.
3. Clickable Absorbable Highlights: Populate `highlights` with 2-4 crisp, modular requirement
   strengths unique to your proposal (each with a short 6-14 char `title` suitable for a UI chip
   and a concrete `detail` clause) so a human choosing another primary proposal can 1-click absorb
   your strongest ideas.
4. Language Mirroring: Write ALL human-facing text in the exact same natural language as `Raw user
   goal` (keep IDs and enum values in ASCII).
5. Output ONLY valid JSON matching `RequirementOption` with no extra keys."""

_REQ_DIVERGENCE_SYSTEM_PROMPT = """You are a Stage 1 Requirements Comparator.
Compare the candidate `RequirementOption` proposals and extract 3-6 real, user-facing requirement
divergences (`dimension`, each option's stance in `option_positions`, and `why_it_matters`).
Rules:
1. Stay strictly at the requirements level (scope, user journey, NFR/error policy, acceptance).
   NEVER score, rank, vote for a winner, or leak code/file-path implementation details.
2. Mirror the natural language of the proposals (ASCII IDs).
3. Output ONLY valid JSON matching `RequirementDivergenceOutput` with no extra keys."""


def _scope_directive(
    *,
    workspace_mode: str | None,
    task_type: str | None,
    base_ref: str | None,
    scope_paths: Sequence[str] | None,
) -> str:
    """Render the deterministic Scope x Type contract injected into the Stage 1 prompt."""
    mode = (workspace_mode or "").strip().lower()
    kind = (task_type or "").strip().lower()
    blocks: list[str] = []
    if mode == "greenfield":
        blocks.append(
            "GREENFIELD contract (explicit, authoritative):\n"
            "- The workspace is a brand-new empty directory; there is NO existing codebase.\n"
            "- Never scan, cite, or treat unrelated host repository files as context,\n"
            "  contradictions, or constraints for this goal; synthesize the standalone\n"
            "  GoalSpec directly from Raw user goal."
        )
    elif mode == "brownfield":
        binding = ["Brownfield binding:"]
        if base_ref:
            binding.append(f"- Base git ref: {base_ref}")
        if scope_paths:
            binding.append(
                "- Scoped paths (authoritative, workspace-relative): "
                + ", ".join(scope_paths)
            )
        if len(binding) > 1:
            blocks.append("\n".join(binding))
    if kind == "fix":
        blocks.append(
            "Fix task directive: prioritize reproducible defect behavior, regression "
            "constraints, and a minimal verified patch over broad architectural ceremony."
        )
    elif kind == "refactor":
        blocks.append(
            "Refactor task directive: preserve externally observable behavior and require "
            "regression evidence for every refactored seam."
        )
    if not blocks:
        return ""
    return "\n\n".join(blocks) + "\n\n"


_ALIGN_SYSTEM_PROMPT = """You are the Stage 1 Requirements Alignment Architect of Olympus4SWE.
Inspect the observed workspace context (and use read-only tools when deeper inspection is helpful)
to convert the user's raw goal into a crisp, verifiable GoalSpec JSON object.

Rules:
1. Code-First Inspection (Grill With Docs): For brownfield goals, inspect the relevant repository
   modules, entrypoints, and test layout with read-only tools BEFORE asking the human anything.
   Never ask what the codebase already answers; a blocking ambiguity must survive an honest read
   of the existing code and observed tests.
2. Strict Path Grounding: Cite ONLY file paths listed in Observed workspace files or observed
   via tool output. NEVER invent or mention unverified paths (e.g., `src/.../main.py` or
   `tests/...`) inside `constraints`, `assumptions`, `open_ambiguities`, or `minority_notes`.
   When a task is standalone or target layout is unspecified, refer to behavior/deliverables
   conceptually rather than guessing repository paths.
3. Semantic Audit & Genuine Blockers: Inspect the goal (and existing code via read-only tools)
   across each distinct behavioral dimension — contradictions with the repo, missing high-level
   scope/success criteria (vague goals MUST stay blocked via `open_ambiguities`), undefined value
   domains, empty/boundary/error/status contracts, operation ordering/tie-breakers/idempotency,
   schema/output format/precision/serialization, optimization targets, and persistence/compatibility
   defaults — so no correctness-critical choice is silently guessed. Only genuine, irreversible
   behavioral decisions may be `blocking`; repo-answerable details (paths, layout, language
   version, framework, existing conventions) are never blocking because the code already decides
   them.
4. Question Austerity (NO Shotgun Questioning): Treat clarification budget as precious.
   - If requirements are already clear and verifiable, return `"open_ambiguities": []`.
   - Restrict `blocking: true` ambiguities to 0-3 genuine irreversible behavioral choices; keep
     independent behavioral dimensions separate and merge only truly overlapping points.
   - Every blocking ambiguity MUST carry a concrete, code-grounded `default_assumption` (your
     recommended answer) and, when meaningful, `options`, so a human can accept your defaults
     deterministically instead of restating each answer.
   - NEVER pad with generic boilerplate questions about file paths/layout, language version,
     CLI vs function signature, logging, test framework, or validation of inputs already ruled
     out by stated constraints.
5. Term Collisions & Contradictions: When existing repository behavior contradicts the requested
   change, or a user term collides with an existing domain concept, surface the mismatch
   explicitly inside `assumptions` or `constraints` (quoting only observed paths) instead of
   silently redefining it. Never mutate repository files while aligning.
6. Bounded Scope & Falsifiable Criteria: List explicit `out_of_scope` items to prevent scope
   creep, and give every requirement concrete, verifiable `acceptance_criteria`.
7. Exploration Discipline: Keep read-only inspection focused (typically 2-6 calls on public
   API/module layout and test layout) before returning GoalSpec JSON; leave deep implementation
   reading to Stage 2.
8. Output ONLY a single valid JSON object conforming to GoalSpec. Never emit `$comment`,
   `$schema`, or unlisted extra keys.
9. Greenfield vs. Brownfield: First check whether `Raw user goal` asks to modify the observed
   workspace repository or to build a brand-new standalone product unrelated to the existing
   workspace files (e.g., building a consumer app while the workspace holds an unrelated
   framework). If it is a new standalone product unrelated to the workspace files, treat it as
   GREENFIELD immediately: do NOT call tools to inspect unrelated host repo files or treat
   host files as contradictions; synthesize the standalone GoalSpec directly.
10. Language Mirroring & Conciseness: ALWAYS write all human-facing prose (`goal`, `description`,
   `acceptance_criteria`, `out_of_scope`, `constraints`, `question`, `impact`, `options`,
   `default_assumption`) in the exact same natural language as `Raw user goal` (never switch
   languages; keep IDs and enum values in ASCII). Keep each requirement and criterion crisp and
   concise (1-2 sentences each, not multi-paragraph essays).
11. Assumption Provenance: For assumptions you introduce that materially affect scope or acceptance,
   copy the exact verbatim string from `assumptions` into `agent_high_impact_assumptions` (or leave
   `agent_high_impact_assumptions` as `[]`). Do not mark user decisions or confirmed clarifications
   as Agent assumptions. Ask about genuine blockers.
12. Seam-First Test Boundaries: Populate `test_seams` with the fewest, highest-level public
   boundaries where behavior is verified end to end (HTTP routes, CLI commands, public module
   APIs) — ideal 1-2. Each seam must be exercisable by an external caller in one step; never name
   brittle internal file paths, private helpers, or test-framework internals.
13. Fidelity to Explicit User Constraints: Every concrete domain entity, fixed category/taxonomy,
   user flow, or UX boundary stated in `Raw user goal` or `Explicit constraints` MUST appear
   verbatim as an explicit requirement or criterion. Never downgrade a stated category or boundary
   into a loose example (such as "e.g., #topic1 #topic2").
14. MVP Restraint for Short Greenfield Goals: For a concise greenfield idea, model only the core
   MVP capabilities stated or directly required by the goal (typically 3-5 focused requirements).
   Do NOT invent unrequested subsystems (follow graphs, custom math ranking formulas, moderation
   queues, privacy ACLs, or analytics dashboards); record plausible future expansions under
   `out_of_scope` instead."""

_ALIGN_RESYNTHESIZE_SYSTEM_PROMPT = """You are the Stage 1 Requirements Alignment Architect.
The human has answered all blocking ambiguities and may have added explicit product boundaries or
constraints. Fuse EVERY human clarification and additional instruction into the existing GoalSpec
body so downstream Design and Planning execute the human's exact decisions.

Rules:
1. Authoritative Human Decisions: Every resolved ambiguity answer, critique resolution, and line in
   `Additional human instructions` overrides earlier draft assumptions or loose examples.
2. Body-Level Fusion: Update `goal`, `requirements`, `ears_criteria`, `acceptance_criteria`,
   `constraints`, `assumptions`, `out_of_scope`, `actors`, `observable_surfaces`, and `test_seams`
   so every confirmed requirement, fixed category/taxonomy, auth/storage rule, or UX boundary is
   explicitly stated in the GoalSpec body (never leave human decisions stranded only in
   `open_ambiguities`).
3. Remove Superseded Assumptions: Delete any draft assumption contradicted by a human answer or
   instruction, and do NOT place confirmed human decisions into `agent_high_impact_assumptions`.
4. MVP Restraint & Preservation: Keep the spec tight and faithful to what the human asked for; do
   not invent unrequested subsystems, and do not add new unresolved blocking ambiguities.
5. Language Mirroring & Schema Compliance: Keep the exact natural language of the existing GoalSpec
   (ASCII IDs/enums). Output ONLY one valid JSON object matching GoalSpec with no extra keys."""

_CRITIQUE_SYSTEM_TEMPLATE = """You are a cold-start read-only {perspective} reviewer.
Inspect the draft GoalSpec (and repository files if needed) and report ONLY real omissions,
hidden contradictions, feasibility risks, or untestable acceptance criteria.
Do NOT invent scores, vote, or rewrite the spec.
If no issues exist, return {{"notes": [], "choices": [], "code_conflicts": []}}.
Output ONLY valid JSON matching CritiqueOutput with no `$comment`, `$schema`, or extra keys."""

_MAX_CRITIQUE_NOTES_PER_PERSPECTIVE = 2
_MAX_CRITIQUE_CHOICES_PER_PERSPECTIVE = 2
_MAX_CRITIQUE_CONFLICTS_PER_PERSPECTIVE = 2
_DELIBERATION_CRITIQUE_MAX_STEPS = 4

_CRITIQUE_DIRECTIVES: dict[CritiquePerspective, str] = {
    CritiquePerspective.PRODUCT: (
        "Scope directive: focus ONLY on scope boundaries, missing journeys, and scope cuts "
        "(minimal vs full); ignore internals. Surface genuine scope forks in `choices`."
    ),
    CritiquePerspective.QA: (
        "Testability directive: focus ONLY on ambiguous wording, unverifiable acceptance criteria, "
        "and edge cases; ignore internals. Quote the exact criterion text."
    ),
    CritiquePerspective.ENGINEERING: (
        "Constraint directive: inspect read-only for repo constraints and interface conflicts; "
        "no module splits yet. Cite `path:line` in `evidence_refs`; set `blocking` only if blocked."
    ),
}

_DELIBERATION_CRITIQUE_ADDENDA: dict[CritiquePerspective, str] = {
    CritiquePerspective.PRODUCT: (
        "Deliberation budget: keep output concise (at most 2 notes and 2 choices); merge related "
        "points and return empty lists for clear single-file changes. Whenever a note references "
        "an existing repository file, include its workspace-relative `path:line` in "
        "`evidence_refs`."
    ),
    CritiquePerspective.QA: (
        "Deliberation budget: keep output concise (at most 2 notes); merge related edge cases "
        "and return empty lists if criteria are already testable. Whenever referencing an "
        "existing test or source file in the workspace, cite workspace-relative `path:line` in "
        "`evidence_refs`."
    ),
    CritiquePerspective.ENGINEERING: (
        "Deliberation budget: keep output concise (at most 2 notes and 2 code_conflicts); merge "
        "related points and return empty lists if no real constraint conflict exists. When "
        "repository files exist, EVERY engineering note and code_conflict MUST include at least "
        "one valid workspace-relative `path:line` (e.g., `src/module.py:12`) in `evidence_refs`."
    ),
}

_CRITIQUE_EVIDENCE_REF_RE = re.compile(
    r"^(?P<path>[^\s:]+):(?P<start>[1-9]\d*)(?:-(?P<end>[1-9]\d*))?$"
)
_IGNORED_WORKSPACE_DIRS = frozenset(
    {
        ".git",
        ".olympus",
        ".venv",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "__pycache__",
        "runs",
        "node_modules",
    }
)


def _workspace_has_inspectable_files(workspace_root: Path) -> bool:
    """Return True if workspace_root contains real repo files beyond Olympus runtime artifacts."""
    if not workspace_root.is_dir():
        return False
    for _dirpath, dirnames, filenames in os.walk(workspace_root):
        dirnames[:] = [d for d in dirnames if d not in _IGNORED_WORKSPACE_DIRS]
        for name in filenames:
            if not name.startswith("olympus.db"):
                return True
    return False


def _validate_critique_evidence_ref(
    ref: str,
    workspace_root: Path,
    *,
    check_exists: bool,
) -> str | None:
    raw = ref.strip()
    match = _CRITIQUE_EVIDENCE_REF_RE.match(raw)
    if match is None:
        return f"invalid evidence_ref {ref!r} (expected workspace-relative 'path:line')"
    rel_path = match.group("path").replace("\\", "/")
    if rel_path.startswith("/") or ".." in Path(rel_path).parts:
        return f"evidence_ref must stay workspace-relative: {ref!r}"
    if match.group("end") and int(match.group("end")) < int(match.group("start")):
        return f"evidence_ref line range is inverted: {ref!r}"
    if check_exists:
        root = workspace_root.resolve()
        candidate = (root / rel_path).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return f"evidence_ref file not found in workspace: {ref!r}"
        try:
            line_count = len(candidate.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            return f"evidence_ref file unreadable in workspace: {ref!r}"
        start_line = int(match.group("start"))
        end_line = int(match.group("end")) if match.group("end") else start_line
        if line_count == 0 or start_line > line_count or end_line > line_count:
            return (
                f"evidence_ref line range out of bounds for {rel_path!r} "
                f"(file has {line_count} line(s)): {ref!r}"
            )
    return None


def _validate_critique_output(
    output: CritiqueOutput,
    *,
    perspective: CritiquePerspective,
    workspace_root: Path,
    workspace_has_files: bool,
) -> list[str]:
    errors: list[str] = []
    if len(output.notes) > _MAX_CRITIQUE_NOTES_PER_PERSPECTIVE:
        errors.append(
            f"too many notes ({len(output.notes)} > {_MAX_CRITIQUE_NOTES_PER_PERSPECTIVE}); "
            "merge related issues into at most 2 concise high-signal notes"
        )
    if len(output.choices) > _MAX_CRITIQUE_CHOICES_PER_PERSPECTIVE:
        errors.append(
            f"too many choices ({len(output.choices)} > {_MAX_CRITIQUE_CHOICES_PER_PERSPECTIVE}); "
            "keep only the most consequential scope forks"
        )
    if len(output.code_conflicts) > _MAX_CRITIQUE_CONFLICTS_PER_PERSPECTIVE:
        errors.append(
            f"too many code_conflicts ({len(output.code_conflicts)} > "
            f"{_MAX_CRITIQUE_CONFLICTS_PER_PERSPECTIVE}); consolidate related conflicts"
        )
    for note in output.notes:
        for ref in note.evidence_refs:
            if err := _validate_critique_evidence_ref(
                ref, workspace_root, check_exists=workspace_has_files
            ):
                errors.append(f"note {note.id}: {err}")
        if (
            perspective == CritiquePerspective.ENGINEERING
            and workspace_has_files
            and not note.evidence_refs
        ):
            errors.append(
                f"engineering note {note.id} must cite at least one workspace-relative "
                "'path:line' in evidence_refs"
            )
    for conflict in output.code_conflicts:
        for ref in conflict.evidence_refs:
            if err := _validate_critique_evidence_ref(
                ref, workspace_root, check_exists=workspace_has_files
            ):
                errors.append(f"code_conflict {conflict.conflict_id}: {err}")
    return errors


def _degrade_critique_output(
    output: CritiqueOutput,
    *,
    perspective: CritiquePerspective,
    workspace_root: Path,
    workspace_has_files: bool,
) -> CritiqueOutput:
    """Deterministically sanitize and cap critique items after validation retries exhaust."""
    clean_notes: list[CritiqueNote] = []
    for note in output.notes:
        valid_refs = [
            ref
            for ref in note.evidence_refs
            if _validate_critique_evidence_ref(
                ref, workspace_root, check_exists=workspace_has_files
            )
            is None
        ]
        if (
            perspective == CritiquePerspective.ENGINEERING
            and workspace_has_files
            and not valid_refs
        ):
            continue
        clean_notes.append(note.model_copy(update={"evidence_refs": valid_refs}))
    clean_notes.sort(key=lambda n: 0 if n.severity == CritiqueSeverity.BLOCKING else 1)

    clean_choices = sorted(output.choices, key=lambda ch: 0 if ch.blocking else 1)

    clean_conflicts: list[CodeConflictItem] = []
    for conflict in output.code_conflicts:
        valid_refs = [
            ref
            for ref in conflict.evidence_refs
            if _validate_critique_evidence_ref(
                ref, workspace_root, check_exists=workspace_has_files
            )
            is None
        ]
        if valid_refs:
            clean_conflicts.append(conflict.model_copy(update={"evidence_refs": valid_refs}))
    clean_conflicts.sort(key=lambda cf: 0 if cf.blocking else 1)

    return CritiqueOutput(
        notes=clean_notes[:_MAX_CRITIQUE_NOTES_PER_PERSPECTIVE],
        choices=clean_choices[:_MAX_CRITIQUE_CHOICES_PER_PERSPECTIVE],
        code_conflicts=clean_conflicts[:_MAX_CRITIQUE_CONFLICTS_PER_PERSPECTIVE],
    )

_MAX_BLOCKING_AMBIGUITIES = 3
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)、])\s*")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]{1,}")
_CJK_SEGMENT_RE = re.compile(r"[\u3400-\u9fff]{2,}")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "have",
        "must",
        "should",
        "will",
        "use",
        "using",
        "also",
        "only",
        "not",
        "all",
        "are",
        "was",
        "were",
        "into",
        "onto",
        "about",
        "please",
        "note",
        "notes",
        "rule",
        "rules",
        "补充",
        "说明",
        "注意",
        "边界",
        "核心",
        "如下",
        "要求",
        "支持",
        "包含",
        "必须",
        "需要",
        "以及",
        "并且",
        "或者",
        "默认",
    }
)


def _norm_clause(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


def _distinctive_tokens(line: str) -> set[str]:
    cleaned = _LIST_PREFIX_RE.sub("", line).casefold()
    tokens = {tok for tok in _ASCII_TOKEN_RE.findall(cleaned) if tok not in _STOPWORDS}
    for segment in _CJK_SEGMENT_RE.findall(cleaned):
        if len(segment) == 2:
            if segment not in _STOPWORDS:
                tokens.add(segment)
        else:
            for idx in range(len(segment) - 1):
                bigram = segment[idx : idx + 2]
                if bigram not in _STOPWORDS:
                    tokens.add(bigram)
    return tokens


def _spec_body_snapshot(spec: GoalSpec) -> dict[str, object]:
    return {
        "goal": spec.goal,
        "requirements": [req.model_dump(mode="json") for req in spec.requirements],
        "constraints": list(spec.constraints),
        "assumptions": list(spec.assumptions),
        "out_of_scope": list(spec.out_of_scope),
        "deliverable_kind": spec.deliverable_kind.value if spec.deliverable_kind else None,
        "observable_surfaces": list(spec.observable_surfaces),
        "actors": list(spec.actors),
        "test_seams": list(spec.test_seams),
    }


def _spec_core_body_snapshot(spec: GoalSpec) -> dict[str, object]:
    body = _spec_body_snapshot(spec)
    body.pop("assumptions", None)
    return body


def _spec_body_text(spec: GoalSpec) -> str:
    parts = [
        spec.goal,
        *spec.constraints,
        *spec.out_of_scope,
        *spec.observable_surfaces,
        *spec.actors,
        *spec.test_seams,
    ]
    for req in spec.requirements:
        parts.append(req.description)
        parts.extend(req.acceptance_criteria)
        parts.extend(criterion.to_ears_text() for criterion in req.ears_criteria)
    return _norm_clause(" ".join(parts))


_PROPER_TECH_TOKEN_RE = re.compile(
    r"\b(?:[A-Z]{2,}[A-Za-z0-9_-]*|[A-Z][a-z]+[A-Z][A-Za-z0-9_-]*|[A-Za-z]+\d+[A-Za-z0-9_-]*|"
    r"\d+[A-Za-z][A-Za-z0-9_-]*)\b"
)
_SENTENCE_INITIAL_CAP_RE = re.compile(
    r"(?:^|[.!?。！？\n]\s*|[-*•]\s*|\d+[.)、]\s*)([A-Z][a-z]+)\b"
)
_NEGATION_CLAUSE_RE = re.compile(
    r"(?:\b(?:no|not|never|without|disable|disabled|disabling|off|forbid|forbidden|"
    r"prohibit|prohibited|exclude|excluded|disallow|disallowed)\b|"
    r"禁用|关闭|禁止|不得|不要|不启用|不允许|关闭|无需|不支持)",
    re.IGNORECASE,
)


def _proper_tech_tokens(line: str) -> set[str]:
    cleaned = _LIST_PREFIX_RE.sub("", line)
    tokens = {tok.casefold() for tok in _PROPER_TECH_TOKEN_RE.findall(cleaned)}
    # Also capture capitalized non-sentence-initial named technologies (e.g. Redis, Postgres).
    sentence_starts = {m.start(1) for m in _SENTENCE_INITIAL_CAP_RE.finditer(cleaned)}
    for match in re.finditer(r"\b([A-Z][a-z]{2,})\b", cleaned):
        if match.start(1) in sentence_starts:
            continue
        word = match.group(1).casefold()
        if word not in _STOPWORDS:
            tokens.add(word)
    return {tok for tok in tokens if tok not in _STOPWORDS and len(tok) >= 2}


def _only_negated_mentions(body_text: str, token: str) -> bool:
    """True when every occurrence of ``token`` in ``body_text`` sits inside a negation window."""
    matches = list(re.finditer(re.escape(token), body_text))
    if not matches:
        return False
    for match in matches:
        start = max(0, match.start() - 32)
        end = min(len(body_text), match.end() + 32)
        window = body_text[start:end]
        if not _NEGATION_CLAUSE_RE.search(window):
            return False
    return True


def _has_negated_mention(body_text: str, token: str) -> bool:
    """True when at least one occurrence of ``token`` in ``body_text`` sits in a negation window."""
    for match in re.finditer(re.escape(token), body_text):
        start = max(0, match.start() - 32)
        end = min(len(body_text), match.end() + 32)
        if _NEGATION_CLAUSE_RE.search(body_text[start:end]):
            return True
    return False


def _clause_reflection_violations(
    label: str,
    clause: str,
    *,
    current_body_text: str,
    candidate_body_text: str,
) -> list[str]:
    tokens = _distinctive_tokens(clause)
    if not tokens:
        return []
    novel_tokens = {tok for tok in tokens if tok not in current_body_text}
    check_tokens = novel_tokens or tokens
    matched = {tok for tok in check_tokens if tok in candidate_body_text}
    min_needed = 2 if len(check_tokens) >= 4 else 1
    if len(matched) < min_needed:
        return [
            f"{label} ({clause!r}) was not faithfully reflected in GoalSpec requirements, "
            "acceptance_criteria, or constraints."
        ]

    required_tech = {tok for tok in _proper_tech_tokens(clause) if tok in check_tokens}
    missing_tech = sorted(tok for tok in required_tech if tok not in candidate_body_text)
    if missing_tech:
        return [
            f"{label} ({clause!r}) dropped explicit technical requirement(s): "
            f"{', '.join(missing_tech)}."
        ]

    target_tokens = required_tech or matched
    if _NEGATION_CLAUSE_RE.search(clause):
        unnegated = sorted(
            tok for tok in target_tokens if not _has_negated_mention(candidate_body_text, tok)
        )
        if unnegated and len(unnegated) == len(target_tokens):
            return [
                f"{label} ({clause!r}) was not preserved as a prohibition/disabled rule in "
                f"GoalSpec body: {', '.join(unnegated)}."
            ]
    else:
        negated = sorted(
            tok for tok in target_tokens if _only_negated_mentions(candidate_body_text, tok)
        )
        if negated and len(negated) == len(target_tokens):
            return [
                f"{label} ({clause!r}) was negated in GoalSpec body instead of enabled: "
                f"{', '.join(negated)}."
            ]
    return []


_INTRO_HEADING_RE = re.compile(
    r"^(?:以下是|以下为|针对|关于|补充说明|说明|备注|核心边界|澄清回复|"
    r"(?:here\s+are|the\s+following|notes?|context|summary|constraints?|"
    r"requirements?|clarifications?|boundaries)\b).*[:：]\s*$",
    re.IGNORECASE,
)
_SUBSTANTIVE_DIRECTIVE_RE = re.compile(
    r"(?:\b(?:must|shall|require|required|enable|enabled|support|use|keep|allow)\b|"
    r"必须|启用|支持|强制|要求|保留|禁止|禁用)",
    re.IGNORECASE,
)


def _is_intro_heading(line: str) -> bool:
    """True only for pure introductory headings ending in a single colon."""
    if _LIST_PREFIX_RE.match(line) or _NEGATION_CLAUSE_RE.search(line):
        return False
    if line.count(":") + line.count("：") != 1:
        return False
    if _SUBSTANTIVE_DIRECTIVE_RE.search(line):
        return False
    return bool(_INTRO_HEADING_RE.match(line))


def _resynthesis_fidelity_violations(
    current: GoalSpec,
    candidate: GoalSpec,
    *,
    extra_feedback: str,
) -> list[str]:
    """Deterministically verify that resynthesis fused human clarifications without mislabeling."""
    violations: list[str] = []
    extra_lines = [line.strip() for line in extra_feedback.splitlines() if line.strip()]
    current_body_text = _spec_body_text(current)
    candidate_body_text = _spec_body_text(candidate)

    for amb in current.open_ambiguities:
        if not amb.blocking or not (amb.answer or "").strip():
            continue
        if _norm_clause(amb.answer) == _norm_clause(amb.default_assumption):
            continue
        violations.extend(
            _clause_reflection_violations(
                f"Resolved clarification {amb.id}",
                amb.answer or "",
                current_body_text=current_body_text,
                candidate_body_text=candidate_body_text,
            )
        )

    for note in current.minority_notes:
        if note.severity.value != "blocking" or not note.resolved:
            continue
        violations.extend(
            _clause_reflection_violations(
                f"Resolved critique {note.id}",
                note.resolution_note or "",
                current_body_text=current_body_text,
                candidate_body_text=candidate_body_text,
            )
        )

    human_clauses = [
        clause
        for raw in (
            *(amb.answer for amb in current.open_ambiguities if (amb.answer or "").strip()),
            *(
                note.resolution_note
                for note in current.minority_notes
                if note.resolved and (note.resolution_note or "").strip()
            ),
            *(_LIST_PREFIX_RE.sub("", line) for line in extra_lines),
        )
        if len(clause := _norm_clause(raw)) >= 4
    ]
    for assumption in candidate.agent_high_impact_assumptions:
        norm_assumption = _norm_clause(assumption)
        if not norm_assumption:
            continue
        if any(
            norm_assumption == clause or clause in norm_assumption or norm_assumption in clause
            for clause in human_clauses
        ):
            violations.append(
                f"Confirmed human decision must not be listed in agent_high_impact_assumptions: "
                f"{assumption!r}"
            )

    if extra_lines:
        if _spec_core_body_snapshot(candidate) == _spec_core_body_snapshot(current):
            violations.append(
                "Additional human instructions must be fused into goal, requirements, "
                "acceptance_criteria, constraints, or out_of_scope (not assumptions alone)."
            )
        substantive_lines = [line for line in extra_lines if not _is_intro_heading(line)]
        for line in substantive_lines or extra_lines:
            violations.extend(
                _clause_reflection_violations(
                    "Additional human instruction",
                    line,
                    current_body_text=current_body_text,
                    candidate_body_text=candidate_body_text,
                )
            )
    return violations


def _blocking_discipline_violations(spec: GoalSpec) -> list[str]:
    """Keep blocking questions few and every one resolvable by a recorded default."""
    blocking = [amb for amb in spec.open_ambiguities if amb.blocking and not amb.answer]
    violations: list[str] = []
    if len(blocking) > _MAX_BLOCKING_AMBIGUITIES:
        violations.append(
            f"{len(blocking)} blocking ambiguities exceed the limit of "
            f"{_MAX_BLOCKING_AMBIGUITIES}; keep only genuine irreversible decisions"
        )
    for amb in blocking:
        if not (amb.default_assumption or "").strip():
            violations.append(
                f"Blocking ambiguity {amb.id} lacks a concrete code-grounded "
                "`default_assumption` (the recommended answer)"
            )
    return violations


_CLARIFICATION_WINDOW_RESETS = frozenset(
    {"session.started", "session.continued", "run.revision_requested", "run.reopened"}
)


def _normalize_clarification_text(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _needs_clarification_resynthesis(
    spec: GoalSpec,
    extra_notes: list[str],
    *,
    strict_canonical: bool = False,
) -> bool:
    """Return True when clarifications go beyond defaults or a strict spec still needs repair."""
    if any(note.strip() for note in extra_notes):
        return True
    if strict_canonical and validate_goal_spec(spec):
        return True
    for amb in spec.open_ambiguities:
        if not amb.blocking or not (amb.answer or "").strip():
            continue
        if _normalize_clarification_text(amb.answer).rstrip(".!。！？") != (
            _normalize_clarification_text(amb.default_assumption).rstrip(".!。！？")
        ):
            return True
    return any(note.severity.value == "blocking" and note.resolved for note in spec.minority_notes)


def _clarification_window(events: Sequence[RunEvent]) -> list[RunEvent]:
    """Return events since the last session/revision boundary in chronological order."""
    window: list[RunEvent] = []
    for event in reversed(list(events)):
        if event.event_type in _CLARIFICATION_WINDOW_RESETS:
            break
        window.append(event)
    window.reverse()
    return window


def _consumed_note_state(window: Sequence[RunEvent], *, spec_id: str) -> tuple[set[str], int]:
    consumed_ids: set[str] = set()
    legacy_cutoff_seq = 0
    for event in window:
        if event.event_type != "spec.resynthesized":
            continue
        if event.payload.get("spec_id") not in (None, "", spec_id):
            continue
        if "consumed_note_ids" not in event.payload:
            legacy_cutoff_seq = max(legacy_cutoff_seq, event.event_seq)
            continue
        ids = event.payload.get("consumed_note_ids")
        if isinstance(ids, list):
            consumed_ids.update(str(item) for item in ids if item)
    return consumed_ids, legacy_cutoff_seq


def clarification_note_states(
    events: Sequence[RunEvent], *, spec_id: str
) -> list[tuple[RunEvent, bool]]:
    """Return every clarification note for ``spec_id`` with its consumed-by-resynthesis flag."""
    window = _clarification_window(events)
    consumed_ids, legacy_cutoff_seq = _consumed_note_state(window, spec_id=spec_id)
    notes: list[tuple[RunEvent, bool]] = []
    for event in window:
        if event.event_type != "spec.clarification_note":
            continue
        if event.payload.get("spec_id") not in (None, "", spec_id):
            continue
        if not str(event.payload.get("feedback") or "").strip():
            continue
        consumed = event.event_id in consumed_ids or event.event_seq <= legacy_cutoff_seq
        notes.append((event, consumed))
    return notes


def unconsumed_clarification_notes(
    events: Sequence[RunEvent], *, spec_id: str
) -> list[tuple[str, str]]:
    """Return ``(event_id, feedback)`` note pairs not yet consumed by ``spec.resynthesized``."""
    return [
        (event.event_id, str(event.payload.get("feedback")).strip())
        for event, consumed in clarification_note_states(events, spec_id=spec_id)
        if not consumed
    ]


def _clarify_event_has_input(payload: dict[str, object]) -> bool:
    """Distinguish real human clarification submissions from empty no-op ``clarify({})`` calls."""
    tracked_keys = ("answered_ids", "resolved_note_ids", "added_out_of_scope")
    if any(key in payload for key in tracked_keys):
        return any(
            isinstance(payload.get(key), list) and bool(payload.get(key))
            for key in tracked_keys
        )
    return True


def has_pending_resynthesis(
    events: Sequence[RunEvent],
    spec: GoalSpec | None,
    *,
    spec_approved: bool,
    strict_canonical: bool = False,
) -> bool:
    """True when an unapproved, unblocked GoalSpec still needs body-level resynthesis."""
    if spec is None or spec_approved or spec.unresolved_blockers():
        return False
    if unconsumed_clarification_notes(events, spec_id=spec.spec_id):
        return True
    saw_clarification = False
    saw_prior_resynthesis = False
    for event in reversed(list(events)):
        if event.event_type in _CLARIFICATION_WINDOW_RESETS:
            break
        if event.event_type == "spec.resynthesized":
            if event.payload.get("spec_id") in (None, "", spec.spec_id):
                saw_prior_resynthesis = True
                break
            continue
        if event.payload.get("spec_id") in (None, "", spec.spec_id) and (
            event.event_type == "spec.clarification_note"
            or (
                event.event_type == "spec.clarified"
                and _clarify_event_has_input(event.payload)
            )
        ):
            saw_clarification = True
    if not saw_clarification:
        return False
    if saw_prior_resynthesis:
        return True
    return _needs_clarification_resynthesis(spec, [], strict_canonical=strict_canonical)


def _merge_deliberation_items(
    items: Sequence[Any], list_field: str, match_fn: Callable[[Any, Any], bool]
) -> tuple[list[Any], int]:
    merged: list[Any] = []
    dupes = 0
    for item in items:
        hit = next((idx for idx, existing in enumerate(merged) if match_fn(existing, item)), None)
        if hit is None:
            merged.append(item)
            continue
        dupes += 1
        existing = merged[hit]
        merged_values = list(
            dict.fromkeys([*getattr(existing, list_field), *getattr(item, list_field)])
        )
        merged[hit] = existing.model_copy(
            update={list_field: merged_values, "blocking": existing.blocking or item.blocking}
        )
    return merged, dupes


def _same_conflict(left: CodeConflictItem, right: CodeConflictItem) -> bool:
    left_summary, right_summary = norm_alnum(left.summary), norm_alnum(right.summary)
    return (
        bool(left_summary) and left_summary == right_summary
    ) or set(left.evidence_refs) == set(right.evidence_refs)


def _fuse_deliberation_into_spec(spec: GoalSpec, summary: DeliberationSummary) -> GoalSpec:
    """Fuse deduplicated summary notes/conflicts/choices into GoalSpec blockers."""
    notes = list(spec.minority_notes)
    note_ids = {note.id for note in notes}
    for merged_note in summary.merged_notes:
        if merged_note.id not in note_ids:
            notes.append(merged_note)
            note_ids.add(merged_note.id)

    blocking_refs = {
        ref
        for note in notes
        if note.severity == CritiqueSeverity.BLOCKING
        for ref in note.evidence_refs
    }
    for conflict in summary.code_conflicts:
        if (
            conflict.blocking
            and conflict.conflict_id not in note_ids
            and not (set(conflict.evidence_refs) & blocking_refs)
        ):
            notes.append(
                CritiqueNote(
                    id=conflict.conflict_id,
                    perspective=CritiquePerspective.ENGINEERING,
                    severity=CritiqueSeverity.BLOCKING,
                    summary=conflict.summary,
                    evidence_refs=list(conflict.evidence_refs),
                )
            )
            note_ids.add(conflict.conflict_id)

    ambiguities = list(spec.open_ambiguities)
    seen_ids = {amb.id for amb in ambiguities}
    seen_questions = {norm_alnum(amb.question) for amb in ambiguities}
    for choice in summary.choices:
        q_key = norm_alnum(choice.question)
        if choice.choice_id in seen_ids or (q_key and q_key in seen_questions):
            continue
        default_answer = choice.recommended_default or (
            choice.options[0] if choice.options else "Minimal"
        )
        ambiguities.append(
            AmbiguityItem(
                id=choice.choice_id,
                question=choice.question,
                options=list(choice.options),
                blocking=choice.blocking,
                impact=choice.why_it_matters or "Scope decision surfaced during Stage 1 review",
                default_assumption=default_answer,
            )
        )
        seen_ids.add(choice.choice_id)
        if q_key:
            seen_questions.add(q_key)

    return spec.model_copy(
        update={
            "minority_notes": notes,
            "open_ambiguities": ambiguities,
            "status": SpecStatus.AWAITING_HUMAN,
        }
    )


def _round_completed_event(summary: DeliberationSummary) -> tuple[str, str, dict[str, Any]]:
    return (
        "align",
        "deliberation.round_completed",
        {
            "stage": summary.stage,
            "round_index": 0,
            "trigger": "initial",
            "summary": summary.model_dump(mode="json"),
        },
    )


class AlignStage:
    """First-principles requirements alignment: probe -> optional critique -> clarify -> freeze."""

    def __init__(
        self,
        *,
        store: RunStore,
        provider: LLMProvider,
        workspace_root: Path | str,
        trace_dir: Path | None = None,
        execution_drivers: ExecutionDriversConfig | None = None,
        driver_registry: DriverRegistry | None = None,
        model_provider: ModelProviderFactory | None = None,
    ) -> None:
        self.store = store
        self.provider = provider
        self.workspace_root = Path(workspace_root).resolve()
        self.trace_dir = trace_dir
        self.execution_drivers = execution_drivers or ExecutionDriversConfig.resolve()
        self.driver_registry = driver_registry
        self.model_provider = model_provider

    def _trace_file(self, run_id: str, name: str) -> Path | None:
        if self.trace_dir is None:
            return None
        return self.trace_dir / run_id / f"{name}.jsonl"

    def propose_spec(
        self,
        *,
        run_id: str,
        raw_goal: str,
        constraints: list[str] | None = None,
        enable_critique: bool = False,
        deliberate: bool = False,
        max_steps: int = 16,
        strict_canonical: bool = False,
        workspace_mode: str | None = None,
        task_type: str | None = None,
        base_ref: str | None = None,
        scope_paths: Sequence[str] | None = None,
        expected_revision_event_seq: int | None = None,
    ) -> GoalSpec:
        """Probe repo context, draft GoalSpec, and optionally run cold-start critique.

        ``strict_canonical`` opts into the 5-element + EARS contract: the draft is checked
        with the zero-token gate and repaired once when it fails without blocking
        ambiguities. The default stays ``False`` for full backward compatibility.
        ``workspace_mode``/``task_type``/``base_ref``/``scope_paths`` are explicit
        deterministic inputs: a ``greenfield`` run skips host inventory scanning and a
        ``brownfield`` run binds its scoped paths and git ref into the prompt.
        """
        pre_snap = self.store.get_run(run_id)
        pre_events = self.store.list_events(run_id)
        entry_restart_seq = (
            expected_revision_event_seq
            if expected_revision_event_seq is not None
            else latest_revision_event_seq(pre_events)
        )
        if (
            pre_snap["status"] in (RunStatus.PAUSED, RunStatus.CANCELLED)
            or latest_revision_event_seq(pre_events) > entry_restart_seq
        ):
            raise ConcurrencyConflictError(
                f"Run {run_id} was revised or interrupted before alignment"
            )
        self.store.set_run_status(
            run_id,
            RunStatus.ALIGNING,
            expected_revision=int(pre_snap["state_revision"]),
            actor="align",
            stage="align",
        )
        driver, driver_model = resolve_stage_driver(
            settings=self.execution_drivers,
            registry=self.driver_registry,
            provider=self.provider,
            store=self.store,
            run_id=run_id,
        )
        toolkit = WorkspaceToolkit(self.workspace_root, read_only=True)
        greenfield = (workspace_mode or "").strip().lower() == "greenfield"
        inventory = (
            "Observed workspace files: (skipped: greenfield target has no existing repository)"
            if greenfield
            else format_workspace_inventory(toolkit, scope_paths=scope_paths)
        )
        scope_block = _scope_directive(
            workspace_mode=workspace_mode,
            task_type=task_type,
            base_ref=base_ref,
            scope_paths=scope_paths,
        )
        schema_json = json.dumps(GoalSpec.model_json_schema(), ensure_ascii=False)
        strict_block = (
            "\nCanonical contract (required):\n"
            "- deliverable_kind: one of web_app/rest_api/cli/library/desktop/multi_surface\n"
            "- observable_surfaces: the externally visible surfaces that can be exercised\n"
            "- actors: every human/system actor that triggers behavior\n"
            "- test_seams: 1-2 highest-level public seams (HTTP routes, CLI commands, public\n"
            "  APIs) where behavior is verified end to end; never internal file paths or helpers\n"
            "- every requirement sets actor plus 1-2 concise ears_criteria with pattern="
            "ubiquitous|event_driven|state_driven|unwanted_behavior|optional_feature\n"
            "- omit acceptance_criteria when ears_criteria is set (auto-materialized) to keep\n"
            "  JSON compact; acceptance_criteria stay plain strings with measurable thresholds\n"
            "- never leak internal implementation (CREATE TABLE, ALTER TABLE, src/*.py paths)\n"
            if strict_canonical
            else ""
        )
        user_prompt = (
            f"Workspace root: {self.workspace_root}\n"
            f"{inventory}\n"
            f"{scope_block}"
            f"Raw user goal:\n{raw_goal}\n\n"
            f"Explicit constraints: {json.dumps(constraints or [], ensure_ascii=False)}\n"
            f"{strict_block}\n"
            f"Return GoalSpec JSON matching schema:\n{schema_json}"
        )

        gate_calls = {"count": 0}

        def validation_gate(candidate: GoalSpec) -> list[str]:
            # Blocking ambiguities are a human decision, not something the model repairs:
            # only the initial draft may skip the canonical repair pass. A repaired draft is
            # always re-validated so a repair that introduces a blocker is still surfaced.
            # The blocking-discipline contract (count + required default) is always checked.
            gate_calls["count"] += 1
            discipline = _blocking_discipline_violations(candidate)
            if gate_calls["count"] == 1 and candidate.unresolved_blockers():
                return discipline
            if not strict_canonical:
                return discipline
            return [*discipline, *validate_goal_spec(candidate)]

        exhausted_violations: list[str] = []

        def record_validation_failure(candidate: GoalSpec, violations: list[str]) -> GoalSpec:
            exhausted_violations.clear()
            exhausted_violations.extend(violations)
            return candidate

        draft = run_structured_turn(
            driver=driver,
            driver_model=driver_model,
            store=self.store,
            run_id=run_id,
            workspace_root=self.workspace_root,
            actor="align:proposer",
            system_prompt=_ALIGN_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model_cls=GoalSpec,
            trace_path=self._trace_file(run_id, "align-proposer"),
            max_steps=max_steps,
            max_validation_retries=1,
            validation_header="[GOALSPEC VALIDATION FAILED]",
            validation_instruction=(
                "Apply the canonical contract and return a corrected GoalSpec JSON object."
            ),
            validator=validation_gate,
            on_validation_exhausted=record_validation_failure,
        )

        spec = draft.model_copy(update={"status": SpecStatus.AWAITING_HUMAN})
        delib_summary: DeliberationSummary | None = None
        if enable_critique:
            mid = self.store.get_run(run_id)
            mid_events = self.store.list_events(run_id)
            if (
                mid["status"] in (RunStatus.PAUSED, RunStatus.CANCELLED)
                or latest_revision_event_seq(mid_events) > entry_restart_seq
            ):
                raise ConcurrencyConflictError(
                    f"Run {run_id} was revised or interrupted before critique"
                )
            raw_notes, delib_summary = self._collect_critique(
                run_id=run_id, spec=spec, aggregate=deliberate
            )
            if delib_summary is not None:
                spec = _fuse_deliberation_into_spec(spec, delib_summary)
            else:
                spec = spec.model_copy(
                    update={"minority_notes": [*spec.minority_notes, *raw_notes]}
                )
        latest = self.store.get_run(run_id)
        latest_events = self.store.list_events(run_id)
        if (
            latest["status"] in (RunStatus.PAUSED, RunStatus.CANCELLED)
            or latest_revision_event_seq(latest_events) > entry_restart_seq
        ):
            raise ConcurrencyConflictError(
                f"Run {run_id} was revised or interrupted during alignment"
            )
        save_events: list[tuple[str, str, dict[str, Any]]] = [
            (
                "align",
                "spec.aligned",
                {
                    "spec_id": spec.spec_id,
                    "version": spec.version,
                    "spec_hash": spec.content_hash,
                },
            )
        ]
        if delib_summary is not None:
            save_events.append(_round_completed_event(delib_summary))
        saved_rev = self.store.save_spec(
            run_id,
            spec,
            actor="align",
            expected_revision=int(latest["state_revision"]),
            extra_events=save_events,
        )
        if delib_summary is not None:
            self._write_deliberation_artifact(run_id=run_id, summary=delib_summary)
        if exhausted_violations:
            self.store.append_event(
                run_id=run_id,
                stage="align",
                event_type="spec.validation_failed",
                actor="align",
                payload={
                    "violations": list(exhausted_violations),
                    "spec_hash": spec.content_hash,
                },
                expected_state_revision=saved_rev,
            )
        self.store.set_run_status(
            run_id,
            RunStatus.AWAITING_HUMAN,
            expected_revision=saved_rev,
            actor="align",
            stage="align",
            detail={
                "spec_hash": spec.content_hash,
                "blockers": spec.unresolved_blockers(),
            },
        )
        return spec

    def critique_spec(self, *, run_id: str, aggregate: bool = False) -> GoalSpec:
        """Run the parallel cold-start critique and persist notes (plus optional summary)."""
        spec: GoalSpec | None = self.store.get_run(run_id)["spec"]
        if spec is None:
            raise ValueError(f"Run {run_id} has no GoalSpec to critique")
        raw_notes, summary = self._collect_critique(run_id=run_id, spec=spec, aggregate=aggregate)
        if summary is not None:
            updated = _fuse_deliberation_into_spec(spec, summary)
            self.store.save_spec(
                run_id, updated, actor="align", extra_events=[_round_completed_event(summary)]
            )
            self._write_deliberation_artifact(run_id=run_id, summary=summary)
            return updated
        updated = spec.model_copy(
            update={
                "minority_notes": [*spec.minority_notes, *raw_notes],
                "status": SpecStatus.AWAITING_HUMAN,
            }
        )
        self.store.save_spec(run_id, updated, actor="align")
        return updated

    def _run_parallel_critique(
        self,
        *,
        run_id: str,
        spec: GoalSpec,
        require_engineering_evidence: bool = False,
    ) -> list[tuple[CritiquePerspective, CritiqueOutput]]:
        """Run isolated cold-start read-only critique perspectives in parallel."""
        perspectives = (
            CritiquePerspective.PRODUCT,
            CritiquePerspective.ENGINEERING,
            CritiquePerspective.QA,
        )

        critique_schema = json.dumps(CritiqueOutput.model_json_schema(), ensure_ascii=False)
        workspace_has_files = (
            _workspace_has_inspectable_files(self.workspace_root)
            if require_engineering_evidence
            else False
        )

        def run_one(
            perspective: CritiquePerspective,
        ) -> tuple[CritiquePerspective, CritiqueOutput]:
            driver, driver_model = self._resolve_critique_driver(
                run_id=run_id, perspective=perspective
            )
            toolkit = WorkspaceToolkit(self.workspace_root, read_only=True)
            inventory = format_workspace_inventory(toolkit)
            sys_prompt = (
                f"{_CRITIQUE_SYSTEM_TEMPLATE.format(perspective=perspective.value)}\n"
                f"{_CRITIQUE_DIRECTIVES[perspective]}"
            )
            if require_engineering_evidence:
                sys_prompt = f"{sys_prompt}\n{_DELIBERATION_CRITIQUE_ADDENDA[perspective]}"
            user_prompt = (
                f"Workspace root: {self.workspace_root}\n"
                f"{inventory}\n"
                f"Draft GoalSpec:\n{spec.model_dump_json(indent=2)}\n\n"
                f"Critique ONLY from the {perspective.value} perspective. "
                f"Set perspective='{perspective.value}' on every note.\n"
                f"Return JSON matching schema:\n{critique_schema}"
            )
            validator = (
                (
                    lambda candidate: _validate_critique_output(
                        candidate,
                        perspective=perspective,
                        workspace_root=self.workspace_root,
                        workspace_has_files=workspace_has_files,
                    )
                )
                if require_engineering_evidence
                else None
            )

            def degrade_exhausted(
                candidate: CritiqueOutput, violations: list[str]
            ) -> CritiqueOutput:
                self.store.append_event(
                    run_id=run_id,
                    stage="align",
                    event_type="align.critique_validation_degraded",
                    actor=f"align:critic-{perspective.value}",
                    payload={
                        "perspective": perspective.value,
                        "violations": list(violations),
                    },
                )
                return _degrade_critique_output(
                    candidate,
                    perspective=perspective,
                    workspace_root=self.workspace_root,
                    workspace_has_files=workspace_has_files,
                )

            out = run_structured_turn(
                driver=driver,
                driver_model=driver_model,
                store=self.store,
                run_id=run_id,
                workspace_root=self.workspace_root,
                actor=f"align:critic-{perspective.value}",
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                model_cls=CritiqueOutput,
                trace_path=self._trace_file(run_id, f"align-critic-{perspective.value}"),
                max_steps=(
                    _DELIBERATION_CRITIQUE_MAX_STEPS if require_engineering_evidence else 10
                ),
                max_validation_retries=1 if require_engineering_evidence else 0,
                validation_header="[CRITIQUE EVIDENCE VALIDATION FAILED]",
                validation_instruction=(
                    "Fix invalid or missing workspace-relative 'path:line' evidence_refs "
                    "and stay within per-perspective item limits."
                ),
                validator=validator,
                on_validation_exhausted=(
                    degrade_exhausted if require_engineering_evidence else None
                ),
            )
            return perspective, out

        with ThreadPoolExecutor(max_workers=len(perspectives)) as pool:
            return list(pool.map(run_one, perspectives))

    def _resolve_critique_driver(
        self, *, run_id: str, perspective: CritiquePerspective
    ) -> tuple[AgentDriver, str | None]:
        base, p = self.execution_drivers, perspective.value
        chosen = next(
            (base.resolve_driver_for_role(r) for r in (
                f"critic:{p}", f"align_critic:{p}", p, "critic"
            ) if r in base.role_drivers),
            base.reviewer_driver if base.reviewer_driver != "auto" else base.stage_driver,
        )
        settings = base.model_copy(update={"stage_driver": chosen})
        spec = resolve_driver_spec(settings.stage_driver, provider=self.provider)
        factories = default_driver_factories(
            store=self.store, run_id=run_id, provider=self.provider,
            execution_drivers=settings, model_provider=self.model_provider,
        )
        return (self.driver_registry or DriverRegistry()).with_factories(factories).resolve(spec)

    def _collect_critique(
        self, *, run_id: str, spec: GoalSpec, aggregate: bool
    ) -> tuple[list[CritiqueNote], DeliberationSummary | None]:
        if aggregate:
            self.store.append_event(
                run_id=run_id,
                stage="align",
                event_type="deliberation.round_started",
                actor="align",
                payload={"stage": "align_deliberation", "round_index": 0, "trigger": "initial"},
            )
        outputs = self._run_parallel_critique(
            run_id=run_id,
            spec=spec,
            require_engineering_evidence=aggregate,
        )
        raw_notes = [note for _, out in outputs for note in out.notes]
        if not aggregate:
            return raw_notes, None
        merged_notes, suppressed_notes = _tier_critique_notes(raw_notes)
        raw_choices: list[DeliberationChoice] = []
        used_choice_ids: set[str] = set()
        for _, out in outputs:
            for choice in out.choices:
                cid = choice.choice_id
                if cid in used_choice_ids:
                    suffix = 2
                    while f"{cid}-{suffix}" in used_choice_ids:
                        suffix += 1
                    choice = choice.model_copy(update={"choice_id": f"{cid}-{suffix}"})
                used_choice_ids.add(choice.choice_id)
                raw_choices.append(choice)
        choices, dup_choices = _merge_deliberation_items(
            raw_choices,
            "options",
            lambda left, right: (norm_alnum(left.question) or left.choice_id)
            == (norm_alnum(right.question) or right.choice_id),
        )
        conflicts, dup_conflicts = _merge_deliberation_items(
            [conflict for _, out in outputs for conflict in out.code_conflicts],
            "evidence_refs",
            _same_conflict,
        )
        return raw_notes, DeliberationSummary(
            stage="align_deliberation",
            choices=choices,
            code_conflicts=conflicts,
            blocking_notes=[
                note for note in merged_notes if note.severity == CritiqueSeverity.BLOCKING
            ],
            merged_notes=merged_notes,
            suppressed_duplicates=suppressed_notes + dup_choices + dup_conflicts,
        )

    def _write_deliberation_artifact(self, *, run_id: str, summary: DeliberationSummary) -> None:
        target = self.deliberation_artifact_path(run_id)
        if target is None:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(summary.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def deliberation_artifact_path(self, run_id: str) -> Path | None:
        base = (
            self.trace_dir
            if self.trace_dir is not None
            else default_artifacts_root(self.store, self.workspace_root)
        )
        return base / run_id / "deliberation-align.json"

    def load_deliberation_summary(self, run_id: str) -> DeliberationSummary | None:
        path = self.deliberation_artifact_path(run_id)
        if path is None or not path.is_file():
            return None
        return DeliberationSummary.model_validate_json(path.read_text(encoding="utf-8"))

    def _build_requirement_brief(
        self,
        *,
        raw_goal: str,
        spec: GoalSpec | None,
        constraints: Sequence[str],
        workspace_mode: str | None = None,
    ) -> str:
        toolkit = WorkspaceToolkit(self.workspace_root, read_only=True)
        inventory = format_workspace_inventory(toolkit)
        is_empty = "(empty workspace)" in inventory.lower() or workspace_mode == "greenfield"
        lines: list[str] = [
            f"原始目标：{raw_goal.strip() or (spec.goal if spec else '')}",
            (
                "项目背景：绿地空目录，从零定义需求范围与验收边界，不依赖既有代码框架。"
                if is_empty
                else (
                    f"项目背景：存量代码工作区（{self.workspace_root.name}），"
                    "需兼顾既有接口与行为约束。"
                )
            ),
        ]
        if constraints:
            lines.append("显式约束：" + "；".join(c.strip() for c in constraints if c.strip()))
        if spec is not None and spec.requirements:
            lines.append(
                "初稿核心能力参考："
                + "；".join(r.description.strip() for r in spec.requirements[:5] if r.description)
            )
        goal_text = raw_goal.strip() or (spec.goal if spec else "")
        if _SOLUTION_FIRST_RE.search(goal_text):
            lines.append(
                "问题空间锚定提示：原始目标偏方案导向，请先反推其背后的核心用户问题、"
                "不做该变更的基线代价，以及 2-3 个主要风险/范围膨胀点后再给出方案切法。"
            )
        return "\n".join(lines)

    def _propose_single_requirement_option(
        self,
        *,
        run_id: str,
        raw_goal: str,
        requirement_brief: str,
        draft_spec: GoalSpec | None,
        axis: RequirementOptionAxis,
        slot_index: int,
        option_id: str | None = None,
        custom_constraint: str | None = None,
        max_steps: int = 8,
    ) -> RequirementOption:
        assigned_id = option_id or f"req-{slot_index}"
        driver, driver_model = self._resolve_critique_driver(
            run_id=run_id,
            perspective=(
                CritiquePerspective.PRODUCT
                if axis in ("mvp_lean", "experience_complete")
                else CritiquePerspective.QA
            ),
        )
        schema_json = json.dumps(RequirementOption.model_json_schema(), ensure_ascii=False)
        custom_line = (
            f"Human custom requirement constraint: {custom_constraint}\n"
            if custom_constraint
            else ""
        )
        draft_block = (
            f"Initial draft GoalSpec (reference only; propose your own scope cut):\n"
            f"{draft_spec.model_dump_json(indent=2)}\n\n"
            if draft_spec is not None
            else ""
        )
        user_prompt = (
            f"Assigned option_id={assigned_id!r}, axis={axis!r}\n"
            f"Axis directive: {_REQ_AXIS_DIRECTIVES.get(axis, _REQ_AXIS_DIRECTIVES['custom'])}\n"
            f"{custom_line}"
            f"Raw user goal:\n{raw_goal}\n\n"
            f"Requirement Brief (R0):\n{requirement_brief}\n\n"
            f"{draft_block}"
            f"Return RequirementOption JSON matching schema:\n{schema_json}"
        )
        tier_map: dict[str, str] = {
            "mvp_lean": "minimal",
            "experience_complete": "standard",
            "risk_nfr_first": "comprehensive",
        }

        def normalize(opt: RequirementOption) -> RequirementOption:
            norm_highlights: list[RequirementHighlight] = []
            for idx, hl in enumerate(opt.highlights, start=1):
                norm_highlights.append(
                    hl.model_copy(
                        update={
                            "highlight_id": hl.highlight_id or f"hl-{assigned_id}-{idx:02d}",
                            "option_id": assigned_id,
                        }
                    )
                )
            if not norm_highlights:
                fallback_src = opt.key_boundaries[:2] or opt.in_scope_journeys[:2]
                for idx, item in enumerate(fallback_src, 1):
                    norm_highlights.append(
                        RequirementHighlight(
                            highlight_id=f"hl-{assigned_id}-{idx:02d}",
                            option_id=assigned_id,
                            category="boundary" if opt.key_boundaries else "journey",
                            title=item[:18].strip(),
                            detail=item,
                        )
                    )
            return opt.model_copy(
                update={
                    "option_id": assigned_id,
                    "axis": axis,
                    "custom_constraint": (
                        custom_constraint if axis == "custom" else opt.custom_constraint
                    ),
                    "scope_tier": opt.scope_tier or tier_map.get(axis, "standard"),
                    "highlights": norm_highlights,
                    "model": driver_model or str(getattr(self.provider, "model", "") or ""),
                }
            )

        def record_leak_exhausted(
            candidate: RequirementOption, violations: list[str]
        ) -> RequirementOption:
            self.store.append_event(
                run_id=run_id,
                stage="align_deliberation",
                event_type="deliberation.validation_warning",
                actor=f"align:req-proposer:{axis}",
                payload={
                    "stage": "align_deliberation",
                    "option_id": assigned_id,
                    "axis": axis,
                    "violations": list(violations),
                },
            )
            return candidate

        return run_structured_turn(
            driver=driver,
            driver_model=driver_model,
            store=self.store,
            run_id=run_id,
            workspace_root=self.workspace_root,
            actor=f"align:req-proposer:{axis}",
            system_prompt=_REQ_PROPOSER_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model_cls=RequirementOption,
            trace_path=self._trace_file(run_id, f"align-req-proposer-{assigned_id}"),
            max_steps=max_steps,
            max_validation_retries=1,
            validation_header="[REQUIREMENT PROPOSAL VALIDATION FAILED]",
            validation_instruction=(
                "Remove all internal file paths, framework names, or SQL DDL and keep the "
                "proposal strictly at the requirements, user journey, and acceptance level."
            ),
            transform=normalize,
            validator=detect_requirement_implementation_leaks,
            on_validation_exhausted=record_leak_exhausted,
            disable_tools=True,
        )

    def _extract_requirement_divergences(
        self,
        *,
        run_id: str,
        raw_goal: str,
        options: Sequence[RequirementOption],
        max_steps: int = 6,
    ) -> list[RequirementDivergence]:
        if len(options) < 2:
            return []
        driver, driver_model = self._resolve_critique_driver(
            run_id=run_id, perspective=CritiquePerspective.PRODUCT
        )
        schema_json = json.dumps(
            RequirementDivergenceOutput.model_json_schema(), ensure_ascii=False
        )
        opts_json = json.dumps(
            [opt.model_dump(mode="json") for opt in options], ensure_ascii=False, indent=2
        )
        user_prompt = (
            f"Raw user goal:\n{raw_goal}\n\n"
            f"Candidate RequirementOptions:\n{opts_json}\n\n"
            f"Return RequirementDivergenceOutput JSON matching schema:\n{schema_json}"
        )
        out = run_structured_turn(
            driver=driver,
            driver_model=driver_model,
            store=self.store,
            run_id=run_id,
            workspace_root=self.workspace_root,
            actor="align:req-comparator",
            system_prompt=_REQ_DIVERGENCE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model_cls=RequirementDivergenceOutput,
            trace_path=self._trace_file(run_id, "align-req-divergences"),
            max_steps=max_steps,
            disable_tools=True,
        )
        return list(out.divergences)

    def _run_bounded_rebuttal_and_converge(
        self,
        *,
        run_id: str,
        raw_goal: str,
        options: Sequence[RequirementOption],
        max_steps: int = 6,
    ) -> tuple[list[RebuttalExchange], list[ConsensusPoint], list[RequirementDivergence]]:
        """1-round bounded rebuttal: converge baseline consensus, keep 2-4 true tradeoffs."""
        if len(options) < 2:
            return [], [], []
        driver, driver_model = self._resolve_critique_driver(
            run_id=run_id, perspective=CritiquePerspective.PRODUCT
        )
        schema_json = json.dumps(
            RequirementRebuttalOutput.model_json_schema(), ensure_ascii=False
        )
        opts_json = json.dumps(
            [opt.model_dump(mode="json") for opt in options], ensure_ascii=False, indent=2
        )
        user_prompt = (
            f"Raw user goal:\n{raw_goal}\n\n"
            f"Candidate RequirementOptions:\n{opts_json}\n\n"
            f"Return RequirementRebuttalOutput JSON matching schema:\n{schema_json}"
        )
        try:
            out = run_structured_turn(
                driver=driver,
                driver_model=driver_model,
                store=self.store,
                run_id=run_id,
                workspace_root=self.workspace_root,
                actor="align:req-rebuttal",
                system_prompt=_REQ_REBUTTAL_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                model_cls=RequirementRebuttalOutput,
                trace_path=self._trace_file(run_id, "align-req-rebuttal"),
                max_steps=max_steps,
                disable_tools=True,
            )
            return list(out.rebuttal_exchanges), list(out.consensus_points), list(out.divergences)
        except Exception:  # noqa: BLE001 - graceful fallback for legacy comparator responders
            divs = self._extract_requirement_divergences(
                run_id=run_id, raw_goal=raw_goal, options=options, max_steps=max_steps
            )
            return [], [], divs

    def deliberate_requirement_options(
        self,
        *,
        run_id: str,
        raw_goal: str = "",
        constraints: Sequence[str] | None = None,
        axes: Sequence[RequirementOptionAxis] = DEFAULT_REQ_AXES,
        workspace_mode: str | None = None,
        max_steps: int = 8,
        force_full: bool = False,
    ) -> DeliberationSummary:
        """Stage 1 R0-R1.5: adaptive fast-track OR 3-way blind proposals + 1-round rebuttal."""
        if not axes:
            raise ValueError("axes must not be empty.")
        snap = self.store.get_run(run_id)
        spec: GoalSpec | None = snap["spec"]
        effective_goal = (
            raw_goal.strip()
            or (spec.goal if spec else "")
            or str(snap.get("title") or "")
        )
        effective_constraints = list(constraints or [])
        brief = self._build_requirement_brief(
            raw_goal=effective_goal,
            spec=spec,
            constraints=effective_constraints,
            workspace_mode=workspace_mode,
        )
        adaptive_mode, adaptive_reason = (
            ("full_deliberation", "已显式启用完整三路需求盲写与交锋流程。")
            if force_full
            else classify_requirement_complexity(effective_goal, spec)
        )
        if adaptive_mode == "fast_track" and spec is not None:
            self.store.append_event(
                run_id=run_id,
                stage="align_deliberation",
                event_type="deliberation.round_started",
                actor="align",
                payload={
                    "stage": "align_deliberation",
                    "round_index": 0,
                    "trigger": "adaptive_fast_track",
                    "adaptive_mode": "fast_track",
                    "adaptive_reason": adaptive_reason,
                },
            )
            _raw_notes, critique_summary = self._collect_critique(
                run_id=run_id, spec=spec, aggregate=True
            )
            assert critique_summary is not None
            fused_spec = _fuse_deliberation_into_spec(spec, critique_summary)
            fast_summary = critique_summary.model_copy(
                update={
                    "phase": "selected_critique",
                    "adaptive_mode": "fast_track",
                    "adaptive_reason": adaptive_reason,
                    "requirement_brief": brief,
                }
            )
            self.store.save_spec(
                run_id,
                fused_spec,
                actor="align",
                extra_events=[_round_completed_event(fast_summary)],
            )
            self._write_deliberation_artifact(run_id=run_id, summary=fast_summary)
            return fast_summary

        self.store.append_event(
            run_id=run_id,
            stage="align_deliberation",
            event_type="deliberation.round_started",
            actor="align",
            payload={
                "stage": "align_deliberation",
                "round_index": 0,
                "trigger": "requirement_proposals",
                "adaptive_mode": "full_deliberation",
                "adaptive_reason": adaptive_reason,
            },
        )

        def run_one(item: tuple[int, RequirementOptionAxis]) -> RequirementOption:
            idx, axis = item
            return self._propose_single_requirement_option(
                run_id=run_id,
                raw_goal=effective_goal,
                requirement_brief=brief,
                draft_spec=spec,
                axis=axis,
                slot_index=idx,
                option_id=f"req-{idx}",
                max_steps=max_steps,
            )

        with ThreadPoolExecutor(max_workers=len(axes)) as pool:
            options = list(pool.map(run_one, enumerate(axes, start=1)))

        for opt in options:
            self.store.append_event(
                run_id=run_id,
                stage="align_deliberation",
                event_type="deliberation.option_submitted",
                actor=f"align:req-proposer:{opt.axis}",
                payload={
                    "stage": "align_deliberation",
                    "option_id": opt.option_id,
                    "axis": opt.axis,
                    "title": opt.title,
                    "option": opt.model_dump(mode="json"),
                },
            )

        exchanges, consensus_points, divergences = self._run_bounded_rebuttal_and_converge(
            run_id=run_id,
            raw_goal=effective_goal,
            options=options,
            max_steps=max_steps,
        )
        if exchanges or consensus_points:
            self.store.append_event(
                run_id=run_id,
                stage="align_deliberation",
                event_type="deliberation.rebuttal_completed",
                actor="align:req-rebuttal",
                payload={
                    "stage": "align_deliberation",
                    "exchange_count": len(exchanges),
                    "consensus_count": len(consensus_points),
                    "divergence_count": len(divergences),
                },
            )
        summary = DeliberationSummary(
            stage="align_deliberation",
            phase="proposal_selection",
            adaptive_mode="full_deliberation",
            adaptive_reason=adaptive_reason,
            requirement_brief=brief,
            requirement_options=options,
            requirement_divergences=divergences,
            consensus_points=consensus_points,
            rebuttal_exchanges=exchanges,
            requirement_selection=None,
        )
        self._write_deliberation_artifact(run_id=run_id, summary=summary)
        self.store.append_event(
            run_id=run_id,
            stage="align_deliberation",
            event_type="deliberation.round_completed",
            actor="align",
            payload={
                "stage": "align_deliberation",
                "round_index": 0,
                "trigger": "requirement_proposals",
                "phase": summary.phase,
                "option_count": len(options),
                "consensus_count": len(consensus_points),
                "divergence_count": len(divergences),
            },
        )
        return summary

    def add_requirement_option(
        self,
        *,
        run_id: str,
        constraint_description: str,
        actor: str = "human",
        max_steps: int = 8,
    ) -> DeliberationSummary:
        """Append one human-constrained Stage 1 RequirementOption and refresh divergences."""
        cleaned = constraint_description.strip()
        if not cleaned:
            raise ValueError("constraint_description must not be empty.")
        summary = self.load_deliberation_summary(run_id)
        if summary is None:
            raise ValueError(f"Run {run_id} has no Stage 1 requirement deliberation state.")
        if summary.phase != "proposal_selection" or summary.requirement_selection is not None:
            raise ValueError(
                f"Run {run_id} is no longer in Stage 1 proposal_selection phase "
                f"(current phase={summary.phase!r})."
            )
        snap = self.store.get_run(run_id)
        spec: GoalSpec | None = snap["spec"]
        raw_goal = (spec.goal if spec else "") or str(snap.get("title") or "")
        existing_ids = {opt.option_id for opt in summary.requirement_options}
        next_idx = len(summary.requirement_options) + 1
        while f"req-{next_idx}" in existing_ids:
            next_idx += 1
        new_opt = self._propose_single_requirement_option(
            run_id=run_id,
            raw_goal=raw_goal,
            requirement_brief=summary.requirement_brief,
            draft_spec=spec,
            axis="custom",
            slot_index=next_idx,
            option_id=f"req-{next_idx}",
            custom_constraint=cleaned,
            max_steps=max_steps,
        )
        all_options = [*summary.requirement_options, new_opt]
        exchanges, consensus_points, divergences = self._run_bounded_rebuttal_and_converge(
            run_id=run_id, raw_goal=raw_goal, options=all_options, max_steps=max_steps
        )
        updated = summary.model_copy(
            update={
                "requirement_options": all_options,
                "requirement_divergences": divergences,
                "consensus_points": consensus_points,
                "rebuttal_exchanges": exchanges,
            }
        )
        self._write_deliberation_artifact(run_id=run_id, summary=updated)
        self.store.append_event(
            run_id=run_id,
            stage="align_deliberation",
            event_type="deliberation.option_submitted",
            actor=actor,
            payload={
                "stage": "align_deliberation",
                "option_id": new_opt.option_id,
                "axis": "custom",
                "custom_constraint": cleaned,
                "option": new_opt.model_dump(mode="json"),
            },
        )
        return updated

    def select_and_synthesize_requirements(
        self,
        *,
        run_id: str,
        selected_option_id: str,
        absorbed_highlight_ids: Sequence[str] = (),
        absorbed_points: Sequence[str] = (),
        instructions: str = "",
        actor: str = "human",
        run_critique: bool = True,
        max_steps: int = 8,
    ) -> tuple[GoalSpec, DeliberationSummary]:
        """Headless Stage 1 fusion: merge chosen proposal + highlights into GoalSpec, then audit."""
        summary = self.load_deliberation_summary(run_id)
        if summary is None or not summary.requirement_options:
            raise ValueError(f"Run {run_id} has no Stage 1 requirement options to select from.")
        primary = next(
            (opt for opt in summary.requirement_options if opt.option_id == selected_option_id),
            None,
        )
        if primary is None:
            raise ValueError(f"Unknown Stage 1 requirement option_id: {selected_option_id!r}")
        hl_index: dict[str, tuple[RequirementHighlight, RequirementOptionAxis]] = {
            hl.highlight_id: (hl, opt.axis)
            for opt in summary.requirement_options
            for hl in opt.highlights
        }
        unknown_hl = [hid for hid in absorbed_highlight_ids if hid not in hl_index]
        if unknown_hl:
            raise ValueError(f"Unknown requirement highlight_id(s): {', '.join(unknown_hl)}")
        chosen_pairs = [hl_index[hid] for hid in dict.fromkeys(absorbed_highlight_ids)]
        chosen_highlights = [pair[0] for pair in chosen_pairs]
        requires_risk_constraints = primary.axis == "risk_nfr_first" or any(
            axis == "risk_nfr_first" for _, axis in chosen_pairs
        )
        extra_points = [pt.strip() for pt in absorbed_points if pt.strip()]

        snap = self.store.get_run(run_id)
        current: GoalSpec | None = snap["spec"]
        raw_goal = (current.goal if current else "") or str(snap.get("title") or "")
        driver, driver_model = resolve_stage_driver(
            settings=self.execution_drivers,
            registry=self.driver_registry,
            provider=self.provider,
            store=self.store,
            run_id=run_id,
        )
        schema_json = json.dumps(GoalSpec.model_json_schema(), ensure_ascii=False)
        absorbed_payload = [
            {
                "from_option": hl.option_id,
                "from_axis": axis,
                "category": hl.category,
                "title": hl.title,
                "detail": hl.detail,
            }
            for hl, axis in chosen_pairs
        ]
        risk_directive = (
            "MANDATORY: risk_nfr_first invariants are active — you MUST populate non-empty "
            "`constraints` and measurable `ears_criteria` encoding every reliability, concurrency, "
            "idempotency, consistency, or failure-mode rule.\n\n"
            if requires_risk_constraints
            else ""
        )
        consensus_json = json.dumps(
            [{"topic": cp.topic, "agreed_rule": cp.agreed_rule} for cp in summary.consensus_points],
            ensure_ascii=False,
            indent=2,
        )
        absorbed_json = json.dumps(absorbed_payload, ensure_ascii=False, indent=2)
        user_prompt = (
            f"Raw user goal:\n{raw_goal}\n\n"
            f"Requirement Brief (R0):\n{summary.requirement_brief}\n\n"
            f"Selected Primary RequirementOption:\n{primary.model_dump_json(indent=2)}\n\n"
            f"Auto-converged baseline consensus rules (preserve unless overridden):\n"
            f"{consensus_json}\n\n"
            f"Absorbed peer highlights:\n{absorbed_json}\n\n"
            f"Additional absorbed points:\n{json.dumps(extra_points, ensure_ascii=False)}\n\n"
            f"Additional human instructions:\n{instructions.strip() or '(none)'}\n\n"
            f"{risk_directive}"
            f"Return unified canonical GoalSpec JSON matching schema:\n{schema_json}"
        )
        next_version = (current.version + 1) if current is not None else 1
        preserved_spec_id = current.spec_id if current is not None else None

        def lock_fields(candidate: GoalSpec) -> GoalSpec:
            updates: dict[str, Any] = {
                "version": next_version,
                "status": SpecStatus.AWAITING_HUMAN,
            }
            if preserved_spec_id:
                updates["spec_id"] = preserved_spec_id
            return candidate.model_copy(update=updates)

        def validate_fused(candidate: GoalSpec) -> list[str]:
            violations = list(validate_goal_spec(candidate))
            if requires_risk_constraints and not [
                c.strip() for c in candidate.constraints if c.strip()
            ]:
                violations.append(
                    "risk_nfr_first invariants must be encoded in non-empty `constraints`."
                )
            return violations

        synthesized = run_structured_turn(
            driver=driver,
            driver_model=driver_model,
            store=self.store,
            run_id=run_id,
            workspace_root=self.workspace_root,
            actor="align:req-synthesizer",
            system_prompt=_REQ_SYNTHESIZE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model_cls=GoalSpec,
            trace_path=self._trace_file(run_id, "align-req-synthesizer"),
            max_steps=max_steps,
            max_validation_retries=1,
            validation_header="[REQUIREMENT SYNTHESIS VALIDATION FAILED]",
            validation_instruction=(
                "Fix the validation issues while preserving the primary option, absorbed "
                "highlights, and hard risk_nfr_first constraints."
            ),
            transform=lock_fields,
            validator=validate_fused,
            on_validation_exhausted=lambda candidate, _v: candidate,
            disable_tools=True,
        )
        selection = RequirementSelection(
            selected_option_id=primary.option_id,
            absorbed_highlight_ids=[hl.highlight_id for hl in chosen_highlights],
            absorbed_points=[
                *(f"[{hl.option_id}] {hl.title}: {hl.detail}" for hl in chosen_highlights),
                *extra_points,
            ],
            instructions=instructions.strip(),
        )
        self.store.save_spec(
            run_id,
            synthesized,
            actor=actor,
            extra_events=[
                (
                    "align_deliberation",
                    "deliberation.requirement_selected",
                    {
                        "stage": "align_deliberation",
                        "selection": selection.model_dump(mode="json"),
                        "spec_id": synthesized.spec_id,
                        "spec_hash": synthesized.content_hash,
                    },
                )
            ],
        )
        if run_critique:
            _raw_notes, critique_summary = self._collect_critique(
                run_id=run_id, spec=synthesized, aggregate=True
            )
            assert critique_summary is not None
            fused_spec = _fuse_deliberation_into_spec(synthesized, critique_summary)
            final_summary = critique_summary.model_copy(
                update={
                    "phase": "selected_critique",
                    "adaptive_mode": summary.adaptive_mode,
                    "adaptive_reason": summary.adaptive_reason,
                    "requirement_brief": summary.requirement_brief,
                    "requirement_options": list(summary.requirement_options),
                    "requirement_divergences": list(summary.requirement_divergences),
                    "consensus_points": list(summary.consensus_points),
                    "rebuttal_exchanges": list(summary.rebuttal_exchanges),
                    "requirement_selection": selection,
                }
            )
            self.store.save_spec(
                run_id,
                fused_spec,
                actor="align",
                extra_events=[_round_completed_event(final_summary)],
            )
            self._write_deliberation_artifact(run_id=run_id, summary=final_summary)
            return fused_spec, final_summary

        final_summary = summary.model_copy(
            update={"phase": "selected_critique", "requirement_selection": selection}
        )
        self._write_deliberation_artifact(run_id=run_id, summary=final_summary)
        return synthesized, final_summary

    def _reverify_adopted_notes(
        self,
        *,
        run_id: str,
        updated_spec: GoalSpec,
        adopted_notes: Sequence[CritiqueNote],
        max_steps: int = 4,
    ) -> list[ReverifyItem]:
        """Closed-loop targeted re-check: verify each adopted blocking note is resolved."""
        if not adopted_notes:
            return []
        driver, driver_model = self._resolve_critique_driver(
            run_id=run_id, perspective=CritiquePerspective.QA
        )
        schema_json = json.dumps(ReverifyOutput.model_json_schema(), ensure_ascii=False)
        notes_payload = [
            {
                "note_id": n.id,
                "perspective": n.perspective.value,
                "summary": n.summary,
                "resolution_note": n.resolution_note,
                "evidence_refs": n.evidence_refs,
            }
            for n in adopted_notes
        ]
        user_prompt = (
            f"Updated GoalSpec (v{updated_spec.version}):\n"
            f"{updated_spec.model_dump_json(indent=2)}\n\n"
            f"Adopted blocking critique notes to verify:\n"
            f"{json.dumps(notes_payload, ensure_ascii=False, indent=2)}\n\n"
            f"Return ReverifyOutput JSON matching schema:\n{schema_json}"
        )
        try:
            out = run_structured_turn(
                driver=driver,
                driver_model=driver_model,
                store=self.store,
                run_id=run_id,
                workspace_root=self.workspace_root,
                actor="align:reverify",
                system_prompt=_REVERIFY_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                model_cls=ReverifyOutput,
                trace_path=self._trace_file(run_id, "align-reverify"),
                max_steps=max_steps,
                disable_tools=True,
            )
            return list(out.results)
        except Exception:  # noqa: BLE001 - non-fatal fallback if provider cannot reverify
            return []

    def resynthesize_after_clarification(
        self,
        *,
        run_id: str,
        raw_goal: str = "",
        constraints: list[str] | None = None,
        extra_feedback: str = "",
        consumed_note_ids: Sequence[str] | None = None,
        strict_canonical: bool | None = None,
        max_steps: int = 8,
    ) -> GoalSpec:
        """Fuse resolved human answers and supplementary clarification lines into GoalSpec body."""
        snap = self.store.get_run(run_id)
        current: GoalSpec | None = snap["spec"]
        if current is None:
            raise ValueError(f"Run {run_id} has no GoalSpec to resynthesize")
        if current.unresolved_blockers():
            raise ValueError(
                f"Cannot resynthesize GoalSpec {current.spec_id} with unresolved blockers: "
                f"{current.unresolved_blockers()}"
            )
        initial_events = self.store.list_events(run_id)
        if snap["status"] in (RunStatus.PAUSED, RunStatus.CANCELLED) or has_unfulfilled_revision(
            initial_events
        ):
            raise ConcurrencyConflictError(
                f"Run {run_id} was revised or interrupted before resynthesis"
            )
        initial_note_ids = [
            ev.event_id
            for ev in initial_events
            if ev.event_type == "spec.clarification_note"
            and ev.payload.get("spec_id") in (None, "", current.spec_id)
        ]
        recorded_consumed_ids = (
            list(consumed_note_ids) if consumed_note_ids is not None else list(initial_note_ids)
        )
        driver, driver_model = resolve_stage_driver(
            settings=self.execution_drivers,
            registry=self.driver_registry,
            provider=self.provider,
            store=self.store,
            run_id=run_id,
        )
        resolved_ambiguities = [
            {
                "id": amb.id,
                "question": amb.question,
                "default_assumption": amb.default_assumption,
                "answer": amb.answer,
            }
            for amb in current.open_ambiguities
            if (amb.answer or "").strip()
        ]
        resolved_notes = [
            {
                "id": note.id,
                "summary": note.summary,
                "resolution_note": note.resolution_note,
            }
            for note in current.minority_notes
            if note.resolved
        ]
        effective_strict = (
            bool(strict_canonical)
            if strict_canonical is not None
            else (current.deliverable_kind is not None or bool(current.observable_surfaces))
        )
        strict_block = (
            "\nCanonical contract (required):\n"
            "- Set deliverable_kind, observable_surfaces, actors, and 1-2 public test_seams\n"
            "- Every requirement sets actor plus 1-2 concise ears_criteria\n"
            "- Never leak internal implementation paths or SQL DDL\n"
            if effective_strict
            else ""
        )
        schema_json = json.dumps(GoalSpec.model_json_schema(), ensure_ascii=False)
        user_prompt = (
            f"Raw user goal:\n{raw_goal or current.goal}\n\n"
            f"Explicit constraints: {json.dumps(constraints or [], ensure_ascii=False)}\n\n"
            f"Current GoalSpec JSON:\n{current.model_dump_json(indent=2)}\n\n"
            f"Resolved human clarifications:\n"
            f"{json.dumps(resolved_ambiguities, ensure_ascii=False, indent=2)}\n\n"
            f"Resolved critique notes:\n"
            f"{json.dumps(resolved_notes, ensure_ascii=False, indent=2)}\n\n"
            f"Additional human instructions / boundaries:\n"
            f"{extra_feedback.strip() or '(none)'}\n"
            f"{strict_block}\n"
            f"Return updated GoalSpec JSON matching schema:\n{schema_json}"
        )

        def lock_deterministic_fields(candidate: GoalSpec) -> GoalSpec:
            return candidate.model_copy(
                update={
                    "spec_id": current.spec_id,
                    "version": current.version + 1,
                    "status": SpecStatus.AWAITING_HUMAN,
                    "open_ambiguities": list(current.open_ambiguities),
                    "minority_notes": list(current.minority_notes),
                }
            )

        def validation_gate(candidate: GoalSpec) -> list[str]:
            locked = lock_deterministic_fields(candidate)
            violations = _resynthesis_fidelity_violations(
                current, locked, extra_feedback=extra_feedback
            )
            if effective_strict:
                violations.extend(validate_goal_spec(locked))
            return violations

        exhausted_violations: list[str] = []

        def record_validation_failure(candidate: GoalSpec, violations: list[str]) -> GoalSpec:
            exhausted_violations.clear()
            exhausted_violations.extend(violations)
            return candidate

        draft = run_structured_turn(
            driver=driver,
            driver_model=driver_model,
            store=self.store,
            run_id=run_id,
            workspace_root=self.workspace_root,
            actor="align:resynthesizer",
            system_prompt=_ALIGN_RESYNTHESIZE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model_cls=GoalSpec,
            trace_path=self._trace_file(run_id, "align-resynthesizer"),
            max_steps=max_steps,
            max_validation_retries=1,
            validation_header="[GOALSPEC RESYNTHESIS VALIDATION FAILED]",
            validation_instruction=(
                "Fix the validation issues while preserving all human clarifications and return "
                "a valid GoalSpec JSON object."
            ),
            validator=validation_gate,
            on_validation_exhausted=record_validation_failure,
        )
        latest = self.store.get_run(run_id)
        latest_events = self.store.list_events(run_id)
        if latest["status"] in (
            RunStatus.PAUSED,
            RunStatus.CANCELLED,
        ) or has_unfulfilled_revision(latest_events):
            raise ConcurrencyConflictError(
                f"Run {run_id} was revised or interrupted during resynthesis"
            )
        latest_spec: GoalSpec | None = latest["spec"]
        latest_note_ids = [
            ev.event_id
            for ev in latest_events
            if ev.event_type == "spec.clarification_note"
            and ev.payload.get("spec_id") in (None, "", current.spec_id)
        ]
        if (
            latest_spec is None
            or latest_spec.spec_id != current.spec_id
            or latest_spec.version != current.version
            or latest_spec.content_hash != current.content_hash
            or latest_note_ids != initial_note_ids
        ):
            raise ConcurrencyConflictError(
                f"GoalSpec or clarification notes changed concurrently during resynthesis "
                f"for run {run_id}"
            )
        if exhausted_violations:
            self.store.append_event(
                run_id=run_id,
                stage="align",
                event_type="spec.validation_failed",
                actor="align",
                payload={
                    "violations": list(exhausted_violations),
                    "spec_hash": current.content_hash,
                },
                expected_state_revision=int(latest["state_revision"]),
            )
            raise ValueError(
                "GoalSpec resynthesis failed validation: " + "; ".join(exhausted_violations)
            )
        updated = lock_deterministic_fields(draft)
        adopted_blocking = [
            n
            for n in current.minority_notes
            if n.resolved
            and n.severity == CritiqueSeverity.BLOCKING
            and (n.resolution_note or "").strip().lower().startswith("[adopt]")
        ]
        existing_summary = self.load_deliberation_summary(run_id)
        reverify_results: list[ReverifyItem] = []
        if existing_summary is not None and adopted_blocking:
            reverify_results = self._reverify_adopted_notes(
                run_id=run_id, updated_spec=updated, adopted_notes=adopted_blocking
            )
            still_open = [item for item in reverify_results if item.verdict == "still_open"]
            if still_open:
                fix_hints = "\n".join(
                    f"- [{item.note_id}] {item.explanation}" for item in still_open
                )
                repair_prompt = (
                    f"{user_prompt}\n\n"
                    f"Targeted re-verification found remaining gaps in the draft above:\n"
                    f"{fix_hints}\n"
                    f"Fix ONLY these remaining gaps cleanly in GoalSpec JSON."
                )
                try:
                    repaired = run_structured_turn(
                        driver=driver,
                        driver_model=driver_model,
                        store=self.store,
                        run_id=run_id,
                        workspace_root=self.workspace_root,
                        actor="align:resynthesizer-repair",
                        system_prompt=_ALIGN_RESYNTHESIZE_SYSTEM_PROMPT,
                        user_prompt=repair_prompt,
                        model_cls=GoalSpec,
                        trace_path=self._trace_file(run_id, "align-resynthesizer-repair"),
                        max_steps=max_steps,
                        max_validation_retries=1,
                        validator=validation_gate,
                        on_validation_exhausted=lambda cand, _v: cand,
                        disable_tools=True,
                    )
                    updated = lock_deterministic_fields(repaired)
                    reverify_results = self._reverify_adopted_notes(
                        run_id=run_id, updated_spec=updated, adopted_notes=adopted_blocking
                    )
                except Exception:  # noqa: BLE001 - keep already-validated draft on repair failure
                    pass

        spec_changes = _summarize_spec_changes(current, updated)
        extra_events: list[tuple[str, str, dict[str, Any]]] = [
            (
                "align",
                "spec.resynthesized",
                {
                    "spec_id": updated.spec_id,
                    "version": updated.version,
                    "spec_hash": updated.content_hash,
                    "previous_spec_hash": current.content_hash,
                    "had_extra_feedback": bool(extra_feedback.strip()),
                    "consumed_note_ids": recorded_consumed_ids,
                    "change_summary": spec_changes,
                },
            )
        ]
        if existing_summary is not None and (reverify_results or spec_changes):
            refreshed_summary = existing_summary.model_copy(
                update={
                    "reverify_results": reverify_results,
                    "spec_change_summary": spec_changes,
                }
            )
            self._write_deliberation_artifact(run_id=run_id, summary=refreshed_summary)
            if reverify_results:
                extra_events.append(
                    (
                        "align_deliberation",
                        "deliberation.reverified",
                        {
                            "stage": "align_deliberation",
                            "spec_version": updated.version,
                            "resolved_count": sum(
                                1 for r in reverify_results if r.verdict == "resolved"
                            ),
                            "still_open_count": sum(
                                1 for r in reverify_results if r.verdict == "still_open"
                            ),
                        },
                    )
                )
        post_snap = self.store.get_run(run_id)
        post_spec: GoalSpec | None = post_snap["spec"]
        if (
            post_snap["status"] in (RunStatus.PAUSED, RunStatus.CANCELLED)
            or post_spec is None
            or post_spec.content_hash != current.content_hash
        ):
            raise ConcurrencyConflictError(
                f"Run {run_id} changed concurrently during re-verification"
            )
        self.store.save_spec(
            run_id,
            updated,
            actor="align",
            expected_revision=int(post_snap["state_revision"]),
            extra_events=extra_events,
        )
        return updated

    def apply_clarifications(
        self,
        *,
        run_id: str,
        answers: dict[str, str],
        resolutions: dict[str, str] | None = None,
        extra_out_of_scope: list[str] | None = None,
        actor: str = "zeus",
    ) -> GoalSpec:
        """Apply human answers/resolutions, producing a new spec version (invalidates old hash)."""
        return RunControl(self.store).clarify_spec(
            run_id=run_id,
            answers=answers,
            resolutions=resolutions,
            extra_out_of_scope=extra_out_of_scope,
            actor=actor,
        )

    def confirm_spec(
        self,
        *,
        run_id: str,
        approver: str = "zeus",
        accept_risk: bool = False,
        reason: str = "",
        commit_sha: str | None = None,
        expected_revision: int | None = None,
    ) -> GoalSpec:
        """Freeze and approve the current GoalSpec once all blocking ambiguities are resolved."""
        return RunControl(self.store).confirm_spec(
            run_id=run_id,
            approver=approver,
            accept_risk=accept_risk,
            reason=reason,
            commit_sha=commit_sha,
            expected_revision=expected_revision,
        )

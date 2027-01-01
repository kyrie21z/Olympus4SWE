"""Pure Grok 4.20-style 4-step / 4-agent Stage 1 requirements deliberation engine.

Workflow (strictly read-only, pure technical role naming):
  Step 1 (decompose)  : captain parses the goal and dispatches tailored mandates
  Step 2 (investigate): researcher, logician, contrarian investigate in parallel (shared R0 prefix)
  Step 3 (debate)     : all 3 specialists read every Step-2 report and peer-review in parallel
  Step 4 (synthesize) : captain resolves conflicts and synthesizes ONE clean canonical GoalSpec
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from olympus.core.contracts import (
    AgentMandate,
    AgentTurnMetric,
    AmbiguityItem,
    CaptainPlan,
    DeliberationSummary,
    FourAgentDeliberation,
    FourAgentPhase,
    FourAgentRole,
    FourAgentRound,
    GoalSpec,
    HumanDecisionFork,
    PeerDebateMessage,
    ResolvedConflict,
    RunEvent,
    RunStatus,
    SpecialistReport,
    SpecStatus,
    StrictModel,
    new_id,
)
from olympus.core.control import has_unfulfilled_revision, latest_revision_event_seq
from olympus.core.dag import validate_goal_spec
from olympus.core.four_agent_bridge import (
    is_decision_fork_resolved,
    project_open_ambiguities_from_decisions,
    resolve_decision_fork_answer,
)
from olympus.core.store import ConcurrencyConflictError, RunStore
from olympus.harness.driver import AgentDriver
from olympus.harness.structured import run_structured_turn
from olympus.memory.contracts import ALIGN_NYX_CONTEXT_DEFAULT_MAX_CHARS
from olympus.memory.retrieval import filter_council_rendered_brief
from olympus.stages.common import format_workspace_inventory
from olympus.tools.aci import WorkspaceToolkit

SpecialistRole = Literal["researcher", "logician", "contrarian"]
_SPECIALIST_ROLES: tuple[SpecialistRole, ...] = ("researcher", "logician", "contrarian")
_SPECIALIST_TURN_TIMEOUT_S = 180.0
_HD_NUM_RE = re.compile(r"^HD-(\d+)$", re.IGNORECASE)
_RC_NUM_RE = re.compile(r"^(?:RC|CF)-(\d+)$", re.IGNORECASE)
_CJK_RE = re.compile(r"[\u3400-\u9fff]")


class _PeerReviewOutput(StrictModel):
    messages: list[PeerDebateMessage] = Field(default_factory=list)


class _ResolvedDecisionUpdate(StrictModel):
    decision_id: str = Field(min_length=1)
    resolution: str = Field(min_length=1)
    rationale: str = Field(default="")


class _CaptainSynthesisOutput(StrictModel):
    executive_summary: str = Field(min_length=1)
    resolved_conflicts: list[ResolvedConflict] = Field(default_factory=list)
    resolved_decisions: list[_ResolvedDecisionUpdate] = Field(default_factory=list)
    pending_decisions: list[HumanDecisionFork] = Field(default_factory=list)
    adopted_insights: list[str] = Field(default_factory=list)
    spec: GoalSpec


class _MergedConflictUpdate(StrictModel):
    conflict_id: str = Field(min_length=1)
    resolution: str = Field(min_length=1)
    rationale: str = Field(default="")


class _CaptainRulingOutput(StrictModel):
    executive_summary: str = Field(min_length=1)
    spec: GoalSpec
    merged_conflicts: list[_MergedConflictUpdate] = Field(default_factory=list)
    resolved_decisions: list[_ResolvedDecisionUpdate] = Field(default_factory=list)
    new_pending_decisions: list[HumanDecisionFork] = Field(default_factory=list)


def _mirror_pending_decisions(decisions: Sequence[HumanDecisionFork]) -> list[AmbiguityItem]:
    """Project human decision forks into GoalSpec.open_ambiguities via the single-ledger bridge."""
    return project_open_ambiguities_from_decisions(decisions)


def _next_monotonic_index(used: set[str], pattern: re.Pattern[str]) -> int:
    highest = 0
    for item in used:
        m = pattern.match(item)
        if m:
            highest = max(highest, int(m.group(1)))
    return highest + 1


def _run_parallel_with_deadline[R](
    fn: Callable[[SpecialistRole], R],
    roles: Sequence[SpecialistRole],
    *,
    timeout_s: float = _SPECIALIST_TURN_TIMEOUT_S,
) -> list[R]:
    """Run specialist tasks in parallel under a shared deadline without blocking on failure."""
    pool = ThreadPoolExecutor(max_workers=len(roles))
    deadline = time.monotonic() + timeout_s
    futures = [pool.submit(fn, role) for role in roles]
    failed = False
    try:
        results: list[R] = []
        for fut in futures:
            remaining = max(0.0, deadline - time.monotonic())
            results.append(fut.result(timeout=remaining))
        return results
    except BaseException:
        failed = True
        raise
    finally:
        pool.shutdown(wait=not failed, cancel_futures=failed)


def _normalize_decision_forks(
    decisions: Sequence[HumanDecisionFork],
    *,
    locked_ids: set[str] | frozenset[str],
) -> list[HumanDecisionFork]:
    """Enforce globally monotonic HD-* namespace, blocking=True, and collision safety."""
    normalized: list[HumanDecisionFork] = []
    used: set[str] = {lid.upper() for lid in locked_ids}
    next_idx = _next_monotonic_index(used, _HD_NUM_RE)
    for fork in decisions:
        raw_id = fork.decision_id.strip()
        upper = raw_id.upper()
        if raw_id and upper.startswith("HD-") and upper not in used:
            final_id = raw_id
        else:
            while f"HD-{next_idx}" in used:
                next_idx += 1
            final_id = f"HD-{next_idx}"
            next_idx += 1
        used.add(final_id.upper())
        updates: dict[str, Any] = {}
        if fork.decision_id != final_id:
            updates["decision_id"] = final_id
        if not fork.blocking:
            updates["blocking"] = True
        normalized.append(fork.model_copy(update=updates) if updates else fork)
    return normalized


def _normalize_resolved_conflicts(
    conflicts: Sequence[ResolvedConflict],
    *,
    existing_ids: set[str] | frozenset[str] = frozenset(),
) -> list[ResolvedConflict]:
    """Enforce globally monotonic RC-/CF- namespace and uniqueness across rounds."""
    normalized: list[ResolvedConflict] = []
    used: set[str] = {cid.upper() for cid in existing_ids}
    next_idx = _next_monotonic_index(used, _RC_NUM_RE)
    for conflict in conflicts:
        raw_id = conflict.conflict_id.strip()
        upper = raw_id.upper()
        if raw_id and upper.startswith(("RC-", "CF-")) and upper not in used:
            final_id = raw_id
        else:
            while f"RC-{next_idx}" in used:
                next_idx += 1
            final_id = f"RC-{next_idx}"
            next_idx += 1
        used.add(final_id.upper())
        normalized.append(
            conflict
            if conflict.conflict_id == final_id
            else conflict.model_copy(update={"conflict_id": final_id})
        )
    return normalized


def _merge_ambiguities(
    existing: Sequence[AmbiguityItem], decisions: Sequence[HumanDecisionFork]
) -> list[AmbiguityItem]:
    """Project GoalSpec.open_ambiguities from reconciled decisions and locked align items."""
    locked_ids = {
        item.id.strip().upper()
        for item in existing
        if (item.answer or "").strip() and not item.id.strip().upper().startswith("HD-")
    }
    safe_decisions = _normalize_decision_forks(decisions, locked_ids=locked_ids)
    return project_open_ambiguities_from_decisions(
        safe_decisions,
        existing_ambiguities=existing,
    )


def _assert_run_writable_and_fresh(
    store: RunStore,
    run_id: str,
    *,
    expected_spec: GoalSpec,
    initial_rev_seq: int,
    action: str,
) -> int:
    """Re-verify run status, revision sequence, and spec identity before committing LLM output."""
    latest = store.get_run(run_id)
    latest_events = store.list_events(run_id)
    if (
        latest["status"] in (RunStatus.PAUSED, RunStatus.CANCELLED)
        or has_unfulfilled_revision(latest_events)
        or latest_revision_event_seq(latest_events) > initial_rev_seq
    ):
        raise ConcurrencyConflictError(
            f"Run {run_id} was paused, cancelled, or revised during {action}"
        )
    latest_spec: GoalSpec | None = latest.get("spec")
    if (
        latest_spec is None
        or latest_spec.spec_id != expected_spec.spec_id
        or latest_spec.version != expected_spec.version
        or latest_spec.content_hash != expected_spec.content_hash
    ):
        raise ConcurrencyConflictError(
            f"GoalSpec changed concurrently during {action} for run {run_id}"
        )
    return int(latest["state_revision"])


def _stage_atomic_json(target: Path, payload: dict[str, Any]) -> Path:
    """Write and fsync JSON to a sibling temp file ready for atomic os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def target_language_directive(raw_goal: str, extra: str = "") -> str:
    """Lock all four agents to the user's input language (ASCII IDs/enums preserved)."""
    sample = f"{raw_goal}\n{extra}"
    if _CJK_RE.search(sample):
        return (
            "LANGUAGE LOCK: Write ALL natural-language prose (summaries, findings, claims, "
            "reasoning, resolutions, requirement descriptions, acceptance criteria, constraints, "
            "out_of_scope) strictly in Simplified Chinese (简体中文). Keep only JSON keys, IDs, "
            "and enum literals in ASCII."
        )
    return (
        "LANGUAGE LOCK: Write ALL natural-language prose in the exact same language as the "
        "user's goal. Keep JSON keys, IDs, and enum literals in ASCII."
    )


_NYX_ALIGN_BRIEF_MAX_CHARS = ALIGN_NYX_CONTEXT_DEFAULT_MAX_CHARS


def _extract_run_nyx_align_context(
    events: Sequence[RunEvent],
) -> tuple[str | None, dict[str, Any] | None]:
    """Read optional read-only Nyx alignment context persisted in ``session.started`` metadata."""
    for ev in reversed(events):
        if ev.event_type != "session.started":
            continue
        payload = ev.payload
        if not isinstance(payload, dict):
            continue
        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            continue
        raw_ctx = metadata.get("nyx_align_context")
        if not isinstance(raw_ctx, dict):
            continue
        raw_brief = raw_ctx.get("brief")
        brief = str(raw_brief).strip() if isinstance(raw_brief, str) and raw_brief.strip() else None
        raw_meta = raw_ctx.get("meta")
        meta = dict(raw_meta) if isinstance(raw_meta, dict) else None
        return brief, meta
    return None, None


def _extract_run_nyx_preturn_context(
    events: Sequence[RunEvent],
) -> tuple[str | None, dict[str, Any] | None]:
    """Read optional Pre-Turn Recall XML and telemetry persisted in ``session.started`` metadata."""
    for ev in reversed(events):
        if ev.event_type != "session.started":
            continue
        payload = ev.payload
        if not isinstance(payload, dict):
            continue
        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            continue
        raw_ctx = metadata.get("nyx_align_context")
        if not isinstance(raw_ctx, dict):
            continue
        raw_xml = raw_ctx.get("preturn_xml")
        xml = str(raw_xml).strip() if isinstance(raw_xml, str) and raw_xml.strip() else None
        raw_event = raw_ctx.get("preturn_event")
        event = dict(raw_event) if isinstance(raw_event, dict) else None
        return xml, event
    return None, None


def _truncate_preturn_xml(clean_xml: str, budget: int) -> str:
    """Truncate ``<nyx_recall_context>`` XML on line boundaries, always preserving closure."""
    if len(clean_xml) <= budget:
        return clean_xml
    closing_tag = "</nyx_recall_context>"
    if budget < len(closing_tag) + 40:
        return ""
    xml_lines = clean_xml.splitlines()
    kept_lines: list[str] = []
    used = 0
    for line in xml_lines:
        if line.strip() == closing_tag:
            break
        projected = used + len(line) + (1 if kept_lines else 0) + len(closing_tag) + 1
        if projected > budget:
            break
        kept_lines.append(line)
        used += len(line) + (1 if len(kept_lines) > 1 else 0)
    if len(kept_lines) <= 1:
        return ""
    kept_lines.append(closing_tag)
    return "\n".join(kept_lines)


def _merge_align_brief_and_preturn_xml(
    brief: str,
    preturn_xml: str,
    *,
    max_chars: int = _NYX_ALIGN_BRIEF_MAX_CHARS,
) -> str:
    """Combine Align Nyx brief and Pre-Turn Recall XML within ``max_chars``."""
    clean_brief = brief.strip()
    clean_xml = preturn_xml.strip()
    if not clean_xml:
        return clean_brief[:max_chars].rstrip() if len(clean_brief) > max_chars else clean_brief
    if not clean_brief:
        return _truncate_preturn_xml(clean_xml, max_chars)

    combined = f"{clean_brief}\n\n{clean_xml}"
    if len(combined) <= max_chars:
        return combined

    remaining = max_chars - len(clean_brief) - 2
    clipped_xml = _truncate_preturn_xml(clean_xml, remaining)
    if not clipped_xml:
        return clean_brief[:max_chars].rstrip()
    return f"{clean_brief}\n\n{clipped_xml}"


def _build_shared_prefix(
    *,
    raw_goal: str,
    constraints: Sequence[str],
    spec: GoalSpec,
    inventory: str,
    workspace_mode: str | None,
    follow_up: str,
    previous_round: FourAgentRound | None,
    prev_rounds: Sequence[FourAgentRound] = (),
    nyx_context_brief: str | None = None,
) -> str:
    """Construct a byte-identical R0 prefix shared across parallel specialists for KV cache hits."""
    mode = (workspace_mode or "").strip().lower() or "auto"
    constraint_block = (
        "\n".join(f"- {item}" for item in constraints) if constraints else "- (none)"
    )
    sections = [
        "=== SHARED TASK CONTEXT (READ-ONLY) ===",
        f"Workspace mode: {mode}",
        f"Raw user goal:\n{raw_goal.strip()}",
        f"Explicit constraints:\n{constraint_block}",
        f"Observed workspace inventory:\n{inventory.strip() or '(empty / greenfield)'}",
    ]
    cleaned_nyx_brief = (nyx_context_brief or "").strip()
    if cleaned_nyx_brief:
        sections.append(
            "=== READ-ONLY NYX REQUIREMENTS CONTEXT ===\n"
            "注意：以下 Nyx 只读背景仅用于了解项目现状、用户既有偏好与历史业务边界坑，"
            "严禁借此在需求期提前设计底层实现架构。\n"
            f"{cleaned_nyx_brief}"
        )
    is_seed = (
        spec.status == SpecStatus.DRAFT
        and len(spec.requirements) == 1
        and spec.requirements[0].id == "R0"
    )
    if spec.requirements and not is_seed:
        sections.append(
            f"Current GoalSpec baseline (v{spec.version}):\n{spec.model_dump_json(indent=2)}"
        )
    locked_lines: list[str] = []
    seen_locked: set[str] = set()
    for amb in spec.open_ambiguities:
        if (amb.answer or "").strip():
            line = f"- [{amb.id}] {amb.question} -> HUMAN DECISION: {amb.answer}"
            if line not in seen_locked:
                locked_lines.append(line)
                seen_locked.add(line)
    for rnd in prev_rounds:
        for fork in rnd.pending_decisions:
            if resolved_ans := resolve_decision_fork_answer(fork):
                line = (
                    f"- [R{rnd.round_index + 1}/{fork.decision_id}] {fork.topic} "
                    f"-> HUMAN RULING: {resolved_ans}"
                )
                if line not in seen_locked:
                    locked_lines.append(line)
                    seen_locked.add(line)
        for cf in rnd.resolved_conflicts:
            if cf.overridden_by_human:
                line = (
                    f"- [R{rnd.round_index + 1}/{cf.conflict_id}] {cf.topic} "
                    f"-> HUMAN OVERRIDE: {cf.resolution}"
                )
                if line not in seen_locked:
                    locked_lines.append(line)
                    seen_locked.add(line)
    if locked_lines:
        sections.append(
            "=== CONFIRMED HUMAN ALIGNMENT DECISIONS & RULINGS (LOCKED) ===\n"
            + "\n".join(locked_lines)
            + "\nTreat every HUMAN DECISION / RULING / OVERRIDE above as an authoritative "
            "product boundary. Do NOT overturn or re-ask them; instead deepen edge cases, "
            "invariants, and verifiable EARS criteria within these locked boundaries."
        )
    if previous_round is not None:
        sections.append(
            "Previous deliberation round summary:\n"
            f"- Executive summary: {previous_round.executive_summary}\n"
            f"- Resolved conflicts: {len(previous_round.resolved_conflicts)}"
        )
    if follow_up.strip():
        sections.append(
            "=== AUTHORITATIVE USER FOLLOW-UP / REVISION REQUEST ===\n"
            f"{follow_up.strip()}\n"
            "Every agent MUST prioritize addressing this human follow-up directly."
        )
    return "\n\n".join(sections)


def _extract_usage_from_event(
    event_type: str, event: dict[str, Any], acc: dict[str, int]
) -> None:
    """Accumulate token and prefix-cache telemetry from driver events."""
    kind = str(event.get("kind") or event_type or "")
    raw_usage = event.get("usage")
    if isinstance(raw_usage, dict):
        usage: dict[str, Any] = raw_usage
    elif kind in ("llm", "usage", "turn_end", "message_end", "step_end", "turn_complete"):
        usage = event
    else:
        return

    def _int_val(src: dict[str, Any], *keys: str) -> int:
        for key in keys:
            val = src.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                return val
        return 0

    inp = _int_val(usage, "input_tokens", "prompt_tokens", "input")
    out = _int_val(usage, "output_tokens", "completion_tokens", "output")
    cached = _int_val(
        usage,
        "cached_tokens",
        "cache_read_tokens",
        "cache_read_input_tokens",
        "prompt_cache_hit_tokens",
    )
    details = usage.get("prompt_tokens_details")
    if cached == 0 and isinstance(details, dict):
        cached = _int_val(details, "cached_tokens")

    if inp:
        acc["input_tokens"] += inp
    if out:
        acc["output_tokens"] += out
    if cached:
        acc["cached_tokens"] += cached


_CAPTAIN_DECOMPOSE_SYSTEM = """You are the Captain (总控队长) of a 4-agent PURE REQUIREMENTS team.
Your job in Step 1 (Decomposition) is to analyze the user's goal, expose the 2-4 sharpest
REQUIREMENT ambiguities or product trade-offs, and dispatch strictly NON-OVERLAPPING mandates
to three specialists (100% WHAT to build & product rules — ZERO HOW to implement):
1. researcher (事实调研 — 理清核心功能与用户怎么用): confirms who the users are, what core
   features are in scope, and step-by-step how users accomplish their goals (in brownfield,
   also verifies existing product capabilities/constraints read-only).
2. logician (逻辑推演 — 查业务规则与权限边界): ONLY audits missing or contradictory BUSINESS
   RULES and user-facing edge rules (e.g. can you add yourself? can non-friends message? min
   group size? can new group members see older messages? does logout clear access?). Must NOT
   talk about APIs, protocols, or code/UI implementation tricks, and must NOT debate scope cuts.
3. contrarian (创意反共识 — 问值不值得做、帮用户做减法): ONLY challenges whether features are
   truly needed in v1, exposes hidden product assumptions, cuts bloated features, and pitches
   simpler/smarter product designs. Must NOT talk about technical/code implementation.

Rules:
- PURE REQUIREMENTS ONLY: strictly forbid API paths (/api/...), HTTP/WS/Cookie/401 protocols,
  and UI/code implementation details (button disabling, dedup keys, pagination algorithms).
- Use plain, concrete product language (lead with real user scenarios, avoid dense jargon walls).
- Return one mandate each for researcher, logician, and contrarian.
- Output ONLY valid JSON matching CaptainPlan with no extra keys."""

_PLAIN_STYLE_RULE = (
    "- STRICT PURE-REQUIREMENTS & PLAIN-LANGUAGE RULE (this stage ONLY confirms WHAT to build "
    "and product rules — ALL technical implementation belongs to Stage 2/3):\n"
    "  * STRICTLY FORBIDDEN in prose (titles, findings, claims, reasoning, resolutions, options): "
    "API paths (`/api/...`, `GET`/`POST`, `/ws`), protocols & status codes (`Cookie`, `JWT`, "
    "`WebSocket`, `HTTP 401/403/409`), and code/UI implementation tricks (`按钮变灰`, "
    "`client_msg_id`, `幂等键`, `单调递增序号`, `游标分页`, `数据库事务`, `借贷分录`, "
    "`终态非法迁移`, `原子持久化`, `析取表述`, `互斥契约`, `可观测接缝`).\n"
    "  * NEVER start titles, claims, reasoning, or resolutions with internal codes like "
    "`R2-C3`, `R4-C5`, `F1`, `L-3`, `反方 R11` — name the concrete user scenario directly "
    "(e.g. '加好友要不要对方同意', '拉群最少选几个人', '非好友能不能发消息').\n"
    "  * BAD: '注册登录走 /api/auth 下发 Cookie，点击发送后按钮变灰防连点，R3-C5 存在析取表述。'\n"
    "  * GOOD: '新进群的人能不能看到进群前的聊天记录，需求里没说清，"
    "现在定死能看还是不能看，避免后面返工。'\n"
    "  * Keep each `detail` / `reasoning` / `suggested_resolution` to 1-2 short everyday "
    "sentences (~40-90 chars), never a 200-char text wall.\n"
)

_SPECIALIST_SYSTEMS: dict[SpecialistRole, str] = {
    "researcher": (
        "You are the Researcher (事实调研 Agent — 理清核心功能与用户怎么用) in a pure "
        "requirements team.\n"
        "Strict lane: clarify WHO uses the product, WHAT core features exist, and HOW users "
        "walk through them end-to-end (pure user perspective, zero API/protocol design).\n"
        "- If brownfield (existing repo files), inspect read-only to confirm real existing "
        "product capabilities and constraints, citing `path:line` in `evidence_refs`.\n"
        "- If greenfield (empty/new product), map concrete user roles, core features/pages, "
        "and step-by-step user journeys from entry to completion without adding unrequested "
        "features.\n"
        "- Do NOT list `/api/...`, `POST`, `/ws`, `Cookie`, or `401` in findings (even if "
        "present in seed `test_seams`).\n"
        "- Do NOT debate scope cuts (leave to contrarian) or business-rule corner cases "
        "(leave to logician).\n"
        f"{_PLAIN_STYLE_RULE}"
        "- Produce 2-4 crisp findings, user-facing requirement suggestions, and factual gaps.\n"
        "- Output ONLY valid JSON matching SpecialistReport with `role='researcher'`."
    ),
    "logician": (
        "You are the Logician (逻辑推演 Agent — 查业务规则与权限边界) in a pure "
        "requirements team.\n"
        "Strict lane: audit BUSINESS RULES, PERMISSIONS, and REQUIREMENT BOUNDARIES that "
        "would cause ambiguity or conflict if left undefined.\n"
        "- Focus ONLY on user-facing product rules & boundaries: who is allowed to see/do what "
        "(e.g. guests vs logged-in users, friends vs non-friends, group members vs outsiders), "
        "business constraints (e.g. can you add yourself? min/max group size? can new members "
        "see earlier chat history? what happens to your session after logout or switching "
        "accounts?), and contradictory requirements.\n"
        "- STRICT BOUNDARY: Do NOT prescribe UI/code/network implementation tricks (button "
        "disabling, retry/dedup keys, sequence numbers, pagination cursors, HTTP codes), and "
        "do NOT debate whether a feature is worth building (leave that to `contrarian`).\n"
        f"{_PLAIN_STYLE_RULE}"
        "- Produce 2-4 crisp findings, clear user-facing rule requirements, and rule gaps found.\n"
        "- Output ONLY valid JSON matching SpecialistReport with `role='logician'`."
    ),
    "contrarian": (
        "You are the Contrarian & Creative Spark (创意反共识 Agent — 问值不值得做、帮用户做减法).\n"
        "Strict lane: challenge WHETHER each feature is really needed in v1 and pitch SIMPLER, "
        "SMARTER product choices for the human owner to decide.\n"
        "- Focus ONLY on product value, scope cuts, hidden product assumptions, half-baked "
        "features (saving data with no place for users to view it, login without logout), and "
        "lighter/smarter product alternatives (e.g. red dot instead of exact unread counts, "
        "direct add instead of approval flow).\n"
        "- Lead finding titles with the sharper product choice/alternative whenever possible.\n"
        "- STRICT BOUNDARY: Do NOT discuss technical implementation, APIs, or low-level rules.\n"
        f"{_PLAIN_STYLE_RULE}"
        "- Produce 2-4 sharp findings, alternative product cuts, and product blind spots.\n"
        "- Output ONLY valid JSON matching SpecialistReport with `role='contrarian'`."
    ),
}

_DEBATE_SYSTEM_TEMPLATE = f"""You are the {{role_label}} ({{role}}) in Step 3
(Peer Review & Internal Debate).
You have just received Step-2 reports from ALL THREE specialists (researcher, logician,
contrarian). Cross-examine your peers honestly and concretely:
- Emit 1-3 PeerDebateMessage items directed at peers (`to_role` = another specialist or `all`).
- Spread your 1-3 messages across DIFFERENT peers and DIFFERENT concrete findings/topics (do
  not pile multiple messages onto the exact same point).
- Stay in your own role's lens when critiquing peers.
{_PLAIN_STYLE_RULE}
- Write `claim` as ONE crisp plain-spoken headline (<=40 chars) naming the concrete topic,
  NOT raw IDs like `R2-C3`/`R4-C5`.
- Use `stance`:
  * `challenge`: expose a contradiction, dead feature, edge case, or unverified claim
  * `verify`: confirm a peer's claim with concrete logic or fact evidence
  * `refine`: sharpen a peer's requirement into a tighter, clearer rule
  * `agree`: explicitly accept a peer's correction so Captain can converge cleanly
- Every `challenge` or `refine` MUST include a clear, plain-spoken `suggested_resolution`
  (1-2 short sentences).
- Set `from_role='{{role}}'` on every message.
- Output ONLY valid JSON matching _PeerReviewOutput with no extra keys."""

_CAPTAIN_SYNTHESIS_SYSTEM = f"""You are the Captain (总控队长) in Step 4 (Final Synthesis).
You received your Step-1 plan, all three Step-2 specialist reports, and all Step-3
peer-review debate messages.

Your job is to separate UNAMBIGUOUS baseline business rules from SUBJECTIVE product decisions
that belong to the HUMAN decision-maker (100% pure product requirements — ZERO implementation):
{_PLAIN_STYLE_RULE}
1. `resolved_conflicts` (2-4 items): Auto-resolve ONLY unambiguous baseline business rules &
   permission boundaries where there is one clear common-sense rule (e.g. non-friends cannot
   message, cannot add yourself, logout ends access, blank messages are rejected). Keep each
   `resolution` and `rationale` concise and plain-spoken (1-2 short sentences, zero API/code
   jargon).
2. `pending_decisions` (1-3 items when real product/UX/scope trade-offs surfaced in debate):
   NEVER silently decide subjective product trade-offs for the human (e.g. friend approval vs
   direct add, red dot vs exact unread count, keeping vs cutting a secondary feature such as
   favorites/comments/group kick, whether new group members see older history, visibility scope).
   Surface the 1-3 sharpest unresolved product forks in `pending_decisions` (`HD-1`, `HD-2`, ...):
   - Give each fork a crisp `topic`, 1-sentence plain `why_human_must_decide`, `parties` (roles
     that debated it), and 2-3 clickable `options` (`option_id`, short `label`, 1-sentence plain
     `summary`, `supported_by` naming the agent role(s) backing that option, and mark exactly 1
     option `recommended: true`). Set `blocking: true`.
3. Capture 3-5 sharpest surviving contributions across all three specialists in `adopted_insights`.
4. Keep `executive_summary` crisp, plain-spoken, and scannable (2-3 short sentences).
5. Output ONE crisp, self-consistent provisional `spec` (GoalSpec) reflecting the recommended
   options until the human confirms or overrides them:
   - Respect MVP restraint: keep 4-7 focused requirements (no unrequested subsystems) with
     1-2 concise, testable `ears_criteria` and `acceptance_criteria` each (1 sentence per item).
   - Bake auto-resolved invariants directly into `requirements`, `constraints`, `out_of_scope`.
   - Respect ALL confirmed human alignment decisions verbatim; never overturn locked answers.
   - Leave `spec.open_ambiguities: []` and `spec.minority_notes: []` (the runtime mirrors
     `pending_decisions` into approval blockers automatically).
   - If an authoritative user follow-up is present, obey EVERY explicit instruction verbatim.
   - Keep pure behavioral requirements (no speculative internal paths on greenfield, no DDL).
   - Output ONLY valid JSON matching _CaptainSynthesisOutput with no extra keys."""

_CAPTAIN_RULING_SYSTEM = """You are the Captain (总控队长) applying authoritative HUMAN rulings.
The human has reviewed your team's deliberation and issued explicit product decisions and/or
overrides on auto-resolved conflicts.

Rules:
1. Obey EVERY human ruling and override verbatim — update `requirements`, `ears_criteria`,
   `acceptance_criteria`, `constraints`, `out_of_scope`, `observable_surfaces`, and `test_seams`
   so the GoalSpec body cleanly and completely reflects what the human decided.
2. Remove any superseded assumptions or conflicting clauses that contradict the human's ruling.
3. Keep `spec` tight, self-consistent, and free of internal implementation paths or SQL DDL.
4. Write a crisp 2-3 sentence `executive_summary` confirming how the human's rulings were
   applied to the finalized GoalSpec.
5. For EVERY overridden conflict (`RC-*` / `CF-*`) listed below, do NOT blindly replace or drop
   unaffected baseline clauses of the original resolution. Instead, integrate the human's change
   into the original resolution (updating only the parts modified or contradicted by the human
   while preserving unaffected clauses) and rewrite `rationale` so it aligns with the merged human
   decision. Emit one item in `merged_conflicts` for each overridden `conflict_id` (and ONLY for
   conflicts explicitly overridden by the human).
6. For EVERY unselected prior `HD-*` decision or open ambiguity listed in the reconciliation
   checklist below, audit it against the updated `spec` and human input:
   - If the human's note/rulings directly answer or override it, OR its premise is invalidated
     by the updated GoalSpec (e.g. changing from no-login/anonymous to login-required makes a
     guest pen-name fork obsolete, or moving a capability into `out_of_scope` moots its fork),
     you MUST emit a matching item in `resolved_decisions` with its `decision_id`, concise
     `resolution`, and `rationale` so it is cleared from pending decisions.
   - Leave a prior fork unresolved ONLY when it genuinely remains open and materially affects
     product/architecture direction under the updated GoalSpec.
7. Only emit `new_pending_decisions` if the human's new requirements genuinely introduce a fresh
   unresolved product fork that cannot be deduced safely; otherwise leave
   `new_pending_decisions: []`.
8. Output ONLY valid JSON matching _CaptainRulingOutput with no extra keys."""

_ROLE_LABELS: dict[FourAgentRole, str] = {
    "captain": "总控队长 Agent",
    "researcher": "事实调研 Agent",
    "logician": "逻辑推演 Agent",
    "contrarian": "创意反共识 Agent",
}


def _theater_clip(value: Any, max_chars: int = 220) -> str:
    text = " ".join(str(value or "").split()).strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def _theater_points(items: Sequence[Any], limit: int = 3, max_chars: int = 120) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = _theater_clip(raw, max_chars=max_chars)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _stance_severity(stance: str) -> str:
    mapping = {
        "challenge": "high",
        "verify": "medium",
        "refine": "low",
        "agree": "info",
    }
    return mapping.get(stance, "medium")


def _plan_theater_payload(plan: CaptainPlan) -> dict[str, Any]:
    points = _theater_points(
        list(plan.key_tensions) or [m.mission for m in plan.mandates],
        limit=3,
    )
    return {
        "plan": plan.model_dump(mode="json"),
        "speech_summary": _theater_clip(plan.problem_framing, 220),
        "key_points": points,
        "critiques": [],
    }


def _report_theater_payload(role: SpecialistRole, report: SpecialistReport) -> dict[str, Any]:
    normalized = report.model_copy(update={"role": role}) if report.role != role else report
    top_finding = normalized.findings[0].title if normalized.findings else ""
    summary = (
        _theater_clip(f"{normalized.headline}（重点：{top_finding}）", 220)
        if top_finding and top_finding not in normalized.headline
        else _theater_clip(normalized.headline, 220)
    )
    points = _theater_points(
        [f.title for f in normalized.findings]
        + list(normalized.proposed_requirements)
        + list(normalized.blind_spots_flagged),
        limit=3,
    )
    return {
        "report": normalized.model_dump(mode="json"),
        "speech_summary": summary,
        "key_points": points,
        "critiques": [],
    }


def _debate_theater_payload(
    role: SpecialistRole, messages: Sequence[PeerDebateMessage]
) -> dict[str, Any]:
    normalized_msgs = [
        msg.model_copy(update={"from_role": role}) for msg in messages
    ]
    claims = [_theater_clip(msg.claim, 120) for msg in normalized_msgs if msg.claim.strip()]
    summary = (
        _theater_clip("；".join(claims[:2]), 220)
        if claims
        else f"{_ROLE_LABELS[role]} 完成同伴交叉互审。"
    )
    critiques = [
        {
            "from_agent": role,
            "to_agent": msg.to_role,
            "topic": _theater_clip(msg.claim, 90),
            "summary": _theater_clip(
                f"{msg.claim}：{msg.reasoning}" if msg.reasoning else msg.claim,
                220,
            ),
            "severity": _stance_severity(msg.stance),
            "stance": msg.stance,
            "suggested_resolution": (
                _theater_clip(msg.suggested_resolution, 160)
                if msg.suggested_resolution
                else None
            ),
        }
        for msg in normalized_msgs
    ]
    return {
        "debate_messages": [msg.model_dump(mode="json") for msg in normalized_msgs],
        "speech_summary": summary,
        "key_points": _theater_points(claims, limit=3),
        "critiques": critiques,
    }


def _synthesis_theater_payload(synth: _CaptainSynthesisOutput) -> dict[str, Any]:
    points = _theater_points(
        list(synth.adopted_insights)
        + [f"已收敛：{c.topic}" for c in synth.resolved_conflicts]
        + [f"待裁决：{d.topic}" for d in synth.pending_decisions],
        limit=3,
    )
    return {
        "speech_summary": _theater_clip(synth.executive_summary, 240),
        "key_points": points,
        "critiques": [],
    }


def _ruling_theater_payload(ruling: _CaptainRulingOutput) -> dict[str, Any]:
    points = _theater_points(
        [f"已合并：{c.resolution}" for c in ruling.merged_conflicts]
        + [f"待裁决：{d.topic}" for d in ruling.new_pending_decisions],
        limit=3,
    )
    return {
        "speech_summary": _theater_clip(ruling.executive_summary, 240),
        "key_points": points,
        "critiques": [],
    }


def run_four_agent_round(
    *,
    store: RunStore,
    run_id: str,
    workspace_root: Path,
    trace_dir: Path | None,
    resolve_role_driver: Callable[[FourAgentRole], tuple[AgentDriver, str | None]],
    raw_goal: str,
    constraints: Sequence[str],
    spec: GoalSpec,
    workspace_mode: str | None = None,
    follow_up: str = "",
    existing_summary: DeliberationSummary | None = None,
    strict_canonical: bool = True,
    max_steps: int = 6,
    nyx_context_brief: str | None = None,
    nyx_context_meta: dict[str, Any] | None = None,
) -> tuple[GoalSpec, DeliberationSummary]:
    """Execute one complete Grok 4.20-style 4-step / 4-agent Stage 1 round."""
    prev_session = existing_summary.four_agent if existing_summary is not None else None
    prev_rounds = list(prev_session.rounds) if prev_session is not None else []
    prev_metrics = list(prev_session.agent_runs) if prev_session is not None else []
    round_index = len(prev_rounds)
    trigger: Literal["initial", "human_followup"] = (
        "human_followup" if follow_up.strip() else "initial"
    )
    previous_round = prev_rounds[-1] if prev_rounds else None
    initial_events = store.list_events(run_id)
    initial_rev_seq = latest_revision_event_seq(initial_events)
    _assert_run_writable_and_fresh(
        store,
        run_id,
        expected_spec=spec,
        initial_rev_seq=initial_rev_seq,
        action="four_agent_deliberation",
    )

    resolved_nyx_brief = nyx_context_brief
    resolved_nyx_meta = dict(nyx_context_meta) if nyx_context_meta is not None else None
    persisted_preturn_xml, persisted_preturn_event = _extract_run_nyx_preturn_context(
        initial_events
    )
    if resolved_nyx_brief is None:
        persisted_brief, persisted_meta = _extract_run_nyx_align_context(initial_events)
        resolved_nyx_brief = persisted_brief
        if resolved_nyx_meta is None:
            resolved_nyx_meta = persisted_meta
    effective_nyx_brief = (resolved_nyx_brief or "").strip()
    effective_nyx_brief, removed_lesson_ids = filter_council_rendered_brief(effective_nyx_brief)
    filtered_preturn_xml = ""
    if persisted_preturn_xml:
        filtered_preturn_xml, removed_preturn_ids = filter_council_rendered_brief(
            persisted_preturn_xml
        )
        removed_lesson_ids = [*removed_lesson_ids, *removed_preturn_ids]
    effective_nyx_brief = _merge_align_brief_and_preturn_xml(
        effective_nyx_brief,
        filtered_preturn_xml,
        max_chars=_NYX_ALIGN_BRIEF_MAX_CHARS,
    )
    nyx_context_injected = bool(effective_nyx_brief)
    nyx_context_chars = len(effective_nyx_brief)
    removed_lesson_id_set = set(removed_lesson_ids)
    raw_lesson_ids = (
        (resolved_nyx_meta or {}).get("nyx_lesson_ids")
        if nyx_context_injected
        else []
    )
    nyx_lesson_ids: list[str] = (
        [
            str(item).strip()
            for item in raw_lesson_ids
            if str(item).strip() and str(item).strip() not in removed_lesson_id_set
        ]
        if isinstance(raw_lesson_ids, list)
        else []
    )

    toolkit = WorkspaceToolkit(workspace_root, read_only=True)
    inventory = format_workspace_inventory(toolkit)
    is_brownfield = (workspace_mode or "").strip().lower() == "brownfield"
    lang_rule = target_language_directive(raw_goal, follow_up)
    shared_prefix = _build_shared_prefix(
        raw_goal=raw_goal,
        constraints=constraints,
        spec=spec,
        inventory=inventory,
        workspace_mode=workspace_mode,
        follow_up=follow_up,
        previous_round=previous_round,
        prev_rounds=prev_rounds,
        nyx_context_brief=effective_nyx_brief or None,
    )

    if persisted_preturn_event is not None:
        store.append_event(
            run_id=run_id,
            stage="align",
            event_type="nyx_preturn_recall",
            actor="align:captain",
            payload=persisted_preturn_event,
        )

    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="deliberation.round_started",
        actor="align:captain",
        payload={
            "stage": "align_deliberation",
            "round_index": round_index,
            "trigger": trigger,
            "mode": "four_agent",
            "shared_prefix_chars": len(shared_prefix),
            "user_followup": follow_up.strip(),
            "nyx_context_injected": nyx_context_injected,
            "nyx_context_chars": nyx_context_chars,
            "nyx_lesson_ids": nyx_lesson_ids,
        },
    )

    round_metrics: list[AgentTurnMetric] = []

    def _trace_file(name: str) -> Path | None:
        if trace_dir is None:
            return None
        path = trace_dir / run_id / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _run_agent_turn[T: StrictModel](
        *,
        phase: FourAgentPhase,
        role: FourAgentRole,
        system_prompt: str,
        user_prompt: str,
        model_cls: type[T],
        disable_tools: bool,
        summarize: Callable[[T], str],
        validator: Callable[[T], Sequence[str]] | None = None,
        max_validation_retries: int = 0,
        on_validation_exhausted: Callable[[T, list[str]], T] | None = None,
        extra_completed_payload: Callable[[T], dict[str, Any]] | None = None,
    ) -> tuple[T, AgentTurnMetric]:
        turn_id = new_id(f"fa_{role[:3]}")
        started_at = _now_iso()
        t0 = time.monotonic()
        driver, driver_model = resolve_role_driver(role)
        actor = (
            f"align:{role}:{phase}"
            if round_index == 0
            else f"align:{role}:{phase}:r{round_index}"
        )
        store.append_event(
            run_id=run_id,
            stage="align",
            event_type="deliberation.agent_started",
            actor=actor,
            payload={
                "stage": "align_deliberation",
                "round_index": round_index,
                "turn_id": turn_id,
                "phase": phase,
                "role": role,
                "model": driver_model or driver.name,
                "started_at": started_at,
            },
        )
        usage_acc = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}

        def on_ev(event_type: str, ev: dict[str, Any]) -> None:
            _extract_usage_from_event(event_type, ev, usage_acc)
        try:
            result = run_structured_turn(
                driver=driver,
                driver_model=driver_model,
                store=store,
                run_id=run_id,
                workspace_root=workspace_root,
                actor=actor,
                system_prompt=f"{system_prompt}\n\n{lang_rule}",
                user_prompt=user_prompt,
                model_cls=model_cls,
                trace_path=_trace_file(f"four-agent-r{round_index}-{phase}-{role}"),
                max_steps=max_steps if not disable_tools else 3,
                disable_tools=disable_tools,
                max_parse_retries=2,
                max_validation_retries=max_validation_retries,
                validator=validator,
                on_validation_exhausted=on_validation_exhausted,
                on_event=on_ev,
            )
        except Exception as exc:
            duration_ms = int((time.monotonic() - t0) * 1000)
            completed_at = _now_iso()
            store.append_event(
                run_id=run_id,
                stage="align",
                event_type="deliberation.agent_completed",
                actor=actor,
                payload={
                    "stage": "align_deliberation",
                    "round_index": round_index,
                    "turn_id": turn_id,
                    "phase": phase,
                    "role": role,
                    "status": "failed",
                    "model": driver_model or driver.name,
                    "summary": str(exc)[:240],
                    "duration_ms": duration_ms,
                    "started_at": started_at,
                    "completed_at": completed_at,
                    **usage_acc,
                },
            )
            raise

        duration_ms = int((time.monotonic() - t0) * 1000)
        completed_at = _now_iso()
        summary_text = summarize(result)[:240]
        metric = AgentTurnMetric(
            turn_id=turn_id,
            phase=phase,
            role=role,
            status="completed",
            model=driver_model or driver.name,
            summary=summary_text,
            input_tokens=usage_acc["input_tokens"],
            output_tokens=usage_acc["output_tokens"],
            cached_tokens=usage_acc["cached_tokens"],
            duration_ms=duration_ms,
            started_at=started_at,
            completed_at=completed_at,
        )
        extra_payload = (
            extra_completed_payload(result) if extra_completed_payload is not None else {}
        )
        store.append_event(
            run_id=run_id,
            stage="align",
            event_type="deliberation.agent_completed",
            actor=actor,
            payload={
                "stage": "align_deliberation",
                "round_index": round_index,
                **metric.model_dump(mode="json"),
                **extra_payload,
            },
        )
        return result, metric

    round_committed = False
    staged_summary_tmp: Path | None = None
    try:
        # ── Step 1: Captain Orchestration & Decomposition ──────────────────────────
        plan_schema = json.dumps(CaptainPlan.model_json_schema(), ensure_ascii=False)
        plan_prompt = (
            f"{shared_prefix}\n\n"
            "Step 1 (Decomposition): Frame the core problem, list 2-4 key tensions, and assign "
            "one crisp mandate each to `researcher`, `logician`, and `contrarian`.\n"
            f"Return ONLY JSON matching CaptainPlan:\n{plan_schema}"
        )
        plan, m_plan = _run_agent_turn(
            phase="decompose",
            role="captain",
            system_prompt=_CAPTAIN_DECOMPOSE_SYSTEM,
            user_prompt=plan_prompt,
            model_cls=CaptainPlan,
            disable_tools=True,
            summarize=lambda p: p.problem_framing,
            extra_completed_payload=_plan_theater_payload,
        )
        round_metrics.append(m_plan)

        mandate_by_role: dict[SpecialistRole, AgentMandate] = {
            m.role: m for m in plan.mandates
        }

        # ── Step 2: Parallel Specialized Investigation (shared R0 prefix) ──────────
        report_schema = json.dumps(SpecialistReport.model_json_schema(), ensure_ascii=False)

        def _run_specialist(role: SpecialistRole) -> tuple[SpecialistReport, AgentTurnMetric]:
            mandate = mandate_by_role.get(role)
            focus_text = "; ".join(mandate.focus_questions) if mandate else "(cover core risks)"
            mission_text = (
                f"Captain's problem framing: {plan.problem_framing}\n"
                f"Key tensions: {'; '.join(plan.key_tensions) or '(none)'}\n"
                f"Your mandate: {mandate.mission if mandate else _SPECIALIST_SYSTEMS[role]}\n"
                f"Focus questions: {focus_text}"
            )
            user_prompt = (
                f"{shared_prefix}\n\n"
                f"=== STEP 2 MANDATE ({role.upper()}) ===\n{mission_text}\n\n"
                f"Return ONLY JSON matching SpecialistReport (set role='{role}'):\n{report_schema}"
            )
            report, metric = _run_agent_turn(
                phase="investigate",
                role=role,
                system_prompt=_SPECIALIST_SYSTEMS[role],
                user_prompt=user_prompt,
                model_cls=SpecialistReport,
                disable_tools=(role != "researcher" or not is_brownfield),
                summarize=lambda r: r.headline,
                extra_completed_payload=lambda r: _report_theater_payload(role, r),
            )
            if report.role != role:
                report = report.model_copy(update={"role": role})
            return report, metric

        step2_results = _run_parallel_with_deadline(_run_specialist, _SPECIALIST_ROLES)

        reports = [item[0] for item in step2_results]
        round_metrics.extend(item[1] for item in step2_results)

        # ── Step 3: Real Peer-Review & Internal Debate (parallel cross-exam) ───────
        reports_bundle = json.dumps(
            [r.model_dump(mode="json") for r in reports], ensure_ascii=False, indent=2
        )
        debate_schema = json.dumps(_PeerReviewOutput.model_json_schema(), ensure_ascii=False)

        def _run_peer_review(
            role: SpecialistRole,
        ) -> tuple[list[PeerDebateMessage], AgentTurnMetric]:
            sys_prompt = _DEBATE_SYSTEM_TEMPLATE.format(
                role=role, role_label=_ROLE_LABELS[role]
            )
            user_prompt = (
                f"{shared_prefix}\n\n"
                f"=== ALL STEP-2 SPECIALIST REPORTS ===\n{reports_bundle}\n\n"
                f"You are `{role}` ({_ROLE_LABELS[role]}). Cross-examine your peers' reports "
                f"above. Emit 1-3 concrete PeerDebateMessage items (set from_role='{role}', "
                "target peers).\n"
                f"Return ONLY JSON matching _PeerReviewOutput:\n{debate_schema}"
            )
            out, metric = _run_agent_turn(
                phase="debate",
                role=role,
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                model_cls=_PeerReviewOutput,
                disable_tools=True,
                summarize=lambda o: (
                    o.messages[0].claim
                    if o.messages
                    else f"{_ROLE_LABELS[role]} 完成同伴互审"
                ),
                extra_completed_payload=lambda o: _debate_theater_payload(
                    role, o.messages
                ),
            )
            cleaned_msgs = [
                msg.model_copy(update={"from_role": role}) for msg in out.messages
            ]
            return cleaned_msgs, metric

        step3_results = _run_parallel_with_deadline(_run_peer_review, _SPECIALIST_ROLES)

        debate_messages = [msg for msgs, _ in step3_results for msg in msgs]
        round_metrics.extend(item[1] for item in step3_results)

        # ── Step 4: Captain Unified Synthesis → ONE Clean GoalSpec ─────────────────
        debate_bundle = json.dumps(
            [m.model_dump(mode="json") for m in debate_messages], ensure_ascii=False, indent=2
        )
        prior_unresolved_forks = (
            [
                fork
                for fork in previous_round.pending_decisions
                if not (fork.chosen_answer or "").strip()
                and not (fork.chosen_option_id or "").strip()
            ]
            if previous_round is not None
            else []
        )
        prior_unresolved_block = (
            "=== PRIOR ROUND PENDING DECISIONS TO RECONCILE ===\n"
            + "\n".join(_format_fork_reconciliation_line(fork) for fork in prior_unresolved_forks)
            + "\nAudit EVERY item above against the user's follow-up and your updated `spec`. "
            "For any item answered, overridden, or whose premise is invalidated by the updated "
            "`spec` (e.g. switching from no-login to login-required), emit a matching entry in "
            "`resolved_decisions` with concise `resolution` and `rationale`. Only keep genuinely "
            "unresolved product/architecture trade-offs in `pending_decisions`.\n\n"
            if prior_unresolved_forks and follow_up.strip()
            else ""
        )
        synth_schema = json.dumps(_CaptainSynthesisOutput.model_json_schema(), ensure_ascii=False)
        synth_prompt = (
            f"{shared_prefix}\n\n"
            f"=== STEP 1 CAPTAIN PLAN ===\n{plan.model_dump_json(indent=2)}\n\n"
            f"=== STEP 2 SPECIALIST REPORTS ===\n{reports_bundle}\n\n"
            f"=== STEP 3 PEER-REVIEW DEBATE MESSAGES ===\n{debate_bundle}\n\n"
            f"{prior_unresolved_block}"
            "Synthesize ONE cohesive provisional GoalSpec (`spec`) plus crisp `executive_summary` "
            "(2-4 sentences), `resolved_conflicts` (2-4 objective engineering invariants), "
            "`pending_decisions` (1-3 subjective product/UX/scope trade-offs for the human to "
            "rule on, each with 2-3 clickable options and `supported_by`), and `adopted_insights` "
            "(3-5 items). Keep `spec` tight and MVP-focused (4-7 focused requirements, 1-2 "
            f"concise `ears_criteria` each). Preserve `spec_id` as '{spec.spec_id}'. Populate "
            "`deliverable_kind`, `observable_surfaces`, `actors`, `test_seams`, and concise "
            "`ears_criteria` on every requirement. Set `spec.open_ambiguities: []` and "
            "`spec.minority_notes: []`.\n"
            f"Return ONLY JSON matching _CaptainSynthesisOutput:\n{synth_schema}"
        )

        exhausted_violations: list[str] = []

        def _validate_synth(candidate: _CaptainSynthesisOutput) -> list[str]:
            if not strict_canonical:
                return []
            return list(validate_goal_spec(candidate.spec))

        def _record_synth_exhausted(
            candidate: _CaptainSynthesisOutput, violations: list[str]
        ) -> _CaptainSynthesisOutput:
            exhausted_violations[:] = list(violations)
            return candidate

        synth, m_synth = _run_agent_turn(
            phase="synthesize",
            role="captain",
            system_prompt=_CAPTAIN_SYNTHESIS_SYSTEM,
            user_prompt=synth_prompt,
            model_cls=_CaptainSynthesisOutput,
            disable_tools=True,
            summarize=lambda s: s.executive_summary,
            extra_completed_payload=_synthesis_theater_payload,
            validator=_validate_synth if strict_canonical else None,
            max_validation_retries=1 if strict_canonical else 0,
            on_validation_exhausted=_record_synth_exhausted if strict_canonical else None,
        )
        round_metrics.append(m_synth)

        expected_rev = _assert_run_writable_and_fresh(
            store,
            run_id,
            expected_spec=spec,
            initial_rev_seq=initial_rev_seq,
            action="four_agent_deliberation",
        )
        if exhausted_violations:
            store.append_event(
                run_id=run_id,
                stage="align",
                event_type="spec.validation_failed",
                actor="align:captain",
                payload={
                    "violations": list(exhausted_violations),
                    "spec_hash": spec.content_hash,
                },
                expected_state_revision=expected_rev,
            )
            raise ValueError(
                "GoalSpec four-agent synthesis failed validation: "
                + "; ".join(exhausted_violations)
            )

        is_seed = (
            spec.status == SpecStatus.DRAFT
            and len(spec.requirements) == 1
            and spec.requirements[0].id == "R0"
        )
        next_version = 1 if (round_index == 0 and is_seed) else spec.version + 1
        locked_align_ids = {
            item.id.upper()
            for item in spec.open_ambiguities
            if (item.answer or "").strip() and not item.id.upper().startswith("HD-")
        }
        prior_decision_ids = {
            fork.decision_id.upper()
            for rnd in prev_rounds
            for fork in rnd.pending_decisions
        }
        prior_conflict_ids = {
            cf.conflict_id.upper()
            for rnd in prev_rounds
            for cf in rnd.resolved_conflicts
        }
        reconciled_prev_rounds = list(prev_rounds)
        reconciled_conflicts: list[ResolvedConflict] = []
        reconciled_decision_ids: set[str] = set()
        reconciled_topic_norms: set[str] = set()
        if previous_round is not None and prior_unresolved_forks and follow_up.strip():
            captain_resolved_map = {
                item.decision_id.strip(): item
                for item in synth.resolved_decisions
                if item.decision_id.strip()
            }
            reconciled_decision_ids.update(k.upper() for k in captain_resolved_map)
            archived_prev_decisions: list[HumanDecisionFork] = []
            for fork in previous_round.pending_decisions:
                if (fork.chosen_answer or "").strip() or (fork.chosen_option_id or "").strip():
                    archived_prev_decisions.append(fork)
                    continue
                cap_item = captain_resolved_map.get(fork.decision_id)
                premise_rat = _premise_invalidated_rationale(
                    follow_up.strip(), fork, synth.spec
                )
                if cap_item is not None:
                    res_text = cap_item.resolution.strip() or follow_up.strip()
                    rat_text = (
                        cap_item.rationale.strip()
                        or f"人工追问已消解原分歧 {fork.decision_id}"
                    )
                elif premise_rat is not None:
                    res_text = follow_up.strip() or premise_rat
                    rat_text = f"{premise_rat}（原分歧 {fork.decision_id}）"
                elif _note_addresses_fork(follow_up.strip(), fork):
                    res_text = follow_up.strip()
                    rat_text = f"人工追问已覆盖原分歧 {fork.decision_id}"
                else:
                    archived_prev_decisions.append(fork)
                    continue
                reconciled_decision_ids.add(fork.decision_id.strip().upper())
                topic_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", fork.topic).lower()
                if topic_norm:
                    reconciled_topic_norms.add(topic_norm)
                archived_prev_decisions.append(
                    fork.model_copy(
                        update={"chosen_option_id": "custom", "chosen_answer": res_text}
                    )
                )
                reconciled_conflicts.append(
                    ResolvedConflict(
                        conflict_id="RC-NEW",
                        topic=fork.topic,
                        parties=list(fork.parties),
                        resolution=res_text,
                        rationale=rat_text,
                        overridden_by_human=True,
                    )
                )
            reconciled_prev_rounds[-1] = previous_round.model_copy(
                update={"pending_decisions": archived_prev_decisions}
            )

        filtered_pending_decisions: list[HumanDecisionFork] = []
        clean_followup = follow_up.strip()
        for cand in synth.pending_decisions:
            cand_id = cand.decision_id.strip().upper()
            cand_topic_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", cand.topic).lower()
            if cand_id and cand_id in reconciled_decision_ids:
                continue
            if cand_topic_norm and cand_topic_norm in reconciled_topic_norms:
                continue
            if clean_followup and (
                _premise_invalidated_rationale(clean_followup, cand, synth.spec) is not None
            ):
                continue
            filtered_pending_decisions.append(cand)

        norm_decisions = _normalize_decision_forks(
            filtered_pending_decisions, locked_ids=locked_align_ids | prior_decision_ids
        )
        norm_conflicts = _normalize_resolved_conflicts(
            [*synth.resolved_conflicts, *reconciled_conflicts],
            existing_ids=prior_conflict_ids,
        )
        merged_ambiguities = _merge_ambiguities(spec.open_ambiguities, norm_decisions)
        final_spec = synth.spec.model_copy(
            update={
                "spec_id": spec.spec_id,
                "version": next_version,
                "status": SpecStatus.AWAITING_HUMAN,
                "open_ambiguities": merged_ambiguities,
                "minority_notes": [],
            }
        )

        completed_round = FourAgentRound(
            round_index=round_index,
            trigger=trigger,
            user_followup=follow_up.strip(),
            shared_prefix_chars=len(shared_prefix),
            plan=plan,
            reports=reports,
            debate_messages=debate_messages,
            executive_summary=synth.executive_summary,
            resolved_conflicts=norm_conflicts,
            pending_decisions=norm_decisions,
            adopted_insights=synth.adopted_insights,
            spec_version=final_spec.version,
        )
        session = FourAgentDeliberation(
            active_phase="ready",
            rounds=[*reconciled_prev_rounds, completed_round],
            agent_runs=[*prev_metrics, *round_metrics],
        )
        summary = DeliberationSummary(
            stage="align_deliberation",
            choices=[],
            code_conflicts=[],
            blocking_notes=[],
            merged_notes=[],
            suppressed_duplicates=0,
            four_agent=session,
        )

        summary_target = (
            trace_dir / run_id / "deliberation-align.json" if trace_dir is not None else None
        )
        if summary_target is not None:
            staged_summary_tmp = _stage_atomic_json(
                summary_target, summary.model_dump(mode="json")
            )

        saved_rev = store.save_spec(
            run_id,
            final_spec,
            actor="align:captain",
            expected_revision=expected_rev,
            extra_events=[
                (
                    "align",
                    "spec.aligned",
                    {
                        "spec_id": final_spec.spec_id,
                        "version": final_spec.version,
                        "spec_hash": final_spec.content_hash,
                    },
                ),
                (
                    "align",
                    "deliberation.round_completed",
                    {
                        "stage": "align_deliberation",
                        "round_index": round_index,
                        "trigger": trigger,
                        "mode": "four_agent",
                        "spec_version": final_spec.version,
                        "debate_message_count": len(debate_messages),
                        "resolved_conflict_count": len(norm_conflicts),
                        "nyx_context_injected": nyx_context_injected,
                        "nyx_context_chars": nyx_context_chars,
                        "nyx_lesson_ids": nyx_lesson_ids,
                    },
                ),
            ],
        )
        round_committed = True
        if staged_summary_tmp is not None and summary_target is not None:
            os.replace(staged_summary_tmp, summary_target)
            staged_summary_tmp = None
        store.set_run_status(
            run_id,
            RunStatus.AWAITING_HUMAN,
            expected_revision=saved_rev,
            actor="align:captain",
            stage="align",
            detail={
                "spec_hash": final_spec.content_hash,
                "blockers": final_spec.unresolved_blockers(),
            },
        )

        return final_spec, summary
    except Exception as exc:
        if staged_summary_tmp is not None:
            staged_summary_tmp.unlink(missing_ok=True)
        if not round_committed:
            with suppress(Exception):
                store.append_event(
                    run_id=run_id,
                    stage="align",
                    event_type="deliberation.round_failed",
                    actor="align:captain",
                    payload={
                        "stage": "align_deliberation",
                        "round_index": round_index,
                        "trigger": trigger,
                        "mode": "four_agent",
                        "error": str(exc)[:240],
                    },
                )
        raise


@dataclass(frozen=True)
class PreparedFourAgentRuling:
    """Validated human ruling/override state computed strictly before mutating run status."""

    latest_round: FourAgentRound
    updated_decisions: list[HumanDecisionFork]
    updated_conflicts: list[ResolvedConflict]
    historical_ruling_lines: list[str]
    ruling_lines: list[str]
    overridden_conflict_ids: frozenset[str] = field(default_factory=frozenset)
    ruled_decision_ids: frozenset[str] = field(default_factory=frozenset)
    extra_note: str = ""
    resolve_unselected_with_note: bool = False
    accept_risk: bool = False
    accept_risk_reason: str = ""


_CUSTOM_RULING_PREFIX = "custom:"
_ACCEPT_RISK_PREFIX = "accept_risk:"
_NOTE_STOP_CHARS = frozenset(
    "，。！？、；：（）()[]【】《》“”\"'‘’,.!?;:/\\|-_ \t\r\n的是否在时与和或中了要可以允许"
)


def _extract_custom_ruling(raw_val: str) -> tuple[str | None, str]:
    """Parse an explicit custom:<text>, accept_risk:<reason>, or plain-text decision answer."""
    cleaned = raw_val.strip()
    lowered = cleaned.lower()
    if lowered.startswith(_CUSTOM_RULING_PREFIX):
        custom_text = cleaned[len(_CUSTOM_RULING_PREFIX) :].strip()
        if not custom_text:
            raise ValueError("Custom fork ruling text after 'custom:' must be non-empty")
        return "custom", custom_text
    if lowered == "accept_risk":
        return "accept_risk", "[accept_risk] 人工带风险放行"
    if lowered.startswith(_ACCEPT_RISK_PREFIX):
        risk_text = cleaned[len(_ACCEPT_RISK_PREFIX) :].strip()
        if not risk_text:
            raise ValueError("accept_risk ruling text after 'accept_risk:' must be non-empty")
        return "accept_risk", f"[accept_risk] {risk_text}"
    return None, cleaned


_NO_LOGIN_PREMISE_RE = re.compile(
    r"(无登录|免登录|不登录|无需登录|未登录|匿名|游客|访客|no[\s_-]?login|without[\s_-]?login|anonymous|guest)",
    re.IGNORECASE,
)
_LOGIN_REQUIRED_RE = re.compile(
    r"(先登录|登录后|必须登录|需要登录|仅登录|账号登录|用户登录|注册登录|注册并登录|登录用户名|登录账号|"
    r"login[\s_-]?required|must[\s_-]?log[\s_-]?in|sign[\s_-]?in[\s_-]?before|authenticated[\s_-]?users?|"
    r"require[\s_-]?auth)",
    re.IGNORECASE,
)
_PREMISE_NEGATION_RE = re.compile(
    r"(不需要|不要|无需|取消|去掉|移除|不做|砍掉|禁用|关闭|改为单人|改为纯本地|改为本地|不提供|不引入|"
    r"no[\s_-]?need|don['’]?t[\s_-]?need|without\b|remove\b|drop\b|disable\b|skip\b|no[\s_-]?longer|"
    r"not[\s_-]?needed|out[\s_-]?of[\s_-]?scope)",
    re.IGNORECASE,
)


def _format_fork_reconciliation_line(fork: HumanDecisionFork) -> str:
    opts = " / ".join(opt.label.strip() for opt in fork.options if opt.label.strip())
    why = fork.why_human_must_decide.strip()
    parts = [f"- [{fork.decision_id}] {fork.topic.strip()}"]
    if why:
        parts.append(f"影响：{why}")
    if opts:
        parts.append(f"原选项：{opts}")
    return " | ".join(parts)


def _informative_cjk_bigrams(text: str) -> set[str]:
    cleaned = "".join(
        ch for ch in text if "\u3400" <= ch <= "\u9fff" and ch not in _NOTE_STOP_CHARS
    )
    if len(cleaned) < 2:
        return set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def _informative_ascii_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]{3,}", text.lower())
        if tok not in {"the", "and", "for", "with", "from", "this", "that"}
    }


def _premise_invalidated_rationale(
    extra_note: str,
    fork: HumanDecisionFork,
    new_spec: GoalSpec | None,
) -> str | None:
    """Deterministically detect when a note or resynthesized GoalSpec invalidates a fork premise."""
    fork_text = " ".join(
        part
        for part in (
            fork.topic,
            fork.why_human_must_decide,
            *(opt.label for opt in fork.options),
            *(opt.summary for opt in fork.options),
        )
        if part
    )
    note_clean = extra_note.strip()
    spec_clauses: list[str] = []
    out_of_scope_clauses: list[str] = []
    if new_spec is not None:
        spec_clauses.extend(
            [
                new_spec.goal,
                *new_spec.constraints,
                *new_spec.assumptions,
                *(req.description for req in new_spec.requirements),
                *(ac for req in new_spec.requirements for ac in req.acceptance_criteria),
                *(
                    f"{ec.condition} {ec.outcome}"
                    for req in new_spec.requirements
                    for ec in req.ears_criteria
                ),
            ]
        )
        out_of_scope_clauses.extend(new_spec.out_of_scope)
    combined_new = "\n".join(part for part in (note_clean, *spec_clauses) if part)

    if _NO_LOGIN_PREMISE_RE.search(fork_text) and _LOGIN_REQUIRED_RE.search(combined_new):
        note_requests_login = bool(_LOGIN_REQUIRED_RE.search(note_clean))
        oos_forbids_anon = any(
            _NO_LOGIN_PREMISE_RE.search(clause) for clause in out_of_scope_clauses
        )
        if note_requests_login or oos_forbids_anon or not _NO_LOGIN_PREMISE_RE.search(
            "\n".join(spec_clauses)
        ):
            return "新规格已改为先登录后使用，原分歧依赖的无登录/匿名前提已失效"

    if out_of_scope_clauses and fork.topic.strip():
        topic_bigrams = _informative_cjk_bigrams(fork.topic)
        topic_ascii = _informative_ascii_tokens(fork.topic)
        for oos in out_of_scope_clauses:
            oos_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", oos).lower()
            cjk_hits = sum(1 for bg in topic_bigrams if bg in oos_norm)
            ascii_hits = sum(1 for tok in topic_ascii if tok in oos.lower())
            if (len(topic_bigrams) >= 2 and cjk_hits >= 2) or (
                len(topic_ascii) >= 2 and ascii_hits >= 2
            ):
                return f"新规格已将该能力移出范围（{oos.strip()}），原分歧前提已失效"

    if note_clean and _PREMISE_NEGATION_RE.search(note_clean) and _note_addresses_fork(
        note_clean, fork
    ):
        return f"人工自由修订已取消或推翻原分歧前提（{fork.decision_id}）"
    return None


def _note_addresses_fork(extra_note: str, fork: HumanDecisionFork) -> bool:
    """Deterministically detect when a user's follow-up note explicitly addresses a prior fork."""
    note_clean = extra_note.strip()
    if not note_clean:
        return False
    note_lower = note_clean.lower()
    if fork.decision_id.strip().lower() in note_lower:
        return True
    topic = fork.topic.strip()
    if not topic:
        return False
    topic_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", topic).lower()
    note_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", note_clean).lower()
    if len(topic_norm) >= 6 and topic_norm in note_norm:
        return True
    fork_surface = " ".join(
        part
        for part in (
            topic,
            fork.why_human_must_decide,
            *(opt.label for opt in fork.options),
        )
        if part
    )
    # Check meaningful ASCII word overlap (len >= 3)
    ascii_tokens = _informative_ascii_tokens(fork_surface)
    if ascii_tokens:
        ascii_hits = sum(1 for tok in ascii_tokens if tok in note_lower)
        if ascii_hits >= min(2, len(ascii_tokens)):
            return True
    # Check CJK bigram overlap on informative characters from topic (and option labels)
    topic_bigrams = _informative_cjk_bigrams(topic)
    if len(topic_bigrams) >= 3:
        hits = sum(1 for bg in topic_bigrams if bg in note_norm)
        if hits >= 2 or (hits / len(topic_bigrams) >= 0.35):
            return True
    surface_bigrams = _informative_cjk_bigrams(fork_surface)
    if len(surface_bigrams) >= 4:
        surface_hits = sum(1 for bg in surface_bigrams if bg in note_norm)
        if surface_hits >= 3:
            return True
    return False


def is_four_agent_fast_ruling_payload(
    *,
    latest_round: FourAgentRound | None,
    target_id: str | None,
    message: str,
) -> bool:
    """Return True when an ask_and_repair payload targets a fast 1-turn human ruling/override."""
    if latest_round is None:
        return False
    tid_clean = (target_id or "").strip()
    latest_decision_ids = {fork.decision_id for fork in latest_round.pending_decisions}
    latest_conflict_ids = {cf.conflict_id for cf in latest_round.resolved_conflicts}
    cleaned = message.strip()
    has_ruling_json = False
    if cleaned.startswith("{"):
        with suppress(json.JSONDecodeError):
            raw_obj = json.loads(cleaned)
            if isinstance(raw_obj, dict) and any(
                k in raw_obj for k in ("rulings", "conflict_id", "overrides", "accept_risk")
            ):
                has_ruling_json = True
    return (
        tid_clean == "human_rulings"
        or tid_clean in latest_decision_ids
        or tid_clean in latest_conflict_ids
        or tid_clean.upper().startswith(("HD-", "RC-", "CF-"))
        or has_ruling_json
    )


def _parse_ruling_payload(
    *,
    target_id: str | None,
    message: str,
    known_conflict_ids: set[str] | None = None,
    known_decision_ids: set[str] | None = None,
) -> tuple[
    dict[str, tuple[str | None, str]],
    dict[str, str],
    str,
    int | None,
    str | None,
    bool,
    bool,
    str,
]:
    """Parse human decision rulings, overrides, accept_risk, and round/spec_hash bindings."""
    fork_rulings: dict[str, tuple[str | None, str]] = {}
    conflict_overrides: dict[str, str] = {}
    extra_note = ""
    expected_round_index: int | None = None
    expected_spec_hash: str | None = None
    resolve_unselected_with_note = False
    accept_risk = False
    accept_risk_reason = ""
    raw = message.strip()
    parsed: Any = None
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None

    cids = known_conflict_ids or set()
    dids = known_decision_ids or set()

    if isinstance(parsed, dict):
        if "round_index" in parsed and parsed["round_index"] is not None:
            raw_round_idx = parsed["round_index"]
            if not isinstance(raw_round_idx, int) or isinstance(raw_round_idx, bool):
                raise ValueError("Ruling 'round_index' must be an integer")
            expected_round_index = raw_round_idx
        if "spec_hash" in parsed and parsed["spec_hash"] is not None:
            raw_spec_hash = parsed["spec_hash"]
            if not isinstance(raw_spec_hash, str) or not raw_spec_hash.strip():
                raise ValueError("Ruling 'spec_hash' must be a non-empty string")
            expected_spec_hash = raw_spec_hash.strip()
        if (
            "resolve_unselected_with_note" in parsed
            and parsed["resolve_unselected_with_note"] is not None
        ):
            raw_flag = parsed["resolve_unselected_with_note"]
            if not isinstance(raw_flag, bool):
                raise ValueError("Ruling 'resolve_unselected_with_note' must be a boolean")
            resolve_unselected_with_note = raw_flag
        if "accept_risk" in parsed and parsed["accept_risk"] is not None:
            raw_ar = parsed["accept_risk"]
            if not isinstance(raw_ar, bool):
                raise ValueError("Ruling 'accept_risk' must be a boolean")
            accept_risk = raw_ar
        if "reason" in parsed and parsed["reason"] is not None:
            raw_reason = parsed["reason"]
            if not isinstance(raw_reason, str):
                raise ValueError("Ruling 'reason' must be a string")
            accept_risk_reason = raw_reason.strip()
        if "rulings" in parsed and parsed["rulings"] is not None:
            raw_rulings = parsed["rulings"]
            if not isinstance(raw_rulings, dict):
                raise ValueError("Ruling payload 'rulings' must be a JSON object")
            for did, item in raw_rulings.items():
                if not isinstance(did, str) or not did.strip():
                    raise ValueError("Ruling decision_id must be a non-empty string")
                key = did.strip()
                if isinstance(item, dict):
                    raw_ans = item.get("answer")
                    if not isinstance(raw_ans, str) or not raw_ans.strip():
                        raise ValueError(f"Ruling answer for '{key}' must be a non-empty string")
                    raw_oid = item.get("option_id")
                    if raw_oid is not None and not isinstance(raw_oid, str):
                        raise ValueError(f"Ruling option_id for '{key}' must be a string or null")
                    oid = raw_oid.strip() or None if isinstance(raw_oid, str) else None
                    parsed_oid, parsed_ans = _extract_custom_ruling(raw_ans)
                    fork_rulings[key] = (oid or parsed_oid, parsed_ans)
                elif isinstance(item, str) and item.strip():
                    fork_rulings[key] = _extract_custom_ruling(item)
                else:
                    raise ValueError(f"Ruling value for '{key}' must be a non-empty string")
        if "conflict_id" in parsed or "override" in parsed:
            raw_cid = parsed.get("conflict_id")
            raw_ov = parsed.get("override")
            if (
                not isinstance(raw_cid, str)
                or not raw_cid.strip()
                or not isinstance(raw_ov, str)
                or not raw_ov.strip()
            ):
                raise ValueError("conflict_id and override must be non-empty strings")
            conflict_overrides[raw_cid.strip()] = raw_ov.strip()
        if "overrides" in parsed and parsed["overrides"] is not None:
            raw_overrides = parsed["overrides"]
            if not isinstance(raw_overrides, dict):
                raise ValueError("Conflict 'overrides' must be a JSON object")
            for cid_key, val in raw_overrides.items():
                if (
                    not isinstance(cid_key, str)
                    or not cid_key.strip()
                    or not isinstance(val, str)
                    or not val.strip()
                ):
                    raise ValueError(
                        "Conflict override keys and values must be non-empty strings"
                    )
                conflict_overrides[cid_key.strip()] = val.strip()
        if "note" in parsed and parsed["note"] is not None:
            raw_note = parsed["note"]
            if not isinstance(raw_note, str):
                raise ValueError("Ruling 'note' must be a string")
            extra_note = raw_note.strip()
    elif target_id and target_id.strip():
        if not raw:
            raise ValueError("Human ruling message must be a non-empty string")
        tid = target_id.strip()
        if tid in cids or (tid not in dids and tid.upper().startswith(("RC-", "CF-"))):
            conflict_overrides[tid] = raw
        elif tid != "human_rulings":
            fork_rulings[tid] = _extract_custom_ruling(raw)
        elif raw.lower() == "accept_risk" or raw.lower().startswith(_ACCEPT_RISK_PREFIX):
            accept_risk = True
            _, accept_risk_reason = _extract_custom_ruling(raw)
        else:
            extra_note = raw
    else:
        extra_note = raw

    return (
        fork_rulings,
        conflict_overrides,
        extra_note,
        expected_round_index,
        expected_spec_hash,
        resolve_unselected_with_note,
        accept_risk,
        accept_risk_reason,
    )


def validate_four_agent_ruling_request(
    *,
    session: FourAgentDeliberation,
    spec: GoalSpec,
    target_id: str | None,
    message: str,
) -> PreparedFourAgentRuling:
    """Validate ruling targets, round/spec_hash bindings, and gather prior-round locked rulings."""
    if not session.rounds:
        raise ValueError("No existing 4-agent deliberation round to apply human rulings to")
    latest = session.rounds[-1]
    known_decision_ids = {fork.decision_id for fork in latest.pending_decisions}
    known_conflict_ids = {conflict.conflict_id for conflict in latest.resolved_conflicts}

    (
        fork_rulings,
        conflict_overrides,
        extra_note,
        expected_round_index,
        expected_spec_hash,
        resolve_unselected_with_note,
        accept_risk,
        accept_risk_reason,
    ) = _parse_ruling_payload(
        target_id=target_id,
        message=message,
        known_conflict_ids=known_conflict_ids,
        known_decision_ids=known_decision_ids,
    )

    if expected_round_index is not None and expected_round_index != latest.round_index:
        raise ValueError(
            f"Stale ruling round_index={expected_round_index}; "
            f"latest round is {latest.round_index}"
        )
    if expected_spec_hash is not None and expected_spec_hash != spec.content_hash:
        raise ValueError("Stale ruling spec_hash does not match current GoalSpec")

    unknown_decisions = sorted(set(fork_rulings) - known_decision_ids)
    unknown_conflicts = sorted(set(conflict_overrides) - known_conflict_ids)
    if unknown_decisions or unknown_conflicts:
        unknown_all = [*unknown_decisions, *unknown_conflicts]
        raise ValueError(
            f"Unknown or stale ruling target ID(s) for latest round {latest.round_index}: "
            f"{unknown_all}"
        )
    if not fork_rulings and not conflict_overrides and not extra_note and not accept_risk:
        raise ValueError("Human ruling payload matched no pending decision or conflict")

    historical_ruling_lines: list[str] = []
    for amb in spec.open_ambiguities:
        if (amb.answer or "").strip() and not amb.id.upper().startswith("HD-"):
            historical_ruling_lines.append(
                f"- [align/{amb.id}] {amb.question} => 已锁定对齐决策：{amb.answer}"
            )
    for prior_round in session.rounds[:-1]:
        for fork in prior_round.pending_decisions:
            if resolved_ans := resolve_decision_fork_answer(fork):
                historical_ruling_lines.append(
                    f"- [R{prior_round.round_index + 1}/{fork.decision_id}] "
                    f"{fork.topic} => 历史轮人工拍板（必须保留）：{resolved_ans}"
                )
        for conflict in prior_round.resolved_conflicts:
            if conflict.overridden_by_human:
                historical_ruling_lines.append(
                    f"- [R{prior_round.round_index + 1}/{conflict.conflict_id}] "
                    f"{conflict.topic} => 历史轮人工改判（必须保留）：{conflict.resolution}"
                )

    effective_risk_reason = accept_risk_reason or extra_note or "人工带风险放行（accept_risk）"
    updated_decisions: list[HumanDecisionFork] = []
    ruling_lines: list[str] = []
    ruled_ids: set[str] = set(fork_rulings.keys())
    for fork in latest.pending_decisions:
        if fork.decision_id in fork_rulings:
            chosen_oid, chosen_ans = fork_rulings[fork.decision_id]
            updated_fork = fork.model_copy(
                update={"chosen_option_id": chosen_oid, "chosen_answer": chosen_ans}
            )
            updated_decisions.append(updated_fork)
            ruling_lines.append(f"- [{fork.decision_id}] {fork.topic} => 人工拍板：{chosen_ans}")
        elif accept_risk and not is_decision_fork_resolved(fork):
            risk_ans = (
                effective_risk_reason
                if effective_risk_reason.startswith("[accept_risk]")
                else f"[accept_risk] {effective_risk_reason}"
            )
            updated_fork = fork.model_copy(
                update={"chosen_option_id": "accept_risk", "chosen_answer": risk_ans}
            )
            updated_decisions.append(updated_fork)
            ruled_ids.add(fork.decision_id)
            ruling_lines.append(f"- [{fork.decision_id}] {fork.topic} => 带风险放行：{risk_ans}")
        else:
            updated_decisions.append(fork)
            if resolved_ans := resolve_decision_fork_answer(fork):
                ruling_lines.append(
                    f"- [{fork.decision_id}] {fork.topic} => "
                    f"已拍板（必须保留）：{resolved_ans}"
                )

    updated_conflicts: list[ResolvedConflict] = []
    overridden_ids: set[str] = set()
    for conflict in latest.resolved_conflicts:
        if conflict.conflict_id in conflict_overrides:
            override_text = conflict_overrides[conflict.conflict_id]
            overridden_ids.add(conflict.conflict_id)
            orig_res = conflict.resolution.strip()
            fallback_resolution = (
                f"{orig_res}；人工改判调整：{override_text}" if orig_res else override_text
            )
            updated_conflicts.append(
                conflict.model_copy(
                    update={
                        "resolution": fallback_resolution,
                        "overridden_by_human": True,
                    }
                )
            )
            orig_rationale = conflict.rationale.strip()
            ruling_lines.append(
                f"- [{conflict.conflict_id}] {conflict.topic}\n"
                f"  * 原裁决：{orig_res}\n"
                f"  * 原依据：{orig_rationale}\n"
                "  * 人工改判指示（须融入原裁决，仅改写受影响部分、保留未受影响条款并更新依据）："
                f"{override_text}"
            )
        else:
            updated_conflicts.append(conflict)
            if conflict.overridden_by_human:
                ruling_lines.append(
                    f"- [{conflict.conflict_id}] {conflict.topic} => "
                    f"已人工改判（必须保留）：{conflict.resolution}"
                )

    if extra_note:
        ruling_lines.append(f"- [人工补充指示] {extra_note}")

    return PreparedFourAgentRuling(
        latest_round=latest,
        updated_decisions=updated_decisions,
        updated_conflicts=updated_conflicts,
        historical_ruling_lines=historical_ruling_lines,
        ruling_lines=ruling_lines,
        overridden_conflict_ids=frozenset(overridden_ids),
        ruled_decision_ids=frozenset(ruled_ids),
        extra_note=extra_note,
        resolve_unselected_with_note=resolve_unselected_with_note,
        accept_risk=accept_risk,
        accept_risk_reason=effective_risk_reason if accept_risk else "",
    )


def apply_four_agent_human_ruling(
    *,
    store: RunStore,
    run_id: str,
    workspace_root: Path,
    trace_dir: Path | None,
    resolve_role_driver: Callable[[FourAgentRole], tuple[AgentDriver, str | None]],
    raw_goal: str,
    spec: GoalSpec,
    existing_summary: DeliberationSummary,
    target_id: str | None,
    message: str,
    strict_canonical: bool = True,
    prepared: PreparedFourAgentRuling | None = None,
) -> tuple[GoalSpec, DeliberationSummary]:
    """Apply explicit human decisions/overrides to the latest 4-agent round in one fast turn."""
    if existing_summary.four_agent is None or not existing_summary.four_agent.rounds:
        raise ValueError("No existing 4-agent deliberation round to apply human rulings to")

    initial_rev_seq = latest_revision_event_seq(store.list_events(run_id))
    _assert_run_writable_and_fresh(
        store,
        run_id,
        expected_spec=spec,
        initial_rev_seq=initial_rev_seq,
        action="four_agent_human_ruling",
    )

    session = existing_summary.four_agent
    plan_ruling = prepared or validate_four_agent_ruling_request(
        session=session,
        spec=spec,
        target_id=target_id,
        message=message,
    )
    latest = plan_ruling.latest_round
    next_round_index = latest.round_index + 1
    updated_decisions = plan_ruling.updated_decisions
    updated_conflicts = plan_ruling.updated_conflicts

    lang_rule = target_language_directive(raw_goal, message)
    driver, driver_model = resolve_role_driver("captain")
    turn_id = new_id("fa_rul")
    started_at = _now_iso()
    t0 = time.monotonic()
    actor = f"align:captain:ruling:r{next_round_index}_{len(session.agent_runs)}"

    store.append_event(
        run_id=run_id,
        stage="align",
        event_type="deliberation.round_started",
        actor="align:captain",
        payload={
            "stage": "align_deliberation",
            "round_index": next_round_index,
            "trigger": "human_ruling",
            "mode": "four_agent",
        },
    )

    round_committed = False
    staged_summary_tmp: Path | None = None
    try:
        store.append_event(
            run_id=run_id,
            stage="align",
            event_type="deliberation.agent_started",
            actor=actor,
            payload={
                "stage": "align_deliberation",
                "round_index": next_round_index,
                "turn_id": turn_id,
                "phase": "synthesize",
                "role": "captain",
                "model": driver_model or driver.name,
                "started_at": started_at,
            },
        )

        ruling_schema = json.dumps(_CaptainRulingOutput.model_json_schema(), ensure_ascii=False)
        historical_block = (
            "=== HISTORICAL LOCKED ALIGNMENT & PRIOR-ROUND RULINGS (MUST PRESERVE) ===\n"
            + "\n".join(plan_ruling.historical_ruling_lines)
            + "\n\n"
            if plan_ruling.historical_ruling_lines
            else ""
        )
        unselected_forks = [
            fork
            for fork in updated_decisions
            if fork.decision_id not in plan_ruling.ruled_decision_ids
            and not is_decision_fork_resolved(fork)
        ]
        unselected_non_hd_ambiguities = [
            amb
            for amb in spec.open_ambiguities
            if amb.blocking
            and not (amb.answer or "").strip()
            and not amb.id.upper().startswith("HD-")
        ]
        reconciliation_lines = [
            *(_format_fork_reconciliation_line(fork) for fork in unselected_forks),
            *(
                f"- [{amb.id}] {amb.question}"
                + (f" | 默认：{amb.default_assumption}" if amb.default_assumption else "")
                for amb in unselected_non_hd_ambiguities
            ),
        ]
        unselected_block = (
            "=== RECONCILIATION CHECKLIST: PRIOR PENDING DECISIONS NOT EXPLICITLY CLICKED ===\n"
            + "\n".join(reconciliation_lines)
            + "\nAudit EVERY item above against the updated GoalSpec and human rulings/note. "
            "For EVERY item that is already answered, overridden, or whose premise is invalidated "
            "by the updated GoalSpec (e.g. changing from no-login to login-required makes a guest "
            "pen-name fork obsolete), you MUST emit a matching entry in `resolved_decisions` with "
            "concise `resolution` and `rationale` so it is cleared from pending forks.\n\n"
            if reconciliation_lines and plan_ruling.extra_note
            else ""
        )
        override_merge_note = (
            "For every overridden conflict ID "
            f"({', '.join(sorted(plan_ruling.overridden_conflict_ids))}), emit a matching item in "
            "`merged_conflicts` that weaves the human's adjustment into the original resolution "
            "while preserving unaffected clauses, and update `rationale` to match "
            "the merged ruling.\n"
            if plan_ruling.overridden_conflict_ids
            else ""
        )
        ruling_prompt = (
            f"Raw user goal:\n{raw_goal.strip()}\n\n"
            f"Current provisional GoalSpec (v{spec.version}):\n{spec.model_dump_json(indent=2)}\n\n"
            f"{historical_block}"
            "=== AUTHORITATIVE HUMAN RULINGS & OVERRIDES (CURRENT ROUND) ===\n"
            + "\n".join(plan_ruling.ruling_lines)
            + "\n\n"
            f"{unselected_block}"
            "Apply EVERY human ruling above verbatim into `spec` without dropping any "
            f"historical locked decision. Preserve `spec_id` as '{spec.spec_id}', keep 4-7 "
            "focused MVP requirements with concise testable `ears_criteria`, and set "
            "`spec.open_ambiguities: []` and `spec.minority_notes: []`.\n"
            f"{override_merge_note}"
            f"Return ONLY JSON matching _CaptainRulingOutput:\n{ruling_schema}"
        )

        usage_acc = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}

        def on_ev(event_type: str, ev: dict[str, Any]) -> None:
            _extract_usage_from_event(event_type, ev, usage_acc)

        exhausted_violations: list[str] = []

        def _validate_ruling(candidate: _CaptainRulingOutput) -> list[str]:
            if not strict_canonical:
                return []
            return list(validate_goal_spec(candidate.spec))

        def _record_ruling_exhausted(
            candidate: _CaptainRulingOutput, violations: list[str]
        ) -> _CaptainRulingOutput:
            exhausted_violations[:] = list(violations)
            return candidate

        trace_path = (
            trace_dir / run_id / f"four-agent-r{next_round_index}-ruling-{turn_id}.jsonl"
            if trace_dir is not None
            else None
        )
        if trace_path is not None:
            trace_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            ruling_out = run_structured_turn(
                driver=driver,
                driver_model=driver_model,
                store=store,
                run_id=run_id,
                workspace_root=workspace_root,
                actor=actor,
                system_prompt=f"{_CAPTAIN_RULING_SYSTEM}\n\n{lang_rule}",
                user_prompt=ruling_prompt,
                model_cls=_CaptainRulingOutput,
                trace_path=trace_path,
                max_steps=3,
                disable_tools=True,
                max_parse_retries=2,
                max_validation_retries=1 if strict_canonical else 0,
                validator=_validate_ruling if strict_canonical else None,
                on_validation_exhausted=_record_ruling_exhausted if strict_canonical else None,
                on_event=on_ev,
            )
        except Exception as exc:
            duration_ms = int((time.monotonic() - t0) * 1000)
            store.append_event(
                run_id=run_id,
                stage="align",
                event_type="deliberation.agent_completed",
                actor=actor,
                payload={
                    "stage": "align_deliberation",
                    "round_index": next_round_index,
                    "turn_id": turn_id,
                    "phase": "synthesize",
                    "role": "captain",
                    "status": "failed",
                    "model": driver_model or driver.name,
                    "summary": str(exc)[:200],
                    "duration_ms": duration_ms,
                    "started_at": started_at,
                    "completed_at": _now_iso(),
                    **usage_acc,
                },
            )
            raise

        duration_ms = int((time.monotonic() - t0) * 1000)
        metric = AgentTurnMetric(
            turn_id=turn_id,
            phase="synthesize",
            role="captain",
            status="completed",
            model=driver_model or driver.name,
            summary=ruling_out.executive_summary[:240],
            input_tokens=usage_acc["input_tokens"],
            output_tokens=usage_acc["output_tokens"],
            cached_tokens=usage_acc["cached_tokens"],
            duration_ms=duration_ms,
            started_at=started_at,
            completed_at=_now_iso(),
        )
        store.append_event(
            run_id=run_id,
            stage="align",
            event_type="deliberation.agent_completed",
            actor=actor,
            payload={
                "stage": "align_deliberation",
                "round_index": next_round_index,
                **metric.model_dump(mode="json"),
                **_ruling_theater_payload(ruling_out),
            },
        )

        expected_rev = _assert_run_writable_and_fresh(
            store,
            run_id,
            expected_spec=spec,
            initial_rev_seq=initial_rev_seq,
            action="four_agent_human_ruling",
        )
        if exhausted_violations:
            store.append_event(
                run_id=run_id,
                stage="align",
                event_type="spec.validation_failed",
                actor="align:captain",
                payload={
                    "violations": list(exhausted_violations),
                    "spec_hash": spec.content_hash,
                },
                expected_state_revision=expected_rev,
            )
            raise ValueError(
                "GoalSpec human ruling failed validation: " + "; ".join(exhausted_violations)
            )

        merged_by_id = {
            item.conflict_id.strip(): item
            for item in ruling_out.merged_conflicts
            if item.conflict_id.strip() in plan_ruling.overridden_conflict_ids
        }
        final_conflicts: list[ResolvedConflict] = []
        for cf in updated_conflicts:
            merged_item = merged_by_id.get(cf.conflict_id)
            if merged_item is not None:
                update_fields: dict[str, Any] = {
                    "overridden_by_human": True,
                }
                merged_resolution = merged_item.resolution.strip()
                if merged_resolution:
                    update_fields["resolution"] = merged_resolution
                merged_rationale = merged_item.rationale.strip()
                if merged_rationale:
                    update_fields["rationale"] = merged_rationale
                final_conflicts.append(cf.model_copy(update=update_fields))
            else:
                final_conflicts.append(cf)

        captain_resolved_decisions = {
            item.decision_id.strip(): item
            for item in ruling_out.resolved_decisions
            if item.decision_id.strip()
        }
        existing_rc_ids: set[str] = {
            cf.conflict_id
            for prior in session.rounds
            for cf in prior.resolved_conflicts
        }
        existing_rc_ids.update(cf.conflict_id for cf in final_conflicts)
        all_historical_hd_ids: set[str] = {
            fork.decision_id
            for prior in session.rounds
            for fork in prior.pending_decisions
        }
        all_historical_hd_ids.update(fork.decision_id for fork in updated_decisions)

        newly_resolved_from_forks: list[ResolvedConflict] = []
        remaining_pending: list[HumanDecisionFork] = []
        archived_decisions: list[HumanDecisionFork] = []
        reconciled_topic_norms: set[str] = set()
        for fork in updated_decisions:
            explicit_ans = resolve_decision_fork_answer(fork) or ""
            captain_res = captain_resolved_decisions.get(fork.decision_id)
            if (
                fork.decision_id in plan_ruling.ruled_decision_ids
                or is_decision_fork_resolved(fork)
            ):
                resolution_text = explicit_ans or (
                    captain_res.resolution.strip() if captain_res is not None else ""
                )
                is_risk_accepted = fork.chosen_option_id == "accept_risk"
                rationale_text = (
                    f"人工带风险放行（accept_risk，原分歧 {fork.decision_id}）"
                    if is_risk_accepted
                    else (
                        captain_res.rationale.strip()
                        if captain_res is not None and captain_res.rationale.strip()
                        else f"人工拍板（原分歧 {fork.decision_id}）"
                    )
                )
                newly_resolved_from_forks.append(
                    ResolvedConflict(
                        conflict_id="RC-NEW",
                        topic=fork.topic,
                        parties=list(fork.parties),
                        resolution=resolution_text or "已按人工拍板落实",
                        rationale=rationale_text,
                        overridden_by_human=True,
                    )
                )
                topic_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", fork.topic).lower()
                if topic_norm:
                    reconciled_topic_norms.add(topic_norm)
                archived_decisions.append(
                    fork
                    if (fork.chosen_answer or "").strip()
                    else fork.model_copy(
                        update={"chosen_answer": resolution_text or "已按人工拍板落实"}
                    )
                )
            elif plan_ruling.extra_note and captain_res is not None:
                res_text = (
                    captain_res.resolution.strip()
                    or plan_ruling.extra_note
                    or "已由最新规格与人工修订消解"
                )
                rat_text = (
                    captain_res.rationale.strip()
                    or f"人工修订已消解原分歧 {fork.decision_id}"
                )
                newly_resolved_from_forks.append(
                    ResolvedConflict(
                        conflict_id="RC-NEW",
                        topic=fork.topic,
                        parties=list(fork.parties),
                        resolution=res_text,
                        rationale=rat_text,
                        overridden_by_human=True,
                    )
                )
                topic_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", fork.topic).lower()
                if topic_norm:
                    reconciled_topic_norms.add(topic_norm)
                archived_decisions.append(
                    fork.model_copy(
                        update={"chosen_option_id": "custom", "chosen_answer": res_text}
                    )
                )
            elif plan_ruling.extra_note and (
                premise_reason := _premise_invalidated_rationale(
                    plan_ruling.extra_note, fork, ruling_out.spec
                )
            ) is not None:
                res_text = plan_ruling.extra_note or premise_reason
                rat_text = f"{premise_reason}（原分歧 {fork.decision_id}）"
                newly_resolved_from_forks.append(
                    ResolvedConflict(
                        conflict_id="RC-NEW",
                        topic=fork.topic,
                        parties=list(fork.parties),
                        resolution=res_text,
                        rationale=rat_text,
                        overridden_by_human=True,
                    )
                )
                topic_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", fork.topic).lower()
                if topic_norm:
                    reconciled_topic_norms.add(topic_norm)
                archived_decisions.append(
                    fork.model_copy(
                        update={"chosen_option_id": "custom", "chosen_answer": res_text}
                    )
                )
            elif plan_ruling.extra_note and (
                plan_ruling.resolve_unselected_with_note
                or _note_addresses_fork(plan_ruling.extra_note, fork)
            ):
                note_text = plan_ruling.extra_note
                newly_resolved_from_forks.append(
                    ResolvedConflict(
                        conflict_id="RC-NEW",
                        topic=fork.topic,
                        parties=list(fork.parties),
                        resolution=note_text,
                        rationale=f"人工补充裁决覆盖（原分歧 {fork.decision_id}）",
                        overridden_by_human=True,
                    )
                )
                topic_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", fork.topic).lower()
                if topic_norm:
                    reconciled_topic_norms.add(topic_norm)
                archived_decisions.append(
                    fork.model_copy(
                        update={"chosen_option_id": "custom", "chosen_answer": note_text}
                    )
                )
            else:
                remaining_pending.append(fork)
                archived_decisions.append(fork)

        if newly_resolved_from_forks:
            norm_newly_resolved = _normalize_resolved_conflicts(
                newly_resolved_from_forks,
                existing_ids=existing_rc_ids,
            )
            final_conflicts.extend(norm_newly_resolved)

        filtered_new_forks: list[HumanDecisionFork] = []
        clean_note = plan_ruling.extra_note.strip()
        if not (plan_ruling.accept_risk and not clean_note):
            for cand in ruling_out.new_pending_decisions:
                cand_topic_norm = re.sub(r"[\s，。！？、；：,.!?;:？]+", "", cand.topic).lower()
                if cand_topic_norm and cand_topic_norm in reconciled_topic_norms:
                    continue
                if clean_note and (
                    _premise_invalidated_rationale(clean_note, cand, ruling_out.spec) is not None
                ):
                    continue
                filtered_new_forks.append(cand)

        normalized_new_forks = _normalize_decision_forks(
            filtered_new_forks,
            locked_ids=all_historical_hd_ids,
        )
        next_pending_decisions = [*remaining_pending, *normalized_new_forks]

        reconciled_existing_ambiguities: list[AmbiguityItem] = []
        for amb in spec.open_ambiguities:
            if (
                amb.blocking
                and not (amb.answer or "").strip()
                and not amb.id.upper().startswith("HD-")
            ):
                if plan_ruling.accept_risk:
                    risk_text = (
                        plan_ruling.accept_risk_reason
                        if plan_ruling.accept_risk_reason.startswith("[accept_risk]")
                        else f"[accept_risk] {plan_ruling.accept_risk_reason or '人工带风险放行'}"
                    )
                    reconciled_existing_ambiguities.append(
                        amb.model_copy(update={"answer": risk_text})
                    )
                    continue
                if plan_ruling.extra_note:
                    amb_res = captain_resolved_decisions.get(amb.id)
                    if amb_res is not None:
                        reconciled_existing_ambiguities.append(
                            amb.model_copy(
                                update={
                                    "answer": amb_res.resolution.strip()
                                    or plan_ruling.extra_note
                                    or "已由人工修订消解"
                                }
                            )
                        )
                        continue
            reconciled_existing_ambiguities.append(amb)

        merged_ambiguities = project_open_ambiguities_from_decisions(
            next_pending_decisions,
            existing_ambiguities=reconciled_existing_ambiguities,
        )
        next_version = spec.version + 1
        final_spec = ruling_out.spec.model_copy(
            update={
                "spec_id": spec.spec_id,
                "version": next_version,
                "status": SpecStatus.AWAITING_HUMAN,
                "open_ambiguities": merged_ambiguities,
                "minority_notes": [],
            }
        )

        archived_latest = latest.model_copy(
            update={
                "pending_decisions": archived_decisions,
            }
        )
        next_round = FourAgentRound(
            round_index=next_round_index,
            trigger="human_followup",
            user_followup=(
                plan_ruling.extra_note
                or "; ".join(plan_ruling.ruling_lines)[:400]
            ),
            shared_prefix_chars=latest.shared_prefix_chars,
            plan=latest.plan,
            reports=[],
            debate_messages=[],
            executive_summary=ruling_out.executive_summary,
            resolved_conflicts=final_conflicts,
            pending_decisions=next_pending_decisions,
            adopted_insights=list(latest.adopted_insights),
            spec_version=final_spec.version,
        )
        updated_session = session.model_copy(
            update={
                "active_phase": "ready",
                "rounds": [*session.rounds[:-1], archived_latest, next_round],
                "agent_runs": [*session.agent_runs, metric],
            }
        )
        updated_summary = existing_summary.model_copy(update={"four_agent": updated_session})

        summary_target = (
            trace_dir / run_id / "deliberation-align.json" if trace_dir is not None else None
        )
        if summary_target is not None:
            staged_summary_tmp = _stage_atomic_json(
                summary_target, updated_summary.model_dump(mode="json")
            )

        saved_rev = store.save_spec(
            run_id,
            final_spec,
            actor="align:captain",
            expected_revision=expected_rev,
            extra_events=[
                (
                    "align",
                    "spec.aligned",
                    {
                        "spec_id": final_spec.spec_id,
                        "version": final_spec.version,
                        "spec_hash": final_spec.content_hash,
                    },
                ),
                (
                    "align",
                    "deliberation.round_completed",
                    {
                        "stage": "align_deliberation",
                        "round_index": next_round_index,
                        "trigger": "human_ruling",
                        "mode": "four_agent",
                        "spec_version": final_spec.version,
                        "debate_message_count": len(next_round.debate_messages),
                        "pending_decision_count": len(next_pending_decisions),
                        "resolved_conflict_count": len(final_conflicts),
                    },
                ),
            ],
        )
        round_committed = True
        if staged_summary_tmp is not None and summary_target is not None:
            os.replace(staged_summary_tmp, summary_target)
            staged_summary_tmp = None
        store.set_run_status(
            run_id,
            RunStatus.AWAITING_HUMAN,
            expected_revision=saved_rev,
            actor="align:captain",
            stage="align",
            detail={
                "spec_hash": final_spec.content_hash,
                "blockers": final_spec.unresolved_blockers(),
            },
        )

        return final_spec, updated_summary
    except Exception as exc:
        if staged_summary_tmp is not None:
            staged_summary_tmp.unlink(missing_ok=True)
        if not round_committed:
            with suppress(Exception):
                store.append_event(
                    run_id=run_id,
                    stage="align",
                    event_type="deliberation.round_failed",
                    actor="align:captain",
                    payload={
                        "stage": "align_deliberation",
                        "round_index": next_round_index,
                        "trigger": "human_ruling",
                        "mode": "four_agent",
                        "error": str(exc)[:240],
                    },
                )
        raise


__all__ = [
    "PreparedFourAgentRuling",
    "apply_four_agent_human_ruling",
    "is_four_agent_fast_ruling_payload",
    "run_four_agent_round",
    "target_language_directive",
    "validate_four_agent_ruling_request",
]

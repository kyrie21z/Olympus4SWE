"""Unit tests for Nyx's 5-tier scoped context hierarchy (GitHub Issue #731).

Covers:
  - L0 Zeus & L1 Hermes: bound-project scoping and archived-project exclusion
  - L1.5 Olympus Council: 100% WHAT / 0% HOW coding/toolchain filtering while
    preserving product/business-rule and explicit user ruling/redline lessons
  - L2 Hephaestus Worker: strictly read-only, current-project-only, zero-noise
    precision injection (<= 2 lessons, <= 800 chars), strict isolation redlines
  - L2.5 Argus: 100% cold-start zero-Nyx invariant (static AST + verifier runtime)
"""

from __future__ import annotations

import ast
import json
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from olympus.core.contracts import (
    AcceptanceCriterion,
    AgentMandate,
    CaptainPlan,
    DeliverableKind,
    EarsPattern,
    GoalSpec,
    PeerDebateMessage,
    ProjectRecord,
    RequirementItem,
    RunMode,
    SpecialistFinding,
    SpecialistReport,
    SpecStatus,
    WorkerSpec,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.harness.driver import (
    ActiveTurnHandle,
    AgentDriver,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
)
from olympus.memory import (
    WORKER_NYX_DEFAULT_MAX_CHARS,
    WORKER_NYX_DEFAULT_MAX_LESSONS,
    NyxIndex,
    NyxMemoryError,
    NyxVault,
    build_align_nyx_context,
    build_gated_recall_bundle,
    build_worker_nyx_context,
    classify_lesson_layer,
    filter_council_rendered_brief,
    hybrid_search,
    is_council_eligible_lesson,
)
from olympus.memory.retrieval import _TranscriptIndex
from olympus.providers.base import MockLLMProvider
from olympus.session.worker_orchestrator import (
    WorkerOrchestrator,
    WorkerOrchestratorConfig,
)
from olympus.session.zeus import ZeusConfig, ZeusService
from olympus.stages.four_agent_align import run_four_agent_round

REPO_ROOT = Path(__file__).resolve().parents[2]


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "src" / "core").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "core" / "store.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "ui").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "ui" / "palette.py").write_text("THEME = 'light'\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


class _FakeWorkerHandle:
    def __init__(self, cancelled: threading.Event) -> None:
        self._cancelled = cancelled

    @property
    def supports_steer(self) -> bool:
        return False

    def steer(self, guidance: str, *, source: str) -> bool:
        return False

    def cancel(self, *, reason: str) -> None:
        self._cancelled.set()


class _RecordingWorkerDriver(AgentDriver):
    name = "fake_ext"

    def __init__(
        self,
        behavior: Callable[[DriverTurnRequest, threading.Event], TurnOutcome] | None = None,
    ) -> None:
        self._behavior = behavior
        self.requests: list[DriverTurnRequest] = []

    def is_available(self) -> bool:
        return True

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: Any = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        del on_event
        self.requests.append(request)
        cancelled = threading.Event()
        if on_handle is not None:
            on_handle(_FakeWorkerHandle(cancelled))
        if self._behavior is not None:
            return self._behavior(request, cancelled)
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="ok",
            steps_taken=1,
            driver_name=self.name,
        )


class _RecordingCouncilDriver(AgentDriver):
    name = "pi"

    def __init__(self, spec_id: str) -> None:
        self._spec_id = spec_id
        self.prompts_by_step: list[tuple[str, str]] = []

    def is_available(self) -> bool:
        return True

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: Any = None,
        on_handle: Any = None,
    ) -> TurnOutcome:
        del on_event, on_handle
        prompt = request.user_prompt
        self.prompts_by_step.append((request.system_prompt, prompt))

        if "CaptainPlan" in prompt:
            payload = CaptainPlan(
                problem_framing="Align requirements cleanly",
                key_tensions=["Clarity vs scope"],
                mandates=[
                    AgentMandate(
                        role="researcher",
                        mission="Map core user flows",
                        focus_questions=["What is the primary user workflow?"],
                    ),
                    AgentMandate(
                        role="logician",
                        mission="Check business rules",
                        focus_questions=["Which constraints are mandatory?"],
                    ),
                    AgentMandate(
                        role="contrarian",
                        mission="Challenge unnecessary scope",
                        focus_questions=["What can v1 defer?"],
                    ),
                ],
            ).model_dump_json()
        elif "SpecialistReport" in prompt:
            role = "researcher"
            for cand in ("researcher", "logician", "contrarian"):
                if f"set role='{cand}'" in prompt:
                    role = cand
                    break
            payload = SpecialistReport(
                role=role,  # type: ignore[arg-type]
                headline=f"{role} reviewed requirements",
                findings=[
                    SpecialistFinding(
                        finding_id=f"{role[:3].upper()}-1",
                        title=f"{role} finding",
                        detail="Observed product requirement boundary.",
                        evidence_refs=[],
                    )
                ],
                proposed_requirements=[f"{role} requirement"],
                blind_spots_flagged=[],
            ).model_dump_json()
        elif "_PeerReviewOutput" in prompt:
            role = "researcher"
            for cand in ("researcher", "logician", "contrarian"):
                if f"set from_role='{cand}'" in prompt:
                    role = cand
                    break
            payload = json.dumps(
                {
                    "messages": [
                        PeerDebateMessage(
                            message_id=f"DM-{role[:3].upper()}-1",
                            from_role=role,  # type: ignore[arg-type]
                            to_role="all",
                            stance="agree",
                            claim="Aligned on product requirements",
                            reasoning="Verified against peer findings.",
                            suggested_resolution="",
                        ).model_dump(mode="json")
                    ]
                },
                ensure_ascii=False,
            )
        else:
            spec = GoalSpec(
                spec_id=self._spec_id,
                version=1,
                status=SpecStatus.DRAFT,
                goal="Deliver clean local notes workflow",
                deliverable_kind=DeliverableKind.WEB_APP,
                observable_surfaces=["Notes workspace"],
                actors=["Author"],
                test_seams=["Create and save a note"],
                requirements=[
                    RequirementItem(
                        id="R1",
                        actor="Author",
                        description="Users can create and save local notes",
                        ears_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                pattern=EarsPattern.EVENT_DRIVEN,
                                condition="Author saves a note",
                                outcome="Updated note persists locally",
                            )
                        ],
                    )
                ],
                out_of_scope=["Cloud sync"],
                open_ambiguities=[],
                minority_notes=[],
            )
            payload = json.dumps(
                {
                    "spec": spec.model_dump(mode="json"),
                    "executive_summary": "Requirements aligned cleanly.",
                    "resolved_conflicts": [],
                    "pending_decisions": [],
                },
                ensure_ascii=False,
            )

        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content=payload,
            steps_taken=1,
            driver_name=self.name,
        )


def _seed_align_run(tmp_path: Path, spec_id: str) -> tuple[Path, RunStore, str, GoalSpec]:
    ws = tmp_path / "repo"
    ws.mkdir(parents=True, exist_ok=True)
    store = RunStore(tmp_path / "olympus.db")
    seed_spec = GoalSpec(
        spec_id=spec_id,
        version=1,
        status=SpecStatus.DRAFT,
        goal="Add note deletion confirmation and archive view",
        requirements=[
            RequirementItem(
                id="R0",
                actor="Author",
                description="Seed requirement",
                ears_criteria=[
                    AcceptanceCriterion(
                        id="AC-0",
                        pattern=EarsPattern.EVENT_DRIVEN,
                        condition="Author opens notes",
                        outcome="Notes list renders",
                    )
                ],
            )
        ],
    )
    run_id = store.create_run(
        title="Council Nyx Layering Test",
        mode=RunMode.EXECUTION,
        workflow_name="spec_deliberate",
        workspace_root=ws,
    )
    store.save_spec(run_id, seed_spec, actor="test")
    return ws, store, run_id, seed_spec


# ---------------------------------------------------------------------------
# L0 Zeus & L1 Hermes Sanity
# ---------------------------------------------------------------------------


def test_l0_zeus_and_l1_hermes_respect_project_scoping_and_archive_exclusion(
    tmp_path: Path,
) -> None:
    """L0 Zeus & L1 Hermes recall scope to the bound project and exclude archived projects."""
    home = tmp_path / "olympus-home"
    alpha_root = tmp_path / "repos" / "alpha"
    beta_root = tmp_path / "repos" / "beta"
    archived_root = tmp_path / "repos" / "legacy"
    for root in (alpha_root, beta_root, archived_root):
        root.mkdir(parents=True)

    service = ZeusService(
        provider=MockLLMProvider([]),
        config=ZeusConfig(olympus_home=home, record_only=True),
    )
    try:
        service.provisioner.register_project(name="Alpha", slug="alpha", root_path=alpha_root)
        service.provisioner.register_project(name="Beta", slug="beta", root_path=beta_root)
        service.provisioner.register_project(
            name="Legacy", slug="legacy", root_path=archived_root
        )
        service.provisioner.archive_project("legacy")

        l_alpha, _ = service.memory_vault.upsert_lesson(
            title="Alpha invoice export format",
            trigger="Exporting alpha invoices",
            rule="Always include tax breakdown in alpha invoice exports.",
            project_slug="alpha",
            date_str="2026-12-29",
        )
        l_beta, _ = service.memory_vault.upsert_lesson(
            title="Beta invoice export format",
            trigger="Exporting beta invoices",
            rule="Include multi-currency rate on beta invoice exports.",
            project_slug="beta",
            date_str="2026-12-29",
        )
        l_legacy, _ = service.memory_vault.upsert_lesson(
            title="Legacy archived invoice export",
            trigger="Exporting legacy invoices",
            rule="Legacy invoice export uses deprecated CSV v1.",
            project_slug="legacy",
            date_str="2026-12-29",
        )
        service.memory_index.rebuild()

        # L0 Zeus / L1 Hermes bound to alpha excludes beta and archived legacy
        hermes_bundle = build_gated_recall_bundle(
            service.memory_vault,
            query="check invoice export rules",
            project_slug="alpha",
            excluded_project_slugs={"legacy"},
            index=service.memory_index,
        )
        recalled_ids = {hit.doc_id for hit in hermes_bundle.lessons}
        assert l_alpha.citation in recalled_ids
        assert l_beta.citation not in recalled_ids
        assert l_legacy.citation not in recalled_ids
        assert l_legacy.lesson_id not in hermes_bundle.lessons_map_snippet

        # Explicit targeting of archived slug still works when user explicitly names it
        explicit_hits = hybrid_search(
            service.memory_vault,
            "invoice export",
            sources=("memory",),
            modes=("fts5", "grep"),
            project_slug="legacy",
            excluded_project_slugs={"legacy"},
            index=service.memory_index,
        )
        assert any(hit.doc_id == l_legacy.citation for hit in explicit_hits)
    finally:
        service.close()


# ---------------------------------------------------------------------------
# L1.5 Olympus Council (100% WHAT / 0% HOW)
# ---------------------------------------------------------------------------


def test_l15_council_filters_coding_toolchain_and_preserves_product_and_rulings(
    tmp_path: Path,
) -> None:
    """Council keeps product/UX and override/ruling lessons while filtering coding/toolchain."""
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    product_lesson, _ = vault.upsert_lesson(
        title="Confirm destructive note deletion",
        trigger="When user deletes a non-empty note",
        rule="Always ask for explicit confirmation before permanently deleting notes.",
        project_slug="blacknote",
        tags=["product", "ux"],
        date_str="2026-12-29",
    )
    ruling_with_tech_terms, _ = vault.upsert_lesson(
        title="Local-only storage architecture redline",
        trigger="When selecting persistence layer with sqlite or worktree sync",
        rule="User ruling: keep all user notes stored locally in sqlite with zero cloud upload.",
        project_slug="blacknote",
        tags=["ruling", "sqlite"],
        grounding_refs=["override:ovr-123456"],
        date_str="2026-12-29",
    )
    override_ref_only, _ = vault.upsert_lesson(
        title="Disallow auto-running pnpm build on save",
        trigger="When user saves workspace config",
        rule="Never trigger pnpm or pytest automatically during document save.",
        project_slug="blacknote",
        tags=["pnpm"],
        grounding_refs=["override:ovr-999999"],
        date_str="2026-12-28",
    )
    coding_tag_lesson, _ = vault.upsert_lesson(
        title="Enable SQLite WAL pragma on store connections",
        trigger="When opening RunStore connections",
        rule="Always set PRAGMA journal_mode=WAL and busy_timeout=15000 on sqlite3.",
        project_slug="blacknote",
        tags=["sqlite", "coding"],
        date_str="2026-12-29",
    )
    toolchain_text_lesson, _ = vault.upsert_lesson(
        title="Run uv run pytest inside git worktree",
        trigger="When validating worker edits in sandbox",
        rule="Execute diff_gate and uv run mypy before promoting git worktree changes.",
        project_slug="blacknote",
        date_str="2026-12-29",
    )
    argus_lesson, _ = vault.upsert_lesson(
        title="Avoid stale cache fixture between cases",
        trigger="When retrying red-to-green failures",
        rule="Reset the shared in-memory fixture registry before every verification case.",
        project_slug="blacknote",
        source="argus_red_to_green",
        date_str="2026-12-29",
    )

    assert classify_lesson_layer(product_lesson) == "product_or_ruling"
    assert classify_lesson_layer(ruling_with_tech_terms) == "product_or_ruling"
    assert classify_lesson_layer(override_ref_only) == "product_or_ruling"
    assert classify_lesson_layer(coding_tag_lesson) == "coding_or_toolchain"
    assert classify_lesson_layer(toolchain_text_lesson) == "coding_or_toolchain"
    assert classify_lesson_layer(argus_lesson) == "coding_or_toolchain"

    assert is_council_eligible_lesson(product_lesson) is True
    assert is_council_eligible_lesson(ruling_with_tech_terms) is True
    assert is_council_eligible_lesson(override_ref_only) is True
    assert is_council_eligible_lesson(coding_tag_lesson) is False
    assert is_council_eligible_lesson(toolchain_text_lesson) is False
    assert is_council_eligible_lesson(argus_lesson) is False

    bundle = build_align_nyx_context(
        vault,
        project_slug="blacknote",
        query="note deletion storage rules",
        max_lessons=5,
    )

    assert set(bundle.lesson_ids) == {
        product_lesson.lesson_id,
        ruling_with_tech_terms.lesson_id,
        override_ref_only.lesson_id,
    }
    assert set(bundle.filtered_out_lesson_ids) == {
        coding_tag_lesson.lesson_id,
        toolchain_text_lesson.lesson_id,
        argus_lesson.lesson_id,
    }
    meta = bundle.to_meta()
    assert set(meta["filtered_out_lesson_ids"]) == set(bundle.filtered_out_lesson_ids)
    assert "Confirm destructive note deletion" in bundle.rendered_brief
    assert "Local-only storage architecture redline" in bundle.rendered_brief
    assert "Disallow auto-running pnpm build on save" in bundle.rendered_brief
    assert "PRAGMA journal_mode=WAL" not in bundle.rendered_brief
    assert "diff_gate" not in bundle.rendered_brief
    assert "Reset the shared in-memory fixture registry" not in bundle.rendered_brief


def test_l15_council_round_sanitizes_generated_and_direct_prerendered_briefs(
    tmp_path: Path,
) -> None:
    """run_four_agent_round strips coding bullets from pre-rendered briefs & syncs audit IDs."""
    # Case A: build_align_nyx_context -> run_four_agent_round
    ws_a, store_a, run_id_a, spec_a = _seed_align_run(tmp_path / "case_a", "spec-council-a")
    vault = NyxVault(tmp_path / "home_a")
    vault.write_project("blacknote", "# Blacknote\n\n## Summary\n\nLocal notes workspace.\n")
    keep_rec, _ = vault.upsert_lesson(
        title="Preserve unsaved drafts",
        trigger="Closing tabs",
        rule="Never discard unsaved user drafts when switching notes.",
        project_slug="blacknote",
        tags=["product"],
        date_str="2026-12-29",
    )
    keep_override_rec, _ = vault.upsert_lesson(
        title="No auto pnpm build on save",
        trigger="Saving workspace files",
        rule="Never auto-trigger pnpm or pytest when saving user notes.",
        project_slug="blacknote",
        tags=["pnpm"],
        grounding_refs=["override:ovr-roundtrip"],
        date_str="2026-12-29",
    )
    drop_rec, _ = vault.upsert_lesson(
        title="SQLite WAL pragma pitfall",
        trigger="Database init",
        rule="Enable sqlite3 WAL mode and run pytest with monkeypatch isolation.",
        project_slug="blacknote",
        tags=["sqlite", "pytest"],
        date_str="2026-12-29",
    )
    bundle = build_align_nyx_context(vault, project_slug="blacknote", query="drafts")
    assert keep_rec.lesson_id in bundle.lesson_ids
    assert keep_override_rec.lesson_id in bundle.lesson_ids
    assert drop_rec.lesson_id in bundle.filtered_out_lesson_ids

    driver_a = _RecordingCouncilDriver("spec-council-a")
    run_four_agent_round(
        store=store_a,
        run_id=run_id_a,
        workspace_root=ws_a,
        trace_dir=tmp_path / "traces_a",
        resolve_role_driver=lambda _role: (driver_a, "mock-align"),
        raw_goal="Add draft autosave UX",
        constraints=["Keep offline-first"],
        spec=spec_a,
        workspace_mode="greenfield",
        nyx_context_brief=bundle.rendered_brief,
        nyx_context_meta=bundle.to_meta(),
    )
    assert len(driver_a.prompts_by_step) == 8
    for _sys_prompt, user_prompt in driver_a.prompts_by_step:
        assert "Preserve unsaved drafts" in user_prompt
        assert "No auto pnpm build on save" in user_prompt
        assert "SQLite WAL pragma pitfall" not in user_prompt
    events_a = store_a.list_events(run_id_a)
    started_a = [e for e in events_a if e.event_type == "deliberation.round_started"][0]
    assert set(started_a.payload["nyx_lesson_ids"]) == {
        keep_rec.lesson_id,
        keep_override_rec.lesson_id,
    }

    # Case B: directly passed pre-rendered brief with mixed bullets (simulating legacy metadata)
    ws_b, store_b, run_id_b, spec_b = _seed_align_run(tmp_path / "case_b", "spec-council-b")
    prerendered = "\n".join(
        [
            "### Current Project Profile (projects/blacknote.md)",
            "Local notes workspace.",
            "",
            "### Project Active Lessons",
            "- [L-20261229-ux-rule] Keep keyboard shortcuts consistent across editors.",
            "- [L-20261229-ruling-db] [ruling] Store notes in local sqlite only (产品红线).",
            "- [L-20261229-coding-wal] Always enable sqlite3 WAL mode before running pytest.",
            "- [L-20261229-worktree-gate] Check diff_gate before promoting git worktree.",
        ]
    )
    cleaned_check, removed_check = filter_council_rendered_brief(prerendered)
    assert removed_check == ["L-20261229-coding-wal", "L-20261229-worktree-gate"]
    assert "L-20261229-ux-rule" in cleaned_check
    assert "L-20261229-ruling-db" in cleaned_check
    assert "L-20261229-coding-wal" not in cleaned_check

    # Also verify empty section heading is dropped when all lesson bullets are filtered out
    all_coding_brief = "\n".join(
        [
            "### Current Project Profile (projects/blacknote.md)",
            "Local notes workspace.",
            "",
            "### Project Active Lessons",
            "- [L-20261229-pytest-only] Run uv run pytest with mypy typecheck.",
        ]
    )
    cleaned_all_coding, removed_all = filter_council_rendered_brief(all_coding_brief)
    assert removed_all == ["L-20261229-pytest-only"]
    assert "### Project Active Lessons" not in cleaned_all_coding
    assert "Local notes workspace." in cleaned_all_coding

    driver_b = _RecordingCouncilDriver("spec-council-b")
    run_four_agent_round(
        store=store_b,
        run_id=run_id_b,
        workspace_root=ws_b,
        trace_dir=tmp_path / "traces_b",
        resolve_role_driver=lambda _role: (driver_b, "mock-align"),
        raw_goal="Add draft autosave UX",
        constraints=[],
        spec=spec_b,
        workspace_mode="greenfield",
        nyx_context_brief=prerendered,
        nyx_context_meta={
            "nyx_lesson_ids": [
                "L-20261229-ux-rule",
                "L-20261229-ruling-db",
                "L-20261229-coding-wal",
                "L-20261229-worktree-gate",
            ]
        },
    )
    assert len(driver_b.prompts_by_step) == 8
    for _sys_prompt, user_prompt in driver_b.prompts_by_step:
        assert "Keep keyboard shortcuts consistent" in user_prompt
        assert "Store notes in local sqlite only" in user_prompt
        assert "Always enable sqlite3 WAL mode" not in user_prompt
        assert "Check diff_gate before promoting" not in user_prompt

    events_b = store_b.list_events(run_id_b)
    started = [e for e in events_b if e.event_type == "deliberation.round_started"]
    completed = [e for e in events_b if e.event_type == "deliberation.round_completed"]
    assert len(started) == 1
    assert len(completed) == 1
    expected_ids = ["L-20261229-ux-rule", "L-20261229-ruling-db"]
    assert started[0].payload["nyx_lesson_ids"] == expected_ids
    assert completed[0].payload["nyx_lesson_ids"] == expected_ids


# ---------------------------------------------------------------------------
# L2 Hephaestus Worker (Read-Only Precision Injection & Isolation Redlines)
# ---------------------------------------------------------------------------


def test_l2_worker_nyx_precision_budget_isolation_and_readonly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """build_worker_nyx_context enforces <=2 lessons, <=800 chars, zero noise, and isolation."""
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    # Seed strictly forbidden non-lesson sources
    vault.write_profile("FORBIDDEN_PROFILE_SECRET_TOKEN prefer concise Chinese replies.")
    vault.write_handoff("FORBIDDEN_HANDOFF_SECRET_TOKEN in-flight session summary.")
    vault.write_project(
        "blacknote",
        "# Blacknote\n\n## Summary\n\nFORBIDDEN_PROJECT_PROFILE_SECRET_TOKEN\n",
    )
    # Raw transcript file under olympus_home
    raw_log = home / "projects" / "blacknote" / "transcripts" / "session.jsonl"
    raw_log.parent.mkdir(parents=True, exist_ok=True)
    raw_log.write_text(
        json.dumps({"text": "FORBIDDEN_TRANSCRIPT_SECRET_TOKEN store.py sqlite wal"}) + "\n",
        encoding="utf-8",
    )

    # 3 matching active lessons for blacknote (cap strictly at <= 2)
    l_scope, _ = vault.upsert_lesson(
        title="SQLite store.py busy timeout",
        trigger="When editing src/core/store.py SQLite connection setup",
        rule="Always set PRAGMA busy_timeout=15000 and WAL mode in store.py before writes.",
        project_slug="blacknote",
        tags=["sqlite", "coding"],
        grounding_refs=["src/core/store.py"],
        date_str="2026-12-29",
    )
    l_skill, _ = vault.upsert_lesson(
        title="Migration playbook idempotency",
        trigger="When applying sqlite-wal-playbook schema migrations",
        rule="Guard ALTER TABLE statements with PRAGMA table_info checks so retries stay safe.",
        project_slug="blacknote",
        tags=["sqlite-wal-playbook", "sqlite"],
        date_str="2026-12-28",
    )
    l_third, _ = vault.upsert_lesson(
        title="SQLite connection close guard",
        trigger="When writing SQLite query helpers in store layer",
        rule="Always close sqlite3 connections inside try/finally blocks.",
        project_slug="blacknote",
        tags=["sqlite"],
        date_str="2026-12-27",
    )
    # Unrelated active lesson in same project (must not leak on unrelated query)
    vault.upsert_lesson(
        title="Canvas drag gesture throttle",
        trigger="When handling pointermove on vector canvas",
        rule="Throttle pointermove updates with requestAnimationFrame.",
        project_slug="blacknote",
        tags=["canvas", "animation"],
        date_str="2026-12-29",
    )
    # Forbidden lessons: global, other project, retired
    vault.upsert_lesson(
        title="Global store.py sqlite pitfall",
        trigger="Global store.py sqlite",
        rule="FORBIDDEN_GLOBAL_LESSON_TOKEN",
        project_slug=None,
        tags=["sqlite"],
        date_str="2026-12-29",
    )
    vault.upsert_lesson(
        title="Other project store.py sqlite pitfall",
        trigger="Other project store.py sqlite",
        rule="FORBIDDEN_OTHER_PROJECT_LESSON_TOKEN",
        project_slug="rednode",
        tags=["sqlite"],
        date_str="2026-12-29",
    )
    retired_rec, _ = vault.upsert_lesson(
        title="Retired store.py sqlite pitfall",
        trigger="Retired store.py sqlite",
        rule="FORBIDDEN_RETIRED_LESSON_TOKEN",
        project_slug="blacknote",
        tags=["sqlite"],
        date_str="2026-12-29",
    )
    vault.retire_lesson(retired_rec.lesson_id, reason="obsolete")

    # Guard: must NEVER rebuild FTS or transcript indexes
    def _forbid_rebuild(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("build_worker_nyx_context must never rebuild any SQLite index")

    monkeypatch.setattr(NyxIndex, "rebuild", _forbid_rebuild)
    monkeypatch.setattr(_TranscriptIndex, "_rebuild", _forbid_rebuild)

    files_before = sorted(
        (p.relative_to(home).as_posix(), p.stat().st_mtime_ns, p.stat().st_size)
        for p in home.rglob("*")
        if p.is_file()
    )

    bundle = build_worker_nyx_context(
        vault,
        project_slug="blacknote",
        task_title="Harden SQLite store writes",
        task_prompt="Fix lock contention in sqlite connection handling.",
        write_scope=["src/core/store.py"],
        skill_refs=["skills/sqlite-wal-playbook/SKILL.md"],
    )

    assert len(bundle.lesson_ids) == WORKER_NYX_DEFAULT_MAX_LESSONS == 2
    assert bundle.total_chars == len(bundle.rendered_brief)
    assert bundle.total_chars <= WORKER_NYX_DEFAULT_MAX_CHARS == 800
    assert bundle.truncated is True
    # Highest-precision scope + skill lessons beat lower-signal third lesson
    assert bundle.lesson_ids[0] == l_scope.lesson_id
    assert l_skill.lesson_id in bundle.lesson_ids
    assert l_third.lesson_id not in bundle.lesson_ids

    meta = bundle.to_meta()
    assert meta["nyx_worker_context_injected"] is True
    assert meta["nyx_worker_context_chars"] == bundle.total_chars
    assert meta["nyx_worker_lesson_ids"] == bundle.lesson_ids

    for forbidden in (
        "FORBIDDEN_PROFILE_SECRET_TOKEN",
        "FORBIDDEN_HANDOFF_SECRET_TOKEN",
        "FORBIDDEN_PROJECT_PROFILE_SECRET_TOKEN",
        "FORBIDDEN_TRANSCRIPT_SECRET_TOKEN",
        "FORBIDDEN_GLOBAL_LESSON_TOKEN",
        "FORBIDDEN_OTHER_PROJECT_LESSON_TOKEN",
        "FORBIDDEN_RETIRED_LESSON_TOKEN",
        "Canvas drag gesture throttle",
    ):
        assert forbidden not in bundle.rendered_brief

    # Zero-match task -> zero injection (no header, no noise)
    zero_bundle = build_worker_nyx_context(
        vault,
        project_slug="blacknote",
        task_title="Update dark theme colors",
        task_prompt="Adjust muted border contrast in palette.",
        write_scope=["src/ui/palette.py"],
    )
    assert zero_bundle.rendered_brief == ""
    assert zero_bundle.lesson_ids == []
    assert zero_bundle.total_chars == 0
    assert zero_bundle.to_meta()["nyx_worker_context_injected"] is False

    # Strictly read-only: zero files created or modified, zero SQLite index created
    assert not vault.index_db_path.exists()
    files_after = sorted(
        (p.relative_to(home).as_posix(), p.stat().st_mtime_ns, p.stat().st_size)
        for p in home.rglob("*")
        if p.is_file()
    )
    assert files_after == files_before

    # Validation edge cases
    with pytest.raises(NyxMemoryError):
        build_worker_nyx_context(vault, project_slug="../bad", task_prompt="x")
    with pytest.raises(NyxMemoryError):
        build_worker_nyx_context(vault, project_slug="blacknote", task_prompt="x", max_chars=0)
    with pytest.raises(NyxMemoryError):
        build_worker_nyx_context(vault, project_slug="blacknote", task_prompt="x", max_lessons=-1)

    # Archived project guard via GlobalStore (read-only)
    global_store = GlobalStore(home / "global.db")
    repo_dir = tmp_path / "blacknote-repo"
    repo_dir.mkdir()
    proj = global_store.create_project(
        ProjectRecord(
            name="Blacknote",
            slug="blacknote",
            root_path=str(repo_dir),
            state_dir=str(home / "projects" / "blacknote" / "state"),
            context_path=str(home / "context" / "projects" / "blacknote.md"),
            status="archived",
        )
    )
    assert proj.status == "archived"

    archived_bundle = build_worker_nyx_context(
        vault,
        project_slug="blacknote",
        task_title="Harden SQLite store writes",
        task_prompt="Fix lock contention in sqlite store.py.",
        write_scope=["src/core/store.py"],
        skill_refs=["skills/sqlite-wal-playbook/SKILL.md"],
    )
    assert archived_bundle.rendered_brief == ""
    assert archived_bundle.lesson_ids == []


def test_l2_worker_orchestrator_injects_scoped_lessons_and_skips_zero_match(
    tmp_path: Path,
) -> None:
    """WorkerOrchestrator injects matched project lessons into coding workers & strips home."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    vault.write_profile("FORBIDDEN_PROFILE_IN_WORKER")
    vault.write_handoff("FORBIDDEN_HANDOFF_IN_WORKER")
    vault.write_project("demo-proj", "# Demo\n\nFORBIDDEN_PROJECT_DOC_IN_WORKER\n")

    matched_lesson, _ = vault.upsert_lesson(
        title="SQLite store.py WAL lock rule",
        trigger="Editing src/core/store.py database transactions",
        rule="Configure PRAGMA busy_timeout=15000 before opening write transactions in store.py.",
        project_slug="demo-proj",
        tags=["sqlite", "coding"],
        grounding_refs=["src/core/store.py"],
        date_str="2026-12-29",
    )

    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")
    driver = _RecordingWorkerDriver()
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(
            worker_driver="fake_ext",
            reviewer_driver="fake_ext",
        ),
        driver_registry=DriverRegistry(drivers={"fake_ext": driver}),
        config=WorkerOrchestratorConfig(enable_holdout_isolation=False),
        project_slug="demo-proj",
        olympus_home=home,
    )
    try:
        # 1. Matching coding worker receives <=2 lessons, <=800 chars, and strip_olympus_home=True
        rec_match = orch.spawn_worker(
            WorkerSpec(
                title="Fix SQLite store lock",
                prompt="Resolve SQLite transaction contention in store.py.",
                worker_role="builder",
                workspace_isolation="worktree",
                write_scope=["src/core/store.py"],
            ),
            thread_id="t-worker-nyx",
        )
        orch.check_workers(
            thread_id="t-worker-nyx",
            worker_ids=[rec_match.worker_id],
            wait=True,
            wait_for="all",
            wait_timeout_s=10.0,
        )
        assert len(driver.requests) == 1
        req_match = driver.requests[0]
        assert req_match.strip_olympus_home is True
        assert "### Scoped Project Coding Lessons (Read-Only, Nyx)" in req_match.system_prompt
        assert matched_lesson.lesson_id in req_match.system_prompt
        assert "PRAGMA busy_timeout=15000" in req_match.system_prompt
        assert "FORBIDDEN_PROFILE_IN_WORKER" not in req_match.system_prompt
        assert "FORBIDDEN_HANDOFF_IN_WORKER" not in req_match.system_prompt
        assert "FORBIDDEN_PROJECT_DOC_IN_WORKER" not in req_match.system_prompt

        nyx_section = req_match.system_prompt.split(
            "### Scoped Project Coding Lessons (Read-Only, Nyx)"
        )[1]
        assert len("### Scoped Project Coding Lessons (Read-Only, Nyx)" + nyx_section) <= 800

        # 2. Unrelated coding worker gets ZERO Nyx injection
        rec_zero = orch.spawn_worker(
            WorkerSpec(
                title="Tune UI palette colors",
                prompt="Adjust hover contrast in color palette constants.",
                worker_role="builder",
                workspace_isolation="worktree",
                write_scope=["src/ui/palette.py"],
            ),
            thread_id="t-worker-nyx",
        )
        orch.check_workers(
            thread_id="t-worker-nyx",
            worker_ids=[rec_zero.worker_id],
            wait=True,
            wait_for="all",
            wait_timeout_s=10.0,
        )
        assert len(driver.requests) == 2
        req_zero = driver.requests[1]
        assert req_zero.strip_olympus_home is True
        assert "### Scoped Project Coding Lessons (Read-Only, Nyx)" not in req_zero.system_prompt
        assert matched_lesson.lesson_id not in req_zero.system_prompt

        spawn_events = [
            e
            for e in store.list_events(rec_match.run_id)
            if e.event_type == "hermes.worker_spawned"
        ]
        by_worker = {e.payload["worker_id"]: e.payload for e in spawn_events}
        assert by_worker[rec_match.worker_id]["nyx_worker_lesson_ids"] == [
            matched_lesson.lesson_id
        ]
        assert 0 < by_worker[rec_match.worker_id]["nyx_worker_context_chars"] <= 800
        assert by_worker[rec_zero.worker_id]["nyx_worker_lesson_ids"] == []
        assert by_worker[rec_zero.worker_id]["nyx_worker_context_chars"] == 0
    finally:
        orch.shutdown()


# ---------------------------------------------------------------------------
# L2.5 Argus (100% Cold-Start Zero-Nyx Invariant)
# ---------------------------------------------------------------------------


def test_l25_argus_verification_runner_has_zero_nyx_imports_or_references() -> None:
    """Static AST + source invariant: verification_runner.py never touches Nyx/memory."""
    runner_path = REPO_ROOT / "src" / "olympus" / "harness" / "verification_runner.py"
    source = runner_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(runner_path))

    imported_modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.append(node.module)

    assert not any(
        mod == "olympus.memory" or mod.startswith("olympus.memory.") for mod in imported_modules
    )
    assert "NyxVault" not in source
    assert "olympus.memory" not in source
    assert "profile.md" not in source


def test_l25_argus_verifier_worker_stays_cold_start_zero_nyx_even_on_exact_match(
    tmp_path: Path,
) -> None:
    """Runtime invariant: worker_role='verifier' gets zero Nyx lessons even on exact match."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    exact_lesson, _ = vault.upsert_lesson(
        title="SQLite store.py WAL lock rule",
        trigger="Editing src/core/store.py database transactions",
        rule="Configure PRAGMA busy_timeout=15000 before opening write transactions in store.py.",
        project_slug="demo-proj",
        tags=["sqlite", "coding"],
        grounding_refs=["src/core/store.py"],
        date_str="2026-12-29",
    )

    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")
    driver = _RecordingWorkerDriver()
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(
            worker_driver="fake_ext",
            reviewer_driver="fake_ext",
        ),
        driver_registry=DriverRegistry(drivers={"fake_ext": driver}),
        config=WorkerOrchestratorConfig(enable_holdout_isolation=False),
        project_slug="demo-proj",
        olympus_home=home,
    )
    try:
        rec = orch.spawn_worker(
            WorkerSpec(
                title="Verify SQLite store lock fix",
                prompt="Independently verify SQLite WAL lock handling in src/core/store.py.",
                worker_role="verifier",
                workspace_isolation="worktree",
                write_scope=["src/core/store.py"],
            ),
            thread_id="t-verifier-cold-start",
        )
        orch.check_workers(
            thread_id="t-verifier-cold-start",
            worker_ids=[rec.worker_id],
            wait=True,
            wait_for="all",
            wait_timeout_s=10.0,
        )

        assert len(driver.requests) == 1
        req = driver.requests[0]
        assert "### Scoped Project Coding Lessons (Read-Only, Nyx)" not in req.system_prompt
        assert exact_lesson.lesson_id not in req.system_prompt
        assert "PRAGMA busy_timeout=15000" not in req.system_prompt

        spawn_events = [
            e
            for e in store.list_events(rec.run_id)
            if e.event_type == "hermes.worker_spawned"
        ]
        assert len(spawn_events) == 1
        assert spawn_events[0].payload["nyx_worker_lesson_ids"] == []
        assert spawn_events[0].payload["nyx_worker_context_chars"] == 0
    finally:
        orch.shutdown()


def test_l15_council_cjk_adjacent_ascii_boundaries_and_ruling_preservation(
    tmp_path: Path,
) -> None:
    """CJK-adjacent English toolchain/ruling tokens must match without spaces."""
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    coding_zh, _ = vault.upsert_lesson(
        title="回归门禁",
        trigger="修复pyproject.toml依赖冲突后",
        rule="提交前运行pytest检查并开启sqlite3配置",
        project_slug="blacknote",
        date_str="2026-12-29",
    )
    ruling_zh, _ = vault.upsert_lesson(
        title="保存流程约束",
        trigger="遵循user ruling要求处理保存动作",
        rule="保存时禁止自动触发pnpm构建",
        project_slug="blacknote",
        tags=["pnpm"],
        date_str="2026-12-29",
    )

    assert classify_lesson_layer(coding_zh) == "coding_or_toolchain"
    assert not is_council_eligible_lesson(coding_zh)
    assert classify_lesson_layer(ruling_zh) == "product_or_ruling"
    assert is_council_eligible_lesson(ruling_zh)

    bundle = build_align_nyx_context(vault, project_slug="blacknote", query="保存流程")
    assert coding_zh.lesson_id in bundle.filtered_out_lesson_ids
    assert coding_zh.lesson_id not in bundle.lesson_ids
    assert ruling_zh.lesson_id in bundle.lesson_ids

    pre_rendered = (
        "### Project Active Lessons\n"
        "- [L-20261229-zh-wal] 开启sqlite3的WAL并在worktree中执行pnpm与pytest检查\n"
        "- [L-20261229-zh-ruling] 遵循user ruling要求，保存时禁止自动触发pnpm\n"
    )
    cleaned, removed = filter_council_rendered_brief(pre_rendered)
    assert removed == ["L-20261229-zh-wal"]
    assert "L-20261229-zh-wal" not in cleaned
    assert "L-20261229-zh-ruling" in cleaned


def test_l2_worker_camelcase_symmetry_and_read_side_secret_redaction(
    tmp_path: Path,
) -> None:
    """CamelCase lessons match lowercase task descriptions; hand-edited secrets are redacted."""
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    camel_lesson, path = vault.upsert_lesson(
        title="WalletController reconciliation lock",
        trigger="Updating WalletController settlement batch",
        rule="Guard WalletController mutations with an explicit idempotency key.",
        project_slug="fintech",
        tags=["coding"],
        date_str="2026-12-29",
    )

    # Simulate manual disk edit introducing a secret token after upsert
    raw_md = path.read_text(encoding="utf-8")
    path.write_text(
        raw_md.replace(
            "idempotency key.",
            "idempotency key sk-proj-abcdefghijklmnopqrstuvwxyz123456.",
        ),
        encoding="utf-8",
    )

    bundle = build_worker_nyx_context(
        vault,
        project_slug="fintech",
        task_prompt="Fix wallet controller retry duplicate charge",
    )
    assert camel_lesson.lesson_id in bundle.lesson_ids
    assert "sk-proj-abcdefghijklmnopqrstuvwxyz123456" not in bundle.rendered_brief
    assert "[REDACTED_SECRET]" in bundle.rendered_brief
    assert len(bundle.rendered_brief) <= 800

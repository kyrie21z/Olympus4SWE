"""Unit tests for Nyx Align injection, Zeus recall scoping/archive filtering, and freshness."""

from __future__ import annotations

import json
import sqlite3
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
    HumanDecisionFork,
    HumanDecisionOption,
    PeerDebateMessage,
    RequirementItem,
    ResolvedConflict,
    RunMode,
    SpecialistFinding,
    SpecialistReport,
    SpecStatus,
)
from olympus.core.global_context import (
    GlobalContextStore,
    extract_fresh_project_context,
)
from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    VerificationFinding,
    VerificationItemResult,
    VerificationReceipt,
    VerificationVerdict,
)
from olympus.harness.driver import AgentDriver, DriverTurnRequest, TurnOutcome
from olympus.memory import (
    MAX_RECENT_VERIFIED_DELIVERIES,
    MAX_RULING_PREFERENCES,
    NyxIndex,
    NyxVault,
    build_align_nyx_context,
    build_gated_recall_bundle,
    build_lessons_map_snippet,
    capture_verified_delivery,
    distill_pending_overrides,
    hybrid_search,
)
from olympus.memory.retrieval import _TranscriptIndex
from olympus.providers.base import MockLLMProvider
from olympus.session.zeus import (
    ZeusConfig,
    ZeusService,
    ZeusToolkit,
    _build_align_nyx_metadata,
)
from olympus.stages.four_agent_align import run_four_agent_round


def _make_receipt(
    *,
    project_slug: str,
    run_id: str,
    receipt_id: str,
    verdict: VerificationVerdict = "pass",
    round_index: int = 1,
    findings: list[VerificationFinding] | None = None,
) -> VerificationReceipt:
    return VerificationReceipt(
        receipt_id=receipt_id,
        run_id=run_id,
        project_slug=project_slug,
        round_index=round_index,
        verdict=verdict,
        summary="All checks passed",
        items=[
            VerificationItemResult(
                item_id=f"crit-{idx}",
                source="acceptance_spec",
                title=f"Check {idx}",
                status="passed",
                evidence_ref=f"artifacts/check-{idx}.log",
            )
            for idx in range(1, 4)
        ],
        findings=findings or [],
        acceptance_total=3,
        acceptance_passed=3,
        acceptance_failed=0,
        holdout_total=1,
        holdout_passed=1,
        holdout_failed=0,
    )


class _RecordingFourAgentDriver(AgentDriver):
    """Deterministic fake driver capturing every prompt sent to Captain and all 3 specialists."""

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
        sys_prompt = request.system_prompt
        self.prompts_by_step.append((sys_prompt, prompt))

        if "CaptainPlan" in prompt:
            payload = CaptainPlan(
                problem_framing="Align MVP requirements clearly",
                key_tensions=["Scope vs simplicity"],
                mandates=[
                    AgentMandate(
                        role="researcher",
                        mission="Map core user workflow",
                        focus_questions=["What are main flows?"],
                    ),
                    AgentMandate(
                        role="logician",
                        mission="Check business rules",
                        focus_questions=["What permissions apply?"],
                    ),
                    AgentMandate(
                        role="contrarian",
                        mission="Challenge bloat",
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
                headline=f"{role} checked requirements",
                findings=[
                    SpecialistFinding(
                        finding_id=f"{role[:3].upper()}-1",
                        title=f"{role} key finding",
                        detail="Concrete product requirement observation.",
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
                            claim="Aligned on user-facing boundary",
                            reasoning="Confirmed with peer report.",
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
                goal="Deliver clean local-first markdown notes",
                deliverable_kind=DeliverableKind.WEB_APP,
                observable_surfaces=["Notes list and editor page"],
                actors=["Author"],
                test_seams=["Create and persist a note"],
                requirements=[
                    RequirementItem(
                        id="R1",
                        actor="Author",
                        description="Users can create and edit local markdown notes",
                        ears_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                pattern=EarsPattern.EVENT_DRIVEN,
                                condition="Author saves a note",
                                outcome="Updated note persists to disk",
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
                    "executive_summary": "Focused local-first note MVP aligned cleanly.",
                    "resolved_conflicts": [
                        ResolvedConflict(
                            conflict_id="RC-1",
                            topic="Offline storage",
                            parties=["researcher", "logician"],
                            resolution="Store notes locally on disk",
                            rationale="Matches user preference for zero cloud lock-in",
                        ).model_dump(mode="json")
                    ],
                    "pending_decisions": [
                        HumanDecisionFork(
                            decision_id="HD-1",
                            topic="Tag editing UX",
                            parties=["contrarian", "researcher"],
                            why_human_must_decide="Trade-off between speed and taxonomy control",
                            options=[
                                HumanDecisionOption(
                                    option_id="opt_a",
                                    label="Inline hashtags",
                                    summary="Fast",
                                    supported_by=["contrarian"],
                                    recommended=True,
                                ),
                                HumanDecisionOption(
                                    option_id="opt_b",
                                    label="Sidebar tags",
                                    summary="Structured",
                                    supported_by=["researcher"],
                                ),
                            ],
                        ).model_dump(mode="json")
                    ],
                    "adopted_insights": ["Keep v1 local-first"],
                    "resolved_decisions": [],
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


# ---- Fix 1: Four-Agent Align Read-Only Nyx Context Injection --------------


def test_build_align_nyx_context_strict_budget_and_exclusions_and_readonly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix 1: <=2000 chars, only 3 requirements sources, zero forbidden leaks, zero disk writes."""
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    # Seed project context with oversized legacy notes ABOVE Summary/Rulings/Deliveries
    vault.write_project(
        "blacknote",
        "\n".join(
            [
                "# Blacknote",
                "",
                "- Slug: `blacknote`",
                "",
                "## Summary",
                "",
                "Local-first markdown notebook for rapid research capture.",
                "",
                "## Verbose Legacy Notes",
                "",
                "LEGACY_NOISE " * 180,
                "",
                "## Ruling Preferences",
                "",
                "- **2026-12-28** | Always confirm destructive note deletion.",
                "",
                "## Recent Verified Deliveries",
                "",
                "- **2026-12-28** | Ship instant markdown preview | "
                "files: 2 (`src/editor.tsx`) | verified: 4/4 | `a1b2c3d`",
            ]
        ),
    )

    # Seed oversized profile.md (> 600 chars)
    vault.write_profile("Prefer Chinese explanations and minimal local-first UX. " * 25)

    # Seed forbidden sources: handoff.md, skills/, other project's lesson, global, retired
    vault.write_handoff("# Handoff\nFORBIDDEN_HANDOFF_SECRET_TOKEN")
    skills_dir = home / "context" / "skills" / "demo-skill"
    skills_dir.mkdir(parents=True, exist_ok=True)
    (skills_dir / "SKILL.md").write_text("FORBIDDEN_SKILL_SECRET_TOKEN", encoding="utf-8")

    # 4 active lessons in blacknote (cap at Top 3, title + 1-sentence core rule, no long body)
    created_bn_ids: list[str] = []
    for idx in range(1, 5):
        rec, _ = vault.upsert_lesson(
            title=f"Blacknote boundary rule #{idx}",
            trigger=f"When designing note flow #{idx}",
            rule=(
                f"Never auto-delete drafts on tab close for case #{idx}. "
                f"Second sentence should be stripped for compactness #{idx}."
            ),
            project_slug="blacknote",
            body=f"FORBIDDEN_LONG_LOG_BODY_{idx} " * 40,
            date_str=f"2026-12-2{idx}",
        )
        created_bn_ids.append(rec.lesson_id)

    # Retired lesson in blacknote (must be excluded)
    retired_rec, _ = vault.upsert_lesson(
        title="Retired blacknote rule",
        trigger="Old flow",
        rule="FORBIDDEN_RETIRED_LESSON_RULE",
        project_slug="blacknote",
        date_str="2026-12-10",
    )
    vault.retire_lesson(retired_rec.lesson_id, reason="obsolete")

    # Other project lesson and global lesson (both must be excluded)
    vault.upsert_lesson(
        title="Rednode billing pitfall",
        trigger="Billing",
        rule="FORBIDDEN_OTHER_PROJECT_LESSON",
        project_slug="rednode",
        date_str="2026-12-27",
    )
    vault.upsert_lesson(
        title="Global CLI note",
        trigger="CLI",
        rule="FORBIDDEN_GLOBAL_LESSON",
        project_slug=None,
        date_str="2026-12-27",
    )

    # Guard: must NEVER rebuild FTS or transcript indexes
    def _forbid_rebuild(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("build_align_nyx_context must never rebuild any SQLite index")

    monkeypatch.setattr(NyxIndex, "rebuild", _forbid_rebuild)
    monkeypatch.setattr(_TranscriptIndex, "_rebuild", _forbid_rebuild)

    bundle = build_align_nyx_context(
        vault,
        project_slug="blacknote",
        query="note flow #2 deletion UX",
        max_chars=2_000,
        profile_max_chars=600,
        max_lessons=3,
    )

    assert len(bundle.rendered_brief) <= 2_000
    assert bundle.total_chars == len(bundle.rendered_brief)
    assert len(bundle.profile_excerpt) <= 600
    assert len(bundle.lesson_ids) == 3
    assert set(bundle.lesson_ids).issubset(set(created_bn_ids))
    # Query-matched lesson #2 should be ranked into Top-3
    assert created_bn_ids[1] in bundle.lesson_ids

    # High-signal content present (including latest delivery despite huge legacy notes!)
    assert "Local-first markdown notebook" in bundle.rendered_brief
    assert "Always confirm destructive note deletion." in bundle.rendered_brief
    assert "Ship instant markdown preview" in bundle.rendered_brief
    assert "Prefer Chinese explanations" in bundle.rendered_brief

    # Forbidden content strictly absent
    assert "FORBIDDEN_HANDOFF_SECRET_TOKEN" not in bundle.rendered_brief
    assert "FORBIDDEN_SKILL_SECRET_TOKEN" not in bundle.rendered_brief
    assert "FORBIDDEN_OTHER_PROJECT_LESSON" not in bundle.rendered_brief
    assert "FORBIDDEN_GLOBAL_LESSON" not in bundle.rendered_brief
    assert "FORBIDDEN_RETIRED_LESSON_RULE" not in bundle.rendered_brief
    assert "FORBIDDEN_LONG_LOG_BODY_" not in bundle.rendered_brief
    assert "Second sentence should be stripped" not in bundle.rendered_brief

    # No SQLite index files created
    assert not vault.index_db_path.exists()
    assert not (vault.index_dir / "nyx_transcripts_fts.sqlite").exists()

    meta = bundle.to_meta()
    assert meta["nyx_context_injected"] is True
    assert meta["nyx_context_chars"] == len(bundle.rendered_brief)
    assert meta["nyx_lesson_ids"] == bundle.lesson_ids

    # Empty profile.md is skipped cleanly
    vault.profile_path.unlink()
    bundle_no_profile = build_align_nyx_context(vault, project_slug="blacknote")
    assert bundle_no_profile.profile_excerpt == ""
    assert "Global User Preferences" not in bundle_no_profile.rendered_brief
    assert len(bundle_no_profile.rendered_brief) <= 2_000


def test_four_agent_align_injects_nyx_context_to_all_4_agents_and_emits_audit_events(
    tmp_path: Path,
) -> None:
    """Fix 1: Captain + 3 experts receive read-only Nyx block & boundary rule; events audited."""
    ws = tmp_path / "repo"
    ws.mkdir()
    store = RunStore(tmp_path / "olympus.db")
    seed_spec = GoalSpec(
        spec_id="spec-align-nyx",
        version=1,
        status=SpecStatus.DRAFT,
        goal="Add local markdown note tagging",
        requirements=[
            RequirementItem(
                id="R0",
                actor="Author",
                description="Seed",
                ears_criteria=[
                    AcceptanceCriterion(
                        id="AC-0",
                        pattern=EarsPattern.EVENT_DRIVEN,
                        condition="Author opens notes",
                        outcome="Notes list renders",
                    )
                ],
            ),
        ],
    )
    run_id = store.create_run(
        title="Align Nyx Test",
        mode=RunMode.EXECUTION,
        workflow_name="spec_deliberate",
        workspace_root=ws,
    )
    store.save_spec(run_id, seed_spec, actor="test")

    # Persist metadata via session.started (simulating Zeus -> Hermes -> SessionRunner wiring)
    home = tmp_path / "home"
    vault = NyxVault(home)
    vault.write_project(
        "blacknote",
        "# Blacknote\n\n## Summary\n\nLocal notes app.\n\n"
        "## Recent Verified Deliveries\n\n"
        "- **2026-12-28** | Ship search | files: 1 | verified: 2/2 | `1234567`\n",
    )
    rec, _ = vault.upsert_lesson(
        title="Preserve unsaved drafts",
        trigger="Draft editing",
        rule="Never discard unsaved drafts when switching notes.",
        project_slug="blacknote",
        date_str="2026-12-28",
    )
    nyx_meta = _build_align_nyx_metadata(
        home, project_slug="blacknote", query="Add local markdown note tagging"
    )
    assert "nyx_align_context" in nyx_meta
    store.append_event(
        run_id=run_id,
        stage="session",
        event_type="session.started",
        actor="session",
        payload={"workflow": "spec_deliberate", "metadata": nyx_meta},
    )

    driver = _RecordingFourAgentDriver(spec_id="spec-align-nyx")
    run_four_agent_round(
        store=store,
        run_id=run_id,
        workspace_root=ws,
        trace_dir=tmp_path / "traces",
        resolve_role_driver=lambda _role: (driver, "mock-align"),
        raw_goal="Add local markdown note tagging",
        constraints=["Keep offline-first"],
        spec=seed_spec,
        workspace_mode="greenfield",
    )

    # 8 turns total: Step 1 Captain + Step 2 (3) + Step 3 (3) + Step 4 Captain
    assert len(driver.prompts_by_step) == 8
    for _sys_prompt, user_prompt in driver.prompts_by_step:
        assert "=== READ-ONLY NYX REQUIREMENTS CONTEXT ===" in user_prompt
        assert "严禁借此在需求期提前设计底层实现架构" in user_prompt
        assert "Preserve unsaved drafts" in user_prompt
        assert "Ship search" in user_prompt

    events = store.list_events(run_id)
    started = [e for e in events if e.event_type == "deliberation.round_started"][-1]
    completed = [e for e in events if e.event_type == "deliberation.round_completed"][-1]
    for ev in (started, completed):
        assert ev.payload["nyx_context_injected"] is True
        assert 0 < ev.payload["nyx_context_chars"] <= 2_000
        assert ev.payload["nyx_lesson_ids"] == [rec.lesson_id]

    # Backward compatibility when no Nyx context is provided or persisted
    run_id_plain = store.create_run(
        title="Plain Align",
        mode=RunMode.EXECUTION,
        workflow_name="spec_deliberate",
        workspace_root=ws,
    )
    store.save_spec(run_id_plain, seed_spec, actor="test")
    driver_plain = _RecordingFourAgentDriver(spec_id="spec-align-nyx")
    run_four_agent_round(
        store=store,
        run_id=run_id_plain,
        workspace_root=ws,
        trace_dir=tmp_path / "traces",
        resolve_role_driver=lambda _role: (driver_plain, "mock-align"),
        raw_goal="Plain align without Nyx",
        constraints=[],
        spec=seed_spec,
        workspace_mode="greenfield",
    )
    for _sys_prompt, user_prompt in driver_plain.prompts_by_step:
        assert "=== READ-ONLY NYX REQUIREMENTS CONTEXT ===" not in user_prompt
    plain_started = [
        e for e in store.list_events(run_id_plain) if e.event_type == "deliberation.round_started"
    ][-1]
    assert plain_started.payload["nyx_context_injected"] is False
    assert plain_started.payload["nyx_context_chars"] == 0
    assert plain_started.payload["nyx_lesson_ids"] == []


# ---- Fix 2: Zeus Recall Scoping + Archived Exclusion + FTS Refresh --------


def test_zeus_recall_scopes_to_bound_project_and_excludes_archived_unless_named(
    tmp_path: Path,
) -> None:
    """Fix 2: Zeus passes bound project_slug & excludes archived unless explicitly named."""
    home = tmp_path / "olympus-home"
    alpha_root = tmp_path / "repos" / "alpha"
    beta_root = tmp_path / "repos" / "beta"
    rednode_root = tmp_path / "repos" / "rednode"
    for root in (alpha_root, beta_root, rednode_root):
        root.mkdir(parents=True)

    service = ZeusService(
        provider=MockLLMProvider([]),
        config=ZeusConfig(olympus_home=home, record_only=True),
    )
    try:
        service.provisioner.register_project(
            name="Alpha", slug="alpha", root_path=alpha_root
        )
        service.provisioner.register_project(
            name="Beta", slug="beta", root_path=beta_root
        )
        service.provisioner.register_project(
            name="Rednode", slug="rednode", root_path=rednode_root
        )
        service.provisioner.archive_project("rednode")

        # Seed lessons across alpha, beta, and archived rednode sharing keyword "webhook"
        l_alpha, _ = service.memory_vault.upsert_lesson(
            title="Alpha webhook signature",
            trigger="When configuring alpha webhook endpoints",
            rule="Verify HMAC-SHA256 webhook signature on alpha.",
            project_slug="alpha",
            date_str="2026-12-28",
        )
        l_beta, _ = service.memory_vault.upsert_lesson(
            title="Beta webhook queue",
            trigger="When configuring beta webhook retries",
            rule="Use exponential backoff for beta webhook retries.",
            project_slug="beta",
            date_str="2026-12-28",
        )
        l_red, _ = service.memory_vault.upsert_lesson(
            title="Rednode archived webhook",
            trigger="When configuring rednode webhook alerts",
            rule="Legacy rednode webhook alert threshold is 500ms.",
            project_slug="rednode",
            date_str="2026-12-28",
        )
        service.memory_index.rebuild()

        # Direct retrieval layer test: archived excluded by default
        hits_default = hybrid_search(
            service.memory_vault,
            "webhook",
            sources=("memory",),
            modes=("fts5", "grep"),
            excluded_project_slugs={"rednode"},
            index=service.memory_index,
        )
        assert all(h.project_slug != "rednode" for h in hits_default)
        assert l_red.lesson_id not in build_lessons_map_snippet(
            service.memory_vault, excluded_project_slugs={"rednode"}
        )

        # Explicitly targeting archived slug overrides exclusion
        hits_explicit = hybrid_search(
            service.memory_vault,
            "webhook",
            sources=("memory",),
            modes=("fts5", "grep"),
            project_slug="rednode",
            excluded_project_slugs={"rednode"},
            index=service.memory_index,
        )
        assert any(h.project_slug == "rednode" for h in hits_explicit)

        # Direct gated recall bundle test: excludes archived rednode
        gated = build_gated_recall_bundle(
            service.memory_vault,
            query="检查 webhook 配置",
            project_slug="alpha",
            excluded_project_slugs={"rednode"},
            index=service.memory_index,
        )
        assert gated.project_slug == "alpha"
        assert all(h.project_slug != "rednode" for h in gated.lessons)
        assert l_red.lesson_id not in gated.lessons_map_snippet

        # Bound session on alpha: Zeus context includes alpha lesson, excludes beta & rednode
        thread = service.store.get_or_create_zeus_thread()
        alpha_proj = service.store.find_project("alpha")
        assert alpha_proj is not None
        bound_ctx = service._build_context_preamble(
            thread=thread,
            recall_query="检查 webhook 配置",
            resolved_project=alpha_proj,
        )
        assert l_alpha.lesson_id in bound_ctx
        assert l_beta.lesson_id not in bound_ctx
        assert l_red.lesson_id not in bound_ctx

        # Unbound session without mentioning rednode: skips archived rednode
        unbound_ctx = service._build_context_preamble(
            thread=thread,
            recall_query="检查 webhook 配置",
            resolved_project=None,
        )
        assert l_alpha.lesson_id in unbound_ctx
        assert l_beta.lesson_id in unbound_ctx
        assert l_red.lesson_id not in unbound_ctx

        # Unbound session explicitly naming rednode: includes rednode
        named_archived_ctx = service._build_context_preamble(
            thread=thread,
            recall_query="查一下 rednode 的 webhook 配置",
            resolved_project=None,
        )
        assert l_red.lesson_id in named_archived_ctx

        # Tool-level recall_memory defaults to self.bound_project when project_slug is omitted
        tk_alpha = ZeusToolkit(
            service=service,
            thread_id=thread.thread_id,
            user_message_id="zmsg-recall-alpha",
            initial_project=alpha_proj,
        )
        res_tk_alpha = json.loads(
            tk_alpha.execute("recall_memory", {"query": "webhook", "sources": ["memory"]})
        )
        assert res_tk_alpha["ok"] is True
        alpha_hit_slugs = {h["project_slug"] for h in res_tk_alpha["hits"]}
        assert "alpha" in alpha_hit_slugs
        assert "beta" not in alpha_hit_slugs
        assert "rednode" not in alpha_hit_slugs

        # Explicit cross-project wildcard still excludes archived rednode unless named
        res_tk_all = json.loads(
            tk_alpha.execute(
                "recall_memory",
                {"query": "webhook", "sources": ["memory"], "project_slug": "all"},
            )
        )
        assert res_tk_all["ok"] is True
        all_hit_slugs = {h["project_slug"] for h in res_tk_all["hits"]}
        assert {"alpha", "beta"}.issubset(all_hit_slugs)
        assert "rednode" not in all_hit_slugs

        # Bound to archived rednode: recall_memory without project_slug keeps rednode visible
        rednode_proj = service.store.find_project("rednode")
        assert rednode_proj is not None
        tk_red = ZeusToolkit(
            service=service,
            thread_id=thread.thread_id,
            user_message_id="zmsg-recall-red",
            initial_project=rednode_proj,
        )
        res_tk_red = json.loads(
            tk_red.execute("recall_memory", {"query": "webhook", "sources": ["memory"]})
        )
        assert res_tk_red["ok"] is True
        red_hit_slugs = {h["project_slug"] for h in res_tk_red["hits"]}
        assert "rednode" in red_hit_slugs
        assert "alpha" not in red_hit_slugs
        assert "beta" not in red_hit_slugs
    finally:
        service.close()


def test_update_global_context_refreshes_markdown_fts_without_touching_transcripts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix 2: Writing profile or project refreshes nyx_fts.sqlite immediately; never transcripts."""
    home = tmp_path / "olympus-home"
    proj_root = tmp_path / "repos" / "omega"
    proj_root.mkdir(parents=True)

    service = ZeusService(
        provider=MockLLMProvider([]),
        config=ZeusConfig(olympus_home=home, record_only=True),
    )
    try:
        service.provisioner.register_project(
            name="Omega", slug="omega", root_path=proj_root
        )
        # Prime nyx_fts.sqlite once so staleness would be observable if not refreshed
        service.memory_index.rebuild()
        assert service.memory_vault.index_db_path.is_file()

        def _forbid_transcript_rebuild(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("update_global_context must never rebuild nyx_transcripts_fts")

        monkeypatch.setattr(_TranscriptIndex, "_rebuild", _forbid_transcript_rebuild)

        executor = ZeusToolkit(
            service=service,
            thread_id=service.store.get_or_create_zeus_thread().thread_id,
            user_message_id="zmsg-test-refresh",
        )

        # 1. Write profile -> immediately indexed in nyx_fts.sqlite (direct SQLite FTS5)
        res_prof = json.loads(
            executor.execute(
                "update_global_context",
                {
                    "target": "profile",
                    "mode": "replace",
                    "content": (
                        "# User Profile\n\n"
                        "Always enable strict_quantum_guardrail in builds.\n"
                    ),
                },
            )
        )
        assert res_prof["ok"] is True

        # 2. Write project -> immediately indexed in nyx_fts.sqlite
        res_proj = json.loads(
            executor.execute(
                "update_global_context",
                {
                    "target": "project",
                    "project_slug": "omega",
                    "mode": "replace",
                    "content": "# Omega\n\n## Summary\n\nUses hyper_obsidian_cache engine.\n",
                },
            )
        )
        assert res_proj["ok"] is True

        # Verify directly inside nyx_fts.sqlite (no lazy rebuild!) that both terms exist
        conn = sqlite3.connect(str(service.memory_vault.index_db_path))
        try:
            prof_rows = conn.execute(
                "SELECT doc_id FROM nyx_fts WHERE nyx_fts MATCH ?",
                ('"strict_quantum_guardrail"',),
            ).fetchall()
            proj_rows = conn.execute(
                "SELECT doc_id FROM nyx_fts WHERE nyx_fts MATCH ?",
                ('"hyper_obsidian_cache"',),
            ).fetchall()
        finally:
            conn.close()
        assert any(r[0] == "profile" for r in prof_rows)
        assert any(r[0] == "project:omega" for r in proj_rows)
        assert not (service.memory_vault.index_dir / "nyx_transcripts_fts.sqlite").exists()
    finally:
        service.close()


# ---- Fix 3: Rolling Cap 5, Denoising, Idempotency & Fresh Read ------------


def test_project_context_rolling_cap_5_denoised_idempotent_and_fresh_read(
    tmp_path: Path,
) -> None:
    """Fix 3: 8 deliveries + 8 overrides -> newest 5 each, denoised, idempotent, fresh read."""
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    # Pre-seed a legacy-format delivery & ruling bullet to verify backward-compatible dedup
    vault.write_project(
        "nova",
        "# Nova\n\n- Slug: `nova`\n\n## Summary\n\nNova core service.\n\n"
        "## Ruling Preferences\n\n"
        "- **2026-12-20** | Legacy rule keep concise "
        "(`override:ovr-legacy`, `escalation:esc-0`)\n\n"
        "## Recent Verified Deliveries\n\n"
        "- **2026-12-20** | Legacy delivery | files: 1 (`a.py`) | "
        "receipt: `vrcpt-legacy` (`run:run-legacy`) | verified: 1/1 | "
        "commit: `111111111111` | verdict: PASS\n",
    )

    # Replaying legacy delivery is strictly deduplicated
    legacy_r = _make_receipt(
        project_slug="nova", run_id="run-legacy", receipt_id="vrcpt-legacy"
    )
    legacy_res = capture_verified_delivery(
        vault,
        receipt=legacy_r,
        goal_summary="Legacy delivery",
        changed_files=["a.py"],
        commit_sha="111111111111",
        date_str="2026-12-20",
    )
    assert legacy_res.deduplicated is True
    assert legacy_res.project_updated is False

    # Write 8 new verified deliveries
    receipts: list[VerificationReceipt] = []
    for idx in range(1, 9):
        r = _make_receipt(
            project_slug="nova",
            run_id=f"run-nova-{idx}",
            receipt_id=f"vrcpt-nova-{idx}",
        )
        receipts.append(r)
        res = capture_verified_delivery(
            vault,
            receipt=r,
            goal_summary=f"Ship milestone #{idx}",
            changed_files=[f"src/m{idx}.py"],
            commit_sha=f"{idx:012x}",
            consume_pending_overrides=False,
            date_str="2026-12-28",
        )
        assert res.project_updated is True
        assert res.deduplicated is False

    # Replay rolled-out #1 AND newest #8 -> both 100% idempotent
    for replay_idx in (0, 7):
        rep = capture_verified_delivery(
            vault,
            receipt=receipts[replay_idx],
            goal_summary=f"Ship milestone #{replay_idx + 1}",
            changed_files=[f"src/m{replay_idx + 1}.py"],
            commit_sha=f"{replay_idx + 1:012x}",
            consume_pending_overrides=False,
            date_str="2026-12-28",
        )
        assert rep.deduplicated is True
        assert rep.project_updated is False

    # Write 8 distinct ruling overrides
    for idx in range(1, 9):
        vault.record_ruling_override(
            escalation_id=f"esc-nova-{idx}",
            project_slug="nova",
            user_reason=f"Reason #{idx}",
            preferred_rule=f"Enforce boundary policy #{idx}.",
        )
    ovr_res = distill_pending_overrides(vault, date_str="2026-12-28")
    assert len(ovr_res.processed_override_ids) == 8

    # Re-record duplicate text override (same rule as #8) -> content-hash/bullet dedup prevents dup
    vault.record_ruling_override(
        escalation_id="esc-nova-dup",
        project_slug="nova",
        user_reason="Repeat #8",
        preferred_rule="Enforce boundary policy #8.",
    )
    dup_res = distill_pending_overrides(vault, date_str="2026-12-28")
    assert "nova" not in dup_res.updated_projects

    doc = vault.read_project("nova")
    # Inspect Recent Verified Deliveries section
    delivery_section = doc.split("## Recent Verified Deliveries", 1)[1]
    delivery_bullets = [
        line for line in delivery_section.splitlines() if line.startswith("- **")
    ]
    assert len(delivery_bullets) == MAX_RECENT_VERIFIED_DELIVERIES == 5
    assert "Ship milestone #8" in delivery_bullets[0]
    assert "Ship milestone #4" in delivery_bullets[-1]
    assert "Ship milestone #3" not in delivery_section
    assert "receipt:" not in delivery_section
    assert "run:run-nova-" not in delivery_section
    # 7-char sha format check
    assert "`0000000`" in delivery_bullets[0]

    # Inspect Ruling Preferences section
    ruling_section = doc.split("## Ruling Preferences", 1)[1].split("## ", 1)[0]
    ruling_bullets = [
        line for line in ruling_section.splitlines() if line.startswith("- **")
    ]
    assert len(ruling_bullets) == MAX_RULING_PREFERENCES == 5
    assert "Enforce boundary policy #8." in ruling_bullets[0]
    assert "Enforce boundary policy #4." in ruling_bullets[-1]
    assert "Enforce boundary policy #3." not in ruling_section
    assert "override:ovr-" not in ruling_section
    assert "escalation:esc-" not in ruling_section

    # Freshness-preserving read NEVER chops off latest delivery even with huge preceding sections
    bloated_doc = "\n".join(
        [
            "# Nova",
            "",
            "- Slug: `nova`",
            "",
            "## Summary",
            "",
            "Nova core service summary. " + ("DETAIL " * 260),
            "",
            "## Old Scratch Notes",
            "",
            "OLD_SCRATCH_BLOCK " * 200,
            "",
            "## Ruling Preferences",
            "",
            *ruling_bullets,
            "",
            "## Recent Verified Deliveries",
            "",
            *delivery_bullets,
            "",
        ]
    )
    assert len(bloated_doc) > 4_000
    fresh = extract_fresh_project_context(bloated_doc, max_chars=2_000)
    assert len(fresh) <= 2_000
    assert "## Summary" in fresh
    assert "Ship milestone #8" in fresh
    assert "Enforce boundary policy #8." in fresh
    assert "OLD_SCRATCH_BLOCK" not in fresh

    # Verify GlobalContextStore.read_project_context_fresh and Zeus 2,000-char limit alignment
    ctx_store = GlobalContextStore(home)
    ctx_store.write_project_context("nova", bloated_doc, mode="replace")
    fresh_from_store = ctx_store.read_project_context_fresh("nova", max_chars=2_000)
    assert len(fresh_from_store) <= 2_000
    assert "Ship milestone #8" in fresh_from_store

    # Zeus bound context uses fresh read with 2,000-char budget (not 1,200 naive slice)
    nova_root = tmp_path / "repos" / "nova"
    nova_root.mkdir(parents=True)
    service = ZeusService(
        provider=MockLLMProvider([]),
        config=ZeusConfig(olympus_home=home, record_only=True),
    )
    try:
        service.provisioner.register_project(
            name="Nova", slug="nova", root_path=nova_root
        )
        # Re-write bloated doc (ensure_project_context preserves existing file)
        service.context_store.write_project_context("nova", bloated_doc, mode="replace")
        nova_proj = service.store.find_project("nova")
        assert nova_proj is not None
        thread = service.store.get_or_create_zeus_thread()
        zeus_ctx = service._build_context_preamble(
            thread=thread, recall_query="查看 nova 状态", resolved_project=nova_proj
        )
        assert "Ship milestone #8" in zeus_ctx
        assert "Enforce boundary policy #8." in zeus_ctx
        # Confirm length of Project Summary block is > 1,200 (aligned to 2,000)
        proj_tail = zeus_ctx.split("### Project Summary (projects/nova.md)\n", 1)[1]
        for marker in ("\n\n### Prior Same-Project", "\n\n## Open Escalations", "\n\n## Nyx "):
            if marker in proj_tail:
                proj_tail = proj_tail.split(marker, 1)[0]
        assert 1_200 < len(proj_tail.strip()) <= 2_000

        # Tool-level bind_project_context also uses fresh 2,000-char read (not 1,200 naive slice)
        user_msg = service.store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content="绑定 nova",
        )
        tk_bind = ZeusToolkit(
            service=service,
            thread_id=thread.thread_id,
            user_message_id=user_msg.message_id,
        )
        bind_res = json.loads(
            tk_bind.execute("bind_project_context", {"project_ref": "nova"})
        )
        assert bind_res["ok"] is True
        bound_summary = bind_res["summary_markdown"]
        assert 1_200 < len(bound_summary) <= 2_000
        assert "Ship milestone #8" in bound_summary
        assert "Enforce boundary policy #8." in bound_summary
        assert "OLD_SCRATCH_BLOCK" not in bound_summary
    finally:
        service.close()

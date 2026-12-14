"""Unit tests for Nyx Phase 2: verify_memory gate, read-only harvester, NyxDreamer & CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from olympus.cli.app import app
from olympus.core.contracts import (
    ApprovalDecision,
    ApprovalRecord,
    ApprovalTarget,
    DelegationRecord,
    ProjectRecord,
    RunMode,
)
from olympus.core.global_contracts import EscalationPacket
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.memory import (
    NyxDreamer,
    NyxVault,
    capture_vault_snapshot,
    harvest_dream_signals,
    list_dream_reports,
    restore_vault_snapshot,
    verify_vault,
)
from olympus.providers.types import LLMResponse, MockLLMProvider, UsageStats
from olympus.session.zeus import ZeusConfig, ZeusService


def _llm_json(payload: dict[str, Any]) -> LLMResponse:
    return LLMResponse(
        content=json.dumps(payload, ensure_ascii=False),
        tool_calls=(),
        usage=UsageStats(input_tokens=100, output_tokens=80),
    )


# ---- 1. verify_vault & atomic snapshot/rollback ---------------------------


def test_verify_vault_detects_violations_and_snapshot_restores_exact_bytes(tmp_path: Path) -> None:
    vault = NyxVault(tmp_path / "olympus-home")
    vault.write_profile("Use Chinese for prose. Keep PRs small.")
    vault.write_project("alpha", "Run uv run pytest -q before merging.")
    rec, path = vault.upsert_lesson(
        title="Verify before merge",
        trigger="When preparing a PR",
        rule="Run ruff, mypy, and pytest.",
        project_slug="alpha",
        date_str="2026-12-13",
    )

    clean = verify_vault(vault, baseline_lesson_ids={rec.lesson_id}, strict_profile_budget=True)
    assert clean.passed is True
    assert clean.errors == []
    assert clean.active_lessons == 1

    snapshot = capture_vault_snapshot(vault)

    # Corrupt profile with secret, delete baseline lesson, add stray new lesson
    vault.profile_path.write_text("token=ghp_1234567890abcdefghij1234567890", encoding="utf-8")
    path.unlink()
    stray, stray_path = vault.upsert_lesson(
        title="Stray temporary lesson",
        trigger="Today when debugging",
        rule="Temporary rule.",
        date_str="2026-12-13",
    )

    failed = verify_vault(vault, baseline_lesson_ids=snapshot.lesson_ids)
    assert failed.passed is False
    error_codes = {err.code for err in failed.errors}
    assert "secret_leak" in error_codes
    assert "lesson_deleted" in error_codes
    assert any(w.code == "relative_temporal_reference" for w in failed.warnings)

    # Restore exact pre-mutation state
    restore_vault_snapshot(vault, snapshot)
    assert not stray_path.exists()
    assert path.is_file()
    assert vault.read_profile() == "Use Chinese for prose. Keep PRs small."
    restored = verify_vault(vault, baseline_lesson_ids=snapshot.lesson_ids)
    assert restored.passed is True
    assert stray.lesson_id not in vault.lessons_index_path.read_text(encoding="utf-8")


def test_verify_vault_strict_profile_budget_and_dangling_supersede(tmp_path: Path) -> None:
    vault = NyxVault(tmp_path / "olympus-home")
    vault.write_profile("x" * 2_200)
    rec, path = vault.upsert_lesson(
        title="Rule A",
        trigger="When coding",
        rule="Do A.",
        date_str="2026-12-13",
    )
    # Manually inject a dangling superseded_by reference
    raw = path.read_text(encoding="utf-8").replace(
        "status: active",
        "status: retired\nretired_at: '2026-12-14'\nretired_reason: old\n"
        "superseded_by: L-20261214-does-not-exist",
    )
    path.write_text(raw, encoding="utf-8")

    lenient = verify_vault(vault, strict_profile_budget=False)
    assert lenient.passed is False
    assert any(e.code == "dangling_superseded_by" for e in lenient.errors)
    assert any(w.code == "profile_recommended_budget_exceeded" for w in lenient.warnings)

    strict = verify_vault(vault, strict_profile_budget=True)
    assert any(e.code == "profile_recommended_budget_exceeded" for e in strict.errors)


# ---- 2. Read-only signal harvester ----------------------------------------


def test_harvester_reads_overrides_global_db_and_project_db_without_wal(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    proj_root = tmp_path / "repo-alpha"
    proj_root.mkdir()
    proj_state = home / "projects" / "proj-alpha"
    proj_state.mkdir(parents=True)

    gstore = GlobalStore(home / "global.db")
    project = gstore.create_project(
        ProjectRecord(
            slug="alpha",
            name="Alpha",
            root_path=str(proj_root),
            state_dir=str(proj_state),
            context_path=str(home / "context" / "projects" / "alpha.md"),
        )
    )
    thread = gstore.get_or_create_zeus_thread()
    gstore.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="以后不要用 Codex 了，我已经取消订阅。",
    )
    delegation = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Ship feature",
        )
    )
    esc = gstore.create_escalation(
        EscalationPacket(
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            project_id=project.project_id,
            question_summary="Use flat CLI subcommands?",
            status="applied",
            resolution_source="zeus_auto",
            grounding_refs=["profile.md"],
            profile_rule_suggestion="Keep Olympus CLI subcommands flat under olympus memory.",
        )
    )

    run_store = RunStore(proj_state / "olympus.db")
    run_id = run_store.create_run(title="Test run", mode=RunMode.EXECUTION)
    run_store.record_approval(
        ApprovalRecord(
            run_id=run_id,
            target=ApprovalTarget.GOAL_SPEC,
            target_id="spec-1",
            target_hash="hash-1",
            approver="kyrie",
            decision=ApprovalDecision.REJECTED,
            reason="Missing rollback verification check.",
        )
    )
    h_thread = run_store.get_or_create_hermes_thread(workspace_root=proj_root)
    run_store.append_hermes_message(
        thread_id=h_thread.thread_id,
        role="user",
        content="不要再跑慢速全量测试，先跑 targeted pytest。",
    )

    vault = NyxVault(home)
    ovr, _ = vault.record_ruling_override(
        escalation_id=esc.escalation_id,
        user_reason="Zeus auto-resolved too aggressively without asking.",
        preferred_rule="Escalate public API breaking changes to user.",
        project_slug="alpha",
        original_grounding_refs=["profile.md"],
    )

    signals = harvest_dream_signals(vault, lookback_days=7)
    assert signals
    # Priority 0 override must come first as FB-01
    assert signals[0].signal_id == "FB-01"
    assert signals[0].kind == "zeus_override"
    assert signals[0].override_id == ovr.override_id

    kinds = {s.kind for s in signals}
    assert "escalation_profile_suggestion" in kinds
    assert "approval_rejection" in kinds
    assert "user_feedback" in kinds
    assert any(s.project_slug == "alpha" and s.kind == "approval_rejection" for s in signals)


# ---- 3. Deterministic NyxDreamer + Zeus ruling-override loop --------------


def test_deterministic_dreamer_replaces_overturned_lesson_and_is_idempotent(
    tmp_path: Path,
) -> None:
    home = tmp_path / "olympus-home"
    proj_root = tmp_path / "repo-alpha"
    proj_root.mkdir()

    service = ZeusService(
        provider=MockLLMProvider(responses=[]),
        config=ZeusConfig(olympus_home=home),
    )
    vault = service.memory_vault
    old_lesson, _ = vault.upsert_lesson(
        title="Auto-approve minor schema tweaks",
        trigger="When Hermes asks about minor schema changes",
        rule="Auto-resolve without bothering the user.",
        tags=["schema"],
        date_str="2026-12-12",
    )

    thread = service.get_or_create_thread()
    delegation = service.store.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            kind="project_hermes",
            objective="Migrate schema",
        )
    )
    esc = service.store.create_escalation(
        EscalationPacket(
            delegation_id=delegation.delegation_id,
            zeus_thread_id=thread.thread_id,
            question_summary="Drop optional column?",
            status="applied",
            resolution_source="zeus_auto",
            grounding_refs=[old_lesson.citation],
            ruling_payload={"ruling_message": "Auto-approved schema tweak."},
        )
    )

    ovr, _ = service.record_ruling_override(
        esc.escalation_id,
        reason="Never auto-approve any column drop.",
        preferred_rule="Always escalate schema column drops to the user.",
    )
    assert ovr.original_grounding_refs == [old_lesson.citation]

    dreamer = NyxDreamer(vault, provider=None)

    # Dry-run validates without mutating files or marking override processed
    dry = dreamer.run(dry_run=True, date_str="2026-12-13")
    assert dry.status == "dry_run"
    assert old_lesson.lesson_id in dry.retired_lesson_ids
    assert len(dry.upserted_lesson_ids) == 1
    assert vault.get_lesson(old_lesson.lesson_id) is not None
    old_after_dry = vault.get_lesson(old_lesson.lesson_id)
    assert old_after_dry is not None and old_after_dry.status == "active"
    assert len(vault.list_ruling_overrides(status="pending")) == 1

    # Real run applies replacement + retires old lesson + marks override processed
    applied = dreamer.run(dry_run=False, date_str="2026-12-13")
    assert applied.status == "applied"
    assert applied.verification.passed is True
    assert ovr.override_id in applied.overrides_processed
    assert applied.report_path and Path(applied.report_path).is_file()

    retired_old = vault.get_lesson(old_lesson.lesson_id)
    assert retired_old is not None
    assert retired_old.status == "retired"
    assert retired_old.superseded_by == applied.upserted_lesson_ids[0]

    new_lesson = vault.get_lesson(applied.upserted_lesson_ids[0])
    assert new_lesson is not None
    assert new_lesson.status == "active"
    assert new_lesson.source == "nyx_dream"
    assert "column drops" in new_lesson.rule
    assert vault.list_ruling_overrides(status="pending") == []

    # Second run is idempotent -> no_changes
    second = dreamer.run(dry_run=False, date_str="2026-12-13")
    assert second.status == "no_changes"
    assert len(list_dream_reports(vault, limit=10)) == 2


# ---- 4. LLM-assisted NyxDreamer: FB-xx enforcement & atomic rollback ------


def test_llm_dreamer_applies_valid_plan_and_rolls_back_on_gate_failure(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)
    vault.write_profile("Original concise profile.")
    existing, _ = vault.upsert_lesson(
        title="Existing rule",
        trigger="When reviewing PRs",
        rule="Use Codex for review.",
        date_str="2026-12-10",
    )
    vault.record_ruling_override(
        escalation_id="esc-100",
        user_reason="Codex subscription cancelled; switch reviewer to Gemini Carbon.",
        original_grounding_refs=[existing.citation],
    )

    # Case A: LLM omits mandatory FB-01 triage -> rejected before write, vault untouched
    bad_fb_provider = MockLLMProvider(
        responses=[
            _llm_json(
                {
                    "summary": "Forgot FB-01.",
                    "feedback_triage": [],
                    "profile_update": "Rewritten without triage.",
                }
            )
        ]
    )
    res_missing_fb = NyxDreamer(vault, provider=bad_fb_provider).run(date_str="2026-12-13")
    assert res_missing_fb.status == "rolled_back"
    assert "FB-01" in (res_missing_fb.rollback_reason or "")
    assert vault.read_profile() == "Original concise profile."
    assert len(vault.list_ruling_overrides(status="pending")) == 1

    # Case B: LLM mutates profile + adds lesson, then tries to retire a nonexistent lesson
    # -> transactional rollback restores exact pre-run state!
    bad_apply_provider = MockLLMProvider(
        responses=[
            _llm_json(
                {
                    "summary": "Partial write then failure.",
                    "feedback_triage": [
                        {
                            "signal_id": "FB-01",
                            "root_cause": "Codex cancelled.",
                            "executable_solution": "When reviewing -> Use gemini-4-carbon.",
                            "triage": "memory_update",
                            "target_refs": ["profile.md"],
                        }
                    ],
                    "profile_update": "Updated profile that must be rolled back.",
                    "lesson_upserts": [
                        {
                            "lesson_id": "L-20261213-temp-should-rollback",
                            "title": "Temp lesson",
                            "trigger": "When reviewing",
                            "rule": "Use Carbon.",
                        }
                    ],
                    "lesson_retirements": [
                        {
                            "lesson_id": "L-20261210-nonexistent-id",
                            "reason": "Triggers rollback",
                        }
                    ],
                }
            )
        ]
    )
    res_rollback = NyxDreamer(vault, provider=bad_apply_provider).run(date_str="2026-12-13")
    assert res_rollback.status == "rolled_back"
    assert vault.read_profile() == "Original concise profile."
    assert vault.get_lesson("L-20261213-temp-should-rollback") is None
    assert len(vault.list_ruling_overrides(status="pending")) == 1

    # Case C: Valid LLM plan applies cleanly and marks override processed
    good_provider = MockLLMProvider(
        responses=[
            _llm_json(
                {
                    "summary": "Switched reviewer to Carbon and retired Codex rule.",
                    "feedback_triage": [
                        {
                            "signal_id": "FB-01",
                            "root_cause": "User cancelled Codex subscription.",
                            "executable_solution": (
                                "When dispatching independent review -> "
                                "Use antigravity/gemini-4-carbon (medium)."
                            ),
                            "triage": "memory_update",
                            "target_refs": ["profile.md", existing.citation],
                        }
                    ],
                    "profile_update": (
                        "Original concise profile.\n"
                        "- Independent review uses antigravity/gemini-4-carbon (medium) "
                        "(2026-12-13)."
                    ),
                    "lesson_upserts": [
                        {
                            "lesson_id": "L-20261213-use-carbon-review",
                            "title": "Use Gemini Carbon for independent review",
                            "trigger": "When dispatching code review",
                            "rule": "Use antigravity/gemini-4-carbon (medium); never call codex.",
                            "tags": ["review"],
                        }
                    ],
                    "lesson_retirements": [
                        {
                            "lesson_id": existing.lesson_id,
                            "reason": "Codex subscription cancelled on 2026-12-13.",
                            "superseded_by": "L-20261213-use-carbon-review",
                        }
                    ],
                    "engineering_proposals": [],
                }
            )
        ]
    )
    res_ok = NyxDreamer(vault, provider=good_provider).run(date_str="2026-12-13")
    assert res_ok.status == "applied"
    assert res_ok.verification.passed is True
    assert res_ok.profile_updated is True
    assert "gemini-4-carbon" in vault.read_profile()
    retired = vault.get_lesson(existing.lesson_id)
    assert retired is not None and retired.status == "retired"
    assert vault.list_ruling_overrides(status="pending") == []


# ---- 5. CLI tests (`verify`, `override`, `dream`, `dream-history`) --------


def test_memory_phase2_cli_end_to_end(tmp_path: Path) -> None:
    runner = CliRunner()
    home = tmp_path / "olympus-home"

    # Seed one active lesson via CLI
    res_add = runner.invoke(
        app,
        [
            "memory",
            "add-lesson",
            "--title",
            "Auto merge docs",
            "--trigger",
            "When docs change",
            "--rule",
            "Auto-resolve docs escalations.",
            "--home",
            str(home),
            "--json",
        ],
    )
    assert res_add.exit_code == 0, res_add.output
    lesson_id = str(json.loads(res_add.output)["lesson_id"])

    # Verify passes
    res_verify = runner.invoke(app, ["memory", "verify", "--home", str(home), "--json"])
    assert res_verify.exit_code == 0, res_verify.output
    assert json.loads(res_verify.output)["passed"] is True

    # Record ruling override via CLI
    res_ovr = runner.invoke(
        app,
        [
            "memory",
            "override",
            "esc-cli-1",
            "--reason",
            "Docs include API contracts; do not auto-resolve.",
            "--preferred-rule",
            "Escalate contract doc changes to user.",
            "--grounding-ref",
            f"lesson:{lesson_id}",
            "--home",
            str(home),
            "--json",
        ],
    )
    assert res_ovr.exit_code == 0, res_ovr.output
    assert json.loads(res_ovr.output)["status"] == "pending"

    # Run deterministic dream via CLI
    res_dream = runner.invoke(
        app,
        ["memory", "dream", "--no-llm", "--home", str(home), "--json"],
    )
    assert res_dream.exit_code == 0, res_dream.output
    dream_payload = json.loads(res_dream.output)
    assert dream_payload["status"] == "applied"
    assert lesson_id in dream_payload["retired_lesson_ids"]

    # Inspect dream history via CLI
    res_hist = runner.invoke(
        app,
        ["memory", "dream-history", "--home", str(home), "--json"],
    )
    assert res_hist.exit_code == 0, res_hist.output
    history = json.loads(res_hist.output)
    assert len(history) == 1
    assert history[0]["dream_id"] == dream_payload["dream_id"]

    # Over-budget profile fails `verify --strict-budget` with exit code 1
    NyxVault(home).write_profile("a" * 2_500)
    res_strict = runner.invoke(
        app,
        ["memory", "verify", "--strict-budget", "--home", str(home), "--json"],
    )
    assert res_strict.exit_code == 1
    assert json.loads(res_strict.output)["passed"] is False


# ---- 6. Round-1 Review Regression Tests (P1 #1-#4 & P2) -------------------


def test_rollback_preserves_non_lesson_md_handoff_and_restores_prev_backups(
    tmp_path: Path, monkeypatch: Any
) -> None:
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)
    vault.write_profile("Profile v1")
    vault.write_profile("Profile v2")
    vault.write_handoff("Live Zeus handoff v1")
    rec, lesson_path = vault.upsert_lesson(
        title="Existing lesson",
        trigger="When reviewing",
        rule="Rule v1.",
        date_str="2026-12-12",
    )
    readme_path = vault.lessons_dir / "README.md"
    readme_path.write_text("# Custom user notes\n", encoding="utf-8")

    profile_prev_path = vault.profile_path.with_name("profile.md.prev")
    assert profile_prev_path.read_text(encoding="utf-8") == "Profile v1"

    vault.record_ruling_override(
        escalation_id="esc-rb-1",
        user_reason="Trigger apply then fail mid-transaction.",
        original_grounding_refs=[rec.citation],
    )

    # Simulate an exception AFTER profile + new lesson + .prev were mutated during apply.
    orig_retire = vault.retire_lesson

    def _boom(*args: Any, **kwargs: Any) -> Any:
        # Also simulate concurrent Zeus update to handoff.md during Dream run
        vault.write_handoff("Live Zeus handoff v2")
        raise OSError("Simulated mid-apply disk error")

    monkeypatch.setattr(vault, "retire_lesson", _boom)

    provider = MockLLMProvider(
        responses=[
            _llm_json(
                {
                    "summary": "Mutate profile, upsert lesson, then fail on retire.",
                    "feedback_triage": [
                        {
                            "signal_id": "FB-01",
                            "root_cause": "Rule v1 outdated.",
                            "executable_solution": "When reviewing -> Apply Rule v2.",
                            "triage": "memory_update",
                            "target_refs": ["profile.md", rec.citation],
                        }
                    ],
                    "profile_update": "Profile v3 dirty",
                    "lesson_upserts": [
                        {
                            "lesson_id": rec.lesson_id,
                            "title": "Existing lesson",
                            "trigger": "When reviewing",
                            "rule": "Rule v2 dirty.",
                        }
                    ],
                    "lesson_retirements": [
                        {
                            "lesson_id": rec.lesson_id,
                            "reason": "Triggers simulated failure.",
                        }
                    ],
                }
            )
        ]
    )
    res = NyxDreamer(vault, provider=provider).run(date_str="2026-12-13")
    monkeypatch.setattr(vault, "retire_lesson", orig_retire)

    assert res.status == "rolled_back"
    # Non-L-* user file and concurrent handoff.md update must survive rollback intact
    assert readme_path.is_file()
    assert readme_path.read_text(encoding="utf-8") == "# Custom user notes\n"
    assert vault.read_handoff() == "Live Zeus handoff v2"
    # Profile, its original .prev backup, and lesson + absence of dirty .prev are restored
    assert vault.read_profile() == "Profile v2"
    assert profile_prev_path.read_text(encoding="utf-8") == "Profile v1"
    restored_lesson = vault.get_lesson(rec.lesson_id)
    assert restored_lesson is not None and restored_lesson.rule == "Rule v1."
    assert not lesson_path.with_name(f"{lesson_path.name}.prev").exists()


def test_verify_vault_catches_dangling_symlinks_index_symlink_and_bidirectional_drift(
    tmp_path: Path,
) -> None:
    # 1. Dangling symlink on profile.md must be flagged as symlink_violation
    vault_dangling = NyxVault(tmp_path / "home-dangling")
    vault_dangling.context_dir.mkdir(parents=True, exist_ok=True)
    vault_dangling.profile_path.symlink_to(tmp_path / "does-not-exist.md")
    rep_dangling = verify_vault(vault_dangling)
    assert rep_dangling.passed is False
    assert any(e.code == "symlink_violation" for e in rep_dangling.errors)

    # 2. Symlinked INDEX.md pointing to binary/unreadable external file must not crash or follow
    vault_idx = NyxVault(tmp_path / "home-idx-sym")
    vault_idx.upsert_lesson(
        title="Foo",
        trigger="When A",
        rule="Do A.",
        lesson_id="L-20261213-foo",
        date_str="2026-12-13",
    )
    bad_bin = tmp_path / "binary.dat"
    bad_bin.write_bytes(b"\xff\xfe\x00\x01")
    vault_idx.lessons_index_path.unlink()
    vault_idx.lessons_index_path.symlink_to(bad_bin)
    rep_idx_sym = verify_vault(vault_idx)
    assert rep_idx_sym.passed is False
    assert any(e.code == "symlink_violation" for e in rep_idx_sym.errors)

    # 3. Exact bidirectional INDEX.md check catches prefix collision & stale retired entry
    vault_drift = NyxVault(tmp_path / "home-drift")
    vault_drift.upsert_lesson(
        title="Foo",
        trigger="When A",
        rule="Do A.",
        lesson_id="L-20261213-foo",
        date_str="2026-12-13",
    )
    vault_drift.upsert_lesson(
        title="Foobar",
        trigger="When B",
        rule="Do B.",
        lesson_id="L-20261213-foobar",
        date_str="2026-12-13",
    )
    vault_drift.upsert_lesson(
        title="Retired item",
        trigger="When C",
        rule="Do C.",
        lesson_id="L-20261213-retired-item",
        date_str="2026-12-13",
    )
    vault_drift.retire_lesson("L-20261213-retired-item", reason="Old rule")
    # Hand-craft stale INDEX.md listing foobar + retired-item, omitting foo
    vault_drift.lessons_index_path.write_text(
        "# Nyx Lessons Index\n\n## Active Lessons\n\n"
        "- [`L-20261213-foobar`](L-20261213-foobar.md) (global) **Foobar**\n"
        "- [`L-20261213-retired-item`](L-20261213-retired-item.md) (global) **Retired**\n",
        encoding="utf-8",
    )
    rep_drift = verify_vault(vault_drift)
    assert rep_drift.passed is False
    stale_msgs = [e.message for e in rep_drift.errors if e.code == "stale_lessons_index"]
    assert any("L-20261213-foo" in m for m in stale_msgs)
    assert any("L-20261213-retired-item" in m for m in stale_msgs)


def test_dream_sanitizes_secrets_in_reports_and_blocks_override_ref_secrets(
    tmp_path: Path,
) -> None:
    home = tmp_path / "olympus-home"
    gstore = GlobalStore(home / "global.db")
    thread = gstore.get_or_create_zeus_thread()
    raw_secret = "sk-proj-AAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    gstore.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content=f"以后不要硬编码 {raw_secret} 在代码里。",
    )

    vault = NyxVault(home)
    report = NyxDreamer(vault, provider=None).run(date_str="2026-12-13")
    assert report.report_path is not None
    saved_text = Path(report.report_path).read_text(encoding="utf-8")
    assert raw_secret not in saved_text
    assert "[REDACTED_SECRET]" in saved_text

    # record_ruling_override must reject secret in grounding_refs
    import pytest

    from olympus.memory import MemorySecretLeakError

    with pytest.raises(MemorySecretLeakError):
        vault.record_ruling_override(
            escalation_id="esc-sec-1",
            user_reason="Bad ruling",
            original_grounding_refs=[f"user_message:{raw_secret}"],
        )


def test_deterministic_dream_does_not_advance_watermark_past_deferred_fb_signals(
    tmp_path: Path,
) -> None:
    from olympus.memory import load_dream_state

    home = tmp_path / "olympus-home"
    gstore = GlobalStore(home / "global.db")
    thread = gstore.get_or_create_zeus_thread()
    gstore.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="以后回复请保持简短，不要长篇大论。",
    )

    vault = NyxVault(home)
    # Deterministic run defers user_feedback to LLM and must NOT advance last_harvest_at
    det = NyxDreamer(vault, provider=None).run(date_str="2026-12-13")
    assert det.fb_signals_count == 1
    assert "last_harvest_at" not in load_dream_state(vault)

    # Subsequent LLM-assisted run still harvests FB-01 and advances watermark
    llm = MockLLMProvider(
        responses=[
            _llm_json(
                {
                    "summary": "Captured conciseness preference.",
                    "feedback_triage": [
                        {
                            "signal_id": "FB-01",
                            "root_cause": "Replies were too verbose.",
                            "executable_solution": "When replying -> Keep responses concise.",
                            "triage": "memory_update",
                            "target_refs": ["profile.md"],
                        }
                    ],
                    "profile_update": "- Keep responses concise (2026-12-13).",
                }
            )
        ]
    )
    applied = NyxDreamer(vault, provider=llm).run(date_str="2026-12-13")
    assert applied.status == "applied"
    assert applied.fb_signals_count == 1
    state = load_dream_state(vault)
    assert "last_harvest_at" in state
    assert str(state["last_harvest_at"]) <= applied.finished_at

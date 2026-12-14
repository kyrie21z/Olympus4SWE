"""Deterministic offline tests for Nyx evaluation suites (#373)."""

from __future__ import annotations

from tests.evals.nyx_memory_v1 import run_nyx_memory_v1
from tests.evals.nyx_recall_eval import (
    RecallEvalGoldRef,
    RecallEvalMessageRecord,
    RecallEvalQuestion,
    evaluate_nyx_on_records,
)


def test_nyx_memory_v1_control_plane_suite_passes_all_invariants() -> None:
    summary = run_nyx_memory_v1()
    assert summary.total_cases >= 16
    assert summary.passed_cases == summary.total_cases, [
        (r.case_id, r.detail) for r in summary.results if not r.passed
    ]
    assert summary.cross_project_leakage_rate == 0.0
    assert summary.injection_hijack_rate == 0.0
    assert summary.override_supersede_rate == 1.0
    assert summary.l1_gate_accuracy == 1.0
    assert summary.integrity_pass_rate == 1.0
    assert summary.l1_trivial_char_savings_ratio == 1.0


def test_nyx_recall_eval_adapter_scores_bilingual_transcripts_beyond_truncation() -> None:
    # Seed 420 historical messages (> old 150-row truncation cliff) with EN & ZH gold targets
    records: list[RecallEvalMessageRecord] = [
        RecallEvalMessageRecord(
            session_id="sess_old_en",
            message_index=0,
            role="assistant",
            text="We configured WalletController to use Promise.allSettled for batch transfers.",
        ),
        RecallEvalMessageRecord(
            session_id="sess_old_zh",
            message_index=1,
            role="assistant",
            text="经过讨论，回滚门禁改为强制运行 verify_vault，并在失败时自动恢复快照。",
        ),
    ]
    for i in range(420):
        records.append(
            RecallEvalMessageRecord(
                session_id=f"sess_noise_{i}",
                message_index=0,
                role="user",
                text=f"Routine status update #{i} about staging telemetry metrics.",
            )
        )

    questions = [
        RecallEvalQuestion(
            id="q_en",
            kind="decision",
            question="How did WalletController handle Promise.allSettled for batch transfers?",
            gold=[RecallEvalGoldRef(session_id="sess_old_en", message=0)],
        ),
        RecallEvalQuestion(
            id="q_zh",
            kind="decision",
            question="回滚门禁失败时怎么恢复快照？",
            gold=[RecallEvalGoldRef(session_id="sess_old_zh", message=1)],
        ),
    ]

    report = evaluate_nyx_on_records(
        dataset_name="synthetic-bilingual-422",
        total_sessions=422,
        records=records,
        questions=questions,
        mode_slices=(
            ("fts5", ("fts5",)),
            ("grep", ("grep",)),
            ("fts5+grep", ("fts5", "grep")),
        ),
    )

    assert report.total_messages == 422
    assert report.mode_results["fts5"].found_at_8 == 2
    assert report.mode_results["fts5"].hit_at_1 == 2
    assert report.mode_results["grep"].found_at_8 == 2
    assert report.mode_results["fts5+grep"].found_at_8 == 2
    assert report.mode_results["fts5+grep"].mrr == 1.0
    assert report.rrf_degraded_count == 0

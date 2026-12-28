"""Unit tests for local fast checks, remediation hints, holdout runner, and receipt parsing."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from olympus.core.verification_contracts import (
    FastCheckSpec,
    HoldoutCase,
    LaunchCard,
    UnavailableDependency,
)
from olympus.harness.verification_runner import (
    build_stop_loss_escalation_draft,
    derive_remediation_hint,
    parse_verifier_receipt_output,
    run_deterministic_holdout_commands,
    run_local_fast_checks,
    select_holdout_cases_for_tier,
)


def test_derive_remediation_hints_cover_common_failure_classes() -> None:
    ruff_hint = derive_remediation_hint("uv run ruff check .", "src/app.py:12:1 F401 unused import")
    assert "src/app.py:12" in ruff_hint
    assert "ruff" in ruff_hint.lower()

    mypy_hint = derive_remediation_hint(
        "uv run mypy src", "src/app.py:44: error: Incompatible return value type"
    )
    assert "src/app.py:44" in mypy_hint
    assert "mypy" in mypy_hint.lower()

    pytest_hint = derive_remediation_hint(
        "pytest -q", "FAILED tests/test_coupon.py::test_double_click - AssertionError"
    )
    assert "tests/test_coupon.py::test_double_click" in pytest_hint

    inv_hint = derive_remediation_hint(
        "pytest tests/unit/test_architecture_invariants.py",
        "FAILED tests/unit/test_architecture_invariants.py::test_core_has_no_outer_layer",
    )
    assert "AGENTS.md" in inv_hint


def test_local_fast_checks_and_holdout_commands_against_real_sqlite_app(tmp_path: Path) -> None:
    app_dir = tmp_path / "mini_shop"
    app_dir.mkdir()
    db_path = app_dir / "shop.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE coupons (code TEXT PRIMARY KEY, used INTEGER NOT NULL)")
    conn.execute("INSERT INTO coupons (code, used) VALUES ('SAVE20', 0)")
    conn.commit()
    conn.close()

    (app_dir / "shop.py").write_text(
        "import sqlite3, sys\n"
        "def redeem(db, code):\n"
        "    conn = sqlite3.connect(db)\n"
        "    cur = conn.execute('UPDATE coupons SET used=1 WHERE code=? AND used=0', (code,))\n"
        "    conn.commit()\n"
        "    ok = cur.rowcount == 1\n"
        "    conn.close()\n"
        "    return ok\n"
        "if __name__ == '__main__':\n"
        "    assert redeem(sys.argv[1], 'SAVE20') is True\n"
        "    assert redeem(sys.argv[1], 'SAVE20') is False\n"
        "    print('REDEEM_OK')\n",
        encoding="utf-8",
    )

    card = LaunchCard(
        project_slug="mini-shop",
        app_kind="api",
        fast_check_commands=[
            FastCheckSpec(
                name="syntax",
                command="python3 -m py_compile shop.py",
                category="lint",
            ),
            FastCheckSpec(
                name="failing-check",
                command="python3 -c 'raise AssertionError(\"boom\")'",
                category="unit_test",
                remediation_hint="Fix the assertion failure in shop logic.",
            ),
        ],
        unavailable_external_deps=[
            UnavailableDependency(
                name="wechat_pay",
                reason="No live merchant credentials in local sandbox.",
                affected_flows=["real_charge"],
            )
        ],
    )
    fast_report = run_local_fast_checks(app_dir, launch_card=card)
    assert fast_report.passed is False
    assert len(fast_report.checks) == 2
    assert fast_report.checks[0].passed is True
    assert fast_report.checks[1].passed is False
    assert "Fix the assertion failure" in fast_report.checks[1].remediation_hint
    assert "failing-check" in fast_report.remediation_summary

    cases = [
        HoldoutCase(
            case_id="coupon-once",
            title="Coupon can only be redeemed once",
            domain="billing",
            kind="command",
            command=f"python3 shop.py {db_path}",
        ),
        HoldoutCase(
            case_id="ui-smoke",
            title="Homepage renders",
            domain="ui",
            kind="browser",
            steps=["Open / and take screenshot"],
        ),
    ]
    assert select_holdout_cases_for_tier(cases, risk_tier="light") == []
    std_selected = select_holdout_cases_for_tier(
        cases, risk_tier="standard", focus_domains=["billing"]
    )
    assert len(std_selected) == 1
    assert len(select_holdout_cases_for_tier(cases, risk_tier="full")) == 2

    artifacts_dir = tmp_path / "artifacts"
    items, findings, artifact_paths = run_deterministic_holdout_commands(
        app_dir,
        cases,
        artifacts_dir=artifacts_dir,
    )
    assert len(items) == 1
    assert items[0].status == "passed"
    assert findings == []
    assert len(artifact_paths) == 1
    assert Path(artifact_paths[0]).is_file()
    assert "REDEEM_OK" in Path(artifact_paths[0]).read_text(encoding="utf-8")


def test_parse_verifier_receipt_fails_closed_on_malformed_json_and_builds_stop_loss(
    tmp_path: Path,
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    receipt, _warnings = parse_verifier_receipt_output(
        "I totally tested everything, looks good to me!",
        run_id="orch-bad",
        project_slug="demo",
        round_index=2,
        risk_tier="full",
        acceptance_spec_hash="sha256:spec",
        holdout_manifest_hash="sha256:man",
        isolation_level="os_bwrap",
        verifier_driver="pi",
        verifier_model="gemini-4-carbon",
        unavailable_dep_names=["stripe_live"],
        artifacts_dir=artifacts_dir,
    )
    assert receipt.verdict == "fail"
    assert len(receipt.blocking_findings) == 1
    assert "parse failure" in receipt.blocking_findings[0].title.lower()

    draft = build_stop_loss_escalation_draft(
        receipt,
        receipt_path=tmp_path / "round_2.json",
        acceptance_spec_hash="sha256:spec",
    )
    assert draft["pause_kind"] == "verification_stop_loss"
    assert draft["category"] == "blocked"
    assert draft["risk_tier"] == "high"
    assert draft["artifact_hash"] == receipt.content_hash
    option_ids = {opt["option_id"] for opt in draft["options"]}
    assert {"unlock_extra_round", "takeover_or_pause", "abort_delivery"} == option_ids


def test_parse_verifier_receipt_accepts_valid_evidence_and_marks_unavail_dep(
    tmp_path: Path,
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    shot = artifacts_dir / "checkout.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    raw_json = json.dumps(
        {
            "summary": "Checkout passed locally; live Stripe unverified.",
            "items": [
                {
                    "item_id": "crit-1",
                    "source": "acceptance_spec",
                    "title": "Checkout page renders discount",
                    "status": "passed",
                    "evidence_ref": str(shot.resolve()),
                    "observed": "Discount -20 shown on page.",
                },
                {
                    "item_id": "crit-stripe",
                    "source": "acceptance_spec",
                    "title": "Live stripe_live charge",
                    "status": "passed",
                    "evidence_ref": str(shot.resolve()),
                    "external_dep_name": "stripe_live",
                },
            ],
            "findings": [],
            "artifact_paths": [str(shot.resolve())],
            "unverified_dependencies": [],
        }
    )
    receipt, warnings = parse_verifier_receipt_output(
        f"Here is the receipt:\n```json\n{raw_json}\n```",
        run_id="orch-ok",
        project_slug="demo",
        round_index=1,
        risk_tier="full",
        acceptance_spec_hash="sha256:spec",
        holdout_manifest_hash="sha256:man",
        isolation_level="os_bwrap",
        verifier_driver="pi",
        verifier_model="gemini-4-carbon",
        unavailable_dep_names=["stripe_live"],
        artifacts_dir=artifacts_dir,
    )
    assert receipt.verdict == "partial"
    assert receipt.acceptance_total == 2
    assert receipt.acceptance_passed == 1
    assert receipt.acceptance_unverified == 1
    assert "stripe_live" in receipt.unverified_dependencies
    assert len(warnings) == 2

    # When all reported acceptance items pass with real artifacts and no unverified deps -> pass.
    full_pass_json = json.dumps(
        {
            "summary": "All local acceptance checks passed.",
            "items": [
                {
                    "item_id": "crit-1",
                    "source": "acceptance_spec",
                    "title": "Checkout page renders discount",
                    "status": "passed",
                    "evidence_ref": str(shot.resolve()),
                    "observed": "Discount -20 shown on page.",
                }
            ],
            "findings": [],
            "artifact_paths": [str(shot.resolve())],
            "unverified_dependencies": [],
        }
    )
    pass_receipt, pass_warnings = parse_verifier_receipt_output(
        f"```json\n{full_pass_json}\n```",
        run_id="orch-pass",
        project_slug="demo",
        round_index=1,
        risk_tier="standard",
        acceptance_spec_hash="sha256:spec",
        holdout_manifest_hash="sha256:man",
        isolation_level="os_bwrap",
        verifier_driver="pi",
        verifier_model="gemini-4-carbon",
        unavailable_dep_names=[],
        artifacts_dir=artifacts_dir,
    )
    assert pass_receipt.verdict == "pass"
    assert pass_receipt.acceptance_passed == 1
    assert pass_receipt.acceptance_unverified == 0
    assert pass_warnings == []

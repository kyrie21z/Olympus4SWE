"""Unit tests for Phase B pure verification contracts and Phase B+ event projection."""

from __future__ import annotations

from olympus.core.verification_contracts import (
    MAX_VERIFICATION_ROUNDS,
    VERIFICATION_EVENT_FAST_CHECK_COMPLETED,
    VERIFICATION_EVENT_HOLDOUT_PROPOSED,
    VERIFICATION_EVENT_HOLDOUT_UPDATED,
    VERIFICATION_EVENT_ROUND_COMPLETED,
    VERIFICATION_EVENT_ROUND_STARTED,
    VERIFICATION_EVENT_SPEC_FROZEN,
    VERIFICATION_EVENT_STOP_LOSS_ESCALATED,
    AcceptanceCriterion,
    AcceptanceSpec,
    HoldoutApprovalRecord,
    HoldoutCase,
    HoldoutManifest,
    HoldoutMutationProposal,
    VerificationFinding,
    VerificationItemResult,
    VerificationReceipt,
    infer_verification_risk_tier,
    project_verification_summary,
    select_pilot_checklist,
    validate_and_normalize_receipt,
    verify_holdout_approval,
)


def test_risk_tier_and_pilot_checklist_selection() -> None:
    assert infer_verification_risk_tier("Add 100-20 coupon checkout discount") == "full"
    assert infer_verification_risk_tier("Fix button typo in README") == "light"
    assert infer_verification_risk_tier("Add tag search filter dropdown") == "standard"
    assert infer_verification_risk_tier("Update handler", ["db/migrations/0054.py"]) == "full"
    assert (
        infer_verification_risk_tier("Update docs", ["docs/guide.md", "web/style.css"]) == "light"
    )

    coupon_items = select_pilot_checklist("给在线商城加满 100 减 20 优惠券并发防重与部分退款")
    assert 3 <= len(coupon_items) <= 5
    categories = {item.category for item in coupon_items}
    assert "money_concurrency" in categories

    light_items = select_pilot_checklist("Fix typo in tooltip copy", risk_tier="light")
    assert 1 <= len(light_items) <= 2


def test_acceptance_spec_hash_is_deterministic() -> None:
    c1 = AcceptanceCriterion(
        criterion_id="crit-1",
        title="Double-click guard",
        description="Reject duplicate redemption.",
        category="money_concurrency",
    )
    spec_a = AcceptanceSpec(
        project_slug="demo-shop",
        task_summary="Add coupon",
        risk_tier="full",
        criteria=[c1],
        pilot_checklist_ids=["pilot-money-idempotency"],
        frozen_by="user",
    )
    spec_b = AcceptanceSpec(
        project_slug="demo-shop",
        task_summary="Add coupon",
        risk_tier="full",
        criteria=[c1],
        pilot_checklist_ids=["pilot-money-idempotency"],
        frozen_by="user",
    )
    assert spec_a.content_hash.startswith("sha256:")
    assert spec_a.content_hash == spec_b.content_hash


def test_asymmetric_holdout_approval_governance() -> None:
    case_v1 = HoldoutCase(
        case_id="login-smoke",
        title="Existing login works",
        domain="auth",
        command="pytest tests/test_login.py",
    )
    manifest = HoldoutManifest(
        project_slug="demo",
        version=1,
        case_hashes={case_v1.case_id: case_v1.content_hash},
    )

    new_case = HoldoutCase(
        case_id="coupon-apply",
        title="Apply coupon cleanly",
        domain="billing",
        command="pytest tests/test_coupon.py",
    )
    add_prop = HoldoutMutationProposal(
        project_slug="demo",
        action="add",
        case_id=new_case.case_id,
        proposed_case=new_case,
        rationale="Promote core new coupon flow into holdout suite.",
        base_manifest_hash=manifest.content_hash,
    )
    ok_auto, reason_auto = verify_holdout_approval(
        add_prop, manifest, None, auto_accept_new=True
    )
    assert ok_auto is True
    assert reason_auto == "auto_accepted_new_case"

    ok_no_auto, _ = verify_holdout_approval(add_prop, manifest, None, auto_accept_new=False)
    assert ok_no_auto is False

    # Updating an existing case NEVER auto-accepts, even if auto_accept_new=True.
    case_v2 = case_v1.model_copy(update={"command": "pytest tests/test_login_v2.py"})
    update_prop = HoldoutMutationProposal(
        project_slug="demo",
        action="update",
        case_id=case_v1.case_id,
        proposed_case=case_v2,
        rationale="Business rule changed login endpoint.",
        base_manifest_hash=manifest.content_hash,
        before_case_hash=case_v1.content_hash,
    )
    ok_update_auto, _ = verify_holdout_approval(
        update_prop, manifest, None, auto_accept_new=True
    )
    assert ok_update_auto is False

    wrong_hash_approval = HoldoutApprovalRecord(
        proposal_id=update_prop.proposal_id,
        proposal_hash="sha256:deadbeef",
        base_manifest_hash=manifest.content_hash,
    )
    ok_wrong, _ = verify_holdout_approval(update_prop, manifest, wrong_hash_approval)
    assert ok_wrong is False

    good_approval = HoldoutApprovalRecord(
        proposal_id=update_prop.proposal_id,
        proposal_hash=update_prop.content_hash,
        base_manifest_hash=manifest.content_hash,
    )
    ok_good, reason_good = verify_holdout_approval(update_prop, manifest, good_approval)
    assert ok_good is True
    assert reason_good == "user_approved"


def test_receipt_anti_hallucination_and_honest_unverified() -> None:
    receipt = VerificationReceipt(
        run_id="orch-1",
        project_slug="demo",
        round_index=1,
        risk_tier="full",
        items=[
            VerificationItemResult(
                item_id="crit-real",
                source="acceptance_spec",
                title="Coupon calculation",
                status="passed",
                evidence_ref="/tmp/artifacts/coupon.png",
                observed="Discount applied correctly.",
            ),
            VerificationItemResult(
                item_id="crit-hallucinated",
                source="acceptance_spec",
                title="Claimed passed without evidence",
                status="passed",
                evidence_ref="",
            ),
            VerificationItemResult(
                item_id="crit-missing-file",
                source="holdout",
                title="Cited nonexistent screenshot",
                status="passed",
                evidence_ref="/tmp/artifacts/ghost.png",
            ),
            VerificationItemResult(
                item_id="crit-wechat",
                source="acceptance_spec",
                title="Real WeChat Pay charge",
                status="passed",
                evidence_ref="/tmp/artifacts/coupon.png",
                external_dep_name="wechat_pay",
            ),
        ],
        findings=[
            VerificationFinding(
                severity="advisory",
                title="Button spacing could be wider",
                description="Minor visual polish only.",
            )
        ],
        artifact_paths=["/tmp/artifacts/coupon.png", "/tmp/artifacts/ghost.png"],
    )
    normalized, warnings = validate_and_normalize_receipt(
        receipt,
        unavailable_dep_names=["wechat_pay"],
        existing_artifact_paths=["/tmp/artifacts/coupon.png"],
    )
    assert normalized.verdict == "pass"  # Advisory yellow card does not block delivery.
    by_id = {i.item_id: i for i in normalized.items}
    assert by_id["crit-real"].status == "passed"
    assert by_id["crit-hallucinated"].status == "unverified"
    assert by_id["crit-missing-file"].status == "unverified"
    assert by_id["crit-wechat"].status == "unverified"
    assert "wechat_pay" in normalized.unverified_dependencies
    assert normalized.artifact_paths == ["/tmp/artifacts/coupon.png"]
    assert normalized.holdout_total == 1
    assert normalized.holdout_passed == 0
    assert len(warnings) == 3


def test_receipt_zero_passed_items_never_returns_pass() -> None:
    advisory_only = VerificationReceipt(
        run_id="orch-zero",
        project_slug="demo",
        round_index=1,
        items=[],
        findings=[
            VerificationFinding(
                severity="advisory",
                title="Minor nit",
                description="No items were actually verified.",
            )
        ],
    )
    norm_adv, adv_warnings = validate_and_normalize_receipt(advisory_only)
    assert norm_adv.verdict == "unverified_only"
    assert adv_warnings

    all_skipped = VerificationReceipt(
        run_id="orch-skip",
        project_slug="demo",
        round_index=1,
        items=[
            VerificationItemResult(
                item_id="crit-1",
                source="acceptance_spec",
                title="Skipped check",
                status="skipped",
            )
        ],
    )
    norm_skip, skip_warnings = validate_and_normalize_receipt(all_skipped)
    assert norm_skip.verdict == "unverified_only"
    assert skip_warnings


def test_phase_b_plus_event_projection() -> None:
    events = [
        {
            "event_type": VERIFICATION_EVENT_SPEC_FROZEN,
            "payload": {"spec_hash": "sha256:abc", "risk_tier": "full"},
        },
        {
            "event_type": VERIFICATION_EVENT_FAST_CHECK_COMPLETED,
            "payload": {"passed": True, "duration_ms": 420},
        },
        {
            "event_type": VERIFICATION_EVENT_ROUND_STARTED,
            "payload": {
                "round": 1,
                "max_rounds": MAX_VERIFICATION_ROUNDS,
                "risk_tier": "full",
                "isolation_level": "os_bwrap",
                "holdout_count": 5,
            },
        },
        {
            "event_type": VERIFICATION_EVENT_ROUND_COMPLETED,
            "payload": {
                "round": 2,
                "max_rounds": MAX_VERIFICATION_ROUNDS,
                "verdict": "fail",
                "blocking_count": 1,
                "advisory_count": 2,
                "unverified_count": 1,
                "holdout_passed": 4,
                "holdout_total": 5,
                "artifact_paths": ["/tmp/r2.png"],
                "receipt_path": "/tmp/round_2.json",
                "receipt_hash": "sha256:rcpt2",
                "duration_ms": 3100,
                "budget_ratio": 0.45,
            },
        },
        {
            "event_type": VERIFICATION_EVENT_STOP_LOSS_ESCALATED,
            "payload": {
                "escalation_id": "esc-99",
                "receipt_hash": "sha256:rcpt2",
                "artifact_paths": ["/tmp/r2.png"],
            },
        },
        {
            "event_type": VERIFICATION_EVENT_HOLDOUT_PROPOSED,
            "payload": {"proposal_id": "hprop-1"},
        },
        {
            "event_type": VERIFICATION_EVENT_HOLDOUT_UPDATED,
            "payload": {"proposal_id": "hprop-1"},
        },
    ]
    proj = project_verification_summary(events)
    assert proj.current_phase == "stop_loss_escalated"
    assert proj.spec_hash == "sha256:abc"
    assert proj.fast_check_passed is True
    assert proj.current_round == 2
    assert proj.blocking_count == 1
    assert proj.advisory_count == 2
    assert proj.unverified_count == 1
    assert proj.holdout_passed == 4
    assert proj.holdout_total == 5
    assert proj.isolation_level == "os_bwrap"
    assert proj.stop_loss_triggered is True
    assert proj.escalation_id == "esc-99"
    assert proj.pending_holdout_proposals == []
    assert proj.budget_ratio == 0.45

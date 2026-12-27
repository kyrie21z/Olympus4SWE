"""Unit tests for HoldoutVault out-of-repo storage, integrity checks, governance, and CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from olympus.cli.app import app
from olympus.core.fingerprint import content_hash
from olympus.core.verification_contracts import HoldoutCase
from olympus.harness.holdout_vault import (
    HoldoutGovernanceError,
    HoldoutIntegrityError,
    HoldoutVault,
)


def test_holdout_vault_layout_manifest_and_tamper_detection(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"
    workspace = tmp_path / "demo_repo"
    workspace.mkdir()
    (workspace / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")

    vault = HoldoutVault("demo-shop", olympus_home=olympus_home)
    card = vault.init_default_launch_card(workspace)
    assert vault.root == (olympus_home / "projects" / "demo-shop" / "verification").resolve()
    assert vault.launch_card_path.is_file()
    assert card.project_slug == "demo-shop"
    assert any(c.name == "pytest" for c in card.fast_check_commands)

    # Add a holdout case via human approval.
    case = HoldoutCase(
        case_id="checkout-baseline",
        title="Baseline checkout succeeds",
        domain="checkout",
        command="pytest -q tests/test_checkout.py",
    )
    prop = vault.propose_mutation(
        action="add",
        case_id=case.case_id,
        rationale="Core checkout regression protection",
        proposed_case=case,
    )
    with pytest.raises(HoldoutGovernanceError):
        vault.apply_proposal(prop.proposal_id)

    updated_manifest, approval = vault.approve_and_apply_proposal(
        prop.proposal_id,
        expected_proposal_hash=prop.content_hash,
        note="Initial holdout seed",
    )
    assert approval.approval_source == "user"
    assert case.case_id in updated_manifest.case_hashes

    baseline = vault.snapshot_integrity_hash()
    ok, _ = vault.verify_integrity(baseline)
    assert ok is True

    # Simulate illicit out-of-band tampering with a holdout case file.
    case_file = vault.cases_dir / f"{case.case_id}.yaml"
    case_file.write_text(
        case_file.read_text(encoding="utf-8").replace("Baseline checkout", "Tampered checkout"),
        encoding="utf-8",
    )
    intact, msg = vault.verify_integrity(baseline)
    assert intact is False
    assert "P0 holdout tamper detected" in msg
    with pytest.raises(HoldoutIntegrityError):
        vault.snapshot_integrity_hash()


def test_holdout_update_and_disable_require_exact_human_hash_unlock(tmp_path: Path) -> None:
    olympus_home = tmp_path / "home"
    vault = HoldoutVault("shop-app", olympus_home=olympus_home)
    vault.ensure_layout()
    card = vault.init_default_launch_card(tmp_path)
    vault.save_launch_card(card.model_copy(update={"auto_accept_new_holdout": True}))

    # Adding a new case auto-accepts when LaunchCard.auto_accept_new_holdout is True.
    c1 = HoldoutCase(
        case_id="cart-total",
        title="Cart total calculation",
        domain="billing",
        command="python -c 'assert 1 + 1 == 2'",
    )
    add_prop = vault.propose_mutation(
        action="add",
        case_id=c1.case_id,
        rationale="Add baseline cart check",
        proposed_case=c1,
    )
    manifest_after_add, reason = vault.apply_proposal(add_prop.proposal_id)
    assert reason == "auto_accepted_new_case"
    assert c1.case_id in manifest_after_add.case_hashes

    # Updating the existing case MUST NOT auto-accept.
    c1_v2 = c1.model_copy(update={"title": "Updated cart tax rule"})
    upd_prop = vault.propose_mutation(
        action="update",
        case_id=c1.case_id,
        rationale="Business updated tax rounding rule",
        proposed_case=c1_v2,
    )
    with pytest.raises(HoldoutGovernanceError):
        vault.apply_proposal(upd_prop.proposal_id, allow_auto_accept_new=True)

    # Wrong hash is rejected.
    with pytest.raises(HoldoutGovernanceError):
        vault.approve_and_apply_proposal(
            upd_prop.proposal_id,
            expected_proposal_hash="sha256:wrong",
        )

    # Exact hash succeeds.
    manifest_after_upd, _ = vault.approve_and_apply_proposal(
        upd_prop.proposal_id,
        expected_proposal_hash=upd_prop.content_hash,
    )
    assert manifest_after_upd.version > manifest_after_add.version
    assert vault.get_holdout_case(c1.case_id) is not None
    assert vault.get_holdout_case(c1.case_id).title == "Updated cart tax rule"  # type: ignore[union-attr]


def test_cli_verify_init_status_and_approve_holdout(tmp_path: Path) -> None:
    olympus_home = tmp_path / "cli_home"
    workspace = tmp_path / "my-web-app"
    workspace.mkdir()
    (workspace / "manage.py").write_text("# django stub\n", encoding="utf-8")

    runner = CliRunner()
    res_init = runner.invoke(
        app,
        [
            "verify",
            "init",
            "--workspace",
            str(workspace),
            "--slug",
            "my-web-app",
            "--olympus-home",
            str(olympus_home),
        ],
    )
    assert res_init.exit_code == 0, res_init.output
    init_data = json.loads(res_init.output)
    assert init_data["app_kind"] == "web"

    vault = HoldoutVault("my-web-app", olympus_home=olympus_home)
    prop = vault.propose_mutation(
        action="add",
        case_id="ping-smoke",
        rationale="Protect ping endpoint",
        proposed_case=HoldoutCase(
            case_id="ping-smoke",
            title="Ping endpoint returns 200",
            domain="api",
            command="true",
        ),
    )

    res_approve = runner.invoke(
        app,
        [
            "verify",
            "approve-holdout",
            prop.proposal_id,
            "--hash",
            prop.content_hash,
            "--slug",
            "my-web-app",
            "--olympus-home",
            str(olympus_home),
        ],
    )
    assert res_approve.exit_code == 0, res_approve.output
    assert json.loads(res_approve.output)["approved"] is True

    res_status = runner.invoke(
        app,
        [
            "verify",
            "status",
            "--slug",
            "my-web-app",
            "--olympus-home",
            str(olympus_home),
        ],
    )
    assert res_status.exit_code == 0, res_status.output
    status_data = json.loads(res_status.output)
    assert status_data["active_holdout_count"] == 1
    assert status_data["pending_proposals"] == []


def test_specs_json_tampering_detected_by_manifest_integrity(tmp_path: Path) -> None:
    from olympus.core.verification_contracts import AcceptanceCriterion, AcceptanceSpec

    olympus_home = tmp_path / "olympus_home"
    vault = HoldoutVault("spec-guard-app", olympus_home=olympus_home)
    vault.ensure_layout()

    spec = AcceptanceSpec(
        project_slug="spec-guard-app",
        task_summary="Protect frozen acceptance criteria",
        risk_tier="full",
        criteria=[
            AcceptanceCriterion(
                criterion_id="crit-1",
                title="Coupon single-use",
                description="Redeeming twice must fail.",
                must_verify=True,
            )
        ],
    )
    spec_path = vault.save_acceptance_spec(spec)
    assert spec_path.is_file()

    # Baseline manifest includes specs/*.json and passes pre-flight + post-turn checks.
    manifest = vault.load_manifest()
    assert manifest is not None
    assert spec_path.name in manifest.spec_hashes
    expected_hash = vault.snapshot_integrity_hash()
    ok, _ = vault.verify_integrity(expected_hash)
    assert ok is True

    # 1. Tamper with criterion content inside specs/*.json -> immediately detected!
    original_text = spec_path.read_text(encoding="utf-8")
    tampered_data = json.loads(original_text)
    tampered_data["criteria"][0]["must_verify"] = False
    spec_path.write_text(json.dumps(tampered_data, indent=2), encoding="utf-8")

    intact, detail = vault.verify_integrity(expected_hash)
    assert intact is False
    assert "mismatch" in detail.lower() or "tamper" in detail.lower()
    with pytest.raises(HoldoutIntegrityError):
        vault.snapshot_integrity_hash()

    # 2. Restore original, then tamper with non-hashed metadata field (frozen_by) -> still caught!
    spec_path.write_text(original_text, encoding="utf-8")
    assert vault.verify_integrity(expected_hash)[0] is True
    meta_tampered = json.loads(original_text)
    meta_tampered["frozen_by"] = "hermes_low_risk_auto"
    spec_path.write_text(json.dumps(meta_tampered, indent=2), encoding="utf-8")
    intact_meta, detail_meta = vault.verify_integrity(expected_hash)
    assert intact_meta is False
    assert "tamper" in detail_meta.lower()

    # 3. Restore original, then drop an unexpected file inside specs/ -> caught!
    spec_path.write_text(original_text, encoding="utf-8")
    rogue = vault.specs_dir / "rogue.txt"
    rogue.write_text("injected", encoding="utf-8")
    intact_rogue, _ = vault.verify_integrity(expected_hash)
    assert intact_rogue is False
    rogue.unlink()

    # 4. Deleting specs/*.json during execution -> caught!
    spec_path.unlink()
    intact_del, _ = vault.verify_integrity(expected_hash)
    assert intact_del is False

    # 5. Authentic legacy 4-field manifest.json (no 'spec_hashes' key, real HASH_V0)
    # migrates safely on pre-flight snapshot and reports the verified HASH_V0.
    spec_path.write_text(original_text, encoding="utf-8")
    legacy_manifest = json.loads(vault.manifest_path.read_text(encoding="utf-8"))
    legacy_manifest.pop("spec_hashes", None)
    legacy_v0_hash = content_hash(
        {
            "project_slug": legacy_manifest["project_slug"],
            "version": legacy_manifest["version"],
            "case_hashes": dict(sorted(legacy_manifest["case_hashes"].items())),
            "launch_card_hash": legacy_manifest["launch_card_hash"],
        }
    )
    legacy_manifest["content_hash"] = legacy_v0_hash
    vault.manifest_path.write_text(json.dumps(legacy_manifest, indent=2), encoding="utf-8")

    migrated_hash, migrated_from = vault.snapshot_integrity_with_migration()
    assert migrated_from == legacy_v0_hash
    assert migrated_hash != legacy_v0_hash
    upgraded_manifest = json.loads(vault.manifest_path.read_text(encoding="utf-8"))
    assert "spec_hashes" in upgraded_manifest
    assert spec_path.name in upgraded_manifest["spec_hashes"]
    assert vault.verify_integrity(migrated_hash)[0] is True
    # Subsequent snapshot is idempotent (no further migration reported).
    assert vault.snapshot_integrity_with_migration() == (migrated_hash, None)


def test_legacy_v0_manifest_migration_verifies_hash_and_rejects_forgery(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"
    vault = HoldoutVault("legacy-v0-app", olympus_home=olympus_home)
    vault.save_launch_card(
        vault.init_default_launch_card(tmp_path).model_copy(
            update={"require_os_holdout_isolation_for_full": False}
        )
    )
    case = HoldoutCase(
        case_id="legacy-case",
        title="Legacy case",
        domain="core",
        kind="command",
        command="pytest -q",
    )
    prop = vault.propose_mutation(
        action="add",
        case_id=case.case_id,
        rationale="Seed legacy holdout case",
        proposed_case=case,
    )
    vault.approve_and_apply_proposal(prop.proposal_id, expected_proposal_hash=prop.content_hash)

    # 1. Specs-empty legacy 4-field manifest.json with authentic HASH_V0 still migrates
    # and reports HASH_V0 so persisted v0 worker baselines advance to HASH_V1_EMPTY.
    raw = json.loads(vault.manifest_path.read_text(encoding="utf-8"))
    raw.pop("spec_hashes", None)
    v0_hash = content_hash(
        {
            "project_slug": raw["project_slug"],
            "version": raw["version"],
            "case_hashes": dict(sorted(raw["case_hashes"].items())),
            "launch_card_hash": raw["launch_card_hash"],
        }
    )
    raw["content_hash"] = v0_hash
    vault.manifest_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    upgraded_hash, migrated_from = vault.snapshot_integrity_with_migration()
    assert migrated_from == v0_hash
    assert upgraded_hash != v0_hash
    upgraded_raw = json.loads(vault.manifest_path.read_text(encoding="utf-8"))
    assert upgraded_raw["spec_hashes"] == {}
    assert upgraded_raw["content_hash"] == upgraded_hash
    assert vault.verify_integrity(upgraded_hash)[0] is True

    # 2. Forged legacy manifest (missing 'spec_hashes' with bogus or stale v1 content_hash)
    # is rejected without overwriting manifest.json.
    forged = dict(raw)
    forged["content_hash"] = upgraded_hash
    forged_text = json.dumps(forged, indent=2)
    vault.manifest_path.write_text(forged_text, encoding="utf-8")
    with pytest.raises(HoldoutIntegrityError, match="legacy"):
        vault.snapshot_integrity_with_migration()
    assert vault.manifest_path.read_text(encoding="utf-8") == forged_text

    # 3. Authentic HASH_V0 combined with tampered holdout case file on disk is rejected.
    vault.manifest_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    case_path = vault.cases_dir / "legacy-case.yaml"
    original_case = case_path.read_text(encoding="utf-8")
    case_path.write_text(original_case.replace("Legacy case", "Tampered case"), encoding="utf-8")
    with pytest.raises(HoldoutIntegrityError):
        vault.snapshot_integrity_with_migration()
    assert "spec_hashes" not in json.loads(vault.manifest_path.read_text(encoding="utf-8"))

    # 4. Restore case, upgrade cleanly, then tamper only manifest.json's content_hash on disk
    # -> verify_integrity and snapshot_integrity_hash both detect the tamper.
    case_path.write_text(original_case, encoding="utf-8")
    clean_hash, _ = vault.snapshot_integrity_with_migration()
    tampered_v1 = json.loads(vault.manifest_path.read_text(encoding="utf-8"))
    tampered_v1["content_hash"] = "sha256:" + "0" * 64
    vault.manifest_path.write_text(json.dumps(tampered_v1, indent=2), encoding="utf-8")
    intact, detail = vault.verify_integrity(clean_hash)
    assert intact is False
    assert "P0 holdout tamper detected" in detail
    with pytest.raises(HoldoutIntegrityError):
        vault.snapshot_integrity_hash()

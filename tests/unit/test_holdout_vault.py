"""Unit tests for HoldoutVault out-of-repo storage, integrity checks, and verify status CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from olympus.cli.app import app
from olympus.core.verification_contracts import (
    AcceptanceCriterion,
    AcceptanceSpec,
    HoldoutCase,
    LaunchCard,
)
from olympus.harness.holdout_vault import (
    HoldoutIntegrityError,
    HoldoutVault,
)


def test_holdout_vault_layout_manifest_and_tamper_detection(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"
    vault = HoldoutVault("demo-shop", olympus_home=olympus_home)
    vault.ensure_layout()
    assert vault.root == (olympus_home / "projects" / "demo-shop" / "verification").resolve()
    assert vault.specs_dir.is_dir()
    assert vault.receipts_dir.is_dir()

    case = HoldoutCase(
        case_id="checkout-baseline",
        title="Baseline checkout succeeds",
        domain="checkout",
        command="pytest -q tests/test_checkout.py",
    )
    updated_manifest = vault.save_holdout_case(case)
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


def test_cli_verify_status(tmp_path: Path) -> None:
    runner = CliRunner()
    ws = tmp_path / "app"
    ws.mkdir()
    home = tmp_path / "home"

    res_uninit = runner.invoke(
        app,
        [
            "verify",
            "status",
            "--workspace",
            str(ws),
            "--slug",
            "cli-app",
            "--olympus-home",
            str(home),
        ],
    )
    assert res_uninit.exit_code == 0, res_uninit.output
    assert json.loads(res_uninit.output)["initialized"] is False

    vault = HoldoutVault("cli-app", olympus_home=home)
    vault.save_launch_card(LaunchCard(project_slug="cli-app"))
    vault.save_holdout_case(
        HoldoutCase(
            case_id="smoke-1",
            title="Smoke check",
            command="python -c 'print(1)'",
        )
    )

    res_status = runner.invoke(
        app,
        [
            "verify",
            "status",
            "--workspace",
            str(ws),
            "--slug",
            "cli-app",
            "--olympus-home",
            str(home),
        ],
    )
    assert res_status.exit_code == 0, res_status.output
    status_data = json.loads(res_status.output)
    assert status_data["initialized"] is True
    assert status_data["launch_card_present"] is True
    assert status_data["active_holdout_count"] == 1
    assert status_data["specs_dir"] == str(vault.specs_dir)
    assert status_data["receipts_dir"] == str(vault.receipts_dir)


def test_specs_json_tampering_detected_by_manifest_integrity(tmp_path: Path) -> None:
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

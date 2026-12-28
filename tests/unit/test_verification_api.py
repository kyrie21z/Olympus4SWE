"""Unit and security-gate tests for read-only verification receipt & artifact APIs."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    VerificationFinding,
    VerificationItemResult,
    VerificationReceipt,
    validate_and_normalize_receipt,
)
from olympus.harness.holdout_vault import HoldoutVault
from olympus.web.server import AriadneApp, create_fastapi_app
from olympus.web.verification_api import build_verification_router


def _make_client(tmp_path: Path, olympus_home: Path) -> TestClient:
    app = AriadneApp(
        store=RunStore(tmp_path / "ariadne.db"),
        workspace_root=tmp_path,
        olympus_home=olympus_home,
    )
    return TestClient(create_fastapi_app(app))


def test_verification_receipts_empty_ordering_redaction_and_artifacts(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"
    client = _make_client(tmp_path, olympus_home)

    # Empty project returns 200 with empty list (strictly read-only, creates no dir).
    empty = client.get("/api/projects/shop-app/verification-receipts")
    assert empty.status_code == 200
    assert empty.json() == {
        "ok": True,
        "project_slug": "shop-app",
        "total": 0,
        "latest_receipt": None,
        "latest_by_run": [],
        "receipts": [],
    }
    assert not (olympus_home / "projects" / "shop-app").exists()

    vault = HoldoutVault("shop-app", olympus_home=olympus_home)
    vault.ensure_layout()

    art_r1 = vault.run_artifacts_dir("run-1") / "round_1"
    art_r1.mkdir(parents=True, exist_ok=True)
    shot_png = art_r1 / "checkout.png"
    shot_png.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")
    log_txt = art_r1 / "verifier.log"
    log_txt.write_text("HTTP 200 OK\n", encoding="utf-8")

    t0 = datetime(2026, 12, 27, 10, 0, 0, tzinfo=UTC)
    older_receipt, _ = validate_and_normalize_receipt(
        VerificationReceipt(
            run_id="run-1",
            project_slug="shop-app",
            round_index=1,
            max_rounds=2,
            risk_tier="full",
            acceptance_spec_hash="sha256:spec111",
            holdout_manifest_hash="sha256:man111",
            isolation_level="os_bwrap",
            items=[
                VerificationItemResult(
                    item_id="crit-1",
                    source="acceptance_spec",
                    title="Checkout renders discount",
                    status="passed",
                    evidence_ref=str(shot_png.resolve()),
                    observed=(
                        "Loaded /home/alice/secret/app with Bearer eyJhbGciOiJIUzI1NiJ9.abcdef123 "
                        "and api_key=supersecret999"
                    ),
                ),
                VerificationItemResult(
                    item_id="crit-2",
                    source="acceptance_spec",
                    title="Stripe live payment",
                    status="unverified",
                    external_dep_name="stripe_live",
                    unverified_reason="Missing sk-1234567890abcdefghijklmnop in sandbox",
                ),
                VerificationItemResult(
                    item_id="holdout-1",
                    source="holdout",
                    title="Coupon math holds",
                    status="passed",
                    evidence_ref=str(log_txt.resolve()),
                    observed="Passed holdout command",
                ),
            ],
            findings=[
                VerificationFinding(
                    severity="advisory",
                    title="Polish button margin",
                    description="Check /Users/bob/project/ui.tsx",
                    repro_steps=["Open with token=ghp_1234567890abcdefghijklmno"],
                    remediation_hint="Add 4px gap",
                    evidence_ref=str(shot_png.resolve()),
                )
            ],
            artifact_paths=[str(shot_png.resolve()), str(log_txt.resolve()), "/etc/passwd"],
            summary="Partial verification: 1/2 acceptance passed; sk-1234567890abcdefghijklmnop",
            created_at=t0,
        ),
        existing_artifact_paths=[str(shot_png.resolve()), str(log_txt.resolve())],
    )
    vault.save_receipt(older_receipt)

    newer_receipt, _ = validate_and_normalize_receipt(
        VerificationReceipt(
            run_id="run-2",
            project_slug="shop-app",
            round_index=2,
            max_rounds=2,
            risk_tier="standard",
            acceptance_spec_hash="sha256:spec222",
            holdout_manifest_hash="sha256:man222",
            isolation_level="policy_plus_integrity",
            items=[
                VerificationItemResult(
                    item_id="crit-1",
                    source="acceptance_spec",
                    title="Checkout renders discount",
                    status="failed",
                    evidence_ref=str(log_txt.resolve()),
                    observed="Returned 500",
                )
            ],
            findings=[
                VerificationFinding(
                    severity="blocking",
                    title="Checkout returned 500",
                    description="Null pointer in discount calculator",
                )
            ],
            summary="Failed in round 2",
            created_at=t0 + timedelta(minutes=5),
        ),
        existing_artifact_paths=[str(log_txt.resolve())],
    )
    vault.save_receipt(newer_receipt)

    resp = client.get("/api/projects/shop-app/verification-receipts")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["total"] == 2
    assert len(body["receipts"]) == 2
    # Reverse-chronological order: run-2 first, run-1 second.
    assert body["receipts"][0]["run_id"] == "run-2"
    assert body["receipts"][0]["verdict"] == "fail"
    assert body["receipts"][0]["blocking_count"] == 1
    assert body["receipts"][0]["isolation_mode"] == "policy_plus_integrity"

    r1 = body["receipts"][1]
    assert r1["run_id"] == "run-1"
    assert r1["verdict"] == "partial"
    assert r1["acceptance_total"] == 2
    assert r1["acceptance_passed"] == 1
    assert r1["acceptance_failed"] == 0
    assert r1["acceptance_unverified"] == 1
    assert r1["holdout_total"] == 1
    assert r1["holdout_passed"] == 1
    assert r1["holdout_failed"] == 0
    assert r1["round_index"] == 1
    assert r1["max_rounds"] == 2
    assert r1["isolation_mode"] == "os_bwrap"
    assert r1["spec_sha256"] == "sha256:spec111"
    assert r1["holdout_manifest_sha256"] == "sha256:man111"
    assert r1["advisory_count"] == 1
    assert len(r1["screenshots"]) == 1
    assert len(r1["artifacts"]) == 2  # /etc/passwd dropped!

    serialized = json.dumps(body)
    for secret in (
        "sk-1234567890abcdefghijklmnop",
        "eyJhbGciOiJIUzI1NiJ9.abcdef123",
        "supersecret999",
        "ghp_1234567890abcdefghijklmno",
        "/home/alice",
        "/Users/bob",
        "/etc/passwd",
    ):
        assert secret not in serialized

    # Screenshot URL actually serves the PNG with safe headers.
    shot_url = r1["screenshots"][0]["url"]
    img_resp = client.get(shot_url)
    assert img_resp.status_code == 200
    assert img_resp.content == b"\x89PNG\r\n\x1a\nfake-png-bytes"
    assert img_resp.headers["content-type"] == "image/png"
    assert img_resp.headers["x-content-type-options"] == "nosniff"

    # Query filtering by run_id and limit.
    filtered = client.get("/api/projects/shop-app/verification-receipts?run_id=run-1&limit=1")
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    assert filtered.json()["receipts"][0]["run_id"] == "run-1"


def test_verification_receipts_resolves_project_id_via_global_db_readonly(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"
    vault = HoldoutVault("billing-app", olympus_home=olympus_home)
    vault.ensure_layout()
    receipt, _ = validate_and_normalize_receipt(
        VerificationReceipt(
            run_id="run-gdb",
            project_slug="billing-app",
            round_index=1,
            items=[
                VerificationItemResult(
                    item_id="crit-1",
                    source="acceptance_spec",
                    title="Healthcheck passes",
                    status="passed",
                    evidence_ref="stdout: 200 OK",
                )
            ],
        )
    )
    vault.save_receipt(receipt)

    # Seed minimal global.db projects mapping project_id -> state_dir/slug.
    global_db = olympus_home / "global.db"
    conn = sqlite3.connect(global_db)
    conn.execute(
        """
        CREATE TABLE projects (
            project_id TEXT PRIMARY KEY,
            slug TEXT NOT NULL,
            state_dir TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO projects (project_id, slug, state_dir) VALUES (?, ?, ?)",
        ("proj_billing_01", "billing-app", str(olympus_home / "projects" / "billing-app")),
    )
    conn.commit()
    conn.close()

    client = _make_client(tmp_path, olympus_home)
    resp = client.get("/api/projects/proj_billing_01/verification-receipts")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["total"] == 1
    assert payload["receipts"][0]["run_id"] == "run-gdb"
    assert payload["receipts"][0]["verdict"] == "pass"


def test_verification_receipts_aggregation_criterion_summary_and_deduplication(
    tmp_path: Path,
) -> None:
    """Backend aggregates latest rounds per run/delegation and emits L0 criterion_summary."""
    olympus_home = tmp_path / "olympus_home"
    vault = HoldoutVault("notes-app", olympus_home=olympus_home)
    vault.ensure_layout()

    art_r2 = vault.run_artifacts_dir("run-a") / "round_2"
    art_r2.mkdir(parents=True, exist_ok=True)
    shot_req1 = art_r2 / "req-01-desktop.png"
    shot_req1.write_bytes(b"\x89PNG\r\n\x1a\nfake-desktop")
    shot_req1_mobile = art_r2 / "req-01-mobile.png"
    shot_req1_mobile.write_bytes(b"\x89PNG\r\n\x1a\nfake-mobile")
    log_file = art_r2 / "run.log"
    log_file.write_text("all green\n", encoding="utf-8")

    t0 = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)
    r1_fail, _ = validate_and_normalize_receipt(
        VerificationReceipt(
            receipt_id="rcpt-a-r1",
            run_id="run-a",
            project_slug="notes-app",
            round_index=1,
            max_rounds=2,
            items=[
                VerificationItemResult(
                    item_id="REQ-01",
                    source="acceptance_spec",
                    title="Notes create & persist",
                    status="failed",
                    observed="500 on POST /notes",
                ),
            ],
            findings=[
                VerificationFinding(
                    severity="blocking",
                    title="POST /notes returned 500",
                    description="Database table missing",
                )
            ],
            created_at=t0,
        )
    )
    vault.save_receipt(r1_fail)

    r2_pass, _ = validate_and_normalize_receipt(
        VerificationReceipt(
            receipt_id="rcpt-a-r2",
            run_id="run-a",
            project_slug="notes-app",
            round_index=2,
            max_rounds=2,
            items=[
                VerificationItemResult(
                    item_id="HOLD-01",
                    source="holdout",
                    title="Reload keeps notes",
                    status="passed",
                    evidence_ref=str(log_file.resolve()),
                    observed="Reload verified",
                ),
                VerificationItemResult(
                    item_id="REQ-01",
                    source="acceptance_spec",
                    title="Notes create & persist",
                    status="passed",
                    evidence_ref=str(shot_req1.resolve()),
                    observed="HTTP 201 & persisted across reload",
                ),
                VerificationItemResult(
                    item_id="REQ-02",
                    source="acceptance_spec",
                    title="Markdown preview renders",
                    status="unverified",
                    external_dep_name="cdn_fonts",
                    unverified_reason="Offline sandbox cannot load external font CDN",
                ),
            ],
            artifact_paths=[
                str(shot_req1.resolve()),
                str(shot_req1_mobile.resolve()),
                str(log_file.resolve()),
            ],
            created_at=t0 + timedelta(minutes=5),
        ),
        existing_artifact_paths=[
            str(shot_req1.resolve()),
            str(shot_req1_mobile.resolve()),
            str(log_file.resolve()),
        ],
    )
    vault.save_receipt(r2_pass)

    # Seed global.db delegation linking run-a -> del-notes-1
    global_db = olympus_home / "global.db"
    conn = sqlite3.connect(global_db)
    conn.execute(
        """
        CREATE TABLE projects (
            project_id TEXT PRIMARY KEY,
            slug TEXT NOT NULL,
            state_dir TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE delegations (
            delegation_id TEXT PRIMARY KEY,
            project_id TEXT,
            dispatched_run_ids_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO projects (project_id, slug, state_dir) VALUES (?, ?, ?)",
        ("proj-notes", "notes-app", str(olympus_home / "projects" / "notes-app")),
    )
    conn.execute(
        """
        INSERT INTO delegations (
            delegation_id, project_id, dispatched_run_ids_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            "del-notes-1",
            "proj-notes",
            json.dumps(["run-align-0", "run-a"]),
            "2026-12-27T11:55:00Z",
            "2026-12-27T12:06:00Z",
        ),
    )
    conn.commit()
    conn.close()

    client = _make_client(tmp_path, olympus_home)
    resp = client.get("/api/projects/notes-app/verification-receipts")
    assert resp.status_code == 200
    data = resp.json()

    # Backwards-compatible receipts keeps both rounds newest-first; latest_by_run deduplicates!
    assert data["total"] == 2
    assert [r["receipt_id"] for r in data["receipts"]] == ["rcpt-a-r2", "rcpt-a-r1"]
    assert data["latest_receipt"]["receipt_id"] == "rcpt-a-r2"
    assert [r["receipt_id"] for r in data["latest_by_run"]] == ["rcpt-a-r2"]

    latest = data["latest_receipt"]
    assert latest["delegation_id"] == "del-notes-1"
    assert latest["delivery_group_key"] == "del-notes-1"
    assert latest["is_latest_for_run"] is True
    assert latest["is_latest_for_group"] is True
    assert data["receipts"][1]["is_latest_for_run"] is False
    assert data["receipts"][1]["is_latest_for_group"] is False

    # criterion_summary puts acceptance_spec before holdout, with accurate evidence_count
    cs = latest["criterion_summary"]
    assert [c["id"] for c in cs] == ["REQ-01", "REQ-02", "HOLD-01"]
    assert cs[0]["source"] == "acceptance_spec"
    assert cs[0]["status"] == "passed"
    assert cs[0]["evidence_count"] == 2
    assert cs[1]["status"] == "unverified"
    assert cs[1]["external_dep_name"] == "cdn_fonts"
    assert cs[2]["source"] == "holdout"
    assert cs[2]["evidence_count"] == 1

    # deduplicate=true collapses receipts list directly to latest per group
    dedup = client.get("/api/projects/notes-app/verification-receipts?deduplicate=true")
    assert dedup.status_code == 200
    assert dedup.json()["total"] == 1
    assert [r["receipt_id"] for r in dedup.json()["receipts"]] == ["rcpt-a-r2"]

    # Boundary-aware evidence counting: AC-1 must NOT match ac-10.png
    from olympus.web.verification_api import VerificationArtifactItem, _count_item_evidence

    ac10_art = VerificationArtifactItem(
        relpath="artifacts/run-x/ac-10.png",
        filename="ac-10.png",
        url="/api/projects/notes-app/verification-artifacts/artifacts/run-x/ac-10.png",
        media_type="image/png",
        size_bytes=100,
        is_image=True,
    )
    ac1_art = VerificationArtifactItem(
        relpath="artifacts/run-x/ac-1.png",
        filename="ac-1.png",
        url="/api/projects/notes-app/verification-artifacts/artifacts/run-x/ac-1.png",
        media_type="image/png",
        size_bytes=100,
        is_image=True,
    )
    assert _count_item_evidence("AC-1", None, [ac10_art]) == 0
    assert _count_item_evidence("AC-1", None, [ac1_art, ac10_art]) == 1
    assert _count_item_evidence("AC-10", None, [ac1_art, ac10_art]) == 1


def test_verification_artifacts_security_gates_traversal_symlink_allowlist_and_size(
    tmp_path: Path,
) -> None:
    olympus_home = tmp_path / "olympus_home"
    vault = HoldoutVault("sec-app", olympus_home=olympus_home)
    vault.ensure_layout()

    art_dir = vault.run_artifacts_dir("run-sec") / "round_1"
    art_dir.mkdir(parents=True, exist_ok=True)
    ok_png = art_dir / "ok.png"
    ok_png.write_bytes(b"\x89PNG\r\n\x1a\nok")
    ok_log = art_dir / "trace.log"
    ok_log.write_text("ok log\n", encoding="utf-8")
    bad_yaml = art_dir / "case.yaml"
    bad_yaml.write_text("secret: true\n", encoding="utf-8")
    bad_env = art_dir / ".env"
    bad_env.write_text("API_KEY=secret\n", encoding="utf-8")

    # Outside file + escaping symlinks (positive control for symlink defense).
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_png = outside_dir / "secret.png"
    outside_png.write_bytes(b"TOP-SECRET-BYTES")
    (art_dir / "escape_file.png").symlink_to(outside_png)
    (art_dir / "escape_dir").symlink_to(outside_dir)

    # Also place a file one level above verification/ for traversal test.
    sibling_secret = vault.root.parent / "sibling.txt"
    sibling_secret.write_text("sibling-secret", encoding="utf-8")

    client = _make_client(tmp_path, olympus_home)

    # Valid allowlisted artifacts succeed.
    assert client.get(
        "/api/projects/sec-app/verification-artifacts/receipts/run-sec/artifacts/round_1/ok.png"
    ).status_code == 200
    assert client.get(
        "/api/projects/sec-app/verification-artifacts/receipts/run-sec/artifacts/round_1/trace.log"
    ).status_code == 200

    # Path traversal variants (raw .., nested .., percent-encoded .., backslash).
    for traversal in (
        "../sibling.txt",
        "receipts/../../sibling.txt",
        "%2e%2e/sibling.txt",
        "receipts/run-sec/artifacts/round_1/..\\..\\..\\..\\sibling.txt",
    ):
        resp = client.get(f"/api/projects/sec-app/verification-artifacts/{traversal}")
        assert resp.status_code in {400, 404}, f"Unexpected {resp.status_code} for {traversal}"
        assert b"sibling-secret" not in resp.content

    # Escaping file symlink and escaping directory symlink are blocked!
    esc_file = client.get(
        "/api/projects/sec-app/verification-artifacts/"
        "receipts/run-sec/artifacts/round_1/escape_file.png"
    )
    assert esc_file.status_code == 400
    assert b"TOP-SECRET-BYTES" not in esc_file.content

    esc_dir = client.get(
        "/api/projects/sec-app/verification-artifacts/"
        "receipts/run-sec/artifacts/round_1/escape_dir/secret.png"
    )
    assert esc_dir.status_code == 400
    assert b"TOP-SECRET-BYTES" not in esc_dir.content

    # Disallowed extensions (.yaml, .env) are blocked with 403.
    yaml_resp = client.get(
        "/api/projects/sec-app/verification-artifacts/receipts/run-sec/artifacts/round_1/case.yaml"
    )
    assert yaml_resp.status_code == 403
    env_resp = client.get(
        "/api/projects/sec-app/verification-artifacts/receipts/run-sec/artifacts/round_1/.env"
    )
    assert env_resp.status_code == 403

    # Holdout directory is forbidden even for .json files.
    holdout_resp = client.get(
        "/api/projects/sec-app/verification-artifacts/holdout/manifest.json"
    )
    assert holdout_resp.status_code == 403

    # Raw receipts/*.json and specs/*.json are forbidden (prevents unredacted receipt/spec bypass).
    raw_receipt_file = vault.run_receipts_dir("run-sec") / "round_1.json"
    raw_receipt_file.write_text('{"secret": "sk-1234567890abcdefghijklmnop"}', encoding="utf-8")
    assert client.get(
        "/api/projects/sec-app/verification-artifacts/receipts/run-sec/round_1.json"
    ).status_code == 403

    spec_file = vault.specs_dir / "abcdef123456.json"
    spec_file.write_text('{"token": "ghp_1234567890abcdefghijklmno"}', encoding="utf-8")
    assert client.get(
        "/api/projects/sec-app/verification-artifacts/specs/abcdef123456.json"
    ).status_code == 403

    # Text/JSON artifacts under receipts/<run_id>/artifacts/ redact secrets and host paths
    # while keeping quoted JSON key-value pairs valid JSON.
    secret_json = art_dir / "trace.json"
    secret_json.write_text(
        json.dumps(
            {
                "api_key": "supersecret999",
                "note": "Loaded /home/alice/repo with sk-1234567890abcdefghijklmnop",
            }
        ),
        encoding="utf-8",
    )
    redacted_resp = client.get(
        "/api/projects/sec-app/verification-artifacts/receipts/run-sec/artifacts/round_1/trace.json"
    )
    assert redacted_resp.status_code == 200
    redacted_body = redacted_resp.json()
    assert redacted_body["api_key"] == "[REDACTED]"
    assert "/home/alice" not in redacted_body["note"]
    assert "sk-1234567890abcdefghijklmnop" not in redacted_body["note"]

    # Missing file returns 404.
    missing = client.get(
        "/api/projects/sec-app/verification-artifacts/receipts/run-sec/artifacts/round_1/nope.png"
    )
    assert missing.status_code == 404

    # Oversized file returns 413 (OOM guard).
    big_png = art_dir / "huge.png"
    big_png.write_bytes(b"\x89PNG" + b"0" * 512)
    small_cap_app = FastAPI()
    small_cap_app.include_router(build_verification_router(olympus_home, max_artifact_bytes=128))
    small_client = TestClient(small_cap_app)
    too_big = small_client.get(
        "/api/projects/sec-app/verification-artifacts/receipts/run-sec/artifacts/round_1/huge.png"
    )
    assert too_big.status_code == 413

"""Strictly read-only FastAPI router exposing out-of-repo Verification Evidence Bundles.

Serves structured L0/L1 summaries of ``VerificationReceipt`` files and allowlisted
screenshot/log artifacts from ``$OLYMPUS_HOME/projects/<slug>/verification/`` with
zero database writes, host-path/secret redaction, and strict traversal/symlink guards.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote

from fastapi import APIRouter, Query, Response
from fastapi.responses import JSONResponse
from pydantic import Field

from olympus.core.contracts import StrictModel
from olympus.core.global_store import open_sqlite_readonly
from olympus.core.verification_contracts import (
    FindingSeverity,
    IsolationLevel,
    VerificationItemStatus,
    VerificationReceipt,
    VerificationRiskTier,
    VerificationVerdict,
)
from olympus.web.schemas import ErrorResponse

ALLOWED_ARTIFACT_MEDIA_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
}
IMAGE_ARTIFACT_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})
TEXT_ARTIFACT_EXTENSIONS: frozenset[str] = frozenset({".json", ".txt", ".log"})
MAX_VERIFICATION_ARTIFACT_BYTES = 10 * 1024 * 1024  # 10 MiB hard ceiling against OOM

_SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_BEARER_TOKEN_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{10,}")
_KNOWN_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{20,}|"
    r"AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b"
)
_KEY_VALUE_SECRET_RE = re.compile(
    r"(?i)(['\"]?)\b(api[_-]?key|secret(?:_key)?|access[_-]?token|auth[_-]?token|"
    r"refresh[_-]?token|token|password|passwd|private[_-]?key)\b\1\s*([:=])\s*"
    r"(['\"]?)([^\s'\",;}{]{6,})\4"
)
_UNIX_HOME_PATH_RE = re.compile(r"/(?:home|Users)/[^/\s'\"`]+")
_WINDOWS_HOME_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\s'\"`]+")


class VerificationArtifactItem(StrictModel):
    """One allowlisted, safely addressable artifact inside a project's verification tree."""

    relpath: str
    filename: str
    url: str
    media_type: str
    size_bytes: int = Field(ge=0)
    is_image: bool = False


class VerificationCriterionSummary(StrictModel):
    """Lightweight L0 checklist row surfaced directly on the delivery card."""

    id: str
    title: str
    status: VerificationItemStatus
    evidence_count: int = Field(default=0, ge=0)
    source: Literal["acceptance_spec", "holdout", "exploratory"]
    observed: str = ""
    external_dep_name: str | None = None


class VerificationReceiptItemSummary(StrictModel):
    """One acceptance/holdout/pilot item inside an L0/L1 verification receipt card."""

    item_id: str
    source: Literal["acceptance_spec", "holdout", "exploratory"]
    title: str
    status: VerificationItemStatus
    evidence_summary: str = ""
    evidence_url: str | None = None
    external_dep_name: str | None = None
    unverified_reason: str = ""


class VerificationFindingSummary(StrictModel):
    """One red (blocking) or yellow (advisory) verification finding."""

    finding_id: str
    severity: FindingSeverity
    title: str
    description: str
    repro_steps: list[str] = Field(default_factory=list)
    remediation_hint: str = ""
    evidence_url: str | None = None


class VerificationReceiptView(StrictModel):
    """Structured L0/L1 verification evidence bundle summary for one round."""

    receipt_id: str
    run_id: str
    project_slug: str
    round_index: int = Field(ge=1)
    max_rounds: int = Field(ge=1)
    risk_tier: VerificationRiskTier
    verdict: VerificationVerdict
    isolation_mode: IsolationLevel
    acceptance_total: int = Field(default=0, ge=0)
    acceptance_passed: int = Field(default=0, ge=0)
    acceptance_failed: int = Field(default=0, ge=0)
    acceptance_unverified: int = Field(default=0, ge=0)
    holdout_total: int = Field(default=0, ge=0)
    holdout_passed: int = Field(default=0, ge=0)
    holdout_failed: int = Field(default=0, ge=0)
    blocking_count: int = Field(default=0, ge=0)
    advisory_count: int = Field(default=0, ge=0)
    unverified_count: int = Field(default=0, ge=0)
    spec_sha256: str | None = None
    holdout_manifest_sha256: str = ""
    receipt_sha256: str
    summary: str = ""
    created_at: datetime
    duration_ms: int = Field(default=0, ge=0)
    budget_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    unverified_dependencies: list[str] = Field(default_factory=list)
    delegation_id: str | None = None
    delivery_group_key: str = ""
    is_latest_for_run: bool = True
    is_latest_for_group: bool = True
    criterion_summary: list[VerificationCriterionSummary] = Field(default_factory=list)
    items: list[VerificationReceiptItemSummary] = Field(default_factory=list)
    blocking_findings: list[VerificationFindingSummary] = Field(default_factory=list)
    advisory_findings: list[VerificationFindingSummary] = Field(default_factory=list)
    screenshots: list[VerificationArtifactItem] = Field(default_factory=list)
    artifacts: list[VerificationArtifactItem] = Field(default_factory=list)


class VerificationReceiptsResponse(StrictModel):
    """Reverse-chronological list of verification receipts for one project."""

    ok: bool = True
    project_slug: str
    total: int = Field(default=0, ge=0)
    latest_receipt: VerificationReceiptView | None = None
    latest_by_run: list[VerificationReceiptView] = Field(default_factory=list)
    receipts: list[VerificationReceiptView] = Field(default_factory=list)


def _api_error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(error=message).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


def _validate_project_key(slug: str) -> str | None:
    cleaned = slug.strip()
    if not cleaned or ".." in cleaned or "/" in cleaned or "\\" in cleaned or "\x00" in cleaned:
        return None
    if not _SAFE_SLUG_RE.match(cleaned):
        return None
    return cleaned


def _has_symlink_below(root: Path, target: Path) -> bool:
    """Return True if ``target`` or any ancestor strictly beneath ``root`` is a symlink."""
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True
    cursor = root
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return True
    return False


def _resolve_verification_dir(olympus_home: Path, slug: str) -> Path | None:
    """Resolve ``$OLYMPUS_HOME/projects/<slug-or-id>/verification`` strictly read-only."""
    projects_root = (olympus_home / "projects").resolve()
    if not projects_root.is_dir():
        return None

    candidates: list[Path] = [projects_root / slug / "verification"]

    global_db = olympus_home / "global.db"
    if global_db.is_file():
        conn: sqlite3.Connection | None = None
        try:
            conn = open_sqlite_readonly(global_db)
            row = conn.execute(
                """
                SELECT project_id, slug, state_dir
                FROM projects
                WHERE slug = ? OR project_id = ?
                LIMIT 1
                """,
                (slug, slug),
            ).fetchone()
            if row is not None:
                raw_state = str(row["state_dir"] or "").strip()
                if raw_state:
                    candidates.append(Path(raw_state) / "verification")
                row_slug = _validate_project_key(str(row["slug"] or ""))
                if row_slug:
                    candidates.append(projects_root / row_slug / "verification")
                row_pid = _validate_project_key(str(row["project_id"] or ""))
                if row_pid:
                    candidates.append(projects_root / row_pid / "verification")
        except sqlite3.Error:
            pass
        finally:
            if conn is not None:
                conn.close()

    for candidate in candidates:
        try:
            if _has_symlink_below(projects_root, candidate):
                continue
            resolved = candidate.resolve(strict=False)
            if not resolved.is_relative_to(projects_root):
                continue
            if resolved.is_dir():
                return resolved
        except OSError:
            continue
    return None


def redact_sensitive_text(
    text: str,
    *,
    verification_dir: Path | None = None,
    olympus_home: Path | None = None,
) -> str:
    """Scrub host filesystem paths and common secret/token formats from text."""
    if not text:
        return ""
    cleaned = text
    if verification_dir is not None:
        vdir = str(verification_dir.resolve())
        cleaned = cleaned.replace(vdir + "/", "")
        cleaned = cleaned.replace(vdir, "<verification>")
    if olympus_home is not None:
        ohome = str(olympus_home.resolve())
        cleaned = cleaned.replace(ohome, "$OLYMPUS_HOME")
    cleaned = _PEM_PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", cleaned)
    cleaned = _BEARER_TOKEN_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _KNOWN_SECRET_TOKEN_RE.sub("[REDACTED]", cleaned)
    cleaned = _KEY_VALUE_SECRET_RE.sub(
        lambda m: (
            f"{m.group(1)}{m.group(2)}{m.group(1)}{m.group(3)}"
            f"{m.group(4)}[REDACTED]{m.group(4)}"
        ),
        cleaned,
    )
    cleaned = _UNIX_HOME_PATH_RE.sub("/<home>", cleaned)
    cleaned = _WINDOWS_HOME_PATH_RE.sub("<home>", cleaned)
    return cleaned


def _artifact_url(slug: str, relpath: str) -> str:
    return f"/api/projects/{quote(slug, safe='')}/verification-artifacts/{quote(relpath, safe='/')}"


def _is_allowed_artifact_parts(parts: tuple[str, ...]) -> bool:
    """Only allow artifacts strictly beneath ``receipts/<run_id>/artifacts/...``."""
    return (
        len(parts) >= 4
        and parts[0] == "receipts"
        and parts[2] == "artifacts"
        and ".." not in parts[1]
        and bool(_SAFE_RUN_ID_RE.match(parts[1]))
    )


def _resolve_safe_artifact_entry(
    raw_ref: str,
    *,
    slug: str,
    verification_dir: Path,
    max_bytes: int = MAX_VERIFICATION_ARTIFACT_BYTES,
) -> VerificationArtifactItem | None:
    """Resolve an artifact reference strictly under ``receipts/<run_id>/artifacts/``."""
    cleaned = raw_ref.strip()
    if not cleaned or "\x00" in cleaned:
        return None
    raw_path = Path(cleaned)
    candidate = raw_path if raw_path.is_absolute() else (verification_dir / raw_path)
    try:
        resolved = candidate.resolve(strict=False)
    except OSError:
        return None
    if not resolved.is_relative_to(verification_dir):
        return None
    if _has_symlink_below(verification_dir, candidate):
        return None
    rel = resolved.relative_to(verification_dir)
    if not _is_allowed_artifact_parts(rel.parts):
        return None
    ext = resolved.suffix.lower()
    media_type = ALLOWED_ARTIFACT_MEDIA_TYPES.get(ext)
    if media_type is None or not resolved.is_file():
        return None
    try:
        size = resolved.stat().st_size
    except OSError:
        return None
    if size > max_bytes:
        return None
    rel_posix = rel.as_posix()
    return VerificationArtifactItem(
        relpath=rel_posix,
        filename=resolved.name,
        url=_artifact_url(slug, rel_posix),
        media_type=media_type,
        size_bytes=size,
        is_image=ext in IMAGE_ARTIFACT_EXTENSIONS,
    )


_CRITERION_SOURCE_RANK: dict[str, int] = {
    "acceptance_spec": 0,
    "holdout": 1,
    "exploratory": 2,
}


def _load_run_to_delegation_map(olympus_home: Path, slug: str) -> dict[str, str]:
    """Read-only lookup mapping dispatched ``run_id`` -> latest ``delegation_id``."""
    global_db = olympus_home / "global.db"
    if not global_db.is_file():
        return {}
    conn: sqlite3.Connection | None = None
    mapping: dict[str, str] = {}
    try:
        conn = open_sqlite_readonly(global_db)
        rows = conn.execute(
            """
            SELECT d.delegation_id, d.dispatched_run_ids_json
            FROM delegations d
            LEFT JOIN projects p ON d.project_id = p.project_id
            WHERE p.slug = ? OR p.project_id = ?
            ORDER BY d.updated_at DESC, d.created_at DESC
            """,
            (slug, slug),
        ).fetchall()
        for row in rows:
            delegation_id = str(row["delegation_id"] or "").strip()
            if not delegation_id:
                continue
            raw_json = str(row["dispatched_run_ids_json"] or "[]")
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, list):
                continue
            for raw_run_id in parsed:
                run_id = str(raw_run_id or "").strip()
                if run_id:
                    mapping.setdefault(run_id, delegation_id)
    except sqlite3.Error:
        return {}
    finally:
        if conn is not None:
            conn.close()
    return mapping


def _count_item_evidence(
    item_id: str,
    direct_artifact: VerificationArtifactItem | None,
    all_artifacts: Sequence[VerificationArtifactItem],
) -> int:
    """Count distinct allowlisted artifacts attributable to one verification item."""
    matched: set[str] = set()
    if direct_artifact is not None:
        matched.add(direct_artifact.relpath)
    normalized_token = re.sub(r"[^a-z0-9]+", "", item_id.lower())
    raw_lower = item_id.lower().strip()
    if len(normalized_token) >= 3:
        raw_pattern = rf"(?<![a-z0-9]){re.escape(raw_lower)}(?![a-z0-9])" if raw_lower else ""
        for art in all_artifacts:
            name_norm = re.sub(r"[^a-z0-9]+", "", art.filename.lower())
            if normalized_token in name_norm or (
                raw_pattern and re.search(raw_pattern, art.relpath.lower())
            ):
                matched.add(art.relpath)
    return len(matched)


def _project_receipt_view(
    receipt: VerificationReceipt,
    *,
    slug: str,
    verification_dir: Path,
    olympus_home: Path,
    delegation_id: str | None = None,
    is_latest_for_run: bool = True,
    is_latest_for_group: bool = True,
) -> VerificationReceiptView:
    artifacts_by_rel: dict[str, VerificationArtifactItem] = {}

    def _register_artifact(raw_ref: str) -> VerificationArtifactItem | None:
        entry = _resolve_safe_artifact_entry(
            raw_ref,
            slug=slug,
            verification_dir=verification_dir,
        )
        if entry is not None:
            artifacts_by_rel.setdefault(entry.relpath, entry)
        return entry

    for raw_path in receipt.artifact_paths:
        _register_artifact(raw_path)

    item_views: list[VerificationReceiptItemSummary] = []
    for item in receipt.items:
        art = _register_artifact(item.evidence_ref) if item.evidence_ref else None
        observed_clean = redact_sensitive_text(
            item.observed,
            verification_dir=verification_dir,
            olympus_home=olympus_home,
        )
        unverified_clean = redact_sensitive_text(
            item.unverified_reason,
            verification_dir=verification_dir,
            olympus_home=olympus_home,
        )
        if observed_clean:
            evidence_summary = observed_clean
        elif unverified_clean:
            evidence_summary = unverified_clean
        elif art is not None:
            evidence_summary = art.relpath
        elif item.evidence_ref:
            # Never leak host absolute paths when ref is outside verification_dir.
            if "/" in item.evidence_ref or "\\" in item.evidence_ref:
                evidence_summary = "<redacted-path>"
            else:
                evidence_summary = redact_sensitive_text(
                    item.evidence_ref,
                    verification_dir=verification_dir,
                    olympus_home=olympus_home,
                )
        else:
            evidence_summary = ""
        item_views.append(
            VerificationReceiptItemSummary(
                item_id=item.item_id,
                source=item.source,
                title=redact_sensitive_text(
                    item.title,
                    verification_dir=verification_dir,
                    olympus_home=olympus_home,
                ),
                status=item.status,
                evidence_summary=evidence_summary,
                evidence_url=art.url if art is not None else None,
                external_dep_name=item.external_dep_name,
                unverified_reason=unverified_clean,
            )
        )

    def _project_finding(finding: Any) -> VerificationFindingSummary:
        art = _register_artifact(finding.evidence_ref) if finding.evidence_ref else None
        return VerificationFindingSummary(
            finding_id=finding.finding_id,
            severity=finding.severity,
            title=redact_sensitive_text(
                finding.title,
                verification_dir=verification_dir,
                olympus_home=olympus_home,
            ),
            description=redact_sensitive_text(
                finding.description,
                verification_dir=verification_dir,
                olympus_home=olympus_home,
            ),
            repro_steps=[
                redact_sensitive_text(
                    step,
                    verification_dir=verification_dir,
                    olympus_home=olympus_home,
                )
                for step in finding.repro_steps
            ],
            remediation_hint=redact_sensitive_text(
                finding.remediation_hint,
                verification_dir=verification_dir,
                olympus_home=olympus_home,
            ),
            evidence_url=art.url if art is not None else None,
        )

    blocking_views = [_project_finding(f) for f in receipt.blocking_findings]
    advisory_views = [_project_finding(f) for f in receipt.advisory_findings]

    acceptance_items = [i for i in receipt.items if i.source == "acceptance_spec"]
    acceptance_total = (
        len(acceptance_items) if acceptance_items else receipt.acceptance_total
    )
    acceptance_passed = (
        sum(1 for i in acceptance_items if i.status == "passed")
        if acceptance_items
        else receipt.acceptance_passed
    )
    acceptance_failed = (
        sum(1 for i in acceptance_items if i.status == "failed")
        if acceptance_items
        else receipt.acceptance_failed
    )
    acceptance_unverified = (
        sum(1 for i in acceptance_items if i.status in {"unverified", "skipped"})
        if acceptance_items
        else receipt.acceptance_unverified
    )

    holdout_items = [i for i in receipt.items if i.source == "holdout"]
    holdout_total = max(len(holdout_items), receipt.holdout_total)
    holdout_passed = (
        sum(1 for i in holdout_items if i.status == "passed")
        if holdout_items
        else receipt.holdout_passed
    )
    holdout_failed = (
        sum(1 for i in holdout_items if i.status == "failed")
        if holdout_items
        else receipt.holdout_failed
    )

    all_artifacts = sorted(artifacts_by_rel.values(), key=lambda a: a.relpath)
    screenshots = [a for a in all_artifacts if a.is_image]

    artifact_by_url = {a.url: a for a in all_artifacts}
    indexed_criteria: list[tuple[int, int, VerificationCriterionSummary]] = []
    for idx, iv in enumerate(item_views):
        direct_art = artifact_by_url.get(iv.evidence_url) if iv.evidence_url else None
        indexed_criteria.append(
            (
                _CRITERION_SOURCE_RANK.get(iv.source, 99),
                idx,
                VerificationCriterionSummary(
                    id=iv.item_id,
                    title=iv.title,
                    status=iv.status,
                    evidence_count=_count_item_evidence(
                        iv.item_id, direct_art, all_artifacts
                    ),
                    source=iv.source,
                    observed=iv.evidence_summary or iv.unverified_reason,
                    external_dep_name=iv.external_dep_name,
                ),
            )
        )
    indexed_criteria.sort(key=lambda entry: (entry[0], entry[1]))
    criterion_summary = [entry[2] for entry in indexed_criteria]
    delivery_group_key = delegation_id or receipt.run_id

    return VerificationReceiptView(
        receipt_id=receipt.receipt_id,
        run_id=receipt.run_id,
        project_slug=receipt.project_slug,
        round_index=receipt.round_index,
        max_rounds=receipt.max_rounds,
        risk_tier=receipt.risk_tier,
        verdict=receipt.verdict,
        isolation_mode=receipt.isolation_level,
        acceptance_total=acceptance_total,
        acceptance_passed=acceptance_passed,
        acceptance_failed=acceptance_failed,
        acceptance_unverified=acceptance_unverified,
        holdout_total=holdout_total,
        holdout_passed=holdout_passed,
        holdout_failed=holdout_failed,
        blocking_count=len(blocking_views),
        advisory_count=len(advisory_views),
        unverified_count=len(receipt.unverified_items),
        spec_sha256=receipt.acceptance_spec_hash,
        holdout_manifest_sha256=receipt.holdout_manifest_hash,
        receipt_sha256=receipt.content_hash,
        summary=redact_sensitive_text(
            receipt.summary,
            verification_dir=verification_dir,
            olympus_home=olympus_home,
        ),
        created_at=receipt.created_at,
        duration_ms=receipt.duration_ms,
        budget_ratio=receipt.budget_ratio,
        unverified_dependencies=list(receipt.unverified_dependencies),
        delegation_id=delegation_id,
        delivery_group_key=delivery_group_key,
        is_latest_for_run=is_latest_for_run,
        is_latest_for_group=is_latest_for_group,
        criterion_summary=criterion_summary,
        items=item_views,
        blocking_findings=blocking_views,
        advisory_findings=advisory_views,
        screenshots=screenshots,
        artifacts=all_artifacts,
    )


def _validate_artifact_relpath(raw_relpath: str) -> tuple[str, ...] | None:
    """Validate URL relative path strictly before touching the filesystem."""
    for candidate in (raw_relpath, unquote(raw_relpath)):
        if (
            not candidate
            or "\x00" in candidate
            or "\\" in candidate
            or candidate.startswith("/")
        ):
            return None
        parts = candidate.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            return None
    parts_tuple = tuple(raw_relpath.split("/"))
    return parts_tuple


def build_verification_router(
    olympus_home: Path,
    *,
    max_artifact_bytes: int = MAX_VERIFICATION_ARTIFACT_BYTES,
) -> APIRouter:
    """Create a strictly read-only APIRouter for verification receipts & artifacts."""
    router = APIRouter()
    resolved_home = olympus_home.expanduser().resolve()
    error_responses: dict[int | str, dict[str, Any]] = {
        400: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
    }

    @router.get(
        "/api/projects/{slug}/verification-receipts",
        response_model=VerificationReceiptsResponse,
        responses={400: {"model": ErrorResponse}},
    )
    def list_project_verification_receipts(
        slug: str,
        limit: int = Query(default=20, ge=1, le=100),
        run_id: str | None = Query(default=None),
        deduplicate: bool = Query(default=False),
    ) -> VerificationReceiptsResponse | JSONResponse:
        safe_slug = _validate_project_key(slug)
        if safe_slug is None:
            return _api_error(400, f"Invalid project slug: {slug!r}")

        safe_run_id: str | None = None
        if run_id is not None and run_id.strip():
            cleaned_run = run_id.strip()
            if ".." in cleaned_run or not _SAFE_RUN_ID_RE.match(cleaned_run):
                return _api_error(400, f"Invalid run_id: {run_id!r}")
            safe_run_id = cleaned_run

        verification_dir = _resolve_verification_dir(resolved_home, safe_slug)
        if verification_dir is None:
            return VerificationReceiptsResponse(
                project_slug=safe_slug,
                total=0,
                latest_receipt=None,
                latest_by_run=[],
                receipts=[],
            )

        receipts_root = verification_dir / "receipts"
        if not receipts_root.is_dir() or _has_symlink_below(verification_dir, receipts_root):
            return VerificationReceiptsResponse(
                project_slug=safe_slug,
                total=0,
                latest_receipt=None,
                latest_by_run=[],
                receipts=[],
            )

        receipts_by_id: dict[str, VerificationReceipt] = {}
        run_dirs = (
            [receipts_root / safe_run_id]
            if safe_run_id is not None
            else sorted(receipts_root.iterdir(), key=lambda p: p.name)
        )
        for run_dir in run_dirs:
            if not run_dir.is_dir() or _has_symlink_below(verification_dir, run_dir):
                continue
            try:
                if not run_dir.resolve().is_relative_to(verification_dir):
                    continue
                entries = sorted(run_dir.glob("round_*.json"), key=lambda p: p.name)
            except OSError:
                continue
            for receipt_file in entries:
                if _has_symlink_below(verification_dir, receipt_file):
                    continue
                try:
                    resolved_file = receipt_file.resolve()
                    if not resolved_file.is_relative_to(verification_dir):
                        continue
                    if not resolved_file.is_file():
                        continue
                    if resolved_file.stat().st_size > max_artifact_bytes:
                        continue
                    parsed = VerificationReceipt.model_validate_json(
                        resolved_file.read_text(encoding="utf-8")
                    )
                except Exception:  # noqa: BLE001 - skip corrupted/unreadable receipt files
                    continue
                existing = receipts_by_id.get(parsed.receipt_id)
                if existing is None or (
                    parsed.created_at.timestamp(),
                    parsed.round_index,
                ) > (
                    existing.created_at.timestamp(),
                    existing.round_index,
                ):
                    receipts_by_id[parsed.receipt_id] = parsed

        loaded_receipts = sorted(
            receipts_by_id.values(),
            key=lambda r: (
                r.created_at.timestamp(),
                r.round_index,
                r.run_id,
                r.receipt_id,
            ),
            reverse=True,
        )
        run_to_delegation = _load_run_to_delegation_map(resolved_home, safe_slug)

        seen_runs: set[str] = set()
        seen_groups: set[str] = set()
        latest_run_flags: dict[str, bool] = {}
        latest_group_flags: dict[str, bool] = {}
        latest_group_receipts: list[VerificationReceipt] = []

        for receipt in loaded_receipts:
            is_latest_run = receipt.run_id not in seen_runs
            seen_runs.add(receipt.run_id)
            latest_run_flags[receipt.receipt_id] = is_latest_run

            group_key = run_to_delegation.get(receipt.run_id) or receipt.run_id
            is_latest_group = group_key not in seen_groups
            seen_groups.add(group_key)
            latest_group_flags[receipt.receipt_id] = is_latest_group
            if is_latest_group:
                latest_group_receipts.append(receipt)

        projected_cache: dict[str, VerificationReceiptView] = {}

        def _get_view(receipt: VerificationReceipt) -> VerificationReceiptView:
            cached = projected_cache.get(receipt.receipt_id)
            if cached is not None:
                return cached
            view = _project_receipt_view(
                receipt,
                slug=safe_slug,
                verification_dir=verification_dir,
                olympus_home=resolved_home,
                delegation_id=run_to_delegation.get(receipt.run_id),
                is_latest_for_run=latest_run_flags.get(receipt.receipt_id, True),
                is_latest_for_group=latest_group_flags.get(receipt.receipt_id, True),
            )
            projected_cache[receipt.receipt_id] = view
            return view

        latest_by_run_views = [_get_view(r) for r in latest_group_receipts[:limit]]
        selected_receipts = (
            latest_group_receipts[:limit] if deduplicate else loaded_receipts[:limit]
        )
        views = [_get_view(r) for r in selected_receipts]
        total = len(latest_group_receipts) if deduplicate else len(loaded_receipts)

        return VerificationReceiptsResponse(
            project_slug=safe_slug,
            total=total,
            latest_receipt=latest_by_run_views[0] if latest_by_run_views else None,
            latest_by_run=latest_by_run_views,
            receipts=views,
        )

    @router.get(
        "/api/projects/{slug}/verification-artifacts/{artifact_relpath:path}",
        responses={
            **error_responses,
            200: {
                "description": "Allowlisted read-only verification artifact",
                "content": {
                    "image/png": {"schema": {"type": "string", "format": "binary"}},
                    "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
                    "image/webp": {"schema": {"type": "string", "format": "binary"}},
                    "application/json": {"schema": {"type": "string"}},
                    "text/plain": {"schema": {"type": "string"}},
                },
            },
            413: {"model": ErrorResponse},
        },
    )
    def get_project_verification_artifact(slug: str, artifact_relpath: str) -> Response:
        safe_slug = _validate_project_key(slug)
        if safe_slug is None:
            return _api_error(400, f"Invalid project slug: {slug!r}")

        parts = _validate_artifact_relpath(artifact_relpath)
        if parts is None:
            return _api_error(400, "Invalid artifact path: traversal segments are forbidden.")
        if not _is_allowed_artifact_parts(parts):
            return _api_error(
                403,
                "Access forbidden: artifacts must reside under receipts/<run_id>/artifacts/.",
            )

        verification_dir = _resolve_verification_dir(resolved_home, safe_slug)
        if verification_dir is None:
            return _api_error(404, f"Verification directory not found for project {safe_slug!r}.")

        candidate = verification_dir.joinpath(*parts)
        if _has_symlink_below(verification_dir, candidate):
            return _api_error(400, "Symlink access is forbidden in verification artifacts.")
        try:
            resolved_target = candidate.resolve(strict=False)
        except OSError:
            return _api_error(400, "Invalid artifact path.")
        if not resolved_target.is_relative_to(verification_dir):
            return _api_error(400, "Artifact path escapes project verification directory.")

        ext = resolved_target.suffix.lower()
        media_type = ALLOWED_ARTIFACT_MEDIA_TYPES.get(ext)
        if media_type is None:
            return _api_error(403, f"Artifact extension {ext!r} is not allowlisted.")

        if not resolved_target.is_file():
            return _api_error(404, "Verification artifact not found.")
        try:
            size = resolved_target.stat().st_size
        except OSError:
            return _api_error(404, "Verification artifact not found.")
        if size > max_artifact_bytes:
            return _api_error(
                413,
                f"Verification artifact exceeds maximum size limit ({max_artifact_bytes} bytes).",
            )

        data = resolved_target.read_bytes()
        if ext in TEXT_ARTIFACT_EXTENSIONS:
            redacted = redact_sensitive_text(
                data.decode("utf-8", errors="replace"),
                verification_dir=verification_dir,
                olympus_home=resolved_home,
            )
            data = redacted.encode("utf-8")
        return Response(
            content=data,
            media_type=media_type,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=60",
            },
        )

    return router


__all__ = [
    "ALLOWED_ARTIFACT_MEDIA_TYPES",
    "IMAGE_ARTIFACT_EXTENSIONS",
    "MAX_VERIFICATION_ARTIFACT_BYTES",
    "VerificationArtifactItem",
    "VerificationCriterionSummary",
    "VerificationFindingSummary",
    "VerificationReceiptItemSummary",
    "VerificationReceiptView",
    "VerificationReceiptsResponse",
    "build_verification_router",
    "redact_sensitive_text",
]

"""Read-only Olympus SQLite + overrides.jsonl signal harvester for Nyx Dream."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from olympus.core.global_store import open_sqlite_readonly
from olympus.core.provisioning_rules import validate_project_slug
from olympus.core.verification_contracts import VerificationFinding, VerificationReceipt
from olympus.memory.contracts import (
    MAX_RECENT_VERIFIED_DELIVERIES,
    DreamSignal,
    NyxMemoryError,
    PostDeliveryCaptureResult,
    build_lesson_id,
    redact_secrets,
    slugify_lesson_topic,
    today_iso_date,
    utcnow_iso,
)
from olympus.memory.index import NyxIndex
from olympus.memory.vault import NyxVault

logger = logging.getLogger(__name__)

_USER_FEEDBACK_CUE_RE = re.compile(
    r"(?:"
    r"不要|别再|禁止|以后|记住|改为|换成|太啰嗦|不对|取消了|停用|不要再|千万别|"
    r"\b(?:never|always|from now on|stop|do not|don't|remember to|prefer)\b"
    r")",
    re.IGNORECASE,
)


def load_dream_state(vault: NyxVault) -> dict[str, Any]:
    """Read .dream/state.json if present without mutating disk."""
    vault._assert_no_symlinks(vault.dream_state_path)
    if not vault.dream_state_path.exists():
        return {}
    if not vault.dream_state_path.is_file():
        raise NyxMemoryError(f"Dream state {vault.dream_state_path} is not a regular file.")
    try:
        raw = json.loads(vault.dream_state_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def save_dream_state(vault: NyxVault, state: dict[str, Any]) -> Path:
    """Atomically persist .dream/state.json with symlink protection."""
    with vault._document_lock(vault.dream_state_path):
        vault._assert_no_symlinks(vault.dream_state_path)
        vault.dream_dir.mkdir(parents=True, exist_ok=True)
        vault._assert_no_symlinks(vault.dream_state_path)
        payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        vault._atomic_write_text(vault.dream_state_path, payload)
        return vault.dream_state_path


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not ts.strip():
        return None
    try:
        parsed = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except ValueError:
        return None


def _resolve_cutoff_iso(
    vault: NyxVault,
    *,
    lookback_days: int,
    since_iso: str | None,
    ignore_watermark: bool,
) -> str:
    if since_iso is not None and since_iso.strip():
        parsed = _parse_iso(since_iso)
        if parsed is None:
            raise NyxMemoryError(f"Invalid since_iso timestamp {since_iso!r}.")
        return parsed.isoformat()

    lookback_dt = datetime.now(UTC) - timedelta(days=max(1, lookback_days))
    if not ignore_watermark:
        state = load_dream_state(vault)
        wm_dt = _parse_iso(str(state.get("last_harvest_at") or ""))
        if wm_dt is not None and wm_dt > lookback_dt:
            return wm_dt.isoformat()
    return lookback_dt.isoformat()


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _compact_text(text: str, *, max_chars: int = 420) -> str:
    sanitized = redact_secrets(text)
    compact = " ".join(line.strip() for line in sanitized.splitlines() if line.strip())
    if len(compact) > max_chars:
        return compact[: max_chars - 3].rstrip() + "..."
    return compact


def _is_after_cutoff(ts_str: str | None, cutoff_dt: datetime) -> bool:
    parsed = _parse_iso(ts_str)
    if parsed is None:
        return True
    return parsed >= cutoff_dt


def _harvest_global_db(
    global_db: Path,
    *,
    cutoff_dt: datetime,
    candidates: list[dict[str, Any]],
) -> list[tuple[str, Path]]:
    """Read escalations, zeus_messages, and active project DB paths from global.db read-only."""
    if global_db.is_symlink() or not global_db.is_file():
        return []

    project_dbs: list[tuple[str, Path]] = []
    project_slug_by_id: dict[str, str] = {}
    conn: sqlite3.Connection | None = None
    try:
        conn = open_sqlite_readonly(global_db)

        if _table_exists(conn, "projects"):
            for row in conn.execute(
                "SELECT project_id, slug, state_dir, status FROM projects"
            ).fetchall():
                pid = str(row["project_id"])
                slug = str(row["slug"])
                project_slug_by_id[pid] = slug
                if str(row["status"]) == "active" and row["state_dir"]:
                    state_dir = Path(str(row["state_dir"])).expanduser()
                    db_candidate = state_dir / "olympus.db"
                    if not state_dir.is_symlink() and not db_candidate.is_symlink():
                        project_dbs.append((slug, db_candidate))

        if _table_exists(conn, "escalations"):
            rows = conn.execute(
                """
                SELECT
                    escalation_id, project_id, category, risk_tier, status,
                    question_summary, resolution_source, grounding_refs_json,
                    ruling_payload_json, profile_rule_suggestion, updated_at
                FROM escalations
                ORDER BY updated_at DESC
                LIMIT 100
                """
            ).fetchall()
            for row in rows:
                updated_at = str(row["updated_at"] or "")
                if not _is_after_cutoff(updated_at, cutoff_dt):
                    continue
                esc_id = str(row["escalation_id"])
                esc_project_id = (
                    str(row["project_id"]) if row["project_id"] is not None else None
                )
                esc_slug = (
                    project_slug_by_id.get(esc_project_id) if esc_project_id else None
                )
                suggestion = str(row["profile_rule_suggestion"] or "").strip()
                res_source = str(row["resolution_source"] or "").strip()
                status = str(row["status"] or "").strip()
                try:
                    refs = [
                        str(r).strip()
                        for r in json.loads(str(row["grounding_refs_json"] or "[]"))
                        if str(r).strip()
                    ]
                except json.JSONDecodeError:
                    refs = []
                question = _compact_text(str(row["question_summary"] or ""), max_chars=240)

                if suggestion:
                    candidates.append(
                        {
                            "kind": "escalation_profile_suggestion",
                            "priority": 1,
                            "requires_fb_triage": False,
                            "project_slug": esc_slug,
                            "source_ref": f"escalation:{esc_id}:suggestion",
                            "summary": _compact_text(
                                f"Escalation {esc_id} ({question}) suggested rule: {suggestion}"
                            ),
                            "grounding_refs": refs,
                            "preferred_rule": redact_secrets(suggestion)[:600],
                            "created_at": updated_at or utcnow_iso(),
                        }
                    )
                elif res_source == "user" and status in ("user_resolved", "applied"):
                    ruling_msg = ""
                    try:
                        payload = json.loads(str(row["ruling_payload_json"] or "{}"))
                        if isinstance(payload, dict):
                            ruling_msg = str(payload.get("ruling_message") or "").strip()
                    except json.JSONDecodeError:
                        ruling_msg = ""
                    if ruling_msg:
                        candidates.append(
                            {
                                "kind": "escalation_user_ruling",
                                "priority": 1,
                                "requires_fb_triage": False,
                                "project_slug": esc_slug,
                                "source_ref": f"escalation:{esc_id}:user_ruling",
                                "summary": _compact_text(
                                    f"User ruled on {esc_id} ({question}): {ruling_msg}"
                                ),
                                "grounding_refs": refs,
                                "preferred_rule": "",
                                "created_at": updated_at or utcnow_iso(),
                            }
                        )

        if _table_exists(conn, "zeus_messages"):
            rows = conn.execute(
                """
                SELECT message_id, content, created_at
                FROM zeus_messages
                WHERE role = 'user'
                ORDER BY created_at DESC
                LIMIT 80
                """
            ).fetchall()
            for row in rows:
                created_at = str(row["created_at"] or "")
                if not _is_after_cutoff(created_at, cutoff_dt):
                    continue
                content = str(row["content"] or "").strip()
                if not content or not _USER_FEEDBACK_CUE_RE.search(content):
                    continue
                msg_id = str(row["message_id"])
                candidates.append(
                    {
                        "kind": "user_feedback",
                        "priority": 2,
                        "requires_fb_triage": True,
                        "project_slug": None,
                        "source_ref": f"zeus_message:{msg_id}",
                        "summary": _compact_text(content, max_chars=400),
                        "grounding_refs": [f"user_message:{msg_id}"],
                        "preferred_rule": "",
                        "created_at": created_at or utcnow_iso(),
                    }
                )
    except (sqlite3.Error, OSError):
        return project_dbs
    finally:
        if conn is not None:
            conn.close()

    return project_dbs


def _harvest_project_db(
    project_slug: str,
    db_path: Path,
    *,
    cutoff_dt: datetime,
    candidates: list[dict[str, Any]],
) -> None:
    """Read rejected approvals and user corrections from one project's olympus.db read-only."""
    if db_path.is_symlink() or not db_path.is_file():
        return
    conn: sqlite3.Connection | None = None
    try:
        conn = open_sqlite_readonly(db_path)

        if _table_exists(conn, "approvals"):
            rows = conn.execute(
                """
                SELECT approval_id, run_id, target, decision, reason, created_at
                FROM approvals
                ORDER BY created_at DESC
                LIMIT 60
                """
            ).fetchall()
            for row in rows:
                created_at = str(row["created_at"] or "")
                if not _is_after_cutoff(created_at, cutoff_dt):
                    continue
                decision = str(row["decision"] or "").strip().lower()
                reason = str(row["reason"] or "").strip()
                if decision == "approved" or not reason:
                    continue
                app_id = str(row["approval_id"])
                run_id = str(row["run_id"])
                target = str(row["target"])
                candidates.append(
                    {
                        "kind": "approval_rejection",
                        "priority": 1,
                        "requires_fb_triage": True,
                        "project_slug": project_slug,
                        "source_ref": f"approval:{project_slug}:{app_id}",
                        "summary": _compact_text(
                            f"Run {run_id} {target} {decision}: {reason}",
                            max_chars=400,
                        ),
                        "grounding_refs": [f"projects/{project_slug}.md"],
                        "preferred_rule": "",
                        "created_at": created_at or utcnow_iso(),
                    }
                )

        if _table_exists(conn, "hermes_messages"):
            rows = conn.execute(
                """
                SELECT message_id, content, created_at
                FROM hermes_messages
                WHERE role = 'user'
                ORDER BY created_at DESC
                LIMIT 50
                """
            ).fetchall()
            for row in rows:
                created_at = str(row["created_at"] or "")
                if not _is_after_cutoff(created_at, cutoff_dt):
                    continue
                content = str(row["content"] or "").strip()
                if not content or not _USER_FEEDBACK_CUE_RE.search(content):
                    continue
                msg_id = str(row["message_id"])
                candidates.append(
                    {
                        "kind": "user_feedback",
                        "priority": 2,
                        "requires_fb_triage": True,
                        "project_slug": project_slug,
                        "source_ref": f"hermes_message:{project_slug}:{msg_id}",
                        "summary": _compact_text(content, max_chars=400),
                        "grounding_refs": [f"projects/{project_slug}.md"],
                        "preferred_rule": "",
                        "created_at": created_at or utcnow_iso(),
                    }
                )
    except (sqlite3.Error, OSError):
        return
    finally:
        if conn is not None:
            conn.close()


def harvest_dream_signals(
    vault: NyxVault,
    *,
    lookback_days: int = 7,
    since_iso: str | None = None,
    ignore_watermark: bool = False,
    max_signals: int = 40,
) -> list[DreamSignal]:
    """Harvest read-only Nyx Dream signals from overrides.jsonl, global.db, and project DBs."""
    vault._assert_no_symlinks(vault.context_dir)
    cutoff_iso = _resolve_cutoff_iso(
        vault,
        lookback_days=lookback_days,
        since_iso=since_iso,
        ignore_watermark=ignore_watermark,
    )
    cutoff_dt = _parse_iso(cutoff_iso) or (
        datetime.now(UTC) - timedelta(days=max(1, lookback_days))
    )

    raw_candidates: list[dict[str, Any]] = []

    # Priority 0: Pending Zeus ruling overrides (always harvested regardless of watermark)
    for ovr in vault.list_ruling_overrides(status="pending"):
        detail = ovr.user_reason
        if ovr.original_ruling:
            detail = f"Overturned Zeus ruling ({ovr.original_ruling[:140]}): {ovr.user_reason}"
        raw_candidates.append(
            {
                "kind": "zeus_override",
                "priority": 0,
                "requires_fb_triage": True,
                "project_slug": ovr.project_slug,
                "source_ref": f"override:{ovr.override_id}",
                "summary": _compact_text(detail, max_chars=450),
                "grounding_refs": list(ovr.original_grounding_refs),
                "preferred_rule": redact_secrets(ovr.preferred_rule),
                "override_id": ovr.override_id,
                "created_at": ovr.created_at,
            }
        )

    # Priority 1-2: Read-only global.db and registered project olympus.db files
    global_db = vault.olympus_home / "global.db"
    project_dbs = _harvest_global_db(global_db, cutoff_dt=cutoff_dt, candidates=raw_candidates)
    for slug, db_path in project_dbs:
        _harvest_project_db(slug, db_path, cutoff_dt=cutoff_dt, candidates=raw_candidates)

    # Deduplicate by source_ref (keeping newest), sort by (priority ASC, created_at DESC)
    seen_refs: set[str] = set()
    deduped: list[dict[str, Any]] = []
    by_priority: dict[int, list[dict[str, Any]]] = {}
    for item in sorted(raw_candidates, key=lambda x: str(x["created_at"]), reverse=True):
        ref = str(item["source_ref"])
        if ref in seen_refs:
            continue
        seen_refs.add(ref)
        by_priority.setdefault(int(item["priority"]), []).append(item)

    for prio in sorted(by_priority):
        deduped.extend(by_priority[prio])

    bounded = deduped[: max(1, max_signals)]

    fb_counter = 0
    sig_counter = 0
    signals: list[DreamSignal] = []
    for item in bounded:
        if item["requires_fb_triage"]:
            fb_counter += 1
            signal_id = f"FB-{fb_counter:02d}"
        else:
            sig_counter += 1
            signal_id = f"SIG-{sig_counter:02d}"
        signals.append(
            DreamSignal(
                signal_id=signal_id,
                kind=item["kind"],
                priority=int(item["priority"]),
                requires_fb_triage=bool(item["requires_fb_triage"]),
                project_slug=item.get("project_slug"),
                source_ref=str(item["source_ref"]),
                summary=str(item["summary"]),
                grounding_refs=list(item.get("grounding_refs") or []),
                preferred_rule=str(item.get("preferred_rule") or ""),
                override_id=item.get("override_id"),
                created_at=str(item.get("created_at") or utcnow_iso()),
            )
        )

    return signals


# ---- Deterministic Post-Delivery Context Capture (v0.5.1) -----------------

_PASSING_VERDICTS = frozenset({"pass", "pass_with_warnings"})
_SUMMARY_PLACEHOLDER_LOWER = "no summary recorded yet."
_MAX_HANDOFF_PROJECTS = 20
_MAX_ARGUS_LESSONS_PER_WAVE = 5
_MAX_DELIVERY_LEDGER_KEYS = 500
_H2_RE = re.compile(r"^##\s+(.+?)\s*$")
_H1_OR_H2_RE = re.compile(r"^#{1,2}\s+")


def is_passing_verification_verdict(verdict: str) -> bool:
    """Return True when an Argus verification verdict counts as PASS."""
    return str(verdict or "").strip().lower() in _PASSING_VERDICTS


def _find_h2_section_bounds(lines: list[str], heading: str) -> tuple[int, int] | None:
    """Return (heading_idx, end_idx_exclusive) for an exact ``## <heading>`` section."""
    target = heading.strip().lower()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        match = _H2_RE.match(line)
        if match and match.group(1).strip().lower() == target:
            start_idx = idx
            break
    if start_idx is None:
        return None
    end_idx = len(lines)
    for idx in range(start_idx + 1, len(lines)):
        if _H1_OR_H2_RE.match(lines[idx]):
            end_idx = idx
            break
    return start_idx, end_idx


def _extract_h2_bullets(text: str, heading: str) -> list[str]:
    """Extract existing top-level ``- `` bullet lines from an H2 section."""
    lines = text.splitlines()
    bounds = _find_h2_section_bounds(lines, heading)
    if bounds is None:
        return []
    start_idx, end_idx = bounds
    return [
        line.rstrip()
        for line in lines[start_idx + 1 : end_idx]
        if line.lstrip().startswith("- ")
    ]


def _set_h2_section_body(text: str, heading: str, body_lines: list[str]) -> str:
    """Replace an existing ``## <heading>`` section or append it cleanly at EOF."""
    lines = text.splitlines()
    bounds = _find_h2_section_bounds(lines, heading)
    block = [f"## {heading}", "", *body_lines]
    if bounds is None:
        prefix = lines[:]
        while prefix and not prefix[-1].strip():
            prefix.pop()
        merged = [*prefix, "", *block] if prefix else block
        return "\n".join(merged).rstrip() + "\n"

    start_idx, end_idx = bounds
    before = lines[:start_idx]
    after = lines[end_idx:]
    while before and not before[-1].strip():
        before.pop()
    while after and not after[0].strip():
        after.pop(0)
    merged_lines: list[str] = []
    if before:
        merged_lines.extend(before)
        merged_lines.append("")
    merged_lines.extend(block)
    if after:
        merged_lines.append("")
        merged_lines.extend(after)
    return "\n".join(merged_lines).rstrip() + "\n"


def _remove_h2_bullets_matching(text: str, heading: str, markers: set[str]) -> str | None:
    """Remove bullets containing any marker from ``## <heading>``; drops section if emptied."""
    if not markers or not text.strip():
        return None
    existing = _extract_h2_bullets(text, heading)
    if not existing:
        return None
    remaining = [item for item in existing if not any(marker in item for marker in markers)]
    if len(remaining) == len(existing):
        return None
    if remaining:
        return _set_h2_section_body(text, heading, remaining)
    lines = text.splitlines()
    bounds = _find_h2_section_bounds(lines, heading)
    if bounds is None:
        return None
    start_idx, end_idx = bounds
    before = lines[:start_idx]
    after = lines[end_idx:]
    while before and not before[-1].strip():
        before.pop()
    while after and not after[0].strip():
        after.pop(0)
    merged: list[str] = []
    if before:
        merged.extend(before)
    if before and after:
        merged.append("")
    if after:
        merged.extend(after)
    return ("\n".join(merged).rstrip() + "\n") if merged else ""


def _render_minimal_project_seed(
    vault: NyxVault,
    slug: str,
    *,
    project_name: str | None = None,
    project_root: Path | str | None = None,
    summary: str = "",
) -> str:
    if project_root is not None and str(project_root).strip():
        return vault.context_store.render_project_context_seed(
            slug,
            name=(project_name or slug).strip(),
            root_path=project_root,
            description=summary,
        )
    lines = [
        f"# {(project_name or slug).strip()}",
        "",
        f"- Slug: `{slug}`",
        "",
        "## Summary",
        "",
        summary.strip() or "No summary recorded yet.",
        "",
    ]
    return "\n".join(lines)


def _delivery_ledger_path(vault: NyxVault, slug: str) -> Path:
    return vault.dream_dir / f"deliveries_{slug}.json"


def _load_delivery_ledger(vault: NyxVault, slug: str) -> list[str]:
    path = _delivery_ledger_path(vault, slug)
    vault._assert_no_symlinks(path)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [str(item) for item in raw if isinstance(item, str) and item.strip()]
    except (json.JSONDecodeError, OSError):
        return []
    return []


def _save_delivery_ledger(vault: NyxVault, slug: str, keys: list[str]) -> None:
    path = _delivery_ledger_path(vault, slug)
    vault._assert_no_symlinks(path)
    vault.dream_dir.mkdir(parents=True, exist_ok=True)
    vault._assert_no_symlinks(path)
    bounded = keys[-_MAX_DELIVERY_LEDGER_KEYS:]
    vault._atomic_write_text(path, json.dumps(bounded, ensure_ascii=False, indent=2) + "\n")


def _clean_single_line(text: str, *, max_chars: int) -> str:
    cleaned = redact_secrets(_compact_text(text, max_chars=max_chars))
    return cleaned.replace("|", "/").strip()


def _format_changed_files_summary(changed_files: Sequence[str]) -> str:
    unique: list[str] = []
    seen: set[str] = set()
    for item in changed_files:
        norm = str(item).strip().replace("`", "")
        if norm and norm not in seen:
            seen.add(norm)
            unique.append(norm)
    if not unique:
        return "files: 0"
    preview = ", ".join(f"`{p}`" for p in unique[:3])
    suffix = ", ..." if len(unique) > 3 else ""
    return f"files: {len(unique)} ({preview}{suffix})"


def _format_verified_counts(receipt: VerificationReceipt) -> str:
    if receipt.acceptance_total > 0:
        acc_str = f"{receipt.acceptance_passed}/{receipt.acceptance_total}"
    else:
        passed_items = sum(1 for item in receipt.items if item.status == "passed")
        acc_str = f"{passed_items}/{len(receipt.items)}"
    if receipt.holdout_total > 0:
        return f"verified: {acc_str} (holdout {receipt.holdout_passed}/{receipt.holdout_total})"
    return f"verified: {acc_str}"


def _format_verdict_badge(receipt: VerificationReceipt) -> str:
    if str(receipt.verdict).strip().lower() == "pass_with_warnings" or receipt.advisory_findings:
        return "PASS (with warnings)"
    return "PASS"


def _normalize_commit_sha(commit_sha: str | None, *, length: int = 12) -> str:
    if not commit_sha:
        return "n/a"
    cleaned = re.sub(r"[^a-fA-F0-9]", "", commit_sha.strip())
    if not cleaned:
        return "n/a"
    return f"`{cleaned[: max(1, length)]}`"


def _fit_section_budget(
    doc: str,
    *,
    heading: str,
    entries: list[str],
    max_chars: int,
) -> str:
    """Keep as many newest entries in ``heading`` as fit within ``max_chars``."""
    trimmed = list(entries)
    while trimmed:
        candidate = _set_h2_section_body(doc, heading, trimmed)
        if len(candidate) <= max_chars:
            return candidate
        trimmed.pop()
    candidate = _set_h2_section_body(doc, heading, [entries[0][:240]]) if entries else doc
    if len(candidate) <= max_chars:
        return candidate
    return doc


def _build_argus_lesson_fields(
    *,
    slug: str,
    fail_receipt: VerificationReceipt,
    pass_receipt: VerificationReceipt,
    finding: VerificationFinding,
) -> tuple[str, str, str, list[str], str]:
    clean_title = _clean_single_line(finding.title, max_chars=116)
    title = f"Argus fix: {clean_title}"[:140]
    trigger = _clean_single_line(
        f"When implementing or updating changes related to {clean_title} in {slug}",
        max_chars=280,
    )
    remediation = _clean_single_line(finding.remediation_hint, max_chars=520)
    description = _clean_single_line(finding.description, max_chars=480)
    if remediation:
        rule = remediation
    else:
        rule = _clean_single_line(
            f"Prevent blocking defect '{clean_title}': {description}",
            max_chars=560,
        )
    tags = ["argus", "red-to-green", "verification", pass_receipt.risk_tier]

    body_lines = [
        f"- **Failed Round**: round {fail_receipt.round_index} (`{fail_receipt.receipt_id}`)",
        f"- **Verified Fix Round**: round {pass_receipt.round_index} (`{pass_receipt.receipt_id}`)",
        f"- **Finding ID**: `{finding.finding_id}`",
        f"- **Problem**: {description}",
    ]
    if finding.repro_steps:
        steps = "; ".join(
            _clean_single_line(step, max_chars=160) for step in finding.repro_steps[:4]
        )
        if steps:
            body_lines.append(f"- **Repro**: {steps}")
    if remediation:
        body_lines.append(f"- **Remediation**: {remediation}")
    if finding.evidence_ref.strip():
        ev = _clean_single_line(finding.evidence_ref, max_chars=200)
        body_lines.append(f"- **Evidence**: `{ev}`")
    if pass_receipt.summary.strip():
        pass_sum = _clean_single_line(pass_receipt.summary, max_chars=220)
        body_lines.append(f"- **Pass Summary**: {pass_sum}")
    body = "\n".join(body_lines)[:1_800]
    return title, trigger, rule, tags, body


def capture_argus_red_to_green_lessons(
    vault: NyxVault,
    *,
    pass_receipt: VerificationReceipt,
    prior_receipts: Sequence[VerificationReceipt],
    index: NyxIndex | None = None,
    date_str: str | None = None,
    rebuild_index: bool = True,
) -> tuple[list[str], list[str]]:
    """Deterministically synthesize lessons only when a wave went Argus FAIL -> PASS.

    Zero-noise invariant: a first-round PASS (or a wave with no prior blocking failure)
    produces zero lessons. Replays of the same ``(fail_receipt_id, finding_id)`` are
    strictly deduplicated.
    """
    if not is_passing_verification_verdict(pass_receipt.verdict):
        return [], []

    slug = validate_project_slug(pass_receipt.project_slug)
    today = date_str or pass_receipt.created_at.date().isoformat() or today_iso_date()

    same_run_prior = [
        r
        for r in prior_receipts
        if r.run_id == pass_receipt.run_id and r.round_index < pass_receipt.round_index
    ]
    if not same_run_prior:
        return [], []

    last_pass_round = max(
        (r.round_index for r in same_run_prior if is_passing_verification_verdict(r.verdict)),
        default=0,
    )
    wave_fail_receipts = sorted(
        (
            r
            for r in same_run_prior
            if r.round_index > last_pass_round
            and r.verdict == "fail"
            and len(r.blocking_findings) > 0
        ),
        key=lambda item: (item.round_index, item.receipt_id),
    )
    if not wave_fail_receipts:
        return [], []

    existing_lessons = vault.list_lessons(status=None, project_slug=slug, include_global=False)
    created_ids: list[str] = []
    skipped_ids: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()
    captured_budget = 0

    for fail_receipt in wave_fail_receipts:
        for finding in fail_receipt.blocking_findings:
            if captured_budget >= _MAX_ARGUS_LESSONS_PER_WAVE:
                break
            pair = (fail_receipt.receipt_id, finding.finding_id)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)

            fail_ref = f"verification_receipt:{fail_receipt.receipt_id}"
            pass_ref = f"verification_receipt:{pass_receipt.receipt_id}"
            finding_ref = f"verification_finding:{finding.finding_id}"
            run_ref = f"run:{pass_receipt.run_id}"

            duplicate = next(
                (
                    lesson
                    for lesson in existing_lessons
                    if fail_ref in lesson.grounding_refs and finding_ref in lesson.grounding_refs
                ),
                None,
            )
            if duplicate is not None:
                skipped_ids.append(duplicate.lesson_id)
                continue

            digest = hashlib.sha256(
                f"{fail_receipt.receipt_id}:{finding.finding_id}".encode()
            ).hexdigest()[:6]
            topic = slugify_lesson_topic(finding.title, max_len=28)
            lesson_id = build_lesson_id(f"argus-{topic}-{digest}", date_str=today)

            title, trigger, rule, tags, body = _build_argus_lesson_fields(
                slug=slug,
                fail_receipt=fail_receipt,
                pass_receipt=pass_receipt,
                finding=finding,
            )
            rec, _ = vault.upsert_lesson(
                lesson_id=lesson_id,
                title=title,
                trigger=trigger,
                rule=rule,
                project_slug=slug,
                tags=tags,
                source="argus_red_to_green",
                grounding_refs=[fail_ref, pass_ref, finding_ref, run_ref],
                body=body,
                date_str=today,
            )
            created_ids.append(rec.lesson_id)
            existing_lessons.append(rec)
            captured_budget += 1

    if created_ids and rebuild_index:
        (index or NyxIndex(vault)).rebuild()

    return created_ids, skipped_ids


def capture_verified_delivery(
    vault: NyxVault,
    *,
    receipt: VerificationReceipt,
    goal_summary: str = "",
    changed_files: Sequence[str] = (),
    commit_sha: str | None = None,
    project_name: str | None = None,
    project_root: Path | str | None = None,
    prior_receipts: Sequence[VerificationReceipt] = (),
    consume_pending_overrides: bool = True,
    index: NyxIndex | None = None,
    date_str: str | None = None,
) -> PostDeliveryCaptureResult:
    """Deterministically refresh project context, handoff, red-to-green lessons, and overrides.

    Zero LLM calls. Strictly idempotent per ``(run_id, receipt_id)`` and safe under
    concurrent multi-project execution via per-document locks and atomic replacement.
    """
    slug = validate_project_slug(receipt.project_slug)
    result = PostDeliveryCaptureResult(
        project_slug=slug,
        run_id=receipt.run_id,
        receipt_id=receipt.receipt_id,
        verdict=str(receipt.verdict),
    )
    if not is_passing_verification_verdict(receipt.verdict):
        return result

    today = date_str or receipt.created_at.date().isoformat() or today_iso_date()
    clean_goal = _clean_single_line(
        goal_summary or receipt.summary or f"Verified delivery for {slug}",
        max_chars=160,
    )
    files_str = _format_changed_files_summary(changed_files)
    verified_str = _format_verified_counts(receipt)
    commit_str = _normalize_commit_sha(commit_sha, length=12)
    short_commit_str = _normalize_commit_sha(commit_sha, length=7)
    verdict_badge = _format_verdict_badge(receipt)
    dedup_key = f"{receipt.run_id}:{receipt.receipt_id}"
    run_token = f"run:{receipt.run_id}"
    receipt_token = f"`{receipt.receipt_id}`"

    delivery_bullet = (
        f"- **{today}** | {clean_goal} | {files_str} | "
        f"{verified_str} | {short_commit_str}"
    )

    summary_backfilled = False
    deduplicated = False
    is_older_replay = False
    pending_ledger: list[str] | None = None
    pending_backfilled = False

    def _transform_project(existing: str) -> str | None:
        nonlocal deduplicated, is_older_replay, pending_ledger, pending_backfilled
        ledger = _load_delivery_ledger(vault, slug)
        existing_bullets = _extract_h2_bullets(existing, "Recent Verified Deliveries")
        already_in_doc = any(
            run_token in item and receipt.receipt_id in item for item in existing_bullets
        )
        in_ledger = dedup_key in ledger
        if in_ledger or already_in_doc:
            deduplicated = True
            if in_ledger:
                is_older_replay = bool(ledger) and ledger[-1] != dedup_key
            elif existing_bullets:
                is_older_replay = not (
                    run_token in existing_bullets[0] and receipt.receipt_id in existing_bullets[0]
                )
            return None

        local_backfilled = False
        if not existing.strip():
            doc = _render_minimal_project_seed(
                vault,
                slug,
                project_name=project_name,
                project_root=project_root,
                summary=clean_goal,
            )
            if clean_goal:
                local_backfilled = True
        else:
            doc = existing
            lines = doc.splitlines()
            bounds = _find_h2_section_bounds(lines, "Summary")
            if bounds is not None and clean_goal:
                s_start, s_end = bounds
                body_text = "\n".join(lines[s_start + 1 : s_end]).strip()
                if body_text.lower() == _SUMMARY_PLACEHOLDER_LOWER:
                    doc = _set_h2_section_body(doc, "Summary", [clean_goal])
                    local_backfilled = True

        merged_entries = [delivery_bullet, *existing_bullets][:MAX_RECENT_VERIFIED_DELIVERIES]
        updated_doc = _fit_section_budget(
            doc,
            heading="Recent Verified Deliveries",
            entries=merged_entries,
            max_chars=vault.context_store.project_max_chars,
        )
        if updated_doc == existing:
            return None
        pending_ledger = [*ledger, dedup_key]
        pending_backfilled = local_backfilled
        return updated_doc

    def _commit_project_ledger() -> None:
        nonlocal summary_backfilled
        if pending_ledger is not None:
            _save_delivery_ledger(vault, slug, pending_ledger)
        summary_backfilled = pending_backfilled

    project_updated, _ = vault.update_project_atomic(
        slug,
        _transform_project,
        on_committed=_commit_project_ledger,
    )

    handoff_bullet = (
        f"- **{slug}** (`{today}` | {verdict_badge}): {clean_goal} — "
        f"{verified_str}, {files_str}, receipt: {receipt_token} (`{run_token}`), "
        f"commit: {commit_str}"
    )

    def _transform_handoff(existing: str) -> str | None:
        existing_bullets = _extract_h2_bullets(existing, "Latest Verified Project Deliveries")
        project_prefix = f"- **{slug}** ("
        has_project_entry = any(item.startswith(project_prefix) for item in existing_bullets)
        if is_older_replay and has_project_entry:
            return None
        if any(
            item.startswith(project_prefix)
            and run_token in item
            and receipt.receipt_id in item
            for item in existing_bullets
        ):
            return None
        base_doc = existing if existing.strip() else "# Olympus Handoff\n"
        filtered = [item for item in existing_bullets if not item.startswith(project_prefix)]
        merged = [handoff_bullet, *filtered][:_MAX_HANDOFF_PROJECTS]
        return _fit_section_budget(
            base_doc,
            heading="Latest Verified Project Deliveries",
            entries=merged,
            max_chars=vault.context_store.handoff_max_chars,
        )

    handoff_updated, _ = vault.update_handoff_atomic(_transform_handoff)

    created_lessons, skipped_lessons = capture_argus_red_to_green_lessons(
        vault,
        pass_receipt=receipt,
        prior_receipts=prior_receipts,
        index=None,
        date_str=today,
        rebuild_index=False,
    )

    overrides_processed: list[str] = []
    override_dream_id: str | None = None
    overrides_mutated = False
    if consume_pending_overrides and vault.overrides_path.is_file():
        from olympus.memory.dream import distill_pending_overrides

        try:
            ovr_res = distill_pending_overrides(
                vault,
                index=None,
                date_str=today,
                rebuild_index=False,
            )
            overrides_processed = list(ovr_res.processed_override_ids)
            override_dream_id = ovr_res.dream_id
            overrides_mutated = bool(
                ovr_res.processed_override_ids
                or ovr_res.upserted_lesson_ids
                or ovr_res.retired_lesson_ids
                or ovr_res.updated_projects
                or ovr_res.profile_updated
            )
        except Exception as exc:  # noqa: BLE001 - isolate override failure from delivery capture
            logger.warning(
                "Pending override distillation failed during post-delivery capture "
                "(project=%s run=%s receipt=%s): %s",
                slug,
                receipt.run_id,
                receipt.receipt_id,
                exc,
            )

    index_rebuilt = False
    if project_updated or created_lessons or overrides_mutated:
        (index or NyxIndex(vault)).rebuild()
        index_rebuilt = True

    return PostDeliveryCaptureResult(
        project_slug=slug,
        run_id=receipt.run_id,
        receipt_id=receipt.receipt_id,
        verdict=str(receipt.verdict),
        project_updated=project_updated,
        summary_backfilled=summary_backfilled,
        handoff_updated=handoff_updated,
        deduplicated=deduplicated,
        lesson_ids_created=created_lessons,
        lesson_ids_skipped=skipped_lessons,
        overrides_processed=overrides_processed,
        override_dream_id=override_dream_id,
        index_rebuilt=index_rebuilt,
    )

"""Read-only Olympus SQLite + overrides.jsonl signal harvester for Nyx Dream."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from olympus.core.global_store import open_sqlite_readonly
from olympus.memory.contracts import (
    DreamSignal,
    NyxMemoryError,
    redact_secrets,
    utcnow_iso,
)
from olympus.memory.vault import NyxVault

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

"""Read-only SQLite reconciliation and completed-delivery capture helpers for Global Zeus."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from olympus.core.contracts import (
    ProjectRecord,
)
from olympus.core.global_store import (
    open_sqlite_readonly,
)
from olympus.harness.holdout_vault import HoldoutVault
from olympus.memory import (
    NyxVault,
    capture_verified_delivery,
    distill_pending_overrides,
    is_passing_verification_verdict,
)
from olympus.session.zeus_contracts import (
    _ACTIVE_WORKER_STATUSES,
    _iso_timestamp_ge,
    logger,
)


def _capture_completed_project_delivery_safe(
    *,
    olympus_home: Path,
    project: ProjectRecord,
    run_ids: Sequence[str],
    objective: str = "",
) -> None:
    """Idempotently backfill Nyx post-delivery capture for completed project delegations.

    Zero LLM calls; failures are logged as structured warnings and never block delivery.
    """
    try:
        holdout = HoldoutVault(project.slug, olympus_home=olympus_home)
        vault = NyxVault(olympus_home)
        project_root = Path(project.root_path).expanduser().resolve()
        commit_sha: str | None = None
        if (project_root / ".git").exists():
            try:
                proc = subprocess.run(
                    ["git", "rev-parse", "--short=12", "HEAD"],
                    cwd=str(project_root),
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=5,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    commit_sha = proc.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                commit_sha = None

        captured_any = False
        for run_id in run_ids:
            if not run_id:
                continue
            receipts = holdout.list_receipts(run_id)
            if not receipts:
                continue
            passing = [r for r in receipts if is_passing_verification_verdict(r.verdict)]
            if not passing:
                continue
            latest_pass = passing[-1]
            spec = (
                holdout.load_acceptance_spec(latest_pass.acceptance_spec_hash)
                if latest_pass.acceptance_spec_hash
                else None
            )
            goal = (
                spec.task_summary.strip()
                if spec is not None and spec.task_summary.strip()
                else (objective.strip() or latest_pass.summary.strip())
            )
            capture_verified_delivery(
                vault,
                receipt=latest_pass,
                goal_summary=goal,
                commit_sha=commit_sha,
                project_name=project.name,
                project_root=project_root,
                prior_receipts=receipts,
                consume_pending_overrides=not captured_any,
            )
            captured_any = True

        if not captured_any and vault.overrides_path.is_file():
            distill_pending_overrides(vault)
    except Exception as exc:  # noqa: BLE001 - never block delegation completion
        logger.warning(
            "Nyx post-delivery reconciliation failed (non-blocking) project=%s: %s",
            project.slug,
            exc,
        )


def _read_unrecovered_hermes_handoff_failures_readonly(
    db_path: Path,
    run_ids: Sequence[str],
) -> set[str]:
    """Return run_ids that have a handoff.hermes_failed event not superseded by dispatched."""
    if not run_ids or not db_path.is_file():
        return set()

    conn: sqlite3.Connection | None = None
    try:
        conn = open_sqlite_readonly(db_path, timeout=5.0)
        placeholders = ", ".join("?" for _ in run_ids)
        rows = conn.execute(
            f"""
            SELECT run_id, event_type, payload_json
            FROM events
            WHERE run_id IN ({placeholders})
              AND event_type IN ('handoff.hermes_failed', 'handoff.hermes_dispatched')
            ORDER BY run_id ASC, event_seq ASC
            """,
            tuple(run_ids),
        ).fetchall()
        key_state_by_run: dict[str, dict[str, str]] = {}
        for row in rows:
            rid = str(row["run_id"])
            ev_type = str(row["event_type"])
            raw_payload = str(row["payload_json"] or "{}")
            try:
                payload = json.loads(raw_payload)
            except ValueError:
                payload = {}
            handoff_key = (
                str(payload.get("handoff_key") or "")
                if isinstance(payload, Mapping)
                else ""
            )
            states = key_state_by_run.setdefault(rid, {})
            if ev_type == "handoff.hermes_failed":
                states[handoff_key] = "failed"
            elif ev_type == "handoff.hermes_dispatched":
                states[handoff_key] = "dispatched"
        return {
            rid
            for rid, states in key_state_by_run.items()
            if any(state == "failed" for state in states.values())
        }
    except sqlite3.Error:
        return set()
    finally:
        if conn is not None:
            conn.close()


def _read_runs_by_ids_readonly(
    db_path: Path,
    run_ids: Sequence[str],
) -> tuple[list[dict[str, Any]], list[str], str | None]:
    """Read live statuses for explicit run IDs from a SQLite RunStore in strict read-only mode."""
    if not run_ids:
        return [], [], None
    if not db_path.is_file():
        return [], [], f"State DB not found at {db_path}"

    conn: sqlite3.Connection | None = None
    try:
        conn = open_sqlite_readonly(db_path, timeout=5.0)
        col_names = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(runs)").fetchall()
        }
        reconcile_col = (
            "reconcile_reason" if "reconcile_reason" in col_names else "NULL AS reconcile_reason"
        )
        placeholders = ", ".join("?" for _ in run_ids)
        rows = conn.execute(
            f"""
            SELECT run_id, title, status, workflow_name, mode, {reconcile_col},
                   created_at, updated_at
            FROM runs
            WHERE run_id IN ({placeholders})
            """,
            tuple(run_ids),
        ).fetchall()
        by_id = {str(row["run_id"]): dict(row) for row in rows}
        ordered: list[dict[str, Any]] = []
        raw_statuses: list[str] = []
        for run_id in run_ids:
            row_dict = by_id.get(run_id)
            if row_dict is None:
                ordered.append({"run_id": run_id, "status": "missing"})
            else:
                ordered.append(row_dict)
                raw_statuses.append(str(row_dict["status"]))
        return ordered, raw_statuses, None
    except sqlite3.Error as exc:
        return [], [], str(exc)
    finally:
        if conn is not None:
            conn.close()


def _read_hermes_orchestrator_effective_statuses_readonly(
    db_path: Path,
    orch_run_ids: Sequence[str],
) -> dict[str, str]:
    """Derive effective statuses for ``hermes_orchestrator`` runs from ``hermes_workers``.

    Backing ``orch-*`` rows stay ``running`` in SQLite across worker waves so the
    thread can spawn future workers. Once workers exist and none remain active,
    treat the orchestrator's effective status as ``completed`` for delegation
    aggregation so completed or awaiting-human delegations never regress or stick.
    """
    unique_ids = [rid for rid in dict.fromkeys(orch_run_ids) if rid]
    if not unique_ids or not db_path.is_file():
        return {}
    conn: sqlite3.Connection | None = None
    try:
        conn = open_sqlite_readonly(db_path, timeout=2.0)
        placeholders = ", ".join("?" for _ in unique_ids)
        rows = conn.execute(
            f"""
            SELECT run_id, status
            FROM hermes_workers
            WHERE run_id IN ({placeholders})
            """,
            tuple(unique_ids),
        ).fetchall()
        counts: dict[str, list[int]] = {}
        for row in rows:
            rid = str(row["run_id"] or "").strip()
            if not rid:
                continue
            bucket = counts.setdefault(rid, [0, 0])
            bucket[0] += 1
            if str(row["status"] or "").lower() in _ACTIVE_WORKER_STATUSES:
                bucket[1] += 1
        out: dict[str, str] = {}
        for rid, (total, active) in counts.items():
            if active > 0:
                out[rid] = "running"
            elif total > 0:
                out[rid] = "completed"
        return out
    except (sqlite3.Error, OSError):
        return {}
    finally:
        if conn is not None:
            conn.close()


def discover_hermes_orchestrator_run_ids_readonly(
    db_path: Path,
    hermes_thread_id: str | None,
    *,
    since_iso: str | None = None,
) -> list[str]:
    """Discover backing ``hermes_orchestrator`` (``orch-*``) run IDs for a Hermes thread.

    Opens ``db_path`` strictly read-only. Uses ``hermes_workers`` activity when present
    so idle historical ``orch-*`` backing runs (whose ``runs.status`` stays ``running``)
    are not retroactively attached to newer delegations.
    """
    thread_id = (hermes_thread_id or "").strip()
    if not thread_id or not db_path.is_file():
        return []

    expected_title = f"Hermes orchestration ({thread_id})"
    conn: sqlite3.Connection | None = None
    try:
        conn = open_sqlite_readonly(db_path, timeout=2.0)
        rows = conn.execute(
            """
            SELECT run_id, status, updated_at, created_at
            FROM runs
            WHERE workflow_name = 'hermes_orchestrator' AND title = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (expected_title,),
        ).fetchall()
        candidates: dict[str, tuple[str, str]] = {}
        ordered: list[str] = []
        for row in rows:
            rid = str(row["run_id"] or "").strip()
            if not rid or rid in candidates:
                continue
            candidates[rid] = (
                str(row["status"] or "").lower(),
                str(row["updated_at"] or row["created_at"] or ""),
            )
            ordered.append(rid)

        worker_stats: dict[str, tuple[int, int, str]] = {}
        with contextlib.suppress(sqlite3.Error):
            worker_rows = conn.execute(
                """
                SELECT DISTINCT r.run_id, r.status, r.updated_at, r.created_at
                FROM hermes_workers w
                JOIN runs r ON r.run_id = w.run_id
                WHERE w.thread_id = ?
                ORDER BY r.created_at ASC, r.rowid ASC
                """,
                (thread_id,),
            ).fetchall()
            for row in worker_rows:
                rid = str(row["run_id"] or "").strip()
                if not rid or rid in candidates:
                    continue
                candidates[rid] = (
                    str(row["status"] or "").lower(),
                    str(row["updated_at"] or row["created_at"] or ""),
                )
                ordered.append(rid)

            if ordered:
                placeholders = ", ".join("?" for _ in ordered)
                w_detail = conn.execute(
                    f"""
                    SELECT run_id, status, finished_at, updated_at, created_at
                    FROM hermes_workers
                    WHERE run_id IN ({placeholders})
                    """,
                    tuple(ordered),
                ).fetchall()
                for wrow in w_detail:
                    rid = str(wrow["run_id"] or "").strip()
                    if not rid:
                        continue
                    prev_total, prev_active, prev_ts = worker_stats.get(rid, (0, 0, ""))
                    is_active = str(wrow["status"] or "").lower() in _ACTIVE_WORKER_STATUSES
                    w_ts = str(
                        wrow["finished_at"] or wrow["updated_at"] or wrow["created_at"] or ""
                    )
                    best_ts = w_ts if (not prev_ts or _iso_timestamp_ge(w_ts, prev_ts)) else prev_ts
                    worker_stats[rid] = (
                        prev_total + 1,
                        prev_active + (1 if is_active else 0),
                        best_ts,
                    )

        matched: list[str] = []
        for rid in ordered:
            _status_val, ts_val = candidates[rid]
            w_total, w_active, w_latest_ts = worker_stats.get(rid, (0, 0, ""))
            if w_active > 0 or since_iso is None:
                matched.append(rid)
            elif w_total > 0:
                if w_latest_ts and _iso_timestamp_ge(w_latest_ts, since_iso):
                    matched.append(rid)
            elif ts_val and _iso_timestamp_ge(ts_val, since_iso):
                matched.append(rid)
        return matched
    except (sqlite3.Error, OSError):
        return []
    finally:
        if conn is not None:
            conn.close()

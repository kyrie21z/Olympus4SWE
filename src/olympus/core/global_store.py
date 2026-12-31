"""Deterministic SQLite GlobalStore for Olympus projects, Zeus threads, and delegations."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from olympus.core.contracts import (
    DelegationRecord,
    DelegationStatus,
    ProjectIconSpec,
    ProjectRecord,
    ProjectStatus,
    WorkspaceModeName,
    ZeusAttachment,
    ZeusDigest,
    ZeusDigestTrigger,
    ZeusMessage,
    ZeusThread,
    new_id,
    utc_now,
)
from olympus.core.global_contracts import (
    LOCKED_ESCALATION_REFRAME_PAUSE_KINDS,
    MAX_ESCALATION_SUMMARY_CHARS,
    EscalationPacket,
    EscalationResolutionSource,
    EscalationScope,
    EscalationStatus,
    FourAgentSpecPreview,
    SymmetricOption,
    sanitize_reframed_question_summary,
)
from olympus.core.locale import normalize_locale
from olympus.core.store import _get_db_path_lock, _run_sqlite_retry


class GlobalStoreError(Exception):
    """Base error raised by GlobalStore persistence operations."""


class ProjectNotFoundError(GlobalStoreError):
    """Raised when a requested project cannot be resolved in GlobalStore."""


class ProjectConflictError(GlobalStoreError):
    """Raised when a project insert violates a uniqueness constraint."""


class EscalationNotFoundError(GlobalStoreError):
    """Raised when an escalation ticket cannot be found in GlobalStore."""


class EscalationConflictError(GlobalStoreError):
    """Raised when an escalation mutation violates an idempotency or state constraint."""


def resolve_olympus_home(home: Path | str | None = None) -> Path:
    """Resolve Olympus home directory: explicit arg > OLYMPUS_HOME > ~/.olympus."""
    if home is not None:
        return Path(home).expanduser().resolve()
    env_home = os.environ.get("OLYMPUS_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".olympus").resolve()


_GLOBAL_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    root_path TEXT NOT NULL UNIQUE,
    state_dir TEXT NOT NULL UNIQUE,
    context_path TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    is_git_repo INTEGER NOT NULL DEFAULT 0,
    default_branch TEXT,
    default_workspace_mode TEXT NOT NULL DEFAULT 'brownfield',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    icon_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS zeus_threads (
    thread_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 1,
    generation INTEGER NOT NULL DEFAULT 0,
    locale TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS zeus_messages (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES zeus_threads(thread_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    project_id TEXT REFERENCES projects(project_id) ON DELETE SET NULL,
    project_slug TEXT,
    attachments_json TEXT NOT NULL DEFAULT '[]',
    delegations_json TEXT NOT NULL DEFAULT '[]',
    tool_trace_json TEXT NOT NULL DEFAULT '[]',
    token_usage_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE(thread_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_zeus_messages_thread
ON zeus_messages (thread_id, seq);

CREATE TABLE IF NOT EXISTS zeus_digests (
    digest_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES zeus_threads(thread_id) ON DELETE CASCADE,
    generation INTEGER NOT NULL,
    trigger TEXT NOT NULL DEFAULT 'idle_auto',
    summary_markdown TEXT NOT NULL DEFAULT '',
    decisions_json TEXT NOT NULL DEFAULT '[]',
    project_highlights_json TEXT NOT NULL DEFAULT '{}',
    open_loops_json TEXT NOT NULL DEFAULT '[]',
    message_count INTEGER NOT NULL DEFAULT 0,
    first_message_at TEXT,
    last_message_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(thread_id, generation)
);

CREATE INDEX IF NOT EXISTS idx_zeus_digests_created
ON zeus_digests (created_at DESC);

CREATE TABLE IF NOT EXISTS delegations (
    delegation_id TEXT PRIMARY KEY,
    zeus_thread_id TEXT NOT NULL REFERENCES zeus_threads(thread_id) ON DELETE CASCADE,
    zeus_message_id TEXT,
    project_id TEXT REFERENCES projects(project_id) ON DELETE SET NULL,
    kind TEXT NOT NULL,
    objective TEXT NOT NULL,
    constraints_json TEXT NOT NULL DEFAULT '[]',
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    target_hermes_thread_id TEXT,
    dispatched_run_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'dispatched',
    summary TEXT NOT NULL DEFAULT '',
    reconcile_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_delegations_thread
ON delegations (zeus_thread_id, created_at);

CREATE INDEX IF NOT EXISTS idx_delegations_project
ON delegations (project_id);

CREATE TABLE IF NOT EXISTS escalations (
    escalation_id TEXT PRIMARY KEY,
    delegation_id TEXT NOT NULL REFERENCES delegations(delegation_id) ON DELETE CASCADE,
    zeus_thread_id TEXT NOT NULL REFERENCES zeus_threads(thread_id) ON DELETE CASCADE,
    project_id TEXT REFERENCES projects(project_id) ON DELETE SET NULL,
    hermes_thread_id TEXT,
    run_id TEXT,
    gate TEXT,
    artifact_hash TEXT NOT NULL DEFAULT '',
    pause_kind TEXT NOT NULL DEFAULT 'clarify',
    category TEXT NOT NULL DEFAULT 'clarification',
    risk_tier TEXT NOT NULL DEFAULT 'medium',
    scope TEXT NOT NULL DEFAULT 'zeus_internal',
    status TEXT NOT NULL DEFAULT 'open',
    round_index INTEGER NOT NULL DEFAULT 0,
    question_summary TEXT NOT NULL,
    raw_error TEXT NOT NULL DEFAULT '',
    recommended_option_id TEXT,
    options_json TEXT NOT NULL DEFAULT '[]',
    spec_preview_json TEXT,
    hermes_evidence_json TEXT NOT NULL DEFAULT '[]',
    known_limitations_json TEXT NOT NULL DEFAULT '[]',
    residual_risk TEXT NOT NULL DEFAULT '',
    ruling_request_id TEXT,
    resolution_source TEXT,
    grounding_refs_json TEXT NOT NULL DEFAULT '[]',
    ruling_payload_json TEXT NOT NULL DEFAULT '{}',
    profile_rule_suggestion TEXT,
    ack_at TEXT,
    stale_after_seconds INTEGER NOT NULL DEFAULT 14400,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    applied_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_escalations_thread_status
ON escalations (zeus_thread_id, status, scope);

CREATE INDEX IF NOT EXISTS idx_escalations_delegation
ON escalations (delegation_id, created_at);

CREATE UNIQUE INDEX IF NOT EXISTS idx_escalations_ruling_request_id
ON escalations (ruling_request_id)
WHERE ruling_request_id IS NOT NULL;
"""


def open_sqlite_readonly(db_path: Path | str, *, timeout: float = 5.0) -> sqlite3.Connection:
    """Open an existing SQLite DB in read-only mode without creating WAL sidecars when idle."""
    resolved = Path(db_path).expanduser().resolve()
    wal_path = Path(f"{resolved}-wal")
    shm_path = Path(f"{resolved}-shm")
    try:
        has_wal = wal_path.stat().st_size > 0
    except FileNotFoundError:
        has_wal = False
    has_shm = shm_path.exists()

    def _connect_uri(uri: str) -> sqlite3.Connection:
        conn = sqlite3.connect(uri, uri=True, timeout=timeout)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        return conn

    base_uri = resolved.as_uri()
    if not has_wal and not has_shm:
        return _connect_uri(f"{base_uri}?mode=ro&immutable=1")

    try:
        return _connect_uri(f"{base_uri}?mode=ro")
    except sqlite3.OperationalError:
        try:
            still_has_wal = wal_path.stat().st_size > 0
        except FileNotFoundError:
            still_has_wal = False
        if not still_has_wal:
            return _connect_uri(f"{base_uri}?mode=ro&immutable=1")
        raise


class GlobalStore:
    """Durable SQLite registry for global projects, Zeus threads, messages, and delegations."""

    def __init__(self, db_path: Path | str, *, read_only: bool = False) -> None:
        self.db_path = Path(db_path)
        self.read_only = read_only
        self._write_lock_ref = _get_db_path_lock(self.db_path)
        self._write_lock = self._write_lock_ref.lock
        if not read_only:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_schema()

    def _connect(self, *, configure_wal: bool = False) -> sqlite3.Connection:
        def _open() -> sqlite3.Connection:
            conn = sqlite3.connect(self.db_path, timeout=15.0, isolation_level=None)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout=15000;")
                if configure_wal:
                    conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                return conn
            except Exception:
                conn.close()
                raise

        return _run_sqlite_retry(_open)

    def _init_schema(self) -> None:
        def _init_once() -> None:
            conn = self._connect(configure_wal=True)
            try:
                self._migrate_legacy_tables(conn)
                conn.executescript(_GLOBAL_SCHEMA_SQL)
                self._migrate_zeus_threads_columns(conn)
                self._migrate_zeus_messages_columns(conn)
                self._migrate_projects_columns(conn)
                self._migrate_delegations_columns(conn)
                self._migrate_escalations_columns(conn)
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_zeus_messages_generation "
                    "ON zeus_messages (thread_id, generation, seq)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_zeus_messages_project "
                    "ON zeus_messages (project_id, created_at)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_zeus_messages_project_slug "
                    "ON zeus_messages (project_slug, created_at)"
                )
            finally:
                conn.close()

        with self._write_lock:
            _run_sqlite_retry(_init_once)

    @staticmethod
    def _migrate_delegations_columns(conn: sqlite3.Connection) -> None:
        existing = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(delegations)").fetchall()
        }
        if "reconcile_reason" not in existing:
            conn.execute("ALTER TABLE delegations ADD COLUMN reconcile_reason TEXT")

    @staticmethod
    def _normalize_legacy_delegation_dict(raw: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        item = dict(raw)
        changed = False
        if "ccos_thread_id" in item and "zeus_thread_id" not in item:
            item["zeus_thread_id"] = item.pop("ccos_thread_id")
            changed = True
        if "ccos_message_id" in item and "zeus_message_id" not in item:
            item["zeus_message_id"] = item.pop("ccos_message_id")
            changed = True
        if "target_zeus_thread_id" in item and "target_hermes_thread_id" not in item:
            item["target_hermes_thread_id"] = item.pop("target_zeus_thread_id")
            changed = True
        if item.get("kind") == "project_zeus":
            item["kind"] = "project_hermes"
            changed = True
        return item, changed

    @classmethod
    def _migrate_legacy_tables(cls, conn: sqlite3.Connection) -> None:
        """Idempotently upgrade legacy ccos_* tables/columns and project_zeus rows."""
        tables = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        has_legacy_tables = (
            ("ccos_threads" in tables and "zeus_threads" not in tables)
            or ("ccos_messages" in tables and "zeus_messages" not in tables)
        )
        delegation_cols: set[str] = set()
        if "delegations" in tables:
            delegation_cols = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(delegations)").fetchall()
            }
        has_legacy_delegation_cols = bool(
            {"ccos_thread_id", "ccos_message_id", "target_zeus_thread_id"} & delegation_cols
        )
        has_legacy_kinds = False
        if "delegations" in tables:
            row = conn.execute(
                "SELECT 1 FROM delegations WHERE kind = 'project_zeus' LIMIT 1"
            ).fetchone()
            has_legacy_kinds = row is not None

        if not (has_legacy_tables or has_legacy_delegation_cols or has_legacy_kinds):
            return

        conn.execute("BEGIN IMMEDIATE;")
        try:
            if "ccos_threads" in tables and "zeus_threads" not in tables:
                conn.execute("DROP INDEX IF EXISTS idx_ccos_messages_thread")
                conn.execute("DROP INDEX IF EXISTS idx_ccos_messages_generation")
                conn.execute("DROP INDEX IF EXISTS idx_delegations_thread")
                conn.execute("ALTER TABLE ccos_threads RENAME TO zeus_threads")
                tables.add("zeus_threads")
            if "ccos_messages" in tables and "zeus_messages" not in tables:
                conn.execute("DROP INDEX IF EXISTS idx_ccos_messages_thread")
                conn.execute("DROP INDEX IF EXISTS idx_ccos_messages_generation")
                conn.execute("ALTER TABLE ccos_messages RENAME TO zeus_messages")
                tables.add("zeus_messages")

            if "delegations" in tables:
                if "ccos_thread_id" in delegation_cols and "zeus_thread_id" not in delegation_cols:
                    conn.execute("DROP INDEX IF EXISTS idx_delegations_thread")
                    conn.execute(
                        "ALTER TABLE delegations RENAME COLUMN ccos_thread_id TO zeus_thread_id"
                    )
                if (
                    "ccos_message_id" in delegation_cols
                    and "zeus_message_id" not in delegation_cols
                ):
                    conn.execute(
                        "ALTER TABLE delegations RENAME COLUMN ccos_message_id TO zeus_message_id"
                    )
                if (
                    "target_zeus_thread_id" in delegation_cols
                    and "target_hermes_thread_id" not in delegation_cols
                ):
                    conn.execute(
                        "ALTER TABLE delegations "
                        "RENAME COLUMN target_zeus_thread_id TO target_hermes_thread_id"
                    )
                conn.execute(
                    "UPDATE delegations SET kind = 'project_hermes' WHERE kind = 'project_zeus'"
                )

            if "zeus_messages" in tables:
                msg_rows = conn.execute(
                    "SELECT message_id, delegations_json FROM zeus_messages "
                    "WHERE delegations_json IS NOT NULL AND delegations_json != '[]'"
                ).fetchall()
                for msg_row in msg_rows:
                    raw_items = json.loads(str(msg_row["delegations_json"] or "[]"))
                    if not isinstance(raw_items, list):
                        continue
                    updated_items: list[Any] = []
                    any_changed = False
                    for entry in raw_items:
                        if isinstance(entry, dict):
                            norm, changed = cls._normalize_legacy_delegation_dict(entry)
                            updated_items.append(norm)
                            any_changed = any_changed or changed
                        else:
                            updated_items.append(entry)
                    if any_changed:
                        conn.execute(
                            "UPDATE zeus_messages SET delegations_json = ? WHERE message_id = ?",
                            (json.dumps(updated_items, ensure_ascii=False), msg_row["message_id"]),
                        )

            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {str(row["name"]) for row in rows}

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        return row is not None

    @classmethod
    def _zeus_messages_has_generation(cls, conn: sqlite3.Connection) -> bool:
        return "generation" in cls._table_columns(conn, "zeus_messages")

    @classmethod
    def _migrate_zeus_threads_columns(cls, conn: sqlite3.Connection) -> None:
        existing = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(zeus_threads)").fetchall()
        }
        if "locale" not in existing:
            conn.execute("ALTER TABLE zeus_threads ADD COLUMN locale TEXT")

    @classmethod
    def _migrate_zeus_messages_columns(cls, conn: sqlite3.Connection) -> None:
        """Idempotently add generation/project columns to pre-existing zeus_messages tables."""
        cols = cls._table_columns(conn, "zeus_messages")
        if "generation" not in cols:
            conn.execute(
                "ALTER TABLE zeus_messages ADD COLUMN generation INTEGER NOT NULL DEFAULT 0"
            )
        if "project_id" not in cols:
            conn.execute(
                "ALTER TABLE zeus_messages "
                "ADD COLUMN project_id TEXT REFERENCES projects(project_id) ON DELETE SET NULL"
            )
        if "project_slug" not in cols:
            conn.execute("ALTER TABLE zeus_messages ADD COLUMN project_slug TEXT")
        if "attachments_json" not in cols:
            conn.execute(
                "ALTER TABLE zeus_messages "
                "ADD COLUMN attachments_json TEXT NOT NULL DEFAULT '[]'"
            )

    @classmethod
    def _migrate_projects_columns(cls, conn: sqlite3.Connection) -> None:
        """Idempotently add additive columns to pre-existing projects tables."""
        cols = cls._table_columns(conn, "projects")
        if "aliases_json" not in cols:
            conn.execute(
                "ALTER TABLE projects ADD COLUMN aliases_json TEXT NOT NULL DEFAULT '[]'"
            )
        if "icon_json" not in cols:
            conn.execute(
                "ALTER TABLE projects ADD COLUMN icon_json TEXT NOT NULL DEFAULT '{}'"
            )

    @classmethod
    def _migrate_escalations_columns(cls, conn: sqlite3.Connection) -> None:
        """Idempotently add additive columns to escalations for legacy DB compatibility."""
        if not cls._table_exists(conn, "escalations"):
            return
        cols = cls._table_columns(conn, "escalations")
        if "raw_error" not in cols:
            conn.execute(
                "ALTER TABLE escalations ADD COLUMN raw_error TEXT NOT NULL DEFAULT ''"
            )
        if "recommended_option_id" not in cols:
            conn.execute("ALTER TABLE escalations ADD COLUMN recommended_option_id TEXT")
        if "spec_preview_json" not in cols:
            conn.execute("ALTER TABLE escalations ADD COLUMN spec_preview_json TEXT")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        if self.read_only:
            raise GlobalStoreError("Cannot mutate GlobalStore opened in read_only mode.")
        with self._write_lock:
            def _begin() -> sqlite3.Connection:
                conn = self._connect()
                try:
                    conn.execute("BEGIN IMMEDIATE;")
                    return conn
                except Exception:
                    conn.close()
                    raise

            conn = _run_sqlite_retry(_begin)
            try:
                yield conn
                _run_sqlite_retry(lambda: conn.execute("COMMIT;"))
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

    @staticmethod
    def canonical_path(path: Path | str) -> str:
        """Return canonical absolute path string."""
        return str(Path(path).expanduser().resolve())

    @staticmethod
    def find_active_project_state_dir_readonly(
        db_path: Path | str, root_path: Path | str
    ) -> Path | None:
        """Read-only lookup for an active project's state_dir without creating/mutating the DB."""
        candidate_db = Path(db_path)
        if not candidate_db.is_file():
            return None
        canonical = GlobalStore.canonical_path(root_path)
        conn: sqlite3.Connection | None = None
        try:
            conn = open_sqlite_readonly(candidate_db, timeout=5.0)
            row = conn.execute(
                "SELECT state_dir FROM projects WHERE root_path = ? AND status = 'active'",
                (canonical,),
            ).fetchone()
            if row is None or not row["state_dir"]:
                return None
            return Path(str(row["state_dir"])).expanduser().resolve()
        except sqlite3.Error as exc:
            raise GlobalStoreError(
                f"Failed to read global registry {candidate_db}: {exc}"
            ) from exc
        finally:
            if conn is not None:
                conn.close()

    @staticmethod
    def _normalize_aliases(aliases: Sequence[str]) -> list[str]:
        seen: set[str] = set()
        cleaned: list[str] = []
        for raw in aliases:
            item = " ".join(str(raw).strip().split())
            if not item:
                continue
            key = item.lower()
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(item)
        return cleaned

    @staticmethod
    def _serialize_icon(icon: ProjectIconSpec) -> str:
        if icon.kind == "default":
            return "{}"
        return icon.model_dump_json(exclude_none=True)

    @staticmethod
    def _parse_icon(raw_json: str | None) -> ProjectIconSpec:
        if not raw_json:
            return ProjectIconSpec()
        try:
            payload = json.loads(raw_json)
        except ValueError:
            return ProjectIconSpec()
        if not isinstance(payload, dict) or not payload:
            return ProjectIconSpec()
        try:
            return ProjectIconSpec.model_validate(payload)
        except Exception:
            return ProjectIconSpec()

    @classmethod
    def _project_from_row(cls, row: sqlite3.Row) -> ProjectRecord:
        keys = set(row.keys())
        raw_aliases = json.loads(str(row["aliases_json"] or "[]")) if "aliases_json" in keys else []
        aliases = cls._normalize_aliases(raw_aliases) if isinstance(raw_aliases, list) else []
        icon = (
            cls._parse_icon(str(row["icon_json"] or "{}"))
            if "icon_json" in keys
            else ProjectIconSpec()
        )
        return ProjectRecord(
            project_id=str(row["project_id"]),
            slug=str(row["slug"]),
            name=str(row["name"]),
            root_path=str(row["root_path"]),
            state_dir=str(row["state_dir"]),
            context_path=str(row["context_path"]),
            status=row["status"],
            is_git_repo=bool(row["is_git_repo"]),
            default_branch=row["default_branch"],
            default_workspace_mode=row["default_workspace_mode"],
            aliases=aliases,
            icon=icon,
            created_at=datetime.fromisoformat(str(row["created_at"])),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
        )

    @staticmethod
    def _zeus_thread_from_row(row: sqlite3.Row, message_count: int) -> ZeusThread:
        keys = set(row.keys())
        return ZeusThread(
            thread_id=str(row["thread_id"]),
            title=str(row["title"]),
            pinned=bool(row["pinned"]),
            generation=int(row["generation"]),
            message_count=message_count,
            locale=normalize_locale(row["locale"]) if "locale" in keys else None,
            created_at=datetime.fromisoformat(str(row["created_at"])),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
        )

    @classmethod
    def _zeus_message_from_row(cls, row: sqlite3.Row) -> ZeusMessage:
        keys = set(row.keys())
        raw_attachments = (
            json.loads(str(row["attachments_json"] or "[]"))
            if "attachments_json" in keys
            else []
        )
        raw_delegations = json.loads(str(row["delegations_json"] or "[]"))
        raw_trace = json.loads(str(row["tool_trace_json"] or "[]"))
        raw_usage = json.loads(str(row["token_usage_json"] or "{}"))
        attachments: list[ZeusAttachment] = [
            ZeusAttachment.model_validate(item)
            for item in raw_attachments
            if isinstance(item, dict)
        ]
        delegations: list[DelegationRecord] = []
        for item in raw_delegations:
            if isinstance(item, dict):
                item, _ = cls._normalize_legacy_delegation_dict(item)
            delegations.append(DelegationRecord.model_validate(item))
        return ZeusMessage(
            message_id=str(row["message_id"]),
            thread_id=str(row["thread_id"]),
            seq=int(row["seq"]),
            generation=int(row["generation"]) if "generation" in keys else 0,
            role=row["role"],
            content=str(row["content"]),
            project_id=(
                str(row["project_id"])
                if "project_id" in keys and row["project_id"]
                else None
            ),
            project_slug=(
                str(row["project_slug"]) if "project_slug" in keys and row["project_slug"] else None
            ),
            attachments=attachments,
            delegations=delegations,
            tool_trace=list(raw_trace),
            token_usage={str(k): int(v) for k, v in dict(raw_usage).items()},
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )

    @staticmethod
    def _zeus_digest_from_row(row: sqlite3.Row) -> ZeusDigest:
        raw_decisions = json.loads(str(row["decisions_json"] or "[]"))
        raw_highlights = json.loads(str(row["project_highlights_json"] or "{}"))
        raw_loops = json.loads(str(row["open_loops_json"] or "[]"))
        project_highlights: dict[str, list[str]] = {}
        if isinstance(raw_highlights, dict):
            for slug, items in raw_highlights.items():
                if isinstance(items, list):
                    project_highlights[str(slug)] = [str(x) for x in items if str(x).strip()]
        return ZeusDigest(
            digest_id=str(row["digest_id"]),
            thread_id=str(row["thread_id"]),
            generation=int(row["generation"]),
            trigger=row["trigger"],
            summary_markdown=str(row["summary_markdown"] or ""),
            decisions=[str(x) for x in raw_decisions if str(x).strip()]
            if isinstance(raw_decisions, list)
            else [],
            project_highlights=project_highlights,
            open_loops=[str(x) for x in raw_loops if str(x).strip()]
            if isinstance(raw_loops, list)
            else [],
            message_count=int(row["message_count"] or 0),
            first_message_at=(
                datetime.fromisoformat(str(row["first_message_at"]))
                if row["first_message_at"]
                else None
            ),
            last_message_at=(
                datetime.fromisoformat(str(row["last_message_at"]))
                if row["last_message_at"]
                else None
            ),
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )

    @staticmethod
    def _delegation_from_row(row: sqlite3.Row) -> DelegationRecord:
        return DelegationRecord(
            delegation_id=str(row["delegation_id"]),
            zeus_thread_id=str(row["zeus_thread_id"]),
            zeus_message_id=row["zeus_message_id"],
            project_id=row["project_id"],
            kind=row["kind"],
            objective=str(row["objective"]),
            constraints=list(json.loads(str(row["constraints_json"] or "[]"))),
            depends_on=list(json.loads(str(row["depends_on_json"] or "[]"))),
            target_hermes_thread_id=row["target_hermes_thread_id"],
            dispatched_run_ids=list(json.loads(str(row["dispatched_run_ids_json"] or "[]"))),
            status=row["status"],
            summary=str(row["summary"] or ""),
            created_at=datetime.fromisoformat(str(row["created_at"])),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
        )

    # ---- Projects ---------------------------------------------------------

    def create_project(self, project: ProjectRecord) -> ProjectRecord:
        """Persist a new ProjectRecord; raises ProjectConflictError on uniqueness conflict."""
        canonical_root = self.canonical_path(project.root_path)
        canonical_state = self.canonical_path(project.state_dir)
        canonical_context = self.canonical_path(project.context_path)
        now = utc_now()
        record = project.model_copy(
            update={
                "root_path": canonical_root,
                "state_dir": canonical_state,
                "context_path": canonical_context,
                "created_at": project.created_at or now,
                "updated_at": project.updated_at or now,
            }
        )
        try:
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO projects (
                        project_id, slug, name, root_path, state_dir, context_path,
                        status, is_git_repo, default_branch, default_workspace_mode,
                        aliases_json, icon_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.project_id,
                        record.slug,
                        record.name,
                        record.root_path,
                        record.state_dir,
                        record.context_path,
                        record.status,
                        int(record.is_git_repo),
                        record.default_branch,
                        record.default_workspace_mode,
                        json.dumps(self._normalize_aliases(record.aliases), ensure_ascii=False),
                        self._serialize_icon(record.icon),
                        record.created_at.isoformat(),
                        record.updated_at.isoformat(),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ProjectConflictError(
                f"Project conflict for id={record.project_id!r}, "
                f"slug={record.slug!r}, root={record.root_path!r}: {exc}"
            ) from exc
        return record

    def find_project(self, ref: str | Path) -> ProjectRecord | None:
        """Resolve a project by project_id, slug, or canonical root_path."""
        raw = str(ref).strip()
        if not raw or not self.db_path.is_file():
            return None
        canonical: str | None = None
        try:
            canonical = self.canonical_path(ref)
        except OSError:
            canonical = None

        conn = open_sqlite_readonly(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT * FROM projects
                WHERE project_id = ? OR slug = ? OR root_path = ? OR root_path = ?
                LIMIT 1
                """,
                (raw, raw, raw, canonical or raw),
            ).fetchone()
            return self._project_from_row(row) if row is not None else None
        finally:
            conn.close()

    def get_project(self, ref: str | Path) -> ProjectRecord:
        """Resolve a project by project_id, slug, or canonical root_path, or raise."""
        project = self.find_project(ref)
        if project is None:
            raise ProjectNotFoundError(f"Project {str(ref)!r} not found")
        return project

    def get_project_by_root(self, root_path: Path | str) -> ProjectRecord | None:
        """Lookup a project strictly by canonical root_path."""
        if not self.db_path.is_file():
            return None
        canonical = self.canonical_path(root_path)
        conn = open_sqlite_readonly(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM projects WHERE root_path = ? LIMIT 1",
                (canonical,),
            ).fetchone()
            return self._project_from_row(row) if row is not None else None
        finally:
            conn.close()

    def list_projects(
        self,
        *,
        include_archived: bool = False,
        status: ProjectStatus | None = None,
    ) -> list[ProjectRecord]:
        """List registered projects ordered deterministically by creation time."""
        if not self.db_path.is_file():
            return []
        conn = open_sqlite_readonly(self.db_path)
        try:
            if status is not None:
                rows = conn.execute(
                    "SELECT * FROM projects WHERE status = ? "
                    "ORDER BY created_at ASC, project_id ASC",
                    (status,),
                ).fetchall()
            elif include_archived:
                rows = conn.execute(
                    "SELECT * FROM projects ORDER BY created_at ASC, project_id ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM projects WHERE status != 'archived' "
                    "ORDER BY created_at ASC, project_id ASC"
                ).fetchall()
            return [self._project_from_row(row) for row in rows]
        finally:
            conn.close()

    def update_project_status(self, project_id: str, status: ProjectStatus) -> ProjectRecord:
        """Update a project's lifecycle status."""
        return self.update_project(project_id, status=status)

    def update_project_aliases(self, project_id: str, aliases: Sequence[str]) -> ProjectRecord:
        """Replace a project's voice/spoken alias list."""
        return self.update_project(project_id, aliases=aliases)

    def update_project_icon(self, project_id: str, icon: ProjectIconSpec) -> ProjectRecord:
        """Persist a project's icon specification."""
        return self.update_project(project_id, icon=icon)

    def update_project(
        self,
        project_id: str,
        *,
        name: str | None = None,
        status: ProjectStatus | None = None,
        is_git_repo: bool | None = None,
        default_branch: str | None = None,
        update_default_branch: bool = False,
        default_workspace_mode: WorkspaceModeName | None = None,
        aliases: Sequence[str] | None = None,
        icon: ProjectIconSpec | None = None,
    ) -> ProjectRecord:
        """Update mutable project metadata fields."""
        now = utc_now().isoformat()
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            if existing is None:
                raise ProjectNotFoundError(f"Project {project_id!r} not found")
            new_name = name if name is not None else str(existing["name"])
            new_status = status if status is not None else str(existing["status"])
            new_is_git = (
                int(is_git_repo)
                if is_git_repo is not None
                else int(existing["is_git_repo"])
            )
            new_branch = (
                default_branch
                if (update_default_branch or default_branch is not None)
                else existing["default_branch"]
            )
            new_mode = (
                default_workspace_mode
                if default_workspace_mode is not None
                else str(existing["default_workspace_mode"])
            )
            existing_aliases_json = (
                str(existing["aliases_json"] or "[]")
                if "aliases_json" in set(existing.keys())
                else "[]"
            )
            new_aliases_json = (
                json.dumps(self._normalize_aliases(aliases), ensure_ascii=False)
                if aliases is not None
                else existing_aliases_json
            )
            existing_icon_json = (
                str(existing["icon_json"] or "{}")
                if "icon_json" in set(existing.keys())
                else "{}"
            )
            new_icon_json = (
                self._serialize_icon(icon)
                if icon is not None
                else existing_icon_json
            )
            conn.execute(
                """
                UPDATE projects
                SET name = ?, status = ?, is_git_repo = ?, default_branch = ?,
                    default_workspace_mode = ?, aliases_json = ?, icon_json = ?, updated_at = ?
                WHERE project_id = ?
                """,
                (
                    new_name,
                    new_status,
                    new_is_git,
                    new_branch,
                    new_mode,
                    new_aliases_json,
                    new_icon_json,
                    now,
                    project_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            assert updated is not None
            return self._project_from_row(updated)

    def delete_project_record(self, project_id: str) -> bool:
        """Delete a project registry row (used for provisioning crash rollback)."""
        with self._tx() as conn:
            cursor = conn.execute(
                "DELETE FROM projects WHERE project_id = ?",
                (project_id,),
            )
            return cursor.rowcount > 0

    # ---- Zeus Threads & Messages ------------------------------------------

    def _thread_message_count(self, conn: sqlite3.Connection, thread_id: str) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM zeus_messages WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def get_or_create_zeus_thread(
        self,
        *,
        thread_id: str | None = None,
        title: str = "Zeus",
        pinned: bool = True,
    ) -> ZeusThread:
        """Fetch an existing Zeus thread or atomically create one."""
        with self._tx() as conn:
            if thread_id is not None:
                row = conn.execute(
                    "SELECT * FROM zeus_threads WHERE thread_id = ?",
                    (thread_id,),
                ).fetchone()
                if row is not None:
                    count = self._thread_message_count(conn, thread_id)
                    return self._zeus_thread_from_row(row, count)
                target_id = thread_id
            else:
                row = conn.execute(
                    "SELECT * FROM zeus_threads WHERE pinned = 1 "
                    "ORDER BY created_at ASC, thread_id ASC LIMIT 1"
                ).fetchone()
                if row is not None:
                    tid = str(row["thread_id"])
                    return self._zeus_thread_from_row(row, self._thread_message_count(conn, tid))
                target_id = new_id("zeus")

            now = utc_now().isoformat()
            conn.execute(
                """
                INSERT INTO zeus_threads (
                    thread_id, title, pinned, generation, created_at, updated_at
                ) VALUES (?, ?, ?, 0, ?, ?)
                """,
                (target_id, title, int(pinned), now, now),
            )
            created = conn.execute(
                "SELECT * FROM zeus_threads WHERE thread_id = ?",
                (target_id,),
            ).fetchone()
            assert created is not None
            return self._zeus_thread_from_row(created, 0)

    def find_zeus_thread(self, thread_id: str) -> ZeusThread | None:
        """Return a Zeus thread by ID in read-only mode, or None when absent."""
        if not self.db_path.is_file():
            return None
        conn = open_sqlite_readonly(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if row is None:
                return None
            return self._zeus_thread_from_row(row, self._thread_message_count(conn, thread_id))
        finally:
            conn.close()

    def get_zeus_thread(self, thread_id: str) -> ZeusThread:
        """Return a Zeus thread by ID or raise GlobalStoreError."""
        thread = self.find_zeus_thread(thread_id)
        if thread is None:
            raise GlobalStoreError(f"Zeus thread {thread_id!r} not found")
        return thread

    def update_zeus_thread_title(self, thread_id: str, title: str) -> ZeusThread:
        """Atomically rename an existing Zeus thread."""
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Zeus thread title must be non-empty")
        if len(clean_title) > 120:
            clean_title = clean_title[:120].rstrip()
        now = utc_now().isoformat()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if row is None:
                raise GlobalStoreError(f"Zeus thread {thread_id!r} not found")
            conn.execute(
                "UPDATE zeus_threads SET title = ?, updated_at = ? WHERE thread_id = ?",
                (clean_title, now, thread_id),
            )
            updated = conn.execute(
                "SELECT * FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            assert updated is not None
            return self._zeus_thread_from_row(
                updated, self._thread_message_count(conn, thread_id)
            )

    def update_zeus_thread_locale(
        self, thread_id: str, locale: str | None
    ) -> ZeusThread | None:
        """Persist the latest normalized UI locale on an existing Zeus thread."""
        normalized = normalize_locale(locale)
        if normalized is None:
            return self.find_zeus_thread(thread_id)
        now = utc_now().isoformat()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE zeus_threads SET locale = ?, updated_at = ? WHERE thread_id = ?",
                (normalized, now, thread_id),
            )
            updated = conn.execute(
                "SELECT * FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if updated is None:
                return None
            return self._zeus_thread_from_row(
                updated, self._thread_message_count(conn, thread_id)
            )

    def promote_zeus_thread_head(self, thread_id: str) -> ZeusThread:
        """Promote one Zeus thread to the active pinned head chapter."""
        now = utc_now().isoformat()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if row is None:
                raise GlobalStoreError(f"Zeus thread {thread_id!r} not found")
            conn.execute(
                """
                UPDATE zeus_threads
                SET pinned = CASE WHEN thread_id = ? THEN 1 ELSE 0 END,
                    updated_at = CASE WHEN thread_id = ? THEN ? ELSE updated_at END
                """,
                (thread_id, thread_id, now),
            )
            updated = conn.execute(
                "SELECT * FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            assert updated is not None
            return self._zeus_thread_from_row(
                updated, self._thread_message_count(conn, thread_id)
            )

    def list_zeus_threads(self) -> list[ZeusThread]:
        """List all Zeus threads with message counts in strict read-only mode."""
        if not self.db_path.is_file():
            return []
        conn = open_sqlite_readonly(self.db_path)
        try:
            rows = conn.execute(
                """
                SELECT t.*, COALESCE(m.cnt, 0) AS message_count
                FROM zeus_threads t
                LEFT JOIN (
                    SELECT thread_id, COUNT(*) AS cnt
                    FROM zeus_messages
                    GROUP BY thread_id
                ) m ON m.thread_id = t.thread_id
                ORDER BY t.pinned DESC, t.updated_at DESC, t.thread_id ASC
                """
            ).fetchall()
            return [
                self._zeus_thread_from_row(row, int(row["message_count"]))
                for row in rows
            ]
        finally:
            conn.close()

    def increment_zeus_generation(self, thread_id: str) -> ZeusThread:
        """Atomically increment a Zeus thread's generation counter to fence stale turns."""
        now = utc_now().isoformat()
        with self._tx() as conn:
            cursor = conn.execute(
                """
                UPDATE zeus_threads
                SET generation = generation + 1, updated_at = ?
                WHERE thread_id = ?
                """,
                (now, thread_id),
            )
            if cursor.rowcount == 0:
                raise GlobalStoreError(f"Zeus thread {thread_id!r} not found")
            row = conn.execute(
                "SELECT * FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            assert row is not None
            return self._zeus_thread_from_row(row, self._thread_message_count(conn, thread_id))

    def commit_zeus_digest_and_advance_generation(
        self,
        *,
        thread_id: str,
        expected_generation: int,
        expected_max_seq: int,
        trigger: ZeusDigestTrigger,
        summary_markdown: str,
        decisions: Sequence[str] = (),
        project_highlights: Mapping[str, Sequence[str]] | None = None,
        open_loops: Sequence[str] = (),
        message_count: int = 0,
        first_message_at: datetime | None = None,
        last_message_at: datetime | None = None,
        digest_id: str | None = None,
    ) -> ZeusDigest | None:
        """Atomically persist digest + advance generation iff generation & max seq match (CAS)."""
        did = digest_id or new_id("zdig")
        now = utc_now().isoformat()
        clean_decisions = [str(x).strip() for x in decisions if str(x).strip()]
        clean_loops = [str(x).strip() for x in open_loops if str(x).strip()]
        clean_highlights: dict[str, list[str]] = {}
        for slug, items in (project_highlights or {}).items():
            clean_items = [str(x).strip() for x in items if str(x).strip()]
            if clean_items:
                clean_highlights[str(slug).strip()] = clean_items

        with self._tx() as conn:
            t_row = conn.execute(
                "SELECT generation FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if t_row is None or int(t_row["generation"]) != int(expected_generation):
                return None
            existing_dig = conn.execute(
                "SELECT 1 FROM zeus_digests WHERE thread_id = ? AND generation = ? LIMIT 1",
                (thread_id, int(expected_generation)),
            ).fetchone()
            if existing_dig is not None:
                return None
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM zeus_messages "
                "WHERE thread_id = ? AND generation = ?",
                (thread_id, int(expected_generation)),
            ).fetchone()
            if seq_row is None or int(seq_row["max_seq"]) != int(expected_max_seq):
                return None

            conn.execute(
                """
                INSERT INTO zeus_digests (
                    digest_id, thread_id, generation, trigger, summary_markdown,
                    decisions_json, project_highlights_json, open_loops_json,
                    message_count, first_message_at, last_message_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    did,
                    thread_id,
                    int(expected_generation),
                    trigger,
                    summary_markdown,
                    json.dumps(clean_decisions, ensure_ascii=False),
                    json.dumps(clean_highlights, ensure_ascii=False),
                    json.dumps(clean_loops, ensure_ascii=False),
                    max(0, int(message_count)),
                    first_message_at.isoformat() if first_message_at is not None else None,
                    last_message_at.isoformat() if last_message_at is not None else None,
                    now,
                ),
            )
            cursor = conn.execute(
                """
                UPDATE zeus_threads
                SET generation = generation + 1, updated_at = ?
                WHERE thread_id = ? AND generation = ?
                """,
                (now, thread_id, int(expected_generation)),
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM zeus_digests WHERE digest_id = ?",
                (did,),
            ).fetchone()
            assert row is not None
            return self._zeus_digest_from_row(row)

    def append_zeus_message(
        self,
        *,
        thread_id: str,
        role: Literal["user", "assistant"],
        content: str,
        attachments: Sequence[ZeusAttachment] = (),
        delegations: Sequence[DelegationRecord] = (),
        tool_trace: Sequence[dict[str, Any]] = (),
        token_usage: Mapping[str, int] | None = None,
        message_id: str | None = None,
        generation: int | None = None,
        project_id: str | None = None,
        project_slug: str | None = None,
    ) -> ZeusMessage:
        """Append a sequenced message to a Zeus thread with generation & optional project."""
        msg_id = message_id or new_id("zmsg")
        now = utc_now().isoformat()
        attachments_json = json.dumps(
            [item.model_dump(mode="json") for item in attachments],
            ensure_ascii=False,
        )
        delegations_json = json.dumps(
            [item.model_dump(mode="json") for item in delegations],
            ensure_ascii=False,
        )
        trace_json = json.dumps(list(tool_trace), ensure_ascii=False)
        usage_json = json.dumps(
            {str(k): int(v) for k, v in (token_usage or {}).items()},
            ensure_ascii=False,
        )
        with self._tx() as conn:
            thread_row = conn.execute(
                "SELECT generation FROM zeus_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if thread_row is None:
                raise GlobalStoreError(f"Zeus thread {thread_id!r} not found")
            effective_generation = (
                int(thread_row["generation"]) if generation is None else int(generation)
            )
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM zeus_messages WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            next_seq = int(seq_row["max_seq"]) + 1
            conn.execute(
                """
                INSERT INTO zeus_messages (
                    message_id, thread_id, seq, generation, role, content,
                    project_id, project_slug, attachments_json,
                    delegations_json, tool_trace_json, token_usage_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    thread_id,
                    next_seq,
                    effective_generation,
                    role,
                    content,
                    project_id,
                    project_slug,
                    attachments_json,
                    delegations_json,
                    trace_json,
                    usage_json,
                    now,
                ),
            )
            conn.execute(
                "UPDATE zeus_threads SET updated_at = ? WHERE thread_id = ?",
                (now, thread_id),
            )
            created = conn.execute(
                "SELECT * FROM zeus_messages WHERE message_id = ?",
                (msg_id,),
            ).fetchone()
            assert created is not None
            return self._zeus_message_from_row(created)

    def update_zeus_message_project(
        self,
        message_id: str,
        *,
        project_id: str | None,
        project_slug: str | None,
    ) -> ZeusMessage:
        """Bind or clear project attribution on an existing Zeus message."""
        with self._tx() as conn:
            cursor = conn.execute(
                "UPDATE zeus_messages SET project_id = ?, project_slug = ? WHERE message_id = ?",
                (project_id, project_slug, message_id),
            )
            if cursor.rowcount == 0:
                raise GlobalStoreError(f"Zeus message {message_id!r} not found")
            row = conn.execute(
                "SELECT * FROM zeus_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            assert row is not None
            return self._zeus_message_from_row(row)

    def get_latest_zeus_message(
        self,
        thread_id: str,
        *,
        generation: int | None = None,
    ) -> ZeusMessage | None:
        """Return the most recent message in a thread (optionally scoped to one generation)."""
        if not self.db_path.is_file():
            return None
        conn = open_sqlite_readonly(self.db_path)
        try:
            clauses = ["thread_id = ?"]
            params: list[Any] = [thread_id]
            if generation is not None:
                if self._zeus_messages_has_generation(conn):
                    clauses.append("generation = ?")
                    params.append(int(generation))
                elif int(generation) != 0:
                    return None
            row = conn.execute(
                f"SELECT * FROM zeus_messages WHERE {' AND '.join(clauses)} "
                "ORDER BY seq DESC LIMIT 1",
                tuple(params),
            ).fetchone()
            return self._zeus_message_from_row(row) if row is not None else None
        finally:
            conn.close()

    def list_project_zeus_messages(
        self,
        project_ref: str,
        *,
        limit: int = 40,
    ) -> list[ZeusMessage]:
        """Return chronological Zeus Q&A messages attributed to one project across all threads."""
        if not self.db_path.is_file():
            return []
        project = self.find_project(project_ref)
        target_id = project.project_id if project is not None else None
        target_slug = project.slug if project is not None else project_ref.strip()
        if not target_id and not target_slug:
            return []
        conn = open_sqlite_readonly(self.db_path)
        try:
            cols = self._table_columns(conn, "zeus_messages")
            if "project_id" not in cols and "project_slug" not in cols:
                return []
            clauses: list[str] = []
            params: list[Any] = []
            if target_id and "project_id" in cols:
                clauses.append("project_id = ?")
                params.append(target_id)
            if target_slug and "project_slug" in cols:
                clauses.append("project_slug = ?")
                params.append(target_slug)
            if not clauses:
                return []
            where_sql = " OR ".join(clauses)
            rows = conn.execute(
                f"""
                SELECT * FROM (
                    SELECT * FROM zeus_messages
                    WHERE {where_sql}
                    ORDER BY created_at DESC, seq DESC
                    LIMIT ?
                )
                ORDER BY created_at ASC, seq ASC
                """,
                (*params, max(1, int(limit))),
            ).fetchall()
            return [self._zeus_message_from_row(row) for row in rows]
        finally:
            conn.close()

    def count_project_zeus_messages(self) -> dict[str, int]:
        """Return message counts grouped by project_id for active project badges (read-only)."""
        if not self.db_path.is_file():
            return {}
        conn = open_sqlite_readonly(self.db_path)
        try:
            if "project_id" not in self._table_columns(conn, "zeus_messages"):
                return {}
            rows = conn.execute(
                """
                SELECT project_id, COUNT(*) AS cnt
                FROM zeus_messages
                WHERE project_id IS NOT NULL
                GROUP BY project_id
                """
            ).fetchall()
            return {str(row["project_id"]): int(row["cnt"]) for row in rows}
        finally:
            conn.close()

    # ---- Zeus Digests (Idle / Handoff Distilled Keypoints) ----------------

    def record_zeus_digest(
        self,
        *,
        thread_id: str,
        generation: int,
        trigger: ZeusDigestTrigger,
        summary_markdown: str,
        decisions: Sequence[str] = (),
        project_highlights: Mapping[str, Sequence[str]] | None = None,
        open_loops: Sequence[str] = (),
        message_count: int = 0,
        first_message_at: datetime | None = None,
        last_message_at: datetime | None = None,
        digest_id: str | None = None,
    ) -> ZeusDigest:
        """Idempotently store distilled keypoints for one (thread_id, generation)."""
        did = digest_id or new_id("zdig")
        now = utc_now().isoformat()
        clean_decisions = [str(x).strip() for x in decisions if str(x).strip()]
        clean_loops = [str(x).strip() for x in open_loops if str(x).strip()]
        clean_highlights: dict[str, list[str]] = {}
        for slug, items in (project_highlights or {}).items():
            clean_items = [str(x).strip() for x in items if str(x).strip()]
            if clean_items:
                clean_highlights[str(slug).strip()] = clean_items

        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO zeus_digests (
                    digest_id, thread_id, generation, trigger, summary_markdown,
                    decisions_json, project_highlights_json, open_loops_json,
                    message_count, first_message_at, last_message_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(thread_id, generation) DO UPDATE SET
                    trigger = excluded.trigger,
                    summary_markdown = excluded.summary_markdown,
                    decisions_json = excluded.decisions_json,
                    project_highlights_json = excluded.project_highlights_json,
                    open_loops_json = excluded.open_loops_json,
                    message_count = excluded.message_count,
                    first_message_at = excluded.first_message_at,
                    last_message_at = excluded.last_message_at,
                    created_at = excluded.created_at
                """,
                (
                    did,
                    thread_id,
                    int(generation),
                    trigger,
                    summary_markdown,
                    json.dumps(clean_decisions, ensure_ascii=False),
                    json.dumps(clean_highlights, ensure_ascii=False),
                    json.dumps(clean_loops, ensure_ascii=False),
                    max(0, int(message_count)),
                    first_message_at.isoformat() if first_message_at is not None else None,
                    last_message_at.isoformat() if last_message_at is not None else None,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM zeus_digests WHERE thread_id = ? AND generation = ?",
                (thread_id, int(generation)),
            ).fetchone()
            assert row is not None
            return self._zeus_digest_from_row(row)

    def find_zeus_digest(self, thread_id: str, generation: int) -> ZeusDigest | None:
        """Find an existing distilled digest for a specific (thread_id, generation)."""
        if not self.db_path.is_file():
            return None
        conn = open_sqlite_readonly(self.db_path)
        try:
            if not self._table_exists(conn, "zeus_digests"):
                return None
            row = conn.execute(
                "SELECT * FROM zeus_digests WHERE thread_id = ? AND generation = ? LIMIT 1",
                (thread_id, int(generation)),
            ).fetchone()
            return self._zeus_digest_from_row(row) if row is not None else None
        finally:
            conn.close()

    def list_zeus_digests(
        self,
        *,
        thread_id: str | None = None,
        limit: int = 10,
    ) -> list[ZeusDigest]:
        """List distilled generation digests newest-first (read-only)."""
        if not self.db_path.is_file():
            return []
        conn = open_sqlite_readonly(self.db_path)
        try:
            if not self._table_exists(conn, "zeus_digests"):
                return []
            if thread_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM zeus_digests
                    WHERE thread_id = ?
                    ORDER BY generation DESC, created_at DESC
                    LIMIT ?
                    """,
                    (thread_id, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM zeus_digests
                    ORDER BY created_at DESC, generation DESC
                    LIMIT ?
                    """,
                    (max(1, int(limit)),),
                ).fetchall()
            return [self._zeus_digest_from_row(row) for row in rows]
        finally:
            conn.close()

    def list_zeus_messages(
        self,
        thread_id: str,
        *,
        after_seq: int = 0,
        generation: int | None = None,
        limit: int | None = None,
    ) -> list[ZeusMessage]:
        """List messages in a Zeus thread ordered by sequence number (read-only)."""
        if not self.db_path.is_file():
            return []
        conn = open_sqlite_readonly(self.db_path)
        try:
            clauses = ["thread_id = ?", "seq > ?"]
            params: list[Any] = [thread_id, after_seq]
            if generation is not None:
                if self._zeus_messages_has_generation(conn):
                    clauses.append("generation = ?")
                    params.append(int(generation))
                elif int(generation) != 0:
                    return []
            limit_sql = ""
            if limit is not None:
                limit_sql = " LIMIT ?"
                params.append(limit)
            where_sql = " AND ".join(clauses)
            rows = conn.execute(
                f"""
                SELECT * FROM zeus_messages
                WHERE {where_sql}
                ORDER BY seq ASC{limit_sql}
                """,
                tuple(params),
            ).fetchall()
            return [self._zeus_message_from_row(row) for row in rows]
        finally:
            conn.close()

    # ---- Delegations ------------------------------------------------------

    def create_delegation(self, delegation: DelegationRecord) -> DelegationRecord:
        """Persist a new Zeus delegation record."""
        try:
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO delegations (
                        delegation_id, zeus_thread_id, zeus_message_id, project_id,
                        kind, objective, constraints_json, depends_on_json,
                        target_hermes_thread_id, dispatched_run_ids_json,
                        status, summary, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        delegation.delegation_id,
                        delegation.zeus_thread_id,
                        delegation.zeus_message_id,
                        delegation.project_id,
                        delegation.kind,
                        delegation.objective,
                        json.dumps(delegation.constraints, ensure_ascii=False),
                        json.dumps(delegation.depends_on, ensure_ascii=False),
                        delegation.target_hermes_thread_id,
                        json.dumps(delegation.dispatched_run_ids, ensure_ascii=False),
                        delegation.status,
                        delegation.summary,
                        delegation.created_at.isoformat(),
                        delegation.updated_at.isoformat(),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise GlobalStoreError(
                f"Failed to create delegation {delegation.delegation_id!r}: {exc}"
            ) from exc
        return delegation

    def find_delegation(self, delegation_id: str) -> DelegationRecord | None:
        """Fetch a delegation record by ID in read-only mode, or return None when absent."""
        if not self.db_path.is_file():
            return None
        conn = open_sqlite_readonly(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM delegations WHERE delegation_id = ?",
                (delegation_id,),
            ).fetchone()
            if row is None:
                return None
            return self._delegation_from_row(row)
        finally:
            conn.close()

    def get_delegation(self, delegation_id: str) -> DelegationRecord:
        """Fetch a delegation record by ID or raise GlobalStoreError."""
        record = self.find_delegation(delegation_id)
        if record is None:
            raise GlobalStoreError(f"Delegation {delegation_id!r} not found")
        return record

    def list_delegations(
        self,
        *,
        zeus_thread_id: str | None = None,
        project_id: str | None = None,
        status: DelegationStatus | None = None,
    ) -> list[DelegationRecord]:
        """Query delegation records filtered by thread, project, or status (read-only)."""
        if not self.db_path.is_file():
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if zeus_thread_id is not None:
            clauses.append("zeus_thread_id = ?")
            params.append(zeus_thread_id)
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = open_sqlite_readonly(self.db_path)
        try:
            rows = conn.execute(
                f"SELECT * FROM delegations{where_sql} ORDER BY created_at ASC, delegation_id ASC",
                tuple(params),
            ).fetchall()
            return [self._delegation_from_row(row) for row in rows]
        finally:
            conn.close()

    def update_delegation(
        self,
        delegation_id: str,
        *,
        status: DelegationStatus | None = None,
        target_hermes_thread_id: str | None = None,
        dispatched_run_ids: Sequence[str] | None = None,
        summary: str | None = None,
    ) -> DelegationRecord:
        """Update delegation lifecycle state and linked run/thread IDs."""
        now = utc_now().isoformat()
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM delegations WHERE delegation_id = ?",
                (delegation_id,),
            ).fetchone()
            if existing is None:
                raise GlobalStoreError(f"Delegation {delegation_id!r} not found")
            new_status = status if status is not None else str(existing["status"])
            new_hermes = (
                target_hermes_thread_id
                if target_hermes_thread_id is not None
                else existing["target_hermes_thread_id"]
            )
            new_runs_json = (
                json.dumps(list(dispatched_run_ids), ensure_ascii=False)
                if dispatched_run_ids is not None
                else str(existing["dispatched_run_ids_json"])
            )
            new_summary = summary if summary is not None else str(existing["summary"] or "")
            clear_reconcile = status is not None and status != "paused"
            if clear_reconcile:
                conn.execute(
                    """
                    UPDATE delegations
                    SET status = ?, target_hermes_thread_id = ?, dispatched_run_ids_json = ?,
                        summary = ?, reconcile_reason = NULL, updated_at = ?
                    WHERE delegation_id = ?
                    """,
                    (new_status, new_hermes, new_runs_json, new_summary, now, delegation_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE delegations
                    SET status = ?, target_hermes_thread_id = ?, dispatched_run_ids_json = ?,
                        summary = ?, updated_at = ?
                    WHERE delegation_id = ?
                    """,
                    (new_status, new_hermes, new_runs_json, new_summary, now, delegation_id),
                )
            updated = conn.execute(
                "SELECT * FROM delegations WHERE delegation_id = ?",
                (delegation_id,),
            ).fetchone()
            assert updated is not None
            return self._delegation_from_row(updated)

    def get_delegation_reconcile_reason(self, delegation_id: str) -> str | None:
        """Return the cold-start reconcile reason recorded on a delegation, if any."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT reconcile_reason FROM delegations WHERE delegation_id = ?",
                (delegation_id,),
            ).fetchone()
            if row is None or not row["reconcile_reason"]:
                return None
            return str(row["reconcile_reason"])
        finally:
            conn.close()

    def reconcile_stale_delegations(
        self,
        *,
        active_delegation_ids: Collection[str] = (),
        reason: str = "service_restarted_without_live_executor",
    ) -> list[dict[str, Any]]:
        """Idempotently reconcile orphaned in-flight delegations after a cold restart.

        Delegations left in ``running``/``active``/``in_progress``/``dispatched`` without a
        live in-process execution handle are transitioned to ``paused`` (or ``awaiting_human``
        when an open ``awaiting_user`` escalation already exists) and tagged with a readable
        ``reconcile_reason``. Completed, failed, cancelled, paused, and awaiting_human records
        are left untouched so the operation is strictly idempotent.
        """
        if self.read_only or not self.db_path.is_file():
            return []
        active_set = {str(did).strip() for did in active_delegation_ids if str(did).strip()}
        stale_statuses = ("running", "active", "in_progress", "dispatched", "queued", "pending")
        now = utc_now().isoformat()
        reconciled: list[dict[str, Any]] = []
        with self._tx() as conn:
            placeholders = ",".join("?" for _ in stale_statuses)
            rows = conn.execute(
                f"""
                SELECT delegation_id, project_id, status, summary
                FROM delegations
                WHERE LOWER(status) IN ({placeholders})
                ORDER BY created_at ASC, delegation_id ASC
                """,
                stale_statuses,
            ).fetchall()
            for row in rows:
                did = str(row["delegation_id"])
                if did in active_set:
                    continue
                prev_status = str(row["status"])
                has_waiting_esc = (
                    conn.execute(
                        """
                        SELECT 1 FROM escalations
                        WHERE delegation_id = ?
                          AND scope = 'user_inbox'
                          AND status = 'awaiting_user'
                        LIMIT 1
                        """,
                        (did,),
                    ).fetchone()
                    is not None
                )
                new_status = "awaiting_human" if has_waiting_esc else "paused"
                existing_summary = str(row["summary"] or "").strip()
                marker = f"[interrupted: {reason}]"
                if existing_summary:
                    new_summary = (
                        existing_summary
                        if marker in existing_summary
                        else f"{existing_summary} {marker}"
                    )
                else:
                    new_summary = (
                        f"Interrupted on startup ({reason}); paused and ready to resume."
                    )
                conn.execute(
                    """
                    UPDATE delegations
                    SET status = ?, reconcile_reason = ?, summary = ?, updated_at = ?
                    WHERE delegation_id = ?
                    """,
                    (new_status, reason, new_summary[:800], now, did),
                )
                reconciled.append(
                    {
                        "delegation_id": did,
                        "project_id": str(row["project_id"]) if row["project_id"] else None,
                        "previous_status": prev_status,
                        "new_status": new_status,
                        "reconcile_reason": reason,
                    }
                )
        return reconciled

    @staticmethod
    def _escalation_from_row(row: sqlite3.Row) -> EscalationPacket:
        raw_options = json.loads(str(row["options_json"] or "[]"))
        options = [SymmetricOption.model_validate(item) for item in raw_options]
        row_keys = set(row.keys())
        raw_error = str(row["raw_error"] or "") if "raw_error" in row_keys else ""
        recommended_option_id = (
            str(row["recommended_option_id"])
            if "recommended_option_id" in row_keys and row["recommended_option_id"]
            else None
        )
        raw_spec_preview = (
            row["spec_preview_json"] if "spec_preview_json" in row_keys else None
        )
        spec_preview = (
            FourAgentSpecPreview.model_validate_json(str(raw_spec_preview))
            if raw_spec_preview
            else None
        )
        return EscalationPacket(
            escalation_id=str(row["escalation_id"]),
            delegation_id=str(row["delegation_id"]),
            zeus_thread_id=str(row["zeus_thread_id"]),
            project_id=str(row["project_id"]) if row["project_id"] else None,
            hermes_thread_id=str(row["hermes_thread_id"]) if row["hermes_thread_id"] else None,
            run_id=str(row["run_id"]) if row["run_id"] else None,
            gate=str(row["gate"]) if row["gate"] else None,
            artifact_hash=str(row["artifact_hash"] or ""),
            pause_kind=str(row["pause_kind"] or "clarify"),
            category=row["category"],
            risk_tier=row["risk_tier"],
            scope=row["scope"],
            status=row["status"],
            round_index=int(row["round_index"] or 0),
            question_summary=str(row["question_summary"]),
            raw_error=raw_error,
            recommended_option_id=recommended_option_id,
            options=options,
            spec_preview=spec_preview,
            hermes_evidence=list(json.loads(str(row["hermes_evidence_json"] or "[]"))),
            known_limitations=list(json.loads(str(row["known_limitations_json"] or "[]"))),
            residual_risk=str(row["residual_risk"] or ""),
            ruling_request_id=str(row["ruling_request_id"]) if row["ruling_request_id"] else None,
            resolution_source=row["resolution_source"],
            grounding_refs=list(json.loads(str(row["grounding_refs_json"] or "[]"))),
            ruling_payload=dict(json.loads(str(row["ruling_payload_json"] or "{}"))),
            profile_rule_suggestion=(
                str(row["profile_rule_suggestion"]) if row["profile_rule_suggestion"] else None
            ),
            ack_at=datetime.fromisoformat(str(row["ack_at"])) if row["ack_at"] else None,
            stale_after_seconds=int(row["stale_after_seconds"] or 14400),
            created_at=datetime.fromisoformat(str(row["created_at"])),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
            applied_at=(
                datetime.fromisoformat(str(row["applied_at"])) if row["applied_at"] else None
            ),
        )

    @staticmethod
    def _has_escalations_table(conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'escalations'"
        ).fetchone()
        return row is not None

    def create_escalation(self, packet: EscalationPacket) -> EscalationPacket:
        """Persist a new Hermes -> Zeus -> User escalation ticket."""
        try:
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO escalations (
                        escalation_id, delegation_id, zeus_thread_id, project_id,
                        hermes_thread_id, run_id, gate, artifact_hash, pause_kind,
                        category, risk_tier, scope, status, round_index, question_summary,
                        raw_error, recommended_option_id,
                        options_json, spec_preview_json,
                        hermes_evidence_json, known_limitations_json,
                        residual_risk, ruling_request_id, resolution_source,
                        grounding_refs_json, ruling_payload_json, profile_rule_suggestion,
                        ack_at, stale_after_seconds, created_at, updated_at, applied_at
                    )
                    VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        packet.escalation_id,
                        packet.delegation_id,
                        packet.zeus_thread_id,
                        packet.project_id,
                        packet.hermes_thread_id,
                        packet.run_id,
                        packet.gate,
                        packet.artifact_hash,
                        packet.pause_kind,
                        packet.category,
                        packet.risk_tier,
                        packet.scope,
                        packet.status,
                        packet.round_index,
                        packet.question_summary,
                        packet.raw_error,
                        packet.recommended_option_id,
                        json.dumps(
                            [opt.model_dump(mode="json") for opt in packet.options],
                            ensure_ascii=False,
                        ),
                        (
                            packet.spec_preview.model_dump_json()
                            if packet.spec_preview is not None
                            else None
                        ),
                        json.dumps(packet.hermes_evidence, ensure_ascii=False),
                        json.dumps(packet.known_limitations, ensure_ascii=False),
                        packet.residual_risk,
                        packet.ruling_request_id,
                        packet.resolution_source,
                        json.dumps(packet.grounding_refs, ensure_ascii=False),
                        json.dumps(packet.ruling_payload, ensure_ascii=False),
                        packet.profile_rule_suggestion,
                        packet.ack_at.isoformat() if packet.ack_at else None,
                        packet.stale_after_seconds,
                        packet.created_at.isoformat(),
                        packet.updated_at.isoformat(),
                        packet.applied_at.isoformat() if packet.applied_at else None,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise EscalationConflictError(
                f"Failed to create escalation {packet.escalation_id!r}: {exc}"
            ) from exc
        return packet

    def find_escalation(self, escalation_id: str) -> EscalationPacket | None:
        """Fetch an escalation ticket by ID in read-only mode, or return None."""
        if not self.db_path.is_file():
            return None
        conn = open_sqlite_readonly(self.db_path)
        try:
            if not self._has_escalations_table(conn):
                return None
            row = conn.execute(
                "SELECT * FROM escalations WHERE escalation_id = ?",
                (escalation_id,),
            ).fetchone()
            return self._escalation_from_row(row) if row is not None else None
        finally:
            conn.close()

    def get_escalation(self, escalation_id: str) -> EscalationPacket:
        """Fetch an escalation ticket by ID or raise EscalationNotFoundError."""
        packet = self.find_escalation(escalation_id)
        if packet is None:
            raise EscalationNotFoundError(f"Escalation {escalation_id!r} not found")
        return packet

    def find_escalation_by_request_id(self, ruling_request_id: str) -> EscalationPacket | None:
        """Look up an escalation by its idempotent ruling_request_id."""
        if not self.db_path.is_file() or not ruling_request_id.strip():
            return None
        conn = open_sqlite_readonly(self.db_path)
        try:
            if not self._has_escalations_table(conn):
                return None
            row = conn.execute(
                "SELECT * FROM escalations WHERE ruling_request_id = ?",
                (ruling_request_id.strip(),),
            ).fetchone()
            return self._escalation_from_row(row) if row is not None else None
        finally:
            conn.close()

    def list_escalations(
        self,
        *,
        zeus_thread_id: str | None = None,
        delegation_id: str | None = None,
        project_id: str | None = None,
        run_id: str | None = None,
        status: EscalationStatus | Sequence[EscalationStatus] | None = None,
        scope: EscalationScope | None = None,
        stale_only: bool = False,
        now: datetime | None = None,
    ) -> list[EscalationPacket]:
        """List escalation tickets filtered by thread, delegation, status, scope, or staleness."""
        if not self.db_path.is_file():
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if zeus_thread_id is not None:
            clauses.append("zeus_thread_id = ?")
            params.append(zeus_thread_id)
        if delegation_id is not None:
            clauses.append("delegation_id = ?")
            params.append(delegation_id)
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if status is not None:
            if isinstance(status, str):
                clauses.append("status = ?")
                params.append(status)
            else:
                statuses = list(status)
                if not statuses:
                    return []
                placeholders = ", ".join("?" for _ in statuses)
                clauses.append(f"status IN ({placeholders})")
                params.extend(statuses)
        if scope is not None:
            clauses.append("scope = ?")
            params.append(scope)
        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = open_sqlite_readonly(self.db_path)
        try:
            if not self._has_escalations_table(conn):
                return []
            rows = conn.execute(
                f"SELECT * FROM escalations{where_sql} ORDER BY created_at ASC, escalation_id ASC",
                tuple(params),
            ).fetchall()
            items = [self._escalation_from_row(row) for row in rows]
        finally:
            conn.close()

        if not stale_only:
            return items
        ref_now = now or utc_now()
        stale_items: list[EscalationPacket] = []
        for item in items:
            if item.status not in ("open", "awaiting_user"):
                continue
            if item.ack_at is not None:
                continue
            age_seconds = (ref_now - item.updated_at).total_seconds()
            if age_seconds >= item.stale_after_seconds:
                stale_items.append(item)
        return stale_items

    def ack_escalation(
        self,
        escalation_id: str,
        *,
        now: datetime | None = None,
    ) -> EscalationPacket:
        """Mark an escalation as acknowledged so stale detection does not re-escalate it."""
        ts = (now or utc_now()).isoformat()
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM escalations WHERE escalation_id = ?",
                (escalation_id,),
            ).fetchone()
            if existing is None:
                raise EscalationNotFoundError(f"Escalation {escalation_id!r} not found")
            conn.execute(
                "UPDATE escalations SET ack_at = ?, updated_at = ? WHERE escalation_id = ?",
                (ts, ts, escalation_id),
            )
            updated = conn.execute(
                "SELECT * FROM escalations WHERE escalation_id = ?",
                (escalation_id,),
            ).fetchone()
            assert updated is not None
            return self._escalation_from_row(updated)

    def record_escalation_ruling(
        self,
        escalation_id: str,
        *,
        status: EscalationStatus,
        scope: EscalationScope,
        resolution_source: EscalationResolutionSource | None = None,
        ruling_request_id: str | None = None,
        grounding_refs: Sequence[str] | None = None,
        ruling_payload: Mapping[str, Any] | None = None,
        question_summary: str | None = None,
        options: Sequence[SymmetricOption] | None = None,
        recommended_option_id: str | None = None,
        profile_rule_suggestion: str | None = None,
        increment_round: bool = False,
    ) -> tuple[EscalationPacket, bool]:
        """Atomically record a ruling with idempotency on ruling_request_id.

        Returns ``(packet, is_idempotent_replay)``.
        """
        now_iso = utc_now().isoformat()
        clean_req_id = ruling_request_id.strip() if ruling_request_id else None
        with self._tx() as conn:
            if clean_req_id:
                existing_req = conn.execute(
                    "SELECT * FROM escalations WHERE ruling_request_id = ?",
                    (clean_req_id,),
                ).fetchone()
                if existing_req is not None:
                    if str(existing_req["escalation_id"]) == escalation_id:
                        return self._escalation_from_row(existing_req), True
                    raise EscalationConflictError(
                        f"ruling_request_id {clean_req_id!r} already used by escalation "
                        f"{existing_req['escalation_id']!r}"
                    )

            existing = conn.execute(
                "SELECT * FROM escalations WHERE escalation_id = ?",
                (escalation_id,),
            ).fetchone()
            if existing is None:
                raise EscalationNotFoundError(f"Escalation {escalation_id!r} not found")

            existing_keys = set(existing.keys())
            existing_status = str(existing["status"])
            if existing_status in ("applied", "fenced", "superseded"):
                raise EscalationConflictError(
                    f"Escalation {escalation_id!r} is already terminal (status={existing_status})"
                )
            existing_pause_kind = (
                str(existing["pause_kind"] or "")
                if "pause_kind" in existing_keys
                else ""
            )
            if (
                existing_pause_kind in LOCKED_ESCALATION_REFRAME_PAUSE_KINDS
                and existing_status == "awaiting_user"
                and status == "awaiting_user"
            ):
                raise EscalationConflictError(
                    f"Escalation {escalation_id!r} is a locked {existing_pause_kind} "
                    "and cannot be reframed in place"
                )

            new_round = int(existing["round_index"] or 0) + (1 if increment_round else 0)
            new_source = (
                resolution_source
                if resolution_source is not None
                else existing["resolution_source"]
            )
            new_req_id = clean_req_id if clean_req_id is not None else existing["ruling_request_id"]
            new_refs_json = (
                json.dumps(
                    [str(r).strip() for r in grounding_refs if str(r).strip()],
                    ensure_ascii=False,
                )
                if grounding_refs is not None
                else str(existing["grounding_refs_json"] or "[]")
            )
            existing_summary = str(existing["question_summary"])
            safe_summary = (
                sanitize_reframed_question_summary(question_summary)
                if question_summary is not None
                else None
            )
            new_question_summary = safe_summary if safe_summary is not None else existing_summary

            existing_options_json = str(existing["options_json"] or "[]")
            existing_opts_raw = json.loads(existing_options_json)
            if options is not None:
                effective_option_ids = {opt.option_id for opt in options}
                new_options_json = json.dumps(
                    [opt.model_dump(mode="json") for opt in options],
                    ensure_ascii=False,
                )
            else:
                effective_option_ids = {
                    str(item.get("option_id") or "")
                    for item in existing_opts_raw
                    if isinstance(item, Mapping)
                }
                new_options_json = existing_options_json

            existing_rec = (
                str(existing["recommended_option_id"])
                if "recommended_option_id" in existing_keys and existing["recommended_option_id"]
                else None
            )
            clean_rec = (
                recommended_option_id.strip()
                if isinstance(recommended_option_id, str) and recommended_option_id.strip()
                else None
            )
            if clean_rec is not None:
                new_recommended_option_id = (
                    clean_rec if clean_rec in effective_option_ids else None
                )
            elif options is not None:
                new_recommended_option_id = None
            else:
                new_recommended_option_id = existing_rec

            merged_payload = dict(json.loads(str(existing["ruling_payload_json"] or "{}")))
            seen_req_ids = [
                str(item)
                for item in (merged_payload.get("seen_ruling_request_ids") or [])
                if str(item).strip()
            ]
            if clean_req_id and clean_req_id in seen_req_ids:
                return self._escalation_from_row(existing), True

            prev_rev = int(merged_payload.get("revision_count") or 0)
            if ruling_payload:
                merged_payload.update(dict(ruling_payload))
            if safe_summary is not None:
                merged_payload.pop("summary_sanitization_rejected", None)
            framing_changed = (
                new_question_summary != existing_summary
                or new_options_json != existing_options_json
                or new_recommended_option_id != existing_rec
            )
            if (
                existing_status == "awaiting_user"
                and status == "awaiting_user"
                and scope == "user_inbox"
                and framing_changed
            ):
                prev_opt_labels = [
                    str(item.get("label") or item.get("option_id") or "")[:40]
                    for item in existing_opts_raw
                    if isinstance(item, Mapping)
                ]
                prev_req_id = (
                    str(existing["ruling_request_id"])
                    if existing["ruling_request_id"]
                    else None
                )
                merged_payload["previous_framing"] = {
                    "question_summary": existing_summary[:MAX_ESCALATION_SUMMARY_CHARS],
                    "option_labels": prev_opt_labels,
                    "ruling_request_id": prev_req_id,
                    "replaced_at": now_iso,
                }
                merged_payload["revision_count"] = prev_rev + 1
                updated_seen = list(seen_req_ids)
                for req_token in (prev_req_id, clean_req_id):
                    if req_token and req_token not in updated_seen:
                        updated_seen.append(req_token)
                merged_payload["seen_ruling_request_ids"] = updated_seen[-20:]
            elif clean_req_id:
                updated_seen = list(seen_req_ids)
                if clean_req_id not in updated_seen:
                    updated_seen.append(clean_req_id)
                merged_payload["seen_ruling_request_ids"] = updated_seen[-20:]

            new_suggestion = (
                profile_rule_suggestion
                if profile_rule_suggestion is not None
                else existing["profile_rule_suggestion"]
            )
            conn.execute(
                """
                UPDATE escalations
                SET status = ?, scope = ?, round_index = ?, resolution_source = ?,
                    ruling_request_id = ?, grounding_refs_json = ?, ruling_payload_json = ?,
                    question_summary = ?, options_json = ?, recommended_option_id = ?,
                    profile_rule_suggestion = ?, updated_at = ?
                WHERE escalation_id = ?
                """,
                (
                    status,
                    scope,
                    new_round,
                    new_source,
                    new_req_id,
                    new_refs_json,
                    json.dumps(merged_payload, ensure_ascii=False),
                    new_question_summary,
                    new_options_json,
                    new_recommended_option_id,
                    new_suggestion,
                    now_iso,
                    escalation_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM escalations WHERE escalation_id = ?",
                (escalation_id,),
            ).fetchone()
            assert updated is not None
            return self._escalation_from_row(updated), False

    def mark_escalation_applied(
        self,
        escalation_id: str,
        *,
        status: Literal["applied", "fenced", "superseded"] = "applied",
        ruling_payload_patch: Mapping[str, Any] | None = None,
    ) -> EscalationPacket:
        """Record downstream pushback outcome (applied / fenced / superseded)."""
        now_iso = utc_now().isoformat()
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM escalations WHERE escalation_id = ?",
                (escalation_id,),
            ).fetchone()
            if existing is None:
                raise EscalationNotFoundError(f"Escalation {escalation_id!r} not found")
            merged_payload = dict(json.loads(str(existing["ruling_payload_json"] or "{}")))
            if ruling_payload_patch:
                merged_payload.update(dict(ruling_payload_patch))
            applied_ts = now_iso if status == "applied" else existing["applied_at"]
            conn.execute(
                """
                UPDATE escalations
                SET status = ?, ruling_payload_json = ?, applied_at = ?, updated_at = ?
                WHERE escalation_id = ?
                """,
                (
                    status,
                    json.dumps(merged_payload, ensure_ascii=False),
                    applied_ts,
                    now_iso,
                    escalation_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM escalations WHERE escalation_id = ?",
                (escalation_id,),
            ).fetchone()
            assert updated is not None
            return self._escalation_from_row(updated)

    def promote_open_escalation_to_user_inbox(
        self,
        escalation_id: str,
        *,
        ruling_payload: Mapping[str, Any] | None = None,
        question_summary: str | None = None,
        raw_error: str | None = None,
        options: Sequence[SymmetricOption] | None = None,
        recommended_option_id: str | None = None,
    ) -> EscalationPacket | None:
        """Atomically promote an open/zeus_internal escalation to awaiting_user/user_inbox.

        Returns the promoted packet, or None if another writer already transitioned it.
        Existing non-empty ``raw_error`` is never overwritten (Invariant #1).
        """
        now_iso = utc_now().isoformat()
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM escalations WHERE escalation_id = ? "
                "AND status = 'open' AND scope = 'zeus_internal'",
                (escalation_id,),
            ).fetchone()
            if existing is None:
                return None
            existing_keys = set(existing.keys())
            existing_raw_error = (
                str(existing["raw_error"] or "") if "raw_error" in existing_keys else ""
            )
            effective_raw_error = existing_raw_error or (raw_error or "")
            effective_summary = (
                question_summary
                if question_summary is not None
                else str(existing["question_summary"])
            )
            effective_options_json = (
                json.dumps(
                    [opt.model_dump(mode="json") for opt in options],
                    ensure_ascii=False,
                )
                if options is not None
                else str(existing["options_json"] or "[]")
            )
            existing_rec = (
                str(existing["recommended_option_id"])
                if "recommended_option_id" in existing_keys and existing["recommended_option_id"]
                else None
            )
            effective_rec = (
                recommended_option_id if recommended_option_id is not None else existing_rec
            )
            merged_payload = dict(json.loads(str(existing["ruling_payload_json"] or "{}")))
            if ruling_payload:
                merged_payload.update(dict(ruling_payload))
            cur = conn.execute(
                """
                UPDATE escalations
                SET status = 'awaiting_user', scope = 'user_inbox',
                    question_summary = ?, raw_error = ?, options_json = ?,
                    recommended_option_id = ?, ruling_payload_json = ?, updated_at = ?
                WHERE escalation_id = ? AND status = 'open' AND scope = 'zeus_internal'
                """,
                (
                    effective_summary,
                    effective_raw_error,
                    effective_options_json,
                    effective_rec,
                    json.dumps(merged_payload, ensure_ascii=False),
                    now_iso,
                    escalation_id,
                ),
            )
            if cur.rowcount != 1:
                return None
            updated = conn.execute(
                "SELECT * FROM escalations WHERE escalation_id = ?",
                (escalation_id,),
            ).fetchone()
            return self._escalation_from_row(updated) if updated is not None else None

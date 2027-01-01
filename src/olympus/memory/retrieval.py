"""Nyx Phase 3: Raw transcript search, 3-way hybrid RRF (FTS5+grep+vector) & L0/L1/L2 gating."""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import re
import sqlite3
import struct
import uuid
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

import httpx

from olympus.core.global_context import extract_fresh_project_context
from olympus.core.global_store import GlobalStore, GlobalStoreError, open_sqlite_readonly
from olympus.core.provisioning_rules import (
    ProvisioningValidationError,
    validate_project_slug,
)
from olympus.memory.contracts import (
    _CODING_TOOLCHAIN_TEXT_RE,
    _COUNCIL_PRESERVE_TEXT_RE,
    ALIGN_NYX_CONTEXT_DEFAULT_MAX_CHARS,
    ALIGN_NYX_DEFAULT_MAX_LESSONS,
    ALIGN_NYX_PROFILE_DEFAULT_MAX_CHARS,
    RECALL_DEFAULT_MAX_CHARS,
    WORKER_NYX_DEFAULT_MAX_CHARS,
    WORKER_NYX_DEFAULT_MAX_LESSONS,
    AlignNyxContextBundle,
    LessonRecord,
    LifecycleStatus,
    MemoryDocumentKind,
    MemorySearchHit,
    NyxMemoryError,
    RecallBundle,
    RetrievalGateDecision,
    RetrievalMode,
    RetrievalSource,
    WorkerNyxContextBundle,
    classify_lesson_layer,
    is_council_eligible_lesson,
    redact_secrets,
)
from olympus.memory.fusion import (
    DEFAULT_MMR_DUP_THRESHOLD,
    DEFAULT_MMR_LAMBDA,
    DEFAULT_STALE_DECAY,
    DEFAULT_VECTOR_SOLO_MIN_SCORE,
    ChannelCandidate,
    fuse_rrf,
    select_mmr,
)
from olympus.memory.hybrid_channels import (
    HybridCorpusDoc,
    finish_bge_uds_query,
    load_hybrid_corpus,
    resolve_bge_socket_path,
    search_bm25,
    search_signatures,
    start_bge_uds_query,
)
from olympus.memory.index import (
    STOPWORDS,
    NyxIndex,
    _collect_vault_documents,
    _IndexedDoc,
    _lexical_search,
    _normalize_excluded_project_slugs,
    _passes_filters,
    _unique_query_tokens,
    tokenize_for_index,
)
from olympus.memory.lifecycle import (
    DEFAULT_LIFECYCLE_FILENAME,
    DEFAULT_STALE_AFTER_DAYS,
    load_lifecycle_stats,
    parse_frontmatter_lifecycle,
    resolve_entry_lifecycle,
    strip_frontmatter,
)
from olympus.memory.vault import NyxVault

RRF_K = 60.0
DEFAULT_HYBRID_MODES: tuple[RetrievalMode, ...] = (
    "fts5",
    "grep",
    "vector",
    "signature",
    "bm25",
    "bge_uds",
)
_MODE_WEIGHTS: dict[RetrievalMode, float] = {
    "signature": 1.6,
    "bge_uds": 1.0,
    "vector": 1.0,
    "bm25": 0.85,
    "fts5": 1.0,
    "grep": 0.35,
}
_KYMEM_MODE_SET: frozenset[str] = frozenset({"signature", "bm25", "bge_uds"})
_MEMORY_VALID_KINDS: frozenset[str] = frozenset({"profile", "project", "lesson"})
_GREP_EXACT_RRF_WEIGHT = 1.15
_VECTOR_SIMILARITY_FLOOR = 0.15
_L1_VECTOR_GATE_FLOOR = 0.60
_MAX_REGEX_LEN = 256
_MAX_SCAN_TEXT_CHARS = 12_000
_TRANSCRIPT_INDEX_MAX_RECORDS = 200_000
_TRANSCRIPT_INDEX_SCHEMA_VERSION = "1"
DEFAULT_LESSONS_MAP_MAX_CHARS = 900

_STOPWORDS: frozenset[str] = STOPWORDS

_GREP_ASCII_TERM_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,47}")
_GREP_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ZH_STOP_PHRASE_RE = re.compile(
    r"为什么|怎么样|怎么|如何|请问|哪些|是否|一个|一下|一些|可以|需要|"
    r"帮我|给我|这个|那个|这些|那些|我们|你们|他们|以及|关于|已经|没有|"
    r"不是|还是|或者|如果|因为|所以|时候|应该|怎样|什么"
)

_TRIVIAL_ACK_RE = re.compile(
    r"^(?:"
    r"ok|okay|yes|yep|yeah|sure|agree|agreed|lgtm|go|continue|proceed|thanks|thank you|thx|"
    r"好的|好|行|可以|同意|继续|收到|明白|了解|谢谢|没问题|开始|开始吧|都同意|嗯|是的"
    r")[\s!！。.，,~～?？]*$",
    re.IGNORECASE,
)

_RETROSPECTIVE_CUE_RE = re.compile(
    r"(?:"
    r"上次|以前|当初|记得|原话|曾经|早些时候|前面说过|上回|为什么当时|为什么当初|"
    r"之前说过|之前定的|之前决定|之前讨论|之前提到|之前提过|之前怎么|之前为什么|之前为啥|之前用过|"
    r"历史记录|历史消息|历史对话|聊天记录|对话历史|"
    r"\b(?:last time|earlier|previously|before this|mentioned before|said before|"
    r"discussed before|as before|remember|conversation history|chat history|"
    r"past history|decision history|transcript|original message|"
    r"why did we|what did we|when did we)\b"
    r")",
    re.IGNORECASE,
)


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Pluggable embedding provider interface (vendor-SDK-free, local-first)."""

    @property
    def model_name(self) -> str: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class HttpEmbeddingProvider:
    """Lightweight OpenAI-compatible HTTP `/embeddings` client using httpx (zero vendor SDKs)."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout: float = 15.0,
    ) -> None:
        cleaned_url = base_url.strip().rstrip("/")
        if not cleaned_url:
            raise NyxMemoryError("base_url must be non-empty for HttpEmbeddingProvider.")
        if not model.strip():
            raise NyxMemoryError("model must be non-empty for HttpEmbeddingProvider.")
        self._endpoint = (
            cleaned_url
            if cleaned_url.endswith("/embeddings")
            else f"{cleaned_url}/embeddings"
        )
        self._model = model.strip()
        self._api_key = api_key.strip()
        self._timeout = timeout

    @property
    def model_name(self) -> str:
        return self._model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            resp = httpx.post(
                self._endpoint,
                headers=headers,
                json={"model": self._model, "input": list(texts)},
                timeout=self._timeout,
            )
            resp.raise_for_status()
            payload = resp.json()
            data = payload.get("data")
            if not isinstance(data, list) or len(data) != len(texts):
                raise NyxMemoryError("Embedding endpoint returned unexpected payload shape.")
            ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
            vectors: list[list[float]] = []
            for item in ordered:
                vec = item.get("embedding")
                if not isinstance(vec, list) or not vec:
                    raise NyxMemoryError("Embedding item missing non-empty vector.")
                vectors.append([float(v) for v in vec])
            return vectors
        except NyxMemoryError:
            raise
        except Exception as exc:
            raise NyxMemoryError(f"Embedding request failed: {exc}") from exc


@dataclass(frozen=True)
class _SearchableDoc:
    doc_id: str
    kind: MemoryDocumentKind
    source: RetrievalSource
    title: str
    path: str
    project_slug: str | None
    status: str
    trigger: str
    rule: str
    tags: tuple[str, ...]
    citation: str
    body: str
    content_hash: str


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _compact_snippet(text: str, *, max_len: int = 240) -> str:
    clean = " ".join(line.strip() for line in redact_secrets(text).splitlines() if line.strip())
    if len(clean) > max_len:
        return clean[: max_len - 3].rstrip() + "..."
    return clean


def _centered_window(text: str, start: int, end: int, *, max_len: int = 240) -> str:
    sanitized = redact_secrets(text)
    if len(sanitized) <= max_len:
        return " ".join(line.strip() for line in sanitized.splitlines() if line.strip())
    half = max(20, (max_len - (end - start)) // 2)
    lo = max(0, start - half)
    hi = min(len(sanitized), max(end + half, lo + max_len))
    window = " ".join(
        line.strip() for line in sanitized[lo:hi].splitlines() if line.strip()
    )
    prefix = "..." if lo > 0 else ""
    suffix = "..." if hi < len(sanitized) else ""
    out = f"{prefix}{window}{suffix}"
    if len(out) > max_len:
        return out[: max_len - 3].rstrip() + "..."
    return out


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _collect_memory_searchable_docs(
    vault: NyxVault,
    *,
    allowed_kinds: frozenset[str] | None,
    project_slug: str | None,
    include_global: bool,
    global_only: bool,
    include_retired: bool,
    excluded_project_slugs: frozenset[str] = frozenset(),
) -> list[_SearchableDoc]:
    raw_docs, _ = _collect_vault_documents(vault)
    out: list[_SearchableDoc] = []
    for doc in raw_docs:
        if not _passes_filters(
            kind=doc.kind,
            status=doc.status,
            doc_project_slug=doc.project_slug,
            allowed_kinds=allowed_kinds,
            target_project_slug=project_slug,
            include_global=include_global,
            include_retired=include_retired,
            global_only=global_only,
            excluded_project_slugs=excluded_project_slugs,
        ):
            continue
        bounded_body = doc.body[:_MAX_SCAN_TEXT_CHARS]
        out.append(
            _SearchableDoc(
                doc_id=doc.doc_id,
                kind=doc.kind,
                source="memory",
                title=doc.title,
                path=doc.path,
                project_slug=doc.project_slug,
                status=doc.status,
                trigger=doc.trigger,
                rule=doc.rule,
                tags=doc.tags,
                citation=doc.citation,
                body=bounded_body,
                content_hash=_hash_text(f"{doc.title}\n{bounded_body}"),
            )
        )
    return out


def collect_transcript_documents(
    vault: NyxVault,
    *,
    project_slug: str | None = None,
    include_global: bool = True,
    global_only: bool = False,
    max_records: int = 300,
    excluded_project_slugs: Iterable[str] | None = None,
) -> list[_SearchableDoc]:
    """Read raw conversation & decision records from Olympus SQLite DBs strictly read-only."""
    vault._assert_no_symlinks(vault.context_dir)
    normalized_slug: str | None = None
    if project_slug is not None and project_slug.strip():
        try:
            normalized_slug = validate_project_slug(project_slug)
        except ProvisioningValidationError as exc:
            raise NyxMemoryError(str(exc)) from exc
    normalized_excluded = _normalize_excluded_project_slugs(
        excluded_project_slugs,
        target_project_slug=normalized_slug,
    )

    global_db = vault.olympus_home / "global.db"
    if global_db.is_symlink() or not global_db.is_file():
        return []

    docs: list[_SearchableDoc] = []
    project_slug_by_id: dict[str, str] = {}
    project_id_by_slug: dict[str, str] = {}
    project_dbs: list[tuple[str, Path]] = []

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
                project_id_by_slug[slug] = pid
                if str(row["status"]) != "active" or not row["state_dir"]:
                    continue
                if global_only:
                    continue
                if normalized_slug is not None and slug != normalized_slug:
                    continue
                state_dir = Path(str(row["state_dir"])).expanduser()
                db_candidate = state_dir / "olympus.db"
                if (
                    not state_dir.is_symlink()
                    and not db_candidate.is_symlink()
                    and db_candidate.is_file()
                ):
                    project_dbs.append((slug, db_candidate))

        # Allocate balanced budgets across global.db vs active project olympus.db files
        # so global chatter never starves project hermes_messages/approvals.
        effective_max = max(12, max_records)
        if project_dbs:
            project_budget = max(4, effective_max // 2)
            global_budget = max(4, effective_max - project_budget)
        else:
            project_budget = 0
            global_budget = effective_max

        zeus_limit = max(2, global_budget // 2) if include_global else 0
        rem_global = max(2, global_budget - zeus_limit)
        esc_limit = max(1, (rem_global + 1) // 2)
        del_limit = max(1, rem_global - esc_limit)

        # Build SQL WHERE clause for project-scoped global tables (escalations / delegations).
        target_pid: str | None = (
            project_id_by_slug.get(normalized_slug) if normalized_slug is not None else None
        )
        known_pids = sorted(project_slug_by_id.keys())
        scoped_where = ""
        scoped_params: list[object] = []
        skip_scoped_tables = False
        if global_only:
            scoped_where = "WHERE project_id IS NULL"
        elif normalized_slug is not None:
            if target_pid is not None and include_global:
                scoped_where = "WHERE (project_id = ? OR project_id IS NULL)"
                scoped_params = [target_pid]
            elif target_pid is not None:
                scoped_where = "WHERE project_id = ?"
                scoped_params = [target_pid]
            elif include_global:
                scoped_where = "WHERE project_id IS NULL"
            else:
                skip_scoped_tables = True
        elif known_pids:
            # Exclude orphan non-null project_ids directly in SQL (fail-closed).
            placeholders = ", ".join("?" for _ in known_pids)
            if include_global:
                scoped_where = f"WHERE (project_id IS NULL OR project_id IN ({placeholders}))"
            else:
                scoped_where = f"WHERE project_id IN ({placeholders})"
            scoped_params = list(known_pids)
        elif include_global:
            scoped_where = "WHERE project_id IS NULL"
        else:
            skip_scoped_tables = True

        # 1. Global zeus_messages (global scope)
        if include_global and zeus_limit > 0 and _table_exists(conn, "zeus_messages"):
            rows = conn.execute(
                """
                SELECT message_id, role, content, created_at
                FROM zeus_messages
                ORDER BY created_at DESC, seq DESC
                LIMIT ?
                """,
                (zeus_limit,),
            ).fetchall()
            for row in rows:
                content = redact_secrets(str(row["content"] or "")).strip()
                if not content:
                    continue
                msg_id = str(row["message_id"])
                role = str(row["role"] or "user")
                created = str(row["created_at"] or "")[:10]
                citation = f"user_message:{msg_id}" if role == "user" else f"zeus_msg-{msg_id}"
                title = f"Zeus {role} message ({created or 'recent'})"
                bounded = content[:_MAX_SCAN_TEXT_CHARS]
                docs.append(
                    _SearchableDoc(
                        doc_id=f"transcript:zeus_msg:{msg_id}",
                        kind="transcript",
                        source="transcripts",
                        title=title,
                        path=str(global_db),
                        project_slug=None,
                        status="active",
                        trigger="",
                        rule="",
                        tags=("zeus", role),
                        citation=citation,
                        body=bounded,
                        content_hash=_hash_text(f"{title}\n{bounded}"),
                    )
                )

        # 2. Global escalations (SQL WHERE pushdown + fail-closed on orphan project_id)
        if not skip_scoped_tables and _table_exists(conn, "escalations"):
            rows = conn.execute(
                f"""
                SELECT
                    escalation_id, project_id, category, status,
                    question_summary, ruling_payload_json, profile_rule_suggestion, updated_at
                FROM escalations
                {scoped_where}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                [*scoped_params, esc_limit],
            ).fetchall()
            for row in rows:
                esc_pid = str(row["project_id"]) if row["project_id"] is not None else None
                esc_slug: str | None = None
                if esc_pid is not None:
                    esc_slug = project_slug_by_id.get(esc_pid)
                    if esc_slug is None:
                        continue  # Fail-closed: never downgrade orphan project_id to global
                if global_only and esc_slug is not None:
                    continue
                if normalized_slug is not None:
                    if esc_slug is not None and esc_slug != normalized_slug:
                        continue
                    if esc_slug is None and not include_global:
                        continue
                esc_id = str(row["escalation_id"])
                q_text = str(row["question_summary"] or "").strip()
                ruling_msg = ""
                try:
                    payload = json.loads(str(row["ruling_payload_json"] or "{}"))
                    if isinstance(payload, dict):
                        ruling_msg = str(payload.get("ruling_message") or "").strip()
                except json.JSONDecodeError:
                    ruling_msg = ""
                suggestion = str(row["profile_rule_suggestion"] or "").strip()
                parts = [p for p in (q_text, ruling_msg, suggestion) if p]
                if not parts:
                    continue
                title = f"Escalation {esc_id} ({row['category']}/{row['status']})"
                combined = redact_secrets(" | ".join(parts))[:_MAX_SCAN_TEXT_CHARS]
                docs.append(
                    _SearchableDoc(
                        doc_id=f"transcript:escalation:{esc_id}",
                        kind="transcript",
                        source="transcripts",
                        title=title,
                        path=str(global_db),
                        project_slug=esc_slug,
                        status="active",
                        trigger="",
                        rule="",
                        tags=("escalation", str(row["category"] or "")),
                        citation=f"escalation:{esc_id}",
                        body=combined,
                        content_hash=_hash_text(f"{title}\n{combined}"),
                    )
                )

        # 3. Global delegations (SQL WHERE pushdown + fail-closed on orphan project_id)
        if not skip_scoped_tables and _table_exists(conn, "delegations"):
            rows = conn.execute(
                f"""
                SELECT delegation_id, project_id, objective, summary, updated_at
                FROM delegations
                {scoped_where}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                [*scoped_params, del_limit],
            ).fetchall()
            for row in rows:
                del_pid = str(row["project_id"]) if row["project_id"] is not None else None
                del_slug: str | None = None
                if del_pid is not None:
                    del_slug = project_slug_by_id.get(del_pid)
                    if del_slug is None:
                        continue  # Fail-closed: never downgrade orphan project_id to global
                if global_only and del_slug is not None:
                    continue
                if normalized_slug is not None:
                    if del_slug is not None and del_slug != normalized_slug:
                        continue
                    if del_slug is None and not include_global:
                        continue
                del_id = str(row["delegation_id"])
                combined = redact_secrets(
                    " | ".join(
                        p
                        for p in (
                            str(row["objective"] or "").strip(),
                            str(row["summary"] or "").strip(),
                        )
                        if p
                    )
                )[:_MAX_SCAN_TEXT_CHARS]
                if not combined:
                    continue
                title = f"Delegation {del_id}"
                docs.append(
                    _SearchableDoc(
                        doc_id=f"transcript:delegation:{del_id}",
                        kind="transcript",
                        source="transcripts",
                        title=title,
                        path=str(global_db),
                        project_slug=del_slug,
                        status="active",
                        trigger="",
                        rule="",
                        tags=("delegation",),
                        citation=f"delegation:{del_id}",
                        body=combined,
                        content_hash=_hash_text(f"{title}\n{combined}"),
                    )
                )
    except (sqlite3.Error, OSError):
        return docs
    finally:
        if conn is not None:
            conn.close()

    # 4. Scoped project olympus.db (fair per-project quota split between messages & approvals)
    if project_dbs and project_budget > 0:
        per_project = max(2, project_budget // len(project_dbs))
        msg_quota = max(1, (per_project + 1) // 2)
        app_quota = max(1, per_project - msg_quota)
        for slug, db_path in project_dbs:
            if db_path.is_symlink() or not db_path.is_file():
                continue
            pconn: sqlite3.Connection | None = None
            try:
                pconn = open_sqlite_readonly(db_path)
                if _table_exists(pconn, "hermes_messages"):
                    rows = pconn.execute(
                        """
                        SELECT message_id, role, content, created_at
                        FROM hermes_messages
                        ORDER BY created_at DESC, seq DESC
                        LIMIT ?
                        """,
                        (msg_quota,),
                    ).fetchall()
                    for row in rows:
                        content = redact_secrets(str(row["content"] or "")).strip()
                        if not content:
                            continue
                        msg_id = str(row["message_id"])
                        role = str(row["role"] or "user")
                        created = str(row["created_at"] or "")[:10]
                        title = f"Hermes[{slug}] {role} message ({created or 'recent'})"
                        bounded = content[:_MAX_SCAN_TEXT_CHARS]
                        docs.append(
                            _SearchableDoc(
                                doc_id=f"transcript:hermes_msg:{slug}:{msg_id}",
                                kind="transcript",
                                source="transcripts",
                                title=title,
                                path=str(db_path),
                                project_slug=slug,
                                status="active",
                                trigger="",
                                rule="",
                                tags=("hermes", slug, role),
                                citation=f"hermes_msg:{slug}:{msg_id}",
                                body=bounded,
                                content_hash=_hash_text(f"{title}\n{bounded}"),
                            )
                        )
                if _table_exists(pconn, "approvals"):
                    rows = pconn.execute(
                        """
                        SELECT approval_id, run_id, target, decision, reason, created_at
                        FROM approvals
                        ORDER BY created_at DESC
                        LIMIT ?
                        """,
                        (app_quota,),
                    ).fetchall()
                    for row in rows:
                        reason = redact_secrets(str(row["reason"] or "")).strip()
                        if not reason:
                            continue
                        app_id = str(row["approval_id"])
                        target = str(row["target"] or "")
                        decision = str(row["decision"] or "")
                        title = f"Approval[{slug}] {target} ({decision})"
                        combined = f"{target} {decision}: {reason}"[:_MAX_SCAN_TEXT_CHARS]
                        docs.append(
                            _SearchableDoc(
                                doc_id=f"transcript:approval:{slug}:{app_id}",
                                kind="transcript",
                                source="transcripts",
                                title=title,
                                path=str(db_path),
                                project_slug=slug,
                                status="active",
                                trigger="",
                                rule="",
                                tags=("approval", slug, decision.lower()),
                                citation=f"approval:{slug}:{app_id}",
                                body=combined,
                                content_hash=_hash_text(f"{title}\n{combined}"),
                            )
                        )
            except (sqlite3.Error, OSError):
                continue
            finally:
                if pconn is not None:
                    pconn.close()

    if normalized_excluded:
        docs = [
            d
            for d in docs
            if d.project_slug is None or d.project_slug not in normalized_excluded
        ]
    return docs


def _assert_safe_regex_ast(
    nodes: Any,
    sre_parse: Any,
    *,
    in_repeat: bool = False,
) -> None:
    """Fail-closed regex AST validator blocking ReDoS, backreferences, and unknown opcodes."""
    repeat_ops = {sre_parse.MAX_REPEAT, sre_parse.MIN_REPEAT}
    if hasattr(sre_parse, "POSSESSIVE_REPEAT"):
        repeat_ops.add(sre_parse.POSSESSIVE_REPEAT)
    forbidden_ops = {sre_parse.GROUPREF, sre_parse.GROUPREF_EXISTS}
    assert_ops = {sre_parse.ASSERT, sre_parse.ASSERT_NOT}
    atomic_op = getattr(sre_parse, "ATOMIC_GROUP", None)
    safe_leaf_ops = {
        getattr(sre_parse, name)
        for name in (
            "LITERAL",
            "NOT_LITERAL",
            "ANY",
            "ANY_ALL",
            "IN",
            "AT",
            "CATEGORY",
            "RANGE",
            "NEGATE",
            "FAILURE",
            "SUCCESS",
        )
        if hasattr(sre_parse, name)
    }

    for op, av in nodes:
        if op in forbidden_ops:
            raise NyxMemoryError("Unsafe regex rejected: backreferences are not permitted.")
        if op in assert_ops:
            raise NyxMemoryError("Unsafe regex rejected: lookahead/lookbehind assertions disabled.")
        if atomic_op is not None and op == atomic_op:
            raise NyxMemoryError("Unsafe regex rejected: atomic groups are not permitted.")
        if op in repeat_ops:
            _min_c, max_c, sub = av
            is_variable = max_c == sre_parse.MAXREPEAT or max_c > 1
            if in_repeat and is_variable:
                raise NyxMemoryError(
                    "Unsafe regex rejected: nested quantifiers risk catastrophic backtracking."
                )
            _assert_safe_regex_ast(sub, sre_parse, in_repeat=in_repeat or is_variable)
        elif op == sre_parse.SUBPATTERN:
            _assert_safe_regex_ast(av[3], sre_parse, in_repeat=in_repeat)
        elif op == sre_parse.BRANCH:
            branches = av[1]
            if in_repeat and len(branches) > 1:
                raise NyxMemoryError(
                    "Unsafe regex rejected: alternation inside a repeated group is not permitted."
                )
            for branch in branches:
                _assert_safe_regex_ast(branch, sre_parse, in_repeat=in_repeat)
        elif op not in safe_leaf_ops:
            raise NyxMemoryError(f"Unsafe regex rejected: unsupported regex construct ({op}).")


def _compile_safe_regex(pattern: str) -> re.Pattern[str]:
    """Compile a ReDoS-checked regex pattern with strict length and AST safety bounds."""
    if len(pattern) > _MAX_REGEX_LEN:
        raise NyxMemoryError(
            f"Regex query length ({len(pattern)}) exceeds max ({_MAX_REGEX_LEN} chars)."
        )
    sre_parse = importlib.import_module("re._parser")
    try:
        parsed = sre_parse.parse(pattern)
    except re.error as exc:
        raise NyxMemoryError(f"Invalid grep regex pattern: {exc}") from exc
    _assert_safe_regex_ast(parsed, sre_parse)
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise NyxMemoryError(f"Invalid grep regex pattern: {exc}") from exc


def _extract_grep_terms(query: str) -> list[str]:
    """Extract punctuation-stripped, stopword-filtered bilingual terms for non-regex grep."""
    raw_terms: list[str] = []
    for match in _GREP_ASCII_TERM_RE.finditer(query):
        cleaned_term = match.group(0).strip("._-").lower()
        if len(cleaned_term) >= 2:
            raw_terms.append(cleaned_term)
    for match in _GREP_CJK_RUN_RE.finditer(query):
        run = match.group(0)
        # Strip Chinese interrogative/function phrases before bigram slicing so
        # short queries like "怎么回滚？" do not create cross-boundary pseudo-bigrams ("么回").
        segments = [seg for seg in _ZH_STOP_PHRASE_RE.split(run) if seg]
        if not segments:
            segments = [run]
        for seg in segments:
            if len(seg) == 1:
                raw_terms.append(seg)
            else:
                for idx in range(len(seg) - 1):
                    raw_terms.append(seg[idx : idx + 2])

    filtered = [t for t in raw_terms if t not in _STOPWORDS]
    chosen = filtered if filtered else raw_terms
    seen: set[str] = set()
    ordered: list[str] = []
    for tok in chosen:
        if tok not in seen:
            seen.add(tok)
            ordered.append(tok)
    return ordered[:24]


def _grep_search_docs(
    docs: Sequence[_SearchableDoc],
    query: str,
    *,
    regex: bool,
    limit: int,
    compiled_regex: re.Pattern[str] | None = None,
) -> list[MemorySearchHit]:
    cleaned = query.strip()
    if not cleaned or not docs:
        return []

    compiled: re.Pattern[str] | None = (
        compiled_regex
        if compiled_regex is not None
        else (_compile_safe_regex(cleaned) if regex else None)
    )

    lowered_query = cleaned.lower()
    terms = [] if compiled is not None else _extract_grep_terms(cleaned)
    scored: list[MemorySearchHit] = []

    if compiled is not None:
        for doc in docs:
            haystack = f"{doc.title}\n{doc.body}"
            match = compiled.search(haystack)
            if match is None:
                continue
            scored.append(
                MemorySearchHit(
                    doc_id=doc.doc_id,
                    kind=doc.kind,
                    source=doc.source,
                    title=doc.title,
                    path=doc.path,
                    project_slug=doc.project_slug,
                    status=doc.status,
                    score=3.0,
                    snippet=_centered_window(haystack, match.start(), match.end()),
                    trigger=doc.trigger,
                    rule=doc.rule,
                    tags=list(doc.tags),
                    citation=doc.citation,
                    matched_by=["grep"],
                )
            )
        scored.sort(key=lambda h: (-h.score, h.doc_id))
        return scored[: max(1, limit)]

    # Pre-scan document frequencies for IDF-weighted multi-term grep scoring so rare symbols
    # (e.g. Promise.allSettled / 蓝绿灰度) dominate over generic terms.
    haystacks: list[tuple[_SearchableDoc, str, str]] = []
    df: Counter[str] = Counter()
    for doc in docs:
        haystack = f"{doc.title}\n{doc.body}"
        lower_hay = haystack.lower()
        haystacks.append((doc, haystack, lower_hay))
        for term in terms:
            if term in lower_hay:
                df[term] += 1

    n_docs = max(1, len(haystacks))
    min_required = (
        len(terms)
        if len(terms) <= 2
        else min(3, max(2, math.ceil(len(terms) * 0.45)))
    )

    for doc, haystack, lower_hay in haystacks:
        pos = lower_hay.find(lowered_query)
        if pos != -1:
            snippet = _centered_window(haystack, pos, pos + len(lowered_query))
            score = 3.0
        elif terms:
            best_pos: tuple[int, int] | None = None
            best_term_idf = -1.0
            idf_sum = 0.0
            matched_count = 0
            for term in terms:
                tpos = lower_hay.find(term)
                if tpos == -1:
                    continue
                matched_count += 1
                term_idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
                if "." in term or "_" in term or len(term) >= 6:
                    term_idf *= 1.25
                idf_sum += term_idf
                if term_idf > best_term_idf:
                    best_term_idf = term_idf
                    best_pos = (tpos, tpos + len(term))
            if matched_count < min_required or best_pos is None:
                continue
            snippet = _centered_window(haystack, best_pos[0], best_pos[1])
            coverage = matched_count / len(terms)
            len_norm = 1.0 / (1.0 + 0.35 * math.log1p(len(lower_hay) / 300.0))
            score = round(min(2.4, (0.35 + 0.4 * coverage + 0.22 * idf_sum) * len_norm), 4)
        else:
            continue

        scored.append(
            MemorySearchHit(
                doc_id=doc.doc_id,
                kind=doc.kind,
                source=doc.source,
                title=doc.title,
                path=doc.path,
                project_slug=doc.project_slug,
                status=doc.status,
                score=score,
                snippet=snippet,
                trigger=doc.trigger,
                rule=doc.rule,
                tags=list(doc.tags),
                citation=doc.citation,
                matched_by=["grep"],
            )
        )

    scored.sort(key=lambda h: (-h.score, h.doc_id))
    return scored[: max(1, limit)]


# ---- Path C: Optional Local SQLite Float32 Vector Search ------------------


def _pack_vector(vec: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *(float(x) for x in vec))


def _unpack_vector(blob: bytes, dim: int) -> tuple[float, ...]:
    return struct.unpack(f"<{dim}f", blob)


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for av, bv in zip(a, b, strict=True):
        dot += av * bv
        na += av * av
        nb += bv * bv
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def _ensure_vector_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nyx_vectors (
            doc_id TEXT NOT NULL,
            model TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            dim INTEGER NOT NULL,
            vec_blob BLOB NOT NULL,
            PRIMARY KEY (doc_id, model)
        )
        """
    )


def _vector_search_docs(
    vault: NyxVault,
    docs: Sequence[_SearchableDoc],
    query: str,
    *,
    embedder: EmbeddingProvider | None,
    read_only: bool,
    limit: int,
) -> list[MemorySearchHit]:
    if embedder is None or not query.strip() or not docs:
        return []

    model_name = embedder.model_name
    cached: dict[str, tuple[str, tuple[float, ...]]] = {}
    db_path = vault.index_db_path
    vault._assert_no_symlinks(db_path)

    # Load any existing cached vectors strictly read-only (zero -wal/-shm sidecars)
    if db_path.is_file():
        ro_conn: sqlite3.Connection | None = None
        try:
            ro_conn = open_sqlite_readonly(db_path, timeout=2.0)
            if _table_exists(ro_conn, "nyx_vectors"):
                rows = ro_conn.execute(
                    "SELECT doc_id, content_hash, dim, vec_blob FROM nyx_vectors WHERE model = ?",
                    (model_name,),
                ).fetchall()
                for row in rows:
                    dim = int(row["dim"])
                    blob = bytes(row["vec_blob"])
                    if dim > 0 and len(blob) == dim * 4:
                        cached[str(row["doc_id"])] = (
                            str(row["content_hash"]),
                            _unpack_vector(blob, dim),
                        )
        except (sqlite3.Error, OSError):
            cached = {}
        finally:
            if ro_conn is not None:
                ro_conn.close()

    doc_vectors: dict[str, tuple[float, ...]] = {}
    missing_docs: list[_SearchableDoc] = []
    for doc in docs:
        entry = cached.get(doc.doc_id)
        if entry is not None and entry[0] == doc.content_hash:
            doc_vectors[doc.doc_id] = entry[1]
        else:
            missing_docs.append(doc)

    # Embed query + any uncached docs in a single batch call
    batch_texts = [query.strip(), *[f"{d.title}\n{d.body[:1_500]}" for d in missing_docs]]
    try:
        embedded = embedder.embed(batch_texts)
    except NyxMemoryError:
        return []
    if len(embedded) != len(batch_texts) or not embedded[0]:
        return []

    query_vec = tuple(float(x) for x in embedded[0])
    newly_computed: list[tuple[_SearchableDoc, tuple[float, ...]]] = []
    for doc, raw_vec in zip(missing_docs, embedded[1:], strict=True):
        if raw_vec:
            tvec = tuple(float(x) for x in raw_vec)
            doc_vectors[doc.doc_id] = tvec
            newly_computed.append((doc, tvec))

    # Persist newly computed vectors into disposable local SQLite cache (when read_only=False)
    if newly_computed and not read_only:
        with vault._document_lock(db_path):
            vault._assert_no_symlinks(db_path)
            vault.index_dir.mkdir(parents=True, exist_ok=True)
            rw_conn = sqlite3.connect(str(db_path), timeout=5.0)
            try:
                rw_conn.execute("PRAGMA journal_mode=WAL;")
                _ensure_vector_table(rw_conn)
                rw_conn.executemany(
                    """
                    INSERT OR REPLACE INTO nyx_vectors (doc_id, model, content_hash, dim, vec_blob)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (d.doc_id, model_name, d.content_hash, len(v), _pack_vector(v))
                        for d, v in newly_computed
                    ],
                )
                rw_conn.commit()
            finally:
                rw_conn.close()

    scored: list[MemorySearchHit] = []
    for doc in docs:
        vec = doc_vectors.get(doc.doc_id)
        if vec is None:
            continue
        sim = _cosine_similarity(query_vec, vec)
        if sim < _VECTOR_SIMILARITY_FLOOR:
            continue
        scored.append(
            MemorySearchHit(
                doc_id=doc.doc_id,
                kind=doc.kind,
                source=doc.source,
                title=doc.title,
                path=doc.path,
                project_slug=doc.project_slug,
                status=doc.status,
                score=round(sim, 4),
                snippet=(
                    f"When: {doc.trigger} -> {doc.rule}"
                    if doc.kind == "lesson" and doc.trigger and doc.rule
                    else _compact_snippet(doc.body)
                ),
                trigger=doc.trigger,
                rule=doc.rule,
                tags=list(doc.tags),
                citation=doc.citation,
                matched_by=["vector"],
            )
        )

    scored.sort(key=lambda h: (-h.score, h.doc_id))
    return scored[: max(1, limit)]


# ---- Path A for Transcripts (in-memory BM25 over CJK/English tokens) ------


def _bm25_search_transcripts(
    transcript_docs: Sequence[_SearchableDoc],
    query: str,
    *,
    project_slug: str | None,
    include_global: bool,
    global_only: bool,
    limit: int,
    excluded_project_slugs: frozenset[str] = frozenset(),
) -> list[MemorySearchHit]:
    if not transcript_docs or not query.strip():
        return []
    indexed = [
        _IndexedDoc(
            doc_id=d.doc_id,
            kind=d.kind,
            title=d.title,
            path=d.path,
            project_slug=d.project_slug,
            status=d.status,
            trigger=d.trigger,
            rule=d.rule,
            tags=d.tags,
            citation=d.citation,
            body=d.body,
            search_terms=" ".join(tokenize_for_index(f"{d.title}\n{d.body}")),
        )
        for d in transcript_docs
    ]
    hits = _lexical_search(
        indexed,
        query,
        allowed_kinds=frozenset({"transcript"}),
        target_project_slug=project_slug,
        include_global=include_global,
        include_retired=False,
        limit=limit,
        global_only=global_only,
        excluded_project_slugs=excluded_project_slugs,
    )
    return [
        h.model_copy(update={"source": "transcripts", "matched_by": ["fts5"]}) for h in hits
    ]


# ---- Disposable SQLite FTS5 Transcript Cache ------------------------------


def _stat_file_token(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        return "missing"
    try:
        st = path.stat()
    except OSError:
        return "unreadable"
    return f"{st.st_size}:{st.st_mtime_ns}"


def _compute_transcript_fingerprint(vault: NyxVault) -> str:
    """Compute a read-only staleness fingerprint over global.db + active project DBs."""
    global_db = vault.olympus_home / "global.db"
    if global_db.is_symlink() or not global_db.is_file():
        return ""
    parts: list[str] = [
        f"v:{_TRANSCRIPT_INDEX_SCHEMA_VERSION}",
        f"global:{_stat_file_token(global_db)}",
        f"global_wal:{_stat_file_token(Path(f'{global_db}-wal'))}",
    ]
    conn: sqlite3.Connection | None = None
    try:
        conn = open_sqlite_readonly(global_db)
        if _table_exists(conn, "projects"):
            rows = conn.execute(
                "SELECT project_id, slug, state_dir, status FROM projects ORDER BY slug ASC"
            ).fetchall()
            for row in rows:
                slug = str(row["slug"])
                status = str(row["status"])
                state_dir_raw = str(row["state_dir"] or "")
                parts.append(f"p:{slug}:{status}:{state_dir_raw}")
                if status == "active" and state_dir_raw:
                    state_dir = Path(state_dir_raw).expanduser()
                    proj_db = state_dir / "olympus.db"
                    if not state_dir.is_symlink():
                        parts.append(f"pdb:{slug}:{_stat_file_token(proj_db)}")
                        parts.append(
                            f"pwal:{slug}:{_stat_file_token(Path(f'{proj_db}-wal'))}"
                        )
    except (sqlite3.Error, OSError):
        pass
    finally:
        if conn is not None:
            conn.close()
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _transcript_scope_where(
    *,
    project_slug: str | None,
    include_global: bool,
    global_only: bool,
    excluded_project_slugs: frozenset[str] = frozenset(),
) -> tuple[str, list[object]] | None:
    """Return SQL (clause, params) for transcript project_slug/global/archived isolation."""
    if global_only:
        return "d.project_slug IS NULL", []
    clauses: list[str] = []
    params: list[object] = []
    if project_slug is not None:
        if include_global:
            clauses.append("(d.project_slug = ? OR d.project_slug IS NULL)")
        else:
            clauses.append("d.project_slug = ?")
        params.append(project_slug)
    elif not include_global:
        clauses.append("d.project_slug IS NOT NULL")

    effective_excluded = sorted(
        slug
        for slug in excluded_project_slugs
        if project_slug is None or slug != project_slug
    )
    if effective_excluded:
        placeholders = ", ".join("?" for _ in effective_excluded)
        clauses.append(
            f"(d.project_slug IS NULL OR d.project_slug NOT IN ({placeholders}))"
        )
        params.extend(effective_excluded)

    if not clauses:
        return "1 = 1", []
    return " AND ".join(clauses), params


class _TranscriptIndex:
    """Disposable local SQLite FTS5 cache over raw transcripts (never mutates source DBs)."""

    def __init__(self, vault: NyxVault) -> None:
        self.vault = vault
        self.db_path = vault.index_dir / "nyx_transcripts_fts.sqlite"

    def _check_symlinks(self) -> None:
        self.vault._assert_no_symlinks(self.vault.context_dir)
        self.vault._assert_no_symlinks(self.vault.index_dir)
        if self.db_path.is_symlink():
            raise NyxMemoryError(f"Symlink transcript index path is not allowed: {self.db_path}")

    def _is_fresh(self, fingerprint: str) -> bool:
        if not self.db_path.is_file():
            return False
        conn: sqlite3.Connection | None = None
        try:
            conn = open_sqlite_readonly(self.db_path)
            rows = conn.execute("SELECT key, value FROM nyx_tr_meta").fetchall()
            meta = {str(r["key"]): str(r["value"]) for r in rows}
            return (
                meta.get("schema_version") == _TRANSCRIPT_INDEX_SCHEMA_VERSION
                and meta.get("backend") == "fts5"
                and meta.get("fingerprint") == fingerprint
            )
        except sqlite3.Error:
            return False
        finally:
            if conn is not None:
                conn.close()

    def ensure_fresh(self, *, read_only: bool) -> bool:
        """Ensure disposable transcript FTS5 cache is fresh; never writes on read_only=True."""
        self._check_symlinks()
        fingerprint = _compute_transcript_fingerprint(self.vault)
        if not fingerprint:
            return False
        if self._is_fresh(fingerprint):
            return True
        if read_only:
            return False
        return self._rebuild(fingerprint)

    def _rebuild(self, fingerprint: str) -> bool:
        del fingerprint
        self.vault.index_dir.mkdir(parents=True, exist_ok=True)
        with self.vault._document_lock(self.db_path):
            self._check_symlinks()
            live_fp = _compute_transcript_fingerprint(self.vault)
            if not live_fp:
                return False
            if self._is_fresh(live_fp):
                return True

            docs = collect_transcript_documents(
                self.vault,
                project_slug=None,
                include_global=True,
                global_only=False,
                max_records=_TRANSCRIPT_INDEX_MAX_RECORDS,
            )
            tmp_path = (
                self.vault.index_dir
                / f".nyx_transcripts_fts.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            )
            conn: sqlite3.Connection | None = None
            try:
                conn = sqlite3.connect(tmp_path, timeout=5.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode = DELETE")
                conn.execute("PRAGMA synchronous = NORMAL")
                conn.execute(
                    "CREATE TABLE nyx_tr_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
                conn.execute(
                    """
                    CREATE TABLE nyx_tr_docs (
                        doc_id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        path TEXT NOT NULL,
                        project_slug TEXT,
                        tags_csv TEXT NOT NULL,
                        citation TEXT NOT NULL,
                        body TEXT NOT NULL,
                        snippet TEXT NOT NULL,
                        content_hash TEXT NOT NULL
                    )
                    """
                )
                try:
                    conn.execute(
                        """
                        CREATE VIRTUAL TABLE nyx_tr_fts USING fts5(
                            doc_id UNINDEXED,
                            search_terms,
                            tokenize='unicode61'
                        )
                        """
                    )
                except sqlite3.OperationalError:
                    return False

                doc_rows = []
                fts_rows = []
                for doc in docs:
                    terms = " ".join(tokenize_for_index(f"{doc.title}\n{doc.body}"))
                    doc_rows.append(
                        (
                            doc.doc_id,
                            doc.title,
                            doc.path,
                            doc.project_slug,
                            ",".join(doc.tags),
                            doc.citation,
                            doc.body,
                            _compact_snippet(doc.body),
                            doc.content_hash,
                        )
                    )
                    fts_rows.append((doc.doc_id, terms))

                conn.executemany(
                    """
                    INSERT INTO nyx_tr_docs (
                        doc_id, title, path, project_slug, tags_csv,
                        citation, body, snippet, content_hash
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    doc_rows,
                )
                conn.executemany(
                    "INSERT INTO nyx_tr_fts (doc_id, search_terms) VALUES (?, ?)",
                    fts_rows,
                )
                conn.executemany(
                    "INSERT INTO nyx_tr_meta (key, value) VALUES (?, ?)",
                    [
                        ("schema_version", _TRANSCRIPT_INDEX_SCHEMA_VERSION),
                        ("backend", "fts5"),
                        ("fingerprint", live_fp),
                        ("indexed_docs", str(len(docs))),
                    ],
                )
                conn.commit()
                conn.close()
                conn = None
                os.replace(tmp_path, self.db_path)
                return True
            except (sqlite3.Error, OSError):
                return False
            finally:
                if conn is not None:
                    conn.close()
                if tmp_path.exists() and not tmp_path.is_symlink():
                    with suppress(OSError):
                        tmp_path.unlink()

    def search_fts5(
        self,
        query: str,
        *,
        project_slug: str | None,
        include_global: bool,
        global_only: bool,
        limit: int,
        excluded_project_slugs: frozenset[str] = frozenset(),
    ) -> list[MemorySearchHit]:
        query_tokens = _unique_query_tokens(query)
        if not query_tokens or not self.db_path.is_file():
            return []
        scope = _transcript_scope_where(
            project_slug=project_slug,
            include_global=include_global,
            global_only=global_only,
            excluded_project_slugs=excluded_project_slugs,
        )
        if scope is None:
            return []
        scope_sql, scope_params = scope
        fts_expr = " OR ".join(f'"{tok}"' for tok in query_tokens)
        sql = (
            "SELECT "
            "d.doc_id, d.title, d.path, d.project_slug, d.tags_csv, d.citation, d.snippet, "
            "bm25(nyx_tr_fts) AS rank_score "
            "FROM nyx_tr_fts "
            "JOIN nyx_tr_docs d ON d.doc_id = nyx_tr_fts.doc_id "
            f"WHERE nyx_tr_fts MATCH ? AND {scope_sql} "
            "ORDER BY rank_score ASC "
            "LIMIT ?"
        )
        params: list[object] = [fts_expr, *scope_params, max(20, limit * 3)]
        conn: sqlite3.Connection | None = None
        try:
            conn = open_sqlite_readonly(self.db_path)
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []
        finally:
            if conn is not None:
                conn.close()

        hits: list[MemorySearchHit] = []
        for row in rows:
            raw_bm25 = float(row["rank_score"])
            score = max(0.01, -raw_bm25) if raw_bm25 < 0 else 1.0 / (1.0 + raw_bm25)
            proj_slug = str(row["project_slug"]) if row["project_slug"] is not None else None
            if project_slug is not None and proj_slug == project_slug:
                score += 0.35
            tags = [t for t in str(row["tags_csv"] or "").split(",") if t]
            hits.append(
                MemorySearchHit(
                    doc_id=str(row["doc_id"]),
                    kind="transcript",
                    source="transcripts",
                    title=str(row["title"]),
                    path=str(row["path"]),
                    project_slug=proj_slug,
                    status="active",
                    score=round(score, 4),
                    snippet=str(row["snippet"]),
                    tags=tags,
                    citation=str(row["citation"]),
                    matched_by=["fts5"],
                )
            )
        hits.sort(key=lambda h: (-h.score, h.doc_id))
        return hits[: max(1, limit)]

    def fetch_candidates(
        self,
        query: str,
        *,
        regex: bool,
        project_slug: str | None,
        include_global: bool,
        global_only: bool,
        limit: int = 240,
        include_recent_for_vector: bool = False,
        excluded_project_slugs: frozenset[str] = frozenset(),
    ) -> list[_SearchableDoc]:
        """Fetch scoped transcript documents from the disposable SQLite cache strictly read-only."""
        if not self.db_path.is_file():
            return []
        scope = _transcript_scope_where(
            project_slug=project_slug,
            include_global=include_global,
            global_only=global_only,
            excluded_project_slugs=excluded_project_slugs,
        )
        if scope is None:
            return []
        scope_sql, scope_params = scope

        def _row_to_doc(row: sqlite3.Row) -> _SearchableDoc:
            proj_slug = str(row["project_slug"]) if row["project_slug"] is not None else None
            tags = tuple(t for t in str(row["tags_csv"] or "").split(",") if t)
            return _SearchableDoc(
                doc_id=str(row["doc_id"]),
                kind="transcript",
                source="transcripts",
                title=str(row["title"]),
                path=str(row["path"]),
                project_slug=proj_slug,
                status="active",
                trigger="",
                rule="",
                tags=tags,
                citation=str(row["citation"]),
                body=str(row["body"]),
                content_hash=str(row["content_hash"]),
            )

        conn: sqlite3.Connection | None = None
        seen_ids: set[str] = set()
        docs: list[_SearchableDoc] = []

        def _append_balanced_rows(
            active_conn: sqlite3.Connection,
            extra_where: str,
            extra_params: list[object],
            quota: int,
        ) -> None:
            """Query scoped rows with balanced project vs global quotas so global chatter never
            starves project-scoped transcripts (hermes_messages / approvals / escalations)."""
            if quota <= 0:
                return
            where_suffix = f" AND ({extra_where})" if extra_where else ""
            base_select = (
                "SELECT doc_id, title, path, project_slug, tags_csv, citation, "
                "body, content_hash FROM nyx_tr_docs d WHERE "
            )

            def _pull_bucket(b_sql: str, b_params: list[object], b_quota: int) -> int:
                if b_quota <= 0:
                    return 0
                fetch_cap = b_quota + len(seen_ids)
                added = 0
                for row in active_conn.execute(
                    f"{base_select}{b_sql}{where_suffix} ORDER BY d.rowid ASC LIMIT ?",
                    [*b_params, *extra_params, fetch_cap],
                ).fetchall():
                    doc_id = str(row["doc_id"])
                    if doc_id in seen_ids:
                        continue
                    seen_ids.add(doc_id)
                    docs.append(_row_to_doc(row))
                    added += 1
                    if added >= b_quota:
                        break
                return added

            if project_slug is not None and include_global and not global_only:
                proj_quota = max(1, (quota + 1) // 2)
                proj_added = _pull_bucket("d.project_slug = ?", [project_slug], proj_quota)
                glob_quota = max(0, quota - proj_added)
                glob_added = _pull_bucket("d.project_slug IS NULL", [], glob_quota)
                leftover = quota - proj_added - glob_added
                if leftover > 0:
                    _pull_bucket("d.project_slug = ?", [project_slug], leftover)
            else:
                _pull_bucket(scope_sql, list(scope_params), quota)

        try:
            conn = open_sqlite_readonly(self.db_path)
            if regex:
                sql = (
                    "SELECT doc_id, title, path, project_slug, tags_csv, citation, "
                    f"body, content_hash FROM nyx_tr_docs d WHERE {scope_sql} LIMIT ?"
                )
                for row in conn.execute(
                    sql, [*scope_params, _TRANSCRIPT_INDEX_MAX_RECORDS]
                ).fetchall():
                    docs.append(_row_to_doc(row))
                return docs

            # 1. Exact substring candidates via SQL INSTR (balanced project/global quotas)
            lowered = query.strip().lower()
            if lowered:
                _append_balanced_rows(
                    conn,
                    "INSTR(lower(d.body), ?) > 0 OR INSTR(lower(d.title), ?) > 0",
                    [lowered, lowered],
                    max(40, limit // 2),
                )

            # 2. Top FTS5 candidates for fast multi-term grep / vector scoring over full history
            query_tokens = _unique_query_tokens(query)
            if query_tokens:
                fts_expr = " OR ".join(f'"{tok}"' for tok in query_tokens)
                fts_sql = (
                    "SELECT d.doc_id, d.title, d.path, d.project_slug, d.tags_csv, "
                    "d.citation, d.body, d.content_hash "
                    "FROM nyx_tr_fts "
                    "JOIN nyx_tr_docs d ON d.doc_id = nyx_tr_fts.doc_id "
                    f"WHERE nyx_tr_fts MATCH ? AND {scope_sql} "
                    "ORDER BY bm25(nyx_tr_fts) ASC LIMIT ?"
                )
                for row in conn.execute(
                    fts_sql, [fts_expr, *scope_params, max(60, limit)]
                ).fetchall():
                    doc_id = str(row["doc_id"])
                    if doc_id not in seen_ids:
                        seen_ids.add(doc_id)
                        docs.append(_row_to_doc(row))

            # 3. When semantic vector search is active, also include balanced recent scoped docs
            # so zero-lexical-overlap semantic queries match both project and global transcripts.
            if include_recent_for_vector and len(docs) < limit:
                _append_balanced_rows(conn, "", [], max(1, limit - len(docs)))
        except sqlite3.Error:
            return docs
        finally:
            if conn is not None:
                conn.close()
        return docs


# ---- Deterministic 3-Way Hybrid RRF Fusion --------------------------------


def _doc_snippet_from_corpus(doc: HybridCorpusDoc) -> str:
    if doc.kind == "lesson" and (doc.trigger or doc.rule):
        if doc.trigger and doc.rule:
            return _compact_snippet(f"When: {doc.trigger} -> {doc.rule}")
        return _compact_snippet(doc.rule or doc.trigger)
    return _compact_snippet(doc.body or doc.title)


def _resolve_memory_doc_lifecycle_map(
    vault: NyxVault,
    *,
    memory_docs: Sequence[_SearchableDoc],
    corpus_docs: Sequence[HybridCorpusDoc],
    stale_after_days: int,
    now: datetime | None,
) -> dict[str, LifecycleStatus]:
    lifecycle_records = load_lifecycle_stats(vault.index_dir / DEFAULT_LIFECYCLE_FILENAME)
    status_map: dict[str, LifecycleStatus] = {}

    for doc in corpus_docs:
        rec = lifecycle_records.get(doc.doc_id) or lifecycle_records.get(doc.entry_id)
        resolved, _source, _unused = resolve_entry_lifecycle(
            fm_status=doc.fm_status,
            superseded_by=doc.superseded_by,
            deprecated_reason=doc.deprecated_reason,
            updated_at=doc.updated_at,
            mtime_epoch=doc.mtime_epoch,
            record=rec,
            stale_after_days=stale_after_days,
            now=now,
        )
        status_map[doc.doc_id] = resolved
        status_map[doc.entry_id] = resolved

    for sdoc in memory_docs:
        if sdoc.doc_id in status_map:
            continue
        entry_id = sdoc.doc_id.split(":", 1)[1] if ":" in sdoc.doc_id else sdoc.doc_id
        rec = lifecycle_records.get(sdoc.doc_id) or lifecycle_records.get(entry_id)
        fm_status = ""
        superseded_by = ""
        deprecated_reason = ""
        updated_at = ""
        mtime_epoch = 0.0
        doc_path = Path(sdoc.path)
        if doc_path.is_file() and not doc_path.is_symlink():
            try:
                st = doc_path.stat()
                mtime_epoch = float(st.st_mtime)
                fm_raw, _ = strip_frontmatter(
                    doc_path.read_text(encoding="utf-8", errors="replace")[:2048]
                )
                fm = parse_frontmatter_lifecycle(fm_raw)
                fm_status = fm["status"]
                superseded_by = fm["superseded_by"]
                deprecated_reason = fm["deprecated_reason"]
                updated_at = fm["updated_at"]
            except OSError:
                pass
        if not fm_status and sdoc.status in ("active", "stale", "archived", "retired"):
            fm_status = sdoc.status
        resolved, _source, _unused = resolve_entry_lifecycle(
            fm_status=fm_status,
            superseded_by=superseded_by,
            deprecated_reason=deprecated_reason,
            updated_at=updated_at,
            mtime_epoch=mtime_epoch,
            record=rec,
            stale_after_days=stale_after_days,
            now=now,
        )
        status_map[sdoc.doc_id] = resolved
        status_map[entry_id] = resolved

    return status_map


def hybrid_search(
    vault: NyxVault,
    query: str,
    *,
    sources: tuple[RetrievalSource, ...] = ("memory",),
    modes: tuple[RetrievalMode, ...] | None = None,
    kinds: tuple[MemoryDocumentKind, ...] | None = None,
    project_slug: str | None = None,
    include_global: bool = True,
    global_only: bool = False,
    include_retired: bool = False,
    regex: bool = False,
    limit: int = 8,
    read_only: bool = False,
    excluded_project_slugs: Iterable[str] | None = None,
    embedder: EmbeddingProvider | None = None,
    index: NyxIndex | None = None,
    bge_socket_path: str | Path | None = None,
    bge_hot_timeout_s: float = 0.25,
    stale_decay: float = DEFAULT_STALE_DECAY,
    stale_after_days: int = DEFAULT_STALE_AFTER_DAYS,
    min_rrf_score: float = 0.0,
    vector_solo_min_score: float = DEFAULT_VECTOR_SOLO_MIN_SCORE,
    mmr_lambda: float = DEFAULT_MMR_LAMBDA,
    mmr_dup_threshold: float = DEFAULT_MMR_DUP_THRESHOLD,
    use_mmr: bool | None = None,
    now: datetime | None = None,
) -> list[MemorySearchHit]:
    """Run hybrid retrieval (FTS5 + grep + vector + signature + CJK BM25 + BGE UDS) via RRF."""
    cleaned = query.strip()
    effective_modes: tuple[RetrievalMode, ...] = (
        DEFAULT_HYBRID_MODES if modes is None else modes
    )
    if not cleaned or not sources or not effective_modes:
        return []

    # Fail-closed regex AST validation upfront even if the vault is currently empty.
    compiled_regex: re.Pattern[str] | None = (
        _compile_safe_regex(cleaned) if (regex and "grep" in effective_modes) else None
    )

    normalized_slug: str | None = None
    if project_slug is not None and project_slug.strip():
        try:
            normalized_slug = validate_project_slug(project_slug)
        except ProvisioningValidationError as exc:
            raise NyxMemoryError(str(exc)) from exc

    normalized_excluded = _normalize_excluded_project_slugs(
        excluded_project_slugs,
        target_project_slug=normalized_slug,
    )

    vault._assert_no_symlinks(vault.context_dir)
    allowed_kinds: frozenset[str] | None = frozenset(kinds) if kinds is not None else None
    per_path_limit = max(12, limit * 3)

    want_signature = "signature" in effective_modes and "memory" in sources
    want_bm25 = "bm25" in effective_modes and "memory" in sources
    want_bge_uds = "bge_uds" in effective_modes and "memory" in sources
    has_kymem_channels = want_signature or want_bm25 or want_bge_uds

    # Start pipelined BGE UDS query early so daemon latency overlaps local corpus & lexical work.
    pending_bge = None
    if want_bge_uds:
        resolved_sock = resolve_bge_socket_path(vault, explicit_socket_path=bge_socket_path)
        pending_bge = start_bge_uds_query(
            resolved_sock,
            cleaned,
            project_slug=normalized_slug,
            top_k=per_path_limit,
            timeout_s=bge_hot_timeout_s,
        )

    memory_docs: list[_SearchableDoc] = []
    corpus_docs: list[HybridCorpusDoc] = []
    lifecycle_status_by_key: dict[str, LifecycleStatus] = {}
    candidates_by_channel: dict[str, list[ChannelCandidate]] = {}

    try:
        memory_kinds: frozenset[str] | None = None
        if "memory" in sources:
            memory_kinds = (
                (allowed_kinds - {"transcript"}) & _MEMORY_VALID_KINDS
                if allowed_kinds is not None
                else _MEMORY_VALID_KINDS
            )
            if memory_kinds:
                memory_docs = _collect_memory_searchable_docs(
                    vault,
                    allowed_kinds=memory_kinds,
                    project_slug=normalized_slug,
                    include_global=include_global,
                    global_only=global_only,
                    include_retired=include_retired,
                    excluded_project_slugs=normalized_excluded,
                )
                if has_kymem_channels:
                    corpus_docs = load_hybrid_corpus(
                        vault,
                        allowed_kinds=memory_kinds,
                        project_slug=normalized_slug,
                        include_global=include_global,
                        global_only=global_only,
                        excluded_project_slugs=normalized_excluded,
                        read_only=read_only,
                        use_cache=True,
                    )

        want_transcripts = "transcripts" in sources and (
            allowed_kinds is None or "transcript" in allowed_kinds
        )
        tr_index: _TranscriptIndex | None = None
        tr_index_ready = False
        transcript_docs: list[_SearchableDoc] = []
        if want_transcripts:
            tr_index = _TranscriptIndex(vault)
            tr_index_ready = tr_index.ensure_fresh(read_only=read_only)
            if not tr_index_ready:
                transcript_docs = collect_transcript_documents(
                    vault,
                    project_slug=normalized_slug,
                    include_global=include_global,
                    global_only=global_only,
                    excluded_project_slugs=normalized_excluded,
                )

        if not (memory_docs or corpus_docs or transcript_docs or tr_index_ready):
            return []

        if memory_docs or corpus_docs:
            lifecycle_status_by_key = _resolve_memory_doc_lifecycle_map(
                vault,
                memory_docs=memory_docs,
                corpus_docs=corpus_docs,
                stale_after_days=stale_after_days,
                now=now,
            )

        searchable_corpus = (
            corpus_docs
            if include_retired
            else [
                doc
                for doc in corpus_docs
                if lifecycle_status_by_key.get(doc.doc_id, "active") != "archived"
            ]
        )
        corpus_by_id = {doc.doc_id: doc for doc in searchable_corpus}
        corpus_by_entry_id = {doc.entry_id: doc for doc in searchable_corpus}

        # Channel 1: Verbatim Signatures + Exact IDs
        if want_signature and searchable_corpus:
            sig_hits = search_signatures(cleaned, searchable_corpus, limit=per_path_limit)
            if sig_hits:
                candidates_by_channel["signature"] = [
                    ChannelCandidate(
                        doc_id=doc.doc_id,
                        entry_id=doc.entry_id,
                        kind=doc.kind,
                        title=doc.title,
                        path=str(doc.path),
                        channel="signature",
                        rank=rank,
                        raw_score=sh.score,
                        citation=doc.citation,
                        project_slug=doc.project_slug,
                        high_confidence=True,
                        exact_id=sh.exact_id,
                        allow_refresh=sh.allow_refresh,
                        text_for_mmr=doc.mmr_text,
                        mmr_tokens=doc.token_set,
                        snippet=_doc_snippet_from_corpus(doc),
                        trigger=doc.trigger,
                        rule=doc.rule,
                        tags=doc.tags,
                        source="memory",
                        status=lifecycle_status_by_key.get(doc.doc_id, "active"),
                    )
                    for rank, sh in enumerate(sig_hits, start=1)
                    if (doc := corpus_by_id.get(sh.doc_id)) is not None
                ]

        # Channel 2: CJK 2-gram + Code Identifier BM25
        if want_bm25 and searchable_corpus:
            bm25_hits = search_bm25(
                cleaned,
                searchable_corpus,
                project_slug=normalized_slug,
                limit=per_path_limit,
                require_min_match=True,
            )
            if bm25_hits:
                candidates_by_channel["bm25"] = [
                    ChannelCandidate(
                        doc_id=doc.doc_id,
                        entry_id=doc.entry_id,
                        kind=doc.kind,
                        title=doc.title,
                        path=str(doc.path),
                        channel="bm25",
                        rank=rank,
                        raw_score=bh.score,
                        citation=doc.citation,
                        project_slug=doc.project_slug,
                        high_confidence=False,
                        exact_id=False,
                        allow_refresh=False,
                        text_for_mmr=doc.mmr_text,
                        mmr_tokens=doc.token_set,
                        snippet=_doc_snippet_from_corpus(doc),
                        trigger=doc.trigger,
                        rule=doc.rule,
                        tags=doc.tags,
                        source="memory",
                        status=lifecycle_status_by_key.get(doc.doc_id, "active"),
                    )
                    for rank, bh in enumerate(bm25_hits, start=1)
                    if (doc := corpus_by_id.get(bh.doc_id)) is not None
                ]

        # Path A: Keyword FTS5 / BM25
        if "fts5" in effective_modes:
            fts_hits: list[MemorySearchHit] = []
            if memory_docs:
                nyx_index = index or NyxIndex(vault)
                mem_kind_tuple = (
                    tuple(k for k in kinds if k != "transcript") if kinds is not None else None
                )
                if mem_kind_tuple is None or mem_kind_tuple:
                    raw_mem_hits = nyx_index.search(
                        cleaned,
                        kinds=mem_kind_tuple,
                        project_slug=normalized_slug,
                        include_global=include_global,
                        include_retired=include_retired,
                        limit=per_path_limit,
                        read_only=read_only,
                        global_only=global_only,
                        excluded_project_slugs=normalized_excluded,
                    )
                    fts_hits.extend(
                        h.model_copy(update={"source": "memory", "matched_by": ["fts5"]})
                        for h in raw_mem_hits
                    )
            if want_transcripts:
                if tr_index is not None and tr_index_ready:
                    fts_hits.extend(
                        tr_index.search_fts5(
                            cleaned,
                            project_slug=normalized_slug,
                            include_global=include_global,
                            global_only=global_only,
                            limit=per_path_limit,
                            excluded_project_slugs=normalized_excluded,
                        )
                    )
                elif transcript_docs:
                    fts_hits.extend(
                        _bm25_search_transcripts(
                            transcript_docs,
                            cleaned,
                            project_slug=normalized_slug,
                            include_global=include_global,
                            global_only=global_only,
                            limit=per_path_limit,
                            excluded_project_slugs=normalized_excluded,
                        )
                    )
            fts_hits.sort(key=lambda h: (-h.score, h.doc_id))
            if fts_hits:
                candidates_by_channel["fts5"] = [
                    _hit_to_channel_candidate(
                        h, channel="fts5", rank=rank, corpus_by_id=corpus_by_id
                    )
                    for rank, h in enumerate(fts_hits[:per_path_limit], start=1)
                ]

        # Lazily fetch scoped transcript candidates; keep regex full-scan decoupled from vector
        grep_transcript_docs: list[_SearchableDoc] = transcript_docs
        vector_transcript_docs: list[_SearchableDoc] = transcript_docs
        want_grep = "grep" in effective_modes
        want_vector = "vector" in effective_modes and embedder is not None
        if want_transcripts and tr_index is not None and tr_index_ready:
            candidate_cap = max(240, per_path_limit * 10)
            if want_grep and regex:
                grep_transcript_docs = tr_index.fetch_candidates(
                    cleaned,
                    regex=True,
                    project_slug=normalized_slug,
                    include_global=include_global,
                    global_only=global_only,
                    limit=candidate_cap,
                    excluded_project_slugs=normalized_excluded,
                )
                if want_vector:
                    vector_transcript_docs = tr_index.fetch_candidates(
                        cleaned,
                        regex=False,
                        project_slug=normalized_slug,
                        include_global=include_global,
                        global_only=global_only,
                        limit=candidate_cap,
                        include_recent_for_vector=True,
                        excluded_project_slugs=normalized_excluded,
                    )
            elif want_grep or want_vector:
                shared_candidates = tr_index.fetch_candidates(
                    cleaned,
                    regex=False,
                    project_slug=normalized_slug,
                    include_global=include_global,
                    global_only=global_only,
                    limit=candidate_cap,
                    include_recent_for_vector=want_vector,
                    excluded_project_slugs=normalized_excluded,
                )
                grep_transcript_docs = shared_candidates
                vector_transcript_docs = shared_candidates

        grep_docs = [*memory_docs, *grep_transcript_docs]
        vector_docs = [*memory_docs, *vector_transcript_docs]

        # Path B: Direct Grep / Regex
        grep_exact_ids: set[str] = set()
        if want_grep and grep_docs:
            grep_hits = _grep_search_docs(
                grep_docs,
                cleaned,
                regex=regex,
                limit=per_path_limit,
                compiled_regex=compiled_regex,
            )
            if grep_hits:
                for gh in grep_hits:
                    if gh.score >= 2.5:
                        grep_exact_ids.add(gh.doc_id)
                candidates_by_channel["grep"] = [
                    _hit_to_channel_candidate(
                        h, channel="grep", rank=rank, corpus_by_id=corpus_by_id
                    )
                    for rank, h in enumerate(grep_hits, start=1)
                ]

        # Path C: Optional Local SQLite Float32 Vector RAG
        if want_vector and embedder is not None and vector_docs:
            vec_hits = _vector_search_docs(
                vault,
                vector_docs,
                cleaned,
                embedder=embedder,
                read_only=read_only,
                limit=per_path_limit,
            )
            if vec_hits:
                candidates_by_channel["vector"] = [
                    _hit_to_channel_candidate(
                        h,
                        channel="vector",
                        rank=rank,
                        corpus_by_id=corpus_by_id,
                        high_confidence=h.score >= 0.75,
                    )
                    for rank, h in enumerate(vec_hits, start=1)
                ]
    finally:
        bge_resp, _bge_reason = finish_bge_uds_query(pending_bge)

    # Channel 3: Optional Local BGE UDS semantic hits
    if bge_resp is not None and searchable_corpus:
        raw_hits = bge_resp.get("hits", [])
        bge_cands: list[ChannelCandidate] = []
        if isinstance(raw_hits, list):
            for rank, raw_hit in enumerate(raw_hits, start=1):
                if not isinstance(raw_hit, dict):
                    continue
                raw_doc_id = str(raw_hit.get("doc_id") or raw_hit.get("key") or "").strip()
                raw_entry_id = str(raw_hit.get("entry_id") or raw_hit.get("id") or "").strip()
                doc = corpus_by_id.get(raw_doc_id) or corpus_by_entry_id.get(raw_entry_id)
                if doc is None:
                    continue
                try:
                    raw_score = float(raw_hit.get("score") or 0.0)
                except (TypeError, ValueError):
                    raw_score = 0.0
                high_conf = bool(raw_hit.get("high_confidence", False)) or raw_score >= 0.75
                bge_cands.append(
                    ChannelCandidate(
                        doc_id=doc.doc_id,
                        entry_id=doc.entry_id,
                        kind=doc.kind,
                        title=doc.title,
                        path=str(doc.path),
                        channel="bge_uds",
                        rank=rank,
                        raw_score=raw_score,
                        citation=doc.citation,
                        project_slug=doc.project_slug,
                        high_confidence=high_conf,
                        exact_id=False,
                        allow_refresh=high_conf,
                        text_for_mmr=doc.mmr_text,
                        mmr_tokens=doc.token_set,
                        snippet=_doc_snippet_from_corpus(doc),
                        trigger=doc.trigger,
                        rule=doc.rule,
                        tags=doc.tags,
                        source="memory",
                        status=lifecycle_status_by_key.get(doc.doc_id, "active"),
                    )
                )
        if bge_cands:
            candidates_by_channel["bge_uds"] = bge_cands

    if not candidates_by_channel:
        return []

    # Preserve exact-grep RRF boost when grep produced a strong phrase match.
    weights: dict[str, float] = {
        "signature": 1.6,
        "bge_uds": 1.0,
        "vector": 1.0,
        "bm25": 0.85,
        "fts5": 0.65 if has_kymem_channels else 1.0,
        "grep": 0.35,
    }
    if grep_exact_ids and "grep" in candidates_by_channel:
        exact_grep_cands = [
            c for c in candidates_by_channel["grep"] if c.doc_id in grep_exact_ids
        ]
        other_grep_cands = [
            c for c in candidates_by_channel["grep"] if c.doc_id not in grep_exact_ids
        ]
        if exact_grep_cands:
            candidates_by_channel["grep"] = other_grep_cands
            candidates_by_channel["grep_exact"] = exact_grep_cands
            weights["grep_exact"] = _GREP_EXACT_RRF_WEIGHT

    effective_vector_solo_min = (
        vector_solo_min_score
        if (has_kymem_channels or "bge_uds" in candidates_by_channel)
        else 0.0
    )

    fused_candidates = fuse_rrf(
        candidates_by_channel,
        k=int(RRF_K),
        weights=weights,
        min_score=min_rrf_score,
        vector_solo_min_raw=effective_vector_solo_min,
        lifecycle_status_by_key=lifecycle_status_by_key,
        stale_decay=stale_decay,
        include_archived=include_retired,
        project_slug=normalized_slug,
        project_boost=0.004,
    )

    should_mmr = has_kymem_channels if use_mmr is None else use_mmr
    if should_mmr:
        selected = select_mmr(
            fused_candidates,
            limit=max(1, limit),
            lambda_param=mmr_lambda,
            dup_threshold=mmr_dup_threshold,
        )
    else:
        selected = fused_candidates[: max(1, limit)]

    results: list[MemorySearchHit] = []
    for cand in selected:
        normalized_modes: list[RetrievalMode] = []
        for ch in cand.channels:
            mapped_ch: RetrievalMode = "grep" if ch == "grep_exact" else cast(RetrievalMode, ch)
            if mapped_ch not in normalized_modes:
                normalized_modes.append(mapped_ch)
        results.append(
            MemorySearchHit(
                doc_id=cand.doc_id,
                kind=cast(MemoryDocumentKind, cand.kind),
                source=cast(RetrievalSource, cand.source),
                title=cand.title,
                path=cand.path,
                project_slug=cand.project_slug,
                status=cand.status,
                score=cand.rrf_score,
                snippet=cand.snippet,
                trigger=cand.trigger,
                rule=cand.rule,
                tags=list(cand.tags),
                citation=cand.citation,
                matched_by=normalized_modes,
                lifecycle_status=cand.lifecycle_status,
                exact_id=cand.exact_id,
                high_confidence=cand.high_confidence,
                pre_decay_score=cand.pre_decay_score,
            )
        )
    return results


def _hit_to_channel_candidate(
    hit: MemorySearchHit,
    *,
    channel: str,
    rank: int,
    corpus_by_id: dict[str, HybridCorpusDoc],
    high_confidence: bool = False,
) -> ChannelCandidate:
    entry_id = hit.doc_id.split(":", 1)[1] if ":" in hit.doc_id else hit.doc_id
    corpus_doc = corpus_by_id.get(hit.doc_id)
    return ChannelCandidate(
        doc_id=hit.doc_id,
        entry_id=entry_id,
        kind=hit.kind,
        title=hit.title,
        path=hit.path,
        channel=channel,
        rank=rank,
        raw_score=hit.score,
        citation=hit.citation,
        project_slug=hit.project_slug,
        high_confidence=high_confidence,
        exact_id=False,
        allow_refresh=high_confidence,
        text_for_mmr=(
            corpus_doc.mmr_text if corpus_doc is not None else f"{hit.title} {hit.snippet}"
        ),
        mmr_tokens=corpus_doc.token_set if corpus_doc is not None else None,
        snippet=hit.snippet,
        trigger=hit.trigger,
        rule=hit.rule,
        tags=tuple(hit.tags),
        source=hit.source,
        status=hit.status,
    )


# ---- L0 / L1 / L2 Retrieval Gating ("When to Retrieve?") ------------------


def build_lessons_map_snippet(
    vault: NyxVault,
    *,
    project_slug: str | None = None,
    global_only: bool = False,
    max_entries: int = 25,
    max_chars: int = DEFAULT_LESSONS_MAP_MAX_CHARS,
    excluded_project_slugs: Iterable[str] | None = None,
) -> str:
    """L0 always-on compact index map of active lessons (titles + triggers, never full bodies)."""
    if vault.context_dir.is_symlink() or vault.lessons_dir.is_symlink():
        return ""
    if not vault.lessons_dir.is_dir() or max_chars < 1:
        return ""

    records = vault.list_lessons(
        status="active",
        project_slug=project_slug,
        include_global=True,
        global_only=global_only,
    )
    normalized_excluded = _normalize_excluded_project_slugs(
        excluded_project_slugs,
        target_project_slug=project_slug,
    )
    if normalized_excluded:
        records = [
            r
            for r in records
            if r.project_slug is None or r.project_slug not in normalized_excluded
        ]
    if not records:
        return ""

    if project_slug is not None and not global_only:
        proj_first = [r for r in records if r.project_slug == project_slug]
        global_rest = [r for r in records if r.project_slug is None]
        records = proj_first + global_rest

    lines: list[str] = []
    used = 0
    for item in records[: max(1, max_entries)]:
        scope_tag = f"project:{item.project_slug}" if item.project_slug else "global"
        trigger_brief = item.trigger[:68].rstrip()
        if len(item.trigger) > 68:
            trigger_brief += "..."
        entry = f"- `[{item.citation}]` ({scope_tag}) {item.title} — When: {trigger_brief}"
        sep = 1 if lines else 0
        if used + sep + len(entry) > max_chars:
            break
        lines.append(entry)
        used += sep + len(entry)
    return "\n".join(lines)


def has_retrospective_cue(query: str) -> bool:
    """Return True when the user explicitly asks about past history, decisions, or quotes."""
    return bool(query and _RETROSPECTIVE_CUE_RE.search(query))


def is_trivial_acknowledgement(query: str) -> bool:
    """Return True for short chit-chat/continuation turns where passive recall adds only noise."""
    cleaned = query.strip()
    if not cleaned:
        return True
    return bool(_TRIVIAL_ACK_RE.match(cleaned))


def _has_substantive_token_overlap(query: str, hit: MemorySearchHit) -> bool:
    """Require at least one non-stopword multi-char ASCII or CJK bigram overlap for FTS5 gating."""
    q_tokens = {
        tok for tok in tokenize_for_index(query) if len(tok) >= 2 and tok not in _STOPWORDS
    }
    if not q_tokens:
        return False
    doc_text = f"{hit.title}\n{hit.trigger}\n{hit.rule}\n{hit.snippet}\n{' '.join(hit.tags)}"
    d_tokens = {
        tok for tok in tokenize_for_index(doc_text) if len(tok) >= 2 and tok not in _STOPWORDS
    }
    return bool(q_tokens.intersection(d_tokens))


def build_gated_recall_bundle(
    vault: NyxVault,
    *,
    query: str = "",
    has_open_escalations: bool = False,
    project_slug: str | None = None,
    global_only: bool = False,
    max_lessons: int = 5,
    max_transcripts: int = 4,
    max_chars: int = RECALL_DEFAULT_MAX_CHARS,
    lessons_map_max_chars: int = DEFAULT_LESSONS_MAP_MAX_CHARS,
    min_rrf_score: float = 0.014,
    read_only: bool = False,
    excluded_project_slugs: Iterable[str] | None = None,
    embedder: EmbeddingProvider | None = None,
    index: NyxIndex | None = None,
) -> RecallBundle:
    """Execute L0 map + L1 deterministic pre-turn retrieval gate for Zeus/Hermes prompts."""
    vault._assert_no_symlinks(vault.context_dir)
    normalized_slug: str | None = None
    if project_slug is not None and project_slug.strip():
        try:
            normalized_slug = validate_project_slug(project_slug)
        except ProvisioningValidationError as exc:
            raise NyxMemoryError(str(exc)) from exc

    normalized_excluded = _normalize_excluded_project_slugs(
        excluded_project_slugs,
        target_project_slug=normalized_slug,
    )

    lessons_map = build_lessons_map_snippet(
        vault,
        project_slug=normalized_slug,
        global_only=global_only,
        max_chars=lessons_map_max_chars,
        excluded_project_slugs=normalized_excluded,
    )

    active_modes: tuple[RetrievalMode, ...] = (
        ("fts5", "grep", "vector") if embedder is not None else ("fts5", "grep")
    )
    cleaned_query = query.strip()
    retrospective = has_retrospective_cue(cleaned_query)

    # Gate check 1: Short-circuit trivial acks / empty turns when no escalation is pending
    if not has_open_escalations and not retrospective and is_trivial_acknowledgement(cleaned_query):
        return RecallBundle(
            query=cleaned_query,
            project_slug=normalized_slug,
            lessons_map_snippet=lessons_map,
            gate_decision=RetrievalGateDecision(
                should_retrieve=False,
                reason="skipped_low_signal",
                triggered_sources=[],
                triggered_modes=[],
                top_score=0.0,
            ),
        )

    # Gate check 2: Determine sources & run hybrid retrieval
    target_sources: tuple[RetrievalSource, ...] = (
        ("memory", "transcripts") if retrospective else ("memory",)
    )
    lesson_hits: list[MemorySearchHit] = []
    transcript_hits: list[MemorySearchHit] = []

    if cleaned_query:
        if "memory" in target_sources:
            lesson_hits = hybrid_search(
                vault,
                cleaned_query,
                sources=("memory",),
                modes=active_modes,
                kinds=("lesson",),
                project_slug=normalized_slug,
                include_global=True,
                global_only=global_only,
                include_retired=False,
                limit=max(1, max_lessons),
                read_only=read_only,
                excluded_project_slugs=normalized_excluded,
                embedder=embedder,
                index=index,
            )
        if "transcripts" in target_sources:
            transcript_hits = hybrid_search(
                vault,
                cleaned_query,
                sources=("transcripts",),
                modes=active_modes,
                kinds=("transcript",),
                project_slug=normalized_slug,
                include_global=True,
                global_only=global_only,
                limit=max(1, max_transcripts),
                read_only=read_only,
                excluded_project_slugs=normalized_excluded,
                embedder=embedder,
                index=index,
            )

    # When escalations are pending and keyword/grep returned 0 hits, fall back to top-3 recent
    if has_open_escalations and not lesson_hits:
        recent = vault.list_lessons(
            status="active",
            project_slug=normalized_slug,
            include_global=True,
            global_only=global_only,
        )
        if normalized_excluded:
            recent = [
                r
                for r in recent
                if r.project_slug is None or r.project_slug not in normalized_excluded
            ]
        for item in recent[: min(3, max(1, max_lessons))]:
            lesson_hits.append(
                MemorySearchHit(
                    doc_id=f"lesson:{item.lesson_id}",
                    kind="lesson",
                    source="memory",
                    title=item.title,
                    path=str(vault.lesson_path(item.lesson_id)),
                    project_slug=item.project_slug,
                    status=item.status,
                    score=0.015,
                    snippet=f"When: {item.trigger} -> {item.rule}",
                    trigger=item.trigger,
                    rule=item.rule,
                    tags=list(item.tags),
                    citation=item.citation,
                    matched_by=["fts5"],
                )
            )

    top_score = max(
        [h.score for h in (*lesson_hits, *transcript_hits)],
        default=0.0,
    )
    has_grep_match = any("grep" in h.matched_by for h in (*lesson_hits, *transcript_hits))
    has_strong_vector_match = False
    if (
        embedder is not None
        and not has_grep_match
        and not has_open_escalations
        and not retrospective
        and any("vector" in h.matched_by for h in lesson_hits)
    ):
        # Verify raw cosine similarity clears the higher L1 auto-trigger floor (0.60)
        # so dense embedding models' typical 0.25-0.55 background similarity doesn't auto-fire.
        top_vec_hits = _vector_search_docs(
            vault,
            _collect_memory_searchable_docs(
                vault,
                allowed_kinds=frozenset({"lesson"}),
                project_slug=normalized_slug,
                include_global=True,
                global_only=global_only,
                include_retired=False,
                excluded_project_slugs=normalized_excluded,
            ),
            cleaned_query,
            embedder=embedder,
            read_only=True,
            limit=1,
        )
        has_strong_vector_match = bool(
            top_vec_hits and top_vec_hits[0].score >= _L1_VECTOR_GATE_FLOOR
        )

    if has_open_escalations:
        should_retrieve = bool(lesson_hits or transcript_hits)
        reason: str = "open_escalations" if should_retrieve else "empty_vault"
    elif retrospective:
        should_retrieve = bool(lesson_hits or transcript_hits)
        reason = "retrospective_cue" if should_retrieve else "empty_vault"
    elif lesson_hits and (
        has_grep_match
        or has_strong_vector_match
        or (
            top_score >= min_rrf_score
            and _has_substantive_token_overlap(cleaned_query, lesson_hits[0])
        )
    ):
        should_retrieve = True
        reason = "high_relevance_hit"
    else:
        should_retrieve = False
        reason = "skipped_low_signal"

    if not should_retrieve:
        return RecallBundle(
            query=cleaned_query,
            project_slug=normalized_slug,
            lessons_map_snippet=lessons_map,
            gate_decision=RetrievalGateDecision(
                should_retrieve=False,
                reason=reason,  # type: ignore[arg-type]
                triggered_sources=[],
                triggered_modes=[],
                top_score=round(top_score, 6),
            ),
        )

    # Enforce strict max_chars on kept lesson hits
    kept_lessons: list[MemorySearchHit] = []
    used_chars = 0
    truncated = False
    for hit in lesson_hits:
        probe = RecallBundle(lessons=[*kept_lessons, hit]).rendered_lessons_markdown(
            max_chars=max_chars + 10_000
        )
        if len(probe) > max_chars:
            truncated = True
            break
        kept_lessons.append(hit)
        used_chars = len(probe)

    kept_transcripts: list[MemorySearchHit] = []
    for hit in transcript_hits:
        probe = RecallBundle(
            transcript_hits=[*kept_transcripts, hit]
        ).rendered_transcripts_markdown(max_chars=max_chars + 10_000)
        if len(probe) > max_chars:
            truncated = True
            break
        kept_transcripts.append(hit)

    return RecallBundle(
        query=cleaned_query,
        project_slug=normalized_slug,
        lessons_map_snippet=lessons_map,
        lessons=kept_lessons,
        transcript_hits=kept_transcripts,
        gate_decision=RetrievalGateDecision(
            should_retrieve=True,
            reason=reason,  # type: ignore[arg-type]
            triggered_sources=list(target_sources),
            triggered_modes=list(active_modes),
            top_score=round(top_score, 6),
        ),
        total_chars=used_chars,
        truncated=truncated,
    )


# ---- Requirements-Layer Read-Only Nyx Context for Four-Agent Align --------

_FIRST_SENTENCE_SPLIT_RE = re.compile(r"[。！？.!?](?:\s|$)")

_COUNCIL_LESSONS_HEADING = "### Project Active Lessons"
_COUNCIL_BRIEF_LESSON_LINE_RE = re.compile(r"^\s*-\s*\[(L-[A-Za-z0-9-]+)\]\s*(.*)$")
_COUNCIL_XML_LESSON_LINE_RE = re.compile(
    r"^\s*-\s*\[[^\]]*\]\s*`lesson:(L-[A-Za-z0-9-]+)`\s*(.*)$"
)
_COUNCIL_BRIEF_PRESERVE_MARKER_RE = re.compile(
    r"\[(?:override|ruling|user[_-]ruling|product[_-]redline|architecture[_-]redline)\]",
    re.IGNORECASE,
)

_WORKER_GENERIC_FILLER_TOKENS: frozenset[str] = _STOPWORDS | frozenset(
    {
        "fix",
        "add",
        "update",
        "change",
        "code",
        "file",
        "files",
        "task",
        "implement",
        "make",
        "run",
        "check",
        "test",
        "tests",
        "work",
        "use",
        "using",
        "please",
        "modify",
        "edit",
        "src",
        "lib",
        "app",
        "index",
        "main",
        "init",
        "utils",
        "common",
        "py",
        "ts",
        "tsx",
        "js",
        "md",
        "json",
        "yaml",
        "yml",
    }
)


def filter_council_rendered_brief(brief: str) -> tuple[str, list[str]]:
    """Sanitize a pre-rendered Council Nyx brief by dropping coding/toolchain lesson lines.

    Preserves explicit override/ruling/redline markers and non-coding lessons. Drops the
    ``### Project Active Lessons`` heading if every lesson line under it is filtered out.
    """
    stripped = (brief or "").strip()
    if not stripped:
        return "", []

    lines = stripped.splitlines()
    out_lines: list[str] = []
    removed_ids: list[str] = []

    in_lessons = False
    section_heading = ""
    section_lines: list[str] = []
    section_removed_any = False

    in_xml_recall = False
    xml_open_line = ""
    xml_lines: list[str] = []
    xml_removed_any = False

    def _flush_lessons_section() -> None:
        nonlocal in_lessons, section_heading, section_lines, section_removed_any
        if not in_lessons:
            return
        has_content = any(line.strip() for line in section_lines)
        if has_content or not section_removed_any:
            out_lines.append(section_heading)
            out_lines.extend(section_lines)
        in_lessons = False
        section_heading = ""
        section_lines = []
        section_removed_any = False

    def _flush_xml_section(*, close_line: str = "") -> None:
        nonlocal in_xml_recall, xml_open_line, xml_lines, xml_removed_any
        if not in_xml_recall:
            return
        has_content = any(line.strip() for line in xml_lines)
        if has_content or not xml_removed_any:
            out_lines.append(xml_open_line)
            out_lines.extend(xml_lines)
            if close_line:
                out_lines.append(close_line)
        in_xml_recall = False
        xml_open_line = ""
        xml_lines = []
        xml_removed_any = False

    for line in lines:
        stripped_line = line.strip()
        lowered_line = stripped_line.lower()

        if in_xml_recall:
            if lowered_line == "</nyx_recall_context>":
                _flush_xml_section(close_line=line)
                continue
            xml_match = _COUNCIL_XML_LESSON_LINE_RE.match(line)
            if xml_match is not None:
                lesson_id = xml_match.group(1)
                rest = xml_match.group(2)
                if _COUNCIL_PRESERVE_TEXT_RE.search(
                    rest
                ) or _COUNCIL_BRIEF_PRESERVE_MARKER_RE.search(rest):
                    xml_lines.append(line)
                elif _CODING_TOOLCHAIN_TEXT_RE.search(rest):
                    removed_ids.append(lesson_id)
                    xml_removed_any = True
                else:
                    xml_lines.append(line)
            else:
                xml_lines.append(line)
            continue

        if lowered_line.startswith("<nyx_recall_context") and stripped_line.endswith(">"):
            _flush_lessons_section()
            in_xml_recall = True
            xml_open_line = line
            xml_lines = []
            xml_removed_any = False
            continue

        if stripped_line.startswith("### "):
            _flush_lessons_section()
            if stripped_line == _COUNCIL_LESSONS_HEADING:
                in_lessons = True
                section_heading = line
                section_lines = []
                section_removed_any = False
            else:
                out_lines.append(line)
            continue

        if in_lessons:
            match = _COUNCIL_BRIEF_LESSON_LINE_RE.match(line)
            if match is not None:
                lesson_id = match.group(1)
                rest = match.group(2)
                if _COUNCIL_PRESERVE_TEXT_RE.search(
                    rest
                ) or _COUNCIL_BRIEF_PRESERVE_MARKER_RE.search(rest):
                    section_lines.append(line)
                elif _CODING_TOOLCHAIN_TEXT_RE.search(rest):
                    removed_ids.append(lesson_id)
                    section_removed_any = True
                else:
                    section_lines.append(line)
            else:
                section_lines.append(line)
        else:
            out_lines.append(line)

    _flush_lessons_section()
    _flush_xml_section()

    if not removed_ids:
        return stripped, []

    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(out_lines)).strip()
    return cleaned, removed_ids


def _one_sentence_rule(text: str, *, max_chars: int = 160) -> str:
    cleaned = " ".join(text.split()).strip()
    if not cleaned:
        return ""
    match = _FIRST_SENTENCE_SPLIT_RE.search(cleaned)
    sentence = cleaned[: match.end()].strip() if match else cleaned
    if len(sentence) <= max_chars:
        return sentence
    return sentence[: max(1, max_chars - 3)].rstrip() + "..."


def build_align_nyx_context(
    vault: NyxVault,
    *,
    project_slug: str,
    query: str = "",
    max_chars: int = ALIGN_NYX_CONTEXT_DEFAULT_MAX_CHARS,
    profile_max_chars: int = ALIGN_NYX_PROFILE_DEFAULT_MAX_CHARS,
    max_lessons: int = ALIGN_NYX_DEFAULT_MAX_LESSONS,
) -> AlignNyxContextBundle:
    """Assemble a strictly read-only, <=2,000-char Nyx requirements bundle for Four-Agent Align.

    Zero LLM calls, zero disk writes, zero transcript index rebuilds.
    Includes ONLY 3 high-signal requirements-layer sources:
      1. Current project profile (``projects/<slug>.md``, freshness-preserving read)
      2. Compact global user preferences (``profile.md``, <= ``profile_max_chars``)
      3. Current-project-only Top-``max_lessons`` active lessons (title + 1-sentence core rule)

    Explicitly EXCLUDES ``skills/``, ``handoff.md``, other projects' lessons, and raw transcripts.
    """
    if max_chars < 1:
        raise NyxMemoryError("max_chars must be >= 1.")
    if profile_max_chars < 0:
        raise NyxMemoryError("profile_max_chars must be >= 0.")
    if max_lessons < 0:
        raise NyxMemoryError("max_lessons must be >= 0.")

    vault._assert_no_symlinks(vault.context_dir)
    try:
        normalized_slug = validate_project_slug(project_slug)
    except ProvisioningValidationError as exc:
        raise NyxMemoryError(str(exc)) from exc

    truncated = False

    # 1. Current-project-only active lessons (strictly include_global=False; no other projects)
    raw_candidate_lessons = (
        vault.list_lessons(
            status="active",
            project_slug=normalized_slug,
            include_global=False,
        )
        if max_lessons > 0
        else []
    )
    candidate_lessons: list[LessonRecord] = []
    filtered_out_lesson_ids: list[str] = []
    for item in raw_candidate_lessons:
        if is_council_eligible_lesson(item):
            candidate_lessons.append(item)
        else:
            filtered_out_lesson_ids.append(item.lesson_id)
    if candidate_lessons and query.strip():
        q_tokens = {
            tok for tok in tokenize_for_index(query) if len(tok) >= 2 and tok not in _STOPWORDS
        }
        if q_tokens:
            ranked_pairs: list[tuple[int, int, LessonRecord]] = []
            for idx, item in enumerate(candidate_lessons):
                lesson_tokens = set(
                    tokenize_for_index(
                        f"{item.title}\n{item.trigger}\n{item.rule}\n{' '.join(item.tags)}"
                    )
                )
                overlap = len(q_tokens.intersection(lesson_tokens))
                ranked_pairs.append((-overlap, idx, item))
            ranked_pairs.sort(key=lambda entry: (entry[0], entry[1]))
            candidate_lessons = [entry[2] for entry in ranked_pairs]

    selected_lessons = candidate_lessons[:max_lessons]
    if len(candidate_lessons) > len(selected_lessons):
        truncated = True

    lesson_items: list[tuple[str, str]] = []
    for item in selected_lessons:
        clean_title = redact_secrets(" ".join(item.title.split()).strip())[:90]
        core_rule = _one_sentence_rule(
            redact_secrets(item.rule or item.trigger), max_chars=150
        )
        summary = f"{clean_title}: {core_rule}" if core_rule else clean_title
        marker = ""
        if (
            classify_lesson_layer(item) == "product_or_ruling"
            and _CODING_TOOLCHAIN_TEXT_RE.search(summary)
            and not _COUNCIL_PRESERVE_TEXT_RE.search(summary)
            and not _COUNCIL_BRIEF_PRESERVE_MARKER_RE.search(summary)
        ):
            has_override_ref = any(
                ref.strip().lower().startswith("override:") for ref in item.grounding_refs
            )
            marker = "[override] " if has_override_ref else "[ruling] "
        line = f"- [{item.lesson_id}] {marker}{summary}"
        lesson_items.append((item.lesson_id, line))

    # 2. Compact global user preferences (profile.md, <= profile_max_chars; skipped if empty)
    raw_profile = ""
    if profile_max_chars > 0:
        try:
            full_profile = vault.read_profile().strip()
        except (NyxMemoryError, OSError):
            full_profile = ""
        if full_profile:
            effective_prof_cap = min(profile_max_chars, max_chars)
            if len(full_profile) > effective_prof_cap:
                truncated = True
                if effective_prof_cap > 3:
                    raw_profile = full_profile[: effective_prof_cap - 3].rstrip() + "..."
                else:
                    raw_profile = full_profile[:effective_prof_cap]
            else:
                raw_profile = full_profile

    # 3. Current project profile (projects/<slug>.md, freshness-preserving read)
    raw_project = ""
    try:
        raw_project = vault.read_project(normalized_slug).strip()
    except (NyxMemoryError, OSError):
        raw_project = ""

    proj_header = f"### Current Project Profile (projects/{normalized_slug}.md)\n"
    prof_header = "### Global User Preferences (profile.md)\n"
    lessons_header = "### Project Active Lessons\n"

    # Allocate budget deterministically within max_chars:
    # Reserve compact lessons + profile excerpt first, then give all remaining room to
    # freshness-preserving project context so Summary + latest rulings + latest deliveries stay.
    kept_lesson_ids: list[str] = []
    kept_lesson_lines: list[str] = []
    lessons_budget = (
        min(max_chars, max(240, max_chars // 3)) if raw_project or raw_profile else max_chars
    )
    if lesson_items:
        used_lessons = len(lessons_header)
        for lid, line in lesson_items:
            sep = 1 if kept_lesson_lines else 0
            if used_lessons + sep + len(line) <= lessons_budget:
                kept_lesson_ids.append(lid)
                kept_lesson_lines.append(line)
                used_lessons += sep + len(line)
            else:
                truncated = True
                break

    lessons_block = (
        lessons_header + "\n".join(kept_lesson_lines) if kept_lesson_lines else ""
    )

    profile_excerpt = raw_profile
    profile_block = ""
    if profile_excerpt:
        reserved_other = len(lessons_block) + (2 if lessons_block else 0)
        if raw_project:
            # Keep reasonable room for project context when max_chars is tight
            max_prof_share = min(
                profile_max_chars,
                max(0, max_chars - reserved_other - len(prof_header) - min(320, max_chars // 2)),
            )
        else:
            max_prof_share = min(
                profile_max_chars,
                max(0, max_chars - reserved_other - len(prof_header)),
            )
        if max_prof_share <= 0:
            profile_excerpt = ""
            truncated = True
        elif len(profile_excerpt) > max_prof_share:
            truncated = True
            profile_excerpt = (
                profile_excerpt[: max_prof_share - 3].rstrip() + "..."
                if max_prof_share > 3
                else profile_excerpt[:max_prof_share]
            )
        if profile_excerpt:
            profile_block = prof_header + profile_excerpt

    project_context = ""
    project_block = ""
    if raw_project:
        other_blocks = [b for b in (profile_block, lessons_block) if b]
        other_len = sum(len(b) for b in other_blocks) + 2 * len(other_blocks)
        remaining_for_proj = max_chars - other_len - len(proj_header)
        if remaining_for_proj >= 40:
            project_context = extract_fresh_project_context(
                raw_project, max_chars=remaining_for_proj
            ).strip()
            if len(project_context) < len(raw_project):
                truncated = True
            if project_context:
                project_block = proj_header + project_context
        else:
            truncated = True

    blocks = [b for b in (project_block, profile_block, lessons_block) if b]
    rendered_brief = "\n\n".join(blocks)
    if len(rendered_brief) > max_chars:
        truncated = True
        rendered_brief = rendered_brief[:max_chars].rstrip()

    return AlignNyxContextBundle(
        project_slug=normalized_slug,
        project_context=project_context,
        profile_excerpt=profile_excerpt,
        lesson_ids=kept_lesson_ids,
        lesson_lines=kept_lesson_lines,
        filtered_out_lesson_ids=filtered_out_lesson_ids,
        rendered_brief=rendered_brief,
        total_chars=len(rendered_brief),
        truncated=truncated,
    )


# ---- Scoped Read-Only Coding Lessons for L2 Hephaestus Workers ------------

_WORKER_NYX_HEADER = "### Scoped Project Coding Lessons (Read-Only, Nyx)\n"


def _meaningful_worker_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in tokenize_for_index(text)
        if len(tok) >= 2 and tok not in _WORKER_GENERIC_FILLER_TOKENS
    }


def _contains_boundary_term(term: str, haystack_lower: str) -> bool:
    if not term or not haystack_lower:
        return False
    return bool(re.search(rf"(?<![a-z0-9_]){re.escape(term)}(?![a-z0-9_])", haystack_lower))


def _extract_worker_scope_signals(
    write_scope: Sequence[str],
    *,
    project_slug: str,
) -> tuple[set[str], set[str]]:
    """Extract high-precision path/stem signals and meaningful tokens from write_scope."""
    scope_paths: set[str] = set()
    scope_tokens: set[str] = set()
    slug_low = project_slug.lower()

    for raw_scope in write_scope:
        norm = raw_scope.strip().replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        norm = norm.strip("/")
        if not norm:
            continue

        norm_low = norm.lower()
        clean_path = norm_low.rstrip("/*")
        if len(clean_path) >= 3 and clean_path not in _WORKER_GENERIC_FILLER_TOKENS:
            scope_paths.add(clean_path)

        parts = [p for p in norm.split("/") if p and p not in {".", "..", "*", "**"}]
        if not parts:
            continue

        leaf_raw = parts[-1]
        leaf = leaf_raw.lower()
        leaf_stem_raw = Path(leaf_raw).stem
        leaf_stem = leaf_stem_raw.lower()
        has_suffix = "." in leaf and not leaf.startswith(".")
        if (
            leaf_stem
            and len(leaf_stem) >= 3
            and leaf_stem not in _WORKER_GENERIC_FILLER_TOKENS
            and leaf_stem != slug_low
            and "*" not in leaf
        ):
            scope_paths.add(leaf)
            if has_suffix:
                scope_paths.add(leaf_stem)
            scope_tokens.update(_meaningful_worker_tokens(leaf_stem_raw))

        for seg in parts[:-1]:
            seg_low = seg.lower()
            if (
                len(seg_low) >= 3
                and seg_low not in _WORKER_GENERIC_FILLER_TOKENS
                and seg_low != slug_low
                and "*" not in seg_low
            ):
                scope_tokens.update(_meaningful_worker_tokens(seg))

    return scope_paths, scope_tokens


def _extract_worker_skill_signals(skill_refs: Sequence[str]) -> tuple[set[str], set[str]]:
    """Extract normalized skill names and meaningful tokens from worker skill_refs."""
    skill_names: set[str] = set()
    skill_tokens: set[str] = set()

    for raw_ref in skill_refs:
        norm = raw_ref.strip().replace("\\", "/").strip("/")
        if not norm:
            continue
        parts = [p for p in norm.split("/") if p and p not in {".", ".."}]
        if not parts:
            continue
        if parts[-1].lower() == "skill.md" and len(parts) >= 2:
            candidate_raw = parts[-2]
        else:
            candidate_raw = Path(parts[-1]).stem
        candidate = candidate_raw.lower()
        if len(candidate) >= 3 and candidate not in _WORKER_GENERIC_FILLER_TOKENS:
            skill_names.add(candidate)
        skill_tokens.update(_meaningful_worker_tokens(candidate_raw))

    return skill_names, skill_tokens


def build_worker_nyx_context(
    vault: NyxVault,
    *,
    project_slug: str,
    task_prompt: str,
    task_title: str = "",
    write_scope: Sequence[str] = (),
    skill_refs: Sequence[str] = (),
    excluded_project_slugs: Collection[str] | None = None,
    max_lessons: int = WORKER_NYX_DEFAULT_MAX_LESSONS,
    max_chars: int = WORKER_NYX_DEFAULT_MAX_CHARS,
) -> WorkerNyxContextBundle:
    """Assemble strictly read-only, precision-scoped project coding lessons for an L2 worker.

    Zero LLM calls, zero disk writes, zero SQLite index rebuilds.
    Strictly includes ONLY active lessons scoped to ``project_slug`` (``include_global=False``)
    that pass deterministic relevance gating. Strictly excludes ``profile.md``, ``handoff.md``,
    ``projects/<slug>.md``, global/other-project/retired lessons, archived projects, and
    raw transcripts.
    """
    if max_chars < 1:
        raise NyxMemoryError("max_chars must be >= 1.")
    if max_lessons < 0:
        raise NyxMemoryError("max_lessons must be >= 0.")

    try:
        normalized_slug = validate_project_slug(project_slug)
    except ProvisioningValidationError as exc:
        raise NyxMemoryError(str(exc)) from exc

    if vault.context_dir.exists():
        vault._assert_no_symlinks(vault.context_dir)

    if max_lessons == 0 or not vault.lessons_dir.is_dir():
        return WorkerNyxContextBundle(project_slug=normalized_slug)

    excluded = _normalize_excluded_project_slugs(excluded_project_slugs)
    if normalized_slug in excluded:
        return WorkerNyxContextBundle(project_slug=normalized_slug)

    global_db = vault.olympus_home / "global.db"
    if global_db.is_file() and not global_db.is_symlink():
        try:
            global_store = GlobalStore(global_db, read_only=True)
            project_rec = global_store.find_project(normalized_slug)
            if project_rec is not None and project_rec.status == "archived":
                return WorkerNyxContextBundle(project_slug=normalized_slug)
        except (GlobalStoreError, OSError, sqlite3.Error, ValueError):
            pass

    candidate_lessons = vault.list_lessons(
        status="active",
        project_slug=normalized_slug,
        include_global=False,
    )
    if not candidate_lessons:
        return WorkerNyxContextBundle(project_slug=normalized_slug)

    scope_paths, scope_tokens = _extract_worker_scope_signals(
        write_scope, project_slug=normalized_slug
    )
    skill_names, skill_tokens = _extract_worker_skill_signals(skill_refs)
    task_tokens = _meaningful_worker_tokens(f"{task_title}\n{task_prompt}")
    query_tokens = task_tokens | scope_tokens | skill_tokens
    query_text_lower = (
        f"{task_title}\n{task_prompt}\n{' '.join(write_scope)}\n{' '.join(skill_refs)}"
    ).lower()

    if not scope_paths and not skill_names and not query_tokens:
        return WorkerNyxContextBundle(project_slug=normalized_slug)

    scored: list[tuple[int, int, LessonRecord]] = []
    for idx, lesson in enumerate(candidate_lessons):
        searchable_raw = (
            f"{lesson.title}\n{lesson.trigger}\n{lesson.rule}\n"
            f"{' '.join(lesson.tags)}\n{' '.join(lesson.grounding_refs)}"
        )
        searchable_text = searchable_raw.lower()
        lesson_tokens = _meaningful_worker_tokens(searchable_raw)
        lesson_tags = {tag.strip().lower() for tag in lesson.tags if tag.strip()}

        scope_hits = sum(
            1 for sp in scope_paths if _contains_boundary_term(sp, searchable_text)
        )
        matched_skill_names = {
            sn
            for sn in skill_names
            if sn in lesson_tags or _contains_boundary_term(sn, searchable_text)
        }
        matched_skill_tag_tokens = {
            st
            for st in skill_tokens
            if st in lesson_tags and st not in matched_skill_names
        }
        skill_hits = len(matched_skill_names) + len(matched_skill_tag_tokens)

        tag_hits = sum(
            1
            for tag in lesson_tags
            if len(tag) >= 2
            and tag not in _WORKER_GENERIC_FILLER_TOKENS
            and (tag in query_tokens or _contains_boundary_term(tag, query_text_lower))
        )
        token_overlap = len(query_tokens.intersection(lesson_tokens))
        is_coding = classify_lesson_layer(lesson) == "coding_or_toolchain"

        qualifies = (
            scope_hits >= 1
            or skill_hits >= 1
            or (tag_hits >= 1 and (token_overlap >= 2 or is_coding))
            or token_overlap >= 2
        )
        if not qualifies:
            continue

        score = (
            scope_hits * 6
            + skill_hits * 5
            + tag_hits * 4
            + token_overlap * 2
            + (3 if is_coding else 0)
        )
        scored.append((-score, idx, lesson))

    if not scored:
        return WorkerNyxContextBundle(project_slug=normalized_slug)

    scored.sort(key=lambda entry: (entry[0], entry[1]))
    selected = [entry[2] for entry in scored[:max_lessons]]
    truncated = len(scored) > len(selected)

    if len(_WORKER_NYX_HEADER) >= max_chars:
        return WorkerNyxContextBundle(
            project_slug=normalized_slug,
            truncated=True,
        )

    kept_ids: list[str] = []
    kept_lines: list[str] = []
    used = len(_WORKER_NYX_HEADER)
    for lesson in selected:
        clean_title = redact_secrets(" ".join(lesson.title.split()).strip())[:90]
        core_rule = _one_sentence_rule(
            redact_secrets(lesson.rule or lesson.trigger), max_chars=220
        )
        line = (
            f"- [{lesson.lesson_id}] {clean_title}: {core_rule}"
            if core_rule
            else f"- [{lesson.lesson_id}] {clean_title}"
        )
        sep = 1 if kept_lines else 0
        if used + sep + len(line) <= max_chars:
            kept_ids.append(lesson.lesson_id)
            kept_lines.append(line)
            used += sep + len(line)
        elif not kept_lines:
            avail = max_chars - len(_WORKER_NYX_HEADER)
            if avail > 3:
                trimmed = line[: avail - 3].rstrip() + "..."
                kept_ids.append(lesson.lesson_id)
                kept_lines.append(trimmed)
            truncated = True
            break
        else:
            truncated = True
            break

    rendered_brief = _WORKER_NYX_HEADER + "\n".join(kept_lines) if kept_lines else ""
    if len(rendered_brief) > max_chars:
        rendered_brief = rendered_brief[:max_chars].rstrip()
        truncated = True

    return WorkerNyxContextBundle(
        project_slug=normalized_slug,
        lesson_ids=kept_ids,
        lesson_lines=kept_lines,
        rendered_brief=rendered_brief,
        total_chars=len(rendered_brief),
        truncated=truncated,
    )

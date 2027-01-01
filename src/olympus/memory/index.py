"""Nyx disposable local index (SQLite FTS5 + CJK tokenizer + zero-write lexical fallback)."""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from olympus.core.global_store import open_sqlite_readonly
from olympus.core.provisioning_rules import (
    ProvisioningValidationError,
    validate_project_slug,
)
from olympus.memory.contracts import (
    INDEX_MAX_LESSONS,
    PROFILE_RECOMMENDED_MAX_CHARS,
    RECALL_DEFAULT_MAX_CHARS,
    MemoryDocumentKind,
    MemorySearchHit,
    NyxMemoryError,
    RecallBundle,
    VaultStatus,
)
from olympus.memory.vault import NyxVault

_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_/-]{0,47}")
_ASCII_SUBTOKEN_SPLIT_RE = re.compile(r"[_/-]+")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[0-9]|\b)|[A-Z]?[a-z]+|[0-9]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

_SCHEMA_VERSION = "3"

STOPWORDS: frozenset[str] = frozenset(
    {
        # English function / question words
        "a",
        "about",
        "after",
        "all",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "but",
        "by",
        "can",
        "check",
        "could",
        "create",
        "did",
        "do",
        "does",
        "doing",
        "done",
        "for",
        "from",
        "get",
        "had",
        "has",
        "have",
        "help",
        "here",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "make",
        "me",
        "more",
        "my",
        "new",
        "not",
        "now",
        "of",
        "on",
        "or",
        "our",
        "out",
        "page",
        "please",
        "run",
        "should",
        "so",
        "some",
        "still",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "today",
        "up",
        "use",
        "used",
        "using",
        "was",
        "way",
        "ways",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        # Chinese function / question words
        "一个",
        "一下",
        "一些",
        "以及",
        "可以",
        "我们",
        "你们",
        "他们",
        "什么",
        "为什",
        "怎么",
        "如何",
        "为什么",
        "需要",
        "这个",
        "那个",
        "这些",
        "那些",
        "帮我",
        "给我",
        "今天",
        "现在",
        "进行",
        "通过",
        "使用",
        "关于",
        "已经",
        "没有",
        "不是",
        "还是",
        "或者",
        "如果",
        "因为",
        "所以",
        "时候",
        "哪些",
        "是否",
        "应该",
        "怎样",
        "请问",
    }
)


@dataclass(frozen=True)
class _IndexedDoc:
    doc_id: str
    kind: MemoryDocumentKind
    title: str
    path: str
    project_slug: str | None
    status: str
    trigger: str
    rule: str
    tags: tuple[str, ...]
    citation: str
    body: str
    search_terms: str


def tokenize_for_index(text: str) -> list[str]:
    """Tokenize mixed English + CJK text into FTS5-safe lowercase terms."""
    if not text:
        return []
    tokens: list[str] = []

    for match in _ASCII_WORD_RE.finditer(text):
        raw_orig = match.group(0).strip("_-/")
        if not raw_orig:
            continue
        raw = raw_orig.lower()
        # Keep pure alphanumeric/underscore token for FTS5 safety.
        safe_full = re.sub(r"[^a-z0-9_]", "_", raw).strip("_")
        if safe_full:
            tokens.append(safe_full)
        parts = [p for p in _ASCII_SUBTOKEN_SPLIT_RE.split(raw) if len(p) >= 2]
        if len(parts) > 1:
            tokens.extend(parts)
        # Split camelCase / PascalCase / acronym+digit identifiers
        # (e.g. WalletController -> wallet, controller; HTTP2Server -> http, server;
        # S3Bucket -> bucket; SHA256Hash -> sha, 256, hash)
        raw_camel = _CAMEL_SPLIT_RE.findall(raw_orig)
        if len(raw_camel) > 1:
            for part in raw_camel:
                cp = part.lower()
                if len(cp) >= 2 and cp != safe_full and cp not in parts:
                    tokens.append(cp)

    for match in _CJK_RUN_RE.finditer(text):
        run = match.group(0)
        if len(run) == 1:
            tokens.append(run)
            continue
        for idx in range(len(run) - 1):
            tokens.append(run[idx : idx + 2])

    return tokens


def _unique_query_tokens(query: str, *, max_tokens: int = 64) -> list[str]:
    raw_tokens = tokenize_for_index(query)
    filtered = [tok for tok in raw_tokens if tok not in STOPWORDS]
    candidates = filtered if filtered else raw_tokens
    seen: set[str] = set()
    ordered: list[str] = []
    # Prefer longer tokens (multi-char ASCII identifiers and CJK bigrams) ahead of 1-char terms.
    candidates.sort(key=lambda t: (-len(t), t))
    for tok in candidates:
        if tok not in seen:
            seen.add(tok)
            ordered.append(tok)
        if len(ordered) >= max_tokens:
            break
    return ordered


def _collect_vault_documents(vault: NyxVault) -> tuple[list[_IndexedDoc], str]:
    """Read Markdown truth files from NyxVault and compute a deterministic staleness fingerprint."""
    vault._assert_no_symlinks(vault.context_dir)
    docs: list[_IndexedDoc] = []
    fp_parts: list[str] = []

    # Tier 1: profile.md
    if (
        vault.profile_path.exists()
        and vault.profile_path.is_file()
        and not vault.profile_path.is_symlink()
    ):
        st = vault.profile_path.stat()
        fp_parts.append(f"profile.md:{st.st_size}:{st.st_mtime_ns}")
        content = vault.read_profile()
        if content.strip():
            docs.append(
                _IndexedDoc(
                    doc_id="profile",
                    kind="profile",
                    title="Global Profile (profile.md)",
                    path=str(vault.profile_path),
                    project_slug=None,
                    status="active",
                    trigger="",
                    rule="",
                    tags=(),
                    citation="profile.md",
                    body=content,
                    search_terms=" ".join(tokenize_for_index(content)),
                )
            )

    # Tier 2: projects/<slug>.md
    for slug in vault.list_project_slugs():
        proj_path = vault.project_path(slug)
        if not proj_path.exists() or not proj_path.is_file() or proj_path.is_symlink():
            continue
        st = proj_path.stat()
        fp_parts.append(f"projects/{slug}.md:{st.st_size}:{st.st_mtime_ns}")
        content = vault.read_project(slug)
        if content.strip():
            docs.append(
                _IndexedDoc(
                    doc_id=f"project:{slug}",
                    kind="project",
                    title=f"Project Context ({slug})",
                    path=str(proj_path),
                    project_slug=slug,
                    status="active",
                    trigger="",
                    rule="",
                    tags=(slug,),
                    citation=f"projects/{slug}.md",
                    body=content,
                    search_terms=" ".join(tokenize_for_index(f"{slug}\n{content}")),
                )
            )

    # Tier 3: lessons/L-*.md (active & retired, bounded by INDEX_MAX_LESSONS).
    for lesson in vault.list_lessons(status=None)[:INDEX_MAX_LESSONS]:
        lpath = vault.lesson_path(lesson.lesson_id)
        if lpath.exists() and lpath.is_file() and not lpath.is_symlink():
            st = lpath.stat()
            fp_parts.append(f"lessons/{lesson.lesson_id}.md:{st.st_size}:{st.st_mtime_ns}")
        full_text = "\n".join(
            part
            for part in (
                lesson.lesson_id,
                lesson.title,
                lesson.trigger,
                lesson.rule,
                " ".join(lesson.tags),
                lesson.project_slug or "",
                lesson.body,
            )
            if part
        )
        docs.append(
            _IndexedDoc(
                doc_id=f"lesson:{lesson.lesson_id}",
                kind="lesson",
                title=lesson.title,
                path=str(lpath),
                project_slug=lesson.project_slug,
                status=lesson.status,
                trigger=lesson.trigger,
                rule=lesson.rule,
                tags=tuple(lesson.tags),
                citation=lesson.citation,
                body=full_text,
                search_terms=" ".join(tokenize_for_index(full_text)),
            )
        )

    fingerprint = hashlib.sha256("\n".join(sorted(fp_parts)).encode("utf-8")).hexdigest()
    return docs, fingerprint


def _compact_snippet(doc: _IndexedDoc, *, max_len: int = 240) -> str:
    if doc.kind == "lesson" and doc.trigger and doc.rule:
        text = f"When: {doc.trigger} -> {doc.rule}"
    else:
        compact = " ".join(line.strip() for line in doc.body.splitlines() if line.strip())
        text = compact
    if len(text) > max_len:
        return text[: max_len - 3].rstrip() + "..."
    return text


def _normalize_excluded_project_slugs(
    excluded_project_slugs: Iterable[str] | None,
    *,
    target_project_slug: str | None = None,
) -> frozenset[str]:
    if not excluded_project_slugs:
        return frozenset()
    out: set[str] = set()
    for raw in excluded_project_slugs:
        cleaned = str(raw or "").strip().lower()
        if not cleaned:
            continue
        if target_project_slug is not None and cleaned == target_project_slug:
            continue
        out.add(cleaned)
    return frozenset(out)


def _passes_filters(
    *,
    kind: str,
    status: str,
    doc_project_slug: str | None,
    allowed_kinds: frozenset[str] | None,
    target_project_slug: str | None,
    include_global: bool,
    include_retired: bool,
    global_only: bool = False,
    excluded_project_slugs: frozenset[str] = frozenset(),
) -> bool:
    if allowed_kinds is not None and kind not in allowed_kinds:
        return False
    if not include_retired and status in ("retired", "archived"):
        return False
    if global_only:
        return doc_project_slug is None
    if (
        excluded_project_slugs
        and doc_project_slug is not None
        and doc_project_slug in excluded_project_slugs
        and doc_project_slug != target_project_slug
    ):
        return False
    if target_project_slug is not None:
        if doc_project_slug is not None and doc_project_slug != target_project_slug:
            return False
        if doc_project_slug is None and not include_global:
            return False
    return True


def _lexical_search(
    docs: list[_IndexedDoc],
    query: str,
    *,
    allowed_kinds: frozenset[str] | None,
    target_project_slug: str | None,
    include_global: bool,
    include_retired: bool,
    limit: int,
    global_only: bool = False,
    excluded_project_slugs: frozenset[str] = frozenset(),
) -> list[MemorySearchHit]:
    """Deterministic BM25-like pure-Python fallback search (zero disk writes)."""
    query_tokens = _unique_query_tokens(query)
    if not query_tokens:
        return []

    filtered = [
        doc
        for doc in docs
        if _passes_filters(
            kind=doc.kind,
            status=doc.status,
            doc_project_slug=doc.project_slug,
            allowed_kinds=allowed_kinds,
            target_project_slug=target_project_slug,
            include_global=include_global,
            include_retired=include_retired,
            global_only=global_only,
            excluded_project_slugs=excluded_project_slugs,
        )
    ]
    if not filtered:
        return []

    doc_counters: list[tuple[_IndexedDoc, Counter[str], int]] = []
    df: Counter[str] = Counter()
    total_len = 0
    for doc in filtered:
        toks = doc.search_terms.split()
        counts = Counter(toks)
        doc_counters.append((doc, counts, len(toks)))
        total_len += len(toks)
        for tok in set(query_tokens):
            if tok in counts:
                df[tok] += 1

    avg_dl = max(1.0, total_len / max(1, len(filtered)))
    n_docs = len(filtered)
    k1 = 1.2
    b = 0.75
    scored: list[MemorySearchHit] = []
    q_set = set(query_tokens)

    for doc, counts, dl in doc_counters:
        bm25 = 0.0
        matched_any = False
        for tok in query_tokens:
            tf = counts.get(tok, 0)
            if tf <= 0:
                continue
            matched_any = True
            idf = math.log(1.0 + (n_docs - df[tok] + 0.5) / (df[tok] + 0.5))
            weight = 1.35 if len(tok) >= 2 else 0.65
            bm25 += weight * idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / avg_dl))
        if not matched_any:
            continue
        if target_project_slug is not None and doc.project_slug == target_project_slug:
            bm25 += 0.35
        if doc.tags and q_set.intersection(doc.tags):
            bm25 += 0.25
        scored.append(
            MemorySearchHit(
                doc_id=doc.doc_id,
                kind=doc.kind,
                title=doc.title,
                path=doc.path,
                project_slug=doc.project_slug,
                status=doc.status,
                score=round(bm25, 4),
                snippet=_compact_snippet(doc),
                trigger=doc.trigger,
                rule=doc.rule,
                tags=list(doc.tags),
                citation=doc.citation,
            )
        )

    scored.sort(key=lambda h: (-h.score, h.doc_id))
    return scored[: max(1, limit)]


class NyxIndex:
    """Disposable local SQLite FTS5 index rebuilt deterministically from NyxVault Markdown files."""

    def __init__(self, vault: NyxVault, *, force_lexical: bool = False) -> None:
        self.vault = vault
        self.db_path = vault.index_db_path
        self.force_lexical = force_lexical

    def _open_rw(self) -> sqlite3.Connection:
        self.vault._assert_no_symlinks(self.db_path)
        self.vault.index_dir.mkdir(parents=True, exist_ok=True)
        self.vault._assert_no_symlinks(self.db_path)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _open_ro(self) -> sqlite3.Connection | None:
        self.vault._assert_no_symlinks(self.db_path)
        if not self.db_path.is_file():
            return None
        try:
            return open_sqlite_readonly(self.db_path, timeout=2.0)
        except (sqlite3.Error, OSError):
            return None

    def _read_meta(self, conn: sqlite3.Connection) -> dict[str, str]:
        try:
            rows = conn.execute("SELECT key, value FROM nyx_meta").fetchall()
            return {str(r["key"]): str(r["value"]) for r in rows}
        except sqlite3.Error:
            return {}

    def rebuild(self) -> dict[str, object]:
        """Rebuild the disposable local index from current Markdown truth files."""
        if self.force_lexical:
            docs, fingerprint = _collect_vault_documents(self.vault)
            return {
                "backend": "lexical",
                "indexed_docs": len(docs),
                "fingerprint": fingerprint,
                "index_path": str(self.db_path),
            }

        with self.vault._document_lock(self.db_path):
            docs, fingerprint = _collect_vault_documents(self.vault)
            conn = self._open_rw()
            backend = "fts5"
            try:
                conn.execute("DROP TABLE IF EXISTS nyx_meta")
                conn.execute("DROP TABLE IF EXISTS nyx_docs")
                conn.execute("DROP TABLE IF EXISTS nyx_fts")
                conn.execute("CREATE TABLE nyx_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                conn.execute(
                    """
                    CREATE TABLE nyx_docs (
                        doc_id TEXT PRIMARY KEY,
                        kind TEXT NOT NULL,
                        title TEXT NOT NULL,
                        path TEXT NOT NULL,
                        project_slug TEXT,
                        status TEXT NOT NULL,
                        trigger_text TEXT NOT NULL,
                        rule_text TEXT NOT NULL,
                        tags_csv TEXT NOT NULL,
                        citation TEXT NOT NULL,
                        snippet TEXT NOT NULL
                    )
                    """
                )
                try:
                    conn.execute(
                        """
                        CREATE VIRTUAL TABLE nyx_fts USING fts5(
                            doc_id UNINDEXED,
                            title,
                            search_terms,
                            tokenize='unicode61'
                        )
                        """
                    )
                except sqlite3.OperationalError:
                    backend = "lexical"

                for doc in docs:
                    conn.execute(
                        """
                        INSERT INTO nyx_docs (
                            doc_id, kind, title, path, project_slug, status,
                            trigger_text, rule_text, tags_csv, citation, snippet
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc.doc_id,
                            doc.kind,
                            doc.title,
                            doc.path,
                            doc.project_slug,
                            doc.status,
                            doc.trigger,
                            doc.rule,
                            ",".join(doc.tags),
                            doc.citation,
                            _compact_snippet(doc),
                        ),
                    )
                    if backend == "fts5":
                        conn.execute(
                            "INSERT INTO nyx_fts (doc_id, title, search_terms) VALUES (?, ?, ?)",
                            (doc.doc_id, doc.title, doc.search_terms),
                        )

                conn.executemany(
                    "INSERT INTO nyx_meta (key, value) VALUES (?, ?)",
                    [
                        ("schema_version", _SCHEMA_VERSION),
                        ("backend", backend),
                        ("fingerprint", fingerprint),
                        ("indexed_docs", str(len(docs))),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

        return {
            "backend": backend,
            "indexed_docs": len(docs),
            "fingerprint": fingerprint,
            "index_path": str(self.db_path),
        }

    def _query_fts5(
        self,
        conn: sqlite3.Connection,
        query: str,
        *,
        allowed_kinds: frozenset[str] | None,
        target_project_slug: str | None,
        include_global: bool,
        include_retired: bool,
        limit: int,
        global_only: bool = False,
        excluded_project_slugs: frozenset[str] = frozenset(),
    ) -> list[MemorySearchHit]:
        query_tokens = _unique_query_tokens(query)
        if not query_tokens:
            return []
        if allowed_kinds is not None and not allowed_kinds:
            return []
        fts_expr = " OR ".join(f'"{tok}"' for tok in query_tokens)
        where_clauses = ["nyx_fts MATCH ?"]
        params: list[object] = [fts_expr]
        if not include_retired:
            where_clauses.append("d.status NOT IN ('retired', 'archived')")
        if allowed_kinds is not None:
            sorted_kinds = sorted(allowed_kinds)
            placeholders = ", ".join("?" for _ in sorted_kinds)
            where_clauses.append(f"d.kind IN ({placeholders})")
            params.extend(sorted_kinds)
        if global_only:
            where_clauses.append("d.project_slug IS NULL")
        elif target_project_slug is not None:
            if include_global:
                where_clauses.append("(d.project_slug = ? OR d.project_slug IS NULL)")
            else:
                where_clauses.append("d.project_slug = ?")
            params.append(target_project_slug)
        effective_excluded = sorted(
            slug
            for slug in excluded_project_slugs
            if target_project_slug is None or slug != target_project_slug
        )
        if effective_excluded and not global_only:
            excl_placeholders = ", ".join("?" for _ in effective_excluded)
            where_clauses.append(
                f"(d.project_slug IS NULL OR d.project_slug NOT IN ({excl_placeholders}))"
            )
            params.extend(effective_excluded)

        sql = (
            "SELECT "
            "d.doc_id, d.kind, d.title, d.path, d.project_slug, d.status, "
            "d.trigger_text, d.rule_text, d.tags_csv, d.citation, d.snippet, "
            "bm25(nyx_fts) AS rank_score "
            "FROM nyx_fts "
            "JOIN nyx_docs d ON d.doc_id = nyx_fts.doc_id "
            f"WHERE {' AND '.join(where_clauses)} "
            "ORDER BY rank_score ASC "
            "LIMIT ?"
        )
        params.append(max(20, limit * 5))
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []

        q_set = set(query_tokens)
        hits: list[MemorySearchHit] = []
        for row in rows:
            kind = str(row["kind"])
            status = str(row["status"])
            proj_slug = str(row["project_slug"]) if row["project_slug"] is not None else None
            if not _passes_filters(
                kind=kind,
                status=status,
                doc_project_slug=proj_slug,
                allowed_kinds=allowed_kinds,
                target_project_slug=target_project_slug,
                include_global=include_global,
                include_retired=include_retired,
                global_only=global_only,
                excluded_project_slugs=excluded_project_slugs,
            ):
                continue
            # SQLite bm25() returns smaller (more negative) values for better matches.
            raw_bm25 = float(row["rank_score"])
            score = max(0.01, -raw_bm25) if raw_bm25 < 0 else 1.0 / (1.0 + raw_bm25)
            tags = [t for t in str(row["tags_csv"] or "").split(",") if t]
            if target_project_slug is not None and proj_slug == target_project_slug:
                score += 0.35
            if tags and q_set.intersection(tags):
                score += 0.25
            hits.append(
                MemorySearchHit(
                    doc_id=str(row["doc_id"]),
                    kind=kind,  # type: ignore[arg-type]
                    title=str(row["title"]),
                    path=str(row["path"]),
                    project_slug=proj_slug,
                    status=status,
                    score=round(score, 4),
                    snippet=str(row["snippet"]),
                    trigger=str(row["trigger_text"]),
                    rule=str(row["rule_text"]),
                    tags=tags,
                    citation=str(row["citation"]),
                )
            )
        hits.sort(key=lambda h: (-h.score, h.doc_id))
        return hits[: max(1, limit)]

    def search(
        self,
        query: str,
        *,
        kinds: tuple[MemoryDocumentKind, ...] | None = None,
        project_slug: str | None = None,
        include_global: bool = True,
        include_retired: bool = False,
        limit: int = 5,
        read_only: bool = False,
        global_only: bool = False,
        excluded_project_slugs: Iterable[str] | None = None,
    ) -> list[MemorySearchHit]:
        """Search Nyx Vault documents with automatic staleness sync and lexical fallback."""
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
        allowed_kinds: frozenset[str] | None = frozenset(kinds) if kinds is not None else None
        docs, current_fp = _collect_vault_documents(self.vault)
        if not query.strip() or not docs:
            return []

        if self.force_lexical:
            return _lexical_search(
                docs,
                query,
                allowed_kinds=allowed_kinds,
                target_project_slug=normalized_slug,
                include_global=include_global,
                include_retired=include_retired,
                limit=limit,
                global_only=global_only,
                excluded_project_slugs=normalized_excluded,
            )

        # Check whether existing index is fresh.
        conn = self._open_ro()
        is_fresh_fts = False
        if conn is not None:
            meta = self._read_meta(conn)
            is_fresh_fts = (
                meta.get("schema_version") == _SCHEMA_VERSION
                and meta.get("backend") == "fts5"
                and meta.get("fingerprint") == current_fp
            )
            if is_fresh_fts:
                try:
                    return self._query_fts5(
                        conn,
                        query,
                        allowed_kinds=allowed_kinds,
                        target_project_slug=normalized_slug,
                        include_global=include_global,
                        include_retired=include_retired,
                        limit=limit,
                        global_only=global_only,
                        excluded_project_slugs=normalized_excluded,
                    )
                finally:
                    conn.close()
            conn.close()

        if read_only:
            # Strict zero-write path for read-only callers (e.g., Hermes): score in memory.
            return _lexical_search(
                docs,
                query,
                allowed_kinds=allowed_kinds,
                target_project_slug=normalized_slug,
                include_global=include_global,
                include_retired=include_retired,
                limit=limit,
                global_only=global_only,
                excluded_project_slugs=normalized_excluded,
            )

        rebuilt = self.rebuild()
        if rebuilt.get("backend") == "fts5":
            conn = self._open_ro()
            if conn is not None:
                try:
                    return self._query_fts5(
                        conn,
                        query,
                        allowed_kinds=allowed_kinds,
                        target_project_slug=normalized_slug,
                        include_global=include_global,
                        include_retired=include_retired,
                        limit=limit,
                        global_only=global_only,
                        excluded_project_slugs=normalized_excluded,
                    )
                finally:
                    conn.close()

        return _lexical_search(
            docs,
            query,
            allowed_kinds=allowed_kinds,
            target_project_slug=normalized_slug,
            include_global=include_global,
            include_retired=include_retired,
            limit=limit,
            global_only=global_only,
            excluded_project_slugs=normalized_excluded,
        )

    def status(self) -> VaultStatus:
        """Return deterministic telemetry about NyxVault storage and local index health."""
        self.vault._assert_no_symlinks(self.db_path)
        profile_exists = (
            self.vault.profile_path.is_file() and not self.vault.profile_path.is_symlink()
        )
        profile_text = self.vault.read_profile() if profile_exists else ""
        handoff_exists = (
            self.vault.handoff_path.is_file() and not self.vault.handoff_path.is_symlink()
        )
        handoff_text = self.vault.read_handoff() if handoff_exists else ""
        project_slugs = self.vault.list_project_slugs()
        all_lessons = self.vault.list_lessons(status=None)
        active_lessons = sum(1 for item in all_lessons if item.status == "active")
        retired_lessons = sum(
            1 for item in all_lessons if item.status in ("retired", "archived")
        )

        index_exists = self.db_path.is_file() and not self.db_path.is_symlink()
        backend = "unbuilt"
        indexed_docs = 0
        if index_exists:
            conn = self._open_ro()
            if conn is not None:
                try:
                    meta = self._read_meta(conn)
                    backend = meta.get("backend", "unknown")
                    indexed_docs = int(meta.get("indexed_docs", "0") or "0")
                except ValueError:
                    indexed_docs = 0
                finally:
                    conn.close()

        return VaultStatus(
            olympus_home=str(self.vault.olympus_home),
            context_dir=str(self.vault.context_dir),
            profile_exists=profile_exists,
            profile_chars=len(profile_text),
            profile_recommended_max_chars=PROFILE_RECOMMENDED_MAX_CHARS,
            profile_over_recommended=len(profile_text) > PROFILE_RECOMMENDED_MAX_CHARS,
            handoff_exists=handoff_exists,
            handoff_chars=len(handoff_text),
            project_count=len(project_slugs),
            project_slugs=project_slugs,
            active_lessons=active_lessons,
            retired_lessons=retired_lessons,
            index_path=str(self.db_path),
            index_exists=index_exists,
            index_backend=backend,
            indexed_docs=indexed_docs,
        )


def build_recall_bundle(
    vault: NyxVault,
    *,
    query: str = "",
    project_slug: str | None = None,
    max_lessons: int = 5,
    max_chars: int = RECALL_DEFAULT_MAX_CHARS,
    profile_max_chars: int = PROFILE_RECOMMENDED_MAX_CHARS,
    project_max_chars: int = 2_000,
    include_profile: bool = True,
    include_project: bool = True,
    fallback_recent_lessons: bool = True,
    read_only: bool = False,
    global_only: bool = False,
    excluded_project_slugs: Iterable[str] | None = None,
    index: NyxIndex | None = None,
) -> RecallBundle:
    """Assemble a strictly budget-capped Nyx context recall bundle for Zeus/Hermes prompts."""
    if max_chars < 1:
        raise NyxMemoryError("max_chars must be >= 1.")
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

    profile_snippet = ""
    if include_profile:
        try:
            profile_snippet = vault.read_profile(max_chars=max(1, profile_max_chars)).strip()
        except (NyxMemoryError, OSError):
            profile_snippet = ""

    project_snippet = ""
    if include_project and normalized_slug is not None:
        try:
            project_snippet = vault.read_project_fresh(
                normalized_slug,
                max_chars=max(1, project_max_chars),
            ).strip()
        except (NyxMemoryError, OSError):
            project_snippet = ""

    nyx_index = index or NyxIndex(vault)
    hits: list[MemorySearchHit] = []
    if query.strip():
        hits = nyx_index.search(
            query,
            kinds=("lesson",),
            project_slug=normalized_slug,
            include_global=True,
            include_retired=False,
            limit=max(1, max_lessons),
            read_only=read_only,
            global_only=global_only,
            excluded_project_slugs=normalized_excluded,
        )

    if not hits and fallback_recent_lessons:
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
        # Prefer project-scoped lessons first (newest-first preserved from list_lessons).
        if normalized_slug is not None:
            project_first = [r for r in recent if r.project_slug == normalized_slug]
            global_rest = [r for r in recent if r.project_slug is None]
            recent = project_first + global_rest
        cap = min(3, max(1, max_lessons))
        for item in recent[:cap]:
            hits.append(
                MemorySearchHit(
                    doc_id=f"lesson:{item.lesson_id}",
                    kind="lesson",
                    title=item.title,
                    path=str(vault.lesson_path(item.lesson_id)),
                    project_slug=item.project_slug,
                    status=item.status,
                    score=0.1,
                    snippet=f"When: {item.trigger} -> {item.rule}",
                    trigger=item.trigger,
                    rule=item.rule,
                    tags=list(item.tags),
                    citation=item.citation,
                )
            )

    # Enforce strict max_chars on rendered lesson entries.
    kept_hits: list[MemorySearchHit] = []
    used_chars = 0
    truncated = False
    for hit in hits:
        probe = RecallBundle(lessons=[*kept_hits, hit]).rendered_lessons_markdown(
            max_chars=max_chars + 10_000
        )
        if len(probe) > max_chars:
            truncated = True
            break
        kept_hits.append(hit)
        used_chars = len(probe)

    return RecallBundle(
        query=query.strip(),
        project_slug=normalized_slug,
        profile_snippet=profile_snippet,
        project_snippet=project_snippet,
        lessons=kept_hits,
        total_chars=used_chars,
        truncated=truncated,
    )

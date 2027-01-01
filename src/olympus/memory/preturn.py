"""Deterministic Pre-Turn Lightweight Recall engine for Nyx memory."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from olympus.core.global_store import GlobalStore, GlobalStoreError
from olympus.core.provisioning_rules import (
    ProvisioningValidationError,
    validate_project_slug,
)
from olympus.memory.contracts import (
    LifecycleStatus,
    NyxMemoryError,
    PreTurnRecallConfig,
    PreTurnRecallHit,
    PreTurnRecallMode,
    PreTurnRecallResult,
    PreTurnRecallScope,
)
from olympus.memory.fusion import ChannelCandidate, fuse_rrf, select_mmr
from olympus.memory.hybrid_channels import (
    HybridCorpusDoc,
    finish_bge_uds_query,
    load_hybrid_corpus,
    resolve_bge_socket_path,
    search_bm25,
    search_signatures,
    start_bge_uds_query,
    tokenize_cjk_bm25,
)
from olympus.memory.lifecycle import (
    DEFAULT_LIFECYCLE_FILENAME,
    load_lifecycle_stats,
    record_lifecycle_hits,
    resolve_entry_lifecycle,
)
from olympus.memory.vault import NyxVault

PRETURN_SESSIONS_DIRNAME = "preturn_sessions"
PRETURN_EVENTS_FILENAME = "nyx_preturn_events.jsonl"
MAX_STATE_FILES = 200
MAX_INJECTED_KEYS = 100
_MIN_SNIPPET_REMAINING_CHARS = 80

WORKER_GLOBAL_SAFETY_TAGS: frozenset[str] = frozenset(
    {"safety", "security", "policy", "redline", "invariant", "guard", "rule"}
)


class _TextEmbedder(Protocol):
    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


# ---- Declarative Role Policy Table ----------------------------------------


@dataclass(frozen=True, slots=True)
class RoleRecallPolicy:
    """Declarative boundary policy for Pre-Turn Lightweight Recall per Olympus role."""

    scope: PreTurnRecallScope
    allowed: bool
    allowed_kinds: frozenset[str]
    include_global: bool
    council_only: bool
    global_safety_policy_only: bool
    max_results: int
    top_k: int
    max_chars: int


ROLE_RECALL_POLICIES: Mapping[PreTurnRecallScope, RoleRecallPolicy] = {
    "zeus": RoleRecallPolicy(
        scope="zeus",
        allowed=True,
        allowed_kinds=frozenset({"lesson", "project"}),
        include_global=True,
        council_only=False,
        global_safety_policy_only=False,
        max_results=4,
        top_k=3,
        max_chars=1_100,
    ),
    "council": RoleRecallPolicy(
        scope="council",
        allowed=True,
        allowed_kinds=frozenset({"lesson"}),
        include_global=True,
        council_only=True,
        global_safety_policy_only=False,
        max_results=3,
        top_k=3,
        max_chars=1_000,
    ),
    "hermes": RoleRecallPolicy(
        scope="hermes",
        allowed=True,
        allowed_kinds=frozenset({"lesson"}),
        include_global=True,
        council_only=False,
        global_safety_policy_only=False,
        max_results=3,
        top_k=3,
        max_chars=900,
    ),
    "worker": RoleRecallPolicy(
        scope="worker",
        allowed=True,
        allowed_kinds=frozenset({"lesson"}),
        include_global=True,
        council_only=False,
        global_safety_policy_only=True,
        max_results=2,
        top_k=2,
        max_chars=800,
    ),
    "verifier": RoleRecallPolicy(
        scope="verifier",
        allowed=False,
        allowed_kinds=frozenset(),
        include_global=False,
        council_only=False,
        global_safety_policy_only=True,
        max_results=0,
        top_k=0,
        max_chars=0,
    ),
    "argus": RoleRecallPolicy(
        scope="argus",
        allowed=False,
        allowed_kinds=frozenset(),
        include_global=False,
        council_only=False,
        global_safety_policy_only=True,
        max_results=0,
        top_k=0,
        max_chars=0,
    ),
}


# ---- Trivial Query & Noise Filter -----------------------------------------

_SKIP_PREFIXES: tuple[str, ...] = (
    "[T3 Code:",
    "The thread you launched,",
    "Delegated task ",
    "[交付回执]",
    "[KB Hook]",
    "[KB PreInvocation Hook]",
    "[KB Session Hook]",
    "<SYSTEM_MESSAGE>",
    "<system-reminder>",
    "[System Notification]",
    "[cron:",
    "Heartbeat:",
    "Subagent finished:",
    "Task completed:",
)
_TRIVIAL_TRAILING_RE = re.compile(r"[.!?,。！？，~～\s]+$")
_TRIVIAL_SPLIT_RE = re.compile(r"[,!?;，。！？；\s]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

_TRIVIAL_EXACT: frozenset[str] = frozenset(
    {
        "hi",
        "hello",
        "hey",
        "ok",
        "okay",
        "go",
        "yes",
        "no",
        "y",
        "n",
        "thanks",
        "thank you",
        "thx",
        "continue",
        "proceed",
        "done",
        "good",
        "nice",
        "ping",
        "pong",
        "lgtm",
        "ack",
        "roger",
        "got it",
        "sounds good",
        "makes sense",
        "no problem",
        "bye",
        "goodbye",
        "好的",
        "好",
        "继续",
        "行",
        "可以",
        "收到",
        "谢谢",
        "嗯",
        "在吗",
        "你好",
        "对",
        "是的",
        "收到谢谢",
        "好的谢谢",
        "明白了",
        "明白",
        "知道了",
        "没问题",
        "辛苦了",
        "再见",
        "拜拜",
        "哈哈",
        "哈哈哈",
        "嗯嗯",
        "哦哦",
        "行吧",
        "好嘞",
    }
)


def is_trivial_preturn_query(query: str) -> bool:
    """Return True when a user prompt should skip lightweight pre-turn recall."""
    stripped = (query or "").strip()
    if not stripped:
        return True

    for prefix in _SKIP_PREFIXES:
        if stripped.startswith(prefix):
            return True

    cleaned = _TRIVIAL_TRAILING_RE.sub("", stripped).casefold()
    if cleaned in _TRIVIAL_EXACT:
        return True

    parts = [p for p in _TRIVIAL_SPLIT_RE.split(cleaned) if p]
    if parts and all(part in _TRIVIAL_EXACT for part in parts):
        return True

    if stripped.startswith("/") and len(stripped.split()) == 1:
        return True

    if len(stripped) < 6 and not re.search(r"[/\\._-]", stripped):
        return not (_CJK_RUN_RE.search(stripped) and tokenize_cjk_bm25(stripped))

    return False


# ---- Per-Session Atomic State Store ---------------------------------------


def _default_session_state() -> dict[str, Any]:
    return {
        "last_input_hash": "",
        "injected_keys": {},
        "refreshed_keys": [],
        "recall_turn": 0,
        "turn_count": 0,
    }


def _prune_injected_keys(
    injected: dict[str, int], *, limit: int = MAX_INJECTED_KEYS
) -> dict[str, int]:
    if len(injected) <= limit:
        return injected
    ordered = sorted(injected.items(), key=lambda kv: (kv[1], kv[0]), reverse=True)
    return dict(ordered[:limit])


class PreTurnSessionStateStore:
    """Per-session atomic JSON state store under ``<context_dir>/.index/preturn_sessions/``."""

    def __init__(self, vault: NyxVault) -> None:
        self.vault = vault
        self.sessions_dir = vault.index_dir / PRETURN_SESSIONS_DIRNAME

    def state_path(self, session_id: str) -> Path:
        digest = hashlib.sha256((session_id or "default").encode("utf-8")).hexdigest()[:24]
        return self.sessions_dir / f"{digest}.json"

    def load(self, session_id: str) -> dict[str, Any]:
        """Load persisted session state without mutating disk."""
        base = _default_session_state()
        if self.sessions_dir.is_symlink():
            return base
        path = self.state_path(session_id)
        if path.is_symlink() or not path.is_file():
            return base
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return base
        if not isinstance(raw, dict):
            return base

        base["last_input_hash"] = str(raw.get("last_input_hash") or "")
        base["recall_turn"] = max(0, int(raw.get("recall_turn") or 0))
        base["turn_count"] = max(0, int(raw.get("turn_count") or 0))

        raw_injected = raw.get("injected_keys")
        if isinstance(raw_injected, dict):
            base["injected_keys"] = {
                str(k): int(v) if isinstance(v, (int, float)) else 0
                for k, v in raw_injected.items()
            }
        elif isinstance(raw_injected, list):
            base["injected_keys"] = {str(k): 0 for k in raw_injected if isinstance(k, str)}

        raw_refreshed = raw.get("refreshed_keys")
        if isinstance(raw_refreshed, list):
            base["refreshed_keys"] = [str(k) for k in raw_refreshed if isinstance(k, str)]
        return base

    def save(self, session_id: str, state: dict[str, Any]) -> None:
        """Atomically persist session state and prune oldest state files beyond MAX_STATE_FILES."""
        if self.vault.index_dir.is_symlink() or self.sessions_dir.is_symlink():
            return
        try:
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return

        payload = {
            "last_input_hash": str(state.get("last_input_hash") or ""),
            "injected_keys": _prune_injected_keys(dict(state.get("injected_keys", {}))),
            "refreshed_keys": sorted({str(k) for k in state.get("refreshed_keys", [])}),
            "recall_turn": max(0, int(state.get("recall_turn") or 0)),
            "turn_count": max(0, int(state.get("turn_count") or 0)),
        }
        target = self.state_path(session_id)
        if target.is_symlink():
            return
        tid = threading.get_ident()
        tmp_path = self.sessions_dir / f".{target.name}.{os.getpid()}.{tid}.tmp"
        try:
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, target)
        except OSError:
            with suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            return

        try:
            json_files = [
                p
                for p in self.sessions_dir.glob("*.json")
                if p.is_file() and not p.is_symlink()
            ]
            if len(json_files) > MAX_STATE_FILES:
                json_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                for stale in json_files[MAX_STATE_FILES:]:
                    stale.unlink(missing_ok=True)
        except OSError:
            pass

    def reset_session_state(self, session_id: str) -> bool:
        """Delete persisted state for ``session_id`` (used on context compaction or reset)."""
        if self.sessions_dir.is_symlink():
            return False
        target = self.state_path(session_id)
        if target.is_symlink() or not target.exists():
            return False
        try:
            target.unlink()
            return True
        except OSError:
            return False


# ---- XML Sanitization & Budget-Capped Rendering ---------------------------

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_RECALL_XML_TAG_RE = re.compile(r"</?\s*nyx_recall_context\b[^>]*>?", re.IGNORECASE)
_MULTI_WS_RE = re.compile(r"\s+")


def sanitize_recall_text(text: str) -> str:
    """Strip control characters and recursively neutralize ``<nyx_recall_context>`` tags."""
    if not text:
        return ""
    cleaned = _CONTROL_CHAR_RE.sub("", text)
    while True:
        updated = _RECALL_XML_TAG_RE.sub("", cleaned)
        if updated == cleaned:
            break
        cleaned = updated
    return _MULTI_WS_RE.sub(" ", cleaned).strip()


def _truncate_text(text: str, limit: int) -> tuple[str, bool]:
    if limit <= 0:
        return "", bool(text)
    if len(text) <= limit:
        return text, False
    if limit <= 3:
        return text[:limit], True
    return text[: limit - 3].rstrip() + "...", True


def _build_hit_snippet(doc: HybridCorpusDoc, *, max_chars: int) -> tuple[str, bool]:
    if doc.kind == "lesson" and (doc.trigger or doc.rule):
        if doc.trigger and doc.rule:
            raw = f"When: {doc.trigger} -> {doc.rule}"
        else:
            raw = doc.rule or doc.trigger
    else:
        raw = doc.body or doc.title
    sanitized = sanitize_recall_text(raw)
    return _truncate_text(sanitized, max_chars)


def _format_hit_tag(hit: PreTurnRecallHit) -> str:
    if hit.exact_id:
        base = "exact-id"
    elif hit.channels:
        base = "+".join(hit.channels)
    else:
        base = "recall"
    parts = [base]
    if hit.lifecycle_status == "stale":
        parts.append("stale")
    elif hit.lifecycle_status == "archived":
        parts.append("archived")
    if hit.refreshed:
        parts.append("refresh")
    return "|".join(parts)


def render_preturn_recall_xml(
    hits: Sequence[PreTurnRecallHit],
    *,
    scope: PreTurnRecallScope,
    max_chars: int,
    per_item_max_chars: int,
) -> tuple[str, list[PreTurnRecallHit], bool]:
    """Render compact, injection-safe ``<nyx_recall_context>`` XML within ``max_chars``."""
    if not hits or max_chars < 64:
        return "", [], False

    open_tag = f'<nyx_recall_context scope="{scope}">'
    close_tag = "</nyx_recall_context>"
    overhead = len(open_tag) + len(close_tag) + 2  # newlines around items
    body_budget = max_chars - overhead
    if body_budget < _MIN_SNIPPET_REMAINING_CHARS:
        return "", [], True

    lines: list[str] = []
    included_hits: list[PreTurnRecallHit] = []
    used = 0
    truncated = False

    for hit in hits:
        sep = 1 if lines else 0
        remaining = body_budget - used - sep
        if remaining < _MIN_SNIPPET_REMAINING_CHARS:
            truncated = True
            break

        tag = sanitize_recall_text(_format_hit_tag(hit))
        cite = sanitize_recall_text(hit.citation or hit.doc_id)
        title = sanitize_recall_text(hit.title)
        header = f"- [{tag}] `{cite}` {title}"

        if len(header) > remaining:
            clipped_header, _ = _truncate_text(sanitize_recall_text(header), remaining)
            lines.append(clipped_header)
            used += sep + len(clipped_header)
            included_hits.append(hit.model_copy(update={"snippet": ""}))
            truncated = True
            break

        snippet_clean = sanitize_recall_text(hit.snippet)
        item_line = header
        final_snippet = ""
        if snippet_clean:
            snippet_budget = min(per_item_max_chars, remaining - len(header) - 2)
            if snippet_budget >= 24:
                clipped_snip, was_clipped = _truncate_text(snippet_clean, snippet_budget)
                if was_clipped:
                    truncated = True
                if clipped_snip:
                    item_line = f"{header}: {clipped_snip}"
                    final_snippet = clipped_snip
            else:
                truncated = True

        item_line = sanitize_recall_text(item_line)
        lines.append(item_line)
        used += sep + len(item_line)
        included_hits.append(hit.model_copy(update={"snippet": final_snippet}))

    if not lines:
        return "", [], truncated

    rendered = "\n".join([open_tag, *lines, close_tag])
    return rendered, included_hits, truncated


# ---- Role Filtering & Optional Local Embedder Channel ---------------------


def _load_archived_project_slugs(vault: NyxVault) -> frozenset[str]:
    """Read-only lookup of archived project slugs from ``global.db`` (fail-open)."""
    global_db = vault.olympus_home / "global.db"
    if not global_db.is_file() or global_db.is_symlink():
        return frozenset()
    try:
        global_store = GlobalStore(global_db, read_only=True)
        projects = global_store.list_projects(include_archived=True)
        return frozenset(p.slug for p in projects if p.status == "archived")
    except (GlobalStoreError, OSError, sqlite3.Error, ValueError):
        return frozenset()


def _doc_allowed_for_role(doc: HybridCorpusDoc, policy: RoleRecallPolicy) -> bool:
    if doc.kind not in policy.allowed_kinds:
        return False
    if policy.council_only and doc.kind == "lesson" and doc.layer_class == "coding_or_toolchain":
        return False
    if policy.global_safety_policy_only and doc.scope == "global":
        doc_tags = {t.strip().lower() for t in doc.tags if t.strip()}
        if not (doc_tags & WORKER_GLOBAL_SAFETY_TAGS or doc.layer_class == "product_or_ruling"):
            return False
    return True


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / math.sqrt(na * nb)


def _run_embedder_channel(
    embedder: _TextEmbedder,
    query: str,
    docs: Sequence[HybridCorpusDoc],
    *,
    limit: int,
) -> list[ChannelCandidate]:
    if not docs:
        return []
    texts = [query, *[f"{d.title}\n{d.trigger}\n{d.rule}\n{d.body[:600]}" for d in docs]]
    try:
        vectors = embedder.embed(texts)
    except Exception:
        return []
    if len(vectors) != len(texts):
        return []

    q_vec = vectors[0]
    scored: list[tuple[float, str, HybridCorpusDoc]] = []
    for doc, vec in zip(docs, vectors[1:], strict=True):
        sim = _cosine_similarity(q_vec, vec)
        if sim > 0.15:
            scored.append((round(sim, 6), doc.doc_id, doc))
    scored.sort(key=lambda item: (-item[0], item[1]))

    candidates: list[ChannelCandidate] = []
    for rank, (score, _doc_id, doc) in enumerate(scored[:limit], start=1):
        candidates.append(
            ChannelCandidate(
                doc_id=doc.doc_id,
                entry_id=doc.entry_id,
                kind=doc.kind,
                title=doc.title,
                path=str(doc.path),
                channel="vector",
                rank=rank,
                raw_score=score,
                citation=doc.citation,
                project_slug=doc.project_slug,
                high_confidence=score >= 0.75,
                exact_id=False,
                allow_refresh=score >= 0.75,
                text_for_mmr=doc.mmr_text,
                mmr_tokens=doc.token_set,
                trigger=doc.trigger,
                rule=doc.rule,
                tags=doc.tags,
                source=doc.source,
            )
        )
    return candidates


def _append_preturn_event(
    vault: NyxVault,
    result: PreTurnRecallResult,
    *,
    now: datetime | None,
) -> None:
    events_path = vault.index_dir / PRETURN_EVENTS_FILENAME
    if vault.index_dir.is_symlink() or events_path.is_symlink():
        return
    try:
        vault.index_dir.mkdir(parents=True, exist_ok=True)
        ts = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = {"ts": ts, **result.to_event_payload()}
        with events_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        return


# ---- Main Entrypoint ------------------------------------------------------


def run_preturn_recall(
    vault: NyxVault,
    *,
    query: str,
    session_id: str,
    scope: PreTurnRecallScope,
    project_slug: str | None = None,
    excluded_project_slugs: Iterable[str] | None = None,
    config: PreTurnRecallConfig | None = None,
    read_only: bool = False,
    force: bool = False,
    bge_socket_path: str | Path | None = None,
    embedder: _TextEmbedder | None = None,
    now: datetime | None = None,
) -> PreTurnRecallResult:
    """Execute deterministic Pre-Turn Lightweight Recall with strict role boundaries."""
    started = time.perf_counter()
    policy = ROLE_RECALL_POLICIES.get(scope)
    if policy is None or not policy.allowed:
        # HARD DENY: zero vault reads, zero state writes, zero injection.
        return PreTurnRecallResult(
            session_id=session_id,
            scope=scope,
            project_slug=project_slug,
            query="",
            mode="denied_role",
            hits=[],
            latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            rendered_xml="",
            total_chars=0,
            truncated=False,
        )

    normalized_slug: str | None = None
    if project_slug is not None and project_slug.strip():
        try:
            normalized_slug = validate_project_slug(project_slug)
        except ProvisioningValidationError as exc:
            raise NyxMemoryError(str(exc)) from exc

    cfg = config or PreTurnRecallConfig(
        top_k=policy.top_k,
        max_results=policy.max_results,
        max_chars=policy.max_chars,
    )
    effective_max_results = min(cfg.max_results, policy.max_results)
    effective_top_k = min(cfg.top_k, policy.top_k)
    effective_max_chars = min(cfg.max_chars, policy.max_chars)
    cleaned_query = (query or "").strip()

    if is_trivial_preturn_query(cleaned_query):
        return PreTurnRecallResult(
            session_id=session_id,
            scope=scope,
            project_slug=normalized_slug,
            query=cleaned_query,
            mode="skipped_trivial",
            hits=[],
            latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            rendered_xml="",
            total_chars=0,
            truncated=False,
        )

    state_store = PreTurnSessionStateStore(vault)
    state = state_store.load(session_id)
    input_hash = hashlib.sha256(cleaned_query.encode("utf-8", errors="replace")).hexdigest()

    if not force and state.get("last_input_hash") == input_hash:
        return PreTurnRecallResult(
            session_id=session_id,
            scope=scope,
            project_slug=normalized_slug,
            query=cleaned_query,
            mode="skipped_duplicate",
            hits=[],
            latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            rendered_xml="",
            total_chars=0,
            truncated=False,
        )

    # Pipeline Channel 3 (optional local BGE UDS) BEFORE local corpus/BM25 work.
    archived_slugs = _load_archived_project_slugs(vault)
    if scope != "zeus" and normalized_slug is not None and normalized_slug in archived_slugs:
        normalized_slug = None

    effective_excluded: set[str] = set()
    if excluded_project_slugs is not None:
        for slug in excluded_project_slugs:
            cleaned_slug = str(slug).strip()
            if cleaned_slug:
                effective_excluded.add(cleaned_slug)
    if scope != "zeus":
        effective_excluded.update(archived_slugs)
    elif excluded_project_slugs is None:
        effective_excluded.update(s for s in archived_slugs if s != normalized_slug)

    effective_global_only = normalized_slug is None and scope != "zeus"

    resolved_sock = resolve_bge_socket_path(
        vault,
        explicit_socket_path=(
            bge_socket_path if bge_socket_path is not None else cfg.bge_socket_path
        ),
    )
    pool_limit = max(6, effective_max_results * 3, effective_top_k * 3)
    pending_bge = start_bge_uds_query(
        resolved_sock,
        cleaned_query,
        project_slug=normalized_slug,
        top_k=pool_limit,
        timeout_s=cfg.bge_hot_timeout_s,
    )

    try:
        all_docs = load_hybrid_corpus(
            vault,
            allowed_kinds=policy.allowed_kinds,
            project_slug=normalized_slug,
            include_global=policy.include_global,
            global_only=effective_global_only,
            excluded_project_slugs=effective_excluded or None,
            read_only=read_only,
            use_cache=True,
        )
        role_docs = [doc for doc in all_docs if _doc_allowed_for_role(doc, policy)]

        lifecycle_path = vault.index_dir / DEFAULT_LIFECYCLE_FILENAME
        lifecycle_records = load_lifecycle_stats(lifecycle_path)
        lifecycle_status_by_key: dict[str, LifecycleStatus] = {}
        searchable_docs: list[HybridCorpusDoc] = []

        for doc in role_docs:
            rec = lifecycle_records.get(doc.doc_id) or lifecycle_records.get(doc.entry_id)
            resolved_status, _source, _unused = resolve_entry_lifecycle(
                fm_status=doc.fm_status,
                superseded_by=doc.superseded_by,
                deprecated_reason=doc.deprecated_reason,
                updated_at=doc.updated_at,
                mtime_epoch=doc.mtime_epoch,
                record=rec,
                stale_after_days=cfg.stale_after_days,
                now=now,
            )
            lifecycle_status_by_key[doc.doc_id] = resolved_status
            lifecycle_status_by_key[doc.entry_id] = resolved_status
            if resolved_status != "archived":
                searchable_docs.append(doc)

        docs_by_id = {doc.doc_id: doc for doc in searchable_docs}
        docs_by_entry_id = {doc.entry_id: doc for doc in searchable_docs}

        # Channel 1: Verbatim Signatures + Exact IDs
        sig_hits = search_signatures(cleaned_query, searchable_docs, limit=pool_limit)
        sig_candidates: list[ChannelCandidate] = []
        for rank, sh in enumerate(sig_hits, start=1):
            doc = docs_by_id[sh.doc_id]
            sig_candidates.append(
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
                    trigger=doc.trigger,
                    rule=doc.rule,
                    tags=doc.tags,
                    source=doc.source,
                )
            )

        # Channel 2: CJK 2-gram + Code Identifier BM25
        bm25_hits = search_bm25(
            cleaned_query,
            searchable_docs,
            project_slug=normalized_slug,
            limit=pool_limit,
            require_min_match=True,
        )
        bm25_candidates: list[ChannelCandidate] = []
        for rank, bh in enumerate(bm25_hits, start=1):
            doc = docs_by_id[bh.doc_id]
            bm25_candidates.append(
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
                    trigger=doc.trigger,
                    rule=doc.rule,
                    tags=doc.tags,
                    source=doc.source,
                )
            )
    finally:
        bge_resp, bge_fallback_reason = finish_bge_uds_query(pending_bge)

    bge_used = bge_resp is not None
    bge_candidates: list[ChannelCandidate] = []
    if bge_resp is not None:
        raw_hits = bge_resp.get("hits", [])
        if isinstance(raw_hits, list):
            for rank, raw_hit in enumerate(raw_hits, start=1):
                if not isinstance(raw_hit, Mapping):
                    continue
                raw_doc_id = str(raw_hit.get("doc_id") or raw_hit.get("key") or "").strip()
                raw_entry_id = str(raw_hit.get("entry_id") or raw_hit.get("id") or "").strip()
                matched_doc = docs_by_id.get(raw_doc_id) or docs_by_entry_id.get(raw_entry_id)
                if matched_doc is None:
                    # Strictly enforce role, scope, project, and archive isolation!
                    continue
                try:
                    raw_score = float(raw_hit.get("score") or 0.0)
                except (TypeError, ValueError):
                    raw_score = 0.0
                high_conf = bool(raw_hit.get("high_confidence", False)) or raw_score >= 0.75
                bge_candidates.append(
                    ChannelCandidate(
                        doc_id=matched_doc.doc_id,
                        entry_id=matched_doc.entry_id,
                        kind=matched_doc.kind,
                        title=matched_doc.title,
                        path=str(matched_doc.path),
                        channel="bge_uds",
                        rank=rank,
                        raw_score=raw_score,
                        citation=matched_doc.citation,
                        project_slug=matched_doc.project_slug,
                        high_confidence=high_conf,
                        exact_id=False,
                        allow_refresh=high_conf,
                        text_for_mmr=matched_doc.mmr_text,
                        mmr_tokens=matched_doc.token_set,
                        trigger=matched_doc.trigger,
                        rule=matched_doc.rule,
                        tags=matched_doc.tags,
                        source=matched_doc.source,
                    )
                )

    candidates_by_channel: dict[str, Sequence[ChannelCandidate]] = {
        "signature": sig_candidates,
        "bge_uds": bge_candidates,
        "bm25": bm25_candidates,
    }
    if not bge_used and embedder is not None and searchable_docs:
        vec_candidates = _run_embedder_channel(
            embedder, cleaned_query, searchable_docs, limit=pool_limit
        )
        if vec_candidates:
            candidates_by_channel["vector"] = vec_candidates

    fused = fuse_rrf(
        candidates_by_channel,
        k=cfg.rrf_k,
        min_score=cfg.min_rrf_score,
        vector_solo_min_raw=cfg.vector_solo_min_score,
        lifecycle_status_by_key=lifecycle_status_by_key,
        stale_decay=cfg.stale_decay,
        include_archived=False,
    )
    mmr_selected = select_mmr(
        fused,
        limit=max(effective_max_results, effective_top_k),
        lambda_param=cfg.mmr_lambda,
        dup_threshold=cfg.mmr_dup_threshold,
    )

    recall_turn = int(state.get("recall_turn") or 0) + 1
    state["recall_turn"] = recall_turn
    state["turn_count"] = int(state.get("turn_count") or 0) + 1
    state["last_input_hash"] = input_hash

    injected_keys: dict[str, int] = dict(state.get("injected_keys", {}))
    refreshed_keys: set[str] = set(state.get("refreshed_keys", []))
    refresh_interval = max(1, cfg.refresh_interval_turns)

    dedup_skipped = 0
    selected_hits: list[PreTurnRecallHit] = []
    snippet_truncated = False

    for cand in mmr_selected:
        if len(selected_hits) >= effective_max_results:
            break
        is_refreshed = False
        if cand.doc_id in injected_keys:
            last_turn = int(injected_keys[cand.doc_id])
            can_refresh = (
                cand.high_confidence
                and (recall_turn - last_turn) >= refresh_interval
                and cand.doc_id not in refreshed_keys
            )
            if not can_refresh:
                dedup_skipped += 1
                continue
            is_refreshed = True

        doc = docs_by_id[cand.doc_id]
        snippet, was_clipped = _build_hit_snippet(doc, max_chars=cfg.per_item_max_chars)
        if was_clipped:
            snippet_truncated = True

        selected_hits.append(
            PreTurnRecallHit(
                doc_id=cand.doc_id,
                entry_id=cand.entry_id,
                kind=cand.kind,
                title=cand.title,
                path=cand.path,
                citation=cand.citation,
                project_slug=cand.project_slug,
                lifecycle_status=cand.lifecycle_status,
                score=cand.rrf_score,
                channels=list(cand.channels),
                high_confidence=cand.high_confidence,
                exact_id=cand.exact_id,
                refreshed=is_refreshed,
                snippet=snippet,
            )
        )

    rendered_xml, final_hits, render_truncated = render_preturn_recall_xml(
        selected_hits,
        scope=scope,
        max_chars=effective_max_chars,
        per_item_max_chars=cfg.per_item_max_chars,
    )

    refreshed_count = 0
    for hit in final_hits:
        injected_keys[hit.doc_id] = recall_turn
        if hit.refreshed:
            refreshed_keys.add(hit.doc_id)
            refreshed_count += 1

    state["injected_keys"] = injected_keys
    state["refreshed_keys"] = sorted(refreshed_keys)

    if not read_only:
        state_store.save(session_id, state)

    if not final_hits:
        mode: PreTurnRecallMode = "skipped_empty"
    elif bge_used or ("vector" in candidates_by_channel):
        mode = "hybrid_3ch"
    else:
        mode = "offline_2ch"

    if final_hits and not read_only and cfg.record_telemetry:
        record_lifecycle_hits(
            lifecycle_path,
            [(h.doc_id, h.entry_id, h.kind) for h in final_hits],
            now=now,
            stale_after_days=cfg.stale_after_days,
            read_only=read_only,
            record_telemetry=cfg.record_telemetry,
        )

    result = PreTurnRecallResult(
        session_id=session_id,
        scope=scope,
        project_slug=normalized_slug,
        query=cleaned_query,
        mode=mode,
        hits=final_hits,
        dedup_skipped=dedup_skipped,
        refreshed_count=refreshed_count,
        bge_used=bge_used,
        bge_fallback_reason=bge_fallback_reason,
        latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
        rendered_xml=rendered_xml,
        total_chars=len(rendered_xml),
        truncated=snippet_truncated or render_truncated,
    )

    if not read_only and cfg.record_telemetry:
        _append_preturn_event(vault, result, now=now)

    return result

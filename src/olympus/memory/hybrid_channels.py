"""Three-channel hybrid recall primitives: Signatures, CJK 2-gram BM25, and optional BGE UDS."""

from __future__ import annotations

import json
import math
import os
import re
import socket
import stat
import threading
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from olympus.core.provisioning_rules import (
    ProvisioningValidationError,
    validate_project_slug,
)
from olympus.memory.contracts import (
    LessonLayerClass,
    NyxMemoryError,
    classify_lesson_layer,
    validate_lesson_id,
)
from olympus.memory.lifecycle import parse_frontmatter_lifecycle, strip_frontmatter
from olympus.memory.vault import NyxVault, parse_lesson_markdown

HYBRID_CORPUS_CACHE_FILENAME = "nyx_hybrid_corpus_cache.json"
_CORPUS_CACHE_VERSION = 1
DEFAULT_MAX_BODY_CHARS = 900

# ---- Channel 1: Verbatim Signatures & Exact IDs ---------------------------

_EXACT_LESSON_ID_RE = re.compile(r"\bL-\d{8}-[a-z0-9-]+\b")
_EXACT_CARD_ID_RE = re.compile(r"\bC-[a-z0-9-]+\b")
_EXACT_RECORD_ID_RE = re.compile(r"\bR-[A-Z0-9]+(?:-[A-Z0-9]+)+\b")
_EXACT_PHILOSOPHY_ID_RE = re.compile(r"\bP-[a-z0-9-]+\b")

_FILE_OR_LIB_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])"
    r"[A-Za-z0-9_+-]+\.(?:so(?:\.[0-9]+)*|dll|dylib|whl|toml|yaml|yml|json|mjs|cjs|py|ts|tsx|sh|service)"
    r"(?![A-Za-z0-9_.-])"
)
_REPO_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])"
    r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8}"
    r"(?![A-Za-z0-9_.-])"
)
_DOTTED_SYMBOL_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){2,}(?![A-Za-z0-9_.-])"
)
_EXCEPTION_RE = re.compile(
    r"\b[A-Z][A-Za-z0-9]*(?:Error|Exception|Fault|Failure|Timeout|Warning)\b"
)
_ERRNO_MACRO_RE = re.compile(
    r"\b(?:E[A-Z]{3,}[A-Z0-9_]*|SIG[A-Z0-9]{2,}|CUDA_ERROR_[A-Z0-9_]+|NCCL_[A-Z0-9_]+"
    r"|ERR_[A-Z0-9_]+|CERT_[A-Z0-9_]+|OOM_KILLED)\b"
)
_PCI_ID_RE = re.compile(r"(?<![0-9a-fA-F:])[0-9a-fA-F]{4}:[0-9a-fA-F]{4}(?![0-9a-fA-F:])")
_HEX_CODE_RE = re.compile(r"\b0x[0-9a-fA-F]{4,}\b")
_CLI_FLAG_RE = re.compile(r"(?<![A-Za-z0-9-])--[a-z][a-z0-9-]{2,}\b")
_TRIVIAL_CLI_FLAGS = frozenset(
    {"--help", "--version", "--json", "--verbose", "--quiet", "--debug"}
)
_ENV_VAR_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,}(?:_[A-Z0-9]{2,})+\b")
_HTTP_STATUS_RE = re.compile(
    r"(?<![A-Za-z0-9._:/-])"
    r"(400|401|403|404|408|409|413|422|429|500|502|503|504)"
    r"(?![A-Za-z0-9._:/-])"
    r"(?!\s*(?:ms|sec|secs|s|kb|mb|gb|tb|px|chars|char|bytes|byte|lines|rows|steps|epochs|items|files|tokens|ports|days|hours|mins)\b)",
    re.IGNORECASE,
)
_UNIT_AFTER_NUM_RE = re.compile(
    r"^\s*(?:ms|sec|secs|s|kb|mb|gb|tb|px|chars|char|bytes|byte|lines|rows|steps|epochs|items|files|tokens|ports|days|hours|mins)\b",
    re.IGNORECASE,
)
_ERRNO_IGNORE = frozenset(
    {"EXIT", "ELSE", "EXEC", "EVAL", "ENUM", "EDIT", "ECHO", "ENVS", "EXPR", "EACH"}
)

_MAX_SIG_QUERY_CHARS = 4096
DEFAULT_MAX_SIGNATURES = 32

# ---- Channel 2: CJK 2-gram + Code Identifier BM25 -------------------------

_MAX_BM25_QUERY_CHARS = 4096
_MAX_BM25_QUERY_TERMS = 64
_BM25_SPAN_RE = re.compile(
    r"--[A-Za-z][A-Za-z0-9_-]{1,}"
    r"|[A-Za-z0-9][A-Za-z0-9_./:-]*[A-Za-z0-9]"
    r"|[A-Za-z]{2,}"
    r"|[\u4e00-\u9fff]{2,}"
)
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+")
_SUBPART_SPLIT_RE = re.compile(r"[_./:-]+")

BM25_STOPWORDS: frozenset[str] = frozenset(
    {
        # English glue words
        "am",
        "an",
        "as",
        "at",
        "be",
        "by",
        "do",
        "go",
        "he",
        "if",
        "in",
        "is",
        "it",
        "me",
        "my",
        "no",
        "of",
        "on",
        "or",
        "so",
        "to",
        "up",
        "us",
        "we",
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "what",
        "when",
        "where",
        "which",
        "how",
        "why",
        "can",
        "could",
        "should",
        "would",
        "will",
        "are",
        "was",
        "were",
        "been",
        "being",
        "have",
        "has",
        "had",
        "did",
        "does",
        "not",
        "but",
        "all",
        "any",
        "into",
        "onto",
        "over",
        "under",
        "about",
        "after",
        "before",
        "then",
        "than",
        "just",
        "also",
        "very",
        "some",
        "more",
        "most",
        "only",
        "here",
        "there",
        "their",
        "them",
        "they",
        "your",
        "please",
        "help",
        "need",
        "want",
        "make",
        "check",
        "look",
        "show",
        "tell",
        "give",
        "use",
        "using",
        "used",
        "get",
        "got",
        "set",
        "run",
        "see",
        "try",
        "out",
        "off",
        "file",
        "files",
        "code",
        "short",
        "write",
        # Chinese function bigrams
        "一下",
        "一个",
        "这个",
        "那个",
        "什么",
        "怎么",
        "如何",
        "为什么",
        "为何",
        "可以",
        "需要",
        "帮我",
        "看看",
        "现在",
        "如果",
        "已经",
        "因为",
        "所以",
        "然后",
        "或者",
        "但是",
        "我们",
        "你们",
        "他们",
        "还是",
        "就是",
        "不是",
        "没有",
        "这样",
        "那样",
        "这里",
        "那里",
        "请问",
        "能否",
        "应该",
        "是否",
        "今天",
        "明天",
        "昨天",
        "时候",
        "地方",
        "东西",
        "比较",
        "非常",
        "真的",
        "觉得",
        "关于",
        "一起",
    }
)

# ---- Channel 3: Optional Local BGE UDS Client -----------------------------

_MAX_BGE_RESPONSE_BYTES = 131_072
_BGE_READ_CHUNK_BYTES = 16_384


# ---- Dataclasses -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HybridCorpusDoc:
    """In-memory corpus document with precomputed BM25 term stats and lifecycle metadata."""

    doc_id: str
    entry_id: str
    kind: str
    title: str
    path: Path
    citation: str
    scope: str
    project_slug: str | None
    tags: tuple[str, ...]
    trigger: str
    rule: str
    section: str
    body: str
    tf: Mapping[str, float]
    doc_len: float
    meta_terms: frozenset[str]
    tag_terms: frozenset[str]
    token_set: frozenset[str]
    fm_status: str
    superseded_by: str
    deprecated_reason: str
    updated_at: str
    mtime_epoch: float
    layer_class: LessonLayerClass = "general"
    source: str = "memory"

    @property
    def mmr_text(self) -> str:
        parts = [self.title, " ".join(self.tags), self.trigger, self.rule, self.body[:800]]
        return " ".join(p for p in parts if p)


@dataclass(frozen=True, slots=True)
class ExtractedSignature:
    """Single verbatim signature extracted from a query."""

    value: str
    category: str
    weight: float


@dataclass(frozen=True, slots=True)
class SignatureHit:
    """Document match produced by Channel 1 (exact IDs and verbatim signatures)."""

    doc_id: str
    entry_id: str
    kind: str
    title: str
    path: Path
    citation: str
    project_slug: str | None
    score: float
    matched_signatures: tuple[str, ...]
    exact_id: bool = False
    allow_refresh: bool = True


@dataclass(frozen=True, slots=True)
class Bm25Hit:
    """Document match produced by Channel 2 (CJK 2-gram + code identifier BM25)."""

    doc_id: str
    entry_id: str
    kind: str
    title: str
    path: Path
    citation: str
    project_slug: str | None
    score: float


# ---- Channel 2 Tokenization & Field-Weighted BM25 -------------------------


def _is_valid_ascii_token(token: str) -> bool:
    if len(token) < 2 or token in BM25_STOPWORDS:
        return False
    return not (token.isdigit() and len(token) < 3)


def _is_compound_token(token: str) -> bool:
    return any(ch in token for ch in ("_", ".", "/", "-", ":"))


def tokenize_cjk_bm25(text: str) -> list[str]:
    """Tokenize text into BM25 terms: CLI flags, compound/camel identifiers, and CJK 2-grams."""
    if not text:
        return []

    tokens: list[str] = []
    for match in _BM25_SPAN_RE.finditer(text):
        raw = match.group(0)
        if not raw:
            continue

        if "\u4e00" <= raw[0] <= "\u9fff":
            run_len = len(raw)
            for idx in range(run_len - 1):
                bigram = raw[idx : idx + 2]
                if bigram not in BM25_STOPWORDS:
                    tokens.append(bigram)
            continue

        lower = raw.lower()
        emitted_in_span: set[str] = set()

        if _is_valid_ascii_token(lower):
            tokens.append(lower)
            emitted_in_span.add(lower)

        delim_parts = (
            _SUBPART_SPLIT_RE.split(raw.lstrip("-")) if _is_compound_token(raw) else [raw]
        )
        for part in delim_parts:
            if not part:
                continue
            part_lower = part.lower()
            if part_lower not in emitted_in_span and _is_valid_ascii_token(part_lower):
                tokens.append(part_lower)
                emitted_in_span.add(part_lower)

            if any(c.isupper() for c in part) and any(c.islower() for c in part):
                for sub in _CAMEL_SPLIT_RE.findall(part):
                    sub_lower = sub.lower()
                    if sub_lower not in emitted_in_span and _is_valid_ascii_token(sub_lower):
                        tokens.append(sub_lower)
                        emitted_in_span.add(sub_lower)

    return tokens


def build_doc_bm25_fields(
    *,
    entry_id: str,
    title: str,
    tags: Sequence[str],
    trigger: str,
    section: str,
    rule: str,
    body: str,
) -> tuple[dict[str, float], float, frozenset[str], frozenset[str], frozenset[str]]:
    """Compute weighted BM25 term frequencies, doc length, and term sets."""
    tf: dict[str, float] = {}
    meta_terms: set[str] = set()
    tag_terms: set[str] = set()

    for tok in tokenize_cjk_bm25(f"{entry_id} {title}"):
        tf[tok] = tf.get(tok, 0.0) + 3.0
        meta_terms.add(tok)

    if tags:
        for tok in tokenize_cjk_bm25(" ".join(tags)):
            tf[tok] = tf.get(tok, 0.0) + 2.5
            meta_terms.add(tok)
            tag_terms.add(tok)

    if trigger:
        for tok in tokenize_cjk_bm25(trigger):
            tf[tok] = tf.get(tok, 0.0) + 2.5
            meta_terms.add(tok)

    if section:
        for tok in tokenize_cjk_bm25(section):
            tf[tok] = tf.get(tok, 0.0) + 1.2

    combined_body = f"{rule}\n{body}".strip() if rule or body else ""
    if combined_body:
        for tok in tokenize_cjk_bm25(combined_body):
            tf[tok] = tf.get(tok, 0.0) + 1.0

    doc_len = max(1.0, sum(tf.values()))
    token_set = frozenset(tf.keys())
    return tf, doc_len, frozenset(meta_terms), frozenset(tag_terms), token_set


def search_bm25(
    query: str,
    docs: Sequence[HybridCorpusDoc],
    *,
    project_slug: str | None = None,
    limit: int = 8,
    k1: float = 1.5,
    b: float = 0.75,
    min_score: float = 1.8,
    min_single_term_score: float = 0.8,
    require_min_match: bool = True,
) -> list[Bm25Hit]:
    """Rank corpus documents via field-weighted Okapi BM25 over identifiers and CJK 2-grams."""
    if not docs or limit <= 0:
        return []

    bounded_query = (
        f"{query[:3072]}\n{query[-1024:]}"
        if len(query) > _MAX_BM25_QUERY_CHARS
        else query
    )
    raw_q_tokens = tokenize_cjk_bm25(bounded_query)
    if not raw_q_tokens:
        return []

    q_terms = list(dict.fromkeys(raw_q_tokens))[:_MAX_BM25_QUERY_TERMS]
    n_docs = len(docs)
    effective_n = max(n_docs, 3)

    df: Counter[str] = Counter()
    for doc in docs:
        for term in q_terms:
            if term in doc.tf:
                df[term] += 1

    avgdl = max(1.0, sum(doc.doc_len for doc in docs) / float(n_docs))
    single_term_query = len(q_terms) == 1
    normalized_project = project_slug.casefold() if project_slug else ""

    scored: list[tuple[float, str, HybridCorpusDoc]] = []
    for doc in docs:
        score = 0.0
        matched = 0
        meta_matched = 0
        tag_matched = 0
        compound_matched = 0

        for term in q_terms:
            freq = doc.tf.get(term, 0.0)
            if freq <= 0.0:
                continue
            matched += 1
            if term in doc.meta_terms:
                meta_matched += 1
            if term in doc.tag_terms:
                tag_matched += 1
            if _is_compound_token(term):
                compound_matched += 1

            doc_freq = df[term]
            idf = math.log(1.0 + (effective_n - doc_freq + 0.5) / (doc_freq + 0.5))
            denom = freq + k1 * (1.0 - b + b * (doc.doc_len / avgdl))
            score += idf * ((freq * (k1 + 1.0)) / denom)

        if matched == 0:
            continue

        if single_term_query:
            if score < min_single_term_score:
                continue
            if meta_matched == 0 and score < max(1.4, min_single_term_score):
                continue
        elif require_min_match:
            if tag_matched >= 1 or compound_matched >= 1:
                if score < max(1.1, min_single_term_score):
                    continue
            elif matched < 2 or score < min_score:
                continue
        else:
            if score < min_single_term_score:
                continue
            if matched < 2 and meta_matched < 1 and compound_matched < 1:
                continue

        if normalized_project and (
            (doc.project_slug and doc.project_slug.casefold() == normalized_project)
            or (doc.section and doc.section.casefold() in normalized_project)
        ):
            score *= 1.15

        scored.append((round(score, 4), doc.doc_id, doc))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [
        Bm25Hit(
            doc_id=doc.doc_id,
            entry_id=doc.entry_id,
            kind=doc.kind,
            title=doc.title,
            path=doc.path,
            citation=doc.citation,
            project_slug=doc.project_slug,
            score=score,
        )
        for score, _doc_id, doc in scored[:limit]
    ]


# ---- Corpus Loader + mtime/size-Validated JSON Cache ----------------------


def _load_corpus_cache(cache_path: Path) -> dict[str, dict[str, Any]]:
    if cache_path.is_symlink() or not cache_path.is_file():
        return {}
    try:
        raw = json.loads(cache_path.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict) or raw.get("version") != _CORPUS_CACHE_VERSION:
        return {}
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return {}
    valid: dict[str, dict[str, Any]] = {}
    for k, v in entries.items():
        if (
            isinstance(k, str)
            and isinstance(v, dict)
            and isinstance(v.get("mtime_ns"), int)
            and isinstance(v.get("size"), int)
            and isinstance(v.get("meta_fp"), str)
            and isinstance(v.get("title"), str)
            and isinstance(v.get("body"), str)
            and isinstance(v.get("tf"), dict)
            and isinstance(v.get("doc_len"), (int, float))
            and isinstance(v.get("meta_terms"), list)
            and isinstance(v.get("tag_terms"), list)
            and isinstance(v.get("fm_status"), str)
            and isinstance(v.get("superseded_by"), str)
            and isinstance(v.get("deprecated_reason"), str)
            and isinstance(v.get("updated_at"), str)
        ):
            valid[k] = v
    return valid


def _save_corpus_cache_atomic(cache_path: Path, entries: dict[str, dict[str, Any]]) -> None:
    if cache_path.is_symlink():
        return
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tid = threading.get_ident()
        tmp_path = cache_path.with_name(f".{cache_path.name}.{os.getpid()}.{tid}.tmp")
        payload = {"version": _CORPUS_CACHE_VERSION, "entries": entries}
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(tmp_path, cache_path)
    except OSError:
        return


def _extract_heading_title(body: str, fallback: str) -> str:
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            heading = stripped[2:].strip()
            if heading:
                return heading[:140]
    return fallback


def _build_or_reuse_corpus_doc(
    *,
    doc_id: str,
    entry_id: str,
    kind: str,
    path: Path,
    citation: str,
    default_scope: str,
    default_project_slug: str | None,
    default_title: str,
    default_section: str,
    max_body_chars: int,
    cached: Mapping[str, dict[str, Any]],
    updated_cache: dict[str, dict[str, Any]],
) -> tuple[HybridCorpusDoc | None, bool]:
    """Load one Markdown file into HybridCorpusDoc, reusing cache on (mtime_ns, size, meta_fp)."""
    if path.is_symlink() or not path.is_file():
        return None, False
    try:
        st = path.stat()
        mtime_ns = st.st_mtime_ns
        size = st.st_size
        mtime_epoch = float(st.st_mtime)
    except OSError:
        return None, False

    meta_fp = f"{doc_id}|{kind}|{max_body_chars}|{default_project_slug or ''}"
    hit = cached.get(doc_id)
    if (
        hit is not None
        and hit["mtime_ns"] == mtime_ns
        and hit["size"] == size
        and hit["meta_fp"] == meta_fp
    ):
        updated_cache[doc_id] = hit
        tf = {str(k): float(v) for k, v in hit["tf"].items()}
        return (
            HybridCorpusDoc(
                doc_id=doc_id,
                entry_id=str(hit.get("entry_id") or entry_id),
                kind=kind,
                title=hit["title"],
                path=path,
                citation=citation,
                scope=str(hit.get("scope") or default_scope),
                project_slug=(
                    str(hit["project_slug"])
                    if isinstance(hit.get("project_slug"), str) and hit["project_slug"]
                    else None
                ),
                tags=tuple(str(t) for t in hit.get("tags", ())),
                trigger=str(hit.get("trigger") or ""),
                rule=str(hit.get("rule") or ""),
                section=str(hit.get("section") or default_section),
                body=hit["body"],
                tf=tf,
                doc_len=float(hit["doc_len"]),
                meta_terms=frozenset(str(t) for t in hit["meta_terms"]),
                tag_terms=frozenset(str(t) for t in hit["tag_terms"]),
                token_set=frozenset(tf.keys()),
                fm_status=hit["fm_status"],
                superseded_by=hit["superseded_by"],
                deprecated_reason=hit["deprecated_reason"],
                updated_at=hit["updated_at"],
                mtime_epoch=mtime_epoch,
                layer_class=hit.get("layer_class", "general"),
                source=str(hit.get("source") or "memory"),
            ),
            False,
        )

    try:
        raw_text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, False

    fm_raw, stripped_body = strip_frontmatter(raw_text)
    fm_meta = parse_frontmatter_lifecycle(fm_raw)
    fm_status = fm_meta["status"]
    superseded_by = fm_meta["superseded_by"]
    deprecated_reason = fm_meta["deprecated_reason"]
    updated_at = fm_meta["updated_at"]

    title = default_title
    scope = default_scope
    project_slug = default_project_slug
    tags: tuple[str, ...] = ()
    trigger = ""
    rule = ""
    section = default_section
    layer_class: LessonLayerClass = "general"
    doc_source = "memory"

    if kind == "lesson":
        try:
            expected_id = validate_lesson_id(entry_id)
            record = parse_lesson_markdown(raw_text, expected_id=expected_id)
        except NyxMemoryError:
            return None, False
        title = record.title
        scope = record.scope
        project_slug = record.project_slug
        tags = tuple(record.tags)
        trigger = record.trigger
        rule = record.rule
        section = record.project_slug or "global"
        layer_class = classify_lesson_layer(record)
        doc_source = record.source
        if not superseded_by and record.superseded_by:
            superseded_by = record.superseded_by
        if not deprecated_reason:
            deprecated_reason = record.deprecated_reason or record.retired_reason or ""
        if not updated_at:
            updated_at = record.updated_at
        raw_body = record.body or stripped_body
    else:
        title = _extract_heading_title(stripped_body, default_title)
        raw_body = stripped_body

    body = raw_body.strip()
    if len(body) > max_body_chars:
        body = body[:max_body_chars]

    tf, doc_len, meta_terms, tag_terms, token_set = build_doc_bm25_fields(
        entry_id=entry_id,
        title=title,
        tags=tags,
        trigger=trigger,
        section=section,
        rule=rule,
        body=body,
    )

    updated_cache[doc_id] = {
        "mtime_ns": mtime_ns,
        "size": size,
        "meta_fp": meta_fp,
        "entry_id": entry_id,
        "title": title,
        "scope": scope,
        "project_slug": project_slug or "",
        "tags": list(tags),
        "trigger": trigger,
        "rule": rule,
        "section": section,
        "body": body,
        "tf": tf,
        "doc_len": doc_len,
        "meta_terms": sorted(meta_terms),
        "tag_terms": sorted(tag_terms),
        "fm_status": fm_status,
        "superseded_by": superseded_by,
        "deprecated_reason": deprecated_reason,
        "updated_at": updated_at,
        "layer_class": layer_class,
        "source": doc_source,
    }
    return (
        HybridCorpusDoc(
            doc_id=doc_id,
            entry_id=entry_id,
            kind=kind,
            title=title,
            path=path,
            citation=citation,
            scope=scope,
            project_slug=project_slug,
            tags=tags,
            trigger=trigger,
            rule=rule,
            section=section,
            body=body,
            tf=tf,
            doc_len=doc_len,
            meta_terms=meta_terms,
            tag_terms=tag_terms,
            token_set=token_set,
            fm_status=fm_status,
            superseded_by=superseded_by,
            deprecated_reason=deprecated_reason,
            updated_at=updated_at,
            mtime_epoch=mtime_epoch,
            layer_class=layer_class,
            source=doc_source,
        ),
        True,
    )


def load_hybrid_corpus(
    vault: NyxVault,
    *,
    allowed_kinds: frozenset[str] | None = None,
    project_slug: str | None = None,
    include_global: bool = True,
    global_only: bool = False,
    excluded_project_slugs: Iterable[str] | None = None,
    max_body_chars: int = DEFAULT_MAX_BODY_CHARS,
    read_only: bool = False,
    use_cache: bool = True,
) -> list[HybridCorpusDoc]:
    """Load Nyx vault Markdown truth files into HybridCorpusDoc with mtime/size caching.

    Writes ``.index/nyx_hybrid_corpus_cache.json`` ONLY when ``read_only=False`` and
    ``use_cache=True``. Never mutates original Markdown truth files.
    """
    vault._assert_no_symlinks(vault.context_dir)

    normalized_slug: str | None = None
    if project_slug is not None and project_slug.strip():
        try:
            normalized_slug = validate_project_slug(project_slug)
        except ProvisioningValidationError as exc:
            raise NyxMemoryError(str(exc)) from exc

    excluded_set: set[str] = set()
    if excluded_project_slugs is not None:
        for raw in excluded_project_slugs:
            cleaned = str(raw).strip()
            if cleaned and cleaned != normalized_slug:
                excluded_set.add(cleaned)

    cache_path = vault.index_dir / HYBRID_CORPUS_CACHE_FILENAME
    cached = _load_corpus_cache(cache_path) if use_cache else {}
    updated_cache: dict[str, dict[str, Any]] = dict(cached)
    dirty = False

    def _scope_allows(doc_project_slug: str | None) -> bool:
        if global_only:
            return doc_project_slug is None
        if doc_project_slug is not None and doc_project_slug in excluded_set:
            return False
        if normalized_slug is not None:
            if doc_project_slug is not None and doc_project_slug != normalized_slug:
                return False
            if doc_project_slug is None and not include_global:
                return False
        return True

    docs: list[HybridCorpusDoc] = []

    # 1. Profile (Tier 1)
    if (allowed_kinds is None or "profile" in allowed_kinds) and _scope_allows(None):
        doc, changed = _build_or_reuse_corpus_doc(
            doc_id="profile",
            entry_id="profile",
            kind="profile",
            path=vault.profile_path,
            citation="profile",
            default_scope="global",
            default_project_slug=None,
            default_title="Global User Profile",
            default_section="global",
            max_body_chars=max_body_chars,
            cached=cached,
            updated_cache=updated_cache,
        )
        dirty = dirty or changed
        if doc is not None:
            docs.append(doc)

    # 2. Project docs (Tier 2)
    if (
        (allowed_kinds is None or "project" in allowed_kinds)
        and vault.projects_dir.exists()
        and not vault.projects_dir.is_symlink()
    ):
        for slug in vault.list_project_slugs():
            if not _scope_allows(slug):
                continue
            doc, changed = _build_or_reuse_corpus_doc(
                doc_id=f"project:{slug}",
                entry_id=slug,
                kind="project",
                path=vault.project_path(slug),
                citation=f"project:{slug}",
                default_scope="project",
                default_project_slug=slug,
                default_title=f"Project Context ({slug})",
                default_section=slug,
                max_body_chars=max_body_chars,
                cached=cached,
                updated_cache=updated_cache,
            )
            dirty = dirty or changed
            if doc is not None:
                docs.append(doc)

    # 3. Lessons (Tier 3: active, stale, archived, retired)
    if (
        (allowed_kinds is None or "lesson" in allowed_kinds)
        and vault.lessons_dir.exists()
        and not vault.lessons_dir.is_symlink()
    ):
        for entry in sorted(vault.lessons_dir.iterdir()):
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.name == "INDEX.md" or entry.suffix != ".md":
                continue
            if not entry.stem.startswith("L-"):
                continue
            doc, changed = _build_or_reuse_corpus_doc(
                doc_id=f"lesson:{entry.stem}",
                entry_id=entry.stem,
                kind="lesson",
                path=entry,
                citation=f"lesson:{entry.stem}",
                default_scope="global",
                default_project_slug=None,
                default_title=entry.stem,
                default_section="global",
                max_body_chars=max_body_chars,
                cached=cached,
                updated_cache=updated_cache,
            )
            dirty = dirty or changed
            if doc is not None and _scope_allows(doc.project_slug):
                docs.append(doc)

    # 4. Optional references/*.md
    references_dir = vault.context_dir / "references"
    if (
        (allowed_kinds is None or "reference" in allowed_kinds)
        and references_dir.is_dir()
        and not references_dir.is_symlink()
        and _scope_allows(None)
    ):
        for entry in sorted(references_dir.iterdir()):
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.name == "INDEX.md" or entry.suffix != ".md":
                continue
            doc, changed = _build_or_reuse_corpus_doc(
                doc_id=f"ref:{entry.stem}",
                entry_id=entry.stem,
                kind="reference",
                path=entry,
                citation=f"ref:{entry.stem}",
                default_scope="global",
                default_project_slug=None,
                default_title=entry.stem,
                default_section="references",
                max_body_chars=max_body_chars,
                cached=cached,
                updated_cache=updated_cache,
            )
            dirty = dirty or changed
            if doc is not None:
                docs.append(doc)

    if use_cache and not read_only and dirty:
        _save_corpus_cache_atomic(cache_path, updated_cache)

    return docs


# ---- Channel 1: Verbatim Signatures & Exact IDs ---------------------------


def extract_exact_ids(text: str) -> list[str]:
    """Extract explicit knowledge IDs (L-*, C-*, R-*, P-*) in order of appearance."""
    if not text or not text.strip():
        return []
    found: list[str] = []
    seen: set[str] = set()
    for pattern in (
        _EXACT_LESSON_ID_RE,
        _EXACT_CARD_ID_RE,
        _EXACT_RECORD_ID_RE,
        _EXACT_PHILOSOPHY_ID_RE,
    ):
        for raw_id in pattern.findall(text):
            if raw_id not in seen:
                seen.add(raw_id)
                found.append(raw_id)
    return found


def extract_signatures(
    text: str,
    *,
    max_signatures: int = DEFAULT_MAX_SIGNATURES,
) -> list[ExtractedSignature]:
    """Extract verbatim error signatures, files/libs, paths, IDs, flags, env vars, HTTP codes."""
    if not text or not text.strip():
        return []

    bounded = (
        f"{text[-1024:]}\n{text[:3072]}"
        if len(text) > _MAX_SIG_QUERY_CHARS
        else text
    )

    found: list[ExtractedSignature] = []
    seen_lower: set[str] = set()

    def _add(raw_value: str, category: str, weight: float) -> None:
        key = raw_value.lower()
        if key in seen_lower:
            return
        seen_lower.add(key)
        found.append(ExtractedSignature(value=raw_value, category=category, weight=weight))

    for match in _REPO_PATH_RE.finditer(bounded):
        _add(match.group(0), "repo_path", 1.55)

    for match in _FILE_OR_LIB_RE.finditer(bounded):
        val = match.group(0)
        is_shared_lib = ".so" in val.lower() or val.lower().endswith((".dll", ".dylib"))
        _add(val, "file_or_lib", 1.65 if is_shared_lib else 1.35)

    for match in _PCI_ID_RE.finditer(bounded):
        _add(match.group(0), "hardware_id", 1.7)

    for match in _HEX_CODE_RE.finditer(bounded):
        _add(match.group(0), "hex_code", 1.5)

    for match in _DOTTED_SYMBOL_RE.finditer(bounded):
        _add(match.group(0), "dotted_symbol", 1.5)

    for match in _EXCEPTION_RE.finditer(bounded):
        _add(match.group(0), "exception", 1.4)

    for match in _ERRNO_MACRO_RE.finditer(bounded):
        val = match.group(0)
        if val not in _ERRNO_IGNORE:
            _add(val, "errno_macro", 1.5)

    for match in _ENV_VAR_RE.finditer(bounded):
        _add(match.group(0), "env_var", 1.35)

    for match in _CLI_FLAG_RE.finditer(bounded):
        val = match.group(0)
        if val.lower() not in _TRIVIAL_CLI_FLAGS:
            _add(val, "cli_flag", 1.25)

    for match in _HTTP_STATUS_RE.finditer(bounded):
        _add(match.group(1), "http_status", 1.2)

    if max_signatures > 0 and len(found) > max_signatures:
        found.sort(key=lambda item: -item.weight)
        found = found[:max_signatures]

    return found


def _compile_signature_pattern(sig: ExtractedSignature) -> re.Pattern[str]:
    escaped = re.escape(sig.value)
    if sig.category == "http_status":
        return re.compile(rf"(?<![A-Za-z0-9._:/-]){escaped}(?![A-Za-z0-9._:/-])")
    if sig.category == "cli_flag":
        return re.compile(rf"(?<![A-Za-z0-9-]){escaped}(?![A-Za-z0-9-])", re.IGNORECASE)
    return re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", re.IGNORECASE)


def _signature_matches_text(
    sig: ExtractedSignature,
    pattern: re.Pattern[str],
    text: str,
    *,
    sig_lower: str | None = None,
    text_lower: str | None = None,
) -> bool:
    if not text:
        return False
    needle = sig.value.lower() if sig_lower is None else sig_lower
    haystack_lower = text.lower() if text_lower is None else text_lower
    if needle not in haystack_lower:
        return False
    if sig.category == "http_status":
        for m in pattern.finditer(text):
            tail = text[m.end() : m.end() + 16]
            if not _UNIT_AFTER_NUM_RE.match(tail):
                return True
        return False
    return bool(pattern.search(text))


def search_signatures(
    query: str,
    docs: Sequence[HybridCorpusDoc],
    *,
    limit: int = 8,
) -> list[SignatureHit]:
    """Match explicit knowledge IDs and verbatim error/code/hardware signatures."""
    if not query.strip() or not docs or limit <= 0:
        return []

    hits: list[SignatureHit] = []
    seen_doc_ids: set[str] = set()

    # 1. Exact knowledge IDs take top priority (score=10.0, exact_id=True).
    exact_ids = extract_exact_ids(query)
    if exact_ids:
        docs_by_entry_id: dict[str, HybridCorpusDoc] = {}
        docs_by_stem: dict[str, HybridCorpusDoc] = {}
        for doc in docs:
            docs_by_entry_id.setdefault(doc.entry_id, doc)
            docs_by_stem.setdefault(doc.path.stem, doc)
        for exact_id in exact_ids:
            matched_doc = docs_by_entry_id.get(exact_id) or docs_by_stem.get(exact_id)
            if matched_doc is None:
                # Prefix match for reference/record/philosophy docs (e.g. C-foo -> C-foo-bar.md)
                for doc in docs:
                    if doc.entry_id.startswith(exact_id) or doc.path.stem.startswith(exact_id):
                        matched_doc = doc
                        break
            if matched_doc is None or matched_doc.doc_id in seen_doc_ids:
                continue
            seen_doc_ids.add(matched_doc.doc_id)
            hits.append(
                SignatureHit(
                    doc_id=matched_doc.doc_id,
                    entry_id=matched_doc.entry_id,
                    kind=matched_doc.kind,
                    title=matched_doc.title,
                    path=matched_doc.path,
                    citation=matched_doc.citation,
                    project_slug=matched_doc.project_slug,
                    score=10.0,
                    matched_signatures=(exact_id,),
                    exact_id=True,
                    allow_refresh=True,
                )
            )

    # 2. Verbatim technical signatures across metadata (3.0x) and body (2.0x), non-stacking.
    sigs = extract_signatures(query)
    if not sigs:
        return hits[:limit]

    compiled = [(sig, sig.value.lower(), _compile_signature_pattern(sig)) for sig in sigs]
    scored: list[tuple[float, str, HybridCorpusDoc, list[str]]] = []

    for doc in docs:
        if doc.doc_id in seen_doc_ids:
            continue
        meta_text = f"{doc.entry_id} {doc.title} {' '.join(doc.tags)} {doc.trigger} {doc.section}"
        body_text = f"{doc.rule}\n{doc.body}".strip()
        meta_lower = meta_text.lower()
        body_lower = body_text.lower() if body_text else ""

        total_score = 0.0
        matched: list[str] = []
        for sig, sig_lower, pattern in compiled:
            if _signature_matches_text(
                sig,
                pattern,
                meta_text,
                sig_lower=sig_lower,
                text_lower=meta_lower,
            ):
                total_score += 3.0 * sig.weight
                matched.append(sig.value)
            elif body_text and _signature_matches_text(
                sig,
                pattern,
                body_text,
                sig_lower=sig_lower,
                text_lower=body_lower,
            ):
                total_score += 2.0 * sig.weight
                matched.append(sig.value)

        if matched:
            scored.append((round(total_score, 4), doc.doc_id, doc, matched))

    scored.sort(key=lambda item: (-item[0], item[1]))
    for score, _doc_id, doc, matched in scored:
        if len(hits) >= limit:
            break
        hits.append(
            SignatureHit(
                doc_id=doc.doc_id,
                entry_id=doc.entry_id,
                kind=doc.kind,
                title=doc.title,
                path=doc.path,
                citation=doc.citation,
                project_slug=doc.project_slug,
                score=score,
                matched_signatures=tuple(matched),
                exact_id=False,
                allow_refresh=True,
            )
        )

    return hits[:limit]


# ---- Channel 3: Optional Local BGE UDS Client -----------------------------


def truncate_query_for_bge(query: str, *, max_chars: int = 480) -> str:
    """Bounded query truncation preserving head (~75%) and up to last 3 lines."""
    text = query.strip()
    if len(text) <= max_chars:
        return text

    if len(text) > 5120:
        head_lines = [line.strip() for line in text[:4096].splitlines() if line.strip()]
        tail_lines = [line.strip() for line in text[-1024:].splitlines() if line.strip()][-3:]
    else:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        head_lines = lines
        tail_lines = lines[-3:] if len(lines) > 3 else []

    head_budget = max(64, int(max_chars * 0.75))
    head_parts: list[str] = []
    head_len = 0
    seen: set[str] = set()
    for line in head_lines:
        if line in seen:
            continue
        sep = 1 if head_parts else 0
        if head_len + sep + len(line) > head_budget:
            remaining = head_budget - head_len - sep
            if remaining > 20 and not head_parts:
                head_parts.append(line[:remaining].rstrip())
                head_len += len(head_parts[-1])
            break
        head_parts.append(line)
        seen.add(line)
        head_len += sep + len(line)

    tail_budget = max(0, max_chars - head_len - (1 if head_parts else 0))
    tail_parts: list[str] = []
    tail_len = 0
    for line in tail_lines:
        if line in seen:
            continue
        sep = 1 if tail_parts else 0
        if tail_len + sep + len(line) > tail_budget:
            remaining = tail_budget - tail_len - sep
            if remaining > 20:
                tail_parts.append(line[:remaining].rstrip())
            break
        tail_parts.append(line)
        seen.add(line)
        tail_len += sep + len(line)

    combined = "\n".join(head_parts + tail_parts).strip()
    return (combined or text[:max_chars].strip())[:max_chars]


def resolve_bge_socket_path(
    vault: NyxVault,
    *,
    explicit_socket_path: str | Path | None = None,
) -> Path | None:
    """Resolve optional local BGE UDS socket path without spawning any daemon.

    Resolution order:
    1. Explicit ``explicit_socket_path``
    2. ``OLYMPUS_BGE_SOCKET`` environment variable
    3. ``KYMEM_BGE_SOCKET`` environment variable
    4. ``<vault.context_dir>/.index/bge_recall.sock``
    """
    if explicit_socket_path is not None:
        raw = str(explicit_socket_path).strip()
        if raw:
            return Path(raw).expanduser()
        return None

    for env_key in ("OLYMPUS_BGE_SOCKET", "KYMEM_BGE_SOCKET"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            return Path(env_val).expanduser()

    return vault.index_dir / "bge_recall.sock"


class BgeUdsPendingQuery:
    """In-flight UDS request allowing local BGE daemon work to overlap local Channel 1+2."""

    __slots__ = ("client", "deadline", "failed_reason")

    def __init__(
        self,
        *,
        client: socket.socket | None,
        deadline: float,
        failed_reason: str | None = None,
    ) -> None:
        self.client = client
        self.deadline = deadline
        self.failed_reason = failed_reason


def _read_unix_json_response(client: socket.socket, deadline: float) -> dict[str, Any]:
    buf = bytearray()
    while len(buf) < _MAX_BGE_RESPONSE_BYTES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out reading response from BGE UDS daemon")
        client.settimeout(remaining)
        chunk = client.recv(min(_BGE_READ_CHUNK_BYTES, _MAX_BGE_RESPONSE_BYTES - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
        nl_idx = buf.find(b"\n")
        if nl_idx != -1:
            line = bytes(buf[:nl_idx]).decode("utf-8", errors="replace").strip()
            parsed = json.loads(line)
            if not isinstance(parsed, dict):
                raise ValueError("BGE UDS response must be a JSON object")
            return parsed

    if not buf:
        raise OSError("Empty response from BGE UDS daemon")
    parsed = json.loads(bytes(buf).decode("utf-8", errors="replace").strip())
    if not isinstance(parsed, dict):
        raise ValueError("BGE UDS response must be a JSON object")
    return parsed


def start_bge_uds_query(
    socket_path: Path | None,
    query: str,
    *,
    project_slug: str | None = None,
    top_k: int = 6,
    timeout_s: float = 0.25,
) -> BgeUdsPendingQuery:
    """Initiate a bounded non-spawning UDS query to an existing local BGE recall socket."""
    if socket_path is None:
        return BgeUdsPendingQuery(client=None, deadline=0.0, failed_reason="socket_unconfigured")

    af_unix = getattr(socket, "AF_UNIX", None)
    if af_unix is None:
        return BgeUdsPendingQuery(client=None, deadline=0.0, failed_reason="af_unix_unsupported")

    try:
        st = os.lstat(socket_path)
    except FileNotFoundError:
        return BgeUdsPendingQuery(client=None, deadline=0.0, failed_reason="socket_missing")
    except OSError:
        return BgeUdsPendingQuery(client=None, deadline=0.0, failed_reason="socket_stat_error")

    if not stat.S_ISSOCK(st.st_mode):
        return BgeUdsPendingQuery(client=None, deadline=0.0, failed_reason="not_a_socket")

    payload = {
        "op": "query",
        "query": truncate_query_for_bge(query),
        "project_slug": project_slug or "",
        "top_k": max(1, int(top_k)),
    }
    encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    deadline = time.monotonic() + max(0.01, float(timeout_s))

    client = socket.socket(af_unix, socket.SOCK_STREAM)
    try:
        client.settimeout(max(0.01, deadline - time.monotonic()))
        client.connect(str(socket_path))
        client.sendall(encoded)
        with suppress(OSError):
            client.shutdown(socket.SHUT_WR)
        return BgeUdsPendingQuery(client=client, deadline=deadline)
    except ConnectionRefusedError:
        client.close()
        return BgeUdsPendingQuery(client=None, deadline=0.0, failed_reason="connection_refused")
    except TimeoutError:
        client.close()
        return BgeUdsPendingQuery(client=None, deadline=0.0, failed_reason="timeout")
    except OSError:
        client.close()
        return BgeUdsPendingQuery(client=None, deadline=0.0, failed_reason="connect_error")


def finish_bge_uds_query(
    pending: BgeUdsPendingQuery | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Complete an in-flight BGE UDS query, returning ``(response_dict, fallback_reason)``."""
    if pending is None:
        return None, "disabled"
    if pending.failed_reason is not None:
        return None, pending.failed_reason
    if pending.client is None:
        return None, "no_client"

    try:
        resp = _read_unix_json_response(pending.client, pending.deadline)
        if resp.get("ok") and not resp.get("degraded"):
            return resp, None
        reason = str(resp.get("error") or ("degraded" if resp.get("degraded") else "not_ok"))
        return None, reason
    except TimeoutError:
        return None, "timeout"
    except (ValueError, json.JSONDecodeError):
        return None, "invalid_json"
    except OSError:
        return None, "read_error"
    finally:
        with suppress(OSError):
            pending.client.close()

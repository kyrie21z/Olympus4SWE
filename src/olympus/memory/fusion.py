"""Reciprocal Rank Fusion (RRF), lifecycle decay, and Ochiai MMR deduplication."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from olympus.memory.contracts import LifecycleStatus

DEFAULT_RRF_K = 60
DEFAULT_RRF_WEIGHTS: Mapping[str, float] = {
    "signature": 1.6,
    "bge_uds": 1.0,
    "vector": 1.0,
    "bm25": 0.85,
    "fts5": 0.65,
    "grep": 0.35,
}
DEFAULT_RRF_MIN_SCORE = 0.012
DEFAULT_VECTOR_SOLO_MIN_SCORE = 0.60
DEFAULT_STALE_DECAY = 0.65
DEFAULT_MMR_LAMBDA = 0.7
DEFAULT_MMR_DUP_THRESHOLD = 0.85

_CHANNEL_ORDER: tuple[str, ...] = ("signature", "bge_uds", "vector", "bm25", "fts5", "grep")


@dataclass(frozen=True, slots=True)
class ChannelCandidate:
    """Single ranked hit from one recall channel."""

    doc_id: str
    entry_id: str
    kind: str
    title: str
    path: str
    channel: str
    rank: int
    raw_score: float
    citation: str = ""
    project_slug: str | None = None
    high_confidence: bool = False
    exact_id: bool = False
    allow_refresh: bool = False
    text_for_mmr: str = ""
    mmr_tokens: frozenset[str] | None = None
    snippet: str = ""
    trigger: str = ""
    rule: str = ""
    tags: tuple[str, ...] = ()
    source: str = "memory"
    status: str = "active"


@dataclass(frozen=True, slots=True)
class FusedCandidate:
    """Unified candidate after weighted multi-channel RRF fusion and lifecycle decay."""

    doc_id: str
    entry_id: str
    kind: str
    title: str
    path: str
    citation: str
    project_slug: str | None
    rrf_score: float
    pre_decay_score: float
    channels: tuple[str, ...]
    channel_scores: dict[str, float] = field(default_factory=dict)
    high_confidence: bool = False
    exact_id: bool = False
    allow_refresh: bool = False
    text_for_mmr: str = ""
    mmr_tokens: frozenset[str] | None = None
    lifecycle_status: LifecycleStatus = "active"
    snippet: str = ""
    trigger: str = ""
    rule: str = ""
    tags: tuple[str, ...] = ()
    source: str = "memory"
    status: str = "active"


def _normalize_lifecycle_status(raw: str | None) -> LifecycleStatus:
    lowered = (raw or "active").strip().lower()
    if lowered in ("archived", "retired"):
        return "archived"
    if lowered == "stale":
        return "stale"
    return "active"


@dataclass(slots=True)
class _FusionSlot:
    doc_id: str
    entry_id: str
    kind: str
    title: str
    path: str
    citation: str
    project_slug: str | None
    rrf_score: float
    channels: list[str]
    channel_scores: dict[str, float]
    high_confidence: bool
    exact_id: bool
    allow_refresh: bool
    text_for_mmr: str
    mmr_tokens: frozenset[str] | None
    snippet: str
    trigger: str
    rule: str
    tags: tuple[str, ...]
    source: str
    status: str


def fuse_rrf(
    candidates_by_channel: Mapping[str, Sequence[ChannelCandidate]],
    *,
    k: int = DEFAULT_RRF_K,
    weights: Mapping[str, float] | None = None,
    min_score: float = DEFAULT_RRF_MIN_SCORE,
    vector_solo_min_raw: float = DEFAULT_VECTOR_SOLO_MIN_SCORE,
    lifecycle_status_by_key: Mapping[str, str] | None = None,
    stale_decay: float = DEFAULT_STALE_DECAY,
    include_archived: bool = False,
    project_slug: str | None = None,
    project_boost: float = 0.0,
) -> list[FusedCandidate]:
    """Fuse ranked lists across recall channels via weighted RRF with lifecycle decay."""
    effective_k = max(1, int(k))
    resolved_weights = dict(DEFAULT_RRF_WEIGHTS)
    if weights:
        resolved_weights.update(weights)

    ordered_names = list(_CHANNEL_ORDER) + [
        name for name in candidates_by_channel if name not in _CHANNEL_ORDER
    ]

    acc: dict[str, _FusionSlot] = {}
    id_to_canonical_key: dict[str, str] = {}

    for channel_name in ordered_names:
        items = candidates_by_channel.get(channel_name, ())
        weight = float(resolved_weights.get(channel_name, 1.0))
        if weight <= 0.0:
            continue

        seen_in_channel: set[str] = set()
        for idx, cand in enumerate(items, start=1):
            rank = cand.rank if cand.rank >= 1 else idx
            canonical_key = id_to_canonical_key.get(cand.entry_id, cand.doc_id)
            if canonical_key in seen_in_channel:
                continue
            seen_in_channel.add(canonical_key)
            if cand.entry_id:
                id_to_canonical_key.setdefault(cand.entry_id, canonical_key)

            contribution = weight / float(effective_k + rank)
            slot = acc.get(canonical_key)
            if slot is None:
                acc[canonical_key] = _FusionSlot(
                    doc_id=canonical_key,
                    entry_id=cand.entry_id,
                    kind=cand.kind,
                    title=cand.title,
                    path=cand.path,
                    citation=cand.citation,
                    project_slug=cand.project_slug,
                    rrf_score=contribution,
                    channels=[channel_name],
                    channel_scores={channel_name: cand.raw_score},
                    high_confidence=cand.high_confidence,
                    exact_id=cand.exact_id,
                    allow_refresh=cand.allow_refresh,
                    text_for_mmr=cand.text_for_mmr or cand.title,
                    mmr_tokens=cand.mmr_tokens,
                    snippet=cand.snippet,
                    trigger=cand.trigger,
                    rule=cand.rule,
                    tags=cand.tags,
                    source=cand.source,
                    status=cand.status,
                )
            else:
                slot.rrf_score += contribution
                slot.channels.append(channel_name)
                slot.channel_scores[channel_name] = cand.raw_score
                slot.high_confidence = slot.high_confidence or cand.high_confidence
                slot.exact_id = slot.exact_id or cand.exact_id
                slot.allow_refresh = slot.allow_refresh or cand.allow_refresh
                if len(cand.text_for_mmr) > len(slot.text_for_mmr):
                    slot.text_for_mmr = cand.text_for_mmr
                if slot.mmr_tokens is None and cand.mmr_tokens is not None:
                    slot.mmr_tokens = cand.mmr_tokens
                if not slot.citation and cand.citation:
                    slot.citation = cand.citation
                if not slot.trigger and cand.trigger:
                    slot.trigger = cand.trigger
                if not slot.rule and cand.rule:
                    slot.rule = cand.rule
                if not slot.tags and cand.tags:
                    slot.tags = cand.tags
                if (not slot.snippet or channel_name == "grep") and cand.snippet:
                    slot.snippet = cand.snippet

    clamped_decay = min(1.0, max(0.01, float(stale_decay)))
    status_lookup = lifecycle_status_by_key or {}

    fused: list[FusedCandidate] = []
    for slot in acc.values():
        raw_status = (
            status_lookup.get(slot.doc_id)
            or status_lookup.get(slot.entry_id)
            or (slot.status or "active")
        )
        lifecycle_status = _normalize_lifecycle_status(raw_status)
        if lifecycle_status == "archived" and not include_archived:
            continue

        raw_rrf = slot.rrf_score
        if (
            project_boost > 0.0
            and project_slug is not None
            and slot.project_slug == project_slug
        ):
            raw_rrf += project_boost

        pre_decay_score = round(raw_rrf, 6)
        if not slot.exact_id and pre_decay_score < min_score:
            continue

        channels_tuple = tuple(slot.channels)
        channel_scores = dict(slot.channel_scores)

        # Solo-vector FP gate: reject single-channel vector/bge_uds below vector_solo_min_raw.
        if not slot.exact_id and channels_tuple in (("vector",), ("bge_uds",)):
            solo_ch = channels_tuple[0]
            if float(channel_scores.get(solo_ch, 0.0)) < vector_solo_min_raw:
                continue

        decayed_rrf = (
            raw_rrf * clamped_decay if lifecycle_status in ("stale", "archived") else raw_rrf
        )
        final_score = round(decayed_rrf, 6)

        high_conf = (
            slot.high_confidence
            or slot.exact_id
            or ("signature" in channels_tuple)
            or (len(channels_tuple) >= 2)
        )

        fused.append(
            FusedCandidate(
                doc_id=slot.doc_id,
                entry_id=slot.entry_id,
                kind=slot.kind,
                title=slot.title,
                path=slot.path,
                citation=slot.citation,
                project_slug=slot.project_slug,
                rrf_score=final_score,
                pre_decay_score=pre_decay_score,
                channels=channels_tuple,
                channel_scores=channel_scores,
                high_confidence=high_conf,
                exact_id=slot.exact_id,
                allow_refresh=slot.allow_refresh or high_conf,
                text_for_mmr=slot.text_for_mmr,
                mmr_tokens=slot.mmr_tokens,
                lifecycle_status=lifecycle_status,
                snippet=slot.snippet,
                trigger=slot.trigger,
                rule=slot.rule,
                tags=slot.tags,
                source=slot.source,
                status=slot.status,
            )
        )

    fused.sort(
        key=lambda item: (
            0 if item.exact_id else 1,
            -item.rrf_score,
            item.doc_id,
        )
    )
    return fused


def token_cosine_similarity(a: frozenset[str], b: frozenset[str]) -> float:
    """Ochiai / binary cosine similarity between two token sets in [0, 1]."""
    if not a or not b:
        return 0.0
    overlap = len(a & b)
    if overlap == 0:
        return 0.0
    return overlap / math.sqrt(len(a) * len(b))


def select_mmr(
    candidates: Sequence[FusedCandidate],
    *,
    limit: int = 4,
    lambda_param: float = DEFAULT_MMR_LAMBDA,
    dup_threshold: float = DEFAULT_MMR_DUP_THRESHOLD,
    tokenize_fn: Callable[[str], Sequence[str]] | None = None,
) -> list[FusedCandidate]:
    """Select diverse top-k candidates using Maximal Marginal Relevance (MMR).

    Exact-ID hits are pinned first and exempt from MMR suppression. Candidates from the
    ``signature`` channel are exempt from hard duplicate dropping.
    """
    if limit <= 0 or not candidates:
        return []

    lam = min(1.0, max(0.0, float(lambda_param)))
    if tokenize_fn is None:
        from olympus.memory.hybrid_channels import tokenize_cjk_bm25

        tokenize_fn = tokenize_cjk_bm25

    pinned = [c for c in candidates if c.exact_id]
    pool = [c for c in candidates if not c.exact_id]

    selected: list[FusedCandidate] = list(pinned[:limit])
    if len(selected) >= limit or not pool:
        return selected[:limit]

    max_rrf = max((c.rrf_score for c in pool), default=1.0)
    if max_rrf <= 0.0:
        max_rrf = 1.0

    token_sets: dict[str, frozenset[str]] = {
        c.doc_id: (
            c.mmr_tokens
            if c.mmr_tokens is not None
            else frozenset(tokenize_fn(c.text_for_mmr or c.title))
        )
        for c in (*selected, *pool)
    }

    remaining = list(pool)
    while remaining and len(selected) < limit:
        if not selected:
            selected.append(remaining.pop(0))
            continue

        best_idx = -1
        best_mmr = -math.inf
        for idx, cand in enumerate(remaining):
            cand_tokens = token_sets[cand.doc_id]
            max_sim = max(
                token_cosine_similarity(cand_tokens, token_sets[chosen.doc_id])
                for chosen in selected
            )
            if (
                dup_threshold < 1.0
                and max_sim >= dup_threshold
                and "signature" not in cand.channels
            ):
                continue

            rel = cand.rrf_score / max_rrf
            mmr_score = lam * rel - (1.0 - lam) * max_sim
            if mmr_score > best_mmr + 1e-12:
                best_mmr = mmr_score
                best_idx = idx

        if best_idx < 0:
            break
        selected.append(remaining.pop(best_idx))

    return selected

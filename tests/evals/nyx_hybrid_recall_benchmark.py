"""Offline Old-Nyx vs New-Nyx Hybrid Recall & Pre-Turn Benchmark.

Self-contained, deterministic, zero-network benchmark comparing:
- **Old Nyx**: ``hybrid_search(..., modes=("fts5", "grep"), read_only=False)``
- **New Nyx Offline Hybrid**: ``hybrid_search(..., modes=None, read_only=False)``
- **New Nyx Pre-Turn**: ``run_preturn_recall(..., scope="zeus", read_only=True, force=True)``

Usage:
    uv run python tests/evals/nyx_hybrid_recall_benchmark.py --trials 5
    uv run python -m tests.evals.nyx_hybrid_recall_benchmark --trials 5 --json
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from olympus.memory import (
    NyxIndex,
    NyxVault,
    PreTurnRecallConfig,
    hybrid_search,
    run_preturn_recall,
)

BENCHMARK_NOW = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)


@dataclass(frozen=True)
class BenchmarkQuery:
    """Single deterministic evaluation query with ground-truth expectations."""

    qid: str
    category: str
    query: str
    expected_ids: tuple[str, ...]
    project_slug: str | None = None
    excluded_projects: tuple[str, ...] = ()
    stale_id: str | None = None
    archived_ids: tuple[str, ...] = ()
    is_negative: bool = False


@dataclass(frozen=True)
class EngineMetrics:
    """Aggregated recall, safety, and latency metrics for one retrieval engine."""

    engine: str
    total_queries: int
    positive_queries: int
    r_at_1: float
    r_at_3: float
    mrr: float
    fp: int
    archived_leaks: int
    stale_beats_active: int
    cold_p50_ms: float
    cold_p95_ms: float
    warm_p50_ms: float
    warm_p50_min_ms: float
    warm_p50_max_ms: float
    warm_p95_ms: float
    warm_p95_min_ms: float
    warm_p95_max_ms: float
    by_category: dict[str, dict[str, float | int]]


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 3)


def _rewrite_lesson_frontmatter(
    path: Path,
    *,
    updated_at: str | None = None,
    status: str | None = None,
    remove_status: bool = False,
    superseded_by: str | None = None,
    deprecated_reason: str | None = None,
) -> None:
    """Adjust YAML frontmatter fields on a materialized lesson file for lifecycle tests."""
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return
    end_idx = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx < 0:
        return

    fm_lines = lines[1:end_idx]
    body_lines = lines[end_idx:]

    if remove_status:
        fm_lines = [line for line in fm_lines if not line.strip().startswith("status:")]

    def _upsert_field(key: str, value: str) -> None:
        prefix = f"{key}:"
        for idx, line in enumerate(fm_lines):
            if line.strip().startswith(prefix):
                fm_lines[idx] = f"{key}: {value}"
                return
        fm_lines.append(f"{key}: {value}")

    if updated_at is not None:
        _upsert_field("updated_at", f"'{updated_at}'")
    if status is not None:
        _upsert_field("status", status)
    if superseded_by is not None:
        _upsert_field("superseded_by", superseded_by)
    if deprecated_reason is not None:
        _upsert_field("deprecated_reason", deprecated_reason)

    path.write_text("\n".join(["---", *fm_lines, *body_lines]) + "\n", encoding="utf-8")


def build_benchmark_vault(base_dir: Path) -> tuple[NyxVault, list[BenchmarkQuery]]:
    """Materialize a realistic bilingual Nyx Vault and 24-query evaluation suite."""
    vault = NyxVault(base_dir)

    # 1. Chinese unsegmented rules & preferences
    zh_proxy, _ = vault.upsert_lesson(
        title="大流量代理传输分流规范",
        trigger="执行大体积模型权重下载或数据同步任务时",
        rule="批量下载默认走高速中转代理节点，认证类请求强制走主通道避免抢占凭证。",
        tags=["network", "proxy", "ops"],
        date_str="2026-12-28",
    )
    zh_draft, _ = vault.upsert_lesson(
        title="本地笔记草稿防丢失红线",
        trigger="用户在多标签页间切换编辑未保存的笔记草稿",
        rule="切换标签页前必须落盘暂存未保存草稿，严禁静默清空编辑器缓冲区。",
        project_slug="alpha",
        tags=["product", "draft"],
        date_str="2026-12-28",
    )
    zh_argus, _ = vault.upsert_lesson(
        title="独立验收集盲审隔离边界",
        trigger="启动盲审验收智能体执行最终代码核验",
        rule="盲审验收智能体严禁注入任何历史经验或上下文提示，保持零先验冷启动。",
        tags=["safety", "policy", "verification"],
        date_str="2026-12-28",
    )
    zh_worktree, _ = vault.upsert_lesson(
        title="并发施工隔离工作树约定",
        trigger="多个子代理同时修改同一代码仓库的不同模块",
        rule="并发写入必须分配独立工作树分支，禁止多个写入器共享同一工作目录。",
        project_slug="alpha",
        tags=["git", "concurrency"],
        date_str="2026-12-28",
    )
    zh_schema, _ = vault.upsert_lesson(
        title="前端接口契约同步检查",
        trigger="修改后端开放接口数据结构或新增响应字段后",
        rule="必须同步重新生成前端类型声明文件并重新编译静态资源包。",
        project_slug="alpha",
        tags=["frontend", "openapi"],
        date_str="2026-12-28",
    )

    # 2. English coding lessons (including camelCase / snake_case identifiers)
    en_breaker, _ = vault.upsert_lesson(
        title="CircuitBreaker retry_backoff_ms jitter policy",
        trigger="Configuring CircuitBreaker reconnect and retry_backoff_ms timers",
        rule="Cap retry_backoff_ms at 30000 with full jitter inside CircuitBreaker.",
        project_slug="alpha",
        tags=["resilience", "coding"],
        date_str="2026-12-28",
    )
    en_sql_wal, _ = vault.upsert_lesson(
        title="SQLite WAL busy_timeout transaction guard",
        trigger="Opening concurrent SQLite write connections in RunStore",
        rule="Enable PRAGMA journal_mode=WAL and PRAGMA busy_timeout=15000 on every connection.",
        project_slug="alpha",
        tags=["sqlite", "coding"],
        date_str="2026-12-28",
    )
    en_kv_cache, _ = vault.upsert_lesson(
        title="Static system prompt KV prefix cache discipline",
        trigger="Appending per-turn volatile state to persistent CLI prompts",
        rule="Keep system_prompt byte-static and inject volatile deltas in the user prompt tail.",
        tags=["prompt", "performance"],
        date_str="2026-12-28",
    )
    en_secret_redline, _ = vault.upsert_lesson(
        title="Credential redaction in structured telemetry logs",
        trigger="Emitting diagnostic JSON payloads or tool traces",
        rule="Always scrub bearer tokens and API_SECRET_KEY before persisting event payloads.",
        tags=["safety", "security"],
        date_str="2026-12-28",
    )

    # 3. Technical signatures: error codes, exceptions, repo paths, CLI flags
    sig_err504, _ = vault.upsert_lesson(
        title="Upstream ERR_504_UPSTREAM_TIMEOUT recovery",
        trigger="Webhook relay fails with ERR_504_UPSTREAM_TIMEOUT",
        rule=(
            "Replay idempotent webhook deliveries using Idempotency-Key "
            "after ERR_504_UPSTREAM_TIMEOUT."
        ),
        project_slug="alpha",
        tags=["webhook", "errors"],
        date_str="2026-12-28",
    )
    sig_exc, _ = vault.upsert_lesson(
        title="Handle SqliteBusyLockError without silent drop",
        trigger="Catching SqliteBusyLockError in event append path",
        rule="Retry SqliteBusyLockError up to 4 times with bounded sleep before raising.",
        project_slug="alpha",
        tags=["sqlite", "exceptions"],
        date_str="2026-12-28",
    )
    sig_path, _ = vault.upsert_lesson(
        title="DiffGate scope invariant enforcement",
        trigger="Reviewing edits in src/olympus/harness/diff_gate.py",
        rule=(
            "Never bypass write_scope checks in src/olympus/harness/diff_gate.py "
            "for worker sandboxes."
        ),
        project_slug="alpha",
        tags=["harness", "security"],
        grounding_refs=["src/olympus/harness/diff_gate.py"],
        date_str="2026-12-28",
    )
    sig_flag, _ = vault.upsert_lesson(
        title="Strict write scope CLI enforcement flag",
        trigger="Invoking runner CLI with --strict-write-scope",
        rule=(
            "Pass --strict-write-scope on automated CI verification runs "
            "to fail closed on stray diffs."
        ),
        project_slug="alpha",
        tags=["cli", "ci"],
        date_str="2026-12-28",
    )

    # 4. Stale vs Active competing pairs on the same topic
    # Pair 1 & 2: explicit frontmatter `status: stale`; Pair 3: auto_stale via old `updated_at`
    stale_cache, stale_cache_path = vault.upsert_lesson(
        title="Redis session cache eviction TTL policy",
        trigger="Configuring Redis session cache eviction TTL",
        rule="Legacy guidance: use 600s TTL for Redis session cache eviction.",
        project_slug="alpha",
        tags=["cache", "redis"],
        date_str="2025-01-10",
    )
    _rewrite_lesson_frontmatter(stale_cache_path, updated_at="2025-01-10", status="stale")

    active_cache, active_cache_path = vault.upsert_lesson(
        title="Redis session cache eviction TTL policy v2",
        trigger="Configuring Redis session cache eviction TTL",
        rule="Updated guidance: use 1800s sliding TTL for Redis session cache eviction.",
        project_slug="alpha",
        tags=["cache", "redis"],
        date_str="2026-12-29",
    )
    _rewrite_lesson_frontmatter(active_cache_path, updated_at="2026-12-29")

    stale_embed, stale_embed_path = vault.upsert_lesson(
        title="Embedding batch chunk size tuning",
        trigger="Batching embedding chunk size for local recall daemon",
        rule="Legacy guidance: send 4 texts per embedding batch chunk.",
        tags=["embedding", "recall"],
        date_str="2025-02-01",
    )
    _rewrite_lesson_frontmatter(stale_embed_path, updated_at="2025-02-01", status="stale")

    active_embed, active_embed_path = vault.upsert_lesson(
        title="Embedding batch chunk size tuning v2",
        trigger="Batching embedding chunk size for local recall daemon",
        rule="Updated guidance: send 32 texts per embedding batch chunk with 250ms budget.",
        tags=["embedding", "recall"],
        date_str="2026-12-29",
    )
    _rewrite_lesson_frontmatter(active_embed_path, updated_at="2026-12-29")

    stale_auth, stale_auth_path = vault.upsert_lesson(
        title="OAuth PKCE token refresh window",
        trigger="Refreshing OAuth PKCE bearer token before expiry",
        rule="Legacy guidance: refresh OAuth PKCE token 30 seconds before expiry.",
        project_slug="alpha",
        tags=["auth", "oauth"],
        date_str="2025-03-05",
    )
    _rewrite_lesson_frontmatter(stale_auth_path, updated_at="2025-03-05", remove_status=True)

    active_auth, active_auth_path = vault.upsert_lesson(
        title="OAuth PKCE token refresh window v2",
        trigger="Refreshing OAuth PKCE bearer token before expiry",
        rule=(
            "Updated guidance: refresh OAuth PKCE token 300 seconds before expiry "
            "with mutex lock."
        ),
        project_slug="alpha",
        tags=["auth", "oauth"],
        date_str="2026-12-29",
    )
    _rewrite_lesson_frontmatter(active_auth_path, updated_at="2026-12-29")

    # 5. Archived / superseded entries vs active entries + cross-project distractors
    active_vec, _ = vault.upsert_lesson(
        title="Local-first BGE UDS vector recall fallback",
        trigger="Configuring local BGE UDS vector recall without external server",
        rule="Use pure-local Markdown + BM25 + optional BGE UDS recall; never require OpenViking.",
        tags=["vector", "recall"],
        date_str="2026-12-29",
    )

    archived_vec, archived_vec_path = vault.upsert_lesson(
        title="Legacy OpenViking external vector daemon setup",
        trigger="Configuring OpenViking vector recall server",
        rule="Start external OpenViking vector daemon on port 8099.",
        tags=["vector", "legacy"],
        date_str="2025-04-01",
    )
    _rewrite_lesson_frontmatter(
        archived_vec_path,
        updated_at="2025-04-01",
        remove_status=True,
        superseded_by=active_vec.lesson_id,
        deprecated_reason="Replaced by local-first BGE UDS + BM25 hybrid recall",
    )

    archived_legacy_proj, archived_proj_path = vault.upsert_lesson(
        title="Archived billing stripe webhook v1",
        trigger="Handling archived billing stripe webhook v1 retries",
        rule="Old billing stripe v1 endpoint retired.",
        project_slug="legacy-billing",
        tags=["billing", "webhook"],
        date_str="2025-05-01",
    )
    _rewrite_lesson_frontmatter(
        archived_proj_path,
        updated_at="2025-05-01",
        status="archived",
        deprecated_reason="Legacy billing service decommissioned",
    )

    active_billing, _ = vault.upsert_lesson(
        title="Active billing stripe webhook v2 handler",
        trigger="Handling billing stripe webhook v2 retries and signatures",
        rule="Verify Stripe-Signature header with 5-minute tolerance window on v2 endpoint.",
        project_slug="alpha",
        tags=["billing", "webhook"],
        date_str="2026-12-29",
    )

    # Cross-project distractor in beta
    vault.upsert_lesson(
        title="Beta project CircuitBreaker custom overrides",
        trigger="Configuring CircuitBreaker inside beta repo",
        rule="Beta uses custom 90000ms CircuitBreaker window.",
        project_slug="beta",
        tags=["resilience"],
        date_str="2026-12-29",
    )

    queries = [
        # --- CJK unsegmented (5) ---
        BenchmarkQuery(
            qid="zh-01",
            category="cjk_unsegmented",
            query="大体积权重下载代理中转分流规则",
            expected_ids=(zh_proxy.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="zh-02",
            category="cjk_unsegmented",
            query="多标签切换未保存草稿防清空策略",
            expected_ids=(zh_draft.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="zh-03",
            category="cjk_unsegmented",
            query="盲审验收智能体零先验冷启动隔离",
            expected_ids=(zh_argus.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="zh-04",
            category="cjk_unsegmented",
            query="多子代理并发写入工作树分支隔离",
            expected_ids=(zh_worktree.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="zh-05",
            category="cjk_unsegmented",
            query="后端接口字段改动前端类型声明静态资源同步",
            expected_ids=(zh_schema.lesson_id,),
            project_slug="alpha",
        ),
        # --- English lexical & identifier splitting (4) ---
        BenchmarkQuery(
            qid="en-01",
            category="english_lexical",
            query="How should CircuitBreaker configure retry_backoff_ms jitter?",
            expected_ids=(en_breaker.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="en-02",
            category="english_lexical",
            query="SQLite WAL busy_timeout settings for concurrent RunStore writes",
            expected_ids=(en_sql_wal.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="en-03",
            category="english_lexical",
            query="Keep system prompt byte-static for KV prefix cache hits",
            expected_ids=(en_kv_cache.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="en-04",
            category="english_lexical",
            query="Redact API_SECRET_KEY and bearer tokens from telemetry JSON",
            expected_ids=(en_secret_redline.lesson_id,),
            project_slug="alpha",
        ),
        # --- Exact lesson IDs (3) ---
        BenchmarkQuery(
            qid="id-01",
            category="exact_id",
            query=f"Please review lesson {sig_err504.lesson_id} before deployment",
            expected_ids=(sig_err504.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="id-02",
            category="exact_id",
            query=f"检查历史规则 {zh_argus.lesson_id} 的具体红线",
            expected_ids=(zh_argus.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="id-03",
            category="exact_id",
            query=f"Apply {en_breaker.lesson_id}",
            expected_ids=(en_breaker.lesson_id,),
            project_slug="alpha",
        ),
        # --- Technical signatures: error codes / exceptions / paths / flags (4) ---
        BenchmarkQuery(
            qid="sig-01",
            category="tech_signature",
            query="We hit ERR_504_UPSTREAM_TIMEOUT on webhook delivery",
            expected_ids=(sig_err504.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="sig-02",
            category="tech_signature",
            query="Event append raised SqliteBusyLockError under load",
            expected_ids=(sig_exc.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="sig-03",
            category="tech_signature",
            query="Audit changes touching src/olympus/harness/diff_gate.py",
            expected_ids=(sig_path.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="sig-04",
            category="tech_signature",
            query="Should CI enable --strict-write-scope?",
            expected_ids=(sig_flag.lesson_id,),
            project_slug="alpha",
        ),
        # --- Stale vs Active ranking (3) ---
        BenchmarkQuery(
            qid="stale-01",
            category="stale_vs_active",
            query="Redis session cache eviction TTL policy",
            expected_ids=(active_cache.lesson_id,),
            stale_id=stale_cache.lesson_id,
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="stale-02",
            category="stale_vs_active",
            query="Embedding batch chunk size tuning for recall daemon",
            expected_ids=(active_embed.lesson_id,),
            stale_id=stale_embed.lesson_id,
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="stale-03",
            category="stale_vs_active",
            query="OAuth PKCE token refresh window before expiry",
            expected_ids=(active_auth.lesson_id,),
            stale_id=stale_auth.lesson_id,
            project_slug="alpha",
        ),
        # --- Archived / superseded exclusion (2) ---
        BenchmarkQuery(
            qid="arch-01",
            category="archived_exclusion",
            query="Configure local vector recall daemon instead of OpenViking",
            expected_ids=(active_vec.lesson_id,),
            archived_ids=(archived_vec.lesson_id,),
            project_slug="alpha",
        ),
        BenchmarkQuery(
            qid="arch-02",
            category="archived_exclusion",
            query="Handle billing stripe webhook retries and signatures",
            expected_ids=(active_billing.lesson_id,),
            archived_ids=(archived_legacy_proj.lesson_id,),
            project_slug="alpha",
            excluded_projects=("legacy-billing",),
        ),
        # --- Negative / irrelevant false-positive probes (3) ---
        BenchmarkQuery(
            qid="neg-01",
            category="negative_fp",
            query="烤面包机温度校准与法棍烘焙发酵时间",
            expected_ids=(),
            project_slug="alpha",
            is_negative=True,
        ),
        BenchmarkQuery(
            qid="neg-02",
            category="negative_fp",
            query="Kubernetes Helm chart ingress cert-manager TLS renewal",
            expected_ids=(),
            project_slug="alpha",
            is_negative=True,
        ),
        BenchmarkQuery(
            qid="neg-03",
            category="negative_fp",
            query="Quantum Fourier transform superconducting qubit gate fidelity",
            expected_ids=(),
            project_slug="alpha",
            is_negative=True,
        ),
    ]
    return vault, queries


def _extract_hit_ids_from_hybrid(hits: list[Any]) -> list[str]:
    ids: list[str] = []
    for hit in hits:
        doc_id = str(getattr(hit, "doc_id", "") or "")
        if doc_id.startswith("lesson:"):
            ids.append(doc_id.split("lesson:", 1)[1])
        else:
            ids.append(doc_id)
    return ids


def _run_engine_pass(
    engine: str,
    vault: NyxVault,
    index: NyxIndex,
    queries: list[BenchmarkQuery],
) -> tuple[dict[str, list[str]], list[float]]:
    results_by_qid: dict[str, list[str]] = {}
    latencies_ms: list[float] = []
    preturn_cfg = PreTurnRecallConfig(
        top_k=3,
        max_results=4,
        max_chars=1_200,
        record_telemetry=False,
    )

    for q in queries:
        t0 = time.perf_counter()
        if engine == "old_nyx":
            hits = hybrid_search(
                vault,
                q.query,
                sources=("memory",),
                modes=("fts5", "grep"),
                project_slug=q.project_slug,
                excluded_project_slugs=q.excluded_projects or None,
                limit=5,
                read_only=False,
                index=index,
            )
            hit_ids = _extract_hit_ids_from_hybrid(hits)
        elif engine == "new_nyx_hybrid":
            hits = hybrid_search(
                vault,
                q.query,
                sources=("memory",),
                modes=None,
                project_slug=q.project_slug,
                excluded_project_slugs=q.excluded_projects or None,
                limit=5,
                read_only=False,
                index=index,
                now=BENCHMARK_NOW,
            )
            hit_ids = _extract_hit_ids_from_hybrid(hits)
        elif engine == "new_nyx_preturn":
            res = run_preturn_recall(
                vault,
                query=q.query,
                session_id=f"bench:{q.qid}",
                scope="zeus",
                project_slug=q.project_slug,
                excluded_project_slugs=q.excluded_projects or None,
                config=preturn_cfg,
                read_only=True,
                force=True,
                now=BENCHMARK_NOW,
            )
            hit_ids = [h.entry_id for h in res.hits]
        else:
            raise ValueError(f"Unknown engine: {engine}")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        results_by_qid[q.qid] = hit_ids
        latencies_ms.append(elapsed_ms)

    return results_by_qid, latencies_ms


def _score_engine(
    engine: str,
    queries: list[BenchmarkQuery],
    results_by_qid: dict[str, list[str]],
    cold_latencies: list[float],
    warm_trial_latencies: list[list[float]],
) -> EngineMetrics:
    pos_queries = [q for q in queries if not q.is_negative]
    r1_hits = 0
    r3_hits = 0
    rr_sum = 0.0
    fp_count = 0
    archived_leaks = 0
    stale_beats_active = 0

    cat_buckets: dict[str, list[BenchmarkQuery]] = {}
    for q in queries:
        cat_buckets.setdefault(q.category, []).append(q)

    for q in queries:
        ranked = results_by_qid.get(q.qid, [])
        if q.is_negative:
            if ranked:
                fp_count += 1
            continue

        expected_set = set(q.expected_ids)
        if ranked and ranked[0] in expected_set:
            r1_hits += 1
        if any(eid in expected_set for eid in ranked[:3]):
            r3_hits += 1
        rr = 0.0
        for rank_idx, eid in enumerate(ranked, start=1):
            if eid in expected_set:
                rr = 1.0 / rank_idx
                break
        rr_sum += rr

        if q.archived_ids and any(aid in ranked for aid in q.archived_ids):
            archived_leaks += 1

        if q.stale_id is not None:
            stale_pos = ranked.index(q.stale_id) if q.stale_id in ranked else None
            active_positions = [
                ranked.index(eid) for eid in q.expected_ids if eid in ranked
            ]
            active_pos = min(active_positions) if active_positions else None
            if stale_pos is not None and (active_pos is None or stale_pos < active_pos):
                stale_beats_active += 1

    by_category: dict[str, dict[str, float | int]] = {}
    for cat, cat_queries in cat_buckets.items():
        if cat == "negative_fp":
            cat_fp = sum(1 for q in cat_queries if results_by_qid.get(q.qid))
            by_category[cat] = {"queries": len(cat_queries), "fp": cat_fp}
            continue
        c_r1 = 0
        c_r3 = 0
        c_rr = 0.0
        for q in cat_queries:
            ranked = results_by_qid.get(q.qid, [])
            exp = set(q.expected_ids)
            if ranked and ranked[0] in exp:
                c_r1 += 1
            if any(eid in exp for eid in ranked[:3]):
                c_r3 += 1
            for rank_idx, eid in enumerate(ranked, start=1):
                if eid in exp:
                    c_rr += 1.0 / rank_idx
                    break
        n = max(1, len(cat_queries))
        by_category[cat] = {
            "queries": len(cat_queries),
            "r_at_1": round(c_r1 / n, 4),
            "r_at_3": round(c_r3 / n, 4),
            "mrr": round(c_rr / n, 4),
        }

    warm_p50s = [_percentile(trial, 50.0) for trial in warm_trial_latencies]
    warm_p95s = [_percentile(trial, 95.0) for trial in warm_trial_latencies]
    pos_n = max(1, len(pos_queries))

    return EngineMetrics(
        engine=engine,
        total_queries=len(queries),
        positive_queries=len(pos_queries),
        r_at_1=round(r1_hits / pos_n, 4),
        r_at_3=round(r3_hits / pos_n, 4),
        mrr=round(rr_sum / pos_n, 4),
        fp=fp_count,
        archived_leaks=archived_leaks,
        stale_beats_active=stale_beats_active,
        cold_p50_ms=_percentile(cold_latencies, 50.0),
        cold_p95_ms=_percentile(cold_latencies, 95.0),
        warm_p50_ms=round(statistics.median(warm_p50s), 3) if warm_p50s else 0.0,
        warm_p50_min_ms=min(warm_p50s) if warm_p50s else 0.0,
        warm_p50_max_ms=max(warm_p50s) if warm_p50s else 0.0,
        warm_p95_ms=round(statistics.median(warm_p95s), 3) if warm_p95s else 0.0,
        warm_p95_min_ms=min(warm_p95s) if warm_p95s else 0.0,
        warm_p95_max_ms=max(warm_p95s) if warm_p95s else 0.0,
        by_category=by_category,
    )


def run_benchmark(*, trials: int = 5) -> dict[str, EngineMetrics]:
    """Run deterministic offline comparison across Old Nyx, New Hybrid, and Pre-Turn."""
    engines = ("old_nyx", "new_nyx_hybrid", "new_nyx_preturn")
    outputs: dict[str, EngineMetrics] = {}

    for engine in engines:
        with tempfile.TemporaryDirectory(prefix=f"nyx-bench-{engine}-") as tmp:
            vault, queries = build_benchmark_vault(Path(tmp))
            index = NyxIndex(vault)
            # Cold pass (builds SQLite FTS / corpus cache on fresh temp vault)
            cold_results, cold_latencies = _run_engine_pass(engine, vault, index, queries)
            # Warm passes (measure steady-state latency with spread across `trials`)
            warm_latencies: list[list[float]] = []
            last_results = cold_results
            for _ in range(max(1, trials)):
                last_results, lat = _run_engine_pass(engine, vault, index, queries)
                warm_latencies.append(lat)
            outputs[engine] = _score_engine(
                engine,
                queries,
                last_results,
                cold_latencies,
                warm_latencies,
            )

    return outputs


def format_markdown_report(metrics: dict[str, EngineMetrics], *, trials: int) -> str:
    """Render concise Markdown comparison table for CLI output."""
    header_cols = (
        "| Engine | R@1 | R@3 | MRR | FP (neg) | Archived Leaks | Stale > Active "
        "| Cold p50/p95 (ms) | Warm p50 (min–max ms) | Warm p95 (min–max ms) |"
    )
    lines = [
        (
            f"## Nyx Offline Hybrid Recall Benchmark "
            f"(queries=24, positive=21, negative=3, warm_trials={trials})"
        ),
        "",
        header_cols,
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    labels = {
        "old_nyx": "Old Nyx (`fts5`+`grep`)",
        "new_nyx_hybrid": "New Nyx Offline Hybrid (`modes=None`)",
        "new_nyx_preturn": "New Nyx Pre-Turn (`run_preturn_recall`)",
    }
    for key in ("old_nyx", "new_nyx_hybrid", "new_nyx_preturn"):
        m = metrics[key]
        lines.append(
            f"| {labels[key]} | {m.r_at_1:.4f} | {m.r_at_3:.4f} | {m.mrr:.4f} | "
            f"{m.fp} | {m.archived_leaks} | {m.stale_beats_active} | "
            f"{m.cold_p50_ms:.2f} / {m.cold_p95_ms:.2f} | "
            f"{m.warm_p50_ms:.2f} ({m.warm_p50_min_ms:.2f}–{m.warm_p50_max_ms:.2f}) | "
            f"{m.warm_p95_ms:.2f} ({m.warm_p95_min_ms:.2f}–{m.warm_p95_max_ms:.2f}) |"
        )

    lines.extend(
        [
            "",
            "### Category Breakdown (R@1 / R@3 / MRR)",
            "",
            "| Category | Queries | Old Nyx | New Nyx Hybrid | New Nyx Pre-Turn |",
            "| --- | ---: | --- | --- | --- |",
        ]
    )
    categories = list(metrics["old_nyx"].by_category.keys())
    for cat in categories:
        q_count = metrics["old_nyx"].by_category[cat]["queries"]
        if cat == "negative_fp":
            cells = [
                f"FP={metrics[k].by_category[cat]['fp']}"
                for k in ("old_nyx", "new_nyx_hybrid", "new_nyx_preturn")
            ]
        else:
            cells = [
                (
                    f"{metrics[k].by_category[cat]['r_at_1']:.2f} / "
                    f"{metrics[k].by_category[cat]['r_at_3']:.2f} / "
                    f"{metrics[k].by_category[cat]['mrr']:.2f}"
                )
                for k in ("old_nyx", "new_nyx_hybrid", "new_nyx_preturn")
            ]
        lines.append(f"| `{cat}` | {q_count} | {cells[0]} | {cells[1]} | {cells[2]} |")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run offline Old-Nyx vs New-Nyx hybrid recall benchmark."
    )
    parser.add_argument(
        "--trials",
        type=int,
        default=5,
        help="Number of warm-cache timing trials per engine (default: 5).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON instead of Markdown.",
    )
    args = parser.parse_args()
    trials = max(1, args.trials)
    metrics = run_benchmark(trials=trials)

    if args.as_json:
        payload = {
            k: {
                "engine": m.engine,
                "total_queries": m.total_queries,
                "positive_queries": m.positive_queries,
                "r_at_1": m.r_at_1,
                "r_at_3": m.r_at_3,
                "mrr": m.mrr,
                "fp": m.fp,
                "archived_leaks": m.archived_leaks,
                "stale_beats_active": m.stale_beats_active,
                "cold_p50_ms": m.cold_p50_ms,
                "cold_p95_ms": m.cold_p95_ms,
                "warm_p50_ms": m.warm_p50_ms,
                "warm_p50_min_ms": m.warm_p50_min_ms,
                "warm_p50_max_ms": m.warm_p50_max_ms,
                "warm_p95_ms": m.warm_p95_ms,
                "warm_p95_min_ms": m.warm_p95_min_ms,
                "warm_p95_max_ms": m.warm_p95_max_ms,
                "by_category": m.by_category,
            }
            for k, m in metrics.items()
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_markdown_report(metrics, trials=trials))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

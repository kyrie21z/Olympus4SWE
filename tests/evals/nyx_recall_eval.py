"""Offline retrieval & bug-hunting evaluation adapter for ``huggingface/recall-eval``.

Strictly one-way dependency: ``tests/evals/ -> src/olympus/``.

Evaluates Nyx's production ``hybrid_search`` (transcripts path) against real coding-agent
and bilingual EN/ZH conversation traces using ``recall-eval`` metrics (``hit@1``,
``hit@5``, ``found@8``, ``MRR``, latency) plus diagnostic signals tailored to surfacing
real implementation bugs (history truncation loss, Chinese/English grep failure, RRF
rank degradation vs single-path BM25, and top miss samples).

Examples::

    uv run --with pyarrow python -m tests.evals.nyx_recall_eval \\
        --dataset-dir /path/to/recall_eval \\
        --sets sharegpt-en sharegpt-zh funes-memory \\
        --limit 100
"""

from __future__ import annotations

import argparse
import collections
import json
import sqlite3
import statistics
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from olympus.core.global_store import GlobalStore
from olympus.memory.contracts import RetrievalMode
from olympus.memory.retrieval import hybrid_search
from olympus.memory.vault import NyxVault

TOP_K = 8


class RecallEvalGoldRef(BaseModel):
    """Gold message reference matching ``huggingface/recall-eval`` schema."""

    session_id: str
    message: int


class RecallEvalQuestion(BaseModel):
    """Single recall-eval question."""

    id: str
    kind: str = "-"
    question: str
    gold: list[RecallEvalGoldRef]


class RecallEvalMessageRecord(BaseModel):
    """Flattened session message ingested into Nyx's raw transcript store."""

    session_id: str
    message_index: int
    role: str
    text: str


class ModeEvalMetrics(BaseModel):
    """Official recall-eval metrics plus latency & reply size for one mode slice."""

    mode_label: str
    modes: list[RetrievalMode]
    total_questions: int
    empty_hits: int
    hit_at_1: int
    hit_at_5: int
    found_at_8: int
    mrr: float
    median_chars: int
    p50_ms: float
    p95_ms: float
    total_elapsed_s: float
    by_kind: dict[str, dict[str, float | int]] = Field(default_factory=dict)


class RrfDeltaSample(BaseModel):
    """Concrete question where hybrid RRF changed rank relative to single-path FTS5."""

    question_id: str
    kind: str
    fts5_rank: int | None
    hybrid_rank: int | None
    question: str


class RecallEvalSetReport(BaseModel):
    """Complete diagnostic report for one recall-eval dataset split."""

    dataset_name: str
    total_sessions: int
    total_messages: int
    questions_evaluated: int
    read_only: bool
    mode_results: dict[str, ModeEvalMetrics]
    rrf_degraded_count: int = 0
    rrf_improved_count: int = 0
    rrf_degraded_samples: list[RrfDeltaSample] = Field(default_factory=list)
    fts5_miss_samples: list[dict[str, str]] = Field(default_factory=list)


def extract_trace_message_text(message: dict[str, Any]) -> str:
    """Extract searchable text from a Hugging Face agent-trace message object."""
    parts: list[Any] = [message.get("reasoning_content"), message.get("content")]
    for call in message.get("tool_calls") or []:
        if isinstance(call, dict):
            fn = call.get("function") or {}
            if isinstance(fn, dict):
                parts.extend([fn.get("name"), fn.get("arguments")])
    rendered: list[str] = []
    for part in parts:
        if not part:
            continue
        rendered.append(part if isinstance(part, str) else json.dumps(part, ensure_ascii=False))
    return "\n".join(rendered)


def load_recall_eval_questions(path: Path, *, limit: int | None = None) -> list[RecallEvalQuestion]:
    """Load questions JSONL in ``huggingface/recall-eval`` format."""
    questions: list[RecallEvalQuestion] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        payload = json.loads(line)
        questions.append(
            RecallEvalQuestion(
                id=str(payload["id"]),
                kind=str(payload.get("kind") or "-"),
                question=str(payload["question"]),
                gold=[
                    RecallEvalGoldRef(
                        session_id=str(ref["session_id"]),
                        message=int(ref["message"]),
                    )
                    for ref in payload["gold"]
                ],
            )
        )
        if limit is not None and len(questions) >= limit:
            break
    return questions


def load_recall_eval_messages_from_parquet(
    parquet_path: Path,
    *,
    session_ids: set[str] | None = None,
) -> tuple[int, list[RecallEvalMessageRecord]]:
    """Load flattened session messages from a recall-eval parquet file (requires pyarrow)."""
    try:
        import pyarrow.parquet as pq  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - optional runtime dependency
        raise RuntimeError(
            "pyarrow is required to read recall-eval parquet files. "
            "Run with: uv run --with pyarrow python -m tests.evals.nyx_recall_eval ..."
        ) from exc

    filters = [("session_id", "in", sorted(session_ids))] if session_ids is not None else None
    table = pq.read_table(parquet_path, columns=["session_id", "messages"], filters=filters)
    records: list[RecallEvalMessageRecord] = []
    sessions_seen = 0
    for sid, raw_messages in zip(
        table.column("session_id").to_pylist(),
        table.column("messages").to_pylist(),
        strict=True,
    ):
        sessions_seen += 1
        sid_str = str(sid)
        for idx, raw_msg in enumerate(raw_messages):
            msg = json.loads(raw_msg) if isinstance(raw_msg, str) else raw_msg
            if not isinstance(msg, dict):
                continue
            text = extract_trace_message_text(msg)
            if not text.strip():
                continue
            records.append(
                RecallEvalMessageRecord(
                    session_id=sid_str,
                    message_index=idx,
                    role=str(msg.get("role") or "user"),
                    text=text,
                )
            )
    return sessions_seen, records


def _compute_rank(
    predicted: Sequence[tuple[str, int]],
    gold: set[tuple[str, int]],
) -> int | None:
    for idx, ref in enumerate(predicted[:TOP_K]):
        if ref in gold:
            return idx
    return None


def _summarize_ranks(ranks: Sequence[int | None]) -> dict[str, float | int]:
    found = [r for r in ranks if r is not None]
    n = len(ranks)
    mrr = sum(1.0 / (r + 1) for r in found) / n if n else 0.0
    return {
        "questions": n,
        "hit@1": sum(r < 1 for r in found),
        "hit@5": sum(r < 5 for r in found),
        "found@8": len(found),
        "mrr": round(mrr, 3),
    }


def evaluate_nyx_on_records(
    *,
    dataset_name: str,
    total_sessions: int,
    records: Sequence[RecallEvalMessageRecord],
    questions: Sequence[RecallEvalQuestion],
    mode_slices: Sequence[tuple[str, tuple[RetrievalMode, ...]]] = (
        ("fts5", ("fts5",)),
        ("grep", ("grep",)),
        ("fts5+grep", ("fts5", "grep")),
    ),
    read_only: bool = False,
) -> RecallEvalSetReport:
    """Ingest ``records`` into a real temporary Nyx home and evaluate ``hybrid_search``."""
    with tempfile.TemporaryDirectory(prefix="nyx_recall_eval_") as tmp:
        olympus_home = Path(tmp) / ".olympus"
        olympus_home.mkdir(parents=True, exist_ok=True)
        store = GlobalStore(olympus_home / "global.db")
        thread = store.get_or_create_zeus_thread(title=dataset_name)

        # Bulk-insert transcript rows with deterministic message IDs mapped to (session_id, idx)
        doc_id_to_ref: dict[str, tuple[str, int]] = {}
        rows: list[tuple[str, str, int, str, str, str]] = []
        for seq, rec in enumerate(records, start=1):
            message_id = f"re_{seq:07d}"
            doc_id_to_ref[f"transcript:zeus_msg:{message_id}"] = (
                rec.session_id,
                rec.message_index,
            )
            rows.append(
                (
                    message_id,
                    thread.thread_id,
                    seq,
                    rec.role,
                    rec.text,
                    "2026-12-01T00:00:00Z",
                )
            )

        conn = sqlite3.connect(olympus_home / "global.db")
        try:
            conn.executemany(
                "INSERT INTO zeus_messages(message_id, thread_id, seq, role, content, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()
        finally:
            conn.close()

        vault = NyxVault(olympus_home=olympus_home)

        # When evaluating read_only=True, pre-warm the disposable transcript FTS5 cache once
        # before the timed query loop so read-only evaluation mirrors a warm production index.
        if read_only and questions:
            hybrid_search(
                vault,
                questions[0].question,
                sources=("transcripts",),
                modes=("fts5",),
                limit=1,
                read_only=False,
            )

        mode_results: dict[str, ModeEvalMetrics] = {}
        ranks_by_mode: dict[str, dict[str, int | None]] = {}

        for label, modes in mode_slices:
            t_start = time.perf_counter()
            ranks_map: dict[str, int | None] = {}
            by_kind_ranks: dict[str, list[int | None]] = collections.defaultdict(list)
            latencies_ms: list[float] = []
            reply_chars: list[int] = []
            empty_hits = 0

            for q in questions:
                gold = {(g.session_id, g.message) for g in q.gold}
                qt0 = time.perf_counter()
                hits = hybrid_search(
                    vault,
                    q.question,
                    sources=("transcripts",),
                    modes=modes,
                    limit=TOP_K,
                    read_only=read_only,
                )
                latencies_ms.append((time.perf_counter() - qt0) * 1000.0)
                if not hits:
                    empty_hits += 1
                reply_chars.append(sum(len(h.snippet) for h in hits))
                refs = [doc_id_to_ref[h.doc_id] for h in hits if h.doc_id in doc_id_to_ref]
                r = _compute_rank(refs, gold)
                ranks_map[q.id] = r
                by_kind_ranks[q.kind].append(r)

            elapsed = time.perf_counter() - t_start
            overall = _summarize_ranks(list(ranks_map.values()))
            sorted_lat = sorted(latencies_ms)
            p50 = round(statistics.median(sorted_lat), 2) if sorted_lat else 0.0
            p95_idx = min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95)) if sorted_lat else 0
            p95 = round(sorted_lat[p95_idx], 2) if sorted_lat else 0.0

            mode_results[label] = ModeEvalMetrics(
                mode_label=label,
                modes=list(modes),
                total_questions=len(questions),
                empty_hits=empty_hits,
                hit_at_1=int(overall["hit@1"]),
                hit_at_5=int(overall["hit@5"]),
                found_at_8=int(overall["found@8"]),
                mrr=float(overall["mrr"]),
                median_chars=int(statistics.median(reply_chars)) if reply_chars else 0,
                p50_ms=p50,
                p95_ms=p95,
                total_elapsed_s=round(elapsed, 3),
                by_kind={k: _summarize_ranks(v) for k, v in sorted(by_kind_ranks.items())},
            )
            ranks_by_mode[label] = ranks_map

        degraded: list[RrfDeltaSample] = []
        improved = 0
        if "fts5" in ranks_by_mode and "fts5+grep" in ranks_by_mode:
            for q in questions:
                fr = ranks_by_mode["fts5"][q.id]
                hr = ranks_by_mode["fts5+grep"][q.id]
                if fr is not None and (hr is None or hr > fr):
                    degraded.append(
                        RrfDeltaSample(
                            question_id=q.id,
                            kind=q.kind,
                            fts5_rank=fr,
                            hybrid_rank=hr,
                            question=q.question[:120],
                        )
                    )
                elif hr is not None and (fr is None or hr < fr):
                    improved += 1

        miss_samples: list[dict[str, str]] = []
        if "fts5" in ranks_by_mode:
            for q in questions:
                if ranks_by_mode["fts5"][q.id] is None and len(miss_samples) < 8:
                    miss_samples.append(
                        {"id": q.id, "kind": q.kind, "question": q.question[:120]}
                    )

        return RecallEvalSetReport(
            dataset_name=dataset_name,
            total_sessions=total_sessions,
            total_messages=len(records),
            questions_evaluated=len(questions),
            read_only=read_only,
            mode_results=mode_results,
            rrf_degraded_count=len(degraded),
            rrf_improved_count=improved,
            rrf_degraded_samples=degraded[:10],
            fts5_miss_samples=miss_samples,
        )


def resolve_recall_eval_set_paths(
    dataset_dir: Path,
    set_name: str,
) -> tuple[Path, Path, Path | None]:
    """Resolve (questions_path, parquet_path, sessions_path) for standard recall-eval set names."""
    mapping: dict[str, tuple[str, str, str]] = {
        "sharegpt-en": (
            "sharegpt/questions-en.jsonl",
            "sharegpt/traces-en.parquet",
            "sharegpt/sessions-en.jsonl",
        ),
        "sharegpt-zh": (
            "sharegpt/questions-zh.jsonl",
            "sharegpt/traces-zh.parquet",
            "sharegpt/sessions-zh.jsonl",
        ),
        "funes-memory": (
            "funes-memory/questions.jsonl",
            "funes-memory/traces.parquet",
            "funes-memory/sessions.jsonl",
        ),
        "swe-chat-zh": (
            "swe-chat/questions-zh.jsonl",
            "swe-chat/traces.parquet",
            "swe-chat/sessions-zh.jsonl",
        ),
        "swe-chat-pt": (
            "swe-chat/questions-pt.jsonl",
            "swe-chat/traces.parquet",
            "swe-chat/sessions-pt.jsonl",
        ),
    }
    if set_name not in mapping:
        raise ValueError(f"Unknown recall-eval set {set_name!r}; expected one of {sorted(mapping)}")
    q_rel, pq_rel, s_rel = mapping[set_name]
    s_path = dataset_dir / s_rel
    return dataset_dir / q_rel, dataset_dir / pq_rel, s_path if s_path.is_file() else None


def _parse_mode_slice(raw: str) -> tuple[str, tuple[RetrievalMode, ...]]:
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    valid: list[RetrievalMode] = []
    for p in parts:
        if p not in ("fts5", "grep", "vector"):
            raise ValueError(f"Unsupported mode {p!r}")
        valid.append(p)  # type: ignore[arg-type]
    if not valid:
        raise ValueError(f"Empty mode slice: {raw!r}")
    return raw, tuple(valid)


def _format_report_markdown(reports: Sequence[RecallEvalSetReport]) -> str:
    lines = [
        "| Set | Msgs | Mode | Q | Empty | hit@1 | hit@5 | found@8 | MRR | p50 ms | p95 ms |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for rep in reports:
        for m in rep.mode_results.values():
            lines.append(
                f"| {rep.dataset_name} | {rep.total_messages} | {m.mode_label} | "
                f"{m.total_questions} | {m.empty_hits} | {m.hit_at_1} | {m.hit_at_5} | "
                f"{m.found_at_8} | {m.mrr:.3f} | {m.p50_ms:.1f} | {m.p95_ms:.1f} |"
            )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate Nyx retrieval on huggingface/recall-eval"
    )
    parser.add_argument("--dataset-dir", type=Path, required=True)
    parser.add_argument(
        "--sets",
        nargs="+",
        default=["sharegpt-en", "sharegpt-zh"],
        help="Dataset splits to run (sharegpt-en, sharegpt-zh, funes-memory, swe-chat-zh)",
    )
    parser.add_argument("--limit", type=int, default=None, help="Cap questions per set")
    parser.add_argument(
        "--modes",
        nargs="+",
        default=["fts5", "grep", "fts5+grep"],
        help="Mode slices to compare (e.g. fts5 grep fts5+grep)",
    )
    parser.add_argument("--read-only", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional JSON report output path",
    )
    args = parser.parse_args(argv)

    mode_slices = [_parse_mode_slice(raw) for raw in args.modes]
    reports: list[RecallEvalSetReport] = []
    for set_name in args.sets:
        q_path, pq_path, s_path = resolve_recall_eval_set_paths(args.dataset_dir, set_name)
        session_ids: set[str] | None = None
        if s_path is not None:
            session_ids = {
                str(json.loads(line)["session_id"])
                for line in s_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            }
        questions = load_recall_eval_questions(q_path, limit=args.limit)
        total_sessions, records = load_recall_eval_messages_from_parquet(
            pq_path,
            session_ids=session_ids,
        )
        rep = evaluate_nyx_on_records(
            dataset_name=set_name,
            total_sessions=total_sessions,
            records=records,
            questions=questions,
            mode_slices=mode_slices,
            read_only=bool(args.read_only),
        )
        reports.append(rep)

    print(_format_report_markdown(reports))
    for rep in reports:
        print(
            f"\n[{rep.dataset_name}] RRF vs FTS5: improved={rep.rrf_improved_count}, "
            f"degraded={rep.rrf_degraded_count}/{rep.questions_evaluated}"
        )
        if rep.rrf_degraded_samples:
            for sample in rep.rrf_degraded_samples[:3]:
                print(
                    f"  degraded {sample.question_id} ({sample.kind}): "
                    f"fts5={sample.fts5_rank} -> hybrid={sample.hybrid_rank} | {sample.question}"
                )

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps([r.model_dump() for r in reports], indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

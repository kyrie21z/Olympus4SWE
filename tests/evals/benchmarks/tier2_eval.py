"""Unified Tier 2 real-repo evaluation CLI and same-caliber comparison reporter.

Orchestrates the frozen Tier 2 public benchmarks (``FeatureBench`` 12-task slice
and ``SWE-EVO`` 10-task slice) on top of ``docker_workflow_eval`` while enforcing
Olympus4SWE's real-repo anti-leakage and execution invariants:

- Isolated container network (``network="isolated"`` + local gateway relay)
- Host-side git history stripping (``strip_git_history=True``)
- No fixed wall-clock hard kill by default (``agent_timeout_override_sec=0.0``)
  paired with progress-stall detection (``StallDetectionConfig``)
- Same-caliber baseline comparison output (``pure_pi`` vs ``olympus``) reporting
  ``Resolved Rate``, ``Fix Rate``, ``F2P Pass Rate``, ``P2P Pass Rate``,
  ``Tokens`` (avg / median / cache hit), and ``Duration`` (avg / median).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import statistics
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from tests.evals.benchmarks.docker_workflow_eval import (
    DEFAULT_CODEBUDDY_MODEL,
    DEFAULT_NETWORK_MODE,
    DEFAULT_STALL_CHECK_INTERVAL_SEC,
    DEFAULT_STALL_IDLE_THRESHOLD_SEC,
    DEFAULT_STALL_REPEAT_ERROR_THRESHOLD,
    PURE_CODEBUDDY_WORKFLOW,
    PURE_PI_WORKFLOW,
    DockerWorkflowEvaluator,
    EvalRunOptions,
    TrialResult,
    WorkflowArmSpec,
    _arm_requires_codebuddy,
    discover_host_codebuddy_layout,
    discover_host_pi_layout,
    discover_tasks,
    format_agent_timeout,
    load_key_ledger_pricing,
    validate_agent_timeout,
    write_scorecard_artifacts,
)
from tests.evals.benchmarks.featurebench_harbor import (
    DEFAULT_TIER2_MANIFEST_PATH as DEFAULT_FEATUREBENCH_MANIFEST_PATH,
)
from tests.evals.benchmarks.featurebench_harbor import (
    FeatureBenchManifest,
    export_featurebench_harbor,
    fetch_featurebench_split,
    load_featurebench_file,
    load_featurebench_manifest,
    verify_featurebench_slice_matches_manifest,
)
from tests.evals.benchmarks.swe_evo_harbor import (
    DEFAULT_TIER2_MANIFEST_PATH as DEFAULT_SWE_EVO_MANIFEST_PATH,
)
from tests.evals.benchmarks.swe_evo_harbor import (
    SweEvoManifest,
    export_swe_evo_harbor,
    fetch_swe_evo_split,
    load_swe_evo_file,
    load_swe_evo_manifest,
    verify_swe_evo_slice_matches_manifest,
)

OLYMPUS_BENCHMARK_METRICS_PREFIX = "OLYMPUS_BENCHMARK_METRICS="
DEFAULT_OLYMPUS_WORKFLOW = "pstack_craft"
Tier2SuiteName = Literal["featurebench", "swe_evo"]
VALID_SUITES: tuple[Tier2SuiteName, ...] = ("featurebench", "swe_evo")
Tier2DriverName = Literal["pi", "codebuddy"]
VALID_DRIVERS: tuple[Tier2DriverName, ...] = ("pi", "codebuddy")


@dataclass(frozen=True)
class TrialBenchmarkMetrics:
    """Normalized per-trial benchmark metrics for same-caliber comparison."""

    benchmark: str
    resolved: bool
    fix_rate: float
    f2p_passed: int
    f2p_total: int
    f2p_pass_rate: float
    p2p_passed: int
    p2p_total: int
    p2p_pass_rate: float
    source: str
    status: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_tier2_manifest(
    suite: Tier2SuiteName,
    *,
    manifest_path: Path | str | None = None,
) -> FeatureBenchManifest | SweEvoManifest:
    """Load the frozen Tier 2 manifest for ``suite``."""
    if suite == "featurebench":
        return load_featurebench_manifest(manifest_path or DEFAULT_FEATUREBENCH_MANIFEST_PATH)
    if suite == "swe_evo":
        return load_swe_evo_manifest(manifest_path or DEFAULT_SWE_EVO_MANIFEST_PATH)
    raise ValueError(f"unsupported Tier 2 suite: {suite!r}")


def default_tier2_arms(
    *,
    olympus_workflow: str = DEFAULT_OLYMPUS_WORKFLOW,
    driver: Tier2DriverName = "pi",
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    control_model: str | None = None,
) -> list[WorkflowArmSpec]:
    """Build default same-caliber arms (``pure_pi`` or ``pure_codebuddy`` vs ``olympus``)."""
    if driver == "codebuddy":
        resolved_model = (model or DEFAULT_CODEBUDDY_MODEL).strip()
        driver_spec = f"codebuddy@{resolved_model}" if resolved_model else "codebuddy"
        return [
            WorkflowArmSpec.parse(
                f"pure_codebuddy={PURE_CODEBUDDY_WORKFLOW}",
                default_model=resolved_model,
            ),
            WorkflowArmSpec.parse(
                f"olympus={olympus_workflow}",
                default_provider=provider,
                default_model=control_model,
                default_base_url=base_url,
                default_stage_driver=driver_spec,
                default_worker_driver=driver_spec,
                default_reviewer_driver=driver_spec,
            ),
        ]
    if driver != "pi":
        raise ValueError(f"unsupported Tier 2 driver: {driver!r}")
    return [
        WorkflowArmSpec.parse(
            f"pure_pi={PURE_PI_WORKFLOW}",
            default_provider=provider,
            default_model=model,
            default_base_url=base_url,
        ),
        WorkflowArmSpec.parse(
            f"olympus={olympus_workflow}",
            default_provider=provider,
            default_model=model,
            default_base_url=base_url,
        ),
    ]


def _clamp_rate(value: Any, *, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    numeric = float(value)
    if numeric < 0.0:
        return 0.0
    if numeric > 1.0:
        return 1.0
    return round(numeric, 6)


def _non_neg_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def parse_metrics_from_verifier_log(log_text: str | None) -> dict[str, Any] | None:
    """Extract the last ``OLYMPUS_BENCHMARK_METRICS=<json>`` object from a verifier log."""
    if not log_text:
        return None
    found: dict[str, Any] | None = None
    for raw_line in log_text.splitlines():
        idx = raw_line.find(OLYMPUS_BENCHMARK_METRICS_PREFIX)
        if idx == -1:
            continue
        payload_text = raw_line[idx + len(OLYMPUS_BENCHMARK_METRICS_PREFIX) :].strip()
        try:
            decoded = json.loads(payload_text)
        except json.JSONDecodeError:
            continue
        if isinstance(decoded, Mapping):
            found = dict(decoded)
    return found


def _load_trial_metrics_payload(trial: TrialResult) -> tuple[dict[str, Any] | None, str]:
    artifact_dir = Path(trial.artifact_dir) if trial.artifact_dir else None
    if artifact_dir is not None and artifact_dir.is_dir():
        for filename in ("swe_evo_result.json", "featurebench_result.json"):
            candidate = artifact_dir / filename
            if candidate.is_file():
                try:
                    decoded = json.loads(candidate.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(decoded, Mapping):
                    metrics = decoded.get("metrics")
                    if isinstance(metrics, Mapping):
                        return dict(metrics), filename
        verifier_log = artifact_dir / "verifier.log"
        if verifier_log.is_file():
            try:
                parsed = parse_metrics_from_verifier_log(verifier_log.read_text(encoding="utf-8"))
            except OSError:
                parsed = None
            if parsed is not None:
                return parsed, "verifier.log"

    parsed_tail = parse_metrics_from_verifier_log(trial.verifier_tail)
    if parsed_tail is not None:
        return parsed_tail, "verifier_tail"
    return None, "trial_fallback"


def extract_trial_benchmark_metrics(
    trial: TrialResult,
    *,
    suite: str,
    verifier_log_text: str | None = None,
    result_payload: Mapping[str, Any] | None = None,
) -> TrialBenchmarkMetrics:
    """Resolve normalized Fix Rate / F2P / P2P metrics for one ``TrialResult``."""
    raw_metrics: dict[str, Any] | None = None
    source = "trial_fallback"
    if isinstance(result_payload, Mapping):
        nested = result_payload.get("metrics")
        if isinstance(nested, Mapping):
            raw_metrics = dict(nested)
            source = "result_payload"
        elif "fix_rate" in result_payload:
            raw_metrics = dict(result_payload)
            source = "result_payload"
    if raw_metrics is None and verifier_log_text:
        parsed = parse_metrics_from_verifier_log(verifier_log_text)
        if parsed is not None:
            raw_metrics = parsed
            source = "verifier_log"
    if raw_metrics is None:
        raw_metrics, source = _load_trial_metrics_payload(trial)

    if raw_metrics is not None:
        return TrialBenchmarkMetrics(
            benchmark=str(raw_metrics.get("benchmark") or suite),
            resolved=bool(raw_metrics.get("resolved", trial.resolved)),
            fix_rate=_clamp_rate(
                raw_metrics.get("fix_rate"), default=1.0 if trial.resolved else 0.0
            ),
            f2p_passed=_non_neg_int(raw_metrics.get("f2p_passed")),
            f2p_total=_non_neg_int(raw_metrics.get("f2p_total")),
            f2p_pass_rate=_clamp_rate(
                raw_metrics.get("f2p_pass_rate"), default=1.0 if trial.resolved else 0.0
            ),
            p2p_passed=_non_neg_int(raw_metrics.get("p2p_passed")),
            p2p_total=_non_neg_int(raw_metrics.get("p2p_total")),
            p2p_pass_rate=_clamp_rate(
                raw_metrics.get("p2p_pass_rate"), default=1.0 if trial.resolved else 0.0
            ),
            source=source,
            status=str(raw_metrics.get("status") or trial.status),
        )

    fallback_fix = _clamp_rate(trial.reward, default=1.0 if trial.resolved else 0.0)
    if trial.failure_category in (
        "infra_error",
        "verifier_error",
        "verifier_timeout",
        "stalled",
        "timeout",
    ):
        fallback_fix = 0.0
    fallback_p2p = (
        1.0
        if (trial.resolved or (suite == "swe_evo" and fallback_fix > 0.0))
        else 0.0
    )
    return TrialBenchmarkMetrics(
        benchmark=suite,
        resolved=bool(trial.resolved),
        fix_rate=fallback_fix,
        f2p_passed=1 if trial.resolved else 0,
        f2p_total=1,
        f2p_pass_rate=fallback_fix,
        p2p_passed=1 if trial.resolved else 0,
        p2p_total=1,
        p2p_pass_rate=fallback_p2p,
        source=source,
        status=trial.failure_category if not trial.resolved else "passed",
    )


def build_tier2_comparison_report(
    suite: str,
    results: Sequence[TrialResult],
    *,
    slice_id: str | None = None,
    arm_order: Sequence[str] | None = None,
    task_order: Sequence[str] | None = None,
    trial_metrics_by_key: Mapping[tuple[str, str], TrialBenchmarkMetrics] | None = None,
) -> dict[str, Any]:
    """Build a same-caliber Tier 2 comparison report across arms (e.g. pure_pi vs olympus)."""
    arms = list(arm_order) if arm_order else sorted({r.arm for r in results})
    tasks = list(task_order) if task_order else sorted({r.task_id for r in results})
    by_key = {(r.task_id, r.arm): r for r in results}

    metrics_map: dict[tuple[str, str], TrialBenchmarkMetrics] = {}
    for trial in results:
        key = (trial.task_id, trial.arm)
        if trial_metrics_by_key and key in trial_metrics_by_key:
            metrics_map[key] = trial_metrics_by_key[key]
        else:
            metrics_map[key] = extract_trial_benchmark_metrics(trial, suite=suite)

    arm_summaries: dict[str, dict[str, Any]] = {}
    for arm in arms:
        arm_rows = [r for r in results if r.arm == arm]
        arm_metrics = [metrics_map[(r.task_id, r.arm)] for r in arm_rows]
        total = len(arm_rows)
        valid_rows = [
            r
            for r in arm_rows
            if r.failure_category not in ("infra_error", "verifier_error", "verifier_timeout")
        ]
        resolved = sum(1 for r in arm_rows if r.resolved)
        stalled = sum(
            1 for r in arm_rows if r.status == "stalled" or r.failure_category == "stalled"
        )
        timed_out = sum(
            1 for r in arm_rows if r.status == "timeout" or r.failure_category == "timeout"
        )

        fix_rates = [m.fix_rate for m in arm_metrics]
        f2p_rates = [m.f2p_pass_rate for m in arm_metrics]
        p2p_rates = [m.p2p_pass_rate for m in arm_metrics]
        tokens = [int(r.token_usage.get("total_tokens") or 0) for r in arm_rows]
        input_tokens = sum(int(r.token_usage.get("input_tokens") or 0) for r in arm_rows)
        output_tokens = sum(int(r.token_usage.get("output_tokens") or 0) for r in arm_rows)
        cache_read = sum(int(r.token_usage.get("cache_read_tokens") or 0) for r in arm_rows)
        denom = input_tokens + cache_read
        agent_secs = [float(r.agent_duration_sec) for r in arm_rows]
        verifier_secs = [float(r.verifier_duration_sec) for r in arm_rows]

        arm_summaries[arm] = {
            "workflow": arm_rows[0].workflow if arm_rows else arm,
            "model": arm_rows[0].model if arm_rows else "",
            "total": total,
            "valid_trials": len(valid_rows),
            "resolved": resolved,
            "resolved_rate": round(resolved / total, 4) if total else 0.0,
            "fix_rate": round(sum(fix_rates) / total, 4) if total else 0.0,
            "f2p_pass_rate": round(sum(f2p_rates) / total, 4) if total else 0.0,
            "p2p_pass_rate": round(sum(p2p_rates) / total, 4) if total else 0.0,
            "total_tokens": sum(tokens),
            "avg_tokens": round(sum(tokens) / total, 1) if total else 0.0,
            "median_tokens": round(statistics.median(tokens), 1) if tokens else 0.0,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read,
            "cache_hit_rate": round(cache_read / denom, 4) if denom > 0 else 0.0,
            "avg_agent_sec": round(sum(agent_secs) / total, 2) if total else 0.0,
            "median_agent_sec": round(statistics.median(agent_secs), 2) if agent_secs else 0.0,
            "avg_verifier_sec": round(sum(verifier_secs) / total, 2) if total else 0.0,
            "stalled": stalled,
            "timed_out": timed_out,
            "failure_breakdown": dict(Counter(r.failure_category for r in arm_rows)),
        }

    head_to_head: dict[str, Any] | None = None
    if len(arms) == 2:
        arm_a, arm_b = arms
        both_pass: list[str] = []
        only_a: list[str] = []
        only_b: list[str] = []
        both_fail: list[str] = []
        for task_id in tasks:
            ra = by_key.get((task_id, arm_a))
            rb = by_key.get((task_id, arm_b))
            if ra is None or rb is None:
                continue
            if ra.resolved and rb.resolved:
                both_pass.append(task_id)
            elif ra.resolved:
                only_a.append(task_id)
            elif rb.resolved:
                only_b.append(task_id)
            else:
                both_fail.append(task_id)
        sa = arm_summaries[arm_a]
        sb = arm_summaries[arm_b]
        head_to_head = {
            "arm_a": arm_a,
            "arm_b": arm_b,
            "both_pass": both_pass,
            "only_arm_a": only_a,
            "only_arm_b": only_b,
            "both_fail": both_fail,
            "resolved_rate_delta": round(sa["resolved_rate"] - sb["resolved_rate"], 4),
            "fix_rate_delta": round(sa["fix_rate"] - sb["fix_rate"], 4),
            "f2p_pass_rate_delta": round(sa["f2p_pass_rate"] - sb["f2p_pass_rate"], 4),
            "p2p_pass_rate_delta": round(sa["p2p_pass_rate"] - sb["p2p_pass_rate"], 4),
            "token_ratio_a_over_b": (
                round(sa["avg_tokens"] / sb["avg_tokens"], 3) if sb["avg_tokens"] > 0 else None
            ),
            "agent_time_ratio_a_over_b": (
                round(sa["avg_agent_sec"] / sb["avg_agent_sec"], 3)
                if sb["avg_agent_sec"] > 0
                else None
            ),
        }

    per_task: list[dict[str, Any]] = []
    for task_id in tasks:
        row: dict[str, Any] = {"task_id": task_id, "arms": {}}
        for arm in arms:
            matched_trial = by_key.get((task_id, arm))
            if matched_trial is None:
                continue
            bm = metrics_map[(task_id, arm)]
            row["arms"][arm] = {
                "resolved": matched_trial.resolved,
                "status": matched_trial.status,
                "failure_category": matched_trial.failure_category,
                "fix_rate": bm.fix_rate,
                "f2p_passed": bm.f2p_passed,
                "f2p_total": bm.f2p_total,
                "f2p_pass_rate": bm.f2p_pass_rate,
                "p2p_passed": bm.p2p_passed,
                "p2p_total": bm.p2p_total,
                "p2p_pass_rate": bm.p2p_pass_rate,
                "total_tokens": int(matched_trial.token_usage.get("total_tokens") or 0),
                "agent_duration_sec": matched_trial.agent_duration_sec,
                "verifier_duration_sec": matched_trial.verifier_duration_sec,
                "metrics_source": bm.source,
            }
        per_task.append(row)

    return {
        "schema_version": "olympus.tier2_comparison.v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "suite": suite,
        "slice_id": slice_id,
        "arms": arms,
        "tasks": tasks,
        "arm_summaries": arm_summaries,
        "head_to_head": head_to_head,
        "per_task": per_task,
    }


def render_tier2_comparison_markdown(report: Mapping[str, Any]) -> str:
    """Render a decision-ready Markdown comparison table for Tier 2 benchmarks."""
    arms: list[str] = list(report["arms"])
    summaries: Mapping[str, Mapping[str, Any]] = report["arm_summaries"]
    lines = [
        f"# Olympus Tier 2 Benchmark Comparison (`{report['suite']}`)",
        "",
        f"- Generated: `{report['generated_at']}`",
        f"- Slice: `{report.get('slice_id') or '-'}` | "
        f"Tasks: `{len(report['tasks'])}` | Arms: `{', '.join(arms)}`",
        "",
        "## Arm Summary (Same-Caliber Comparison)",
        "",
        (
            "| Arm | Workflow | Model | Resolved | Fix Rate | F2P Pass | P2P Pass "
            "| Avg Tokens (Med) | Cache Hit | Avg Agent (s) | Stalled | Failures |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for arm in arms:
        s = summaries[arm]
        fail_str = ", ".join(
            f"{k}:{v}" for k, v in sorted(s["failure_breakdown"].items()) if k != "passed"
        ) or "-"
        lines.append(
            f"| `{arm}` | `{s['workflow']}` | `{s['model'] or '-'}` "
            f"| {s['resolved']}/{s['total']} ({s['resolved_rate'] * 100:.1f}%) "
            f"| {s['fix_rate'] * 100:.1f}% "
            f"| {s['f2p_pass_rate'] * 100:.1f}% "
            f"| {s['p2p_pass_rate'] * 100:.1f}% "
            f"| {s['avg_tokens']:,.0f} ({s['median_tokens']:,.0f}) "
            f"| {s['cache_hit_rate'] * 100:.1f}% "
            f"| {s['avg_agent_sec']:.1f} "
            f"| {s['stalled']} "
            f"| {fail_str} |"
        )

    h2h = report.get("head_to_head")
    if isinstance(h2h, Mapping):
        lines.extend(
            [
                "",
                f"## Head-to-Head (`{h2h['arm_a']}` vs `{h2h['arm_b']}`)",
                "",
                f"- Resolved Delta (`{h2h['arm_a']} - {h2h['arm_b']}`): "
                f"`{h2h['resolved_rate_delta'] * 100:+.1f} pp`",
                f"- Fix Rate Delta (`{h2h['arm_a']} - {h2h['arm_b']}`): "
                f"`{h2h['fix_rate_delta'] * 100:+.1f} pp`",
                f"- F2P Delta: `{h2h['f2p_pass_rate_delta'] * 100:+.1f} pp` | "
                f"P2P Delta: `{h2h['p2p_pass_rate_delta'] * 100:+.1f} pp`",
                f"- Token Ratio (`A/B`): `{h2h['token_ratio_a_over_b']}` | "
                f"Agent Time Ratio (`A/B`): `{h2h['agent_time_ratio_a_over_b']}`",
                f"- Both Pass: `{len(h2h['both_pass'])}` | "
                f"Only `{h2h['arm_a']}`: `{len(h2h['only_arm_a'])}` | "
                f"Only `{h2h['arm_b']}`: `{len(h2h['only_arm_b'])}` | "
                f"Both Fail: `{len(h2h['both_fail'])}`",
            ]
        )

    header = "| Task | " + " | ".join(f"`{arm}`" for arm in arms) + " |"
    sep = "| --- | " + " | ".join("---" for _ in arms) + " |"
    lines.extend(["", "## Per-Task Matrix", "", header, sep])
    for task_entry in report["per_task"]:
        cells: list[str] = []
        for arm in arms:
            arm_data = task_entry["arms"].get(arm)
            if not arm_data:
                cells.append("-")
                continue
            badge = "PASS" if arm_data["resolved"] else f"FAIL({arm_data['failure_category']})"
            tok_k = arm_data["total_tokens"] / 1000.0
            cells.append(
                f"{badge} · Fix {arm_data['fix_rate'] * 100:.0f}% · "
                f"F2P {arm_data['f2p_pass_rate'] * 100:.0f}% · "
                f"P2P {arm_data['p2p_pass_rate'] * 100:.0f}% · "
                f"{tok_k:.1f}k tok · {arm_data['agent_duration_sec']:.0f}s"
            )
        lines.append(f"| `{task_entry['task_id']}` | " + " | ".join(cells) + " |")

    return "\n".join(lines) + "\n"


def write_tier2_comparison_artifacts(
    output_dir: Path | str,
    report: Mapping[str, Any],
) -> tuple[Path, Path]:
    """Write ``tier2_comparison.json`` and ``tier2_comparison.md`` under ``output_dir``."""
    out_root = Path(output_dir).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    json_path = out_root / "tier2_comparison.json"
    md_path = out_root / "tier2_comparison.md"
    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_tier2_comparison_markdown(report), encoding="utf-8")
    return json_path, md_path


def load_results_from_scorecard(
    scorecard_path: Path | str,
) -> tuple[list[TrialResult], list[str], list[str]]:
    """Load ``TrialResult`` entries and arm/task order from a scorecard JSON."""
    payload = json.loads(Path(scorecard_path).expanduser().resolve().read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping) or not isinstance(payload.get("trials"), list):
        raise ValueError(f"invalid scorecard.json at {scorecard_path}")
    results = [TrialResult.from_dict(item) for item in payload["trials"]]
    arms = [str(item) for item in (payload.get("arms") or [])]
    tasks = [str(item) for item in (payload.get("tasks") or [])]
    return results, arms, tasks


def build_arg_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for the unified Tier 2 benchmark runner."""
    parser = argparse.ArgumentParser(
        prog="python -m tests.evals.benchmarks.tier2_eval",
        description=(
            "Run or dry-run frozen Tier 2 benchmarks (FeatureBench 12-task / SWE-EVO 10-task) "
            "and emit same-caliber pure_pi vs olympus comparison reports."
        ),
    )
    parser.add_argument(
        "--suite",
        choices=("featurebench", "swe_evo", "all"),
        default="featurebench",
        help="Tier 2 benchmark suite to target (default: featurebench).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Optional override path for a single suite's frozen manifest JSON.",
    )
    parser.add_argument(
        "--tasks-root",
        type=Path,
        default=None,
        help="Directory containing materialized Harbor tasks (or target dir when materializing).",
    )
    parser.add_argument(
        "--materialize-from",
        type=Path,
        default=None,
        help="Optional local dataset JSON/JSONL file to materialize tasks before running.",
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Fetch dataset records from HuggingFace when materializing tasks.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output directory for scorecard and tier2_comparison artifacts.",
    )
    parser.add_argument(
        "--arm",
        action="append",
        default=None,
        help="Arm spec ('label=workflow[@model]'). Defaults to pure_pi vs olympus.",
    )
    parser.add_argument(
        "--olympus-workflow",
        type=str,
        default=DEFAULT_OLYMPUS_WORKFLOW,
        help=f"Olympus workflow for the default olympus arm (default: {DEFAULT_OLYMPUS_WORKFLOW}).",
    )
    parser.add_argument(
        "--driver",
        choices=VALID_DRIVERS,
        default="pi",
        help="External coding agent driver for default same-caliber arms (default: pi).",
    )
    parser.add_argument("--provider", type=str, default=None, help="Default LLM provider.")
    parser.add_argument("--model", type=str, default=None, help="Default LLM model.")
    parser.add_argument(
        "--control-model",
        type=str,
        default=None,
        help="Optional control-plane provider model for the olympus arm when --driver codebuddy.",
    )
    parser.add_argument("--base-url", type=str, default=None, help="Default LLM base URL.")
    parser.add_argument(
        "--codebuddy-bin",
        type=Path,
        default=None,
        help="Optional host CodeBuddy CLI executable mounted read-only into containers.",
    )
    parser.add_argument(
        "--codebuddy-auth-file",
        type=Path,
        default=None,
        help="Optional host CodeBuddy auth info file mounted read-only into containers.",
    )
    parser.add_argument(
        "--node-bin",
        type=Path,
        default=None,
        help="Optional host Node binary mounted read-only alongside host Pi/CodeBuddy.",
    )
    parser.add_argument(
        "--no-host-codebuddy",
        action="store_true",
        help="Disable mounting host CodeBuddy CLI and Node into containers.",
    )
    parser.add_argument(
        "--task",
        action="append",
        default=None,
        help="Optional manifest task slug filter (repeatable).",
    )
    parser.add_argument(
        "--providers-file",
        type=Path,
        default=None,
        help="Optional providers.json path forwarded into containers.",
    )
    parser.add_argument(
        "--network",
        type=str,
        default=DEFAULT_NETWORK_MODE,
        help=f"Docker network mode (default: {DEFAULT_NETWORK_MODE}).",
    )
    parser.add_argument(
        "--no-strip-git-history",
        action="store_true",
        help="Disable host-side git history stripping (NOT recommended for real evals).",
    )
    parser.add_argument(
        "--agent-timeout",
        type=float,
        default=0.0,
        help="Agent wall-clock timeout in seconds; 0 disables wall-clock kill (default: 0).",
    )
    parser.add_argument(
        "--verifier-timeout",
        type=float,
        default=None,
        help="Optional verifier timeout override in seconds.",
    )
    parser.add_argument(
        "--stall-check-interval",
        type=float,
        default=DEFAULT_STALL_CHECK_INTERVAL_SEC,
        help=(
            "StallMonitor polling interval in seconds "
            f"(default: {DEFAULT_STALL_CHECK_INTERVAL_SEC:g})."
        ),
    )
    parser.add_argument(
        "--stall-idle-threshold",
        type=float,
        default=DEFAULT_STALL_IDLE_THRESHOLD_SEC,
        help=(
            "StallMonitor idle threshold in seconds "
            f"(default: {DEFAULT_STALL_IDLE_THRESHOLD_SEC:g})."
        ),
    )
    parser.add_argument(
        "--stall-repeat-error-threshold",
        type=int,
        default=DEFAULT_STALL_REPEAT_ERROR_THRESHOLD,
        help=(
            f"StallMonitor identical repeated error threshold "
            f"(default: {DEFAULT_STALL_REPEAT_ERROR_THRESHOLD})."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional maximum number of manifest tasks to include.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="Maximum concurrent Docker trials (default: 1).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate manifests, arms, anti-leakage & stall config and print plan JSON.",
    )
    parser.add_argument(
        "--report-from",
        type=Path,
        default=None,
        help="Generate tier2_comparison.{json,md} offline from an existing scorecard.json.",
    )
    return parser


def _resolve_arms(args: argparse.Namespace) -> list[WorkflowArmSpec]:
    if not args.arm:
        return default_tier2_arms(
            olympus_workflow=args.olympus_workflow,
            driver=args.driver,
            provider=args.provider,
            model=args.model,
            base_url=args.base_url,
            control_model=args.control_model,
        )
    if args.driver == "codebuddy":
        resolved_model = (args.model or DEFAULT_CODEBUDDY_MODEL).strip()
        driver_spec = f"codebuddy@{resolved_model}" if resolved_model else "codebuddy"
        resolved_arms: list[WorkflowArmSpec] = []
        for raw in args.arm:
            parsed = WorkflowArmSpec.parse(
                raw,
                default_provider=args.provider,
                default_model=resolved_model,
                default_base_url=args.base_url,
                default_stage_driver=driver_spec,
                default_worker_driver=driver_spec,
                default_reviewer_driver=driver_spec,
            )
            if not parsed.is_bare and "@" not in raw.split("=", 1)[-1]:
                parsed = WorkflowArmSpec(
                    label=parsed.label,
                    workflow=parsed.workflow,
                    provider=parsed.provider,
                    model=args.control_model,
                    base_url=parsed.base_url,
                    gate_policy=parsed.gate_policy,
                    stage_driver=parsed.stage_driver,
                    worker_driver=parsed.worker_driver,
                    reviewer_driver=parsed.reviewer_driver,
                    hillclimb_config=parsed.hillclimb_config,
                    extra_cli_args=parsed.extra_cli_args,
                )
            resolved_arms.append(parsed)
        return resolved_arms
    return [
        WorkflowArmSpec.parse(
            raw,
            default_provider=args.provider,
            default_model=args.model,
            default_base_url=args.base_url,
        )
        for raw in args.arm
    ]


def _select_manifest_tasks(
    manifest: FeatureBenchManifest | SweEvoManifest,
    *,
    requested_slugs: Sequence[str] | None,
    limit: int | None,
) -> tuple[list[str], list[str]]:
    pairs = list(zip(manifest.instance_ids, manifest.task_slugs, strict=True))
    if requested_slugs:
        wanted = [s.strip() for s in requested_slugs if s.strip()]
        by_slug = {slug: inst_id for inst_id, slug in pairs}
        missing = [slug for slug in wanted if slug not in by_slug]
        if missing:
            raise ValueError(
                f"requested --task slug(s) not in manifest {manifest.slice_id!r}: {missing}"
            )
        pairs = [(by_slug[slug], slug) for slug in wanted]
    if limit is not None:
        pairs = pairs[:limit]
    return [inst_id for inst_id, _ in pairs], [slug for _, slug in pairs]


def _materialize_suite(
    suite: Tier2SuiteName,
    manifest: FeatureBenchManifest | SweEvoManifest,
    *,
    tasks_root: Path,
    materialize_from: Path | None,
    agent_timeout_sec: float,
    verifier_timeout_sec: float | None,
) -> Path:
    if suite == "featurebench":
        assert isinstance(manifest, FeatureBenchManifest)
        instances = (
            load_featurebench_file(materialize_from, instance_ids=manifest.instance_ids)
            if materialize_from is not None
            else fetch_featurebench_split(manifest.split, instance_ids=manifest.instance_ids)
        )
        matched = verify_featurebench_slice_matches_manifest(instances, manifest, strict=True)
        export_featurebench_harbor(
            matched,
            tasks_root,
            instance_ids=manifest.instance_ids,
            agent_timeout_sec=agent_timeout_sec,
            verifier_timeout_sec=verifier_timeout_sec,
        )
        return tasks_root

    assert isinstance(manifest, SweEvoManifest)
    instances_evo = (
        load_swe_evo_file(materialize_from, instance_ids=manifest.instance_ids)
        if materialize_from is not None
        else fetch_swe_evo_split(manifest.split, instance_ids=manifest.instance_ids)
    )
    matched_evo = verify_swe_evo_slice_matches_manifest(instances_evo, manifest, strict=True)
    export_swe_evo_harbor(
        matched_evo,
        tasks_root,
        instance_ids=manifest.instance_ids,
        agent_timeout_sec=agent_timeout_sec,
        verifier_timeout_sec=verifier_timeout_sec,
    )
    return tasks_root


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for Tier 2 benchmark dry-run, offline report generation, and live runs."""
    args = build_arg_parser().parse_args(argv)
    if args.limit is not None and args.limit <= 0:
        print(f"error: --limit must be a positive integer, got {args.limit}", file=sys.stderr)
        return 2
    if args.suite == "all" and args.manifest is not None:
        print("error: --manifest cannot be used with --suite all", file=sys.stderr)
        return 2

    agent_timeout = validate_agent_timeout(args.agent_timeout, name="agent_timeout")
    suites: tuple[Tier2SuiteName, ...] = (
        VALID_SUITES if args.suite == "all" else (args.suite,)
    )

    if args.report_from is not None:
        if len(suites) != 1:
            print(
                "error: --report-from requires a single --suite (featurebench or swe_evo)",
                file=sys.stderr,
            )
            return 2
        suite = suites[0]
        manifest = load_tier2_manifest(suite, manifest_path=args.manifest)
        results, arm_order, task_order = load_results_from_scorecard(args.report_from)
        report = build_tier2_comparison_report(
            suite,
            results,
            slice_id=manifest.slice_id,
            arm_order=arm_order or None,
            task_order=task_order or None,
        )
        if args.output is not None:
            json_path, md_path = write_tier2_comparison_artifacts(args.output, report)
            print(
                json.dumps(
                    {
                        "suite": suite,
                        "slice_id": manifest.slice_id,
                        "comparison_json": str(json_path),
                        "comparison_md": str(md_path),
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    arms = _resolve_arms(args)

    if args.dry_run:
        suite_plans: list[dict[str, Any]] = []
        for suite in suites:
            manifest = load_tier2_manifest(suite, manifest_path=args.manifest)
            try:
                instance_ids, task_slugs = _select_manifest_tasks(
                    manifest,
                    requested_slugs=args.task,
                    limit=args.limit,
                )
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            suite_plans.append(
                {
                    "suite": suite,
                    "slice_id": manifest.slice_id,
                    "dataset": manifest.dataset,
                    "split": manifest.split,
                    "task_count": len(instance_ids),
                    "instance_ids": instance_ids,
                    "task_slugs": task_slugs,
                }
            )
        plan = {
            "dry_run": True,
            "suites": suite_plans,
            "arms": [asdict(arm) for arm in arms],
            "anti_leakage": {
                "strip_git_history": not args.no_strip_git_history,
                "network": args.network,
            },
            "execution_policy": {
                "agent_timeout_sec": agent_timeout,
                "agent_timeout": format_agent_timeout(agent_timeout),
                "stall_detection": {
                    "enabled": args.stall_check_interval > 0.0,
                    "check_interval_sec": args.stall_check_interval,
                    "idle_threshold_sec": args.stall_idle_threshold,
                    "repeat_error_threshold": args.stall_repeat_error_threshold,
                },
            },
        }
        print(json.dumps(plan, indent=2, ensure_ascii=False))
        return 0

    if args.output is None:
        print("error: --output is required for live execution", file=sys.stderr)
        return 2
    if args.tasks_root is None:
        print("error: --tasks-root is required for live execution", file=sys.stderr)
        return 2

    summaries: list[dict[str, Any]] = []
    for suite in suites:
        manifest = load_tier2_manifest(suite, manifest_path=args.manifest)
        suite_tasks_root = (
            args.tasks_root / suite if len(suites) > 1 else args.tasks_root
        ).expanduser().resolve()
        suite_output_dir = (
            args.output / suite if len(suites) > 1 else args.output
        ).expanduser().resolve()

        if args.materialize_from is not None and args.fetch:
            print("error: specify at most one of --materialize-from or --fetch", file=sys.stderr)
            return 2

        if args.materialize_from is not None or args.fetch:
            _materialize_suite(
                suite,
                manifest,
                tasks_root=suite_tasks_root,
                materialize_from=args.materialize_from,
                agent_timeout_sec=agent_timeout,
                verifier_timeout_sec=args.verifier_timeout,
            )

        try:
            _, selected_slugs = _select_manifest_tasks(
                manifest,
                requested_slugs=args.task,
                limit=args.limit,
            )
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        tasks = discover_tasks(suite_tasks_root, task_ids=selected_slugs)
        discovered_uv = shutil.which("uv")
        discovered_opencode = shutil.which("opencode")
        default_uv_cache = (Path.home() / ".cache" / "uv").expanduser()
        default_uv_python = (Path.home() / ".local" / "share" / "uv" / "python").expanduser()
        wants_codebuddy = not args.no_host_codebuddy and (
            args.driver == "codebuddy" or any(_arm_requires_codebuddy(a) for a in arms)
        )
        options = EvalRunOptions(
            output_dir=suite_output_dir,
            providers_file=(
                args.providers_file.expanduser().resolve()
                if args.providers_file and args.providers_file.expanduser().is_file()
                else None
            ),
            network=args.network,
            strip_git_history=not args.no_strip_git_history,
            uv_cache_dir=default_uv_cache.resolve() if default_uv_cache.is_dir() else None,
            uv_python_dir=default_uv_python.resolve() if default_uv_python.is_dir() else None,
            uv_bin=Path(discovered_uv).resolve() if discovered_uv else None,
            opencode_bin=Path(discovered_opencode).resolve() if discovered_opencode else None,
            host_pi_layout=discover_host_pi_layout(node_bin=args.node_bin),
            host_codebuddy_layout=(
                discover_host_codebuddy_layout(
                    codebuddy_bin=args.codebuddy_bin,
                    node_bin=args.node_bin,
                    auth_file=args.codebuddy_auth_file,
                )
                if wants_codebuddy
                else None
            ),
            agent_timeout_override_sec=agent_timeout,
            verifier_timeout_override_sec=args.verifier_timeout,
            stall_check_interval_sec=args.stall_check_interval,
            stall_idle_threshold_sec=args.stall_idle_threshold,
            stall_repeat_error_threshold=args.stall_repeat_error_threshold,
            pricing_by_model=load_key_ledger_pricing(),
        )
        evaluator = DockerWorkflowEvaluator(options)
        results = asyncio.run(
            evaluator.run_matrix(tasks, arms, concurrency=max(1, int(args.concurrency)))
        )
        arm_order = [arm.label for arm in arms]
        task_order = [task.task_id for task in tasks]
        scorecard_json, scorecard_md, _ = write_scorecard_artifacts(
            suite_output_dir,
            results,
            arm_order=arm_order,
            task_order=task_order,
            agent_timeout_sec=agent_timeout,
        )
        comparison = build_tier2_comparison_report(
            suite,
            results,
            slice_id=manifest.slice_id,
            arm_order=arm_order,
            task_order=task_order,
        )
        comp_json, comp_md = write_tier2_comparison_artifacts(suite_output_dir, comparison)
        summaries.append(
            {
                "suite": suite,
                "slice_id": manifest.slice_id,
                "scorecard_json": str(scorecard_json),
                "scorecard_md": str(scorecard_md),
                "comparison_json": str(comp_json),
                "comparison_md": str(comp_md),
            }
        )

    print(json.dumps({"suites": summaries}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

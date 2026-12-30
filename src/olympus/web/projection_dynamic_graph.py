"""Dynamic execution graph projection for Zeus/Hermes/Hephaestus/Argus topologies."""

from __future__ import annotations

import re
from collections.abc import (
    Mapping,
    Sequence,
)
from typing import Any

from olympus.core.contracts import (
    BudgetLedger,
    RunEvent,
    RunStatus,
)
from olympus.core.verification_contracts import (
    VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED,
    VERIFICATION_EVENT_FAST_CHECK_COMPLETED,
    VERIFICATION_EVENT_ROUND_COMPLETED,
    VERIFICATION_EVENT_ROUND_STARTED,
    VERIFICATION_EVENT_SPEC_FROZEN,
    VERIFICATION_EVENT_STOP_LOSS_ESCALATED,
)
from olympus.web.projection_common import (
    _duration_ms_between,
    _hermes_progress_summary,
    _iso_sort_timestamp,
    _scrub_worker_text,
)

_DYNAMIC_HERMES_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "hermes.plan_updated",
        "hermes.tool_called",
        "hermes.worker_spawned",
        "hermes.worker_completed",
        "hermes.worker_failed",
        "hermes.worker_timed_out",
        "hermes.worker_cancelled",
        "hermes.worker_promoted",
        "hermes.worker_promotion_rejected",
    }
)

_PLAN_PHASE_LABELS: dict[str, str] = {
    "discover": "探索",
    "implement": "实现",
    "verify": "验证",
    "other": "步骤",
}

_PLAN_PHASE_TO_ROLE: dict[str, str] = {
    "discover": "explorer",
    "implement": "builder",
    "verify": "verifier",
    "other": "builder",
}


def _parse_plan_steps_payload(raw_steps: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_steps, list):
        return []
    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_steps[:20]:
        if not isinstance(item, Mapping):
            continue
        raw_id = str(item.get("id") or "").strip()
        raw_label = _scrub_worker_text(str(item.get("label") or "").strip(), max_chars=160)
        if not raw_id or not raw_label or raw_id in seen_ids:
            continue
        seen_ids.add(raw_id)
        raw_phase = str(item.get("phase") or "implement").strip().lower()
        phase = raw_phase if raw_phase in _PLAN_PHASE_LABELS else "implement"
        raw_status = str(item.get("status") or "pending").strip().lower()
        status = (
            raw_status
            if raw_status in ("pending", "in_progress", "done", "skipped")
            else "pending"
        )
        raw_deps = item.get("depends_on")
        deps: list[str] = []
        if isinstance(raw_deps, list):
            for d in raw_deps[:10]:
                dep = str(d or "").strip()
                if dep and dep != raw_id and dep not in deps:
                    deps.append(dep)
        parsed.append(
            {
                "id": raw_id,
                "label": raw_label,
                "phase": phase,
                "status": status,
                "depends_on": deps,
            }
        )
    return parsed


def _settled_event_tokens(payload: Mapping[str, Any]) -> tuple[int, int, int]:
    if payload.get("unknown") is True:
        return (0, 0, 0)
    inp = max(0, int(payload.get("input_tokens") or 0))
    out = max(0, int(payload.get("output_tokens") or 0))
    cache_read = max(0, int(payload.get("cache_read_tokens") or 0))
    cache_write = max(0, int(payload.get("cache_write_tokens") or 0))
    return (inp, out, inp + out + cache_read + cache_write)


_HERMES_VERIFIER_ROUND_RE = re.compile(r"^hermes_verifier:round_(\d+)$", re.IGNORECASE)


def _classify_dynamic_actor_role(
    actor: str,
    payload: Mapping[str, Any],
    worker_roles: Mapping[str, str],
) -> str:
    raw = (actor or "").strip().lower()
    worker_id = payload.get("worker_id")
    if isinstance(worker_id, str) and worker_id in worker_roles:
        return "argus" if worker_roles[worker_id].lower() == "verifier" else "hephaestus"
    if raw.startswith("zeus"):
        return "zeus"
    if raw.startswith("hermes_verifier"):
        return "argus"
    if raw.startswith("hermes_worker:"):
        parts = raw.split(":")
        subrole = parts[1] if len(parts) >= 2 else ""
        return "argus" if subrole == "verifier" else "hephaestus"
    if raw == "hermes" or raw.startswith("hermes:"):
        return "hermes"
    if raw.startswith(("argus", "momus", "verifier")):
        return "argus"
    if raw.startswith(("hephaestus", "builder", "ops", "researcher", "worker")):
        return "hephaestus"
    return "hermes"


def _normalize_worker_graph_status(raw_status: str) -> str:
    norm = raw_status.strip().lower()
    if norm in ("running", "spawning", "queued", "pending", "created"):
        return "running"
    if norm == "completed":
        return "completed"
    if norm == "cancelled":
        return "cancelled"
    if norm in ("failed", "timed_out", "blocked"):
        return "failed"
    return "pending"


def _build_dynamic_execution_graph(
    *,
    run_id: str,
    title: str,
    raw_input: str,
    workflow_name: str,
    run_status: RunStatus,
    events: Sequence[RunEvent],
    hermes_workers: Sequence[Mapping[str, Any]],
    post_dag: Mapping[str, Any] | None,
    active_pause: Mapping[str, Any] | None,
    ledger: BudgetLedger,
    created_at: str,
) -> dict[str, Any] | None:
    is_dynamic = (
        run_id.startswith("orch-")
        or workflow_name == "hermes_orchestrator"
        or bool(hermes_workers)
        or any(ev.event_type in _DYNAMIC_HERMES_EVENT_TYPES for ev in events)
    )
    if not is_dynamic:
        return None

    worker_roles: dict[str, str] = {
        str(w["worker_id"]): str(w.get("role") or "builder")
        for w in hermes_workers
        if w.get("worker_id")
    }
    chronological_workers = sorted(
        hermes_workers,
        key=lambda item: (
            _iso_sort_timestamp(item.get("started_at")),
            str(item.get("worker_id") or ""),
        ),
    )
    impl_workers = [
        w for w in chronological_workers if str(w.get("role") or "").lower() != "verifier"
    ]
    verifier_workers = [
        w for w in chronological_workers if str(w.get("role") or "").lower() == "verifier"
    ]

    zeus_actions: list[dict[str, Any]] = []
    hermes_actions: list[dict[str, Any]] = []
    worker_actions: dict[str, list[dict[str, Any]]] = {}
    worker_event_tokens: dict[str, tuple[int, int, int, int]] = {}
    hermes_tool_calls = 0
    hermes_tool_duration_ms = 0

    role_stats: dict[str, dict[str, int]] = {
        "zeus": {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_ms": 0,
            "node_count": 1,
        },
        "hermes": {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_ms": 0,
            "node_count": 1,
        },
        "hephaestus": {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_ms": 0,
            "node_count": len(impl_workers),
        },
        "argus": {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_ms": 0,
            "node_count": 0,
        },
    }

    argus_rounds: dict[int, dict[str, Any]] = {}
    argus_round_tokens: dict[int, tuple[int, int, int, int]] = {}
    active_stop_loss_pause = bool(
        isinstance(active_pause, Mapping)
        and str(active_pause.get("pause_kind") or "").strip().lower() == "verification_stop_loss"
    )
    stop_loss_triggered = active_stop_loss_pause
    stop_loss_round: int | None = None
    latest_verdict: str | None = None
    latest_round = 0
    latest_argus_seq = 0
    latest_worker_spawn_seq = 0
    latest_plan_steps: list[dict[str, Any]] = []
    worker_spawn_plan_steps: dict[str, str] = {}
    benchmark_guard_state: dict[str, Any] | None = None
    hermes_first_ts: str | None = None
    hermes_last_ts: str | None = None
    zeus_first_ts: str | None = created_at
    zeus_last_ts: str | None = created_at

    def _add_action(target: list[dict[str, Any]], item: dict[str, Any]) -> None:
        if len(target) < 40:
            target.append(item)

    def _ensure_argus_round(round_num: int, ev_ts: str) -> dict[str, Any]:
        nonlocal latest_round
        r = max(1, round_num)
        latest_round = max(latest_round, r)
        entry = argus_rounds.get(r)
        if entry is None:
            entry = {
                "round_index": r,
                "max_rounds": 2,
                "status": "running",
                "verdict": None,
                "driver_name": None,
                "model": None,
                "blocking_count": 0,
                "advisory_count": 0,
                "unverified_count": 0,
                "duration_ms": None,
                "summary": "",
                "started_at": ev_ts,
                "finished_at": None,
                "actions": [],
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "step_count": 0,
                "tool_calls_count": 0,
            }
            argus_rounds[r] = entry
        return entry

    for ev in events:
        ev_ts = ev.created_at.isoformat()
        payload = ev.payload if isinstance(ev.payload, Mapping) else {}
        etype = ev.event_type

        if etype == "budget.settled":
            inp, out, tot = _settled_event_tokens(payload)
            bucket = _classify_dynamic_actor_role(ev.actor, payload, worker_roles)
            role_stats[bucket]["calls"] += 1
            role_stats[bucket]["input_tokens"] += inp
            role_stats[bucket]["output_tokens"] += out
            role_stats[bucket]["total_tokens"] += tot
            w_id = payload.get("worker_id")
            if not isinstance(w_id, str) and ev.actor.startswith("hermes_worker:"):
                parts = ev.actor.split(":")
                if len(parts) >= 3 and parts[2].strip():
                    w_id = parts[2].strip()
            if isinstance(w_id, str) and w_id:
                prev_calls, prev_in, prev_out, prev_tot = worker_event_tokens.get(
                    w_id, (0, 0, 0, 0)
                )
                worker_event_tokens[w_id] = (
                    prev_calls + 1,
                    prev_in + inp,
                    prev_out + out,
                    prev_tot + tot,
                )
            else:
                ver_match = _HERMES_VERIFIER_ROUND_RE.match((ev.actor or "").strip())
                if ver_match is not None:
                    vr_num = max(1, int(ver_match.group(1)))
                    prev_calls, prev_in, prev_out, prev_tot = argus_round_tokens.get(
                        vr_num, (0, 0, 0, 0)
                    )
                    argus_round_tokens[vr_num] = (
                        prev_calls + 1,
                        prev_in + inp,
                        prev_out + out,
                        prev_tot + tot,
                    )
            continue

        if etype in (
            "graph.input_recorded",
            "run.started",
            VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED,
        ):
            zeus_last_ts = ev_ts
            if etype == VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED and not active_stop_loss_pause:
                stop_loss_triggered = False
            detail = _scrub_worker_text(
                str(payload.get("raw_input") or payload.get("reason") or title),
                max_chars=180,
            )
            label = (
                "解锁额外验货轮次"
                if etype == VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED
                else "Zeus 派发任务给 Hermes"
            )
            _add_action(
                zeus_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": label,
                    "detail": detail,
                    "tool_name": None,
                    "status": "ok",
                    "duration_ms": None,
                    "created_at": ev_ts,
                },
            )
        elif etype == VERIFICATION_EVENT_STOP_LOSS_ESCALATED:
            stop_loss_triggered = True
            zeus_last_ts = ev_ts
            r_num = int(payload.get("round") or latest_round or 2)
            stop_loss_round = max(1, r_num)
            r_entry = _ensure_argus_round(r_num, ev_ts)
            r_entry["status"] = "failed"
            r_entry["verdict"] = "stop_loss"
            r_entry["finished_at"] = ev_ts
            latest_verdict = "stop_loss"
            summary = _scrub_worker_text(
                str(payload.get("summary") or f"第 {r_num} 轮独立验货触发止损，自动升级 Zeus 裁决"),
                max_chars=220,
            )
            if not r_entry["summary"]:
                r_entry["summary"] = summary
            action_item = {
                "event_seq": ev.event_seq,
                "event_type": etype,
                "label": "触发 2 轮止损升级 Zeus",
                "detail": summary,
                "tool_name": None,
                "status": "error",
                "duration_ms": None,
                "created_at": ev_ts,
            }
            _add_action(r_entry["actions"], action_item)
            _add_action(zeus_actions, action_item)
        elif etype == "hermes.tool_called":
            hermes_tool_calls += 1
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            tool_name = str(payload.get("tool_name") or "tool").strip() or "tool"
            ok = payload.get("ok") is not False
            dur = (
                int(payload["duration_ms"])
                if isinstance(payload.get("duration_ms"), (int, float))
                and payload["duration_ms"] >= 0
                else None
            )
            if dur is not None:
                hermes_tool_duration_ms += dur
            detail_raw = str(
                payload.get("summary")
                or payload.get("target")
                or payload.get("error")
                or payload.get("worker_id")
                or ""
            )
            _add_action(
                hermes_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"调用 {tool_name}",
                    "detail": _scrub_worker_text(detail_raw, max_chars=180),
                    "tool_name": tool_name,
                    "status": "ok" if ok else "error",
                    "duration_ms": dur,
                    "created_at": ev_ts,
                },
            )
        elif etype in (VERIFICATION_EVENT_SPEC_FROZEN, VERIFICATION_EVENT_FAST_CHECK_COMPLETED):
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            passed = payload.get("passed")
            dur = (
                int(payload["duration_ms"])
                if isinstance(payload.get("duration_ms"), (int, float))
                and payload["duration_ms"] >= 0
                else None
            )
            _add_action(
                hermes_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": "冻结验货单"
                    if etype == VERIFICATION_EVENT_SPEC_FROZEN
                    else "快速自检",
                    "detail": _scrub_worker_text(str(payload.get("summary") or ""), max_chars=180),
                    "tool_name": None,
                    "status": "ok" if passed is not False else "warn",
                    "duration_ms": dur,
                    "created_at": ev_ts,
                },
            )
        elif etype in ("benchmark_guard.frozen", "benchmark_guard.evaluated"):
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            if benchmark_guard_state is None:
                benchmark_guard_state = {
                    "guard_id": "",
                    "direction": "lower_is_better",
                    "baseline": None,
                    "best": None,
                    "current": None,
                    "delta_pct": None,
                    "rounds": 0,
                    "kept_count": 0,
                    "reverted_count": 0,
                    "latest_decision": "",
                    "latest_hypothesis": "",
                }
            if etype == "benchmark_guard.frozen":
                base_val = payload.get("baseline_metric", payload.get("baseline"))
                base_num = float(base_val) if isinstance(base_val, (int, float)) else None
                benchmark_guard_state = {
                    "guard_id": str(payload.get("guard_id") or ""),
                    "direction": str(payload.get("direction") or "lower_is_better"),
                    "baseline": base_num,
                    "best": base_num,
                    "current": base_num,
                    "delta_pct": None,
                    "rounds": 0,
                    "kept_count": 0,
                    "reverted_count": 0,
                    "latest_decision": "frozen",
                    "latest_hypothesis": "",
                }
                _add_action(
                    hermes_actions,
                    {
                        "event_seq": ev.event_seq,
                        "event_type": etype,
                        "label": f"冻结基准 {base_val}" if base_val is not None else "冻结基准",
                        "detail": _scrub_worker_text(
                            str(payload.get("direction") or ""), max_chars=120
                        ),
                        "tool_name": "benchmark_guard_freeze",
                        "status": "ok",
                        "duration_ms": None,
                        "created_at": ev_ts,
                    },
                )
            else:
                if payload.get("guard_id"):
                    benchmark_guard_state["guard_id"] = str(payload["guard_id"])
                if payload.get("direction"):
                    benchmark_guard_state["direction"] = str(payload["direction"])
                benchmark_guard_state["rounds"] = int(benchmark_guard_state["rounds"]) + 1
                for src_k, dst_k in (
                    ("baseline", "baseline"),
                    ("best", "best"),
                    ("current", "current"),
                    ("delta_pct", "delta_pct"),
                ):
                    val = payload.get(src_k)
                    if isinstance(val, (int, float)):
                        benchmark_guard_state[dst_k] = float(val)
                decision = str(payload.get("decision") or "").strip().lower()
                benchmark_guard_state["latest_decision"] = decision
                if decision == "keep":
                    benchmark_guard_state["kept_count"] = (
                        int(benchmark_guard_state["kept_count"]) + 1
                    )
                elif decision == "revert":
                    benchmark_guard_state["reverted_count"] = (
                        int(benchmark_guard_state["reverted_count"]) + 1
                    )
                hyp = str(payload.get("hypothesis") or "").strip()
                if hyp:
                    benchmark_guard_state["latest_hypothesis"] = _scrub_worker_text(
                        hyp, max_chars=140
                    )
                delta = benchmark_guard_state.get("delta_pct")
                cur = benchmark_guard_state.get("current")
                delta_str = f" ({delta:+.2f}%)" if isinstance(delta, (int, float)) else ""
                _add_action(
                    hermes_actions,
                    {
                        "event_seq": ev.event_seq,
                        "event_type": etype,
                        "label": (
                            f"基准评估 #{benchmark_guard_state['rounds']} · "
                            f"{decision or 'eval'} · {cur}{delta_str}"
                        ),
                        "detail": benchmark_guard_state["latest_hypothesis"],
                        "tool_name": "benchmark_guard_evaluate",
                        "status": "ok" if decision == "keep" else "warn",
                        "duration_ms": None,
                        "created_at": ev_ts,
                    },
                )
        elif etype == "hermes.plan_updated":
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            parsed_steps = _parse_plan_steps_payload(payload.get("steps"))
            latest_plan_steps = parsed_steps
            plan_summary = _scrub_worker_text(
                str(payload.get("summary") or ""), max_chars=180
            )
            step_preview = " → ".join(s["label"] for s in parsed_steps[:3])
            if len(parsed_steps) > 3:
                step_preview += f" 等 {len(parsed_steps)} 步"
            _add_action(
                hermes_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"刷新执行计划（{len(parsed_steps)} 步）",
                    "detail": plan_summary or step_preview,
                    "tool_name": "update_plan",
                    "status": "ok",
                    "duration_ms": None,
                    "created_at": ev_ts,
                },
            )
        elif etype.startswith("hermes.worker_"):
            if etype == "hermes.worker_spawned":
                latest_worker_spawn_seq = max(latest_worker_spawn_seq, ev.event_seq)
                spawn_w_id = str(payload.get("worker_id") or "").strip()
                spawn_step_id = str(payload.get("plan_step_id") or "").strip()
                if spawn_w_id and spawn_step_id:
                    worker_spawn_plan_steps[spawn_w_id] = spawn_step_id
            if hermes_first_ts is None:
                hermes_first_ts = ev_ts
            hermes_last_ts = ev_ts
            w_id = str(payload.get("worker_id") or "").strip()
            summary_text = (
                _hermes_progress_summary(etype, payload, actor=ev.actor, worker_roles=worker_roles)
                or etype
            )
            st = (
                "error"
                if etype
                in (
                    "hermes.worker_failed",
                    "hermes.worker_timed_out",
                    "hermes.worker_promotion_rejected",
                )
                else (
                    "warn"
                    if etype == "hermes.worker_cancelled"
                    else ("running" if etype == "hermes.worker_spawned" else "ok")
                )
            )
            item = {
                "event_seq": ev.event_seq,
                "event_type": etype,
                "label": summary_text,
                "detail": _scrub_worker_text(
                    str(
                        payload.get("final_summary")
                        or payload.get("error_message")
                        or payload.get("reason")
                        or ""
                    ),
                    max_chars=180,
                ),
                "tool_name": None,
                "status": st,
                "duration_ms": None,
                "created_at": ev_ts,
            }
            if w_id:
                _add_action(worker_actions.setdefault(w_id, []), item)
            if etype == "hermes.worker_spawned":
                _add_action(hermes_actions, item)
        elif etype == VERIFICATION_EVENT_ROUND_STARTED:
            latest_argus_seq = max(latest_argus_seq, ev.event_seq)
            r_num = int(payload.get("round") or (latest_round + 1))
            if not active_stop_loss_pause:
                stop_loss_triggered = False
            r_entry = _ensure_argus_round(r_num, ev_ts)
            r_entry["started_at"] = ev_ts
            r_entry["max_rounds"] = int(payload.get("max_rounds") or r_entry["max_rounds"] or 2)
            r_entry["status"] = "running"
            raw_driver = payload.get("verifier_driver")
            if isinstance(raw_driver, str) and raw_driver.strip():
                r_entry["driver_name"] = raw_driver.strip()
            raw_model = payload.get("verifier_model")
            if isinstance(raw_model, str) and raw_model.strip():
                r_entry["model"] = raw_model.strip()
            _add_action(
                r_entry["actions"],
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"第 {r_num} 轮独立验货开始",
                    "detail": _scrub_worker_text(
                        str(payload.get("isolation_level") or payload.get("risk_tier") or ""),
                        max_chars=140,
                    ),
                    "tool_name": "independent_verify",
                    "status": "running",
                    "duration_ms": None,
                    "created_at": ev_ts,
                },
            )
        elif etype == VERIFICATION_EVENT_ROUND_COMPLETED:
            r_num = int(payload.get("round") or latest_round or 1)
            latest_argus_seq = max(latest_argus_seq, ev.event_seq)
            if not active_stop_loss_pause:
                stop_loss_triggered = False
            r_entry = _ensure_argus_round(r_num, ev_ts)
            r_entry["max_rounds"] = int(payload.get("max_rounds") or r_entry["max_rounds"] or 2)
            r_entry["finished_at"] = ev_ts
            verdict_raw = str(payload.get("verdict") or "").strip().lower()
            if verdict_raw in ("pass", "fail", "partial", "unverified_only"):
                r_entry["verdict"] = verdict_raw
                latest_verdict = verdict_raw
            r_entry["blocking_count"] = max(0, int(payload.get("blocking_count") or 0))
            r_entry["advisory_count"] = max(0, int(payload.get("advisory_count") or 0))
            r_entry["unverified_count"] = max(0, int(payload.get("unverified_count") or 0))
            dur = (
                int(payload["duration_ms"])
                if isinstance(payload.get("duration_ms"), (int, float))
                and payload["duration_ms"] >= 0
                else _duration_ms_between(r_entry.get("started_at"), ev_ts)
            )
            r_entry["duration_ms"] = dur
            if verdict_raw == "pass":
                r_entry["status"] = "passed"
                act_status = "ok"
            elif verdict_raw == "fail":
                r_entry["status"] = "failed"
                act_status = "error"
            else:
                r_entry["status"] = "warning"
                act_status = "warn"
            acc_passed = payload.get("acceptance_passed")
            acc_total = payload.get("acceptance_total")
            summary_bits: list[str] = []
            if isinstance(acc_passed, int) and isinstance(acc_total, int) and acc_total > 0:
                summary_bits.append(f"验货项 {acc_passed}/{acc_total} 通过")
            if r_entry["blocking_count"]:
                summary_bits.append(f"{r_entry['blocking_count']} 项红牌阻断")
            if r_entry["advisory_count"]:
                summary_bits.append(f"{r_entry['advisory_count']} 项黄牌建议")
            if r_entry["unverified_count"]:
                summary_bits.append(f"{r_entry['unverified_count']} 项未核实")
            r_summary = _scrub_worker_text(
                str(
                    payload.get("summary")
                    or " · ".join(summary_bits)
                    or f"第 {r_num} 轮裁决：{verdict_raw or 'completed'}"
                ),
                max_chars=240,
            )
            r_entry["summary"] = r_summary
            _add_action(
                r_entry["actions"],
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"第 {r_num} 轮验货结论：{verdict_raw.upper() or 'DONE'}",
                    "detail": r_summary,
                    "tool_name": "independent_verify",
                    "status": act_status,
                    "duration_ms": dur,
                    "created_at": ev_ts,
                },
            )
        elif etype == "run.status_changed" and str(payload.get("to") or "") in (
            "paused",
            "completed",
            "failed",
            "cancelled",
        ):
            zeus_last_ts = ev_ts
            to_st = str(payload.get("to") or "")
            reason = _scrub_worker_text(str(payload.get("reason") or ""), max_chars=180)
            _add_action(
                zeus_actions,
                {
                    "event_seq": ev.event_seq,
                    "event_type": etype,
                    "label": f"运行状态切换为 {to_st}",
                    "detail": reason,
                    "tool_name": None,
                    "status": "ok"
                    if to_st == "completed"
                    else ("error" if to_st == "failed" else "warn"),
                    "duration_ms": None,
                    "created_at": ev_ts,
                },
            )

    # Fallback Argus rounds from post_dag when no verification.round_* events were emitted.
    if not argus_rounds and isinstance(post_dag, Mapping):
        post_rounds = post_dag.get("rounds")
        if isinstance(post_rounds, list):
            for idx, pr in enumerate(post_rounds, start=1):
                if not isinstance(pr, Mapping):
                    continue
                outcome = str(pr.get("outcome") or "").strip().lower()
                r_entry = _ensure_argus_round(idx, str(pr.get("created_at") or created_at))
                r_entry["max_rounds"] = max(2, len(post_rounds))
                r_entry["finished_at"] = str(pr.get("created_at") or created_at)
                if outcome == "passed":
                    r_entry["status"] = "passed"
                    r_entry["verdict"] = "pass"
                    latest_verdict = "pass"
                elif outcome in ("failed", "rejected"):
                    r_entry["status"] = "failed"
                    r_entry["verdict"] = "fail"
                    latest_verdict = "fail"
                else:
                    r_entry["status"] = "warning"
                    r_entry["verdict"] = "partial"
                    latest_verdict = "partial"
                r_entry["summary"] = _scrub_worker_text(
                    str(pr.get("summary") or pr.get("label") or ""), max_chars=240
                )
                _add_action(
                    r_entry["actions"],
                    {
                        "event_seq": int(pr.get("event_seq") or 0),
                        "event_type": str(pr.get("event_type") or "post_dag.round"),
                        "label": str(pr.get("label") or f"第 {idx} 轮验收"),
                        "detail": r_entry["summary"],
                        "tool_name": "argus_verify",
                        "status": "ok"
                        if outcome == "passed"
                        else ("error" if outcome in ("failed", "rejected") else "warn"),
                        "duration_ms": None,
                        "created_at": str(pr.get("created_at") or created_at),
                    },
                )

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    # Build Hephaestus worker nodes
    latest_plan_by_id: dict[str, dict[str, Any]] = {
        step["id"]: step for step in latest_plan_steps
    }
    hephaestus_nodes: list[dict[str, Any]] = []
    for w in impl_workers:
        w_id = str(w["worker_id"])
        w_role = str(w.get("role") or "builder")
        w_status = _normalize_worker_graph_status(str(w.get("status") or "pending"))
        raw_plan_step = w.get("plan_step_id")
        w_plan_step_id = (
            str(raw_plan_step).strip()
            if isinstance(raw_plan_step, str) and raw_plan_step.strip()
            else worker_spawn_plan_steps.get(w_id)
        )
        matched_plan_step = latest_plan_by_id.get(w_plan_step_id) if w_plan_step_id else None
        w_dur = _duration_ms_between(
            w.get("started_at"), w.get("finished_at") or w.get("updated_at")
        )
        w_in = max(0, int(w.get("input_tokens") or 0))
        w_out = max(0, int(w.get("output_tokens") or 0))
        w_tot = w_in + w_out
        ev_calls, ev_in, ev_out, ev_tot = worker_event_tokens.get(w_id, (0, 0, 0, 0))
        eff_in = max(w_in, ev_in)
        eff_out = max(w_out, ev_out)
        eff_tot = max(w_tot, ev_tot)
        if w_dur is not None:
            role_stats["hephaestus"]["duration_ms"] += w_dur
        node_actions = list(worker_actions.get(w_id, []))
        last_action_text = str(w.get("last_action") or "").strip()
        if last_action_text and (
            not node_actions or node_actions[-1].get("label") != last_action_text
        ):
            node_actions.append(
                {
                    "event_seq": 0,
                    "event_type": "hermes.worker_activity",
                    "label": last_action_text,
                    "detail": str(w.get("summary") or w.get("stop_reason") or ""),
                    "tool_name": None,
                    "status": "error"
                    if w_status == "failed"
                    else ("running" if w_status == "running" else "ok"),
                    "duration_ms": w_dur,
                    "created_at": str(
                        w.get("last_activity_at") or w.get("updated_at") or created_at
                    ),
                }
            )
        hephaestus_nodes.append(
            {
                "node_id": f"worker:{w_id}",
                "kind": "worker",
                "role": w_role,
                "god": "Hephaestus",
                "title": str(w.get("title") or w_id),
                "subtitle": f"{w_role} · {w.get('model') or w.get('driver_name') or 'worker'}",
                "status": w_status,
                "is_planned": False,
                "node_state": "actual",
                "plan_step_id": w_plan_step_id,
                "plan_phase": matched_plan_step["phase"] if matched_plan_step else None,
                "plan_depends_on": (
                    list(matched_plan_step["depends_on"]) if matched_plan_step else []
                ),
                "trigger_condition": "",
                "verdict": None,
                "round_index": None,
                "max_rounds": None,
                "worker_id": w_id,
                "delegation_id": w.get("delegation_id"),
                "driver_name": w.get("driver_name") or None,
                "model": w.get("model") or None,
                "step_count": max(0, int(w.get("step_count") or 0)),
                "tool_calls_count": max(0, int(w.get("step_count") or 0)),
                "duration_ms": w_dur,
                "input_tokens": eff_in,
                "output_tokens": eff_out,
                "total_tokens": eff_tot,
                "summary": str(
                    w.get("summary") or w.get("stop_reason") or w.get("last_action") or ""
                ),
                "changed_files_count": max(0, int(w.get("changed_files_count") or 0)),
                "blocking_count": 0,
                "advisory_count": 0,
                "unverified_count": 0,
                "started_at": w.get("started_at"),
                "finished_at": w.get("finished_at"),
                "actions": node_actions,
            }
        )

    # Build Argus verification nodes without double-counting round events and verifier workers.
    argus_nodes: list[dict[str, Any]] = []
    sorted_round_keys = sorted(argus_rounds.keys())
    if sorted_round_keys:
        for idx, r_key in enumerate(sorted_round_keys):
            r_entry = argus_rounds[r_key]
            matched_vw = verifier_workers[idx] if idx < len(verifier_workers) else None
            w_id = str(matched_vw["worker_id"]) if matched_vw is not None else None
            w_in = max(0, int(matched_vw.get("input_tokens") or 0)) if matched_vw else 0
            w_out = max(0, int(matched_vw.get("output_tokens") or 0)) if matched_vw else 0
            w_tot = w_in + w_out
            ev_calls, ev_in, ev_out, ev_tot = (
                worker_event_tokens.get(w_id, (0, 0, 0, 0)) if w_id else (0, 0, 0, 0)
            )
            _, r_in, r_out, r_tot = argus_round_tokens.get(r_key, (0, 0, 0, 0))
            eff_in = max(w_in, ev_in, r_in)
            eff_out = max(w_out, ev_out, r_out)
            eff_tot = max(w_tot, ev_tot, r_tot)
            dur = r_entry["duration_ms"]
            if dur is None and matched_vw is not None:
                dur = _duration_ms_between(
                    matched_vw.get("started_at"),
                    matched_vw.get("finished_at") or matched_vw.get("updated_at"),
                )
            if dur is not None:
                role_stats["argus"]["duration_ms"] += dur
            combined_actions = list(r_entry["actions"])
            if w_id and w_id in worker_actions:
                for act in worker_actions[w_id]:
                    if len(combined_actions) < 40:
                        combined_actions.append(act)
            verdict_val = r_entry["verdict"]
            round_label = f"Argus 独立验货 · 第 {r_key} 轮"
            raw_v_plan_step = matched_vw.get("plan_step_id") if matched_vw else None
            v_plan_step_id = (
                str(raw_v_plan_step).strip()
                if isinstance(raw_v_plan_step, str) and raw_v_plan_step.strip()
                else (worker_spawn_plan_steps.get(w_id) if w_id else None)
            )
            matched_v_plan = (
                latest_plan_by_id.get(v_plan_step_id) if v_plan_step_id else None
            )
            argus_nodes.append(
                {
                    "node_id": f"argus:round-{r_key}",
                    "kind": "argus",
                    "role": "verifier",
                    "god": "Argus",
                    "title": round_label,
                    "subtitle": f"Round {r_key}/{r_entry['max_rounds']}",
                    "status": r_entry["status"],
                    "is_planned": False,
                    "node_state": "actual",
                    "plan_step_id": v_plan_step_id,
                    "plan_phase": matched_v_plan["phase"] if matched_v_plan else None,
                    "plan_depends_on": (
                        list(matched_v_plan["depends_on"]) if matched_v_plan else []
                    ),
                    "trigger_condition": "",
                    "verdict": verdict_val,
                    "round_index": r_key,
                    "max_rounds": r_entry["max_rounds"],
                    "worker_id": w_id,
                    "delegation_id": matched_vw.get("delegation_id") if matched_vw else None,
                    "driver_name": (
                        (matched_vw.get("driver_name") if matched_vw else None)
                        or r_entry.get("driver_name")
                    ),
                    "model": (
                        (matched_vw.get("model") if matched_vw else None)
                        or r_entry.get("model")
                    ),
                    "step_count": max(0, int(matched_vw.get("step_count") or 0))
                    if matched_vw
                    else len(combined_actions),
                    "tool_calls_count": (
                        max(0, int(matched_vw.get("step_count") or 0))
                        if matched_vw
                        else len(combined_actions)
                    ),
                    "duration_ms": dur,
                    "input_tokens": eff_in,
                    "output_tokens": eff_out,
                    "total_tokens": eff_tot,
                    "summary": r_entry["summary"]
                    or (str(matched_vw.get("summary") or "") if matched_vw else ""),
                    "changed_files_count": 0,
                    "blocking_count": r_entry["blocking_count"],
                    "advisory_count": r_entry["advisory_count"],
                    "unverified_count": r_entry["unverified_count"],
                    "started_at": r_entry["started_at"],
                    "finished_at": r_entry["finished_at"],
                    "actions": combined_actions,
                }
            )
    else:
        for idx, vw in enumerate(verifier_workers, start=1):
            w_id = str(vw["worker_id"])
            w_status = _normalize_worker_graph_status(str(vw.get("status") or "pending"))
            w_dur = _duration_ms_between(
                vw.get("started_at"), vw.get("finished_at") or vw.get("updated_at")
            )
            w_in = max(0, int(vw.get("input_tokens") or 0))
            w_out = max(0, int(vw.get("output_tokens") or 0))
            w_tot = w_in + w_out
            ev_calls, ev_in, ev_out, ev_tot = worker_event_tokens.get(w_id, (0, 0, 0, 0))
            eff_in = max(w_in, ev_in)
            eff_out = max(w_out, ev_out)
            eff_tot = max(w_tot, ev_tot)
            if w_dur is not None:
                role_stats["argus"]["duration_ms"] += w_dur
            verdict_val = (
                "stop_loss"
                if stop_loss_triggered and idx == len(verifier_workers)
                else (
                    "pass"
                    if w_status == "completed"
                    else ("fail" if w_status == "failed" else None)
                )
            )
            if verdict_val is not None:
                latest_verdict = verdict_val
            latest_round = max(latest_round, idx)
            node_actions = list(worker_actions.get(w_id, []))
            if not node_actions and vw.get("last_action"):
                node_actions.append(
                    {
                        "event_seq": 0,
                        "event_type": "hermes.worker_activity",
                        "label": str(vw["last_action"]),
                        "detail": str(vw.get("summary") or vw.get("stop_reason") or ""),
                        "tool_name": "independent_verify",
                        "status": "error"
                        if w_status == "failed"
                        else ("running" if w_status == "running" else "ok"),
                        "duration_ms": w_dur,
                        "created_at": str(
                            vw.get("last_activity_at") or vw.get("updated_at") or created_at
                        ),
                    }
                )
            raw_v_plan_step = vw.get("plan_step_id")
            v_plan_step_id = (
                str(raw_v_plan_step).strip()
                if isinstance(raw_v_plan_step, str) and raw_v_plan_step.strip()
                else worker_spawn_plan_steps.get(w_id)
            )
            matched_v_plan = (
                latest_plan_by_id.get(v_plan_step_id) if v_plan_step_id else None
            )
            argus_nodes.append(
                {
                    "node_id": f"argus:worker-{w_id}",
                    "kind": "argus",
                    "role": "verifier",
                    "god": "Argus",
                    "title": str(vw.get("title") or f"Argus 独立验货 · 第 {idx} 轮"),
                    "subtitle": (
                        f"Round {idx} · {vw.get('model') or vw.get('driver_name') or 'verifier'}"
                    ),
                    "status": "passed" if verdict_val == "pass" else w_status,
                    "is_planned": False,
                    "node_state": "actual",
                    "plan_step_id": v_plan_step_id,
                    "plan_phase": matched_v_plan["phase"] if matched_v_plan else None,
                    "plan_depends_on": (
                        list(matched_v_plan["depends_on"]) if matched_v_plan else []
                    ),
                    "trigger_condition": "",
                    "verdict": verdict_val,
                    "round_index": idx,
                    "max_rounds": max(2, len(verifier_workers)),
                    "worker_id": w_id,
                    "delegation_id": vw.get("delegation_id"),
                    "driver_name": vw.get("driver_name") or None,
                    "model": vw.get("model") or None,
                    "step_count": max(0, int(vw.get("step_count") or 0)),
                    "tool_calls_count": max(0, int(vw.get("step_count") or 0)),
                    "duration_ms": w_dur,
                    "input_tokens": eff_in,
                    "output_tokens": eff_out,
                    "total_tokens": eff_tot,
                    "summary": str(
                        vw.get("summary") or vw.get("stop_reason") or vw.get("last_action") or ""
                    ),
                    "changed_files_count": 0,
                    "blocking_count": 0,
                    "advisory_count": 0,
                    "unverified_count": 0,
                    "started_at": vw.get("started_at"),
                    "finished_at": vw.get("finished_at"),
                    "actions": node_actions,
                }
            )

    role_stats["argus"]["node_count"] = len(argus_nodes)

    # Fold worker-level tokens into role totals without double-counting budget.settled events.
    for role_key, worker_list in (("hephaestus", impl_workers), ("argus", verifier_workers)):
        w_in_sum = sum(max(0, int(w.get("input_tokens") or 0)) for w in worker_list)
        w_out_sum = sum(max(0, int(w.get("output_tokens") or 0)) for w in worker_list)
        w_tot_sum = w_in_sum + w_out_sum
        if w_tot_sum > role_stats[role_key]["total_tokens"]:
            role_stats[role_key]["input_tokens"] = max(
                role_stats[role_key]["input_tokens"], w_in_sum
            )
            role_stats[role_key]["output_tokens"] = max(
                role_stats[role_key]["output_tokens"], w_out_sum
            )
            role_stats[role_key]["total_tokens"] = w_tot_sum
            if role_stats[role_key]["calls"] == 0 and worker_list:
                role_stats[role_key]["calls"] = len(worker_list)

    # Reconcile residual ledger tokens into Hermes so zero tokens fall into Unclassified.
    attributed_total = sum(b["total_tokens"] for b in role_stats.values())
    if ledger.total_tokens > attributed_total:
        delta = ledger.total_tokens - attributed_total
        role_stats["hermes"]["total_tokens"] += delta
        in_delta = max(0, ledger.input_tokens - sum(b["input_tokens"] for b in role_stats.values()))
        out_delta = max(
            0, ledger.output_tokens - sum(b["output_tokens"] for b in role_stats.values())
        )
        role_stats["hermes"]["input_tokens"] += in_delta
        role_stats["hermes"]["output_tokens"] += out_delta
        if role_stats["hermes"]["calls"] == 0 and ledger.llm_calls_used > 0:
            role_stats["hermes"]["calls"] = max(
                1,
                ledger.llm_calls_used - sum(b["calls"] for b in role_stats.values()),
            )

    hermes_dur = (
        hermes_tool_duration_ms
        if hermes_tool_duration_ms > 0
        else _duration_ms_between(hermes_first_ts, hermes_last_ts)
    )
    if hermes_dur is not None:
        role_stats["hermes"]["duration_ms"] = hermes_dur
    zeus_dur = _duration_ms_between(zeus_first_ts, zeus_last_ts)
    if zeus_dur is not None:
        role_stats["zeus"]["duration_ms"] = zeus_dur

    any_active_worker = any(n["status"] == "running" for n in hephaestus_nodes)
    any_active_argus = any(n["status"] == "running" for n in argus_nodes)
    newer_wave_after_argus = (
        not any_active_argus
        and latest_argus_seq > 0
        and latest_worker_spawn_seq > latest_argus_seq
        and (any_active_worker or run_status != RunStatus.COMPLETED)
    )
    effective_latest_verdict = None if newer_wave_after_argus else latest_verdict

    if stop_loss_triggered or run_status == RunStatus.AWAITING_HUMAN:
        zeus_status = "paused"
    elif run_status == RunStatus.COMPLETED:
        zeus_status = "completed"
    elif run_status == RunStatus.FAILED:
        zeus_status = "failed"
    elif run_status == RunStatus.CANCELLED:
        zeus_status = "cancelled"
    elif hephaestus_nodes or argus_nodes or hermes_actions:
        zeus_status = "completed"
    else:
        zeus_status = "running"

    if any_active_worker or any_active_argus:
        hermes_status = "running"
    elif run_status == RunStatus.COMPLETED:
        hermes_status = "completed"
    elif stop_loss_triggered or run_status in (RunStatus.PAUSED, RunStatus.AWAITING_HUMAN):
        hermes_status = "paused"
    elif run_status == RunStatus.FAILED:
        hermes_status = "failed"
    elif run_status == RunStatus.CANCELLED:
        hermes_status = "cancelled"
    elif run_status == RunStatus.RUNNING:
        hermes_status = "running"
    elif effective_latest_verdict == "pass":
        hermes_status = "completed"
    else:
        hermes_status = "completed" if (hephaestus_nodes or hermes_actions) else "pending"

    zeus_node = {
        "node_id": "zeus",
        "kind": "zeus",
        "role": "zeus",
        "god": "Zeus",
        "title": "Zeus 派单与裁决",
        "subtitle": "止损裁决等待中" if stop_loss_triggered else "总控派单",
        "status": zeus_status,
        "is_planned": False,
        "node_state": "actual",
        "plan_step_id": None,
        "plan_phase": None,
        "plan_depends_on": [],
        "trigger_condition": "",
        "verdict": "stop_loss" if stop_loss_triggered else None,
        "round_index": None,
        "max_rounds": None,
        "worker_id": None,
        "delegation_id": None,
        "driver_name": None,
        "model": None,
        "step_count": len(zeus_actions),
        "tool_calls_count": len(zeus_actions),
        "duration_ms": zeus_dur,
        "input_tokens": role_stats["zeus"]["input_tokens"],
        "output_tokens": role_stats["zeus"]["output_tokens"],
        "total_tokens": role_stats["zeus"]["total_tokens"],
        "summary": _scrub_worker_text(raw_input or title, max_chars=220),
        "changed_files_count": 0,
        "blocking_count": 0,
        "advisory_count": 0,
        "unverified_count": 0,
        "started_at": zeus_first_ts,
        "finished_at": zeus_last_ts
        if zeus_status in ("completed", "failed", "cancelled")
        else None,
        "actions": zeus_actions,
    }

    hermes_summary = (
        f"协调 {len(hephaestus_nodes)} 个 Hephaestus 工兵 · "
        f"{len(argus_nodes)} 轮 Argus 验货 · {hermes_tool_calls} 次工具调用"
        if (hephaestus_nodes or argus_nodes or hermes_tool_calls)
        else "Hermes 编排器已接管，等待拆解与派工"
    )
    hermes_node = {
        "node_id": "hermes",
        "kind": "hermes",
        "role": "hermes",
        "god": "Hermes",
        "title": "Hermes 编排总管",
        "subtitle": f"{hermes_tool_calls} 次工具调用" if hermes_tool_calls else workflow_name,
        "status": hermes_status,
        "is_planned": False,
        "node_state": "actual",
        "plan_step_id": None,
        "plan_phase": None,
        "plan_depends_on": [],
        "trigger_condition": "",
        "verdict": None,
        "round_index": None,
        "max_rounds": None,
        "worker_id": None,
        "delegation_id": None,
        "driver_name": None,
        "model": None,
        "step_count": max(hermes_tool_calls, len(hermes_actions)),
        "tool_calls_count": hermes_tool_calls,
        "duration_ms": hermes_dur,
        "input_tokens": role_stats["hermes"]["input_tokens"],
        "output_tokens": role_stats["hermes"]["output_tokens"],
        "total_tokens": role_stats["hermes"]["total_tokens"],
        "summary": hermes_summary,
        "changed_files_count": sum(int(n["changed_files_count"]) for n in hephaestus_nodes),
        "blocking_count": 0,
        "advisory_count": 0,
        "unverified_count": 0,
        "started_at": hermes_first_ts or created_at,
        "finished_at": hermes_last_ts
        if hermes_status in ("completed", "failed", "cancelled")
        else None,
        "actions": hermes_actions,
    }

    # Dual-layer projection: materialize soft plan steps in place & append tail fences.
    is_terminal_run = run_status in (
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    )
    current_wave_passed = effective_latest_verdict == "pass"

    materialized_step_to_node: dict[str, str] = {}
    for actual_node in (*hephaestus_nodes, *argus_nodes):
        step_id = actual_node.get("plan_step_id")
        if isinstance(step_id, str) and step_id:
            materialized_step_to_node[step_id] = actual_node["node_id"]
    if argus_nodes:
        fallback_argus_node_id = argus_nodes[-1]["node_id"]
        for vw in verifier_workers:
            vw_id = str(vw.get("worker_id") or "").strip()
            raw_vw_step = vw.get("plan_step_id")
            vw_step = (
                str(raw_vw_step).strip()
                if isinstance(raw_vw_step, str) and raw_vw_step.strip()
                else worker_spawn_plan_steps.get(vw_id)
            )
            if vw_step and vw_step not in materialized_step_to_node:
                materialized_step_to_node[vw_step] = fallback_argus_node_id

    planned_nodes: list[dict[str, Any]] = []
    step_id_to_node_id: dict[str, str] = dict(materialized_step_to_node)
    if not is_terminal_run and not current_wave_passed:
        for step in latest_plan_steps:
            sid = step["id"]
            if sid in materialized_step_to_node:
                continue
            if step["status"] in ("done", "skipped"):
                continue
            phase = step["phase"]
            phase_label = _PLAN_PHASE_LABELS.get(phase, "步骤")
            deps = list(step["depends_on"])
            dep_labels = [
                latest_plan_by_id[d]["label"] if d in latest_plan_by_id else d
                for d in deps
            ]
            trigger_cond = (
                f"等待前置步骤完成后由 Hermes 派工：{'、'.join(dep_labels)}"
                if dep_labels
                else "待 Hermes 按需拆解并派发执行单元（声明式软计划，可中途动态调整）"
            )
            p_node_id = f"plan:{sid}"
            step_id_to_node_id[sid] = p_node_id
            planned_nodes.append(
                {
                    "node_id": p_node_id,
                    "kind": "worker",
                    "role": _PLAN_PHASE_TO_ROLE.get(phase, "builder"),
                    "god": "Hephaestus",
                    "title": step["label"],
                    "subtitle": f"计划步骤 · {phase_label}",
                    "status": "pending",
                    "is_planned": True,
                    "node_state": "planned",
                    "plan_step_id": sid,
                    "plan_phase": phase,
                    "plan_depends_on": deps,
                    "trigger_condition": trigger_cond,
                    "verdict": None,
                    "round_index": None,
                    "max_rounds": None,
                    "worker_id": None,
                    "delegation_id": None,
                    "driver_name": None,
                    "model": None,
                    "step_count": 0,
                    "tool_calls_count": 0,
                    "duration_ms": None,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "summary": f"软计划步骤（{phase_label}）：{step['label']}。{trigger_cond}",
                    "changed_files_count": 0,
                    "blocking_count": 0,
                    "advisory_count": 0,
                    "unverified_count": 0,
                    "started_at": None,
                    "finished_at": None,
                    "actions": [],
                }
            )

    fence_nodes: list[dict[str, Any]] = []
    if not is_terminal_run and not current_wave_passed and not stop_loss_triggered:
        if not any_active_argus:
            fence_nodes.append(
                {
                    "node_id": "fence:argus-verify",
                    "kind": "argus",
                    "role": "verifier",
                    "god": "Argus",
                    "title": "Test-Diff 审计 & Argus 独立验货",
                    "subtitle": "必过护栏 · 独立验货",
                    "status": "pending",
                    "is_planned": True,
                    "node_state": "fence_pending",
                    "plan_step_id": None,
                    "plan_phase": "verify",
                    "plan_depends_on": [],
                    "trigger_condition": (
                        "实现单元收敛并完成变更合入后，"
                        "自动触发 Test-Diff 审计与冷启动 Argus 独立验货。"
                    ),
                    "verdict": None,
                    "round_index": None,
                    "max_rounds": None,
                    "worker_id": None,
                    "delegation_id": None,
                    "driver_name": None,
                    "model": None,
                    "step_count": 0,
                    "tool_calls_count": 0,
                    "duration_ms": None,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "summary": (
                        "确定性尾端物理护栏：独立核查 Test-Diff 与冻结验货单，未通过前不放行绿灯。"
                    ),
                    "changed_files_count": 0,
                    "blocking_count": 0,
                    "advisory_count": 0,
                    "unverified_count": 0,
                    "started_at": None,
                    "finished_at": None,
                    "actions": [],
                }
            )
        fence_nodes.append(
            {
                "node_id": "fence:l0-delivery",
                "kind": "delivery",
                "role": "delivery",
                "god": "Zeus",
                "title": "L0 验货交付",
                "subtitle": "必过护栏 · 交付收敛",
                "status": "pending",
                "is_planned": True,
                "node_state": "fence_pending",
                "plan_step_id": None,
                "plan_phase": "verify",
                "plan_depends_on": ["fence:argus-verify"] if not any_active_argus else [],
                "trigger_condition": (
                    "Argus 独立验货通过后，汇总带图证据包与验货回执并向 Zeus 完成 L0 交付。"
                ),
                "verdict": None,
                "round_index": None,
                "max_rounds": None,
                "worker_id": None,
                "delegation_id": None,
                "driver_name": None,
                "model": None,
                "step_count": 0,
                "tool_calls_count": 0,
                "duration_ms": None,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "summary": "确定性尾端物理护栏：本轮交付在验货通过并进入完成态后自动收敛。",
                "changed_files_count": 0,
                "blocking_count": 0,
                "advisory_count": 0,
                "unverified_count": 0,
                "started_at": None,
                "finished_at": None,
                "actions": [],
            }
        )

    nodes.append(zeus_node)
    nodes.append(hermes_node)
    nodes.extend(hephaestus_nodes)
    nodes.extend(planned_nodes)
    nodes.extend(argus_nodes)
    nodes.extend(fence_nodes)

    seen_edge_ids: set[str] = set()

    def _add_edge(
        source: str,
        target: str,
        kind: str,
        label: str,
        *,
        is_planned: bool = False,
    ) -> None:
        eid = f"{source}->{target}"
        if eid in seen_edge_ids:
            return
        seen_edge_ids.add(eid)
        edges.append(
            {
                "edge_id": eid,
                "source": source,
                "target": target,
                "kind": kind,
                "label": label,
                "is_planned": is_planned,
            }
        )

    _add_edge("zeus", "hermes", "dispatch", "派单", is_planned=False)
    for hn in hephaestus_nodes:
        _add_edge("hermes", hn["node_id"], "spawn", str(hn["role"]), is_planned=False)

    # Dashed edges for soft-plan steps (`depends_on` or sequential fallback)
    planned_sources_used: set[str] = set()
    prev_resolved_step_node: str | None = None
    for step in latest_plan_steps:
        sid = step["id"]
        cur_node_id = step_id_to_node_id.get(sid)
        if not cur_node_id:
            continue
        if cur_node_id.startswith("plan:"):
            dep_targets = [
                step_id_to_node_id[d]
                for d in step["depends_on"]
                if d in step_id_to_node_id and step_id_to_node_id[d] != cur_node_id
            ]
            if dep_targets:
                for dep_src in dep_targets:
                    _add_edge(dep_src, cur_node_id, "plan_flow", "计划依赖", is_planned=True)
                    planned_sources_used.add(dep_src)
            elif prev_resolved_step_node and prev_resolved_step_node != cur_node_id:
                _add_edge(
                    prev_resolved_step_node,
                    cur_node_id,
                    "plan_flow",
                    "顺序计划",
                    is_planned=True,
                )
                planned_sources_used.add(prev_resolved_step_node)
            else:
                _add_edge("hermes", cur_node_id, "plan_flow", "计划路线", is_planned=True)
        prev_resolved_step_node = cur_node_id

    if argus_nodes:
        verify_sources = [n["node_id"] for n in hephaestus_nodes] or ["hermes"]
        for an in argus_nodes:
            for src in verify_sources:
                _add_edge(src, an["node_id"], "verify", "独立验货", is_planned=False)
        if stop_loss_round is not None:
            escalate_source = f"argus:round-{stop_loss_round}"
            if not any(n["node_id"] == escalate_source for n in argus_nodes):
                escalate_source = argus_nodes[-1]["node_id"]
            _add_edge(escalate_source, "zeus", "escalate", "2 轮止损升级", is_planned=False)
        elif stop_loss_triggered:
            last_argus = argus_nodes[-1]["node_id"]
            _add_edge(last_argus, "zeus", "escalate", "2 轮止损升级", is_planned=False)

    # Dashed edges into deterministic tail fences
    has_verify_fence = any(n["node_id"] == "fence:argus-verify" for n in fence_nodes)
    has_delivery_fence = any(n["node_id"] == "fence:l0-delivery" for n in fence_nodes)
    if has_verify_fence:
        leaf_planned = [
            pn["node_id"]
            for pn in planned_nodes
            if pn["node_id"] not in planned_sources_used
        ]
        fence_sources = (
            leaf_planned
            or [n["node_id"] for n in hephaestus_nodes]
            or ["hermes"]
        )
        for src in fence_sources:
            _add_edge(
                src,
                "fence:argus-verify",
                "fence_flow",
                "必过验货护栏",
                is_planned=True,
            )
    if has_delivery_fence:
        if has_verify_fence:
            delivery_sources = ["fence:argus-verify"]
        elif argus_nodes:
            delivery_sources = [argus_nodes[-1]["node_id"]]
        else:
            delivery_sources = ["hermes"]
        for src in delivery_sources:
            _add_edge(
                src,
                "fence:l0-delivery",
                "fence_flow",
                "L0 交付收敛",
                is_planned=True,
            )

    completed_facts = sum(
        1 for n in hephaestus_nodes if n["status"] in ("completed", "passed")
    ) + sum(
        1
        for n in argus_nodes
        if n["status"] in ("completed", "passed") or n.get("verdict") == "pass"
    )
    running_facts = sum(
        1 for n in hephaestus_nodes if n["status"] in ("running", "pending")
    ) + sum(1 for n in argus_nodes if n["status"] == "running")
    planned_remaining = len(planned_nodes) + len(fence_nodes)
    next_step_label: str | None = (
        planned_nodes[0]["title"]
        if planned_nodes
        else (fence_nodes[0]["title"] if fence_nodes else None)
    )
    plan_progress = {
        "completed_facts": completed_facts,
        "running_facts": running_facts,
        "planned_remaining": planned_remaining,
        "includes_verify_fence": has_verify_fence,
        "has_soft_plan": bool(latest_plan_steps),
        "next_step_label": next_step_label,
    }

    role_labels = {
        "zeus": "Zeus 派单/裁决",
        "hermes": "Hermes 编排总管",
        "hephaestus": "Hephaestus 编码工兵",
        "argus": "Argus 独立验货",
    }
    role_breakdown = [
        {
            "role_id": role_id,
            "label": role_labels[role_id],
            "calls": role_stats[role_id]["calls"],
            "input_tokens": role_stats[role_id]["input_tokens"],
            "output_tokens": role_stats[role_id]["output_tokens"],
            "total_tokens": role_stats[role_id]["total_tokens"],
            "duration_ms": role_stats[role_id]["duration_ms"],
            "node_count": role_stats[role_id]["node_count"],
        }
        for role_id in ("zeus", "hermes", "hephaestus", "argus")
        if role_stats[role_id]["node_count"] > 0
        or role_stats[role_id]["total_tokens"] > 0
        or role_stats[role_id]["calls"] > 0
    ]

    total_tool_calls = (
        hermes_tool_calls
        + sum(int(n["tool_calls_count"]) for n in hephaestus_nodes)
        + sum(int(n["tool_calls_count"]) for n in argus_nodes)
    )
    total_tokens = sum(int(b["total_tokens"]) for b in role_breakdown)
    total_duration_ms = sum(int(b["duration_ms"]) for b in role_breakdown)

    return {
        "mode": "dynamic_hermes",
        "nodes": nodes,
        "edges": edges,
        "role_breakdown": role_breakdown,
        "total_tool_calls": total_tool_calls,
        "total_tokens": total_tokens,
        "total_duration_ms": total_duration_ms,
        "latest_verdict": effective_latest_verdict,
        "latest_round": latest_round,
        "stop_loss_triggered": stop_loss_triggered,
        "benchmark_guard": benchmark_guard_state,
        "plan_progress": plan_progress,
    }

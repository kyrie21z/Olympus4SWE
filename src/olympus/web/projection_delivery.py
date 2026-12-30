"""Delivery acceptance, safe artifact evidence, and post-DAG verification projection helpers."""

from __future__ import annotations

import json
import os
import re
import stat
from collections import (
    Counter,
    defaultdict,
)
from contextlib import suppress
from hashlib import (
    file_digest,
    sha256,
)
from pathlib import Path
from typing import Any

from olympus.core.contracts import (
    GoalSpec,
    ReviewVerdict,
    RunEvent,
    RunStatus,
    TaskPlan,
)

_DELIVERY_VERSION_RE = re.compile(r"sha256:[a-f0-9]{64}")

_DELIVERY_RECEIPT_ID_RE = re.compile(r"delivery-[a-f0-9]{12}")

_DELIVERY_SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules"})


def _valid_artifact_segment(part: str) -> bool:
    return bool(part) and part not in (".", "..") and "/" not in part and "\\" not in part


def _open_safe_artifact_bytes(trusted_root: Path, *parts: str) -> bytes | None:
    """Read one regular file strictly under ``trusted_root`` without following symlinks."""
    if not parts or not all(_valid_artifact_segment(part) for part in parts):
        return None
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    if os.open not in os.supports_dir_fd or not o_directory or not o_nofollow:
        return None
    dir_flags = os.O_RDONLY | o_directory | o_nofollow
    file_flags = os.O_RDONLY | o_nofollow | getattr(os, "O_NONBLOCK", 0)
    try:
        root_resolved = trusted_root.resolve()
        if not root_resolved.is_dir():
            return None
        cur_fd = os.open(str(root_resolved), os.O_RDONLY | o_directory)
        try:
            for directory in parts[:-1]:
                nxt_fd = os.open(directory, dir_flags, dir_fd=cur_fd)
                os.close(cur_fd)
                cur_fd = nxt_fd
            fd = os.open(parts[-1], file_flags, dir_fd=cur_fd)
        finally:
            os.close(cur_fd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _evidence_log_path(run_dir: Path, receipt_id: str, position: int) -> Path:
    path = run_dir.resolve() / "artifacts" / receipt_id / f"check-{position}.log"
    if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Delivery evidence log must be a regular file")
    return path


def read_delivery_log(run_dir: Path, evidence: dict[str, Any]) -> bytes | None:
    """Read the complete log for a delivery-check evidence reference."""
    try:
        receipt_id = evidence.get("receipt_id")
        position = evidence.get("check_position")
        if (
            not isinstance(receipt_id, str)
            or not _DELIVERY_RECEIPT_ID_RE.fullmatch(receipt_id)
            or type(position) is not int
            or position < 1
        ):
            return None
        path = _evidence_log_path(run_dir, receipt_id, position)
        log = path.read_bytes()
        return log if sha256(log).hexdigest() == evidence["log_hash"] else None
    except (OSError, ValueError, RuntimeError):
        return None


def _current_delivery_receipt(events: list[RunEvent], plan: TaskPlan) -> RunEvent | None:
    for event in reversed(events):
        if event.event_type in {"plan.saved", "task.leased", "task.retried_by_human"}:
            return None
        if event.event_type == "delivery.checks_completed" and event.actor == "chronos":
            receipt = event.payload
            if (
                receipt.get("plan_hash") == plan.content_hash
                and receipt.get("spec_hash") == plan.spec_hash
            ):
                return event
            return None
    return None


def _delivery_check_evidence(
    run_dir: Path, event: RunEvent, position: int, key: tuple[str, int]
) -> tuple[dict[str, Any] | None, str]:
    receipt = event.payload
    version = receipt.get("delivery_version")
    receipt_id = receipt.get("receipt_id")
    results = receipt.get("results")
    if not isinstance(results, list) or len(results) < position:
        return None, "缺少此条件的实际执行记录"
    result = results[position - 1]
    if (
        not isinstance(result, dict)
        or type(result.get("criterion_index")) is not int
        or (result.get("requirement_id"), result.get("criterion_index")) != key
    ):
        return None, "执行记录无法定位到此条件"
    raw_reason = result.get("reason")
    if isinstance(raw_reason, str) and raw_reason:
        return None, raw_reason
    if (
        not isinstance(version, str)
        or not _DELIVERY_VERSION_RE.fullmatch(version)
        or result.get("delivery_version") != version
    ):
        return None, "无法确认执行记录对应当前交付版本"
    exit_code = result.get("exit_code")
    if (
        not isinstance(receipt_id, str)
        or not _DELIVERY_RECEIPT_ID_RE.fullmatch(receipt_id)
        or type(exit_code) is not int
        or not 0 <= exit_code < 126
    ):
        return None, "缺少可核验的验收日志或退出码"
    try:
        log_path = _evidence_log_path(run_dir, receipt_id, position)
        with log_path.open("rb") as log_file:
            if file_digest(log_file, "sha256").hexdigest() != result.get("log_hash"):
                return None, "验收日志与记录的指纹不一致"
            log_file.seek(0)
            log = log_file.read(8001)
    except (OSError, ValueError, RuntimeError):
        return None, "验收日志缺失或不可读"
    return {
        "delivery_version": version,
        "event_seq": event.event_seq,
        "receipt_id": receipt_id,
        "check_position": position,
        "log_hash": result["log_hash"],
        "exit_code": exit_code,
        "log": log[:8000].decode("utf-8", errors="replace") + ("\n…" if len(log) > 8000 else ""),
    }, "" if exit_code == 0 else f"验收命令退出码 {exit_code}，详见执行日志"


def _open_safe_dir_fd(trusted_root: Path, *parts: str) -> int | None:
    """Walk ``trusted_root / *parts`` as directories via dirfd + ``O_NOFOLLOW``."""
    if not parts or not all(_valid_artifact_segment(part) for part in parts):
        return None
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    if os.open not in os.supports_dir_fd or not o_directory or not o_nofollow:
        return None
    dir_flags = os.O_RDONLY | o_directory | o_nofollow
    try:
        root_resolved = trusted_root.resolve()
        if not root_resolved.is_dir():
            return None
        cur_fd = os.open(str(root_resolved), os.O_RDONLY | o_directory)
        try:
            for directory in parts:
                nxt_fd = os.open(directory, dir_flags, dir_fd=cur_fd)
                os.close(cur_fd)
                cur_fd = nxt_fd
        except OSError:
            os.close(cur_fd)
            return None
    except OSError:
        return None
    try:
        if not stat.S_ISDIR(os.fstat(cur_fd).st_mode):
            os.close(cur_fd)
            return None
        return cur_fd
    except OSError:
        os.close(cur_fd)
        return None


def _inspect_safe_overlay_dir(
    trusted_root: Path, run_name: str
) -> tuple[Path, int, list[str]] | None:
    """Inspect ``trusted_root / run_name / 'accepted_overlay'`` via open dirfds only."""
    if os.scandir not in os.supports_fd:
        return None
    fd = _open_safe_dir_fd(trusted_root, run_name, "accepted_overlay")
    if fd is None:
        return None
    overlay_path = trusted_root.resolve() / run_name / "accepted_overlay"
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    top_entries: list[str] = []
    file_count = 0
    visited = 0
    stack: list[tuple[int, bool]] = [(fd, True)]
    try:
        while stack and visited < 5000:
            cur_fd, is_top = stack.pop()
            try:
                with os.scandir(cur_fd) as entries:
                    batch = sorted(entries, key=lambda item: item.name)
                for entry in batch:
                    visited += 1
                    if visited > 5000:
                        break
                    try:
                        if entry.is_symlink():
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                        is_file = entry.is_file(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_dir:
                        if entry.name in _DELIVERY_SKIP_DIRS:
                            continue
                        if is_top and len(top_entries) < 12:
                            top_entries.append(f"{entry.name}/")
                        try:
                            child_fd = os.open(entry.name, dir_flags, dir_fd=cur_fd)
                        except OSError:
                            continue
                        stack.append((child_fd, False))
                    elif is_file:
                        file_count += 1
                        if is_top and len(top_entries) < 12:
                            top_entries.append(entry.name)
            finally:
                os.close(cur_fd)
    except OSError:
        return None
    finally:
        for leftover_fd, _ in stack:
            with suppress(OSError):
                os.close(leftover_fd)
    if file_count == 0:
        return None
    return overlay_path, file_count, top_entries


def _build_lightweight_delivery_output(
    spec: GoalSpec,
    run_dir: Path,
    *,
    artifacts_root: Path | None = None,
    workspace_root: Path | str | None = None,
    fallback_run_dir: Path | None = None,
) -> dict[str, Any] | None:
    primary_root = artifacts_root if artifacts_root is not None else run_dir.parent
    inspected = _inspect_safe_overlay_dir(primary_root, run_dir.name)
    if inspected is None and fallback_run_dir is not None:
        inspected = _inspect_safe_overlay_dir(fallback_run_dir.parent, fallback_run_dir.name)
    if inspected is None:
        return None
    resolved_overlay, file_count, top_entries = inspected
    resolved_ws = Path(workspace_root).resolve() if workspace_root else resolved_overlay
    return {
        "output_dir": str(resolved_overlay),
        "windows_output_dir": None,
        "workspace_root": str(resolved_ws),
        "same_as_workspace": resolved_overlay == resolved_ws,
        "file_count": file_count,
        "top_level_entries": top_entries,
        "deliverable_kind": spec.deliverable_kind.value if spec.deliverable_kind else None,
        "entrypoint": None,
        "launch_command": None,
        "windows_launch_command": None,
    }


def _build_delivery_acceptance(
    spec: GoalSpec | None,
    plan: TaskPlan | None,
    events: list[RunEvent],
    run_dir: Path,
    *,
    artifacts_root: Path | None = None,
    workspace_root: Path | str | None = None,
    fallback_run_dir: Path | None = None,
) -> dict[str, Any] | None:
    if spec is None:
        return None
    counts = {"passed": 0, "failed": 0, "unverified": 0}
    rows = []
    mappings: dict[tuple[str, int], list[int]] = defaultdict(list)
    risks: dict[str, list[str]] = defaultdict(list)
    receipt = None
    if plan is not None and (plan.spec_id, plan.spec_hash) == (spec.spec_id, spec.content_hash):
        receipt = _current_delivery_receipt(events, plan)
        for position, check in enumerate(plan.delivery_checks, start=1):
            mappings[check.requirement_id, check.criterion_index].append(position)
        for task in plan.tasks:
            if task.accepted_risk_reason:
                for requirement_id in task.requirement_refs:
                    risks[requirement_id].append(f"{task.task_id}：{task.accepted_risk_reason}")

    requirement_counts = Counter(req.id for req in spec.requirements)
    for req in spec.requirements:
        for index, text in enumerate(req.acceptance_criteria, start=1):
            key = (req.id, index)
            status = "unverified"
            evidence = None
            positions = mappings.get(key, [])
            risk_reasons = list(dict.fromkeys(risks[req.id]))
            if risk_reasons:
                reason = "人工接受风险：" + "；".join(risk_reasons)
            elif requirement_counts[req.id] != 1 or len(positions) != 1:
                reason = "缺少此条件与交付验收检查的可靠映射"
            elif receipt is None:
                reason = "缺少与当前交付版本对应的实际执行记录"
            else:
                evidence, reason = _delivery_check_evidence(run_dir, receipt, positions[0], key)
                if evidence:
                    status = "passed" if evidence["exit_code"] == 0 else "failed"

            counts[status] += 1
            rows.append(
                {
                    "requirement_id": req.id,
                    "criterion_index": index,
                    "text": text,
                    "status": status,
                    "reason": reason,
                    "risk_accepted": bool(risk_reasons),
                    "evidence": evidence,
                }
            )
    output = _build_lightweight_delivery_output(
        spec,
        run_dir,
        artifacts_root=artifacts_root,
        workspace_root=workspace_root,
        fallback_run_dir=fallback_run_dir,
    )
    return {
        "spec_id": spec.spec_id,
        "spec_version": spec.version,
        "spec_hash": spec.content_hash,
        "counts": counts,
        "criteria": rows,
        "output": output,
    }


def _post_dag_round_entry(event: RunEvent, sequence: int) -> dict[str, Any] | None:
    """Whitelist one post-DAG event into a round row (never pass raw payloads on)."""
    kind = event.event_type
    payload = event.payload
    raw_round = payload.get("repair_round")
    if raw_round is None and kind == "review.verdict_recorded":
        raw_round = payload.get("review_cycle")
    reported_round = (
        raw_round if isinstance(raw_round, int) and not isinstance(raw_round, bool) else 0
    )
    entry: dict[str, Any] = {
        "sequence": sequence,
        "reported_round": reported_round,
        "event_seq": event.event_seq,
        "created_at": event.created_at.isoformat(),
        "phase": "verify",
        "outcome": "completed",
        "summary": "",
        "changed_paths": [],
        "repro_checked": None,
        "repro_failed": None,
    }
    if kind == "product.verified":
        passed = payload.get("passed")
        if not isinstance(passed, bool):
            return None
        raw_summary = payload.get("summary")
        entry["phase"] = "verify"
        entry["outcome"] = "passed" if passed else "failed"
        entry["summary"] = (
            raw_summary
            if isinstance(raw_summary, str) and raw_summary
            else ("产品端到端验证通过" if passed else "产品端到端验证未通过")
        )
    elif kind == "post_dag.repro_rechecked":
        checked = payload.get("checked_count")
        failing = payload.get("still_failing_count")
        checked_val = (
            checked
            if isinstance(checked, int) and not isinstance(checked, bool) and checked >= 0
            else None
        )
        failing_val = (
            failing
            if isinstance(failing, int) and not isinstance(failing, bool) and failing >= 0
            else None
        )
        entry["phase"] = "recheck"
        entry["repro_checked"] = checked_val
        entry["repro_failed"] = failing_val
        entry["outcome"] = (
            "passed" if checked_val is not None and failing_val == 0 else "failed"
        )
        entry["summary"] = f"复检 {checked_val or 0} 条复现命令"
    elif kind == "post_dag.repair_turn_completed":
        completed = payload.get("completed")
        stop_reason = payload.get("stop_reason")
        entry["phase"] = "repair"
        entry["outcome"] = "completed" if completed is True else "failed"
        entry["summary"] = (
            f"修复轮次完成（{stop_reason}）"
            if isinstance(stop_reason, str) and stop_reason
            else ("修复轮次完成" if completed is True else "修复轮次未完成")
        )
    elif kind == "post_dag.repair_applied":
        raw_paths = payload.get("changed_paths")
        changed = (
            [item for item in raw_paths if isinstance(item, str)]
            if isinstance(raw_paths, list)
            else []
        )
        entry["phase"] = "repair"
        entry["outcome"] = "applied"
        entry["changed_paths"] = changed
        entry["summary"] = f"修复已应用（{len(changed)} 个路径变更）"
    elif kind == "post_dag.repair_rejected":
        reason = payload.get("reason")
        entry["phase"] = "repair"
        entry["outcome"] = "rejected"
        entry["summary"] = (
            str(reason) if isinstance(reason, str) and reason else "修复被确定性门禁拒绝"
        )
    elif kind == "review.verdict_recorded":
        if payload.get("task_id") != "post-dag":
            return None
        passed = payload.get("passed")
        entry["phase"] = "review"
        entry["outcome"] = "passed" if passed is True else "failed"
        entry["summary"] = f"交付级 Argus 复核{'通过' if passed is True else '未通过'}"
    else:
        return None
    return entry


def _latest_post_dag_verdict(
    events: list[RunEvent], run_dir: Path, *, artifacts_root: Path
) -> ReviewVerdict | None:
    latest: RunEvent | None = None
    for event in events:
        if (
            event.event_type == "review.verdict_recorded"
            and event.payload.get("task_id") == "post-dag"
        ):
            latest = event
    if latest is None:
        return None
    cycle = latest.payload.get("review_cycle")
    if not isinstance(cycle, int) or isinstance(cycle, bool) or cycle < 1:
        return None
    raw = _open_safe_artifact_bytes(
        artifacts_root, run_dir.name, "artifacts", "post_dag", f"round-{cycle}", "verdict.json"
    )
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        return ReviewVerdict.model_validate(data)
    except (UnicodeDecodeError, ValueError):
        return None


def _build_post_dag_summary(
    events: list[RunEvent], run_status: RunStatus, run_dir: Path, *, artifacts_root: Path
) -> dict[str, Any] | None:
    round_events = [
        event
        for event in events
        if event.event_type.startswith("post_dag.")
        or event.event_type == "product.verified"
        or (
            event.event_type == "review.verdict_recorded"
            and event.payload.get("task_id") == "post-dag"
        )
    ]
    has_deferred = any(
        event.event_type in ("task.review_deferred", "task.deferred_review_passed")
        for event in events
    )
    if not round_events and not has_deferred:
        return None
    rounds: list[dict[str, Any]] = []
    for event in round_events:
        entry = _post_dag_round_entry(event, len(rounds) + 1)
        if entry is not None:
            rounds.append(entry)
    latest = round_events[-1] if round_events else None
    latest_round = rounds[-1] if rounds else None
    latest_product = next(
        (event for event in reversed(round_events) if event.event_type == "product.verified"),
        None,
    )
    latest_repro = next(
        (
            row
            for row in reversed(rounds)
            if row["phase"] == "recheck"
        ),
        None,
    )
    latest_verdict = next(
        (
            event
            for event in reversed(round_events)
            if event.event_type == "review.verdict_recorded"
            and event.payload.get("task_id") == "post-dag"
        ),
        None,
    )
    product_passed = (
        latest_product.payload.get("passed") is True if latest_product is not None else None
    )
    repro_failed = bool(
        latest_repro is not None
        and latest_repro["outcome"] == "failed"
        and (
            latest_product is None
            or latest_repro["event_seq"] >= latest_product.event_seq
        )
    )
    verdict_passed = (
        latest_verdict.payload.get("passed") is True if latest_verdict is not None else None
    )
    if run_status == RunStatus.AWAITING_HUMAN:
        status = "awaiting_human"
    elif run_status == RunStatus.PAUSED:
        status = "paused"
    elif run_status == RunStatus.FAILED:
        status = "failed"
    elif latest is None:
        status = "idle"
    elif run_status == RunStatus.COMPLETED:
        status = (
            "passed"
            if (
                product_passed is not False
                and not repro_failed
                and verdict_passed is not False
            )
            else "failed"
        )
    elif (
        latest.event_type == "review.verdict_recorded"
        and verdict_passed is True
        and product_passed is not False
        and not repro_failed
    ):
        status = "passed"
    elif latest.event_type in (
        "post_dag.repair_turn_completed",
        "post_dag.repair_rejected",
        "post_dag.repair_applied",
    ):
        status = "repairing"
    elif latest_round is not None:
        status = "verifying"
    else:
        status = "idle"
    return {
        "status": status,
        "total_rounds": len(rounds),
        "rounds": rounds,
        "latest_argus_verdict": _latest_post_dag_verdict(
            events, run_dir, artifacts_root=artifacts_root
        ),
    }

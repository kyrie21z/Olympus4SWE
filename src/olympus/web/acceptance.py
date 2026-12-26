"""Project approved GoalSpec criteria from the current delivery's recorded checks."""

from __future__ import annotations

import json
import os
import platform
import re
import shlex
import stat
from collections import Counter, defaultdict
from contextlib import suppress
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Any

from olympus.core.contracts import GoalSpec, RunEvent, TaskPlan
from olympus.harness.delivery import DELIVERY_EVENT

_VERSION = re.compile(r"sha256:[a-f0-9]{64}")
_SHA256_HEX = re.compile(r"^[a-f0-9]{64}$")
_RECEIPT_ID = re.compile(r"delivery-[a-f0-9]{12}")
_KIND_TOKEN = re.compile(r"^[a-z0-9_]{1,40}$")
_WSL_DRIVE_PATH = re.compile(r"^/mnt/([a-zA-Z])(/.*)?$")
_WINDOWS_BRIDGE_UNSAFE = frozenset('"$`%\\\'')
_OVERLAY_SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules"})
_MAX_OVERLAY_SCAN_ENTRIES = 5000
_MAX_TOP_LEVEL_ENTRIES = 12

_PRODUCT_ARTIFACTS: dict[str, tuple[str, str]] = {
    "report": ("report.json", "application/json; charset=utf-8"),
    "boot_log": ("boot.log", "text/plain; charset=utf-8"),
    "screenshot": ("home.png", "image/png"),
}


def _valid_segment(part: str) -> bool:
    return bool(part) and part not in (".", "..") and "/" not in part and "\\" not in part


def _open_safe_regular_fd(trusted_root: Path, *parts: str) -> int | None:
    """Walk ``trusted_root / *parts`` via dirfd + ``O_NOFOLLOW | O_NONBLOCK``."""
    if not parts or not all(_valid_segment(part) for part in parts):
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
        return fd
    except OSError:
        os.close(fd)
        return None


def open_safe_artifact_bytes(trusted_root: Path, *parts: str) -> bytes | None:
    """Read one regular file strictly under ``trusted_root`` without following symlinks."""
    fd = _open_safe_regular_fd(trusted_root, *parts)
    if fd is None:
        return None
    try:
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _safe_artifact_exists(trusted_root: Path, *parts: str) -> bool:
    fd = _open_safe_regular_fd(trusted_root, *parts)
    if fd is None:
        return False
    os.close(fd)
    return True


def _open_safe_dir_fd(trusted_root: Path, *parts: str) -> int | None:
    """Walk ``trusted_root / *parts`` as directories via dirfd + ``O_NOFOLLOW``."""
    if not parts or not all(_valid_segment(part) for part in parts):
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
        while stack and visited < _MAX_OVERLAY_SCAN_ENTRIES:
            cur_fd, is_top = stack.pop()
            try:
                with os.scandir(cur_fd) as entries:
                    batch = sorted(entries, key=lambda item: item.name)
                for entry in batch:
                    visited += 1
                    if visited > _MAX_OVERLAY_SCAN_ENTRIES:
                        break
                    try:
                        if entry.is_symlink():
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                        is_file = entry.is_file(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_dir:
                        if entry.name in _OVERLAY_SKIP_DIRS:
                            continue
                        if is_top and len(top_entries) < _MAX_TOP_LEVEL_ENTRIES:
                            top_entries.append(f"{entry.name}/")
                        try:
                            child_fd = os.open(entry.name, dir_flags, dir_fd=cur_fd)
                        except OSError:
                            continue
                        stack.append((child_fd, False))
                    elif is_file:
                        file_count += 1
                        if is_top and len(top_entries) < _MAX_TOP_LEVEL_ENTRIES:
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


def _sanitize_entrypoint(raw: Any) -> str | None:
    """Accept only single-line, bounded, control-character-free entrypoint labels."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > 240:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    return cleaned


def _extract_verified_entrypoint(
    run_dir: Path,
    *,
    product: dict[str, Any] | None,
    artifacts_root: Path | None = None,
) -> tuple[str | None, str | None]:
    """Read allowlisted entrypoint and deliverable kind from verified product metadata."""
    if product is None:
        return None, None
    entrypoint: str | None = None
    for item in product.get("checks") or ():
        if (
            isinstance(item, dict)
            and item.get("name") == "discovery"
            and item.get("status") == "passed"
        ):
            entrypoint = _sanitize_entrypoint(item.get("detail"))
            if entrypoint is not None:
                break
    report_kind: str | None = None
    if product.get("has_report"):
        root = artifacts_root if artifacts_root is not None else run_dir.parent
        raw_bytes = open_safe_artifact_bytes(
            root, run_dir.name, "artifacts", "verify_product", "report.json"
        )
        if raw_bytes is not None:
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed = None
            if isinstance(parsed, dict):
                if entrypoint is None:
                    entrypoint = _sanitize_entrypoint(parsed.get("entrypoint"))
                raw_kind = parsed.get("deliverable_kind")
                if isinstance(raw_kind, str) and _KIND_TOKEN.fullmatch(raw_kind):
                    report_kind = raw_kind
    return entrypoint, report_kind


def _is_wsl_runtime() -> bool:
    """Return True when the backend process is executing inside Windows Subsystem for Linux."""
    return bool(
        os.environ.get("WSL_DISTRO_NAME")
        or os.environ.get("WSL_INTEROP")
        or "microsoft" in platform.release().lower()
    )


def _wsl_path_to_windows(path_str: str) -> str | None:
    """Translate a WSL drvfs path ``/mnt/<drive>/...`` to a Windows path."""
    match = _WSL_DRIVE_PATH.match(path_str)
    if not match:
        return None
    drive = match.group(1).upper()
    rest = (match.group(2) or "").replace("/", "\\")
    return f"{drive}:{rest or '\\'}"


def _build_wsl_windows_launch_command(output_dir: str, entrypoint: str) -> str | None:
    """Build a cmd.exe + PowerShell compatible ``wsl`` command when inputs are quote-safe."""
    if any(ch in _WINDOWS_BRIDGE_UNSAFE for ch in output_dir) or any(
        ch in _WINDOWS_BRIDGE_UNSAFE for ch in entrypoint
    ):
        return None
    return f'wsl -e bash -lc "cd \'{output_dir}\' && {entrypoint}"'


def build_delivery_output(
    spec: GoalSpec | None,
    run_dir: Path,
    *,
    product: dict[str, Any] | None = None,
    workspace_root: Path | str | None = None,
    artifacts_root: Path | None = None,
    fallback_run_dir: Path | None = None,
    is_wsl: bool | None = None,
) -> dict[str, Any] | None:
    """Locate the verified ``accepted_overlay`` directory and runnable launch command."""
    root = artifacts_root if artifacts_root is not None else run_dir.parent
    overlay_info = _inspect_safe_overlay_dir(root, run_dir.name)
    active_run_dir = run_dir
    active_root = root
    if (
        overlay_info is None
        and fallback_run_dir is not None
        and fallback_run_dir.resolve() != run_dir.resolve()
    ):
        overlay_info = _inspect_safe_overlay_dir(
            fallback_run_dir.parent, fallback_run_dir.name
        )
        if overlay_info is not None:
            active_run_dir = fallback_run_dir
            active_root = fallback_run_dir.parent
    if overlay_info is None:
        return None
    overlay_path, file_count, top_level_entries = overlay_info
    entrypoint, report_kind = _extract_verified_entrypoint(
        active_run_dir, product=product, artifacts_root=active_root
    )
    if entrypoint is None and active_run_dir != run_dir:
        entrypoint, fallback_kind = _extract_verified_entrypoint(
            run_dir, product=product, artifacts_root=root
        )
        report_kind = report_kind or fallback_kind
    spec_kind = spec.deliverable_kind.value if spec and spec.deliverable_kind else None
    deliverable_kind = spec_kind or report_kind
    ws_str = str(Path(workspace_root).resolve()) if workspace_root else ""
    same_as_workspace = bool(ws_str and overlay_path == Path(ws_str))
    output_dir = str(overlay_path)
    launch_command = (
        f"cd {shlex.quote(output_dir)} && {entrypoint}" if entrypoint else None
    )
    wsl_active = _is_wsl_runtime() if is_wsl is None else is_wsl
    windows_output_dir = _wsl_path_to_windows(output_dir) if wsl_active else None
    windows_launch_command = (
        _build_wsl_windows_launch_command(output_dir, entrypoint)
        if wsl_active and entrypoint
        else None
    )
    return {
        "output_dir": output_dir,
        "windows_output_dir": windows_output_dir,
        "workspace_root": ws_str,
        "same_as_workspace": same_as_workspace,
        "file_count": file_count,
        "top_level_entries": top_level_entries,
        "deliverable_kind": deliverable_kind,
        "entrypoint": entrypoint,
        "launch_command": launch_command,
        "windows_launch_command": windows_launch_command,
    }


def read_product_artifact(
    run_dir: Path,
    kind: str,
    *,
    artifacts_root: Path | None = None,
    expected_sha256: str | None = None,
) -> tuple[bytes, str] | None:
    """Read one allowlisted product verification artifact under ``artifacts_root``."""
    entry = _PRODUCT_ARTIFACTS.get(kind)
    if entry is None:
        return None
    filename, media_type = entry
    root = artifacts_root if artifacts_root is not None else run_dir.parent
    content = open_safe_artifact_bytes(root, run_dir.name, "artifacts", "verify_product", filename)
    if content is None:
        return None
    if expected_sha256 is not None and sha256(content).hexdigest() != expected_sha256:
        return None
    return content, media_type


def _matches_file(root: Path, run_name: str, kind: str, digest: object) -> bool:
    filename = _PRODUCT_ARTIFACTS[kind][0]
    fd = _open_safe_regular_fd(root, run_name, "artifacts", "verify_product", filename)
    if fd is None:
        return False
    try:
        with os.fdopen(fd, "rb") as handle:
            return file_digest(handle, "sha256").hexdigest() == digest
    except OSError:
        return False


def _flag_evidence_gap(
    view: dict[str, Any], detail: str, *, name: str = "artifact_integrity"
) -> None:
    if view["passed"]:
        view["passed"] = False
        view["summary"] = "Verification evidence incomplete; re-check the delivery."
    view["checks"].append({"name": name, "status": "unverified", "detail": detail})
    view["failures"].append(detail)


def latest_product_verification(
    events: list[RunEvent], run_dir: Path, *, artifacts_root: Path | None = None
) -> dict[str, Any] | None:
    """Whitelist the latest ``product.verified`` payload into a safe view."""
    latest: RunEvent | None = None
    for event in events:
        if event.event_type == "product.verified":
            latest = event
    if latest is None:
        return None
    payload = latest.payload
    passed = payload.get("passed")
    if not isinstance(passed, bool):
        return None
    raw_summary = payload.get("summary")
    summary = raw_summary if isinstance(raw_summary, str) else ""
    failures: list[str] = []
    raw_failures = payload.get("failures")
    if isinstance(raw_failures, list):
        failures = [item for item in raw_failures if isinstance(item, str)]
    checks: list[dict[str, Any]] = []
    raw_checks = payload.get("checks")
    if isinstance(raw_checks, list):
        for item in raw_checks:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            status = item.get("status")
            if not isinstance(name, str) or not isinstance(status, str):
                continue
            raw_detail = item.get("detail")
            raw_port = item.get("port")
            checks.append(
                {
                    "name": name,
                    "status": status,
                    "detail": raw_detail if isinstance(raw_detail, str) else "",
                    "port": (
                        raw_port
                        if isinstance(raw_port, int) and not isinstance(raw_port, bool)
                        else None
                    ),
                }
            )
    root = artifacts_root if artifacts_root is not None else run_dir.parent
    run_name = run_dir.name
    screenshot_declared_absent = (
        "screenshot_path" in payload
        and not (
            isinstance(payload.get("screenshot_path"), str)
            and bool(payload["screenshot_path"].strip())
        )
    ) or any(
        check["name"] == "screenshot" and check["status"] != "passed" for check in checks
    )
    has_screenshot = False
    screenshot_sha256: str | None = None
    if not screenshot_declared_absent:
        shot_bytes = open_safe_artifact_bytes(
            root, run_name, "artifacts", "verify_product", "home.png"
        )
        disk_sha = sha256(shot_bytes).hexdigest() if shot_bytes is not None else None
        raw_recorded_sha = payload.get("screenshot_sha256")
        recorded_sha = (
            raw_recorded_sha
            if isinstance(raw_recorded_sha, str) and _SHA256_HEX.match(raw_recorded_sha)
            else None
        )
        if recorded_sha is not None and disk_sha == recorded_sha:
            has_screenshot = True
            screenshot_sha256 = recorded_sha
    hashes = payload.get("evidence_hashes")
    bound = isinstance(hashes, dict)
    available = {
        kind: (
            _matches_file(root, run_name, kind, hashes.get(kind))
            if isinstance(hashes, dict) and kind in hashes
            else not bound and _safe_artifact_exists(
                root, run_name, "artifacts", "verify_product", _PRODUCT_ARTIFACTS[kind][0]
            )
        )
        for kind in ("report", "boot_log")
    }
    view: dict[str, Any] = {
        "passed": passed,
        "summary": summary,
        "failures": failures,
        "event_seq": latest.event_seq,
        "verified_at": latest.created_at.isoformat(),
        "checks": checks,
        "has_report": available["report"],
        "has_boot_log": available["boot_log"],
        "has_screenshot": has_screenshot,
        "screenshot_sha256": screenshot_sha256,
    }
    if isinstance(hashes, dict):
        missing = [k for k, ok in available.items() if not ok and (k == "report" or k in hashes)]
        if payload.get("screenshot_sha256") and not has_screenshot:
            missing.append("screenshot")
        if missing:
            _flag_evidence_gap(
                view, "Missing or changed evidence: " + ", ".join(missing),
                name="artifact_integrity:" + ",".join(missing),
            )
    return view


def _current_receipt(events: list[RunEvent], plan: TaskPlan) -> RunEvent | None:
    for event in reversed(events):
        if event.event_type in {"plan.saved", "task.leased", "task.retried_by_human"}:
            return None
        if event.event_type == DELIVERY_EVENT and event.actor == "chronos":
            receipt = event.payload
            if (
                receipt.get("plan_hash") == plan.content_hash
                and receipt.get("spec_hash") == plan.spec_hash
            ):
                return event
            return None
    return None


def _evidence_log_path(run_dir: Path, receipt_id: str, position: int) -> Path:
    path = run_dir.resolve() / "artifacts" / receipt_id / f"check-{position}.log"
    if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Delivery evidence log must be a regular file")
    return path


def read_delivery_log(run_dir: Path, evidence: dict[str, Any]) -> bytes | None:
    """Read the complete log for an evidence reference from the current projection."""
    try:
        path = _evidence_log_path(run_dir, evidence["receipt_id"], evidence["check_position"])
        log = path.read_bytes()
        return log if sha256(log).hexdigest() == evidence["log_hash"] else None
    except (OSError, ValueError, RuntimeError):
        return None


def _check_evidence(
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
        or not _VERSION.fullmatch(version)
        or result.get("delivery_version") != version
    ):
        return None, "无法确认执行记录对应当前交付版本"
    exit_code = result.get("exit_code")
    if (
        not isinstance(receipt_id, str)
        or not _RECEIPT_ID.fullmatch(receipt_id)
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


def build_delivery_acceptance(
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
        receipt = _current_receipt(events, plan)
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
                evidence, reason = _check_evidence(run_dir, receipt, positions[0], key)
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

    product = latest_product_verification(events, run_dir, artifacts_root=artifacts_root)
    if product and any(
        c["name"] == "delivery_evidence" and c["status"] == "passed" for c in product["checks"]
    ):
        latest = next(e for e in reversed(events) if e.event_type == "product.verified")
        bound_id = next(
            (c.get("receipt_id") for c in latest.payload["checks"]
             if isinstance(c, dict) and c.get("name") == "delivery_checks"), None
        )
        if (
            receipt is None or receipt.payload.get("receipt_id") != bound_id
            or receipt.event_seq >= latest.event_seq
            or len([row for row in rows if row["evidence"]]) != len(mappings)
        ):
            _flag_evidence_gap(product, "Delivery evidence is missing, changed or superseded")
    output = build_delivery_output(
        spec,
        run_dir,
        product=product,
        workspace_root=workspace_root,
        artifacts_root=artifacts_root,
        fallback_run_dir=fallback_run_dir,
    )
    return {
        "spec_id": spec.spec_id,
        "spec_version": spec.version,
        "spec_hash": spec.content_hash,
        "counts": counts,
        "criteria": rows,
        "product_verification": product,
        "output": output,
    }

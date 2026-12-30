"""Pure-Python Vision QA RPC client and daemon lifecycle controller.

Stays strictly inside ``olympus.harness`` with zero CLI/web framework imports
(Invariant #4) and zero built-in LLM loop (Invariant #7).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Literal

from olympus.harness.vision_qa.daemon import (
    detect_restricted_sandbox,
    probe_playwright_chromium,
    socket_path_for_session,
)
from olympus.harness.vision_qa.schemas import SessionConfig

DAEMON_MODULE = "olympus.harness.vision_qa.daemon"


def _has_user_dbus() -> bool:
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return True
    if hasattr(os, "getuid"):
        return Path(f"/run/user/{os.getuid()}/bus").exists()
    return False


def _try_launch_systemd_user(
    cmd: list[str],
    *,
    session_dir: Path,
    log_path: Path,
) -> str | None:
    """Launch daemon in an isolated ``systemd --user`` transient unit when available.

    Automatically falls back to ``subprocess.Popen`` inside restricted sandboxes
    (e.g. ``bwrap`` / containers), when ``VISION_QA_NO_SYSTEMD=1`` is set, or
    when user D-Bus / ``systemd-run`` is unavailable.
    """
    if os.environ.get("VISION_QA_NO_SYSTEMD") == "1":
        return None
    if detect_restricted_sandbox():
        return None
    if not shutil.which("systemd-run") or not _has_user_dbus():
        return None

    digest = hashlib.sha1(str(session_dir).encode("utf-8")).hexdigest()[:12]
    unit = f"o4s-vqa-{digest}"
    subprocess.run(
        ["systemctl", "--user", "stop", unit],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    subprocess.run(
        ["systemctl", "--user", "reset-failed", unit],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    res = subprocess.run(
        [
            "systemd-run",
            "--user",
            f"--unit={unit}",
            f"--working-directory={Path.cwd()}",
            f"--property=StandardOutput=append:{log_path}",
            f"--property=StandardError=append:{log_path}",
            "--",
            *cmd,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return unit if res.returncode == 0 else None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # Treat zombie processes as already exited if /proc/<pid>/stat reports 'Z'.
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.is_file():
        with contextlib.suppress(OSError):
            content = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = content.rfind(")")
            if rparen != -1 and content[rparen + 2 : rparen + 3] == "Z":
                return False
    return True


def _terminate_process_group(pid: int, *, grace_s: float = 3.0) -> None:
    """Deterministically terminate a detached daemon process group (SIGTERM -> SIGKILL)."""
    if pid <= 0 or not _pid_alive(pid):
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pid, signal.SIGTERM)
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return
        time.sleep(0.1)
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pid, signal.SIGKILL)


def _systemd_unit_exited(unit: str) -> tuple[bool, str]:
    """Return ``(True, state)`` when a transient ``systemd --user`` unit has stopped/failed."""
    try:
        res = subprocess.run(
            ["systemctl", "--user", "show", "-p", "ActiveState", "--value", unit],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, "unknown"
    state = res.stdout.strip().lower()
    if state in {"failed", "inactive", "dead"}:
        return True, state
    return False, state or "unknown"


def _stop_systemd_unit(unit: str) -> None:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["systemctl", "--user", "stop", unit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["systemctl", "--user", "reset-failed", unit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )


def _read_startup_error(startup_err_path: Path) -> dict[str, Any] | None:
    if not startup_err_path.is_file():
        return None
    with contextlib.suppress(OSError, json.JSONDecodeError):
        err_data = json.loads(startup_err_path.read_text(encoding="utf-8"))
        if isinstance(err_data, dict):
            return err_data
    return None


def _wait_for_daemon_exit(
    *,
    pid: int,
    systemd_unit: str | None = None,
    grace_s: float = 4.0,
) -> None:
    """Wait briefly for a finished daemon to exit; clean up residual processes if needed."""
    if pid > 0:
        deadline = time.monotonic() + grace_s
        while time.monotonic() < deadline:
            if not _pid_alive(pid):
                break
            time.sleep(0.1)
    if systemd_unit:
        _stop_systemd_unit(systemd_unit)
    if pid > 0 and _pid_alive(pid):
        _terminate_process_group(pid, grace_s=2.0)


def reap_active_vision_qa_sessions(root_dir: Path) -> list[str]:
    """Deterministically close and reap any unclosed Vision QA sessions under ``root_dir``.

    Ensures external Verifiers that omit ``olympus vision-qa finish`` (or hit max_steps/abort)
    cannot leak background daemon/Chromium processes or leave sidecar artifacts unflushed.
    """
    if not root_dir.is_dir():
        return []

    warnings: list[str] = []
    for runtime_path in sorted(root_dir.rglob("session_runtime.json")):
        if not runtime_path.is_file():
            continue
        session_dir = runtime_path.parent
        runtime = _read_runtime_metadata(session_dir)
        pid = int(runtime.get("pid") or 0)
        unit_raw = runtime.get("systemd_unit")
        unit = str(unit_raw).strip() if unit_raw else None
        sock_path = (
            Path(runtime["socket_path"])
            if runtime.get("socket_path")
            else socket_path_for_session(session_dir)
        )
        summary_exists = (session_dir / "summary.json").is_file()
        unit_alive = unit is not None and not _systemd_unit_exited(unit)[0]
        still_active = sock_path.exists() or _pid_alive(pid) or unit_alive
        if summary_exists and not still_active:
            continue

        if sock_path.exists():
            with contextlib.suppress(Exception):
                send_rpc(
                    session_dir,
                    {
                        "cmd": "finish",
                        "status": "STALLED",
                        "summary": (
                            "Session auto-closed by deterministic Argus cleanup "
                            "(verifier exited without calling `olympus vision-qa finish`)."
                        ),
                    },
                    timeout=15.0,
                )

        if unit:
            _stop_systemd_unit(unit)
        if pid > 0 and _pid_alive(pid):
            _terminate_process_group(pid, grace_s=2.0)
        if sock_path.exists():
            with contextlib.suppress(OSError):
                sock_path.unlink()

        warnings.append(
            f"Deterministically closed/reaped lingering Vision QA session at {session_dir} "
            f"(pid={pid or 'unknown'})."
        )
    return warnings


def _read_runtime_metadata(session_dir: Path) -> dict[str, Any]:
    runtime_path = session_dir / "session_runtime.json"
    if not runtime_path.is_file():
        return {}
    try:
        loaded = json.loads(runtime_path.read_text(encoding="utf-8"))
        return dict(loaded) if isinstance(loaded, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def send_rpc(
    session_dir: Path,
    payload: dict[str, Any],
    *,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Send a single JSON-line RPC request to a running Vision QA daemon."""
    resolved = session_dir.resolve()
    runtime = _read_runtime_metadata(resolved)
    sock_path = (
        Path(runtime["socket_path"])
        if runtime.get("socket_path")
        else socket_path_for_session(resolved)
    )

    if not sock_path.exists():
        raise RuntimeError(
            f"Vision QA daemon socket not found at {sock_path}. Is the session running?"
        )

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(str(sock_path))
        client.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        buf = bytearray()
        while True:
            chunk = client.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if b"\n" in chunk:
                break
    raw = bytes(buf).split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
    if not raw:
        raise RuntimeError("Empty response from Vision QA daemon.")
    result = dict(json.loads(raw))

    if payload.get("cmd") == "finish" and result.get("ok"):
        pid = int(runtime.get("pid") or 0)
        unit = runtime.get("systemd_unit")
        _wait_for_daemon_exit(
            pid=pid,
            systemd_unit=str(unit) if unit else None,
        )
    return result


# Backward-compatible alias for tests/evals/vision_qa callers.
_send_rpc = send_rpc


def start_session(
    *,
    url: str,
    out_dir: Path,
    journey_id: str,
    width: int = 1440,
    height: int = 900,
    headed: bool = False,
    no_sandbox: bool | None = None,
    idle_timeout_s: float = 600.0,
    startup_timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Spawn a detached Vision QA daemon and wait until the initial frame is ready.

    Returns a structured ``{"ok": False, "unavailable": True, "status": "unverified", ...}``
    payload rather than crashing if Playwright or Chromium is unavailable on the host.
    """
    availability = probe_playwright_chromium(no_sandbox=no_sandbox, headed=headed)
    if not availability.available:
        return {
            "ok": False,
            "unavailable": True,
            "status": "unverified",
            "error_code": "playwright_unavailable",
            "reason": availability.reason or "Playwright/Chromium is unavailable.",
            "error": availability.reason or "Playwright/Chromium is unavailable.",
            "playwright_installed": availability.playwright_installed,
            "chromium_executable": availability.chromium_executable,
        }

    session_dir = out_dir.resolve()
    session_dir.mkdir(parents=True, exist_ok=True)
    config = SessionConfig(
        journey_id=journey_id,
        url=url,
        out_dir=str(session_dir),
        width=width,
        height=height,
        headed=headed,
        no_sandbox=no_sandbox,
        idle_timeout_s=idle_timeout_s,
    )
    launch_cfg = session_dir / "launch_config.json"
    launch_cfg.write_text(config.model_dump_json(indent=2), encoding="utf-8")

    sock_path = socket_path_for_session(session_dir)
    runtime_path = session_dir / "session_runtime.json"
    startup_err_path = session_dir / "startup_error.json"
    # Clean stale startup/runtime markers before spawning a fresh daemon.
    for stale_path in (startup_err_path, runtime_path, sock_path):
        if stale_path.exists():
            with contextlib.suppress(OSError):
                stale_path.unlink()

    log_path = session_dir / "daemon.log"
    daemon_cmd = [sys.executable, "-m", DAEMON_MODULE, str(launch_cfg)]
    unit_name = _try_launch_systemd_user(daemon_cmd, session_dir=session_dir, log_path=log_path)
    proc: subprocess.Popen[bytes] | None = None
    if unit_name is None:
        with log_path.open("wb") as log_fh:
            proc = subprocess.Popen(
                daemon_cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

    deadline = time.monotonic() + startup_timeout_s

    while time.monotonic() < deadline:
        startup_err = _read_startup_error(startup_err_path)
        if startup_err is not None:
            if unit_name is not None:
                _stop_systemd_unit(unit_name)
            return startup_err

        if proc is not None and proc.poll() is not None:
            startup_err = _read_startup_error(startup_err_path)
            if startup_err is not None:
                return startup_err
            log_tail = (
                log_path.read_text(encoding="utf-8", errors="replace")[-1000:]
                if log_path.exists()
                else ""
            )
            raise RuntimeError(
                f"Vision QA daemon exited early (rc={proc.returncode}):\n{log_tail}"
            )

        if unit_name is not None:
            exited, unit_state = _systemd_unit_exited(unit_name)
            if exited:
                startup_err = _read_startup_error(startup_err_path)
                if startup_err is not None:
                    _stop_systemd_unit(unit_name)
                    return startup_err
                log_tail = (
                    log_path.read_text(encoding="utf-8", errors="replace")[-1000:]
                    if log_path.exists()
                    else ""
                )
                raise RuntimeError(
                    f"Vision QA systemd unit '{unit_name}' exited early "
                    f"(state={unit_state}):\n{log_tail}"
                )

        if sock_path.exists():
            try:
                ping = send_rpc(session_dir, {"cmd": "ping"}, timeout=5.0)
                if ping.get("ok"):
                    pid = proc.pid if proc is not None else 0
                    if runtime_path.exists():
                        rt_data = _read_runtime_metadata(session_dir)
                        pid = int(rt_data.get("pid", pid))
                        if unit_name is not None and rt_data.get("systemd_unit") != unit_name:
                            rt_data["systemd_unit"] = unit_name
                            runtime_path.write_text(
                                json.dumps(rt_data, indent=2),
                                encoding="utf-8",
                            )
                    return {
                        "ok": True,
                        "session_dir": str(session_dir),
                        "pid": pid,
                        "systemd_unit": unit_name,
                        "step": ping["step"],
                        "actor_image": ping["actor_image"],
                        "viewport": ping["viewport"],
                    }
            except OSError:
                pass
        time.sleep(0.25)

    # Startup timed out: deterministically reap the spawned daemon & Chromium subtree.
    if proc is not None:
        _terminate_process_group(proc.pid)
        with contextlib.suppress(Exception):
            proc.wait(timeout=2.0)
    elif unit_name is not None:
        _stop_systemd_unit(unit_name)

    log_tail = (
        log_path.read_text(encoding="utf-8", errors="replace")[-1000:]
        if log_path.exists()
        else ""
    )
    raise TimeoutError(f"Timed out waiting for Vision QA daemon startup.\n{log_tail}")


def session_status(session_dir: Path) -> dict[str, Any]:
    """Inspect a Vision QA session's Actor-plane status without mutating state."""
    resolved = session_dir.resolve()
    runtime = _read_runtime_metadata(resolved)
    sock_path = (
        Path(runtime["socket_path"])
        if runtime.get("socket_path")
        else socket_path_for_session(resolved)
    )
    if sock_path.exists():
        try:
            return send_rpc(resolved, {"cmd": "status"}, timeout=10.0)
        except OSError:
            pass

    summary_path = resolved / "summary.json"
    if summary_path.is_file():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(summary, dict):
                return {
                    "ok": True,
                    "running": False,
                    "finished": True,
                    "session_dir": str(resolved),
                    **summary,
                }
    return {
        "ok": True,
        "running": False,
        "finished": False,
        "session_dir": str(resolved),
        "socket_path": str(sock_path),
    }


def snap(session_dir: Path, *, note: str = "") -> dict[str, Any]:
    return send_rpc(session_dir, {"cmd": "snap", "note": note})


def click(
    session_dir: Path,
    *,
    x: float,
    y: float,
    button: Literal["left", "right", "middle"] = "left",
    double: bool = False,
    settle_ms: int = 800,
    note: str = "",
) -> dict[str, Any]:
    return send_rpc(
        session_dir,
        {
            "cmd": "click",
            "x": x,
            "y": y,
            "button": button,
            "double": double,
            "settle_ms": settle_ms,
            "note": note,
        },
    )


def type_text(
    session_dir: Path,
    *,
    text: str,
    clear: bool = False,
    enter: bool = False,
    settle_ms: int = 600,
    note: str = "",
) -> dict[str, Any]:
    return send_rpc(
        session_dir,
        {
            "cmd": "type",
            "text": text,
            "clear": clear,
            "enter": enter,
            "settle_ms": settle_ms,
            "note": note,
        },
    )


def press_key(
    session_dir: Path,
    *,
    key: str,
    settle_ms: int = 500,
    note: str = "",
) -> dict[str, Any]:
    return send_rpc(
        session_dir,
        {"cmd": "press", "key": key, "settle_ms": settle_ms, "note": note},
    )


def scroll(
    session_dir: Path,
    *,
    dy: float,
    dx: float = 0.0,
    x: float | None = None,
    y: float | None = None,
    settle_ms: int = 500,
    note: str = "",
) -> dict[str, Any]:
    return send_rpc(
        session_dir,
        {
            "cmd": "scroll",
            "dx": dx,
            "dy": dy,
            "x": x,
            "y": y,
            "settle_ms": settle_ms,
            "note": note,
        },
    )


def hover(
    session_dir: Path,
    *,
    x: float,
    y: float,
    settle_ms: int = 400,
    note: str = "",
) -> dict[str, Any]:
    return send_rpc(
        session_dir,
        {"cmd": "hover", "x": x, "y": y, "settle_ms": settle_ms, "note": note},
    )


def reload_page(
    session_dir: Path,
    *,
    settle_ms: int = 1200,
    note: str = "",
) -> dict[str, Any]:
    return send_rpc(session_dir, {"cmd": "reload", "settle_ms": settle_ms, "note": note})


def go_back(
    session_dir: Path,
    *,
    settle_ms: int = 1000,
    note: str = "",
) -> dict[str, Any]:
    return send_rpc(session_dir, {"cmd": "back", "settle_ms": settle_ms, "note": note})


def wait_change(
    session_dir: Path,
    *,
    poll_s: float = 5.0,
    max_wait_s: float = 90.0,
    settle_s: float = 3.0,
    threshold: float = 0.004,
    note: str = "",
) -> dict[str, Any]:
    return send_rpc(
        session_dir,
        {
            "cmd": "wait_change",
            "poll_s": poll_s,
            "max_wait_s": max_wait_s,
            "settle_s": settle_s,
            "threshold": threshold,
            "note": note,
        },
        timeout=max_wait_s + 60.0,
    )


def record_finding(
    session_dir: Path,
    *,
    severity: Literal["P0", "P1", "P2"],
    title: str,
    detail: str,
) -> dict[str, Any]:
    return send_rpc(
        session_dir,
        {
            "cmd": "record_finding",
            "severity": severity,
            "title": title,
            "detail": detail,
        },
    )


def finish_session(
    session_dir: Path,
    *,
    status: Literal["PASS", "FAIL", "STALLED"] = "PASS",
    summary: str = "",
) -> dict[str, Any]:
    return send_rpc(
        session_dir,
        {"cmd": "finish", "status": status, "summary": summary},
    )

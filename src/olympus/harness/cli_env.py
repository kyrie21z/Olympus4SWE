"""Unified startup PATH repair, cached CLI binary resolution, and isolated probes.

This module keeps external coding-agent CLI discovery and read-only probing reliable
under minimal-PATH supervisors (such as ``systemd-run --user`` or desktop launchers)
without depending on web/CLI layers or third-party packages.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping, MutableMapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

CLI_CACHE_TTL_SECONDS: float = 30.0
CLI_CACHE_MAX_ENTRIES: int = 512
DEFAULT_PROBE_TIMEOUT_SECONDS: float = 5.0
DEFAULT_SHELL_TIMEOUT_SECONDS: float = 5.0
DEFAULT_LAUNCHCTL_TIMEOUT_SECONDS: float = 2.0
DEFAULT_MAX_PROBE_OUTPUT_BYTES: int = 256 * 1024

_SHELL_ENV_VARS: tuple[str, ...] = ("PATH", "FNM_MULTISHELL_PATH", "__MISE_DIFF")
_MARKER_PREFIX = "__OLYMPUS_ENV_"
_DEFAULT_WINDOWS_PATHEXT = ".COM;.EXE;.BAT;.CMD"
_SEMVER_DIR_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)(?:-(.+))?$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

_FIX_PATH_LOCK = threading.Lock()
_FIX_PATH_DONE = False

_CLI_CACHE_LOCK = threading.Lock()
_CLI_BINARY_CACHE: OrderedDict[
    tuple[str, str, str, str, tuple[str, ...]],
    tuple[float, str | None],
] = OrderedDict()


@dataclass(frozen=True)
class ProbeCommandResult:
    """Outcome of one bounded, isolated external CLI probe."""

    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False
    error: str | None = None

    @property
    def combined_output(self) -> str:
        if self.stdout and self.stderr:
            return f"{self.stdout}\n{self.stderr}"
        return self.stdout or self.stderr


def _start_marker(var: str) -> str:
    return f"{_MARKER_PREFIX}{var}_START__"


def _end_marker(var: str) -> str:
    return f"{_MARKER_PREFIX}{var}_END__"


def _path_sep(platform: str) -> str:
    return ";" if platform == "win32" else ":"


def _is_windows(platform: str) -> bool:
    return platform == "win32"


def _get_env_value(
    env: Mapping[str, str],
    key: str,
    *,
    case_insensitive: bool,
) -> str:
    direct = env.get(key)
    if direct is not None:
        return direct
    if case_insensitive:
        upper = key.upper()
        for existing_key, value in env.items():
            if existing_key.upper() == upper:
                return value
    return ""


def _set_path_env_value(
    env: MutableMapping[str, str],
    value: str,
    *,
    case_insensitive: bool,
) -> None:
    if case_insensitive and env is not os.environ:
        for existing_key in [k for k in env if k.upper() == "PATH" and k != "PATH"]:
            del env[existing_key]
    env["PATH"] = value


def _home_dir(env: Mapping[str, str], *, platform: str) -> Path:
    if _is_windows(platform):
        raw = _get_env_value(env, "USERPROFILE", case_insensitive=True).strip() or _get_env_value(
            env, "HOME", case_insensitive=True
        ).strip()
    else:
        raw = env.get("HOME", "").strip()
    if raw:
        return Path(raw)
    return Path.home()


def _expand_tilde(raw: str, env: Mapping[str, str], *, platform: str) -> str:
    if raw == "~":
        return str(_home_dir(env, platform=platform))
    if raw.startswith("~/") or raw.startswith("~\\"):
        return str(_home_dir(env, platform=platform) / raw[2:])
    if raw.startswith("~"):
        return os.path.expanduser(raw)
    return raw


def _semver_sort_key(dirname: str) -> tuple[int, tuple[int, ...], int, str]:
    match = _SEMVER_DIR_RE.match(dirname)
    if not match:
        return (0, (), 0, dirname)
    nums = tuple(int(part) for part in match.group(1).split("."))
    is_stable = 1 if not match.group(2) else 0
    return (1, nums, is_stable, dirname)


def _normalize_path_entry(entry: str, *, case_insensitive: bool) -> str:
    cleaned = entry.strip()
    if len(cleaned) > 1 and not (len(cleaned) == 3 and _WINDOWS_DRIVE_RE.match(cleaned)):
        cleaned = cleaned.rstrip("/\\")
    if case_insensitive:
        cleaned = cleaned.lower()
    return cleaned


def _is_under_prefix(entry_norm: str, prefix_norm: str) -> bool:
    return (
        entry_norm == prefix_norm
        or entry_norm.startswith(f"{prefix_norm}/")
        or entry_norm.startswith(f"{prefix_norm}\\")
    )


def collect_static_path_dirs(
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
    only_existing: bool = True,
) -> list[str]:
    """Return common user/tool CLI directories that should be visible on PATH."""
    plat = platform or sys.platform
    effective_env = os.environ if env is None else env
    home_dir = home if home is not None else _home_dir(effective_env, platform=plat)

    candidates: list[Path] = []
    if _is_windows(plat):
        appdata = _get_env_value(effective_env, "APPDATA", case_insensitive=True).strip()
        localappdata = _get_env_value(effective_env, "LOCALAPPDATA", case_insensitive=True).strip()
        if appdata:
            candidates.append(Path(appdata) / "npm")
        if localappdata:
            local_root = Path(localappdata)
            candidates.extend(
                [
                    local_root / "Programs" / "nodejs",
                    local_root / "Volta" / "bin",
                    local_root / "pnpm",
                ]
            )
        candidates.extend(
            [
                home_dir / ".local" / "bin",
                home_dir / ".bun" / "bin",
                home_dir / "scoop" / "shims",
            ]
        )
    else:
        brew_dir = (
            Path("/opt/homebrew/bin")
            if plat == "darwin"
            else Path("/home/linuxbrew/.linuxbrew/bin")
        )
        candidates.extend(
            [
                home_dir / ".local" / "bin",
                home_dir / ".opencode" / "bin",
                home_dir / ".npm-global" / "bin",
                home_dir / ".bun" / "bin",
                home_dir / ".local" / "share" / "pnpm",
            ]
        )
        nvm_versions = home_dir / ".nvm" / "versions" / "node"
        try:
            if nvm_versions.is_dir():
                version_dirs = sorted(
                    (item for item in nvm_versions.iterdir() if item.is_dir()),
                    key=lambda p: _semver_sort_key(p.name),
                    reverse=True,
                )
                for version_dir in version_dirs:
                    candidates.append(version_dir / "bin")
        except OSError:
            pass
        candidates.extend([brew_dir, Path("/usr/local/bin")])

    results: list[str] = []
    seen: set[str] = set()
    ci = _is_windows(plat)
    for candidate in candidates:
        if only_existing:
            try:
                if not candidate.is_dir():
                    continue
            except OSError:
                continue
        text = str(candidate)
        norm = _normalize_path_entry(text, case_insensitive=ci)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        results.append(text)
    return results


def merge_path_entries(
    login_path: str | None,
    current_path: str | None,
    *,
    fallback_dirs: Sequence[str] = (),
    old_fnm_multishell_path: str | None = None,
    new_fnm_multishell_path: str | None = None,
    pathsep: str | None = None,
    case_insensitive: bool | None = None,
) -> str:
    """Merge login, current, and fallback PATH entries with order-preserving dedup."""
    sep = pathsep or os.pathsep
    ci = _is_windows(sys.platform) if case_insensitive is None else case_insensitive

    old_fnm = (
        _normalize_path_entry(old_fnm_multishell_path, case_insensitive=ci)
        if old_fnm_multishell_path
        else ""
    )
    new_fnm = (
        _normalize_path_entry(new_fnm_multishell_path, case_insensitive=ci)
        if new_fnm_multishell_path
        else ""
    )
    prune_old_fnm = bool(old_fnm and new_fnm and old_fnm != new_fnm)

    merged: list[str] = []
    seen: set[str] = set()

    def _append_entries(entries: Sequence[str], *, filter_old_fnm: bool = False) -> None:
        for raw in entries:
            entry = raw.strip()
            if not entry:
                continue
            norm = _normalize_path_entry(entry, case_insensitive=ci)
            if not norm:
                continue
            if filter_old_fnm and prune_old_fnm and _is_under_prefix(norm, old_fnm):
                continue
            if norm in seen:
                continue
            seen.add(norm)
            merged.append(entry)

    if login_path:
        _append_entries(login_path.split(sep))
    if current_path:
        _append_entries(current_path.split(sep), filter_old_fnm=True)
    if fallback_dirs:
        _append_entries(fallback_dirs)
    return sep.join(merged)


def build_shell_env_probe_script(
    shell_path: str,
    env_vars: Sequence[str] = _SHELL_ENV_VARS,
) -> str:
    """Build a shell snippet that prints target env vars wrapped in explicit markers."""
    shell_name = Path(shell_path).name.lower().removesuffix(".exe")
    lines: list[str] = []
    if shell_name == "fish":
        for var in env_vars:
            expr = "(string join : -- $PATH)" if var == "PATH" else f'"${var}"'
            lines.append(
                f"printf '%s%s%s%s%s\\n' '{_MARKER_PREFIX}' '{var}_START__' "
                f"{expr} '{_MARKER_PREFIX}' '{var}_END__'"
            )
        return "; ".join(lines)

    if shell_name == "nu":
        for var in env_vars:
            if var == "PATH":
                expr = (
                    "($env.PATH? | default [] | if ($in | describe) == 'string' "
                    "{ $in } else { $in | str join (char esep) })"
                )
            else:
                expr = f"($env.{var}? | default '')"
            lines.append(
                f"print $\"('{_MARKER_PREFIX}')('{var}_START__'){expr}"
                f"('{_MARKER_PREFIX}')('{var}_END__')\""
            )
        return "; ".join(lines)

    for var in env_vars:
        lines.append(
            f"printf '%s%s%s%s%s\\n' '{_MARKER_PREFIX}' '{var}_START__' "
            f'"${{{var}-}}" \'{_MARKER_PREFIX}\' \'{var}_END__\''
        )
    return "; ".join(lines)


def parse_shell_env_markers(
    output: str,
    env_vars: Sequence[str] = _SHELL_ENV_VARS,
) -> dict[str, str]:
    """Extract marker-delimited env var values from potentially noisy shell stdout."""
    extracted: dict[str, str] = {}
    for var in env_vars:
        start = _start_marker(var)
        end = _end_marker(var)
        end_idx = output.rfind(end)
        if end_idx == -1:
            continue
        start_idx = output.rfind(start, 0, end_idx)
        if start_idx == -1:
            continue
        value = output[start_idx + len(start) : end_idx].strip("\r\n")
        extracted[var] = value
    return extracted


def kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Force-terminate a probe subprocess and any child processes it spawned."""
    if os.name == "nt":
        if proc.poll() is None:
            with suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                    check=False,
                )
            with suppress(OSError):
                proc.kill()
        return

    killpg = getattr(os, "killpg", None)
    if killpg is not None:
        with suppress(ProcessLookupError, PermissionError, OSError):
            killpg(proc.pid, signal.SIGKILL)
        return
    if proc.poll() is None:
        with suppress(OSError):
            proc.kill()


class _BoundedStreamCollector:
    """Drain a pipe completely while retaining at most ``max_bytes`` in memory."""

    def __init__(self, stream: IO[bytes] | None, max_bytes: int) -> None:
        self._stream = stream
        self._max_bytes = max(0, max_bytes)
        self.buffer = bytearray()
        self.truncated = False

    def run(self) -> None:
        if self._stream is None:
            return
        try:
            while True:
                chunk = self._stream.read(8192)
                if not chunk:
                    break
                remaining = self._max_bytes - len(self.buffer)
                if remaining > 0:
                    self.buffer.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        self.truncated = True
                else:
                    self.truncated = True
        except OSError:
            pass
        finally:
            with suppress(OSError):
                self._stream.close()


def build_cli_subprocess_env(
    base_env: Mapping[str, str] | None = None,
    *,
    extra_env: Mapping[str, str] | None = None,
    include_static_fallback: bool = True,
    platform: str | None = None,
    home: Path | None = None,
) -> dict[str, str]:
    """Build a normalized subprocess env with enhanced PATH for external CLI tools."""
    plat = platform or sys.platform
    ci = _is_windows(plat)
    sep = _path_sep(plat)

    env = dict(os.environ if base_env is None else base_env)
    if extra_env:
        env.update(extra_env)

    current_path = _get_env_value(env, "PATH", case_insensitive=ci)
    fallback_dirs = (
        collect_static_path_dirs(env=env, home=home, platform=plat)
        if include_static_fallback
        else []
    )
    merged_path = merge_path_entries(
        None,
        current_path,
        fallback_dirs=fallback_dirs,
        pathsep=sep,
        case_insensitive=ci,
    )
    _set_path_env_value(env, merged_path, case_insensitive=ci)
    return env


def run_probe_command(
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    max_output_bytes: int = DEFAULT_MAX_PROBE_OUTPUT_BYTES,
    cwd: Path | str | None = None,
    offline_mise: bool = True,
    include_static_fallback: bool = True,
) -> ProbeCommandResult:
    """Run a read-only CLI probe with MISE_OFFLINE, bounded output, timeout, and PG kill."""
    proc_env = build_cli_subprocess_env(
        env,
        include_static_fallback=include_static_fallback,
    )
    if offline_mise:
        proc_env.setdefault("MISE_OFFLINE", "1")

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": proc_env,
        "cwd": str(cwd) if cwd is not None else None,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    proc: subprocess.Popen[bytes] | None = None
    timed_out = False
    out_collector: _BoundedStreamCollector | None = None
    err_collector: _BoundedStreamCollector | None = None
    out_thread: threading.Thread | None = None
    err_thread: threading.Thread | None = None

    try:
        proc = subprocess.Popen(list(command), **popen_kwargs)
        out_collector = _BoundedStreamCollector(proc.stdout, max_output_bytes)
        err_collector = _BoundedStreamCollector(proc.stderr, max_output_bytes)
        out_thread = threading.Thread(target=out_collector.run, daemon=True)
        err_thread = threading.Thread(target=err_collector.run, daemon=True)
        out_thread.start()
        err_thread.start()
        try:
            proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_process_tree(proc)
            with suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=2.0)
    except OSError as exc:
        return ProbeCommandResult(
            returncode=None,
            stdout="",
            stderr="",
            timed_out=False,
            truncated=False,
            error=str(exc),
        )
    finally:
        if proc is not None:
            kill_process_tree(proc)
            if proc.poll() is None:
                with suppress(subprocess.TimeoutExpired, OSError):
                    proc.wait(timeout=2.0)
        if out_thread is not None:
            out_thread.join(timeout=1.0)
        if err_thread is not None:
            err_thread.join(timeout=1.0)

    stdout_text = (
        out_collector.buffer.decode("utf-8", errors="replace") if out_collector is not None else ""
    )
    stderr_text = (
        err_collector.buffer.decode("utf-8", errors="replace") if err_collector is not None else ""
    )
    truncated = bool(
        (out_collector is not None and out_collector.truncated)
        or (err_collector is not None and err_collector.truncated)
    )
    return ProbeCommandResult(
        returncode=None if timed_out or proc is None else proc.returncode,
        stdout=stdout_text,
        stderr=stderr_text,
        timed_out=timed_out,
        truncated=truncated,
        error="probe timed out" if timed_out else None,
    )


def _resolve_posix_shell(env: Mapping[str, str], *, platform: str) -> str:
    explicit = env.get("SHELL", "").strip()
    if explicit:
        return explicit
    try:
        import pwd

        pw_shell = pwd.getpwuid(os.getuid()).pw_shell.strip()
        if pw_shell:
            return pw_shell
    except (ImportError, KeyError, AttributeError, OSError):
        pass
    return "/bin/zsh" if platform == "darwin" else "/bin/bash"


def _capture_posix_shell_env(
    env: Mapping[str, str],
    *,
    platform: str,
    timeout_seconds: float,
) -> dict[str, str]:
    shell = _resolve_posix_shell(env, platform=platform)
    shell_name = Path(shell).name.lower().removesuffix(".exe")
    script = build_shell_env_probe_script(shell)
    flag_sets: tuple[tuple[str, ...], ...] = (
        ("-l", "-c"),
    ) if shell_name in {"fish", "nu"} else (
        ("-ilc",),
        ("-lc",),
    )

    for flags in flag_sets:
        result = run_probe_command(
            [shell, *flags, script],
            env=env,
            timeout_seconds=timeout_seconds,
            offline_mise=True,
            include_static_fallback=False,
        )
        if result.timed_out or result.error is not None:
            continue
        parsed = parse_shell_env_markers(result.stdout)
        if parsed.get("PATH"):
            return parsed

    if platform == "darwin":
        launchctl = run_probe_command(
            ["/bin/launchctl", "getenv", "PATH"],
            env=env,
            timeout_seconds=DEFAULT_LAUNCHCTL_TIMEOUT_SECONDS,
            offline_mise=True,
            include_static_fallback=False,
        )
        if not launchctl.timed_out and launchctl.returncode == 0 and launchctl.stdout.strip():
            return {"PATH": launchctl.stdout.strip()}

    return {}


def _find_windows_powershell(env: Mapping[str, str]) -> str | None:
    for candidate in ("pwsh.exe", "pwsh", "powershell.exe", "powershell"):
        resolved = resolve_cli_binary(
            candidate,
            env=env,
            platform="win32",
            ttl_seconds=0.0,
        )
        if resolved:
            return resolved
    system_root = _get_env_value(env, "SystemRoot", case_insensitive=True).strip() or r"C:\Windows"
    fallback = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        if fallback.is_file():
            return str(fallback)
    except OSError:
        pass
    return None


def _capture_windows_path(
    env: Mapping[str, str],
    *,
    fallback_dirs: Sequence[str],
    timeout_seconds: float,
) -> str | None:
    ps = _find_windows_powershell(env)
    if not ps:
        return None

    no_profile_script = (
        "$p = @("
        "[Environment]::GetEnvironmentVariable('Path','Process'),"
        "[Environment]::GetEnvironmentVariable('Path','Machine'),"
        "[Environment]::GetEnvironmentVariable('Path','User')"
        ") | Where-Object { $_ }; "
        f"Write-Output ('{_MARKER_PREFIX}' + 'PATH_START__' + "
        f"($p -join ';') + '{_MARKER_PREFIX}' + 'PATH_END__')"
    )
    first = run_probe_command(
        [ps, "-NoProfile", "-NonInteractive", "-Command", no_profile_script],
        env=env,
        timeout_seconds=timeout_seconds,
        offline_mise=True,
        include_static_fallback=False,
    )
    captured = parse_shell_env_markers(first.stdout, ("PATH",)).get("PATH", "")

    current_path = _get_env_value(env, "PATH", case_insensitive=True)
    candidate_path = merge_path_entries(
        captured,
        current_path,
        fallback_dirs=fallback_dirs,
        pathsep=";",
        case_insensitive=True,
    )
    probe_env = dict(env)
    _set_path_env_value(probe_env, candidate_path, case_insensitive=True)
    if resolve_cli_binary("node", env=probe_env, platform="win32", ttl_seconds=0.0):
        return candidate_path

    profile_script = (
        f"Write-Output ('{_MARKER_PREFIX}' + 'PATH_START__' + "
        f"$env:PATH + '{_MARKER_PREFIX}' + 'PATH_END__')"
    )
    second = run_probe_command(
        [ps, "-NonInteractive", "-Command", profile_script],
        env=probe_env,
        timeout_seconds=timeout_seconds,
        offline_mise=True,
        include_static_fallback=False,
    )
    profile_path = parse_shell_env_markers(second.stdout, ("PATH",)).get("PATH", "")
    if profile_path:
        return merge_path_entries(
            profile_path,
            candidate_path,
            fallback_dirs=fallback_dirs,
            pathsep=";",
            case_insensitive=True,
        )
    return candidate_path or None


def fix_path(
    *,
    force: bool = False,
    env: MutableMapping[str, str] | None = None,
    platform: str | None = None,
    home: Path | None = None,
    timeout_seconds: float = DEFAULT_SHELL_TIMEOUT_SECONDS,
) -> str:
    """Repair PATH once from login shell / OS defaults plus static common directories."""
    global _FIX_PATH_DONE

    plat = platform or sys.platform
    ci = _is_windows(plat)
    sep = _path_sep(plat)
    is_global = env is None or env is os.environ
    target_env: MutableMapping[str, str] = os.environ if env is None else env

    with _FIX_PATH_LOCK:
        if is_global and _FIX_PATH_DONE and not force:
            return _get_env_value(target_env, "PATH", case_insensitive=ci)

        current_path = _get_env_value(target_env, "PATH", case_insensitive=ci)
        old_fnm = _get_env_value(
            target_env, "FNM_MULTISHELL_PATH", case_insensitive=ci
        ).strip()
        fallback_dirs = collect_static_path_dirs(env=target_env, home=home, platform=plat)

        login_path: str | None = None
        new_fnm = ""
        new_mise_diff = ""

        if _is_windows(plat):
            login_path = _capture_windows_path(
                target_env,
                fallback_dirs=fallback_dirs,
                timeout_seconds=timeout_seconds,
            )
        else:
            captured = _capture_posix_shell_env(
                target_env,
                platform=plat,
                timeout_seconds=timeout_seconds,
            )
            login_path = captured.get("PATH") or None
            new_fnm = captured.get("FNM_MULTISHELL_PATH", "").strip()
            new_mise_diff = captured.get("__MISE_DIFF", "").strip()

        merged = merge_path_entries(
            login_path,
            current_path,
            fallback_dirs=fallback_dirs,
            old_fnm_multishell_path=old_fnm or None,
            new_fnm_multishell_path=new_fnm or None,
            pathsep=sep,
            case_insensitive=ci,
        )
        _set_path_env_value(target_env, merged, case_insensitive=ci)
        if new_fnm:
            target_env["FNM_MULTISHELL_PATH"] = new_fnm
        if new_mise_diff:
            target_env["__MISE_DIFF"] = new_mise_diff

        if is_global:
            _FIX_PATH_DONE = True
        return merged


def reset_fix_path_state() -> None:
    """Reset the one-shot fix_path guard (intended for unit tests)."""
    global _FIX_PATH_DONE
    with _FIX_PATH_LOCK:
        _FIX_PATH_DONE = False


def clear_cli_binary_cache() -> None:
    """Clear the cached CLI executable resolution table (intended for unit tests)."""
    with _CLI_CACHE_LOCK:
        _CLI_BINARY_CACHE.clear()


def _is_path_like(raw: str, *, platform: str) -> bool:
    if "/" in raw or "\\" in raw or os.sep in raw:
        return True
    if os.path.altsep and os.path.altsep in raw:
        return True
    return bool(_is_windows(platform) and _WINDOWS_DRIVE_RE.match(raw))


def _windows_pathext_list(pathext: str) -> tuple[str, ...]:
    raw = pathext.strip() or _DEFAULT_WINDOWS_PATHEXT
    exts: list[str] = []
    for item in raw.split(";"):
        cleaned = item.strip()
        if not cleaned:
            continue
        if not cleaned.startswith("."):
            cleaned = f".{cleaned}"
        exts.append(cleaned)
    return tuple(exts)


def _is_executable_file(
    candidate: Path,
    *,
    platform: str,
    pathext: str = "",
    allow_non_executable_extensions: tuple[str, ...] = (),
) -> bool:
    try:
        if not candidate.is_file():
            return False
    except OSError:
        return False
    suffix = candidate.suffix.lower()
    if _is_windows(platform):
        allowed_exts = {ext.lower() for ext in _windows_pathext_list(pathext)} | set(
            allow_non_executable_extensions
        )
        return bool(suffix and suffix in allowed_exts)
    if suffix in allow_non_executable_extensions:
        return True
    return os.access(candidate, os.X_OK)


def _resolve_explicit_path(
    expanded: str,
    *,
    platform: str,
    pathext: str,
    allow_non_executable_extensions: tuple[str, ...],
) -> str | None:
    candidate = Path(expanded)
    if _is_windows(platform):
        exts = _windows_pathext_list(pathext)
        allowed_exts = {ext.lower() for ext in exts} | set(allow_non_executable_extensions)
        if candidate.suffix.lower() in allowed_exts and _is_executable_file(
            candidate,
            platform=platform,
            pathext=pathext,
            allow_non_executable_extensions=allow_non_executable_extensions,
        ):
            return str(candidate)
        for ext in exts:
            with_ext = Path(f"{expanded}{ext}")
            if _is_executable_file(
                with_ext,
                platform=platform,
                pathext=pathext,
                allow_non_executable_extensions=allow_non_executable_extensions,
            ):
                return str(with_ext)
        return None
    if _is_executable_file(
        candidate,
        platform=platform,
        allow_non_executable_extensions=allow_non_executable_extensions,
    ):
        return str(candidate)
    return None


def _search_path_for_executable(
    name: str,
    *,
    path_value: str,
    pathext: str,
    platform: str,
    allow_non_executable_extensions: tuple[str, ...],
) -> str | None:
    sep = _path_sep(platform)
    if not path_value:
        return None

    win = _is_windows(platform)
    exts = _windows_pathext_list(pathext) if win else ()
    allowed_exts = {ext.lower() for ext in exts} | set(allow_non_executable_extensions)
    lower_name = name.lower()
    has_allowed_ext = win and any(lower_name.endswith(ext) for ext in allowed_exts)

    for raw_dir in path_value.split(sep):
        directory = raw_dir.strip()
        if not directory:
            continue
        base_dir = Path(directory)
        if win:
            candidates = (
                [base_dir / name]
                if has_allowed_ext
                else [base_dir / f"{name}{ext}" for ext in exts]
            )
        else:
            candidates = [base_dir / name]
        for candidate in candidates:
            if _is_executable_file(
                candidate,
                platform=platform,
                pathext=pathext,
                allow_non_executable_extensions=allow_non_executable_extensions,
            ):
                return str(candidate)
    return None


def resolve_cli_binary(
    default_name: str,
    *,
    binary: str | None = None,
    env_vars: str | Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    allow_non_executable_extensions: Sequence[str] = (),
    ttl_seconds: float = CLI_CACHE_TTL_SECONDS,
) -> str | None:
    """Resolve an external CLI binary via explicit override, OLYMPUS_*_BIN, or PATH.

    Bare-name PATH lookups are cached for ``ttl_seconds`` (default 30s, max 512 entries)
    keyed by ``(platform, PATH, PATHEXT, name)``. Explicit path overrides expand ``~``
    and validate directly against disk.
    """
    plat = platform or sys.platform
    ci = _is_windows(plat)
    effective_env = os.environ if env is None else env
    allow_exts = tuple(ext.lower() for ext in allow_non_executable_extensions)

    requested = (binary or "").strip()
    if not requested:
        var_names = (env_vars,) if isinstance(env_vars, str) else tuple(env_vars)
        for var in var_names:
            val = _get_env_value(effective_env, var, case_insensitive=ci).strip()
            if val:
                requested = val
                break
    if not requested:
        requested = default_name.strip()
    if not requested:
        return None

    expanded = _expand_tilde(requested, effective_env, platform=plat)
    pathext = _get_env_value(effective_env, "PATHEXT", case_insensitive=True) if ci else ""

    if _is_path_like(expanded, platform=plat):
        return _resolve_explicit_path(
            expanded,
            platform=plat,
            pathext=pathext,
            allow_non_executable_extensions=allow_exts,
        )

    path_value = _get_env_value(effective_env, "PATH", case_insensitive=ci)
    cache_key = (plat, path_value, pathext, expanded, allow_exts)
    now = time.monotonic()

    if ttl_seconds > 0:
        with _CLI_CACHE_LOCK:
            cached = _CLI_BINARY_CACHE.get(cache_key)
            if cached is not None and (now - cached[0]) < ttl_seconds:
                _CLI_BINARY_CACHE.move_to_end(cache_key)
                return cached[1]

    resolved = _search_path_for_executable(
        expanded,
        path_value=path_value,
        pathext=pathext,
        platform=plat,
        allow_non_executable_extensions=allow_exts,
    )

    if ttl_seconds > 0:
        with _CLI_CACHE_LOCK:
            _CLI_BINARY_CACHE[cache_key] = (now, resolved)
            _CLI_BINARY_CACHE.move_to_end(cache_key)
            while len(_CLI_BINARY_CACHE) > CLI_CACHE_MAX_ENTRIES:
                _CLI_BINARY_CACHE.popitem(last=False)

    return resolved


def resolve_fallback_driver_env(
    env: Mapping[str, str] | None = None,
) -> tuple[str | None, str | None]:
    """Read optional ``OLYMPUS_FALLBACK_DRIVER`` / ``OLYMPUS_FALLBACK_MODEL`` settings.

    Returns ``(None, None)`` when unconfigured so general users incur zero side effects.
    Accepts ``driver@model`` shorthand in ``OLYMPUS_FALLBACK_DRIVER`` when
    ``OLYMPUS_FALLBACK_MODEL`` is unset.
    """
    effective_env = os.environ if env is None else env
    raw_driver = str(effective_env.get("OLYMPUS_FALLBACK_DRIVER", "") or "").strip()
    raw_model = str(effective_env.get("OLYMPUS_FALLBACK_MODEL", "") or "").strip()
    if not raw_driver:
        if raw_model:
            raise ValueError(
                "OLYMPUS_FALLBACK_MODEL requires OLYMPUS_FALLBACK_DRIVER to be set"
            )
        return None, None
    driver_part, sep, inline_model = raw_driver.partition("@")
    cleaned_driver = driver_part.strip().lower()
    if not cleaned_driver:
        raise ValueError(f"Invalid OLYMPUS_FALLBACK_DRIVER value: {raw_driver!r}")
    inline_cleaned = inline_model.strip()
    if sep and not inline_cleaned:
        raise ValueError(f"Missing model override in OLYMPUS_FALLBACK_DRIVER: {raw_driver!r}")
    effective_model = raw_model or inline_cleaned or None
    return cleaned_driver, effective_model


__all__ = [
    "CLI_CACHE_MAX_ENTRIES",
    "CLI_CACHE_TTL_SECONDS",
    "DEFAULT_LAUNCHCTL_TIMEOUT_SECONDS",
    "DEFAULT_MAX_PROBE_OUTPUT_BYTES",
    "DEFAULT_PROBE_TIMEOUT_SECONDS",
    "DEFAULT_SHELL_TIMEOUT_SECONDS",
    "ProbeCommandResult",
    "build_cli_subprocess_env",
    "build_shell_env_probe_script",
    "clear_cli_binary_cache",
    "collect_static_path_dirs",
    "fix_path",
    "kill_process_tree",
    "merge_path_entries",
    "parse_shell_env_markers",
    "reset_fix_path_state",
    "resolve_cli_binary",
    "resolve_fallback_driver_env",
    "run_probe_command",
]

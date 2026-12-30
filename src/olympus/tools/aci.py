"""Poka-Yoke filesystem & sandbox command tools with write_scope and output caps."""

from __future__ import annotations

import fnmatch
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

from olympus.providers.base import ToolSpec

IGNORED_DIR_NAMES = frozenset(
    {".git", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".olympus"}
)

SANDBOX_TMP_ENV_VARS = ("TMPDIR", "TEMP", "TMP", "SQLITE_TMPDIR")

_GLOB_CHARS = ("*", "?", "[")
_UNTRUSTED_BIN_PREFIXES: tuple[Path, ...] = (Path("/tmp"), Path("/var/tmp"))
_STANDARD_SYSTEM_BINS: tuple[Path, ...] = (
    Path("/usr/local/bin"),
    Path("/usr/bin"),
    Path("/bin"),
    Path("/opt/homebrew/bin"),
)


def remap_sandbox_pythonpath(
    existing_pythonpath: str,
    workspace_root: Path | str,
    host_root: Path | str | None = None,
) -> str:
    """Build a sandbox-bound PYTHONPATH, remapping host_root entries into workspace_root."""
    ws = Path(workspace_root).resolve()
    host = Path(host_root).resolve() if host_root is not None else None
    python_roots: list[str] = []
    src_dir = ws / "src"
    if src_dir.is_dir():
        python_roots.append(str(src_dir))
    python_roots.append(str(ws))
    if existing_pythonpath:
        for raw_entry in existing_pythonpath.split(os.pathsep):
            entry = raw_entry.strip()
            if not entry:
                continue
            mapped = entry
            if host is not None and host != ws:
                entry_path = Path(entry)
                if entry_path.is_absolute():
                    resolved_entry = entry_path.resolve(strict=False)
                    if resolved_entry == host:
                        mapped = str(ws)
                    elif resolved_entry.is_relative_to(host):
                        mapped = str(ws / resolved_entry.relative_to(host))
            if mapped and mapped not in python_roots:
                python_roots.append(mapped)
    return os.pathsep.join(python_roots)


def _has_world_writable_ancestor(
    path: Path,
    *,
    stop_at: frozenset[Path] = frozenset(),
) -> bool:
    """Return True if path or any existing ancestor (above ``stop_at``) is world-writable (o+w)."""
    current = path
    while True:
        if current in stop_at:
            return False
        try:
            mode = current.stat().st_mode
        except OSError:
            return True
        if mode & stat.S_IWOTH:
            return True
        if current.parent == current:
            return False
        current = current.parent


def _temp_root_set() -> frozenset[Path]:
    raw_roots = (*_UNTRUSTED_BIN_PREFIXES, Path(tempfile.gettempdir()))
    return frozenset({*raw_roots, *(p.resolve(strict=False) for p in raw_roots)})


def _has_untrusted_ancestor_lstat(
    path: Path,
    *,
    stop_at: frozenset[Path] = frozenset(),
    forbid_symlinks: bool = False,
    allowed_uids: frozenset[int] | None = None,
) -> bool:
    """Walk lexical ancestors with ``lstat`` and reject symlinks, o+w dirs, or foreign UIDs."""
    cur = path
    while cur not in stop_at:
        try:
            st = cur.lstat()
        except OSError:
            return True
        if forbid_symlinks and stat.S_ISLNK(st.st_mode):
            return True
        if not stat.S_ISLNK(st.st_mode) and (st.st_mode & stat.S_IWOTH):
            return True
        if allowed_uids is not None and st.st_uid not in allowed_uids:
            return True
        if cur.parent == cur:
            break
        cur = cur.parent
    return False


def trusted_sys_venv_bin_dirs(
    *,
    host_root: Path | None = None,
    sandbox_root: Path | None = None,
    allow_under_tmp: bool = False,
) -> tuple[Path, ...]:
    """Return Olympus's own runtime virtualenv bin dir(s) when verified safe.

    When ``allow_under_tmp=True``, permits the running process's own virtualenv ``bin``
    directory even if the checkout lives under a system temp root (e.g. ``/tmp/blindrun/.venv``),
    provided every ancestor below the temp root (both lexical and resolved) is a non-symlink
    directory owned by the current user (or root) with no world-writable bits, sibling
    ``pyvenv.cfg`` is a regular non-world-writable file owned by the current user (or root),
    and the directory lies strictly outside ``host_root`` and ``sandbox_root``.
    """
    if not sys.executable:
        return ()
    sys_exe = Path(sys.executable)
    standard_set = set(_STANDARD_SYSTEM_BINS) | {
        d.resolve(strict=False) for d in _STANDARD_SYSTEM_BINS
    }
    workspace_blocked: list[Path] = []
    if host_root is not None:
        workspace_blocked.append(host_root.resolve())
    if sandbox_root is not None:
        workspace_blocked.append(sandbox_root.resolve())
    tmp_roots = _temp_root_set()
    allowed_uids = frozenset({os.getuid(), 0}) if hasattr(os, "getuid") else None

    verified: list[Path] = []
    for cand in (sys_exe.parent, sys_exe.resolve(strict=False).parent):
        if not cand.is_absolute() or cand in standard_set or cand in verified:
            continue
        resolved = cand.resolve(strict=False)
        if any(
            cand == bad
            or cand.is_relative_to(bad)
            or resolved == bad
            or resolved.is_relative_to(bad)
            for bad in workspace_blocked
        ):
            continue
        in_tmp = any(
            cand == t or cand.is_relative_to(t) or resolved == t or resolved.is_relative_to(t)
            for t in tmp_roots
        )
        if not in_tmp:
            if (cand.exists() and _has_world_writable_ancestor(cand)) or (
                resolved.exists() and _has_world_writable_ancestor(resolved)
            ):
                continue
            verified.append(cand)
            continue
        if not allow_under_tmp:
            continue
        if cand in tmp_roots or resolved in tmp_roots:
            continue
        if not cand.is_dir() or not resolved.is_dir():
            continue
        if _has_untrusted_ancestor_lstat(
            cand,
            stop_at=tmp_roots,
            forbid_symlinks=True,
            allowed_uids=allowed_uids,
        ):
            continue
        resolved_stop = (
            tmp_roots
            if any(resolved == t or resolved.is_relative_to(t) for t in tmp_roots)
            else frozenset()
        )
        if _has_untrusted_ancestor_lstat(
            resolved,
            stop_at=resolved_stop,
            forbid_symlinks=bool(resolved_stop),
            allowed_uids=allowed_uids,
        ):
            continue
        pyvenv_cfg = cand.parent / "pyvenv.cfg"
        try:
            cfg_st = pyvenv_cfg.lstat()
        except OSError:
            continue
        if (
            stat.S_ISLNK(cfg_st.st_mode)
            or not stat.S_ISREG(cfg_st.st_mode)
            or (cfg_st.st_mode & stat.S_IWOTH)
            or (allowed_uids is not None and cfg_st.st_uid not in allowed_uids)
        ):
            continue
        verified.append(cand)
    return tuple(verified)


def trusted_system_bin_dirs(
    *,
    host_root: Path | None = None,
    sandbox_root: Path | None = None,
    extra_untrusted: Sequence[Path] = (),
    include_sys_executable: bool = True,
    allow_tmp_sys_venv: bool = False,
) -> list[Path]:
    """Return ordered trusted executable directories, prioritizing target env over Olympus's venv.

    Excludes host workspace, sandbox, temp directories, relative paths, and world-writable dirs.
    Olympus's own virtualenv (``sys.executable.parent`` when not a standard system bin) is placed
    LAST so bare ``python`` resolves to the target repository/container interpreter rather than
    Olympus's runtime venv, while explicit ``sys.executable`` paths remain trusted.
    """
    untrusted: list[Path] = [
        *_UNTRUSTED_BIN_PREFIXES,
        Path(tempfile.gettempdir()).resolve(),
        *(p.resolve() for p in extra_untrusted),
    ]
    if host_root is not None:
        untrusted.append(host_root.resolve())
    if sandbox_root is not None:
        untrusted.append(sandbox_root.resolve())

    def _is_blocked(raw_dir: Path, resolved_dir: Path) -> bool:
        return any(
            raw_dir == bad
            or raw_dir.is_relative_to(bad)
            or resolved_dir == bad
            or resolved_dir.is_relative_to(bad)
            for bad in untrusted
        )

    home = Path.home()
    managed_toolchain_roots: tuple[Path, ...] = (
        Path("/usr"),
        Path("/opt"),
        Path("/nix"),
        Path("/srv"),
        Path("/conda"),
        Path("/pyenv"),
        home / ".local" / "bin",
        home / ".cargo" / "bin",
        home / ".pyenv",
        home / ".virtualenvs",
        home / ".conda",
        home / "miniconda3",
        home / "anaconda3",
        home / "miniforge3",
        home / "mambaforge",
        home / ".nvm",
        home / ".fnm",
        home / ".volta",
        home / ".nodenv",
        home / ".asdf",
        home / ".mise",
        home / ".bun",
        home / ".local" / "share" / "fnm",
        home / ".local" / "share" / "mise",
        home / ".local" / "share" / "pnpm",
        home / ".local" / "share" / "volta",
    )

    sys_exe = Path(sys.executable)
    standard_set = set(_STANDARD_SYSTEM_BINS) | {
        d.resolve(strict=False) for d in _STANDARD_SYSTEM_BINS
    }
    sys_venv_dirs: list[Path] = []
    if include_sys_executable:
        for cand in (sys_exe.parent, sys_exe.resolve().parent):
            if cand.is_absolute() and cand not in standard_set and cand not in sys_venv_dirs:
                sys_venv_dirs.append(cand)
    sys_venv_set = set(sys_venv_dirs) | {d.resolve(strict=False) for d in sys_venv_dirs}

    seen: set[Path] = set()
    trusted: list[Path] = []

    def _try_add(
        raw_dir: Path,
        *,
        require_existing: bool = True,
        check_world_writable: bool = True,
    ) -> None:
        if not raw_dir.is_absolute():
            return
        resolved_dir = raw_dir.resolve(strict=False)
        if _is_blocked(raw_dir, resolved_dir):
            return
        if require_existing and not resolved_dir.is_dir():
            return
        if check_world_writable:
            if raw_dir.exists() and _has_world_writable_ancestor(raw_dir):
                return
            if resolved_dir.is_dir() and _has_world_writable_ancestor(resolved_dir):
                return
        if raw_dir not in seen:
            seen.add(raw_dir)
            trusted.append(raw_dir)

    # 1. Target env PATH entries under managed toolchain roots (excluding Olympus venv).
    for raw_entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = raw_entry.strip()
        if not entry:
            continue
        raw_dir = Path(entry)
        if not raw_dir.is_absolute():
            continue
        resolved_dir = raw_dir.resolve(strict=False)
        if raw_dir in sys_venv_set or resolved_dir in sys_venv_set:
            continue
        # Match against literal managed roots (never resolving symlinks on managed roots) so a
        # symlink at e.g. ~/.local/bin -> /tmp/attacker cannot expand the trust boundary.
        in_managed_root = any(
            resolved_dir == root or resolved_dir.is_relative_to(root)
            for root in managed_toolchain_roots
        )
        if in_managed_root:
            is_std_bin = raw_dir in _STANDARD_SYSTEM_BINS and resolved_dir in standard_set
            _try_add(raw_dir, require_existing=True, check_world_writable=not is_std_bin)

    # 2. Standard system and user toolchain directories.
    for std_dir in _STANDARD_SYSTEM_BINS:
        resolved_std = std_dir.resolve(strict=False)
        _try_add(
            std_dir,
            require_existing=False,
            check_world_writable=resolved_std not in standard_set,
        )
    for user_dir in (home / ".local" / "bin", home / ".cargo" / "bin"):
        _try_add(user_dir, require_existing=False, check_world_writable=True)

    # 3. Lowest-priority fallback: Olympus's own runtime venv (keeps explicit sys.executable valid).
    verified_tmp_venvs = (
        set(
            trusted_sys_venv_bin_dirs(
                host_root=host_root,
                sandbox_root=sandbox_root,
                allow_under_tmp=True,
            )
        )
        if include_sys_executable and allow_tmp_sys_venv
        else set()
    )
    tmp_roots = _temp_root_set()
    extra_non_tmp = [
        p.resolve(strict=False)
        for p in extra_untrusted
        if p not in tmp_roots and p.resolve(strict=False) not in tmp_roots
    ]
    for venv_dir in sys_venv_dirs:
        if venv_dir in verified_tmp_venvs:
            resolved_venv = venv_dir.resolve(strict=False)
            if not any(
                venv_dir == bad
                or venv_dir.is_relative_to(bad)
                or resolved_venv == bad
                or resolved_venv.is_relative_to(bad)
                for bad in extra_non_tmp
            ):
                if venv_dir not in seen:
                    seen.add(venv_dir)
                    trusted.append(venv_dir)
                continue
        _try_add(venv_dir, require_existing=False, check_world_writable=False)

    return trusted


def toolchain_env_overrides(
    trusted_dirs: Sequence[Path],
    *,
    cache_root: Path,
) -> dict[str, str]:
    """Return read-only toolchain root env vars needed by shim managers when HOME is isolated.

    Injects only specific verified toolchain manager roots (never ``$HOME`` itself or broad/
    untrusted prefixes) when ``trusted_dirs`` already contains an entry lexically inside that root.
    """
    home = Path.home()
    home_res = home.resolve(strict=False)
    tmp_root = Path(tempfile.gettempdir())
    tmp_root_res = tmp_root.resolve(strict=False)
    untrusted_prefixes: tuple[Path, ...] = (
        *_UNTRUSTED_BIN_PREFIXES,
        *(p.resolve(strict=False) for p in _UNTRUSTED_BIN_PREFIXES),
        tmp_root,
        tmp_root_res,
    )
    broad_prefixes: set[Path] = {
        Path("/"),
        Path("/usr"),
        Path("/usr/local"),
        Path("/bin"),
        Path("/sbin"),
        Path("/lib"),
        Path("/etc"),
        Path("/var"),
        Path("/opt"),
        Path("/srv"),
        Path("/nix"),
        Path("/home"),
        Path("/Users"),
        Path("/root"),
        home,
        home_res,
        home / ".local",
        home_res / ".local",
        home / ".local" / "share",
        home_res / ".local" / "share",
        home / ".local" / "bin",
        home_res / ".local" / "bin",
        home / ".cargo",
        home_res / ".cargo",
    }
    broad_prefixes |= {p.resolve(strict=False) for p in list(broad_prefixes)}
    sensitive_home_roots: tuple[Path, ...] = tuple(
        h / name
        for h in (home, home_res)
        for name in (".ssh", ".aws", ".gnupg", ".olympus", ".config")
    )
    allowed_symlink_parents: tuple[Path, ...] = (
        home,
        home_res,
        Path("/opt"),
        Path("/srv"),
        Path("/nix"),
    )

    def _is_forbidden_root(path: Path) -> bool:
        if not path.is_absolute():
            return True
        if path in broad_prefixes:
            return True
        if len(path.parts) == 3 and path.parts[1] in {"home", "Users"}:
            return True
        if any(path == bad or path.is_relative_to(bad) for bad in untrusted_prefixes):
            return True
        return any(path == bad or path.is_relative_to(bad) for bad in sensitive_home_roots)

    def _safe_managed_root(root: Path) -> Path | None:
        root_res = root.resolve(strict=False)
        if _is_forbidden_root(root) or _is_forbidden_root(root_res):
            return None
        if root.is_symlink() and not any(
            root_res != parent and root_res.is_relative_to(parent)
            for parent in allowed_symlink_parents
        ):
            return None
        if root.exists() and _has_world_writable_ancestor(root):
            return None
        if root_res.exists() and _has_world_writable_ancestor(root_res):
            return None
        return root_res if root_res.exists() else root

    def _matching_root(candidates: Sequence[Path]) -> Path | None:
        for root in candidates:
            safe_root = _safe_managed_root(root)
            if safe_root is None:
                continue
            for raw_dir in trusted_dirs:
                if raw_dir != root and not raw_dir.is_relative_to(root):
                    continue
                res_dir = raw_dir.resolve(strict=False)
                if _is_forbidden_root(res_dir):
                    continue
                if res_dir == safe_root or res_dir.is_relative_to(safe_root):
                    return safe_root
        return None

    overrides: dict[str, str] = {}
    volta_root = _matching_root(
        (
            home / ".volta",
            home_res / ".volta",
            home / ".local" / "share" / "volta",
            home_res / ".local" / "share" / "volta",
        )
    )
    if volta_root is not None:
        overrides["VOLTA_HOME"] = str(volta_root)

    asdf_root = _matching_root((home / ".asdf", home_res / ".asdf"))
    if asdf_root is not None:
        overrides["ASDF_DIR"] = str(asdf_root)
        overrides["ASDF_DATA_DIR"] = str(asdf_root)

    nodenv_root = _matching_root((home / ".nodenv", home_res / ".nodenv"))
    if nodenv_root is not None:
        overrides["NODENV_ROOT"] = str(nodenv_root)

    mise_root = _matching_root(
        (
            home / ".local" / "share" / "mise",
            home_res / ".local" / "share" / "mise",
            home / ".mise",
            home_res / ".mise",
        )
    )
    if mise_root is not None:
        overrides["MISE_DATA_DIR"] = str(mise_root)
        overrides["MISE_CACHE_DIR"] = str(cache_root / "mise_cache")

    return overrides


def sandbox_tmp_path(
    workspace_root: Path | str,
    host_root: Path | str | None = None,
) -> Path:
    """Return the per-sandbox temp directory, kept outside the sandbox git worktree."""
    ws = Path(workspace_root).resolve()
    if host_root is not None:
        host = Path(host_root).resolve()
        if ws != host and not ws.is_relative_to(host):
            return ws.parent / ".sandbox_tmp" / ws.name
    else:
        parent = ws.parent
        if parent.name == "sandboxes" and parent.parent.name == ".olympus":
            host = parent.parent.parent
        else:
            host = next((c for c in (ws, *ws.parents) if (c / ".git").is_dir()), ws)
    return host / ".olympus" / "sandbox_tmp" / ws.name


def build_sandbox_env(
    workspace_root: Path | str,
    host_root: Path | str | None = None,
    *,
    tmp_dir: Path | str | None = None,
    strip_olympus_home: bool = False,
) -> dict[str, str]:
    """Build an isolated subprocess environment bound to sandbox paths and target .venv."""
    ws = Path(workspace_root).resolve()
    host = Path(host_root).resolve() if host_root is not None else None
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("PYTHONHOME", None)
    if strip_olympus_home:
        env.pop("OLYMPUS_HOME", None)

    venv_candidates = [ws / ".venv"]
    if host is not None and host != ws:
        venv_candidates.append(host / ".venv")
    current_prefix = Path(sys.executable).resolve().parent.parent
    if (
        (current_prefix / "pyvenv.cfg").exists()
        and (current_prefix / "bin" / "pytest").exists()
        and current_prefix not in venv_candidates
    ):
        venv_candidates.append(current_prefix)
    for venv_dir in venv_candidates:
        bin_dir = venv_dir / "bin"
        if bin_dir.is_dir():
            env["VIRTUAL_ENV"] = str(venv_dir)
            existing_path = env.get("PATH", "")
            env["PATH"] = f"{bin_dir}{os.pathsep}{existing_path}" if existing_path else str(bin_dir)
            break

    env["PYTHONPATH"] = remap_sandbox_pythonpath(
        env.get("PYTHONPATH", ""),
        ws,
        host_root=host,
    )
    resolved_tmp = Path(tmp_dir).resolve() if tmp_dir is not None else sandbox_tmp_path(ws, host)
    resolved_tmp.mkdir(parents=True, exist_ok=True)
    for name in SANDBOX_TMP_ENV_VARS:
        env[name] = str(resolved_tmp)
    return env


def truncate_output(text: str, *, max_chars: int, hint: str) -> str:
    """Truncate oversized tool output while giving an actionable recovery hint."""
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    omitted = len(text) - max_chars
    return f"{head}\n\n[TRUNCATED: {omitted} chars omitted. {hint}]"


@dataclass(frozen=True)
class RegisteredTool:
    spec: ToolSpec
    handler: Callable[[dict[str, Any]], str]


@dataclass
class WorkspacePolicy:
    """Canonical authorization policy shared by tool handlers and pre-tool hooks."""

    workspace_root: Path | None = None
    allowed_write_scope: Sequence[str] | None = None
    forbidden_write_scope: Sequence[str] = ()
    read_only: bool = False

    READ_ONLY_TOOLS: ClassVar[frozenset[str]] = frozenset(
        {"read_file", "glob_files", "grep_files"}
    )
    WRITE_TOOLS: ClassVar[frozenset[str]] = frozenset({"write_file", "edit_file"})

    def __post_init__(self) -> None:
        if self.workspace_root is not None:
            self.workspace_root = Path(self.workspace_root).expanduser().resolve()
        if self.allowed_write_scope is not None:
            self.allowed_write_scope = tuple(self.allowed_write_scope)
        self.forbidden_write_scope = tuple(self.forbidden_write_scope)

    @staticmethod
    def _strip_dot_prefix(text: str) -> str:
        while text.startswith("./"):
            text = text[2:]
        return text

    def _relative_target(self, raw_path: Any) -> str:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("Write tools require a non-empty 'path' argument.")
        # Preserve the caller's exact path characters (only separators are normalized):
        # a trailing space names a different file and must not be silently trimmed.
        text = self._strip_dot_prefix(raw_path.replace("\\", "/"))
        candidate = Path(raw_path)
        if self.workspace_root is None:
            if candidate.is_absolute():
                raise ValueError(
                    f"Absolute path '{raw_path}' cannot be validated without a workspace_root."
                )
            pure = PurePosixPath(text or ".")
            if ".." in pure.parts:
                raise ValueError(f"Path '{raw_path}' must not contain '..' traversal.")
            return pure.as_posix()
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            pure = PurePosixPath(text or ".")
            if ".." in pure.parts:
                raise ValueError(f"Path '{raw_path}' must not contain '..' traversal.")
            resolved = (self.workspace_root / pure).resolve()
        try:
            return resolved.relative_to(self.workspace_root).as_posix()
        except ValueError as exc:
            raise ValueError(
                f"Path '{resolved}' escapes workspace root '{self.workspace_root}'."
            ) from exc

    def _scope_pattern(self, raw: str) -> str | None:
        if not raw or not raw.strip():
            return None
        pattern = self._strip_dot_prefix(raw.replace("\\", "/"))
        if not pattern:
            return None
        if pattern.startswith("/"):
            if self.workspace_root is None:
                return None
            try:
                pattern = Path(pattern).resolve().relative_to(self.workspace_root).as_posix()
            except ValueError:
                return None
        if ".." in PurePosixPath(pattern.rstrip("/") or ".").parts:
            return None
        return pattern

    def _scope_matches(self, rel: str, raw_pattern: str) -> bool:
        """Exact glob match or symmetric ancestor/descendant match for forbidden scopes."""
        pattern = self._scope_pattern(raw_pattern)
        if pattern is None:
            return False
        norm_rel = self._strip_dot_prefix(rel).lstrip("/")
        if any(char in pattern for char in _GLOB_CHARS):
            return fnmatch.fnmatch(norm_rel, pattern)
        norm_pat = pattern.rstrip("/")
        if norm_pat in ("", "."):
            return True
        return (
            norm_rel == norm_pat
            or norm_rel.startswith(f"{norm_pat}/")
            or norm_pat.startswith(f"{norm_rel}/")
        )

    def _scope_contains(self, rel: str, raw_pattern: str) -> bool:
        """True when ``rel`` sits at or below an authorized scope; never grants ancestors."""
        pattern = self._scope_pattern(raw_pattern)
        if pattern is None:
            return False
        if any(char in pattern for char in _GLOB_CHARS):
            return fnmatch.fnmatch(rel, pattern)
        norm_rel = self._strip_dot_prefix(rel).lstrip("/")
        norm_pattern = pattern.rstrip("/")
        if norm_pattern in ("", "."):
            return True
        return norm_rel == norm_pattern or norm_rel.startswith(f"{norm_pattern}/")

    def forbidden_match(self, rel: str) -> str | None:
        """Return the forbidden pattern matching ``rel``, or None when the path is allowed."""
        for pattern in self.forbidden_write_scope:
            if self._scope_contains(rel, pattern) or self._scope_matches(rel, pattern):
                return pattern
        return None

    def allows_relative_path(self, rel: str) -> bool:
        """Return True when a repo-relative path is inside the allowed write scope."""
        if self.allowed_write_scope is None:
            return True
        raw = str(rel) if os.sep == "/" else str(rel).replace(os.sep, "/")
        norm_rel = self._strip_dot_prefix(raw).lstrip("/")
        return any(self._scope_contains(norm_rel, pattern) for pattern in self.allowed_write_scope)

    def authorize_tool(self, tool_name: str, arguments: Mapping[str, Any]) -> tuple[bool, str]:
        if tool_name in self.READ_ONLY_TOOLS:
            return True, ""
        if self.read_only:
            return False, f"Toolkit is read-only; {tool_name} is disabled."
        if self.allowed_write_scope is not None and len(self.allowed_write_scope) == 0:
            return False, "No write_scope authorized for this worker."
        if tool_name == "run_bash":
            return True, ""
        if tool_name not in self.WRITE_TOOLS:
            return False, f"Tool '{tool_name}' is not authorized for this worker."

        raw_path = arguments.get("path") or arguments.get("file_path") or ""
        try:
            rel = self._relative_target(raw_path)
        except ValueError as exc:
            return False, str(exc)
        if self.forbidden_match(rel) is not None:
            return (
                False,
                f"Target path '{rel}' is a read-only shared contract path "
                f"({list(self.forbidden_write_scope)}): only contract tasks may modify it.",
            )
        if self.allowed_write_scope is None or any(
            self._scope_contains(rel, pattern) for pattern in self.allowed_write_scope
        ):
            return True, ""
        return (
            False,
            f"Target path '{rel}' is outside authorized write_scope: "
            f"{list(self.allowed_write_scope)}",
        )

    def assert_write_allowed(self, resolved_path: Path) -> None:
        if self.read_only:
            raise PermissionError("Toolkit is read-only; write operations are disabled.")
        resolved = resolved_path.resolve()
        if self.workspace_root is None:
            rel = resolved.as_posix()
        else:
            try:
                rel = resolved.relative_to(self.workspace_root).as_posix()
            except ValueError as exc:
                raise PermissionError(
                    f"Path '{resolved}' escapes workspace root '{self.workspace_root}'."
                ) from exc
        if self.forbidden_match(rel) is not None:
            raise PermissionError(
                f"Target path '{rel}' is a read-only shared contract path "
                f"({list(self.forbidden_write_scope)}): only contract tasks may modify it."
            )
        if self.allowed_write_scope is None:
            return
        if any(self._scope_contains(rel, pattern) for pattern in self.allowed_write_scope):
            return
        allowed_str = ", ".join(self.allowed_write_scope)
        raise PermissionError(f"Write to '{rel}' is outside allowed write_scope [{allowed_str}].")

    def as_pre_tool_hook(self) -> Callable[[str, dict[str, Any]], tuple[bool, str]]:
        def hook(tool_name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
            return self.authorize_tool(tool_name, arguments)

        return hook


class WorkspaceToolkit:
    """Workspace-scoped Poka-Yoke toolset enforcing absolute paths and write_scope."""

    def __init__(
        self,
        workspace_root: Path | str,
        *,
        allowed_write_scope: Sequence[str] | None = None,
        forbidden_write_scope: Sequence[str] = (),
        read_only: bool = False,
        max_output_chars: int = 12_000,
        env_root: Path | str | None = None,
        env_builder: Callable[[Path, Path], dict[str, str]] | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.env_root = Path(env_root).resolve() if env_root is not None else self.workspace_root
        self.policy = WorkspacePolicy(
            workspace_root=self.workspace_root,
            allowed_write_scope=allowed_write_scope,
            forbidden_write_scope=forbidden_write_scope,
            read_only=read_only,
        )
        self.max_output_chars = max_output_chars
        self._env_builder = env_builder or build_sandbox_env
        self._tools = self._build_tools()

    def as_pre_tool_hook(self) -> Callable[[str, dict[str, Any]], tuple[bool, str]]:
        return self.policy.as_pre_tool_hook()

    def tool_specs(self) -> list[ToolSpec]:
        return [self._tools[name].spec for name in sorted(self._tools)]

    def execute(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self._tools.get(name)
        if tool is None:
            available = ", ".join(sorted(self._tools))
            return f"Error: unknown tool '{name}'. Available tools: {available}"
        try:
            return tool.handler(arguments)
        except Exception as exc:  # noqa: BLE001 - return actionable error text to model
            return f"Error executing {name}: {exc}"

    def _resolve_abs_path(self, raw_path: Any) -> Path:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError(
                f"path must be a non-empty absolute path inside '{self.workspace_root}'"
            )
        p = Path(raw_path)
        if not p.is_absolute():
            raise ValueError(
                f"Relative path '{raw_path}' is not allowed. "
                f"Pass an absolute path starting with '{self.workspace_root}/'."
            )
        resolved = p.resolve()
        try:
            resolved.relative_to(self.workspace_root)
        except ValueError as exc:
            raise ValueError(
                f"Path '{resolved}' escapes workspace root '{self.workspace_root}'."
            ) from exc
        return resolved

    def _iter_workspace_files(self, base: Path) -> list[Path]:
        if base.is_file():
            return [base]
        files: list[Path] = []
        for root, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIR_NAMES)
            for fname in sorted(names):
                candidate = Path(root) / fname
                try:
                    resolved = candidate.resolve()
                except OSError:
                    continue
                # Skip symlinks (or junctions) whose target escapes the workspace.
                if not resolved.is_relative_to(self.workspace_root):
                    continue
                files.append(candidate)
        return files

    def list_relative_files(self, *, max_files: int = 40) -> tuple[list[str], int]:
        """Return up to ``max_files`` sorted repo-relative paths and total file count."""
        all_files = self._iter_workspace_files(self.workspace_root)
        rels = [p.resolve().relative_to(self.workspace_root).as_posix() for p in all_files]
        return rels[: max(0, max_files)], len(rels)

    def _read_file(self, args: dict[str, Any]) -> str:
        target = self._resolve_abs_path(args.get("path"))
        if not target.is_file():
            raise FileNotFoundError(
                f"File not found: '{target}'. Use glob_files under '{self.workspace_root}'."
            )
        start = int(args.get("start_line", 1))
        end = int(args.get("end_line", start + 199))
        if start < 1 or end < start:
            raise ValueError("Require 1 <= start_line <= end_line.")
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(lines)
        sliced = lines[start - 1 : end]
        numbered = [f"{idx}: {line}" for idx, line in enumerate(sliced, start=start)]
        header = f"# {target} (lines {start}-{min(end, total)} of {total})\n"
        body = header + "\n".join(numbered)
        return truncate_output(
            body,
            max_chars=self.max_output_chars,
            hint=(
                f"Call read_file with a smaller range, e.g. "
                f"start_line={start}, end_line={start + 80}."
            ),
        )

    def _glob_files(self, args: dict[str, Any]) -> str:
        pattern = str(args.get("pattern") or "").strip()
        if not pattern:
            raise ValueError("pattern must be non-empty, e.g. '**/*.py'")
        base = (
            self._resolve_abs_path(args["path"])
            if args.get("path") is not None
            else self.workspace_root
        )
        if not base.exists():
            raise FileNotFoundError(f"Search base does not exist: '{base}'")
        matches: list[Path] = []
        for p in sorted(base.glob(pattern)):
            try:
                resolved = p.resolve()
                rel_parts = resolved.relative_to(self.workspace_root).parts
            except (OSError, ValueError):
                # Broken links and symlinks escaping the workspace are never reported.
                continue
            if not any(part in IGNORED_DIR_NAMES for part in rel_parts):
                matches.append(resolved)
        max_items = 100
        lines = [str(p) for p in matches[:max_items]]
        if len(matches) > max_items:
            lines.append(
                f"... ({len(matches) - max_items} more matches omitted; "
                "narrow glob pattern or path)"
            )
        return "\n".join(lines) if lines else "(no matching files)"

    def _grep_files(self, args: dict[str, Any]) -> str:
        raw_pat = str(args.get("pattern") or "")
        if not raw_pat:
            raise ValueError("pattern must be a non-empty regex string")
        regex = re.compile(raw_pat)
        base = (
            self._resolve_abs_path(args["path"])
            if args.get("path") is not None
            else self.workspace_root
        )
        if not base.exists():
            raise FileNotFoundError(f"Search path does not exist: '{base}'")
        max_matches = min(int(args.get("max_matches", 50)), 200)
        hits: list[str] = []
        for fpath in self._iter_workspace_files(base):
            try:
                content = fpath.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for lineno, line in enumerate(content.splitlines(), start=1):
                if regex.search(line):
                    hits.append(f"{fpath}:{lineno}: {line}")
                    if len(hits) >= max_matches:
                        hits.append(
                            f"[STOPPED at {max_matches} matches; narrow path or pattern]"
                        )
                        return truncate_output(
                            "\n".join(hits),
                            max_chars=self.max_output_chars,
                            hint="Narrow grep_files to a subdirectory or stricter regex.",
                        )
        return truncate_output(
            "\n".join(hits) if hits else "(no matches)",
            max_chars=self.max_output_chars,
            hint="Narrow grep_files to a subdirectory or stricter regex.",
        )

    def _write_file(self, args: dict[str, Any]) -> str:
        target = self._resolve_abs_path(args.get("path"))
        self.policy.assert_write_allowed(target)
        content = args.get("content")
        if not isinstance(content, str):
            raise ValueError("content must be a string")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} chars to {target}"

    def _edit_file(self, args: dict[str, Any]) -> str:
        target_path = self._resolve_abs_path(args.get("path"))
        self.policy.assert_write_allowed(target_path)
        if not target_path.is_file():
            raise FileNotFoundError(
                f"Cannot edit missing file '{target_path}'. Use write_file to create new files."
            )
        old_text = args.get("target")
        new_text = args.get("replacement")
        if not isinstance(old_text, str) or not old_text:
            raise ValueError("target must be a non-empty exact string present in the file")
        if not isinstance(new_text, str):
            raise ValueError("replacement must be a string")
        content = target_path.read_text(encoding="utf-8")
        count = content.count(old_text)
        if count == 0:
            raise ValueError(
                f"target text not found in '{target_path}'. "
                "Call read_file first to verify exact whitespace and lines."
            )
        if count > 1:
            raise ValueError(
                f"target text matched {count} times in '{target_path}'. "
                "Include more surrounding lines so target is unique."
            )
        updated = content.replace(old_text, new_text, 1)
        target_path.write_text(updated, encoding="utf-8")
        return f"Updated {target_path} (1 replacement)"

    def _run_bash(self, args: dict[str, Any]) -> str:
        allowed, reason = self.policy.authorize_tool("run_bash", args)
        if not allowed:
            raise PermissionError(reason)
        cmd = args.get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            raise ValueError("command must be a non-empty shell string")
        timeout = min(int(args.get("timeout_seconds", 60)), 300)
        proc = subprocess.run(
            ["bash", "-lc", cmd],
            cwd=self.workspace_root,
            env=self._env_builder(self.workspace_root, self.env_root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        combined = (
            f"exit_code={proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout.rstrip()}\n"
            f"--- stderr ---\n{proc.stderr.rstrip()}"
        )
        return truncate_output(
            combined,
            max_chars=self.max_output_chars,
            hint="Pipe noisy output through `head -n 80` or `pytest -q --tb=short`.",
        )

    def _build_tools(self) -> dict[str, RegisteredTool]:
        tools: dict[str, RegisteredTool] = {
            "read_file": RegisteredTool(
                spec=ToolSpec(
                    name="read_file",
                    description="Read lines from a file inside workspace using an absolute path.",
                    parameters={
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Absolute file path."},
                            "start_line": {"type": "integer", "minimum": 1},
                            "end_line": {"type": "integer", "minimum": 1},
                        },
                        "required": ["path"],
                        "additionalProperties": False,
                    },
                ),
                handler=self._read_file,
            ),
            "glob_files": RegisteredTool(
                spec=ToolSpec(
                    name="glob_files",
                    description="List files matching a glob pattern inside the workspace.",
                    parameters={
                        "type": "object",
                        "properties": {
                            "pattern": {"type": "string"},
                            "path": {"type": "string", "description": "Optional absolute dir."},
                        },
                        "required": ["pattern"],
                        "additionalProperties": False,
                    },
                ),
                handler=self._glob_files,
            ),
            "grep_files": RegisteredTool(
                spec=ToolSpec(
                    name="grep_files",
                    description="Search workspace files with a Python regex.",
                    parameters={
                        "type": "object",
                        "properties": {
                            "pattern": {"type": "string"},
                            "path": {"type": "string", "description": "Optional absolute path."},
                            "max_matches": {"type": "integer", "minimum": 1, "maximum": 200},
                        },
                        "required": ["pattern"],
                        "additionalProperties": False,
                    },
                ),
                handler=self._grep_files,
            ),
        }
        if not self.policy.read_only:
            tools["write_file"] = RegisteredTool(
                spec=ToolSpec(
                    name="write_file",
                    description="Create or overwrite a file within allowed write_scope.",
                    parameters={
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Absolute file path."},
                            "content": {"type": "string"},
                        },
                        "required": ["path", "content"],
                        "additionalProperties": False,
                    },
                ),
                handler=self._write_file,
            )
            tools["edit_file"] = RegisteredTool(
                spec=ToolSpec(
                    name="edit_file",
                    description="Replace an exact unique substring inside an existing file.",
                    parameters={
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Absolute file path."},
                            "target": {"type": "string"},
                            "replacement": {"type": "string"},
                        },
                        "required": ["path", "target", "replacement"],
                        "additionalProperties": False,
                    },
                ),
                handler=self._edit_file,
            )
            tools["run_bash"] = RegisteredTool(
                spec=ToolSpec(
                    name="run_bash",
                    description="Execute a bash command inside the isolated workspace root.",
                    parameters={
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 300},
                        },
                        "required": ["command"],
                        "additionalProperties": False,
                    },
                ),
                handler=self._run_bash,
            )
        return tools

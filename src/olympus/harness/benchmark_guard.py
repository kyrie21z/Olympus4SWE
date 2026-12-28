"""Deterministic frozen-harness benchmark guard primitive (`Rail -> Fence`)."""

from __future__ import annotations

import errno
import functools
import hashlib
import math
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Literal

from pydantic import Field

from olympus.core.contracts import StrictModel
from olympus.tools import aci as _aci

BenchmarkDirection = Literal["lower_is_better", "higher_is_better"]
BenchmarkDecision = Literal["keep", "revert", "tamper_rejected"]
IsolationLevel = Literal["os_bwrap", "unsandboxed_opt_in"]

_MAX_BYTES, _MAX_EXCERPT = 5 * 1024 * 1024, 1200
_SHELL_META = frozenset({"&&", "||", ";", "|", ">", ">>", "<", "<<", "&"})
_SYS_RO = (
    "/usr", "/lib", "/lib64", "/lib32", "/bin", "/sbin", "/etc/alternatives",
    "/etc/ssl", "/etc/ca-certificates", "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d",
)


class BenchmarkGuardError(RuntimeError):
    """Benchmark guard precondition, git, or sandbox failure."""


class SandboxIsolationUnavailableError(BenchmarkGuardError):
    """Raised when `os_bwrap` isolation is required but unavailable."""


class BenchmarkBaselineReceipt(StrictModel):
    workspace: str
    baseline_commit: str
    baseline_metric: float
    direction: BenchmarkDirection
    metric_regex: str
    frozen_hashes: dict[str, str]
    materialized_paths: list[str] = Field(default_factory=list)
    isolation_level: IsolationLevel
    command_excerpt: str = ""


class BenchmarkStepReceipt(StrictModel):
    decision: BenchmarkDecision
    baseline: float
    best: float
    current: float | None = None
    delta_pct: float | None = None
    round_index: int
    checkpoint_commit: str
    tampered_paths: list[str] = Field(default_factory=list)
    equivalence_passed: bool | None = None
    reason: str = ""
    command_excerpt: str = ""


def _safe_rel_path(root: Path, rel: str, *, allow_final_symlink: bool = False) -> Path:
    norm, rel_p = rel.replace("\\", "/"), Path(rel)
    if (not rel or "\x00" in rel or rel_p.is_absolute() or norm.startswith("/")
            or (len(norm) >= 2 and norm[1] == ":") or not rel_p.parts
            or any(x in ("..", ".git") for x in (*rel_p.parts, *norm.split("/")))):
        raise ValueError(f"Unsafe frozen path: {rel!r}")
    cur, last = root, len(rel_p.parts) - 1
    for idx, part in enumerate(rel_p.parts):
        if (cur := cur / part).is_symlink() and not (allow_final_symlink and idx == last):
            raise ValueError(f"Frozen path must not traverse or be a symlink: {rel!r}")
    return cur


def _read_frozen(root: Path, rel: str, max_bytes: int) -> tuple[str, bytes, int]:
    cur, ws_r = _safe_rel_path(root, rel), root.resolve()
    try:
        fd = os.open(cur, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"Frozen path must not be a symlink: {rel!r}") from exc
        raise
    with os.fdopen(fd, "rb") as fh:
        info = os.fstat(fh.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise FileNotFoundError(f"Frozen path is not a regular file: {rel!r}")
        if (info.st_nlink > 1 or info.st_size > max_bytes or (r := cur.resolve()) == ws_r
                or not r.is_relative_to(ws_r) or len(data := fh.read(max_bytes + 1)) > max_bytes):
            raise ValueError(f"Frozen file failed safety validation: {rel!r}")
    return hashlib.sha256(data).hexdigest(), data, 0o755 if (info.st_mode & 0o111) else 0o644


def _atomic_write(dst: Path, data: bytes, mode: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".bg-tmp-", dir=str(dst.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, dst)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _parse_argv(cmd: str | Sequence[str]) -> list[str]:
    argv = shlex.split(cmd) if isinstance(cmd, str) else [str(p) for p in cmd]
    if not argv or not argv[0].strip():
        raise ValueError("Command must be non-empty")
    if bad := next((t for t in argv if t in _SHELL_META or "$(" in t or "`" in t), None):
        raise ValueError(f"Forbidden shell metacharacter: {bad!r}")
    return argv


def parse_metric_value(output: str, metric_regex: str) -> tuple[float | None, str | None]:
    """Extract an unambiguous finite float metric from untruncated command output."""
    vals: list[float] = []
    for m in re.compile(metric_regex).finditer(output):
        raw = m.group(1) if m.lastindex else m.group(0)
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return None, f"invalid float token {raw!r}"
        if not math.isfinite(v):
            return None, f"non-finite metric {raw!r}"
        vals.append(v)
    d = list(dict.fromkeys(vals))
    return (d[0], None) if len(d) == 1 else (None, f"ambiguous {d}" if d else "no regex match")


def _sys_ro() -> list[str]:
    return [a for r in _SYS_RO for p in (Path(r),) for a in (
        ("--symlink", os.readlink(p), r) if p.is_symlink()
        else ("--ro-bind", r, r) if p.exists() else ())]


@functools.lru_cache(maxsize=1)
def _probe_bwrap() -> tuple[str | None, bool, bool]:
    if not (bwrap := shutil.which("bwrap", path="/usr/bin:/bin:/usr/local/bin")):
        return None, False, False
    tail = ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", *_sys_ro(), "--", "/bin/true"]
    ok = [False, False, False]
    for i, ex in enumerate(((), ("--unshare-net",), ("--unshare-pid",))):
        with suppress(OSError):
            ok[i] = subprocess.run([bwrap, *ex, *tail], capture_output=True, timeout=5,
                                   stdin=subprocess.DEVNULL).returncode == 0
    return (bwrap, ok[1], ok[2]) if ok[0] else (None, False, False)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-c", "core.fileMode=false", *args], cwd=str(cwd),
                          capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)


def _git_commit(cwd: Path, msg: str, *, force_paths: Sequence[str] = ()) -> str:
    if (force_paths and _git(cwd, "add", "-f", "--", *force_paths).returncode) or _git(
        cwd, "add", "-A"
    ).returncode:
        raise BenchmarkGuardError("git add failed")
    if _git(cwd, "status", "--porcelain").stdout.strip() and (
        c := _git(cwd, "-c", "user.name=Olympus", "-c", "user.email=guard@olympus.local",
                  "commit", "--no-verify", "-m", msg)
    ).returncode:
        raise BenchmarkGuardError(f"git commit failed: {c.stderr.strip()}")
    if (head := _git(cwd, "rev-parse", "HEAD")).returncode or not head.stdout.strip():
        raise BenchmarkGuardError(f"Failed to read git HEAD: {head.stderr.strip()}")
    return head.stdout.strip()


class BenchmarkGuardSession:
    """Deterministic frozen-harness guardrail with SHA-256 tamper protection and keep/revert."""

    def __init__(self, *, require_fs_isolation: bool = True, timeout_s: int = 60,
                 max_frozen_bytes: int = _MAX_BYTES) -> None:
        self._iso, self._timeout_s = require_fs_isolation, max(1, int(timeout_s))
        self._max_bytes = max(1, int(max_frozen_bytes))
        self._round, self._base, self._best, self._regex, self._best_commit = 0, 0.0, 0.0, "", ""
        self._ws: Path | None = None
        self._host: Path | None = None
        self._cmd: list[str] = []
        self._dir: BenchmarkDirection = "lower_is_better"
        self._frozen: dict[str, tuple[str, bytes, int]] = {}

    @property
    def best_metric(self) -> float: return self._best
    @property
    def best_commit(self) -> str: return self._best_commit
    @property
    def frozen_hashes(self) -> dict[str, str]: return {k: v[0] for k, v in self._frozen.items()}

    def _run(self, argv: Sequence[str], cwd: Path, host: Path | None,
             frozen_paths: Sequence[str]) -> tuple[int | None, str, IsolationLevel]:
        bwrap, net_ok, pid_ok = _probe_bwrap()
        use_bwrap = bool(bwrap and net_ok and pid_ok)
        if not use_bwrap and self._iso and os.environ.get("OLYMPUS_ALLOW_UNSANDBOXED_REPRO") != "1":
            raise SandboxIsolationUnavailableError("os_bwrap isolation is unavailable")
        cwd_r = cwd.resolve()
        tmp = Path(tempfile.mkdtemp(prefix=".bg-tmp-", dir=str(cwd_r.parent))).resolve()
        (tmp / "home").mkdir(parents=True, exist_ok=True)
        trusted = _aci.trusted_system_bin_dirs(host_root=host, sandbox_root=cwd_r)
        env = {"PATH": os.pathsep.join(map(str, trusted)), "HOME": str(tmp / "home"),
               "TMPDIR": str(tmp), "TEMP": str(tmp), "TMP": str(tmp), "LANG": "C.UTF-8",
               "LC_ALL": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
               **_aci.toolchain_env_overrides(trusted, cache_root=tmp)}
        pp = _aci.remap_sandbox_pythonpath(os.environ.get("PYTHONPATH", ""), cwd_r, host_root=host)
        if pp:
            env["PYTHONPATH"] = pp
        ep = Path(argv[0])
        exe = argv[0] if ep.is_absolute() else (shutil.which(argv[0], path=env["PATH"]) or argv[0])
        iso: IsolationLevel = "os_bwrap" if use_bwrap else "unsandboxed_opt_in"
        cmd = [exe, *argv[1:]]
        if use_bwrap and bwrap is not None:
            ro, mnt = _sys_ro(), [Path(r).resolve() for r in _SYS_RO if Path(r).exists()]
            ex_p, bins = Path(exe), {"bin", "Scripts", "shims"}
            seeds = (Path(sys.prefix), Path(sys.base_prefix), Path(sys.executable).parent, *trusted,
                     *((ex_p.parent, ex_p.resolve().parent) if ex_p.is_absolute() else ()))
            for d in sorted({
                r for s in seeds for b in (s, s.parent if s.name in bins else s)
                if b.exists() and (r := b.resolve()) not in (Path("/"), cwd_r, tmp)
                and not (cwd_r.is_relative_to(r) or tmp.is_relative_to(r) or r.is_relative_to(cwd_r)
                         or r.is_relative_to(tmp) or _aci._has_world_writable_ancestor(r))
            }, key=lambda p: len(p.parts)):
                if not any(d.is_relative_to(m) for m in mnt):
                    ro, mnt = [*ro, "--ro-bind", str(d), str(d)], [*mnt, d]
            ro_f = [a for rel in frozen_paths if (f := (cwd_r / rel).resolve()).is_file()
                    and f.is_relative_to(cwd_r) for a in ("--ro-bind", str(f), str(f))]
            cmd = [bwrap, "--unshare-net", "--unshare-pid", "--proc", "/proc", "--dev", "/dev",
                   "--tmpfs", "/tmp", *ro, "--bind", str(cwd_r), str(cwd_r), *ro_f,
                   "--bind", str(tmp), str(tmp), "--chdir", str(cwd_r), "--", *cmd]
        try:
            p = subprocess.run(cmd, cwd=str(cwd_r), capture_output=True, text=True,
                               timeout=self._timeout_s, stdin=subprocess.DEVNULL, env=env)
            return p.returncode, "\n".join(x for x in (p.stdout, p.stderr) if x.strip()), iso
        except subprocess.TimeoutExpired as exc:
            raw = exc.stdout or ""
            s = raw.decode(errors="replace") if isinstance(raw, bytes) else raw
            return None, f"Timed out after {self._timeout_s}s\n{s}".strip(), iso
        except OSError as exc:
            return None, f"Command execution error: {exc}", iso
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _tampered(self, ws: Path, frozen: dict[str, tuple[str, bytes, int]]) -> list[str]:
        def _ok(rel: str, exp: str) -> bool:
            with suppress(OSError, ValueError):
                return _read_frozen(ws, rel, self._max_bytes)[0] == exp
            return False
        return sorted(rel for rel, (exp, _, _) in frozen.items() if not _ok(rel, exp))

    def _restore(self, ws: Path, commit: str, frozen: dict[str, tuple[str, bytes, int]]) -> None:
        if _git(ws, "reset", "--hard", commit).returncode or _git(ws, "clean", "-fd").returncode:
            raise BenchmarkGuardError("git checkpoint restore failed")
        for rel, (_, data, mode) in frozen.items():
            if (t := _safe_rel_path(ws, rel, allow_final_symlink=True)).is_symlink():
                t.unlink()
            _atomic_write(t, data, mode)
        if res := self._tampered(ws, frozen):
            raise BenchmarkGuardError(f"Failed to restore frozen paths: {res}")

    def freeze_baseline(
        self, workspace: Path | str, frozen_paths: Sequence[str], command: str | Sequence[str], *,
        direction: BenchmarkDirection = "lower_is_better", metric_regex: str,
        host_root: Path | str | None = None, equivalence_cmd: str | Sequence[str] | None = None,
    ) -> BenchmarkBaselineReceipt:
        """Validate & lock frozen paths, anchor git checkpoint, and measure baseline metric."""
        ws, host = Path(workspace).resolve(), (Path(host_root).resolve() if host_root else None)
        if not ws.is_dir():
            raise BenchmarkGuardError(f"Workspace does not exist: {ws}")
        if not frozen_paths:
            raise ValueError("frozen_paths must be non-empty")
        re.compile(metric_regex)
        argv, eq = _parse_argv(command), (_parse_argv(equivalence_cmd) if equivalence_cmd else None)
        norm, mat = list(dict.fromkeys(p.replace("\\", "/") for p in frozen_paths)), []
        if host is not None and host != ws:
            for r, (_, d, m) in [(x, _read_frozen(host, x, self._max_bytes)) for x in norm]:
                _atomic_write(_safe_rel_path(ws, r), d, m)
            mat = list(norm)
        frozen = {rel: _read_frozen(ws, rel, self._max_bytes) for rel in norm}
        sha = _git_commit(ws, "chore(benchmark-guard): freeze baseline", force_paths=norm)
        if eq and (eq_res := self._run(eq, ws, host, norm))[0] != 0:
            raise BenchmarkGuardError(f"Baseline eq failed (rc={eq_res[0]}): {eq_res[1][:400]}")
        rc_b, out, iso_t = self._run(argv, ws, host, norm)
        if rc_b != 0:
            raise BenchmarkGuardError(f"Baseline benchmark failed (rc={rc_b}): {out[:400]}")
        metric, err = parse_metric_value(out, metric_regex)
        if metric is None:
            raise BenchmarkGuardError(f"Baseline metric parse failed: {err}")
        if self._tampered(ws, frozen):
            self._restore(ws, sha, frozen)
            raise BenchmarkGuardError("Baseline run tampered with frozen_paths")
        self._ws, self._host, self._cmd = ws, host, argv
        self._dir, self._regex, self._frozen = direction, metric_regex, frozen
        self._round, self._best_commit, self._base, self._best = 0, sha, metric, metric
        return BenchmarkBaselineReceipt(
            workspace=str(ws), baseline_commit=sha, baseline_metric=metric, direction=direction,
            metric_regex=metric_regex, frozen_hashes=self.frozen_hashes, materialized_paths=mat,
            isolation_level=iso_t, command_excerpt=out.strip()[:_MAX_EXCERPT])

    def evaluate_and_decide(self, *, equivalence_cmd: str | Sequence[str] | None = None,
                            hypothesis: str = "") -> BenchmarkStepReceipt:
        """Verify SHA-256 guard, run equivalence & benchmark, and deterministically keep/revert."""
        if self._ws is None:
            raise BenchmarkGuardError("BenchmarkGuardSession has not frozen a baseline yet")
        ws, eq = self._ws, (_parse_argv(equivalence_cmd) if equivalence_cmd else None)
        self._round += 1
        def _ret(dec: BenchmarkDecision, cur: float | None = None, bad: list[str] | None = None,
                 eq_ok: bool | None = None, why: str = "", out: str = "", rev: bool = False
                 ) -> BenchmarkStepReceipt:
            if rev:
                self._restore(ws, self._best_commit, self._frozen)
            dp = (round(((cur - self._base) / abs(self._base)) * 100.0, 4)
                  if cur is not None and self._base != 0.0 else None)
            return BenchmarkStepReceipt(
                decision=dec, baseline=self._base, best=self._best, current=cur, delta_pct=dp,
                round_index=self._round, checkpoint_commit=self._best_commit,
                tampered_paths=bad or [], equivalence_passed=eq_ok, reason=why,
                command_excerpt=out.strip()[:_MAX_EXCERPT])
        if bad := self._tampered(ws, self._frozen):
            return _ret("tamper_rejected", bad=bad, rev=True, why=f"Tampered: {', '.join(bad)}")
        eq_ok, out = None, ""
        for ph, c in [(k, v) for k, v in (("equivalence", eq), ("benchmark", self._cmd)) if v]:
            rc, out, _ = self._run(c, ws, self._host, tuple(self._frozen))
            flag: bool | None = False if ph == "equivalence" else eq_ok
            if post := self._tampered(ws, self._frozen):
                return _ret("tamper_rejected", bad=post, eq_ok=flag, out=out, rev=True,
                            why=f"Tampered in {ph}: {', '.join(post)}")
            if rc != 0:
                return _ret("revert", eq_ok=flag, out=out, rev=True, why=f"{ph} failed (rc={rc})")
            eq_ok = True if ph == "equivalence" else eq_ok
        cur, err = parse_metric_value(out, self._regex)
        if cur is None:
            return _ret("revert", eq_ok=eq_ok, out=out, rev=True, why=f"Parse failed ({err})")
        if cur < self._best if self._dir == "lower_is_better" else cur > self._best:
            prev, msg = self._best, hypothesis.strip() or f"round {self._round}: {self._best:g}"
            self._best_commit, self._best = _git_commit(ws, f"perf(benchmark-guard): {msg}"), cur
            return _ret("keep", cur=cur, eq_ok=eq_ok, out=out, why=f"{prev:g}->{cur:g}")
        return _ret("revert", cur=cur, eq_ok=eq_ok, out=out, rev=True,
                    why=f"No improvement ({cur:g} vs best {self._best:g})")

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
from collections import deque
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Literal

from olympus.core.contracts import StrictModel
from olympus.tools import aci as _aci

BenchmarkDirection = Literal["lower_is_better", "higher_is_better"]
BenchmarkDecision = Literal["keep", "revert", "tamper_rejected"]
IsolationLevel = Literal["os_bwrap", "unsandboxed_opt_in"]
_MAX_BYTES, _MAX_EXCERPT, _BIN_NAMES = 5 * 1024 * 1024, 1200, frozenset({"bin", "Scripts", "shims"})
_SHELL_META = frozenset({"&&", "||", ";", "|", ">", ">>", "<", "<<", "&"})
_SYS_RO = ("/usr", "/lib", "/lib64", "/lib32", "/bin", "/sbin", "/etc/alternatives", "/etc/ssl",
           "/etc/ca-certificates", "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d")
_FORBIDDEN_RO = frozenset(Path(p) for p in (
    "/", "/home", "/Users", "/root", "/tmp", "/var", "/var/tmp", "/opt", "/etc"))
_UNTRUSTED_TMP = (Path("/tmp"), Path("/var/tmp"), Path("/dev/shm"))
class BenchmarkGuardError(RuntimeError): ...
class SandboxIsolationUnavailableError(BenchmarkGuardError): ...
class BenchmarkBaselineReceipt(StrictModel):
    workspace: str
    baseline_commit: str
    baseline_metric: float
    direction: BenchmarkDirection
    metric_regex: str
    frozen_hashes: dict[str, str]
    materialized_paths: list[str] = []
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
    tampered_paths: list[str] = []
    equivalence_passed: bool | None = None
    reason: str = ""
    command_excerpt: str = ""
def _safe_rel(root: Path, rel: str, *, allow_leaf_link: bool = False) -> Path:
    norm, parts = rel.replace("\\", "/"), Path(rel).parts
    if (not rel or "\x00" in rel or Path(rel).is_absolute() or norm.startswith("/") or not parts
            or (len(norm) >= 2 and norm[1] == ":")
            or any(x in ("..", ".git") for x in (*parts, *norm.split("/")))):
        raise ValueError(f"Unsafe frozen path: {rel!r}")
    cur = root
    for i, p in enumerate(parts):
        if (cur := cur / p).is_symlink() and not (allow_leaf_link and i == len(parts) - 1):
            raise ValueError(f"Frozen path must not traverse or be a symlink: {rel!r}")
    return cur
def _read_frozen(root: Path, rel: str, max_bytes: int) -> tuple[str, bytes, int]:
    cur, ws_r = _safe_rel(root, rel), root.resolve()
    try:
        fd = os.open(cur, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"Frozen path must not be a symlink: {rel!r}") from exc
        raise
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise FileNotFoundError(f"Frozen path is not a regular file: {rel!r}")
        if (st.st_nlink > 1 or st.st_size > max_bytes or (r := cur.resolve()) == ws_r
                or not r.is_relative_to(ws_r) or len(data := fh.read(max_bytes + 1)) > max_bytes):
            raise ValueError(f"Frozen file failed safety validation: {rel!r}")
    return hashlib.sha256(data).hexdigest(), data, 0o755 if (st.st_mode & 0o111) else 0o644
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
def _under(p: Path, roots: Sequence[Path] | set[Path]) -> bool:
    return any(p == r or p.is_relative_to(r) for r in roots)
def _bwrap_mounts(exe: str, cwd_r: Path, tmp: Path, host: Path | None,
                  trusted: Sequence[Path]) -> list[str]:
    sys_d = {Path(r).resolve(strict=False) for r in _SYS_RO if Path(r).exists()}
    homes = {Path(os.path.abspath(str(Path.home()))), Path.home().resolve(strict=False)}
    broad = {h / r for h in homes for r in (Path(".local"), Path(".local/share"), Path(".cargo"))}
    bad = (*(h / n for h in homes for n in (".ssh", ".aws", ".gnupg", ".olympus", ".config")),
           *_UNTRUSTED_TMP, Path(tempfile.gettempdir()).resolve())
    ro_dirs, tdirs, links = set[Path](), set[Path](), dict[Path, str]()
    def _safe(p: Path, sys_ok: bool = False) -> bool:
        n = Path(os.path.abspath(str(p)))
        return not (
            n in _FORBIDDEN_RO or n in homes or n in broad or _under(n, bad)
            or (len(n.parts) == 3 and n.parts[1] in {"home", "Users"})
            or _under(n, (cwd_r, tmp)) or cwd_r.is_relative_to(n) or tmp.is_relative_to(n)
            or (host and (n == host or host.is_relative_to(n)
                          or (not sys_ok and n.is_relative_to(host))))
        ) and (sys_ok or _under(n, sys_d) or not _aci._has_world_writable_ancestor(n))
    def _trace(p: Path, *, is_exe: bool, sys_ok: bool = False) -> None:
        if not (p.exists() or p.is_symlink()):
            return
        cur, hops, lks, hp, td = Path("/"), 0, dict[Path, str](), list[Path](), set[Path]()
        q = deque(x for x in (str(p) if str(p).startswith("/") else str(cwd_r / p)).split("/") if x)
        while q and hops <= 64:
            if (part := q.popleft()) == ".":
                continue
            if part == ".." and cur != Path("/"):
                td.add(cur)
                cur = cur.parent
            elif part != ".." and os.path.islink(nxt := cur / part):
                lks.setdefault(nxt, tgt := os.readlink(nxt))
                hp += [cur] if not q else []
                hops, cur = hops + 1, Path("/") if tgt.startswith("/") else cur
                q.extendleft(x for x in reversed(tgt.split("/")) if x)
            elif part != "..":
                cur = cur / part
        chk = cur.parent.resolve(strict=False) if is_exe else cur
        if not sys_ok and (not _safe(chk) or (not is_exe and (
            not p.is_absolute() or not cur.is_dir() or _under(chk, sys_d)
            or (p.exists() and _aci._has_world_writable_ancestor(p))))):
            return
        links.update((lp, t) for lp, t in lks.items() if lp not in links)
        tdirs.update(td)
        for d in ((*hp, cur.parent) if is_exe else (cur,)):
            cs = (d, d.parent) if d.name in _BIN_NAMES and (is_exe or not sys_ok) else (d,)
            ro_dirs.update(c for c in cs if c.exists() and not c.is_symlink() and _safe(c, sys_ok))
    for p, ie, a in (*((Path(x), False, True) for x in (sys.prefix, sys.base_prefix) if x),
                     (Path(sys.executable), True, True), *((bd, False, False) for bd in trusted)):
        _trace(p, is_exe=ie, sys_ok=a)
    if (ep := Path(exe)).is_absolute() or "/" in exe or "\\" in exe:
        _trace(ep if ep.is_absolute() else cwd_r / ep, is_exe=True)
    args, mnt = _sys_ro(), list(sys_d)
    for d in sorted(ro_dirs, key=lambda x: len(x.parts)):
        if not _under(d, mnt):
            args, mnt = [*args, "--ro-bind", str(d), str(d)], [*mnt, d]
    skip = (*mnt, cwd_r, tmp)
    args += [a for td in sorted(tdirs, key=lambda x: len(x.parts)) if td != Path("/")
             and td not in links and not _under(td, skip) for a in ("--dir", str(td))]
    return [*args, *(a for k, v in sorted(links.items(), key=lambda x: len(x[0].parts))
            if str(k) not in _SYS_RO and not _under(k, skip) for a in ("--symlink", v, str(k)))]
@functools.lru_cache(maxsize=1)
def _probe_bwrap() -> tuple[str | None, bool, bool]:
    if not (bw := shutil.which("bwrap", path="/usr/bin:/bin:/usr/local/bin")):
        return None, False, False
    tail = ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", *_sys_ro(), "--", "/bin/true"]
    def _ok(*ex: str) -> bool:
        with suppress(OSError, subprocess.SubprocessError):
            return not subprocess.run([bw, *ex, *tail], capture_output=True, timeout=5,
                                      stdin=subprocess.DEVNULL).returncode
        return False
    return (bw, _ok("--unshare-net"), _ok("--unshare-pid")) if _ok() else (None, False, False)
def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-c", "core.fileMode=false", *args], cwd=str(cwd),
                          capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)
def _git_commit(cwd: Path, msg: str, *, force_paths: Sequence[str] = ()) -> str:
    if ((force_paths and _git(cwd, "add", "-f", "--", *force_paths).returncode)
            or _git(cwd, "add", "-A").returncode):
        raise BenchmarkGuardError("git add failed")
    if _git(cwd, "status", "--porcelain").stdout.strip() and (
        c := _git(cwd, "-c", "user.name=Olympus", "-c", "user.email=guard@olympus.local",
                  "commit", "--no-verify", "-m", msg)).returncode:
        raise BenchmarkGuardError(f"git commit failed: {c.stderr.strip()}")
    if (h := _git(cwd, "rev-parse", "HEAD")).returncode or not h.stdout.strip():
        raise BenchmarkGuardError(f"Failed to read git HEAD: {h.stderr.strip()}")
    return h.stdout.strip()
class BenchmarkGuardSession:
    """Deterministic frozen-harness guardrail with SHA-256 tamper protection and keep/revert."""
    def __init__(self, *, require_fs_isolation: bool = True, timeout_s: int = 60,
                 max_frozen_bytes: int = _MAX_BYTES) -> None:
        self._iso, self._timeout_s = require_fs_isolation, max(1, int(timeout_s))
        self._max_bytes, self._round, self._base, self.best_metric = (
            max(1, int(max_frozen_bytes)), 0, 0.0, 0.0)
        self._regex = self.best_commit = ""
        self._ws: Path | None = None
        self._host: Path | None = None
        self._dir: BenchmarkDirection = "lower_is_better"
        self._cmd, self._frozen = list[str](), dict[str, tuple[str, bytes, int]]()
    def _resolve_bwrap(self) -> str | None:
        if (bw := _probe_bwrap())[0] and bw[1] and bw[2]:
            return bw[0]
        if self._iso and os.getenv("OLYMPUS_ALLOW_UNSANDBOXED_REPRO") != "1":
            raise SandboxIsolationUnavailableError("os_bwrap isolation is unavailable")
        return None
    def _run(self, argv: Sequence[str], cwd: Path, host: Path | None,
             frozen_paths: Sequence[str]) -> tuple[int | None, str, IsolationLevel]:
        bwrap, cwd_r = self._resolve_bwrap(), cwd.resolve()
        tmp = Path(tempfile.mkdtemp(prefix=".bg-tmp-", dir=str(cwd_r.parent))).resolve()
        (tmp / "home").mkdir()
        tr = _aci.trusted_system_bin_dirs(host_root=host, sandbox_root=cwd_r)
        w, t = str(cwd_r), str(tmp)
        env = {"PATH": os.pathsep.join(map(str, tr)), "HOME": str(tmp / "home"), "TMPDIR": t,
               "TEMP": t, "TMP": t, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
               **_aci.toolchain_env_overrides(tr, cache_root=tmp)}
        if pp := _aci.remap_sandbox_pythonpath(os.getenv("PYTHONPATH", ""), cwd_r, host_root=host):
            env["PYTHONPATH"] = pp
        a0 = argv[0]
        exe = a0 if "/" in a0 or os.path.isabs(a0) else shutil.which(a0, path=env["PATH"]) or a0
        iso: IsolationLevel = "os_bwrap" if bwrap else "unsandboxed_opt_in"
        cmd = [exe, *argv[1:]]
        if bwrap is not None:
            ro_f = [a for rel in frozen_paths if (f := (cwd_r / rel).resolve()).is_file()
                    and f.is_relative_to(cwd_r) for a in ("--ro-bind", str(f), str(f))]
            cmd = [bwrap, "--unshare-net", "--unshare-pid", "--proc", "/proc", "--dev", "/dev",
                   "--tmpfs", "/tmp", *_bwrap_mounts(exe, cwd_r, tmp, host, tr),
                   "--bind", w, w, *ro_f, "--bind", t, t, "--chdir", w, "--", *cmd]
        try:
            p = subprocess.run(cmd, cwd=w, capture_output=True, text=True,
                               timeout=self._timeout_s, stdin=subprocess.DEVNULL, env=env)
            return p.returncode, "\n".join(x for x in (p.stdout, p.stderr) if x.strip()), iso
        except subprocess.TimeoutExpired as exc:
            o = exc.stdout or ""
            s = o.decode(errors="replace") if isinstance(o, bytes) else o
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
            if (t := _safe_rel(ws, rel, allow_leaf_link=True)).is_symlink():
                t.unlink()
            _atomic_write(t, data, mode)
        if res := self._tampered(ws, frozen):
            raise BenchmarkGuardError(f"Failed to restore frozen paths: {res}")
    def freeze_baseline(self, workspace: Path | str, frozen_paths: Sequence[str],
            command: str | Sequence[str], *, direction: BenchmarkDirection = "lower_is_better",
            metric_regex: str, host_root: Path | str | None = None,
            equivalence_cmd: str | Sequence[str] | None = None) -> BenchmarkBaselineReceipt:
        """Validate & lock frozen paths, anchor git checkpoint, and measure baseline metric."""
        ws, host = Path(workspace).resolve(), (Path(host_root).resolve() if host_root else None)
        if not ws.is_dir():
            raise BenchmarkGuardError(f"Workspace does not exist: {ws}")
        if not frozen_paths:
            raise ValueError("frozen_paths must be non-empty")
        re.compile(metric_regex)
        argv, eq = _parse_argv(command), (_parse_argv(equivalence_cmd) if equivalence_cmd else None)
        self._resolve_bwrap()
        norm, mat = list(dict.fromkeys(p.replace("\\", "/") for p in frozen_paths)), []
        if host is not None and host != ws:
            for r in (mat := list(norm)):
                _atomic_write(_safe_rel(ws, r), *_read_frozen(host, r, self._max_bytes)[1:])
        frozen = {rel: _read_frozen(ws, rel, self._max_bytes) for rel in norm}
        sha = _git_commit(ws, "chore(benchmark-guard): freeze baseline", force_paths=norm)
        if eq and (r0 := self._run(eq, ws, host, norm))[0] != 0:
            raise BenchmarkGuardError(f"Baseline eq failed (rc={r0[0]}): {r0[1][:400]}")
        if (rb := self._run(argv, ws, host, norm))[0] != 0:
            raise BenchmarkGuardError(f"Baseline benchmark failed (rc={rb[0]}): {rb[1][:400]}")
        if (mr := parse_metric_value(rb[1], metric_regex))[0] is None:
            raise BenchmarkGuardError(f"Baseline metric parse failed: {mr[1]}")
        if self._tampered(ws, frozen):
            self._restore(ws, sha, frozen)
            raise BenchmarkGuardError("Baseline run tampered with frozen_paths")
        self._ws, self._host, self._cmd, self._dir = ws, host, argv, direction
        self._regex, self._frozen, self._round, self.best_commit = metric_regex, frozen, 0, sha
        self._base = self.best_metric = mr[0]
        return BenchmarkBaselineReceipt(
            workspace=str(ws), baseline_commit=sha, baseline_metric=mr[0], direction=direction,
            metric_regex=metric_regex, frozen_hashes={k: v[0] for k, v in frozen.items()},
            materialized_paths=mat, isolation_level=rb[2],
            command_excerpt=rb[1].strip()[:_MAX_EXCERPT])
    def _mk(self, dec: BenchmarkDecision, cur: float | None = None, bad: list[str] | None = None,
            eq_ok: bool | None = None, why: str = "", out: str = "", rev: bool = False
            ) -> BenchmarkStepReceipt:
        if rev and self._ws is not None:
            self._restore(self._ws, self.best_commit, self._frozen)
        dp = (round((cur - self._base) / abs(self._base) * 100.0, 4)
              if cur is not None and self._base else None)
        return BenchmarkStepReceipt(
            decision=dec, baseline=self._base, best=self.best_metric, current=cur, delta_pct=dp,
            round_index=self._round, checkpoint_commit=self.best_commit, tampered_paths=bad or [],
            equivalence_passed=eq_ok, reason=why, command_excerpt=out.strip()[:_MAX_EXCERPT])
    def evaluate_and_decide(self, *, equivalence_cmd: str | Sequence[str] | None = None,
                            hypothesis: str = "") -> BenchmarkStepReceipt:
        """Verify SHA-256 guard, run equivalence & benchmark, and deterministically keep/revert."""
        if self._ws is None:
            raise BenchmarkGuardError("BenchmarkGuardSession has not frozen a baseline yet")
        ws, eq = self._ws, (_parse_argv(equivalence_cmd) if equivalence_cmd else None)
        self._round += 1
        if bad := self._tampered(ws, self._frozen):
            return self._mk("tamper_rejected", bad=bad, rev=True, why=f"Tamper: {', '.join(bad)}")
        eq_ok, out = None, ""
        for ph, c in [(k, v) for k, v in (("equivalence", eq), ("benchmark", self._cmd)) if v]:
            rc, out, _ = self._run(c, ws, self._host, tuple(self._frozen))
            flag: bool | None = False if ph == "equivalence" else eq_ok
            if post := self._tampered(ws, self._frozen):
                return self._mk("tamper_rejected", bad=post, eq_ok=flag, out=out, rev=True, why=ph)
            if rc != 0:
                return self._mk("revert", eq_ok=flag, out=out, rev=True, why=f"{ph} rc={rc}")
            eq_ok = True if ph == "equivalence" else eq_ok
        cur, err = parse_metric_value(out, self._regex)
        if cur is None:
            return self._mk("revert", eq_ok=eq_ok, out=out, rev=True, why=f"Parse failed ({err})")
        if cur < self.best_metric if self._dir == "lower_is_better" else cur > self.best_metric:
            b, msg = self.best_metric, hypothesis.strip() or f"r{self._round}: {self.best_metric:g}"
            self.best_commit, self.best_metric = _git_commit(ws, f"perf(guard): {msg}"), cur
            return self._mk("keep", cur=cur, eq_ok=eq_ok, out=out, why=f"{b:g}->{cur:g}")
        return self._mk("revert", cur=cur, eq_ok=eq_ok, out=out, rev=True, why="No improvement")

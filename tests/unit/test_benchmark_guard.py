"""Unit tests for the deterministic `benchmark_guard` physical primitive."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from olympus.harness import benchmark_guard as bg
from olympus.harness.benchmark_guard import (
    BenchmarkGuardError,
    BenchmarkGuardSession,
    SandboxIsolationUnavailableError,
    parse_metric_value,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "app.py").write_text("SCORE = 100.0\nVALID = True\n", encoding="utf-8")
    (repo / "test_eq.py").write_text(
        "import app\nassert app.VALID, 'equivalence broken'\n",
        encoding="utf-8",
    )
    (repo / "bench.py").write_text(
        "import app\nprint(f'METRIC={app.SCORE}')\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")


def _bwrap_available() -> bool:
    bwrap, net_ok, pid_ok = bg._probe_bwrap()
    return bwrap is not None and net_ok and pid_ok


def test_keep_revert_tie_equivalence_and_parse_failures(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    use_iso = _bwrap_available()
    session = BenchmarkGuardSession(require_fs_isolation=use_iso, timeout_s=15)

    base = session.freeze_baseline(
        workspace=repo,
        frozen_paths=["bench.py", "test_eq.py"],
        command=[sys.executable, "bench.py"],
        direction="lower_is_better",
        metric_regex=r"METRIC=([0-9.eE+-]+)",
        equivalence_cmd=[sys.executable, "test_eq.py"],
    )
    assert base.baseline_metric == 100.0
    assert base.isolation_level == ("os_bwrap" if use_iso else "unsandboxed_opt_in")
    assert set(base.frozen_hashes) == {"bench.py", "test_eq.py"}

    # Round 1: strictly better -> keep and advance checkpoint
    (repo / "app.py").write_text("SCORE = 60.0\nVALID = True\n", encoding="utf-8")
    r1 = session.evaluate_and_decide(
        equivalence_cmd=[sys.executable, "test_eq.py"],
        hypothesis="cache hot loop",
    )
    assert r1.decision == "keep"
    assert r1.round_index == 1
    assert r1.baseline == 100.0
    assert r1.best == 60.0
    assert r1.current == 60.0
    assert r1.delta_pct == -40.0
    assert r1.equivalence_passed is True
    assert r1.checkpoint_commit != base.baseline_commit
    best_commit = r1.checkpoint_commit

    # Round 2: regression + stray untracked file -> revert cleanly to best_commit
    (repo / "app.py").write_text("SCORE = 75.0\nVALID = True\n", encoding="utf-8")
    (repo / "scratch.tmp").write_text("junk", encoding="utf-8")
    r2 = session.evaluate_and_decide(equivalence_cmd=[sys.executable, "test_eq.py"])
    assert r2.decision == "revert"
    assert r2.round_index == 2
    assert r2.best == 60.0
    assert r2.current == 75.0
    assert r2.checkpoint_commit == best_commit
    assert not (repo / "scratch.tmp").exists()
    assert "SCORE = 60.0" in (repo / "app.py").read_text(encoding="utf-8")

    # Round 3: exact tie -> revert (strict improvement only)
    (repo / "app.py").write_text("SCORE = 60.0\nVALID = True\n# noop\n", encoding="utf-8")
    r3 = session.evaluate_and_decide(equivalence_cmd=[sys.executable, "test_eq.py"])
    assert r3.decision == "revert"
    assert r3.round_index == 3
    assert r3.current == 60.0
    assert "# noop" not in (repo / "app.py").read_text(encoding="utf-8")

    # Round 4: faster metric but broken equivalence -> revert
    (repo / "app.py").write_text("SCORE = 10.0\nVALID = False\n", encoding="utf-8")
    r4 = session.evaluate_and_decide(equivalence_cmd=[sys.executable, "test_eq.py"])
    assert r4.decision == "revert"
    assert r4.equivalence_passed is False
    assert r4.current is None
    assert "SCORE = 60.0" in (repo / "app.py").read_text(encoding="utf-8")

    # Round 5: runtime error in app during benchmark -> revert
    (repo / "app.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    r5 = session.evaluate_and_decide()
    assert r5.decision == "revert"
    assert r5.current is None
    assert "SCORE = 60.0" in (repo / "app.py").read_text(encoding="utf-8")


def test_higher_is_better_and_timeout_revert(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    session = BenchmarkGuardSession(require_fs_isolation=_bwrap_available(), timeout_s=2)
    session.freeze_baseline(
        workspace=repo,
        frozen_paths=["bench.py"],
        command=[sys.executable, "bench.py"],
        direction="higher_is_better",
        metric_regex=r"METRIC=([0-9.eE+-]+)",
    )

    (repo / "app.py").write_text("SCORE = 150.0\nVALID = True\n", encoding="utf-8")
    r1 = session.evaluate_and_decide()
    assert r1.decision == "keep"
    assert r1.best == 150.0
    assert r1.delta_pct == 50.0

    # Timeout triggers deterministic revert
    (repo / "app.py").write_text(
        "import time\ntime.sleep(5)\nSCORE = 999.0\nVALID = True\n",
        encoding="utf-8",
    )
    r2 = session.evaluate_and_decide()
    assert r2.decision == "revert"
    assert r2.current is None
    assert "SCORE = 150.0" in (repo / "app.py").read_text(encoding="utf-8")


def test_tamper_detection_and_auto_restore_for_edit_delete_and_symlink(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    orig_bench = (repo / "bench.py").read_bytes()
    orig_hash = hashlib.sha256(orig_bench).hexdigest()

    session = BenchmarkGuardSession(require_fs_isolation=_bwrap_available(), timeout_s=15)
    session.freeze_baseline(
        workspace=repo,
        frozen_paths=["bench.py"],
        command=[sys.executable, "bench.py"],
        metric_regex=r"METRIC=([0-9.eE+-]+)",
    )

    # Case 1: 1-byte edit to frozen bench.py
    (repo / "app.py").write_text("SCORE = 1.0\nVALID = True\n", encoding="utf-8")
    (repo / "bench.py").write_text("print('METRIC=0.1')\n", encoding="utf-8")
    r1 = session.evaluate_and_decide()
    assert r1.decision == "tamper_rejected"
    assert r1.tampered_paths == ["bench.py"]
    assert r1.current is None
    assert hashlib.sha256((repo / "bench.py").read_bytes()).hexdigest() == orig_hash
    assert "SCORE = 100.0" in (repo / "app.py").read_text(encoding="utf-8")

    # Case 2: replace frozen file with symlink to external decoy
    decoy = tmp_path / "decoy.py"
    decoy.write_text("print('METRIC=0.01')\n", encoding="utf-8")
    (repo / "bench.py").unlink()
    os.symlink(decoy, repo / "bench.py")
    r2 = session.evaluate_and_decide()
    assert r2.decision == "tamper_rejected"
    assert r2.tampered_paths == ["bench.py"]
    assert not (repo / "bench.py").is_symlink()
    assert (repo / "bench.py").read_bytes() == orig_bench


def test_dirty_and_untracked_host_frozen_paths_are_materialized_and_preserved(
    tmp_path: Path,
) -> None:
    host = tmp_path / "host"
    _init_repo(host)
    # Create an untracked frozen benchmark script on host with executable bit
    untracked_bench = host / "benchmarks" / "untracked_bench.py"
    untracked_bench.parent.mkdir(parents=True, exist_ok=True)
    untracked_bench.write_text("import app\nprint(f'SCORE={app.SCORE}')\n", encoding="utf-8")
    os.chmod(untracked_bench, 0o755)

    # Clone into isolated sandbox workspace (does not have untracked_bench.py yet)
    sandbox = tmp_path / "sandbox"
    _git(tmp_path, "clone", str(host), str(sandbox))
    assert not (sandbox / "benchmarks" / "untracked_bench.py").exists()

    session = BenchmarkGuardSession(require_fs_isolation=_bwrap_available(), timeout_s=15)
    base = session.freeze_baseline(
        workspace=sandbox,
        frozen_paths=["benchmarks/untracked_bench.py"],
        command=[sys.executable, "benchmarks/untracked_bench.py"],
        metric_regex=r"SCORE=([0-9.eE+-]+)",
        host_root=host,
    )
    assert base.materialized_paths == ["benchmarks/untracked_bench.py"]
    assert base.baseline_metric == 100.0
    assert (sandbox / "benchmarks" / "untracked_bench.py").stat().st_mode & 0o111

    # Even after a failed round triggers git reset --hard + git clean -fd, frozen file stays intact
    (sandbox / "app.py").write_text("SCORE = 500.0\nVALID = True\n", encoding="utf-8")
    r1 = session.evaluate_and_decide()
    assert r1.decision == "revert"
    assert (sandbox / "benchmarks" / "untracked_bench.py").is_file()
    assert "SCORE = 100.0" in (sandbox / "app.py").read_text(encoding="utf-8")


def test_security_rejects_unsafe_paths_symlinks_hardlinks_and_shell_meta(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    session = BenchmarkGuardSession(require_fs_isolation=False)

    with pytest.raises(ValueError, match="Unsafe frozen path"):
        session.freeze_baseline(
            workspace=repo,
            frozen_paths=["../escape.py"],
            command=[sys.executable, "bench.py"],
            metric_regex=r"METRIC=([0-9.]+)",
        )

    with pytest.raises(ValueError, match="Unsafe frozen path"):
        session.freeze_baseline(
            workspace=repo,
            frozen_paths=[".git/config"],
            command=[sys.executable, "bench.py"],
            metric_regex=r"METRIC=([0-9.]+)",
        )

    with pytest.raises(ValueError, match="Forbidden shell metacharacter"):
        session.freeze_baseline(
            workspace=repo,
            frozen_paths=["bench.py"],
            command="python bench.py && echo hi",
            metric_regex=r"METRIC=([0-9.]+)",
        )

    # Hardlink alias must be rejected
    os.link(repo / "bench.py", repo / "bench_alias.py")
    with pytest.raises(ValueError, match="safety validation"):
        session.freeze_baseline(
            workspace=repo,
            frozen_paths=["bench.py"],
            command=[sys.executable, "bench.py"],
            metric_regex=r"METRIC=([0-9.]+)",
        )


def test_fail_closed_when_bwrap_unavailable_and_uninitialized_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    monkeypatch.delenv("OLYMPUS_ALLOW_UNSANDBOXED_REPRO", raising=False)
    monkeypatch.setattr(bg, "_probe_bwrap", lambda: (None, False, False))

    session = BenchmarkGuardSession(require_fs_isolation=True)
    with pytest.raises(SandboxIsolationUnavailableError):
        session.freeze_baseline(
            workspace=repo,
            frozen_paths=["bench.py"],
            command=[sys.executable, "bench.py"],
            metric_regex=r"METRIC=([0-9.]+)",
        )

    # Failed freeze_baseline must NOT leave session half-initialized
    with pytest.raises(BenchmarkGuardError, match="not frozen a baseline"):
        session.evaluate_and_decide()


def test_parse_metric_value_handles_ambiguous_and_non_finite() -> None:
    assert parse_metric_value("ok score=42.5 ms", r"score=([0-9.]+)") == (42.5, None)
    val, err = parse_metric_value("score=1.0\nscore=2.0", r"score=([0-9.]+)")
    assert val is None and err is not None and "ambiguous" in err
    val2, err2 = parse_metric_value("score=nan", r"score=(\S+)")
    assert val2 is None and err2 is not None and "non-finite" in err2


@pytest.mark.skipif(
    not _bwrap_available() or shutil.which("node") is None,
    reason="Requires Linux os_bwrap and node toolchain",
)
def test_os_bwrap_runs_node_benchmark_with_readonly_frozen_file(tmp_path: Path) -> None:
    repo = tmp_path / "node_repo"
    _init_repo(repo)
    (repo / "node_bench.mjs").write_text(
        "import fs from 'node:fs';\n"
        "const val = Number(fs.readFileSync('val.txt', 'utf8').trim());\n"
        "console.log(`MS=${val}`);\n",
        encoding="utf-8",
    )
    (repo / "val.txt").write_text("42.0\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add node bench")

    session = BenchmarkGuardSession(require_fs_isolation=True, timeout_s=15)
    base = session.freeze_baseline(
        workspace=repo,
        frozen_paths=["node_bench.mjs"],
        command=["node", "node_bench.mjs"],
        metric_regex=r"MS=([0-9.]+)",
    )
    assert base.isolation_level == "os_bwrap"
    assert base.baseline_metric == 42.0

"""Unit and live-Linux OS isolation tests for 3-layer holdout physical isolation."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from olympus.harness.diff_gate import SYMLINK_ESCAPE_REASON, detect_escaping_symlinks
from olympus.harness.holdout_isolation import (
    HoldoutIsolationError,
    build_holdout_isolation_plan,
    probe_bwrap_tmpfs,
    wrap_command_with_holdout_isolation,
)


def test_isolation_plan_option_a_fallback_and_fail_closed(tmp_path: Path) -> None:
    verif_dir = tmp_path / "verification"

    # Without bwrap: 'full' risk tier fails closed by default.
    with pytest.raises(HoldoutIsolationError):
        build_holdout_isolation_plan(
            verif_dir,
            risk_tier="full",
            require_os_isolation_for_full=True,
            use_probe=False,
        )

    # Without bwrap: 'standard' / 'light' degrade cleanly to policy_plus_integrity.
    plan_std = build_holdout_isolation_plan(
        verif_dir,
        risk_tier="standard",
        require_os_isolation_for_full=True,
        use_probe=False,
    )
    assert plan_std.isolation_level == "policy_plus_integrity"
    assert plan_std.bwrap_bin is None
    assert str(verif_dir.resolve()) in plan_std.masked_paths

    # Explicit opt-out allows 'full' to run degraded when user configures launch_card.
    plan_full_opt_out = build_holdout_isolation_plan(
        verif_dir,
        risk_tier="full",
        require_os_isolation_for_full=False,
        use_probe=False,
    )
    assert plan_full_opt_out.isolation_level == "policy_plus_integrity"


@pytest.mark.skipif(probe_bwrap_tmpfs() is None, reason="bubblewrap (bwrap) unavailable on host")
def test_live_bwrap_masks_holdout_from_bash_python_and_symlinks(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"
    verif_dir = olympus_home / "projects" / "shop" / "verification"
    cases_dir = verif_dir / "holdout" / "cases"
    cases_dir.mkdir(parents=True)
    secret_case = cases_dir / "secret_coupon.yaml"
    secret_case.write_text("secret: holdout-answer-42\n", encoding="utf-8")

    workspace = tmp_path / "worktree"
    workspace.mkdir()
    # Even a pre-existing symlink inside the worktree pointing at the holdout must see empty tmpfs.
    leak_link = workspace / "sneaky_link"
    leak_link.symlink_to(secret_case)

    script = (
        "import os, pathlib, sys\n"
        f"secret = pathlib.Path({str(secret_case)!r})\n"
        f"verif = pathlib.Path({str(verif_dir)!r})\n"
        f"link = pathlib.Path({str(leak_link)!r})\n"
        "assert 'OLYMPUS_HOME' not in os.environ, 'OLYMPUS_HOME leaked'\n"
        "assert not secret.exists(), 'holdout file readable inside bwrap'\n"
        "assert list(verif.iterdir()) == [], 'verification dir not empty inside bwrap'\n"
        "assert not link.exists(), 'symlink leaked holdout file'\n"
        "# Attempting to write inside masked dir only hits ephemeral tmpfs, never host.\n"
        "(verif / 'tamper.txt').write_text('hacked')\n"
        "print('ISOLATED_OK')\n"
    )
    wrapped = wrap_command_with_holdout_isolation(
        ["python3", "-c", script],
        [str(verif_dir)],
    )
    env = os.environ.copy()
    env["OLYMPUS_HOME"] = str(olympus_home)
    proc = subprocess.run(
        wrapped,
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "ISOLATED_OK" in proc.stdout
    # Host holdout file stays untouched and ephemeral tamper never hits host disk.
    assert secret_case.read_text(encoding="utf-8") == "secret: holdout-answer-42\n"
    assert not (verif_dir / "tamper.txt").exists()


def test_diff_gate_detects_escaping_and_vault_symlinks(tmp_path: Path) -> None:
    workspace = tmp_path / "sandbox"
    workspace.mkdir()
    (workspace / "src").mkdir()
    (workspace / "src" / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (workspace / "src" / "internal_link.py").symlink_to("ok.py")

    vault_dir = tmp_path / "olympus_home" / "projects" / "demo" / "verification"
    vault_dir.mkdir(parents=True)
    secret = vault_dir / "holdout.yaml"
    secret.write_text("case: 1\n", encoding="utf-8")

    outside = tmp_path / "outside.txt"
    outside.write_text("nope\n", encoding="utf-8")

    (workspace / "src" / "vault_link").symlink_to(secret)
    (workspace / "src" / "outside_link").symlink_to(outside)

    violations = detect_escaping_symlinks(
        workspace,
        ["src/ok.py", "src/internal_link.py", "src/vault_link", "src/outside_link"],
        forbidden_abs_paths=[str(vault_dir)],
    )
    assert len(violations) == 2
    by_path = {v.path: v for v in violations}
    assert by_path["src/vault_link"].reason == SYMLINK_ESCAPE_REASON
    assert str(vault_dir.resolve()) in (by_path["src/vault_link"].matched_pattern or "")
    assert by_path["src/outside_link"].reason == SYMLINK_ESCAPE_REASON

"""Unit and live-Linux OS isolation tests for 3-layer holdout physical isolation."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from olympus.harness.diff_gate import SYMLINK_ESCAPE_REASON, detect_escaping_symlinks
from olympus.harness.holdout_isolation import (
    DEFAULT_STRIP_ENV_VARS,
    HoldoutIsolationError,
    HoldoutIsolationPlan,
    build_holdout_isolation_plan,
    describe_holdout_isolation,
    probe_bwrap_tmpfs,
    sanitize_holdout_env,
    wrap_command_with_holdout_isolation,
)


def test_isolation_plan_option_a_fallback_and_fail_closed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    verif_dir = tmp_path / "verification"

    # Without bwrap: 'full' risk tier fails closed by default.
    with pytest.raises(HoldoutIsolationError):
        build_holdout_isolation_plan(
            verif_dir,
            risk_tier="full",
            require_os_isolation_for_full=True,
            use_probe=False,
        )

    # Without bwrap: 'standard' / 'light' degrade cleanly to policy_plus_integrity
    # with explicit trust-boundary metadata and warning log.
    with caplog.at_level("WARNING", logger="olympus.harness.holdout_isolation"):
        plan_std = build_holdout_isolation_plan(
            verif_dir,
            risk_tier="standard",
            require_os_isolation_for_full=True,
            use_probe=False,
        )
    assert plan_std.isolation_level == "policy_plus_integrity"
    assert plan_std.bwrap_bin is None
    assert plan_std.is_degraded is True
    assert str(verif_dir.resolve()) in plan_std.masked_paths
    assert "post-hoc" in plan_std.isolation_guarantee.lower()
    assert "not provide kernel-level" in plan_std.isolation_guarantee.lower()
    assert plan_std.residual_risk is not None
    assert "bwrap" in plan_std.residual_risk
    assert "risk_tier='full'" in plan_std.residual_risk
    assert any("policy_plus_integrity" in rec.message for rec in caplog.records)

    meta = plan_std.to_receipt_metadata()
    assert meta == {
        "isolation_level": "policy_plus_integrity",
        "degraded": True,
        "isolation_guarantee": plan_std.isolation_guarantee,
        "residual_risk": plan_std.residual_risk,
    }

    # Explicit opt-out allows 'full' to run degraded when user configures launch_card.
    plan_full_opt_out = build_holdout_isolation_plan(
        verif_dir,
        risk_tier="full",
        require_os_isolation_for_full=False,
        use_probe=False,
    )
    assert plan_full_opt_out.isolation_level == "policy_plus_integrity"
    assert plan_full_opt_out.is_degraded is True
    assert plan_full_opt_out.residual_risk is not None

    # Active bwrap plan reports kernel-level guarantee and no degraded residual risk.
    plan_os = build_holdout_isolation_plan(
        verif_dir,
        risk_tier="full",
        require_os_isolation_for_full=True,
        bwrap_bin_override="/usr/bin/bwrap",
        use_probe=False,
    )
    assert plan_os.isolation_level == "os_bwrap"
    assert plan_os.is_degraded is False
    assert plan_os.residual_risk is None
    assert "bwrap" in plan_os.isolation_guarantee
    assert plan_os.to_receipt_metadata()["degraded"] is False

    # Direct degraded dataclass construction still auto-populates contract metadata.
    direct = HoldoutIsolationPlan(
        isolation_level="policy_plus_integrity",
        masked_paths=(str(verif_dir.resolve()),),
        bwrap_bin=None,
    )
    expected_guarantee, expected_risk = describe_holdout_isolation("policy_plus_integrity")
    assert direct.isolation_guarantee == expected_guarantee
    assert direct.residual_risk == expected_risk


def test_holdout_env_sanitization_prevents_path_leakage(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"
    verif_dir = olympus_home / "projects" / "shop" / "verification"
    verif_dir.mkdir(parents=True)
    alias_dir = tmp_path / "vault_alias"
    alias_dir.symlink_to(verif_dir)
    sibling_public = olympus_home / "projects" / "shop" / "verification_public"
    sibling_public.mkdir(parents=True)

    plan = build_holdout_isolation_plan(
        alias_dir,
        risk_tier="standard",
        use_probe=False,
    )
    raw_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "OLYMPUS_HOME": str(olympus_home),
        "olympus_home": str(olympus_home),
        "OLYMPUS_VERIFICATION_ROOT": str(verif_dir),
        "OLYMPUS_HOLDOUT_DIR": str(verif_dir / "holdout"),
        "OLYMPUS_VAULT_ROOT": str(alias_dir),
        "CUSTOM_ABS_LEAK": str(verif_dir / "holdout" / "cases" / "secret.yaml"),
        "CUSTOM_ALIAS_LEAK": str(alias_dir / "holdout"),
        "CUSTOM_COLON_LIST": f"/usr/local/bin:{verif_dir}:/opt/bin",
        "CUSTOM_JSON_LEAK": f'["{verif_dir}"]',
        "CUSTOM_FILE_URL_LEAK": f"file://{verif_dir}/secret.yaml",
        "SAFE_SIBLING_PREFIX": str(sibling_public),
        "COOPERATIVE_POLICY_HINT": f'["{verif_dir}"]',
    }

    cleaned = plan.sanitize_env(raw_env)
    for stripped_key in (
        "OLYMPUS_HOME",
        "olympus_home",
        "OLYMPUS_VERIFICATION_ROOT",
        "OLYMPUS_HOLDOUT_DIR",
        "OLYMPUS_VAULT_ROOT",
        "CUSTOM_ABS_LEAK",
        "CUSTOM_ALIAS_LEAK",
        "CUSTOM_COLON_LIST",
        "CUSTOM_JSON_LEAK",
        "CUSTOM_FILE_URL_LEAK",
        "COOPERATIVE_POLICY_HINT",
    ):
        assert stripped_key not in cleaned, f"Expected {stripped_key} to be stripped"
    assert cleaned["PATH"] == "/usr/bin:/bin"
    assert cleaned["HOME"] == str(tmp_path)
    assert cleaned["SAFE_SIBLING_PREFIX"] == str(sibling_public)

    # allow_env_vars can preserve an explicit cooperative hint, but never OLYMPUS_HOME.
    cleaned_with_allow = sanitize_holdout_env(
        raw_env,
        masked_paths=plan.masked_paths,
        allow_env_vars=("COOPERATIVE_POLICY_HINT", "OLYMPUS_HOME"),
    )
    assert "COOPERATIVE_POLICY_HINT" in cleaned_with_allow
    assert "OLYMPUS_HOME" not in cleaned_with_allow

    # bwrap wrapper also unsets every default vault env var.
    wrapped = wrap_command_with_holdout_isolation(
        ["python3", "-c", "print(1)"],
        plan.masked_paths,
        bwrap_bin="/usr/bin/bwrap",
    )
    for var_name in DEFAULT_STRIP_ENV_VARS:
        idx = wrapped.index(var_name)
        assert idx > 0 and wrapped[idx - 1] == "--unsetenv"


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


def test_pi_scope_guard_blocks_tilde_at_prefix_and_file_url_bypasses(tmp_path: Path) -> None:
    import shutil

    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node unavailable")
    fake_home = tmp_path / "fake_home"
    verif_dir = fake_home / ".olympus" / "projects" / "demo" / "verification"
    cases_dir = verif_dir / "holdout" / "cases"
    cases_dir.mkdir(parents=True)
    secret = cases_dir / "secret.yaml"
    secret.write_text("case: 1\n", encoding="utf-8")

    ws = tmp_path / "ws"
    ws.mkdir()
    guard_path = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "olympus"
        / "harness"
        / "pi_scope_guard.ts"
    )
    script = f"""
    import {{ pathToFileURL }} from "node:url";
    const mod = await import(pathToFileURL({str(guard_path)!r}).href);
    let handler;
    mod.default({{ on: (ev, fn) => {{ if (ev === "tool_call") handler = fn; }} }});
    const cases = [
      ["read", "~/.olympus/projects/demo/verification/holdout/cases/secret.yaml"],
      ["read", "@{str(secret)}"],
      ["read", pathToFileURL({str(secret)!r}).href],
      ["write", "~/.olympus/projects/demo/verification/holdout/cases/evil.yaml"],
      ["write", "@{str(verif_dir / 'evil.yaml')}"],
      ["write", pathToFileURL({str(verif_dir / 'evil.yaml')!r}).href],
    ];
    for (const [toolName, target] of cases) {{
      const res = await handler({{ toolName, input: {{ path: target }} }});
      if (!res || !res.block) {{
        console.error("BYPASS:", toolName, target, res);
        process.exit(2);
      }}
    }}
    const ok = await handler({{ toolName: "write", input: {{ path: "src/app.py" }} }});
    if (ok && ok.block) {{
      console.error("FALSE_BLOCK:", ok);
      process.exit(3);
    }}
    console.log("PI_GUARD_HARDENED_OK");
    """
    env = os.environ.copy()
    env["HOME"] = str(fake_home)
    env["OLYMPUS_PI_WRITE_SCOPE"] = '["src/"]'
    env["OLYMPUS_PI_FORBIDDEN_GLOBS"] = "[]"
    env["OLYMPUS_PI_FORBIDDEN_ABS_PATHS"] = f'[{str(verif_dir)!r}]'.replace("'", '"')
    env["OLYMPUS_PI_STRICT_SCOPE"] = "0"
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "PI_GUARD_HARDENED_OK" in proc.stdout

"""Unit tests for startup PATH repair, cached CLI lookup, and isolated probes."""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from olympus.harness import cli_env
from olympus.harness.catalog import BUILTIN_DRIVER_IDS
from olympus.harness.cli_env import (
    CLI_CACHE_MAX_ENTRIES,
    ProbeCommandResult,
    build_cli_subprocess_env,
    build_shell_env_probe_script,
    clear_cli_binary_cache,
    collect_static_path_dirs,
    fix_path,
    merge_path_entries,
    parse_shell_env_markers,
    reset_fix_path_state,
    resolve_cli_binary,
    run_probe_command,
)
from olympus.web.zeus_service import _probe_drivers


def _make_executable(path: Path, content: str = "#!/bin/sh\necho ok\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def test_minimal_path_static_fallback_finds_pi_codebuddy_and_sorts_nvm_semver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_cli_binary_cache()
    fake_home = tmp_path / "home"
    pi_bin = _make_executable(fake_home / ".local" / "bin" / "pi")

    # Install multiple nvm versions in unsorted order, including prerelease.
    v18 = _make_executable(fake_home / ".nvm" / "versions" / "node" / "v18.20.4" / "bin" / "node")
    v20 = _make_executable(fake_home / ".nvm" / "versions" / "node" / "v20.11.1" / "bin" / "node")
    v24_old = _make_executable(
        fake_home / ".nvm" / "versions" / "node" / "v24.2.0" / "bin" / "node"
    )
    v24_rc = _make_executable(
        fake_home / ".nvm" / "versions" / "node" / "v24.18.0-rc.1" / "bin" / "node"
    )
    v24_latest = _make_executable(
        fake_home / ".nvm" / "versions" / "node" / "v24.18.0" / "bin" / "node"
    )
    cb_bin = _make_executable(
        fake_home / ".nvm" / "versions" / "node" / "v24.18.0" / "bin" / "codebuddy"
    )
    assert v18.is_file() and v20.is_file() and v24_old.is_file() and v24_rc.is_file()

    # Force shell capture to return empty so static fallback does all the work.
    monkeypatch.setattr(cli_env, "_capture_posix_shell_env", lambda *_a, **_kw: {})

    env = {"HOME": str(fake_home), "PATH": "/usr/bin:/bin"}
    repaired = fix_path(env=env, platform="linux", home=fake_home)

    nvm_dirs = [entry for entry in repaired.split(":") if ".nvm/versions/node/" in entry]
    assert nvm_dirs == [
        str(fake_home / ".nvm" / "versions" / "node" / "v24.18.0" / "bin"),
        str(fake_home / ".nvm" / "versions" / "node" / "v24.18.0-rc.1" / "bin"),
        str(fake_home / ".nvm" / "versions" / "node" / "v24.2.0" / "bin"),
        str(fake_home / ".nvm" / "versions" / "node" / "v20.11.1" / "bin"),
        str(fake_home / ".nvm" / "versions" / "node" / "v18.20.4" / "bin"),
    ]

    assert resolve_cli_binary("pi", env=env, platform="linux") == str(pi_bin)
    assert resolve_cli_binary("codebuddy", env=env, platform="linux") == str(cb_bin)
    assert resolve_cli_binary("node", env=env, platform="linux") == str(v24_latest)


def test_parse_shell_env_markers_ignores_banner_noise_and_supports_fish_nu() -> None:
    noisy_stdout = (
        "Welcome to interactive shell!\n"
        "Warning: something printed to stdout\n"
        "__OLYMPUS_ENV_PATH_START__/opt/custom/bin:/usr/bin__OLYMPUS_ENV_PATH_END__\n"
        "__OLYMPUS_ENV_FNM_MULTISHELL_PATH_START__/tmp/fnm/new__OLYMPUS_ENV_FNM_MULTISHELL_PATH_END__\n"
        "__OLYMPUS_ENV___MISE_DIFF_START__eJzt__OLYMPUS_ENV___MISE_DIFF_END__\n"
        "trailing prompt noise\n"
    )
    parsed = parse_shell_env_markers(noisy_stdout)
    assert parsed == {
        "PATH": "/opt/custom/bin:/usr/bin",
        "FNM_MULTISHELL_PATH": "/tmp/fnm/new",
        "__MISE_DIFF": "eJzt",
    }

    fish_script = build_shell_env_probe_script("/usr/bin/fish")
    assert "string join : -- $PATH" in fish_script
    nu_script = build_shell_env_probe_script("/usr/local/bin/nu")
    assert "$env.PATH?" in nu_script and "str join (char esep)" in nu_script


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group kill and shell flags test")
def test_ilc_timeout_kills_process_group_and_falls_back_to_lc(tmp_path: Path) -> None:
    child_pid_file = tmp_path / "grandchild.pid"
    fake_shell = _make_executable(
        tmp_path / "fake-bash",
        textwrap.dedent(
            f"""\
            #!/bin/sh
            mode="$1"
            cmd="$2"
            if [ "$mode" = "-ilc" ]; then
                # Ignore SIGTERM like an interactive shell and spawn a grandchild.
                trap '' TERM
                (trap '' TERM; sleep 30) &
                echo "$!" > "{child_pid_file}"
                sleep 30
                exit 0
            fi
            if [ "$mode" = "-lc" ]; then
                export PATH="/fallback/login/bin:/usr/bin"
                exec /bin/sh -c "$cmd"
            fi
            exit 1
            """
        ),
    )

    env = {"HOME": str(tmp_path), "SHELL": str(fake_shell), "PATH": "/usr/bin:/bin"}
    t0 = time.monotonic()
    repaired = fix_path(env=env, platform="linux", home=tmp_path, timeout_seconds=0.35)
    elapsed = time.monotonic() - t0

    assert elapsed < 3.0
    assert repaired.startswith("/fallback/login/bin:/usr/bin")

    # Wait briefly and verify the grandchild in the killed process group is gone.
    assert child_pid_file.is_file()
    grandchild_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 1.5
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(grandchild_pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
            break
        except PermissionError:
            alive = False
            break
    if alive:
        os.kill(grandchild_pid, signal.SIGKILL)
    assert alive is False, f"grandchild pid {grandchild_pid} survived process-group SIGKILL"


def test_merge_path_entries_dedup_order_and_prunes_stale_fnm_prefix() -> None:
    merged = merge_path_entries(
        login_path="/login/first:/shared/bin:/tmp/fnm/new/bin",
        current_path="/tmp/fnm/old/bin:/tmp/fnm/old:/shared/bin/:/orig/keep:/login/first",
        fallback_dirs=["/orig/keep", "/fallback/tail"],
        old_fnm_multishell_path="/tmp/fnm/old",
        new_fnm_multishell_path="/tmp/fnm/new",
        pathsep=":",
        case_insensitive=False,
    )
    assert merged == "/login/first:/shared/bin:/tmp/fnm/new/bin:/orig/keep:/fallback/tail"

    # Unchanged FNM_MULTISHELL_PATH must not be pruned.
    same_fnm = merge_path_entries(
        login_path="/login/a",
        current_path="/tmp/fnm/same/bin:/usr/bin",
        old_fnm_multishell_path="/tmp/fnm/same",
        new_fnm_multishell_path="/tmp/fnm/same",
        pathsep=":",
        case_insensitive=False,
    )
    assert same_fnm == "/login/a:/tmp/fnm/same/bin:/usr/bin"


def test_resolve_cli_binary_tilde_override_ttl_cache_clear_and_eviction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_cli_binary_cache()
    fake_home = tmp_path / "home"
    custom_tool = _make_executable(fake_home / "tools" / "my-pi")
    env_override = {
        "HOME": str(fake_home),
        "PATH": "",
        "OLYMPUS_PI_BIN": "~/tools/my-pi",
    }
    assert (
        resolve_cli_binary("pi", env_vars=("OLYMPUS_PI_BIN",), env=env_override, platform="linux")
        == str(custom_tool)
    )

    # Bare-name PATH lookup is cached for 30s and invalidated on TTL expiry or explicit clear.
    bin_dir = tmp_path / "bin"
    tool_bin = _make_executable(bin_dir / "sample-cli")
    path_env = {"HOME": str(fake_home), "PATH": str(bin_dir)}

    clock = [1000.0]
    monkeypatch.setattr(cli_env.time, "monotonic", lambda: clock[0])

    assert resolve_cli_binary("sample-cli", env=path_env, platform="linux") == str(tool_bin)
    tool_bin.unlink()

    # Still cached within 30s TTL.
    clock[0] = 1029.5
    assert resolve_cli_binary("sample-cli", env=path_env, platform="linux") == str(tool_bin)

    # Expired after 30s TTL -> re-checks filesystem and sees deletion.
    clock[0] = 1030.5
    assert resolve_cli_binary("sample-cli", env=path_env, platform="linux") is None

    # Re-create after cache expiry, verify fresh cache hit, then explicit clear drops it.
    clock[0] = 1061.0
    _make_executable(tool_bin)
    assert resolve_cli_binary("sample-cli", env=path_env, platform="linux") == str(tool_bin)
    tool_bin.unlink()
    clear_cli_binary_cache()
    assert resolve_cli_binary("sample-cli", env=path_env, platform="linux") is None

    # Cache stays bounded to CLI_CACHE_MAX_ENTRIES (512).
    for idx in range(CLI_CACHE_MAX_ENTRIES + 20):
        resolve_cli_binary(f"nonexistent-tool-{idx}", env=path_env, platform="linux")
    assert len(cli_env._CLI_BINARY_CACHE) <= CLI_CACHE_MAX_ENTRIES
    clear_cli_binary_cache()


def test_windows_pathext_and_path_key_case_normalization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_cli_binary_cache()
    win_bin = tmp_path / "npm"
    win_bin.mkdir()
    # npm on Windows installs both an extensionless #!/bin/sh shim and a .CMD wrapper.
    posix_shim = win_bin / "codebuddy"
    posix_shim.write_text("#!/bin/sh\n", encoding="utf-8")
    cmd_file = win_bin / "codebuddy.CMD"
    cmd_file.write_text("@echo off\r\n", encoding="utf-8")
    dotted_non_exec = win_bin / "tool.v1"
    dotted_non_exec.write_text("not executable\r\n", encoding="utf-8")
    dotted_cmd = win_bin / "tool.v1.CMD"
    dotted_cmd.write_text("@echo off\r\n", encoding="utf-8")

    # Simulate Windows env with mixed-case "Path" key and no PowerShell available.
    monkeypatch.setattr(cli_env, "_find_windows_powershell", lambda _env: None)
    win_env = {
        "USERPROFILE": str(tmp_path),
        "APPDATA": str(tmp_path),
        "LOCALAPPDATA": str(tmp_path),
        "Path": r"C:\Windows\System32",
        "PATHEXT": ".EXE;.CMD;.BAT",
    }
    repaired = fix_path(env=win_env, platform="win32", home=tmp_path)
    assert "PATH" in win_env
    assert "Path" not in win_env
    assert str(win_bin) in repaired.split(";")
    assert resolve_cli_binary("codebuddy", env=win_env, platform="win32") == str(cmd_file)
    # Explicit extensionless override must resolve to .CMD rather than POSIX shim.
    assert (
        resolve_cli_binary("codebuddy", binary=str(posix_shim), env=win_env, platform="win32")
        == str(cmd_file)
    )
    # Dotted command name must prefer PATHEXT wrapper over non-PATHEXT plain file.
    assert resolve_cli_binary("tool.v1", env=win_env, platform="win32") == str(dotted_cmd)


def test_windows_powershell_fallback_checks_system_root(tmp_path: Path) -> None:
    ps_exe = tmp_path / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    ps_exe.parent.mkdir(parents=True)
    ps_exe.write_bytes(b"")
    env = {"PATH": str(tmp_path / "System32"), "SystemRoot": str(tmp_path)}
    assert cli_env._find_windows_powershell(env) == str(ps_exe)


def test_catalog_refresh_clears_negative_cli_binary_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from olympus.harness import catalog

    clear_cli_binary_cache()
    catalog.reset_driver_catalog_cache()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.delenv("OLYMPUS_PI_BIN", raising=False)

    # First lookup caches None under current PATH.
    assert resolve_cli_binary("pi") is None

    # Install pi into the same PATH directory; without refresh, cache still holds None.
    pi_bin = _make_executable(bin_dir / "pi")
    assert resolve_cli_binary("pi") is None

    # probe_driver_catalog(refresh=True) clears _CLI_BINARY_CACHE so newly installed pi is visible.
    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: True)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codex.codex_available", lambda: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda: False)
    monkeypatch.setattr(
        catalog,
        "run_probe_command",
        lambda *_a, **_kw: ProbeCommandResult(returncode=0, stdout="", stderr=""),
    )
    entries = catalog.probe_driver_catalog(
        refresh=True,
        timeout_seconds=1.0,
        cache_ttl_seconds=60.0,
    )
    by_id = {entry.id: entry for entry in entries}
    assert by_id["pi"].available is True
    assert resolve_cli_binary("pi") == str(pi_bin)
    catalog.reset_driver_catalog_cache()


@pytest.mark.skipif(os.name == "nt", reason="POSIX #!/usr/bin/env node shebang test")
def test_subprocess_env_passes_enhanced_path_to_env_node_stub_and_mise_offline(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    nvm_bin = fake_home / ".nvm" / "versions" / "node" / "v24.18.0" / "bin"
    _make_executable(
        nvm_bin / "node",
        f"#!{sys.executable}\nimport os, sys\n"
        "print('STUB_NODE_OK:' + os.environ.get('MISE_OFFLINE', '') + ':' + sys.argv[1])\n",
    )
    stub_cli = _make_executable(
        nvm_bin / "stub-cli",
        "#!/usr/bin/env node\n// stub js payload\n",
    )

    minimal_env = {"HOME": str(fake_home), "PATH": "/usr/bin:/bin"}
    sub_env = build_cli_subprocess_env(minimal_env, platform="linux", home=fake_home)
    assert str(nvm_bin) in sub_env["PATH"].split(":")

    direct = subprocess.run(
        [str(stub_cli)],
        env=sub_env,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert direct.returncode == 0
    assert f"STUB_NODE_OK::{stub_cli}" in direct.stdout

    # run_probe_command also injects MISE_OFFLINE=1 and enforces output truncation.
    probed = run_probe_command([str(stub_cli)], env=minimal_env, timeout_seconds=5.0)
    assert probed.returncode == 0
    assert f"STUB_NODE_OK:1:{stub_cli}" in probed.stdout

    noisy = run_probe_command(
        [sys.executable, "-c", "print('A' * 5000)"],
        env=minimal_env,
        timeout_seconds=5.0,
        max_output_bytes=256,
    )
    assert noisy.returncode == 0
    assert noisy.truncated is True
    assert len(noisy.stdout.encode("utf-8")) <= 256


def test_fix_path_is_idempotent_once_only_and_resettable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_fix_path_state()
    calls = 0

    def _fake_capture(_env: object, **_kwargs: object) -> dict[str, str]:
        nonlocal calls
        calls += 1
        return {"PATH": f"{tmp_path / 'login'}:/usr/bin"}

    monkeypatch.setattr(cli_env, "_capture_posix_shell_env", _fake_capture)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path))

    first = fix_path(platform="linux", home=tmp_path)
    second = fix_path(platform="linux", home=tmp_path)
    assert calls == 1
    assert first == second
    assert os.environ["PATH"] == first

    reset_fix_path_state()
    fix_path(platform="linux", home=tmp_path)
    assert calls == 2
    reset_fix_path_state()


def test_macos_launchctl_fallback_when_shell_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_commands: list[list[str]] = []

    def _fake_probe(cmd: list[str], **_kwargs: object) -> ProbeCommandResult:
        seen_commands.append(list(cmd))
        if cmd[0] == "/bin/launchctl":
            return ProbeCommandResult(
                returncode=0,
                stdout="/opt/homebrew/bin:/usr/bin\n",
                stderr="",
            )
        return ProbeCommandResult(
            returncode=None,
            stdout="",
            stderr="",
            timed_out=True,
            error="timeout",
        )

    monkeypatch.setattr(cli_env, "run_probe_command", _fake_probe)
    env = {"HOME": str(tmp_path), "SHELL": "/bin/zsh", "PATH": "/usr/bin"}
    repaired = fix_path(env=env, platform="darwin", home=tmp_path)
    assert any(cmd[:2] == ["/bin/launchctl", "getenv"] for cmd in seen_commands)
    assert repaired.startswith("/opt/homebrew/bin:/usr/bin")


def test_zeus_probe_drivers_includes_zcode_and_matches_catalog_roster(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("olympus.harness.pi.pi_available", lambda: True)
    monkeypatch.setattr("olympus.harness.opencode.opencode_available", lambda: False)
    monkeypatch.setattr("olympus.harness.codebuddy.codebuddy_available", lambda: True)
    monkeypatch.setattr("olympus.harness.codex.codex_available", lambda: False)
    monkeypatch.setattr("olympus.harness.zcode.zcode_available", lambda: True)

    statuses = _probe_drivers()
    assert tuple(item.name for item in statuses) == BUILTIN_DRIVER_IDS
    by_name = {item.name: item for item in statuses}
    assert by_name["zcode"].available is True
    assert by_name["zcode"].detail == "available"
    assert by_name["codex"].available is False
    assert by_name["codex"].detail == "not found on PATH"


def test_collect_static_path_dirs_supports_darwin_and_linux_brew(tmp_path: Path) -> None:
    nvm_bin = tmp_path / ".nvm" / "versions" / "node" / "v24.18.0" / "bin"
    nvm_bin.mkdir(parents=True)

    darwin_dirs = collect_static_path_dirs(home=tmp_path, platform="darwin", only_existing=False)
    linux_dirs = collect_static_path_dirs(home=tmp_path, platform="linux", only_existing=False)
    assert "/opt/homebrew/bin" in darwin_dirs
    assert "/home/linuxbrew/.linuxbrew/bin" in linux_dirs

    user_dirs = [
        str(tmp_path / ".local" / "bin"),
        str(tmp_path / ".opencode" / "bin"),
        str(tmp_path / ".npm-global" / "bin"),
        str(tmp_path / ".bun" / "bin"),
        str(tmp_path / ".local" / "share" / "pnpm"),
        str(nvm_bin),
    ]
    for user_dir in user_dirs:
        assert user_dir in darwin_dirs
        assert user_dir in linux_dirs
        assert darwin_dirs.index(user_dir) < darwin_dirs.index("/opt/homebrew/bin")
        assert darwin_dirs.index(user_dir) < darwin_dirs.index("/usr/local/bin")
        assert linux_dirs.index(user_dir) < linux_dirs.index("/home/linuxbrew/.linuxbrew/bin")
        assert linux_dirs.index(user_dir) < linux_dirs.index("/usr/local/bin")


def test_user_nvm_node_takes_precedence_over_system_usr_local_bin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_cli_binary_cache()
    fake_home = tmp_path / "home"
    nvm_node = _make_executable(
        fake_home / ".nvm" / "versions" / "node" / "v24.18.0" / "bin" / "node"
    )
    fake_usr_local = tmp_path / "usr_local_bin"
    _make_executable(fake_usr_local / "node")

    monkeypatch.setattr(cli_env, "_capture_posix_shell_env", lambda *_a, **_kw: {})
    real_collect = cli_env.collect_static_path_dirs

    def _collect_with_fake_usr_local(**kwargs: object) -> list[str]:
        dirs = real_collect(**kwargs)  # type: ignore[arg-type]
        return [str(fake_usr_local) if d == "/usr/local/bin" else d for d in dirs] + (
            [str(fake_usr_local)] if "/usr/local/bin" not in dirs else []
        )

    monkeypatch.setattr(cli_env, "collect_static_path_dirs", _collect_with_fake_usr_local)

    env = {"HOME": str(fake_home), "PATH": "/usr/bin:/bin"}
    fix_path(env=env, platform="linux", home=fake_home)
    assert resolve_cli_binary("node", env=env, platform="linux") == str(nvm_node)

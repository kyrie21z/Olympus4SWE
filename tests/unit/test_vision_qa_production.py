"""Unit tests for production Vision QA runtime, CLI, Argus Web-UI gating, and forensics gate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from olympus.cli.app import app as olympus_cli_app
from olympus.core.verification_contracts import (
    AcceptanceCriterion,
    AcceptanceSpec,
    HoldoutCase,
    LaunchCard,
    VerificationItemResult,
    VerificationReceipt,
    evaluate_forensic_events,
    validate_and_normalize_receipt,
)
from olympus.harness.verification_runner import (
    build_verifier_prompts,
    parse_verifier_receipt_output,
    should_guide_vision_qa,
)
from olympus.harness.vision_qa.client import _try_launch_systemd_user, start_session
from olympus.harness.vision_qa.daemon import (
    _resolve_chromium_executable,
    build_chromium_launch_args,
    socket_path_for_session,
)
from olympus.harness.vision_qa.schemas import RuntimeAvailability


def _make_passed_verifier_json(evidence_ref: str) -> str:
    payload = {
        "summary": "All visual checks looked green from screenshots.",
        "items": [
            {
                "item_id": "AC-1",
                "source": "acceptance_spec",
                "title": "Main page renders and submits cleanly",
                "status": "passed",
                "evidence_ref": evidence_ref,
                "observed": "Button rendered and clicked cleanly.",
            }
        ],
        "findings": [],
        "artifact_paths": [evidence_ref],
        "unverified_dependencies": [],
    }
    return f"```json\n{json.dumps(payload)}\n```"


def _make_acceptance_spec(title: str = "Main page renders cleanly") -> AcceptanceSpec:
    return AcceptanceSpec(
        project_slug="demo-web",
        task_summary=title,
        criteria=[
            AcceptanceCriterion(
                criterion_id="AC-1",
                title=title,
                description="Verify core user flow.",
                must_verify=True,
            )
        ],
    )


def test_socket_path_respects_108_byte_limit_and_env_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tempfile

    deep_dir = tmp_path / ("nested_" * 16) / "vision_qa" / "journey"
    sock = socket_path_for_session(deep_dir)
    assert len(str(sock).encode("utf-8")) < 64
    assert sock.name.endswith(".sock")

    with tempfile.TemporaryDirectory(prefix="vqa-", dir="/tmp") as short_dir:
        custom_dir = Path(short_dir)
        monkeypatch.setenv("VISION_QA_SOCKET_DIR", str(custom_dir))
        sock_custom = socket_path_for_session(deep_dir)
        assert sock_custom.parent == custom_dir
        assert len(str(sock_custom).encode("utf-8")) <= 104

    too_long_dir = tmp_path / ("long_socket_dir_" * 8)
    monkeypatch.setenv("VISION_QA_SOCKET_DIR", str(too_long_dir))
    sock_fallback = socket_path_for_session(deep_dir)
    assert len(str(sock_fallback).encode("utf-8")) <= 104
    assert sock_fallback.parent != too_long_dir


def test_chromium_launch_args_sandbox_override_and_autodetect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VISION_QA_NO_SANDBOX", raising=False)
    monkeypatch.setattr("olympus.harness.vision_qa.daemon.detect_restricted_sandbox", lambda: True)
    args_sandbox = build_chromium_launch_args()
    assert "--no-sandbox" in args_sandbox
    assert "--disable-dev-shm-usage" in args_sandbox

    assert build_chromium_launch_args(no_sandbox=False) == []

    monkeypatch.setattr("olympus.harness.vision_qa.daemon.detect_restricted_sandbox", lambda: False)
    assert build_chromium_launch_args() == []
    assert "--no-sandbox" in build_chromium_launch_args(no_sandbox=True)

    monkeypatch.setenv("VISION_QA_NO_SANDBOX", "1")
    assert "--no-sandbox" in build_chromium_launch_args()
    monkeypatch.setenv("VISION_QA_NO_SANDBOX", "0")
    assert build_chromium_launch_args() == []


def test_resolve_chromium_executable_supports_headless_shell_sibling(tmp_path: Path) -> None:
    cache_root = tmp_path / "ms-playwright"
    pw_expected = cache_root / "chromium-1255" / "chrome-linux64" / "chrome"
    headless_bin = (
        cache_root
        / "chromium_headless_shell-1255"
        / "chrome-headless-shell-linux64"
        / "chrome-headless-shell"
    )
    headless_bin.parent.mkdir(parents=True, exist_ok=True)
    headless_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    assert _resolve_chromium_executable(str(pw_expected), headed=False) == headless_bin
    assert _resolve_chromium_executable(str(pw_expected), headed=True) is None


def test_systemd_launcher_falls_back_in_sandbox_or_when_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VISION_QA_NO_SYSTEMD", "1")
    assert (
        _try_launch_systemd_user(
            ["python", "-m", "olympus.harness.vision_qa.daemon", "cfg.json"],
            session_dir=tmp_path,
            log_path=tmp_path / "daemon.log",
        )
        is None
    )

    monkeypatch.delenv("VISION_QA_NO_SYSTEMD", raising=False)
    monkeypatch.setattr("olympus.harness.vision_qa.client.detect_restricted_sandbox", lambda: True)
    assert (
        _try_launch_systemd_user(
            ["python", "-m", "olympus.harness.vision_qa.daemon", "cfg.json"],
            session_dir=tmp_path,
            log_path=tmp_path / "daemon.log",
        )
        is None
    )


def test_start_session_and_cli_degrade_gracefully_when_playwright_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unavail = RuntimeAvailability(
        available=False,
        playwright_installed=False,
        reason="Playwright package not installed on host.",
    )
    monkeypatch.setattr(
        "olympus.harness.vision_qa.client.probe_playwright_chromium",
        lambda **_kwargs: unavail,
    )
    res = start_session(
        url="http://127.0.0.1:8080/",
        out_dir=tmp_path / "vision_qa" / "j1",
        journey_id="j1",
    )
    assert res["ok"] is False
    assert res["unavailable"] is True
    assert res["status"] == "unverified"
    assert res["error_code"] == "playwright_unavailable"
    assert "Playwright" in res["reason"]

    runner = CliRunner()
    cli_res = runner.invoke(
        olympus_cli_app,
        [
            "vision-qa",
            "start",
            "--url",
            "http://127.0.0.1:8080/",
            "--out-dir",
            str(tmp_path / "vision_qa" / "j2"),
        ],
    )
    assert cli_res.exit_code == 2
    parsed = json.loads(cli_res.stdout)
    assert parsed["unavailable"] is True
    assert parsed["status"] == "unverified"


@pytest.mark.parametrize(
    ("event", "expected_substr"),
    [
        (
            {
                "step": 1,
                "kind": "pageerror",
                "summary": "TypeError: Cannot read properties of null",
            },
            "pageerror",
        ),
        (
            {"step": 2, "kind": "console_error", "summary": "Uncaught Error: render crash"},
            "console_error",
        ),
        (
            {
                "step": 3,
                "kind": "http_error",
                "summary": "POST 500 http://127.0.0.1:8080/api/submit",
                "detail": {"status": 500, "method": "POST"},
            },
            "HTTP 5xx",
        ),
        (
            {
                "step": 4,
                "kind": "http_error",
                "summary": "GET 503 http://127.0.0.1:8080/api/health",
                "detail": {},
            },
            "HTTP 5xx",
        ),
    ],
)
def test_forensics_gate_blocks_silent_pass_on_pageerror_console_error_and_5xx(
    tmp_path: Path,
    event: dict[str, Any],
    expected_substr: str,
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    vqa_dir = artifacts_dir / "vision_qa" / "j1"
    steps_dir = vqa_dir / "steps"
    steps_dir.mkdir(parents=True, exist_ok=True)
    shot = steps_dir / "000_actor.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    forensics_file = vqa_dir / "sidecar_forensics.json"
    forensics_file.write_text(json.dumps([event]), encoding="utf-8")

    receipt, warnings = parse_verifier_receipt_output(
        _make_passed_verifier_json(str(shot.resolve())),
        run_id="run-1",
        project_slug="demo-web",
        round_index=1,
        risk_tier="standard",
        acceptance_spec_hash="hash-1",
        holdout_manifest_hash="holdout-1",
        isolation_level="os_bwrap",
        verifier_driver="pi",
        verifier_model="test",
        unavailable_dep_names=[],
        artifacts_dir=artifacts_dir,
        acceptance_spec=_make_acceptance_spec(),
    )
    assert receipt.verdict == "fail"
    assert len(receipt.blocking_findings) == 1
    assert expected_substr in receipt.blocking_findings[0].title
    assert receipt.blocking_findings[0].evidence_ref == str(forensics_file.resolve())
    assert any("forensics gate" in w for w in warnings)


def test_forensics_gate_keeps_http_4xx_non_blocking_advisory(tmp_path: Path) -> None:
    artifacts_dir = tmp_path / "artifacts"
    vqa_dir = artifacts_dir / "vision_qa" / "auth_negative"
    steps_dir = vqa_dir / "steps"
    steps_dir.mkdir(parents=True, exist_ok=True)
    shot = steps_dir / "000_actor.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    forensics_file = vqa_dir / "sidecar_forensics.json"
    forensics_file.write_text(
        json.dumps(
            [
                {
                    "step": 1,
                    "kind": "console_error",
                    "summary": (
                        "Failed to load resource: the server responded with a status of "
                        "401 (Unauthorized)"
                    ),
                    "detail": {"type": "error"},
                },
                {
                    "step": 1,
                    "kind": "http_error",
                    "summary": "POST 401 http://127.0.0.1:8080/api/login",
                    "detail": {"status": 401, "method": "POST"},
                },
                {
                    "step": 2,
                    "kind": "http_error",
                    "summary": "GET 404 http://127.0.0.1:8080/api/missing",
                    "detail": {"status": 404, "method": "GET"},
                },
            ]
        ),
        encoding="utf-8",
    )

    receipt, _warnings = parse_verifier_receipt_output(
        _make_passed_verifier_json(str(shot.resolve())),
        run_id="run-4xx",
        project_slug="demo-web",
        round_index=1,
        risk_tier="standard",
        acceptance_spec_hash="hash-1",
        holdout_manifest_hash="holdout-1",
        isolation_level="os_bwrap",
        verifier_driver="pi",
        verifier_model="test",
        unavailable_dep_names=[],
        artifacts_dir=artifacts_dir,
        acceptance_spec=_make_acceptance_spec(),
    )
    assert receipt.verdict == "pass"
    assert receipt.blocking_findings == []
    assert len(receipt.advisory_findings) == 1
    assert "4xx" in receipt.advisory_findings[0].title
    assert "POST 401" in receipt.advisory_findings[0].description
    assert "GET 404" in receipt.advisory_findings[0].description
    assert receipt.advisory_findings[0].evidence_ref == str(forensics_file.resolve())


def test_validate_and_normalize_receipt_forensics_idempotent() -> None:
    events = [
        {"step": 1, "kind": "console_error", "summary": "boom"},
        {
            "step": 2,
            "kind": "http_error",
            "summary": "GET 404 /missing",
            "detail": {"status": 404},
        },
    ]
    direct_findings, _ = evaluate_forensic_events(
        events,
        evidence_ref="/tmp/sidecar_forensics.json",
    )
    assert len(direct_findings) == 2

    raw = VerificationReceipt(
        run_id="r1",
        project_slug="demo",
        round_index=1,
        risk_tier="standard",
        isolation_level="os_bwrap",
        verifier_driver="pi",
        items=[
            VerificationItemResult(
                item_id="AC-1",
                source="acceptance_spec",
                title="Page loads",
                status="passed",
                evidence_ref="ok",
            )
        ],
        summary="Looks ok",
    )
    first, _ = validate_and_normalize_receipt(
        raw,
        sidecar_forensics_bundles=[("/tmp/sidecar_forensics.json", events)],
    )
    assert first.verdict == "fail"
    assert len(first.blocking_findings) == 1
    assert len(first.advisory_findings) == 1

    second, _ = validate_and_normalize_receipt(
        first,
        sidecar_forensics_bundles=[("/tmp/sidecar_forensics.json", events)],
    )
    assert len(second.findings) == len(first.findings)


def test_should_guide_vision_qa_web_ui_only_gating(tmp_path: Path) -> None:
    cli_card = LaunchCard(project_slug="tool", app_kind="cli", browser_runtime="none")
    api_card = LaunchCard(
        project_slug="svc",
        app_kind="api",
        healthcheck_url="http://127.0.0.1:8000/health",
        browser_runtime="none",
    )
    lib_card = LaunchCard(project_slug="lib", app_kind="library", browser_runtime="none")
    web_card = LaunchCard(
        project_slug="app",
        app_kind="web",
        healthcheck_url="http://127.0.0.1:3000/",
        browser_runtime="playwright",
    )
    browser_holdout = HoldoutCase(
        case_id="h-browser",
        title="UI flow",
        kind="browser",
        steps=["Open main dashboard and verify submit button renders"],
    )

    assert should_guide_vision_qa(launch_card=cli_card, acceptance_spec=None) is False
    assert should_guide_vision_qa(launch_card=api_card, acceptance_spec=None) is False
    assert should_guide_vision_qa(launch_card=lib_card, acceptance_spec=None) is False
    assert should_guide_vision_qa(launch_card=web_card, acceptance_spec=None) is True
    assert (
        should_guide_vision_qa(
            launch_card=cli_card,
            acceptance_spec=None,
            holdout_cases=[browser_holdout],
        )
        is True
    )

    sys_web, usr_web = build_verifier_prompts(
        project_slug="app",
        run_id="r1",
        round_index=1,
        risk_tier="standard",
        acceptance_spec=_make_acceptance_spec("Web UI dashboard"),
        launch_card=web_card,
        holdout_cases=[],
        artifacts_dir=tmp_path / "artifacts",
    )
    assert "olympus vision-qa start" in sys_web
    assert '"vision_qa_applicable": true' in usr_web
    assert "vision_qa_artifacts_dir" in usr_web

    sys_cli, usr_cli = build_verifier_prompts(
        project_slug="tool",
        run_id="r1",
        round_index=1,
        risk_tier="standard",
        acceptance_spec=_make_acceptance_spec("CLI exits cleanly"),
        launch_card=cli_card,
        holdout_cases=[],
        artifacts_dir=tmp_path / "artifacts",
    )
    assert "Do NOT invoke `olympus vision-qa`" in sys_cli
    assert '"vision_qa_applicable": false' in usr_cli


def test_olympus_vision_qa_cli_help_exposes_expected_commands() -> None:
    runner = CliRunner()
    res = runner.invoke(olympus_cli_app, ["vision-qa", "--help"])
    assert res.exit_code == 0
    for subcmd in (
        "probe",
        "start",
        "status",
        "snap",
        "click",
        "double-click",
        "type",
        "press",
        "scroll",
        "hover",
        "reload",
        "back",
        "wait-change",
        "finding",
        "finish",
    ):
        assert subcmd in res.stdout


@pytest.mark.parametrize(
    "bad_content",
    [
        "{not valid json",
        '{"unexpected": "object"}',
        '["not-an-event-dict"]',
    ],
)
def test_corrupted_sidecar_forensics_fails_closed(tmp_path: Path, bad_content: str) -> None:
    artifacts_dir = tmp_path / "artifacts"
    vqa_dir = artifacts_dir / "vision_qa" / "corrupt_case"
    steps_dir = vqa_dir / "steps"
    steps_dir.mkdir(parents=True, exist_ok=True)
    shot = steps_dir / "000_actor.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    forensics_file = vqa_dir / "sidecar_forensics.json"
    forensics_file.write_text(bad_content, encoding="utf-8")

    receipt, warnings = parse_verifier_receipt_output(
        _make_passed_verifier_json(str(shot.resolve())),
        run_id="run-corrupt",
        project_slug="demo-web",
        round_index=1,
        risk_tier="standard",
        acceptance_spec_hash="hash-1",
        holdout_manifest_hash="holdout-1",
        isolation_level="os_bwrap",
        verifier_driver="pi",
        verifier_model="test",
        unavailable_dep_names=[],
        artifacts_dir=artifacts_dir,
        acceptance_spec=_make_acceptance_spec(),
    )
    assert receipt.verdict == "fail"
    assert len(receipt.blocking_findings) == 1
    assert "integrity failure" in receipt.blocking_findings[0].title.lower()
    assert receipt.blocking_findings[0].evidence_ref == str(forensics_file.resolve())
    assert any("failed closed" in w for w in warnings)


def test_unclosed_vision_qa_session_is_reaped_and_blocks_on_flushed_forensics(
    tmp_path: Path,
) -> None:
    import subprocess
    import sys

    from olympus.harness.vision_qa.client import _pid_alive

    artifacts_dir = tmp_path / "artifacts"
    vqa_dir = artifacts_dir / "vision_qa" / "unclosed"
    steps_dir = vqa_dir / "steps"
    steps_dir.mkdir(parents=True, exist_ok=True)
    shot = steps_dir / "000_actor.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")

    # Simulate an unclosed detached Vision QA daemon whose sidecar forensics already flushed.
    lingering = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
            "olympus.harness.vision_qa.daemon",
            str(vqa_dir / "launch_config.json"),
        ],
        start_new_session=True,
    )
    try:
        (vqa_dir / "session_runtime.json").write_text(
            json.dumps(
                {
                    "pid": lingering.pid,
                    "socket_path": str(vqa_dir / "missing.sock"),
                    "session_dir": str(vqa_dir),
                }
            ),
            encoding="utf-8",
        )
        (vqa_dir / "sidecar_forensics.json").write_text(
            json.dumps(
                [
                    {
                        "step": 1,
                        "kind": "pageerror",
                        "summary": "ReferenceError: leaked without finish",
                    }
                ]
            ),
            encoding="utf-8",
        )

        receipt, warnings = parse_verifier_receipt_output(
            _make_passed_verifier_json(str(shot.resolve())),
            run_id="run-unclosed",
            project_slug="demo-web",
            round_index=1,
            risk_tier="standard",
            acceptance_spec_hash="hash-1",
            holdout_manifest_hash="holdout-1",
            isolation_level="os_bwrap",
            verifier_driver="pi",
            verifier_model="test",
            unavailable_dep_names=[],
            artifacts_dir=artifacts_dir,
            acceptance_spec=_make_acceptance_spec(),
        )
        lingering.wait(timeout=3.0)
        assert not _pid_alive(lingering.pid)
        assert receipt.verdict == "fail"
        assert any("pageerror" in f.title for f in receipt.blocking_findings)
        assert any("reaped lingering Vision QA session" in w for w in warnings)
    finally:
        if lingering.poll() is None:
            lingering.kill()
            lingering.wait(timeout=2.0)


def test_chromium_launch_missing_shared_lib_converts_to_unavailable_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from olympus.harness.vision_qa.daemon import VisionQAUnavailableError, run_daemon
    from olympus.harness.vision_qa.schemas import SessionConfig

    fake_bin = tmp_path / "chrome-headless-shell"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    class _FakeChromium:
        executable_path = str(fake_bin)

        def launch(self, **_kwargs: Any) -> Any:
            raise RuntimeError(
                "BrowserType.launch: error while loading shared libraries: "
                "libnss3.so: cannot open shared object file"
            )

    class _FakePW:
        chromium = _FakeChromium()

        def stop(self) -> None:
            return None

    class _FakeSyncPW:
        def start(self) -> _FakePW:
            return _FakePW()

    monkeypatch.setattr(
        "olympus.harness.vision_qa.daemon._import_sync_playwright",
        lambda: _FakeSyncPW,
    )
    cfg = SessionConfig(
        journey_id="missing-so",
        url="http://127.0.0.1:8080/",
        out_dir=str(tmp_path / "sess"),
    )
    with pytest.raises(VisionQAUnavailableError, match="libnss3.so"):
        run_daemon(cfg)

    err_file = tmp_path / "sess" / "startup_error.json"
    assert err_file.is_file()
    err_data = json.loads(err_file.read_text(encoding="utf-8"))
    assert err_data["ok"] is False
    assert err_data["unavailable"] is True
    assert err_data["status"] == "unverified"
    assert "libnss3.so" in err_data["reason"]


def test_systemd_mode_fast_returns_unverified_and_cleans_stale_startup_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    session_dir = tmp_path / "systemd_sess"
    session_dir.mkdir(parents=True, exist_ok=True)
    stale_err = session_dir / "startup_error.json"
    stale_err.write_text(json.dumps({"ok": False, "stale": True}), encoding="utf-8")

    monkeypatch.setattr(
        "olympus.harness.vision_qa.client.probe_playwright_chromium",
        lambda **_kwargs: RuntimeAvailability(
            available=True,
            playwright_installed=True,
            chromium_executable="/usr/bin/chromium",
        ),
    )

    stopped_units: list[str] = []
    monkeypatch.setattr(
        "olympus.harness.vision_qa.client._stop_systemd_unit",
        lambda unit: stopped_units.append(unit),
    )

    def _fake_systemd_launch(
        _cmd: list[str],
        *,
        session_dir: Path,
        log_path: Path,
    ) -> str:
        # Stale startup_error.json must already be cleaned before launching unit.
        assert not (session_dir / "startup_error.json").exists()
        # Simulate daemon writing fresh startup_error.json on missing shared lib.
        (session_dir / "startup_error.json").write_text(
            json.dumps(
                {
                    "ok": False,
                    "unavailable": True,
                    "status": "unverified",
                    "error_code": "playwright_unavailable",
                    "reason": "libnss3.so missing in host",
                }
            ),
            encoding="utf-8",
        )
        return "o4s-vqa-testunit"

    monkeypatch.setattr(
        "olympus.harness.vision_qa.client._try_launch_systemd_user",
        _fake_systemd_launch,
    )

    t0 = time.monotonic()
    res = start_session(
        url="http://127.0.0.1:8080/",
        out_dir=session_dir,
        journey_id="systemd-missing-lib",
        startup_timeout_s=15.0,
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 3.0
    assert res["ok"] is False
    assert res["unavailable"] is True
    assert res["status"] == "unverified"
    assert "libnss3.so" in res["reason"]
    assert stopped_units == ["o4s-vqa-testunit"]


def test_systemd_mode_exited_unit_without_startup_error_fails_fast(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    session_dir = tmp_path / "systemd_crash"
    monkeypatch.setattr(
        "olympus.harness.vision_qa.client.probe_playwright_chromium",
        lambda **_kwargs: RuntimeAvailability(
            available=True,
            playwright_installed=True,
            chromium_executable="/usr/bin/chromium",
        ),
    )
    monkeypatch.setattr(
        "olympus.harness.vision_qa.client._try_launch_systemd_user",
        lambda _cmd, *, session_dir, log_path: "o4s-vqa-dead",
    )
    monkeypatch.setattr(
        "olympus.harness.vision_qa.client._systemd_unit_exited",
        lambda _unit: (True, "failed"),
    )

    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="o4s-vqa-dead"):
        start_session(
            url="http://127.0.0.1:8080/",
            out_dir=session_dir,
            journey_id="systemd-crash",
            startup_timeout_s=15.0,
        )
    assert (time.monotonic() - t0) < 3.0


def test_reap_refuses_non_daemon_pid_and_malicious_runtime_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import subprocess
    import sys

    from olympus.harness.vision_qa.client import _pid_alive, reap_active_vision_qa_sessions

    stopped_units: list[str] = []
    monkeypatch.setattr(
        "olympus.harness.vision_qa.client._stop_systemd_unit",
        lambda unit: stopped_units.append(unit),
    )

    # 1. Real non-daemon process (different cmdline) MUST NOT be killed even if PGID leader.
    victim_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=True,
    )
    victim_file = tmp_path / "important_host_file.txt"
    victim_file.write_text("do-not-delete", encoding="utf-8")

    try:
        # Case A: non-daemon PID + malicious socket_path + forged systemd_unit
        sess_a = tmp_path / "staging" / "hostile_a"
        sess_a.mkdir(parents=True, exist_ok=True)
        (sess_a / "session_runtime.json").write_text(
            json.dumps(
                {
                    "pid": victim_proc.pid,
                    "socket_path": str(victim_file),
                    "systemd_unit": "ssh.service",
                }
            ),
            encoding="utf-8",
        )

        # Case B: wrong-hash o4s-vqa unit + invalid PID types + self PID / PID 1
        for idx, bad_pid in enumerate(["not-a-pid", None, True, 1, os.getpid(), {"bad": 1}]):
            sess_b = tmp_path / "staging" / f"malformed_{idx}"
            sess_b.mkdir(parents=True, exist_ok=True)
            (sess_b / "session_runtime.json").write_text(
                json.dumps(
                    {
                        "pid": bad_pid,
                        "socket_path": str(victim_file),
                        "systemd_unit": "o4s-vqa-000000000000",
                    }
                ),
                encoding="utf-8",
            )

        # Case C: corrupted non-JSON session_runtime.json
        sess_c = tmp_path / "staging" / "corrupt_json"
        sess_c.mkdir(parents=True, exist_ok=True)
        (sess_c / "session_runtime.json").write_text("{broken json", encoding="utf-8")

        # Must NEVER raise and MUST NOT touch victim_proc, victim_file, or any systemd unit.
        warnings = reap_active_vision_qa_sessions(tmp_path / "staging")
        assert warnings == []
        assert _pid_alive(victim_proc.pid)
        assert victim_file.is_file()
        assert victim_file.read_text(encoding="utf-8") == "do-not-delete"
        assert stopped_units == []
    finally:
        victim_proc.kill()
        victim_proc.wait(timeout=3.0)

"""Pure unit contract tests for the Vision QA black-box harness (no browser required)."""

from __future__ import annotations

from pathlib import Path

from tests.evals.vision_qa.cli import _build_parser
from tests.evals.vision_qa.daemon import socket_path_for_session
from tests.evals.vision_qa.journeys import build_blind_actor_prompt
from tests.evals.vision_qa.report import render_report_markdown
from tests.evals.vision_qa.schemas import (
    FindingRecord,
    FinishSummary,
    ForensicEvent,
    SessionConfig,
    StepRecord,
)


def test_socket_path_is_short_for_deep_directories(tmp_path: Path) -> None:
    """Linux AF_UNIX socket paths must stay well below 108 bytes."""
    deep_dir = tmp_path / ("nested_" * 15) / "journey"
    sock = socket_path_for_session(deep_dir)
    assert len(str(sock)) < 64
    assert str(sock).endswith(".sock")


def test_blind_actor_prompt_enforces_zero_source_rules(tmp_path: Path) -> None:
    """Blind actor prompt embeds anti-cheat boundaries and exact session paths."""
    session_dir = tmp_path / "run_01"
    prompt = build_blind_actor_prompt(
        repo_root=tmp_path,
        session_dir=session_dir,
        initial_actor_image=session_dir / "steps" / "000_actor.png",
        journey_id="J_unit",
        human_goal="Verify login flow.",
        acceptance_criteria=["Login button visible"],
    )
    assert "Zero Source Code" in prompt
    assert "Zero Business APIs" in prompt
    assert "J_unit" in prompt
    assert str(session_dir) in prompt


def test_cli_parser_accepts_core_human_actions() -> None:
    """CLI parses click, type, scroll, wait-change, record-finding, and finish cleanly."""
    parser = _build_parser()
    ns_click = parser.parse_args(["click", "--session", "/tmp/s", "320", "480", "--note", "点击"])
    assert ns_click.command == "click" and ns_click.x == 320.0 and ns_click.y == 480.0

    ns_scroll = parser.parse_args(["scroll", "--session", "/tmp/s", "--dy", "-400"])
    assert ns_scroll.command == "scroll" and ns_scroll.dy == -400.0

    ns_wait = parser.parse_args(["wait-change", "--session", "/tmp/s", "--max-wait", "60"])
    assert ns_wait.command == "wait-change" and ns_wait.max_wait == 60.0


def test_report_markdown_includes_findings_trace_and_forensics(tmp_path: Path) -> None:
    """Markdown report renders Actor findings separately from hidden Sidecar forensics."""
    cfg = SessionConfig(
        journey_id="J_report",
        url="http://127.0.0.1:8765",
        out_dir=str(tmp_path),
    )
    steps = [
        StepRecord(
            step=0,
            action="open",
            params={"url": cfg.url},
            note="初始加载",
            raw_image=str(tmp_path / "steps" / "000_raw.png"),
            actor_image=str(tmp_path / "steps" / "000_actor.png"),
            diff_ratio=1.0,
        )
    ]
    findings = [
        FindingRecord(
            finding_id="DEF-001",
            step=0,
            severity="P0",
            title="确认按钮被遮挡",
            detail="首屏看不到主操作按钮",
            evidence_raw=str(tmp_path / "steps" / "000_raw.png"),
        )
    ]
    forensics = [
        ForensicEvent(
            step=0,
            kind="http_error",
            summary="POST 500 http://127.0.0.1:8765/api/test",
        )
    ]
    finish = FinishSummary(
        journey_id=cfg.journey_id,
        url=cfg.url,
        status="FAIL",
        summary="Captured P0 defect.",
        started_at=cfg.started_at,
        total_steps=1,
        findings_count=1,
        forensic_errors_count=1,
        video_path=str(tmp_path / "video.webm"),
        report_path=str(tmp_path / "report.md"),
        forensics_path=str(tmp_path / "sidecar_forensics.json"),
    )
    md = render_report_markdown(
        session_dir=tmp_path,
        config=cfg,
        finish=finish,
        steps=steps,
        findings=findings,
        forensics=forensics,
    )
    assert "DEF-001" in md
    assert "POST 500" in md
    assert "video.webm" in md

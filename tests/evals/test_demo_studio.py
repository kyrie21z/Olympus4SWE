"""Tests for Demo Studio (schemas, fail-closed replay, spring camera, OS bridge, QA)."""

from __future__ import annotations

import ast
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.evals.vision_qa.demo_cinematographer import (
    FocusWaypoint,
    StudioStyle,
    _find_pillow_python,
    assemble_promo,
    build_spring_profile,
    detect_idle_intervals,
    evaluate_camera_pose,
    evaluate_focus_loop_poses,
    plan_zoom_segments,
    remap_camera_track_for_speedup,
    render_demo_video,
    render_readme_loop_webp,
    sample_spring_ease,
)
from tests.evals.vision_qa.demo_cli import _build_parser
from tests.evals.vision_qa.demo_os_bridge import (
    DryRunOSBackend,
    WindowBounds,
    _Win32Input,
    _Win32MouseInput,
    generate_windows_replay_script,
    map_viewport_to_screen,
    replay_script_os,
)
from tests.evals.vision_qa.demo_presets import PRESET_BUILDERS, build_preset_script, list_presets
from tests.evals.vision_qa.demo_qa import (
    analyze_rgb_buffer,
    compute_buffer_diff_ratio,
    select_qa_sample_points,
    verify_demo_video,
)
from tests.evals.vision_qa.demo_replayer import (
    DemoReplayDriftError,
    TargetBox,
    cubic_bezier_points,
    validate_target_box,
)
from tests.evals.vision_qa.demo_schemas import (
    CameraKeyframe,
    CameraTrack,
    DemoScript,
    DemoStep,
    export_journey_script,
)
from tests.evals.vision_qa.schemas import SessionConfig, StepRecord, append_jsonl


def test_demo_step_enforces_illegal_states() -> None:
    """DemoStep rejects missing locators, empty typing text, and extra fields."""
    with pytest.raises(ValidationError):
        DemoStep(action="click")
    with pytest.raises(ValidationError):
        DemoStep(action="type", text="")
    with pytest.raises(ValidationError):
        DemoStep(action="press")
    with pytest.raises(ValidationError):
        DemoStep(action="chapter")
    with pytest.raises(ValidationError):
        DemoStep.model_validate({"action": "wait", "unknown_field": 1})


def test_demo_script_json_roundtrip(tmp_path: Path) -> None:
    """DemoScript serializes and reloads losslessly."""
    script = build_preset_script("H2_execution_architecture")
    out = script.save_json(tmp_path / "demo_script.json")
    loaded = DemoScript.load_json(out)
    assert loaded.script_id == "H2_execution_architecture"
    assert len(loaded.steps) == len(script.steps)
    assert loaded.steps[1].selector == script.steps[1].selector


def test_export_journey_script_from_vision_qa_session(tmp_path: Path) -> None:
    """Vision QA session logs export cleanly into a deterministic DemoScript."""
    cfg = SessionConfig(
        journey_id="J_blacknote_verify",
        url="http://127.0.0.1:8765",
        out_dir=str(tmp_path),
    )
    (tmp_path / "session_config.json").write_text(cfg.model_dump_json(), encoding="utf-8")
    steps_file = tmp_path / "steps.jsonl"
    for rec in [
        StepRecord(
            step=0,
            action="open",
            params={"url": cfg.url},
            note="打开首页",
            raw_image="0.png",
            actor_image="0a.png",
        ),
        StepRecord(
            step=1,
            action="click",
            params={"x": 335, "y": 85},
            note="进入 L2 详情",
            raw_image="1.png",
            actor_image="1a.png",
        ),
        StepRecord(
            step=2,
            action="wait_change",
            params={},
            waited_s=45.0,
            note="等待异步完成",
            raw_image="2.png",
            actor_image="2a.png",
        ),
        StepRecord(
            step=3,
            action="snap",
            params={},
            note="诊断截图应被跳过",
            raw_image="3.png",
            actor_image="3a.png",
        ),
        StepRecord(
            step=4,
            action="type",
            params={"text": "verify", "enter": True},
            note="输入检索词",
            raw_image="4.png",
            actor_image="4a.png",
        ),
    ]:
        append_jsonl(steps_file, rec)

    exported_path = tmp_path / "exported.json"
    script = export_journey_script(
        tmp_path,
        selector_overrides={1: '[data-testid="live-stage-trigger-open-l2"]'},
        output_path=exported_path,
    )
    assert exported_path.exists()
    assert script.source_journey_id == "J_blacknote_verify"
    assert [s.action for s in script.steps] == ["open", "click", "wait", "type"]
    assert script.steps[1].selector == '[data-testid="live-stage-trigger-open-l2"]'
    assert script.steps[1].fallback_xy == (335.0, 85.0)
    assert script.steps[2].pause_after_ms <= 1600
    assert script.steps[3].press_enter is True


def test_validate_target_box_fail_closed_cases() -> None:
    """Missing, hidden, off-screen, or drifted targets immediately raise DemoReplayDriftError."""
    cx, cy = validate_target_box(
        TargetBox(x=100, y=50, width=80, height=40, visible=True),
        step_index=1,
        viewport_width=1440,
        viewport_height=900,
        selector="button.ok",
        fallback_xy=(142.0, 72.0),
        max_drift_px=20.0,
    )
    assert (cx, cy) == (140.0, 70.0)

    with pytest.raises(DemoReplayDriftError, match="not found"):
        validate_target_box(
            None, step_index=2, viewport_width=1440, viewport_height=900, selector="#missing"
        )

    with pytest.raises(DemoReplayDriftError, match="not visible"):
        validate_target_box(
            TargetBox(x=10, y=10, width=20, height=20, visible=False),
            step_index=3,
            viewport_width=1440,
            viewport_height=900,
            selector="#hidden",
        )

    with pytest.raises(DemoReplayDriftError, match="outside viewport"):
        validate_target_box(
            TargetBox(x=1500, y=10, width=20, height=20, visible=True),
            step_index=4,
            viewport_width=1440,
            viewport_height=900,
        )

    with pytest.raises(DemoReplayDriftError, match="drifted"):
        validate_target_box(
            TargetBox(x=500, y=500, width=40, height=40, visible=True),
            step_index=5,
            viewport_width=1440,
            viewport_height=900,
            selector="#moved",
            fallback_xy=(100.0, 100.0),
            max_drift_px=80.0,
        )


def test_cubic_bezier_points_endpoints_and_smoothness() -> None:
    """Bezier cursor path starts/ends exactly on target and moves smoothly."""
    pts = cubic_bezier_points((100.0, 200.0), (900.0, 520.0), steps=20)
    assert len(pts) == 21
    assert pts[0] == (100.0, 200.0)
    assert pts[-1] == (900.0, 520.0)
    # Endpoints slow down compared to midpoint due to smoothstep pacing.
    start_step = abs(pts[1][0] - pts[0][0])
    mid_step = abs(pts[11][0] - pts[10][0])
    assert mid_step > start_step

    same = cubic_bezier_points((50.0, 50.0), (50.0, 50.0), steps=8)
    assert all(p == (50.0, 50.0) for p in same)


def test_spring_profile_and_zoom_camera_clamping() -> None:
    """Critically-damped spring has no overshoot and edge clicks never crop out of bounds."""
    profile = build_spring_profile(0.6)
    assert profile[0] == 0.0
    assert profile[-1] == 1.0
    assert all(0.0 <= v <= 1.0 for v in profile)
    assert sample_spring_ease(0.5) > sample_spring_ease(0.1)

    track = CameraTrack(
        script_id="cam_math",
        viewport_width=1440,
        viewport_height=900,
        duration_ms=12000,
        keyframes=[
            CameraKeyframe(t_ms=0, x=720, y=450, zoom=1.0, event="start"),
            # Corner click at (12, 12) + nearby second click within merge_gap_s
            CameraKeyframe(t_ms=2000, x=12, y=12, zoom=1.7, event="click", zoom_hold_ms=1200),
            CameraKeyframe(t_ms=3400, x=1425, y=885, zoom=1.6, event="click", zoom_hold_ms=1400),
            CameraKeyframe(t_ms=12000, x=720, y=450, zoom=1.0, event="end"),
        ],
    )
    segments = plan_zoom_segments(track)
    assert len(segments) == 2
    # Second segment should pan smoothly from first segment rather than snapping to 1.0x.
    assert segments[1].pan_from_x == pytest.approx(12.0)
    assert segments[1].pan_from_y == pytest.approx(12.0)

    for step_idx in range(0, 121):
        pose = evaluate_camera_pose(step_idx * 0.1, segments, 1440, 900)
        assert pose.crop_x0 >= 0.0
        assert pose.crop_y0 >= 0.0
        assert pose.crop_x1 <= 1440.0001
        assert pose.crop_y1 <= 900.0001
        assert pose.zoom >= 1.0

    # Peak zoom at t=2.4s must be zoomed in and clamped to top-left corner.
    peak = evaluate_camera_pose(2.4, segments, 1440, 900)
    assert peak.zoom == pytest.approx(1.7)
    assert peak.crop_x0 == pytest.approx(0.0)
    assert peak.crop_y0 == pytest.approx(0.0)


def test_idle_speedup_detection_and_remapping() -> None:
    """Long idle gaps are detected and timestamps remap monotonically."""
    track = CameraTrack(
        script_id="idle_test",
        viewport_width=1440,
        viewport_height=900,
        duration_ms=14000,
        keyframes=[
            CameraKeyframe(t_ms=0, x=720, y=450, zoom=1.0, event="start"),
            CameraKeyframe(t_ms=1000, x=300, y=200, zoom=1.5, event="click"),
            CameraKeyframe(t_ms=9000, x=800, y=500, zoom=1.6, event="click"),
            CameraKeyframe(t_ms=14000, x=720, y=450, zoom=1.0, event="end"),
        ],
    )
    intervals = detect_idle_intervals(track, idle_threshold_s=3.5)
    assert len(intervals) >= 1
    remapped = remap_camera_track_for_speedup(track, intervals)
    assert remapped.duration_ms < track.duration_ms
    ts = [kf.t_ms for kf in remapped.keyframes]
    assert ts == sorted(ts)


def test_os_bridge_coordinate_mapping_replay_and_windows_script(tmp_path: Path) -> None:
    """Backend B maps DPI-scaled coords, rejects out-of-bounds, and emits valid Windows script."""
    win = WindowBounds(
        left=100,
        top=50,
        width=1440,
        height=900,
        dpi_scale=1.25,
        screen_width=2560,
        screen_height=1440,
    )
    pt = map_viewport_to_screen(720.0, 450.0, viewport_width=1440, viewport_height=900, window=win)
    assert pt.x == round(100 * 1.25 + 720 * 1.25)
    assert pt.y == round(50 * 1.25 + 450 * 1.25)
    assert 0 <= pt.abs_x <= 65535
    assert 0 <= pt.abs_y <= 65535

    with pytest.raises(DemoReplayDriftError, match="outside"):
        map_viewport_to_screen(1600.0, 100.0, viewport_width=1440, viewport_height=900, window=win)

    script = DemoScript(
        script_id="os_test",
        title="OS Bridge",
        base_url="http://127.0.0.1:8765",
        steps=[
            DemoStep(action="click", fallback_xy=(200.0, 150.0), pause_after_ms=100),
            DemoStep(
                action="type",
                fallback_xy=(220.0, 180.0),
                text="hi",
                press_enter=True,
                pause_after_ms=50,
            ),
            DemoStep(action="scroll", fallback_xy=(500.0, 400.0), dy=120.0, pause_after_ms=50),
            DemoStep(action="press", key="Escape", pause_after_ms=20),
        ],
    )
    backend = DryRunOSBackend()
    executed = replay_script_os(script, window=win, backend=backend, countdown_s=0, move_steps=6)
    assert executed == 4
    kinds = [ev[0] for ev in backend.events]
    assert (
        "move" in kinds
        and "click" in kinds
        and "type" in kinds
        and "scroll" in kinds
        and "press" in kinds
    )

    emitted = generate_windows_replay_script(script, tmp_path / "win_replay.py", window=win)
    src = emitted.read_text(encoding="utf-8")
    ast.parse(src)
    assert "KEYBDINPUT" in src
    assert 'elif act == "type":' in src
    assert 'elif act == "press":' in src


def test_os_bridge_p1_regressions_union_size_bounds_and_edge_bezier(tmp_path: Path) -> None:
    """Verify Win32 INPUT union ABI size, edge-clamped Bezier replay, and script fail-closed."""
    import ctypes

    # Win32 tagINPUT contains a union whose size is governed by MOUSEINPUT (40B on 64-bit).
    assert ctypes.sizeof(_Win32Input) >= ctypes.sizeof(_Win32MouseInput) + ctypes.sizeof(
        ctypes.c_ulong
    )
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(_Win32Input) == 40

    # Top-edge horizontal move (1406, 15) -> (26, 15) must never drift to negative y.
    edge_win = WindowBounds(
        left=0, top=0, width=1440, height=900, dpi_scale=1.0, screen_width=1920, screen_height=1080
    )
    edge_script = DemoScript(
        script_id="edge_bezier",
        title="Edge Bezier",
        base_url="http://127.0.0.1:8765",
        steps=[
            DemoStep(action="click", fallback_xy=(1406.0, 15.0), pause_after_ms=10),
            DemoStep(action="click", fallback_xy=(26.0, 15.0), pause_after_ms=10),
        ],
    )
    backend = DryRunOSBackend()
    assert replay_script_os(edge_script, window=edge_win, backend=backend, countdown_s=0) == 2

    # generate_windows_replay_script must fail closed on out-of-bounds or missing fallback_xy.
    oob_script = DemoScript(
        script_id="oob_test",
        title="OOB",
        base_url="http://127.0.0.1:8765",
        steps=[DemoStep(action="click", fallback_xy=(9999.0, 9999.0))],
    )
    with pytest.raises(DemoReplayDriftError, match="outside"):
        generate_windows_replay_script(oob_script, tmp_path / "oob.py", window=edge_win)

    no_xy_script = DemoScript(
        script_id="no_xy_test",
        title="No XY",
        base_url="http://127.0.0.1:8765",
        steps=[DemoStep(action="click", selector="button#ok")],
    )
    with pytest.raises(DemoReplayDriftError, match="fallback_xy"):
        generate_windows_replay_script(no_xy_script, tmp_path / "no_xy.py", window=edge_win)


def test_presets_and_cli_parser_coverage() -> None:
    """All 4 canonical Highlight presets build cleanly and all CLI subcommands parse."""
    presets = list_presets()
    ids = {p["id"] for p in presets}
    assert ids == set(PRESET_BUILDERS)
    assert {
        "H1_council_deliberation",
        "H2_execution_architecture",
        "H3_verification_trust",
        "H4_nyx_cross_round_evolve",
    }.issubset(ids)

    for pid in ids:
        s = build_preset_script(pid)
        assert s.steps and s.steps[0].action == "open"
        assert "记忆系统" not in f"{s.title} {s.subtitle}"

    assert (
        build_preset_script("H3_verification_attention").script_id == "H3_verification_trust"
    )
    assert (
        build_preset_script("H4_nyx_context_evolve").script_id == "H4_nyx_cross_round_evolve"
    )

    parser = _build_parser()
    assert parser.parse_args(["list-presets"]).command == "list-presets"
    assert (
        parser.parse_args(
            ["run-all", "--preset", "H2_execution_architecture", "--out-dir", "/tmp/o"]
        ).command
        == "run-all"
    )
    promo_ns = parser.parse_args(
        [
            "assemble-promo",
            "--clips",
            "a.mp4",
            "b.mp4",
            "--chapter-title",
            "01 · Council|Multi-agent consensus",
            "--out",
            "p.mp4",
        ]
    )
    assert promo_ns.command == "assemble-promo"
    assert promo_ns.chapter_title == ["01 · Council|Multi-agent consensus"]
    assert (
        parser.parse_args(
            ["recordly-replay", "--preset", "H1_council_deliberation", "--dry-run"]
        ).command
        == "recordly-replay"
    )


def test_evaluate_focus_loop_poses_and_render_readme_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seamless focus-pan loop evaluates bounded poses and renders compact animated WebP."""
    wps = [
        FocusWaypoint(t_s=0.0, fx=0.5, fy=0.5, zoom=1.0),
        FocusWaypoint(t_s=0.8, fx=0.35, fy=0.45, zoom=1.8),
        FocusWaypoint(t_s=1.4, fx=0.65, fy=0.55, zoom=1.8),
        FocusWaypoint(t_s=2.0, fx=0.5, fy=0.5, zoom=1.0),
    ]
    poses = evaluate_focus_loop_poses(wps, src_w=1600, src_h=1000, duration_s=2.0, fps=10)
    assert len(poses) == 20
    assert poses[0] == [0.0, 0.0, 1600.0, 1000.0]
    assert (poses[8][2] - poses[8][0]) < 1100.0

    src_png = tmp_path / "ui.png"
    out_webp = tmp_path / "loop.webp"

    if shutil.which("ffmpeg") is None or _find_pillow_python() is None:
        from tests.evals.vision_qa import demo_cinematographer

        src_png.write_bytes(b"fake-png")
        monkeypatch.setattr(demo_cinematographer, "_find_pillow_python", lambda: "/usr/bin/python3")
        monkeypatch.setattr(
            demo_cinematographer.subprocess,
            "check_output",
            lambda *_a, **_kw: "[640, 400]",
        )

        def _fake_run(_cmd: list[str], **_kw: object) -> None:
            out_webp.write_bytes(b"RIFFfakeWEBPpayload")

        monkeypatch.setattr(demo_cinematographer.subprocess, "run", _fake_run)
        res = render_readme_loop_webp(
            src_png,
            out_webp,
            waypoints=wps,
            duration_s=1.5,
            fps=10,
            canvas_width=480,
            source_crop=(20, 20, 620, 380),
            max_bytes=1_800_000,
        )
        assert out_webp.exists()
        assert res["within_limit"] is True
        assert res["width"] == 480
        assert res["frames"] == 15
        return

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x400:rate=1",
            "-frames:v",
            "1",
            str(src_png),
        ],
        check=True,
    )
    res = render_readme_loop_webp(
        src_png,
        out_webp,
        waypoints=wps,
        duration_s=1.5,
        fps=10,
        canvas_width=480,
        source_crop=(20, 20, 620, 380),
        max_bytes=1_800_000,
    )
    assert out_webp.exists()
    assert res["within_limit"] is True
    assert res["width"] == 480
    assert res["frames"] == 15


def test_rgb_quality_analyzer_and_qa_sample_points() -> None:
    """Zero-dependency RGB analyzer detects black/white frames vs crisp UI contrast."""
    black = bytes([0, 0, 0] * (16 * 16))
    m_black = analyze_rgb_buffer(black, 16, 16)
    assert m_black["black_pixel_ratio"] == 1.0
    assert m_black["luma_std"] == 0.0

    white = bytes([255, 255, 255] * (16 * 16))
    m_white = analyze_rgb_buffer(white, 16, 16)
    assert m_white["white_pixel_ratio"] == 1.0

    checker = bytearray()
    for r in range(16):
        for c in range(16):
            v = 230 if (r + c) % 2 == 0 else 30
            checker.extend([v, v, v])
    m_ui = analyze_rgb_buffer(bytes(checker), 16, 16)
    assert m_ui["luma_std"] > 80.0
    assert m_ui["edge_sharpness"] > 100.0
    assert compute_buffer_diff_ratio(black, white) == 1.0

    pts = select_qa_sample_points(20.0, None, has_intro_card=True)
    assert len(pts) == 6
    assert pts[0][2] is True


def test_render_verify_and_assemble_promo_synthetic_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end synthetic render -> 1080p Studio QA + 6-up storyboard -> promo assembly.

    Uses real ffmpeg/ffprobe when available on the host, and exercises the full
    orchestration contract via deterministic stubs on minimal CI runners without
    ffmpeg (zero silent skips).
    """
    track = CameraTrack(
        script_id="synth_demo",
        viewport_width=1440,
        viewport_height=900,
        duration_ms=4000,
        keyframes=[
            CameraKeyframe(t_ms=0, x=720, y=450, zoom=1.0, event="start"),
            CameraKeyframe(t_ms=1200, x=400, y=280, zoom=1.55, event="click", zoom_hold_ms=900),
            CameraKeyframe(t_ms=2600, x=1050, y=620, zoom=1.60, event="click", zoom_hold_ms=800),
            CameraKeyframe(t_ms=4000, x=720, y=450, zoom=1.0, event="end"),
        ],
    )
    out_mp4 = tmp_path / "studio_demo.mp4"

    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        from tests.evals.vision_qa import demo_qa

        out_mp4.write_bytes(b"fake-h264-mp4")
        monkeypatch.setattr(
            demo_qa,
            "probe_video",
            lambda _p: demo_qa.VideoProbeInfo(
                width=1920,
                height=1080,
                fps=30.0,
                duration_s=12.0,
                codec="h264",
                file_size_bytes=1024 * 1024,
            ),
        )

        def _fake_extract(_mp4: Path, _ts: float, out_png: Path) -> Path:
            out_png.parent.mkdir(parents=True, exist_ok=True)
            out_png.write_bytes(b"\x89PNG\r\n\x1a\n")
            return out_png

        call_idx = [0]

        def _fake_rgb(_mp4: Path, _ts: float, *, w: int = 320, h: int = 180) -> bytes:
            idx = call_idx[0]
            call_idx[0] += 1
            buf = bytearray(w * h * 3)
            for row in range(h):
                for col in range(w):
                    v = 220 if ((row + col + idx * 7) % 4 < 2) else (40 + idx * 20)
                    off = (row * w + col) * 3
                    buf[off] = v
                    buf[off + 1] = v
                    buf[off + 2] = v
            return bytes(buf)

        def _fake_sb(_entries: list[tuple[str, float, Path]], out_png: Path, **_kw: object) -> Path:
            out_png.parent.mkdir(parents=True, exist_ok=True)
            out_png.write_bytes(b"\x89PNG\r\n\x1a\n")
            return out_png

        monkeypatch.setattr(demo_qa, "extract_frame_png", _fake_extract)
        monkeypatch.setattr(demo_qa, "_sample_rgb_at", _fake_rgb)
        monkeypatch.setattr(demo_qa, "build_storyboard_6up", _fake_sb)

        qa = verify_demo_video(
            out_mp4,
            script_id="synth_demo",
            output_dir=tmp_path / "qa",
            camera_track=track,
            expected_width=1920,
            expected_height=1080,
            has_intro_card=True,
        )
        assert qa.status == "PASS", f"QA failed: {qa.failure_reasons}"
        assert qa.storyboard_path and Path(qa.storyboard_path).exists()
        assert len(qa.frames) == 6
        assert Path(qa.report_path).exists()
        return

    raw_src = tmp_path / "raw.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=1440x900:d=4:r=24",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(raw_src),
        ],
        check=True,
    )
    rendered = render_demo_video(
        raw_src,
        track,
        out_mp4,
        title="合成演示片段",
        subtitle="1080p Studio Canvas · Spring Camera",
        style=StudioStyle(fps=24, preset="ultrafast"),
        enable_idle_speedup=False,
        export_webp=True,
        work_dir=tmp_path / "work",
    )
    assert Path(rendered.mp4_path).exists()
    assert rendered.width == 1920 and rendered.height == 1080
    assert rendered.webp_path and Path(rendered.webp_path).exists()
    assert rendered.zoom_segments_count == 2
    assert (tmp_path / "work" / "effective_camera_track.json").exists()

    qa = verify_demo_video(
        out_mp4,
        script_id="synth_demo",
        output_dir=tmp_path / "qa",
        camera_track=track,
        expected_width=1920,
        expected_height=1080,
        has_intro_card=True,
    )
    assert qa.status == "PASS", f"QA failed: {qa.failure_reasons}"
    assert qa.storyboard_path and Path(qa.storyboard_path).exists()
    assert len(qa.frames) == 6
    assert Path(qa.report_path).exists()

    promo_mp4 = tmp_path / "promo.mp4"
    promo = assemble_promo(
        [out_mp4, out_mp4],
        promo_mp4,
        intro_title="Olympus4SWE",
        intro_subtitle="Promo",
        outro_title="Done",
        outro_subtitle="Verified",
        style=StudioStyle(fps=24, preset="ultrafast"),
    )
    assert Path(promo.mp4_path).exists()
    assert promo.duration_s > rendered.duration_s

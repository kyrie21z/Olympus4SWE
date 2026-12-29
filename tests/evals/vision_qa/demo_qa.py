"""Verify pass: post-render keyframe extraction, deterministic visual QA, and 6-up storyboard."""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tests.evals.vision_qa.demo_cinematographer import find_cjk_font, plan_zoom_segments
from tests.evals.vision_qa.demo_schemas import (
    CameraTrack,
    DemoQAFrameCheck,
    DemoQAReport,
)


@dataclass(frozen=True)
class VideoProbeInfo:
    """Probed media container and stream metadata."""

    width: int
    height: int
    fps: float
    duration_s: float
    codec: str
    file_size_bytes: int


def probe_video(mp4_path: Path) -> VideoProbeInfo:
    """Inspect rendered video metadata via ``ffprobe``."""
    resolved = mp4_path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Video file not found: {resolved}")
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,codec_name:format=duration",
            "-of",
            "json",
            str(resolved),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(res.stdout)
    stream = (data.get("streams") or [{}])[0]
    fmt = data.get("format") or {}
    rate_raw = str(stream.get("r_frame_rate") or "30/1")
    num_s, _, den_s = rate_raw.partition("/")
    fps = float(num_s) / max(1.0, float(den_s or 1.0))
    return VideoProbeInfo(
        width=int(stream.get("width") or 0),
        height=int(stream.get("height") or 0),
        fps=round(fps, 3),
        duration_s=float(fmt.get("duration") or 0.0),
        codec=str(stream.get("codec_name") or ""),
        file_size_bytes=resolved.stat().st_size,
    )


def select_qa_sample_points(
    duration_s: float,
    camera_track: CameraTrack | None = None,
    *,
    intro_card_s: float = 2.0,
    has_intro_card: bool = True,
    has_outro_card: bool = False,
) -> list[tuple[str, float, bool]]:
    """Select 6 canonical storyboard & QA checkpoints: ``(label, timestamp_s, is_title_card)``.

    The 6 canonical beats map directly to the 2x3 storyboard contact sheet:
    1. Chapter Card (or Opening)
    2. Panorama Overview (1.0x)
    3. Zoom-In Transition
    4. Click Close-Up (Peak Zoom)
    5. Smooth Pan Follow / Second Focus
    6. Final Settled State
    """
    dur = max(0.5, duration_s)
    offset = intro_card_s if has_intro_card and dur > intro_card_s + 1.0 else 0.0
    body_end = max(offset + 0.5, dur - (1.8 if has_outro_card and dur > offset + 2.5 else 0.25))
    body_span = max(0.4, body_end - offset)

    points: list[tuple[str, float, bool]] = []
    if has_intro_card and offset > 0.4:
        points.append(("01_chapter_card", min(dur - 0.1, offset * 0.5), True))
    else:
        points.append(("01_opening", min(dur - 0.1, 0.2), False))

    points.append(("02_panorama", min(body_end, offset + min(0.85, body_span * 0.10)), False))

    segments = plan_zoom_segments(camera_track) if camera_track is not None else []
    if segments:
        first = segments[0]
        t_zoom_in = min(body_end, offset + (first.t_in_start + first.t_hold_start) * 0.5)
        t_peak = min(body_end, offset + (first.t_hold_start + first.t_hold_end) * 0.5)
        points.append(("03_zooming_in", t_zoom_in, False))
        points.append(("04_click_closeup", t_peak, False))
        if len(segments) >= 2:
            mid_seg = segments[len(segments) // 2]
            t_follow = min(body_end, offset + (mid_seg.t_hold_start + mid_seg.t_hold_end) * 0.5)
        else:
            t_follow = min(body_end, offset + body_span * 0.68)
        points.append(("05_pan_follow", t_follow, False))
    else:
        points.append(("03_zooming_in", offset + body_span * 0.30, False))
        points.append(("04_click_closeup", offset + body_span * 0.50, False))
        points.append(("05_pan_follow", offset + body_span * 0.72, False))

    points.append(("06_final_state", max(0.1, min(dur - 0.15, body_end - 0.35)), False))

    clamped: list[tuple[str, float, bool]] = []
    for label, ts, is_card in points:
        clamped.append((label, round(max(0.05, min(dur - 0.05, ts)), 3), is_card))
    return clamped


def extract_frame_png(mp4_path: Path, timestamp_s: float, output_png: Path) -> Path:
    """Extract one lossless PNG frame at ``timestamp_s`` from ``mp4_path``."""
    output_png.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, timestamp_s):.3f}",
            "-i",
            str(mp4_path),
            "-frames:v",
            "1",
            str(output_png),
        ],
        check=True,
    )
    if not output_png.exists() or output_png.stat().st_size == 0:
        raise RuntimeError(f"Failed to extract frame at t={timestamp_s:.3f}s from {mp4_path}")
    return output_png


def analyze_rgb_buffer(raw_rgb: bytes, width: int, height: int) -> dict[str, float]:
    """Compute zero-dependency deterministic image quality metrics from RGB24 bytes."""
    expected = width * height * 3
    if len(raw_rgb) < expected or width < 2 or height < 2:
        raise ValueError(f"Invalid RGB24 buffer: got {len(raw_rgb)} bytes for {width}x{height}")

    n_px = width * height
    lumas = [0.0] * n_px
    black_cnt = 0
    white_cnt = 0
    luma_sum = 0.0

    for i in range(n_px):
        off = i * 3
        r = raw_rgb[off]
        g = raw_rgb[off + 1]
        b = raw_rgb[off + 2]
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b
        lumas[i] = y
        luma_sum += y
        if y <= 10.0:
            black_cnt += 1
        elif y >= 248.0:
            white_cnt += 1

    mean_luma = luma_sum / n_px
    var_sum = 0.0
    for y in lumas:
        d = y - mean_luma
        var_sum += d * d
    luma_std = math.sqrt(var_sum / n_px)

    # First-order Sobel-like gradient magnitude for text/UI sharpness verification.
    grad_sum = 0.0
    grad_cnt = (width - 1) * (height - 1)
    for row in range(height - 1):
        row_off = row * width
        next_off = row_off + width
        for col in range(width - 1):
            c = lumas[row_off + col]
            gx = abs(lumas[row_off + col + 1] - c)
            gy = abs(lumas[next_off + col] - c)
            grad_sum += gx + gy
    edge_sharpness = grad_sum / max(1, grad_cnt)

    return {
        "mean_luma": round(mean_luma, 3),
        "luma_std": round(luma_std, 3),
        "edge_sharpness": round(edge_sharpness, 3),
        "black_pixel_ratio": round(black_cnt / n_px, 4),
        "white_pixel_ratio": round(white_cnt / n_px, 4),
    }


def _sample_rgb_at(mp4_path: Path, timestamp_s: float, *, w: int = 320, h: int = 180) -> bytes:
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, timestamp_s):.3f}",
            "-i",
            str(mp4_path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={w}:{h}:flags=area",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    return res.stdout[: w * h * 3]


def compute_buffer_diff_ratio(buf_a: bytes, buf_b: bytes, *, channel_threshold: int = 14) -> float:
    """Return fraction of pixels that changed meaningfully between two equal-size RGB buffers."""
    n_px = min(len(buf_a), len(buf_b)) // 3
    if n_px <= 0:
        return 0.0
    changed = 0
    for i in range(0, n_px * 3, 3):
        if (
            abs(buf_a[i] - buf_b[i]) > channel_threshold
            or abs(buf_a[i + 1] - buf_b[i + 1]) > channel_threshold
            or abs(buf_a[i + 2] - buf_b[i + 2]) > channel_threshold
        ):
            changed += 1
    return changed / n_px


def build_storyboard_6up(
    frame_entries: list[tuple[str, float, Path]],
    output_png: Path,
    *,
    tile_width: int = 640,
    tile_height: int = 360,
) -> Path:
    """Compose a 2x3 contact sheet (``storyboard_6up.png``) with crisp labels via ``ffmpeg``."""
    if not frame_entries:
        raise ValueError("build_storyboard_6up requires at least 1 frame")
    # Pad/trim cleanly to 6 tiles (2 rows x 3 columns).
    entries = list(frame_entries[:6])
    while len(entries) < 6:
        entries.append(entries[-1])

    output_png.parent.mkdir(parents=True, exist_ok=True)
    font_path = find_cjk_font()
    font_opt = f":fontfile='{font_path}'" if font_path else ""

    cmd = ["ffmpeg", "-y", "-v", "error"]
    for _, _, p in entries:
        cmd.extend(["-i", str(p)])

    filter_parts: list[str] = []
    with tempfile.TemporaryDirectory(prefix="o4s_sb_") as tmp:
        tmp_dir = Path(tmp)
        for idx, (label, ts, _) in enumerate(entries):
            lbl_file = tmp_dir / f"lbl_{idx}.txt"
            pretty = label.replace("_", " ").upper()
            lbl_file.write_text(f"{pretty}  ({ts:.1f}s)", encoding="utf-8")
            filter_parts.append(
                f"[{idx}:v]scale={tile_width}:{tile_height}:flags=lanczos,"
                "drawbox=x=0:y=ih-36:w=iw:h=36:color=0x0f1013@0.82:t=fill,"
                f"drawtext=textfile='{lbl_file}'{font_opt}:fontcolor=0xF7F7F5:fontsize=16:"
                f"x=14:y=h-26[t{idx}]"
            )
        w = tile_width
        h = tile_height
        pad = 12
        layout = (
            f"0_0|{w + pad}_0|{2 * (w + pad)}_0|"
            f"0_{h + pad}|{w + pad}_{h + pad}|{2 * (w + pad)}_{h + pad}"
        )
        filter_parts.append(
            f"[t0][t1][t2][t3][t4][t5]xstack=inputs=6:layout={layout}:fill=0x16181d[grid]"
        )
        fc_path = tmp_dir / "sb_filter.txt"
        fc_path.write_text(";\n".join(filter_parts), encoding="utf-8")
        cmd.extend(
            [
                "-filter_complex_script",
                str(fc_path),
                "-map",
                "[grid]",
                "-frames:v",
                "1",
                str(output_png),
            ]
        )
        subprocess.run(cmd, check=True)
    return output_png


def render_demo_qa_markdown(report: DemoQAReport) -> str:
    """Render a presentation-ready Markdown QA report + blind Vision QA review prompt."""
    lines: list[str] = [
        f"# Demo Video QA Report — `{report.script_id}`",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Verdict | **{report.status}** |",
        f"| Video Path | `{report.video_path}` |",
        f"| Resolution / FPS | `{report.width}x{report.height}` "
        f"@ `{report.fps}` fps (`{report.codec}`) |",
        f"| Duration | `{report.duration_s:.2f}s` |",
        f"| File Size | `{report.file_size_bytes / (1024 * 1024):.2f} MB` |",
        f"| Motion Coverage | `{report.motion_coverage_ratio:.1%}` |",
        f"| Sidecar Forensic Errors | `{report.forensic_errors_count}` |",
        f"| Storyboard (2x3) | `{report.storyboard_path or '-'}` |",
        "",
    ]

    if report.failure_reasons:
        lines.extend(["## Failure Reasons", ""])
        for reason in report.failure_reasons:
            lines.append(f"- {reason}")
        lines.append("")

    if report.storyboard_path:
        lines.extend(
            [
                "## 6-Frame Keybeat Storyboard (2x3)",
                "",
                f"![storyboard]({report.storyboard_path})",
                "",
            ]
        )

    lines.extend(
        [
            "## Keyframe Quality Checks",
            "",
            "| # | Beat | Time | Mean Luma | Contrast (Std) | Sharpness "
            "| Black % | White % | Pass | Frame |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for f in report.frames:
        status_txt = "PASS" if f.passed else f"FAIL ({'; '.join(f.issues)})"
        lines.append(
            f"| {f.frame_index:02d} | `{f.label}` | `{f.timestamp_s:.2f}s` | "
            f"`{f.mean_luma:.1f}` | `{f.luma_std:.1f}` | `{f.edge_sharpness:.2f}` | "
            f"`{f.black_pixel_ratio:.1%}` | `{f.white_pixel_ratio:.1%}` | {status_txt} | "
            f"`{f.image_path}` |"
        )
    lines.append("")

    lines.extend(
        [
            "## Blind Vision QA Review Prompt (Optional Human / Agent Audit)",
            "",
            "```text",
            "Inspect the 2x3 storyboard and extracted keyframes listed above and confirm:",
            "1. Camera zooms smoothly onto clicked/focused UI elements without cropping labels.",
            "2. All UI copy and Chinese/English titles are razor-sharp and readable at 1080p.",
            "3. Zero desktop clutter, OS chrome leaks, personal paths, or console errors appear.",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def verify_demo_video(
    mp4_path: Path,
    *,
    script_id: str,
    output_dir: Path,
    camera_track: CameraTrack | None = None,
    expected_width: int = 1920,
    expected_height: int = 1080,
    min_duration_s: float = 3.0,
    has_intro_card: bool = True,
    intro_card_s: float = 2.0,
    has_outro_card: bool = False,
    forensic_errors_count: int = 0,
    sample_points: list[tuple[str, float, bool]] | None = None,
) -> DemoQAReport:
    """Run frame extraction, visual QA assertions, 6-up storyboard, and Markdown report."""
    out_dir = output_dir.resolve()
    frames_dir = out_dir / "qa_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    probe = probe_video(mp4_path)
    failures: list[str] = []

    if probe.width != expected_width or probe.height != expected_height:
        failures.append(
            f"Resolution mismatch: got {probe.width}x{probe.height}, "
            f"expected {expected_width}x{expected_height}"
        )
    if probe.codec != "h264":
        failures.append(f"Unexpected codec {probe.codec!r} (expected 'h264')")
    if probe.duration_s < min_duration_s:
        failures.append(f"Video too short: {probe.duration_s:.2f}s < minimum {min_duration_s:.2f}s")
    if forensic_errors_count > 0:
        failures.append(f"Forensic sidecar recorded {forensic_errors_count} console/HTTP error(s)")

    resolved_points = (
        sample_points
        if sample_points is not None
        else select_qa_sample_points(
            probe.duration_s,
            camera_track,
            intro_card_s=intro_card_s,
            has_intro_card=has_intro_card,
            has_outro_card=has_outro_card,
        )
    )

    checks: list[DemoQAFrameCheck] = []
    rgb_buffers: list[bytes] = []
    storyboard_inputs: list[tuple[str, float, Path]] = []

    for idx, (label, ts, is_card) in enumerate(resolved_points):
        png_path = frames_dir / f"frame_{idx + 1:02d}_{label}.png"
        extract_frame_png(mp4_path, ts, png_path)
        rgb = _sample_rgb_at(mp4_path, ts, w=320, h=180)
        metrics = analyze_rgb_buffer(rgb, 320, 180)
        rgb_buffers.append(rgb)
        storyboard_inputs.append((label, ts, png_path))

        frame_issues: list[str] = []
        if is_card:
            if metrics["luma_std"] < 4.0:
                frame_issues.append("title card appears completely blank")
        else:
            if metrics["black_pixel_ratio"] > 0.92:
                frame_issues.append("frame is nearly pure black")
            if metrics["white_pixel_ratio"] > 0.96:
                frame_issues.append("frame is nearly pure white")
            if metrics["luma_std"] < 8.0:
                frame_issues.append(f"low visual contrast (std={metrics['luma_std']:.1f})")
            if metrics["edge_sharpness"] < 2.0:
                frame_issues.append(
                    f"blurry or empty UI frame (sharpness={metrics['edge_sharpness']:.2f})"
                )

        passed = len(frame_issues) == 0
        if not passed:
            failures.append(f"Frame {idx + 1:02d} ({label} @ {ts:.2f}s): {'; '.join(frame_issues)}")

        checks.append(
            DemoQAFrameCheck(
                frame_index=idx + 1,
                label=label,
                timestamp_s=ts,
                image_path=str(png_path),
                is_title_card=is_card,
                mean_luma=metrics["mean_luma"],
                luma_std=metrics["luma_std"],
                edge_sharpness=metrics["edge_sharpness"],
                black_pixel_ratio=metrics["black_pixel_ratio"],
                white_pixel_ratio=metrics["white_pixel_ratio"],
                passed=passed,
                issues=frame_issues,
            )
        )

    # Verify consecutive content frames actually advance visually (no frozen recording).
    diffs: list[float] = []
    for a, b in zip(rgb_buffers, rgb_buffers[1:], strict=False):
        diffs.append(compute_buffer_diff_ratio(a, b))
    active_transitions = sum(1 for d in diffs if d >= 0.015)
    motion_coverage = active_transitions / max(1, len(diffs))
    if diffs and max(diffs) < 0.015:
        failures.append("Extracted frames show near-zero visual progression (frozen capture)")

    storyboard_path = out_dir / "storyboard_6up.png"
    build_storyboard_6up(storyboard_inputs, storyboard_path)

    report_path = out_dir / "demo_qa_report.md"
    status = "PASS" if not failures else "FAIL"
    report = DemoQAReport(
        script_id=script_id,
        video_path=str(mp4_path.resolve()),
        report_path=str(report_path),
        storyboard_path=str(storyboard_path),
        status=status,
        width=probe.width,
        height=probe.height,
        fps=probe.fps,
        duration_s=probe.duration_s,
        codec=probe.codec,
        file_size_bytes=probe.file_size_bytes,
        forensic_errors_count=forensic_errors_count,
        motion_coverage_ratio=round(motion_coverage, 4),
        frames=checks,
        failure_reasons=failures,
    )
    report_path.write_text(render_demo_qa_markdown(report), encoding="utf-8")
    (out_dir / "demo_qa_report.json").write_text(
        json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report

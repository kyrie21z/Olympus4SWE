"""Studio cinematographer: critically-damped spring camera, 1080p Studio canvas, T3 title cards.

Clean-Room camera motion design notes
-------------------------------------
Informed by principles validated in modern automated screencast editors (such as
Screen Studio and Recordly's public motion model, strictly re-implemented from
first principles with zero copied code):

1. **Damped harmonic oscillator camera spring**: Instead of raw linear pans or
   snappy cuts, zoom and focus transitions follow an analytic critically-damped
   spring (Hooke's law ``F = -k*x - c*v``, damping ratio ``zeta >= 1.0``) driven
   by an eased target curve and pre-sampled at 240 Hz into a normalized finite
   profile. This eliminates overshoot, removes integer-pixel jitter, and yields
   an organic deceleration settle.
2. **Anti-jitter focus merging**: Adjacent clicks/typing beats separated by less
   than ``merge_gap_s`` stay zoomed in and smoothly pan between targets instead
   of oscillating back to 1.0x between consecutive interactions.
3. **1080p Studio stage composition**: The 1440x900 browser capture is framed
   inside a neutral 1920x1080 warm-stone Studio canvas (centered with generous
   breathing margins, 14px antialiased rounded corners, and a dual-layer contact
   + ambient elevation shadow stack).
4. **Sub-pixel floating-point crop resampling**: Frames are cropped using
   floating-point ``box=(x0, y0, x1, y1)`` with ``BICUBIC``/``LANCZOS``
   resampling piped directly into ``ffmpeg`` H.264 ``yuv420p`` at 30 fps —
   completely eliminating the integer-pixel jitter of ``ffmpeg zoompan``.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.evals.vision_qa.demo_schemas import (
    CameraKeyframe,
    CameraTrack,
    ChapterMarker,
    DemoRenderResult,
)


@dataclass(frozen=True)
class StudioStyle:
    """Visual styling constants for the 1080p T3/Linear-inspired Studio stage."""

    canvas_width: int = 1920
    canvas_height: int = 1080
    fps: int = 30
    # Warm-stone neutral studio backdrop (subtle top-to-bottom + radial tone, no flashy gradients)
    bg_center_rgb: tuple[int, int, int] = (242, 241, 237)
    bg_edge_rgb: tuple[int, int, int] = (229, 227, 221)
    # Title card palette: restrained neutral ink on warm alabaster (or deep charcoal option)
    card_bg_rgb: tuple[int, int, int] = (15, 16, 19)
    card_fg_rgb: tuple[int, int, int] = (247, 247, 245)
    card_muted_rgb: tuple[int, int, int] = (152, 155, 163)
    card_accent_rgb: tuple[int, int, int] = (212, 212, 216)
    # Window framing inside 1920x1080 (leaves crisp breathing margins)
    margin_x: int = 144
    margin_y: int = 54
    corner_radius: int = 14
    border_rgb: tuple[int, int, int] = (212, 210, 204)
    crf: int = 17
    preset: str = "medium"

    @property
    def frame_rect(self) -> tuple[int, int, int, int]:
        """Return ``(x, y, width, height)`` of the centered 16:10 browser stage."""
        avail_w = self.canvas_width - 2 * self.margin_x
        avail_h = self.canvas_height - 2 * self.margin_y
        # Preserve 1440:900 (1.6) aspect ratio cleanly inside the 16:9 Studio canvas.
        target_aspect = 1440.0 / 900.0
        if avail_w / avail_h > target_aspect:
            h = avail_h
            w = int(round(h * target_aspect))
        else:
            w = avail_w
            h = int(round(w / target_aspect))
        # Ensure even dimensions for crisp resampling.
        w -= w % 2
        h -= h % 2
        x = (self.canvas_width - w) // 2
        y = (self.canvas_height - h) // 2
        return (x, y, w, h)


@dataclass(frozen=True)
class ZoomSegment:
    """One camera focus beat with spring-eased zoom-in, hold, optional pan, and zoom-out."""

    t_in_start: float
    t_hold_start: float
    t_hold_end: float
    t_out_end: float
    focus_x: float
    focus_y: float
    target_zoom: float
    pan_from_x: float | None = None
    pan_from_y: float | None = None
    pan_from_zoom: float | None = None


@dataclass(frozen=True)
class CameraPose:
    """Sub-pixel floating-point camera viewport crop for one timestamp."""

    t_s: float
    cx: float
    cy: float
    zoom: float
    crop_x0: float
    crop_y0: float
    crop_x1: float
    crop_y1: float

    @property
    def crop_w(self) -> float:
        return self.crop_x1 - self.crop_x0

    @property
    def crop_h(self) -> float:
        return self.crop_y1 - self.crop_y0


@dataclass(frozen=True)
class IdleInterval:
    """A low-activity segment eligible for clean time-compression."""

    start_s: float
    end_s: float
    speed: float


def _ease_out_cubic(p: float) -> float:
    u = max(0.0, min(1.0, p))
    inv = 1.0 - u
    return 1.0 - inv * inv * inv


def build_spring_profile(
    duration_s: float,
    *,
    stiffness: float = 170.0,
    damping_ratio: float = 1.06,
    mass: float = 1.0,
    sample_hz: int = 240,
) -> list[float]:
    """Pre-sample an analytic critically/slightly-overdamped spring response on ``[0, 1]``.

    Solving ``m*x'' + c*x' + k*(x - target(t)) = 0`` with ``c = 2*zeta*sqrt(k*m)``
    at 240 Hz produces a deterministic, overshoot-free finite easing curve.
    """
    if duration_s <= 0.0:
        return [0.0, 1.0]
    dt = 1.0 / float(sample_hz)
    c = 2.0 * damping_ratio * math.sqrt(stiffness * mass)
    x = 0.0
    v = 0.0
    samples: list[float] = [0.0]
    max_steps = max(4, int(math.ceil((duration_s + 1.5) * sample_hz)))
    for i in range(1, max_steps + 1):
        t = i * dt
        target = _ease_out_cubic(t / duration_s)
        acc = (stiffness * (target - x) - c * v) / mass
        v += acc * dt
        x += v * dt
        samples.append(max(0.0, min(1.0, x)))
        if t >= duration_s and x >= 0.9985 and abs(v) < 0.02:
            break
    final = samples[-1] if samples[-1] > 1e-6 else 1.0
    normalized = [min(1.0, max(0.0, s / final)) for s in samples]
    normalized[0] = 0.0
    normalized[-1] = 1.0
    return normalized


_SPRING_PROFILE_CACHE: dict[tuple[int, int], list[float]] = {}


def sample_spring_ease(progress: float, duration_s: float = 0.65) -> float:
    """Evaluate the cached spring-damped easing curve at normalized ``progress`` in ``[0, 1]``."""
    if progress <= 0.0:
        return 0.0
    if progress >= 1.0:
        return 1.0
    key = (int(round(duration_s * 1000)), 106)
    profile = _SPRING_PROFILE_CACHE.get(key)
    if profile is None:
        profile = build_spring_profile(max(0.15, duration_s))
        _SPRING_PROFILE_CACHE[key] = profile
    pos = progress * (len(profile) - 1)
    lo = int(math.floor(pos))
    hi = min(len(profile) - 1, lo + 1)
    frac = pos - lo
    return profile[lo] + (profile[hi] - profile[lo]) * frac


def plan_zoom_segments(
    track: CameraTrack,
    *,
    transition_in_s: float = 0.58,
    transition_out_s: float = 0.68,
    merge_gap_s: float = 1.35,
    min_zoom: float = 1.05,
    max_zoom: float = 1.75,
) -> list[ZoomSegment]:
    """Compile raw interaction keyframes into smooth, non-twitchy ``ZoomSegment`` beats.

    Consecutive interactions closer than ``merge_gap_s`` stay zoomed in and pan
    smoothly from the previous focus point to the next instead of oscillating
    back to 1.0x.
    """
    duration_s = max(0.1, track.duration_ms / 1000.0)
    raw_beats: list[tuple[float, float, float, float, float]] = []
    for kf in track.keyframes:
        if (
            kf.event in {"click", "double_click", "type", "hover", "scroll", "wait", "press"}
            and kf.zoom >= min_zoom
        ):
            t_s = kf.t_ms / 1000.0
            hold_s = max(0.85, (kf.zoom_hold_ms or 1250) / 1000.0)
            target_z = min(max_zoom, max(1.0, kf.zoom))
            fx, fy = kf.effective_focus
            raw_beats.append((t_s, hold_s, fx, fy, target_z))

    if not raw_beats:
        return []

    raw_beats.sort(key=lambda item: item[0])
    segments: list[ZoomSegment] = []

    for idx, (t_evt, hold_s, fx, fy, tz) in enumerate(raw_beats):
        t_in_start = max(0.0, t_evt - transition_in_s * 0.72)
        t_hold_start = max(t_in_start + 0.12, t_evt + transition_in_s * 0.28)
        t_hold_end = min(duration_s, t_hold_start + hold_s)
        t_out_end = min(duration_s, t_hold_end + transition_out_s)

        pan_from_x: float | None = None
        pan_from_y: float | None = None
        pan_from_zoom: float | None = None

        if segments:
            prev = segments[-1]
            gap = t_in_start - prev.t_hold_end
            if gap < merge_gap_s:
                # Seamlessly chain into a smooth pan instead of zooming out & back in.
                pan_start = max(prev.t_hold_start + 0.35, min(prev.t_hold_end, t_evt - 0.38))
                segments[-1] = ZoomSegment(
                    t_in_start=prev.t_in_start,
                    t_hold_start=prev.t_hold_start,
                    t_hold_end=pan_start,
                    t_out_end=pan_start,
                    focus_x=prev.focus_x,
                    focus_y=prev.focus_y,
                    target_zoom=prev.target_zoom,
                    pan_from_x=prev.pan_from_x,
                    pan_from_y=prev.pan_from_y,
                    pan_from_zoom=prev.pan_from_zoom,
                )
                t_in_start = pan_start
                t_hold_start = max(t_in_start + 0.28, t_evt + 0.12)
                t_hold_end = min(duration_s, max(t_hold_start + 0.65, t_hold_start + hold_s))
                t_out_end = min(duration_s, t_hold_end + transition_out_s)
                pan_from_x = prev.focus_x
                pan_from_y = prev.focus_y
                pan_from_zoom = prev.target_zoom
            elif t_in_start < prev.t_out_end:
                mid = (prev.t_hold_end + t_hold_start) / 2.0
                segments[-1] = ZoomSegment(
                    t_in_start=prev.t_in_start,
                    t_hold_start=prev.t_hold_start,
                    t_hold_end=min(prev.t_hold_end, mid),
                    t_out_end=mid,
                    focus_x=prev.focus_x,
                    focus_y=prev.focus_y,
                    target_zoom=prev.target_zoom,
                    pan_from_x=prev.pan_from_x,
                    pan_from_y=prev.pan_from_y,
                    pan_from_zoom=prev.pan_from_zoom,
                )
                t_in_start = mid

        # Ensure final segment gracefully returns to 1.0x before clip ends if time allows.
        if idx == len(raw_beats) - 1 and t_out_end > duration_s:
            t_out_end = duration_s
            t_hold_end = min(t_hold_end, max(t_hold_start, t_out_end - 0.35))

        segments.append(
            ZoomSegment(
                t_in_start=t_in_start,
                t_hold_start=t_hold_start,
                t_hold_end=t_hold_end,
                t_out_end=t_out_end,
                focus_x=fx,
                focus_y=fy,
                target_zoom=tz,
                pan_from_x=pan_from_x,
                pan_from_y=pan_from_y,
                pan_from_zoom=pan_from_zoom,
            )
        )

    return segments


def _clamp_crop(
    cx: float,
    cy: float,
    zoom: float,
    width: int,
    height: int,
) -> tuple[float, float, float, float, float, float]:
    """Compute floating-point crop box strictly clamped inside ``[0, width] x [0, height]``."""
    z = max(1.0, zoom)
    crop_w = float(width) / z
    crop_h = float(height) / z
    x0 = max(0.0, min(float(width) - crop_w, cx - crop_w / 2.0))
    y0 = max(0.0, min(float(height) - crop_h, cy - crop_h / 2.0))
    x1 = x0 + crop_w
    y1 = y0 + crop_h
    return (x0 + crop_w / 2.0, y0 + crop_h / 2.0, x0, y0, x1, y1)


def evaluate_camera_pose(
    t_s: float,
    segments: list[ZoomSegment],
    width: int,
    height: int,
) -> CameraPose:
    """Evaluate exact sub-pixel floating-point camera pose at ``t_s`` seconds."""
    center_x = width / 2.0
    center_y = height / 2.0

    for seg in segments:
        if t_s < seg.t_in_start:
            break
        if t_s <= seg.t_out_end or (seg.t_out_end == seg.t_hold_end and t_s < seg.t_hold_end):
            if t_s < seg.t_hold_start:
                span = max(1e-6, seg.t_hold_start - seg.t_in_start)
                u = sample_spring_ease((t_s - seg.t_in_start) / span, duration_s=span)
                if seg.pan_from_x is not None and seg.pan_from_y is not None:
                    z0 = seg.pan_from_zoom or seg.target_zoom
                    cx = seg.pan_from_x + (seg.focus_x - seg.pan_from_x) * u
                    cy = seg.pan_from_y + (seg.focus_y - seg.pan_from_y) * u
                    zoom = z0 + (seg.target_zoom - z0) * u
                else:
                    cx = center_x + (seg.focus_x - center_x) * u
                    cy = center_y + (seg.focus_y - center_y) * u
                    zoom = 1.0 + (seg.target_zoom - 1.0) * u
            elif t_s <= seg.t_hold_end:
                cx = seg.focus_x
                cy = seg.focus_y
                zoom = seg.target_zoom
            else:
                span = max(1e-6, seg.t_out_end - seg.t_hold_end)
                u = sample_spring_ease((t_s - seg.t_hold_end) / span, duration_s=span)
                cx = seg.focus_x + (center_x - seg.focus_x) * u
                cy = seg.focus_y + (center_y - seg.focus_y) * u
                zoom = seg.target_zoom + (1.0 - seg.target_zoom) * u

            rcx, rcy, x0, y0, x1, y1 = _clamp_crop(cx, cy, zoom, width, height)
            return CameraPose(
                t_s=t_s,
                cx=rcx,
                cy=rcy,
                zoom=zoom,
                crop_x0=x0,
                crop_y0=y0,
                crop_x1=x1,
                crop_y1=y1,
            )

    return CameraPose(
        t_s=t_s,
        cx=center_x,
        cy=center_y,
        zoom=1.0,
        crop_x0=0.0,
        crop_y0=0.0,
        crop_x1=float(width),
        crop_y1=float(height),
    )


def detect_idle_intervals(
    track: CameraTrack,
    *,
    idle_threshold_s: float = 3.5,
    keep_padding_s: float = 0.8,
    speedup_factor: float = 3.0,
) -> list[IdleInterval]:
    """Identify long idle wait spans that can be cleanly accelerated.

    Spans starting from a keyframe marked ``keep_realtime=True`` (e.g. live
    theater auto-replay or intentional content-reading holds) are never sped up.
    """
    active_kfs = sorted(
        (
            kf
            for kf in track.keyframes
            if kf.event
            in {"start", "click", "double_click", "hover", "type", "press", "scroll", "end"}
            or kf.keep_realtime
        ),
        key=lambda kf: kf.t_ms,
    )
    if len(active_kfs) < 2:
        return []
    intervals: list[IdleInterval] = []
    for kf0, kf1 in zip(active_kfs, active_kfs[1:], strict=False):
        if kf0.keep_realtime:
            continue
        t0 = kf0.t_ms / 1000.0
        t1 = kf1.t_ms / 1000.0
        if t1 - t0 >= idle_threshold_s:
            s0 = t0 + keep_padding_s
            s1 = t1 - keep_padding_s
            if s1 - s0 >= 1.2:
                intervals.append(IdleInterval(start_s=s0, end_s=s1, speed=speedup_factor))
    return intervals


def remap_timestamp_for_speedup(t_s: float, intervals: list[IdleInterval]) -> float:
    """Map an original timestamp to its accelerated timeline position."""
    if not intervals:
        return t_s
    saved = 0.0
    for iv in intervals:
        if t_s <= iv.start_s:
            break
        if t_s >= iv.end_s:
            saved += (iv.end_s - iv.start_s) * (1.0 - 1.0 / iv.speed)
        else:
            saved += (t_s - iv.start_s) * (1.0 - 1.0 / iv.speed)
            break
    return max(0.0, t_s - saved)


def remap_camera_track_for_speedup(
    track: CameraTrack,
    intervals: list[IdleInterval],
) -> CameraTrack:
    """Return a copy of ``CameraTrack`` with all timestamps remapped for idle speedup."""
    if not intervals:
        return track
    new_kfs = [
        CameraKeyframe(
            t_ms=int(round(remap_timestamp_for_speedup(kf.t_ms / 1000.0, intervals) * 1000)),
            x=kf.x,
            y=kf.y,
            focus_x=kf.focus_x,
            focus_y=kf.focus_y,
            zoom=kf.zoom,
            event=kf.event,
            step_index=kf.step_index,
            caption=kf.caption,
            zoom_hold_ms=kf.zoom_hold_ms,
            keep_realtime=kf.keep_realtime,
        )
        for kf in track.keyframes
    ]
    new_chapters = [
        ChapterMarker(
            t_ms=int(round(remap_timestamp_for_speedup(ch.t_ms / 1000.0, intervals) * 1000)),
            title=ch.title,
            subtitle=ch.subtitle,
            duration_ms=ch.duration_ms,
        )
        for ch in track.chapters
    ]
    new_dur_ms = int(
        round(remap_timestamp_for_speedup(track.duration_ms / 1000.0, intervals) * 1000)
    )
    return CameraTrack(
        script_id=track.script_id,
        viewport_width=track.viewport_width,
        viewport_height=track.viewport_height,
        duration_ms=new_dur_ms,
        keyframes=new_kfs,
        chapters=new_chapters,
    )


def find_cjk_font() -> str | None:
    """Locate a crisp CJK-capable font installed on the host."""
    candidates = [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    if shutil.which("fc-match"):
        for query in ("Noto Sans CJK SC", "Noto Serif CJK SC", "sans-serif"):
            res = subprocess.run(
                ["fc-match", "-f", "%{file}\n", query],
                capture_output=True,
                text=True,
                check=False,
            )
            found = res.stdout.strip().splitlines()
            if found and Path(found[0]).exists():
                return found[0]
    return None


def _find_pillow_python() -> str | None:
    """Locate a Python interpreter with Pillow installed (current env first, then host fallback)."""
    try:
        import PIL  # noqa: F401

        return sys.executable
    except ImportError:
        pass
    candidates: list[str] = []
    for env_key in ("DEMO_STUDIO_PIL_PYTHON",):
        if os.environ.get(env_key):
            candidates.append(os.environ[env_key])
    for exe in (
        str(Path.home() / "miniconda3" / "bin" / "python3"),
        str(Path.home() / "anaconda3" / "bin" / "python3"),
        "/usr/bin/python3",
        shutil.which("python3") or "",
    ):
        if exe and exe not in candidates and Path(exe).exists():
            candidates.append(exe)
    for exe in candidates:
        probe = subprocess.run(
            [exe, "-c", "import PIL; print('ok')"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0 and "ok" in probe.stdout:
            return exe
    return None


def _probe_media_info(path: Path) -> dict[str, Any]:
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
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(res.stdout)
    stream = (data.get("streams") or [{}])[0]
    fmt = data.get("format") or {}
    dur = float(fmt.get("duration") or 0.0)
    if dur <= 0.0:
        # WebM streams from Playwright sometimes omit container duration until packet scan.
        res2 = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-count_packets",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=nb_read_packets,r_frame_rate,duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res2.returncode == 0:
            s2 = (json.loads(res2.stdout).get("streams") or [{}])[0]
            if s2.get("duration"):
                dur = float(s2["duration"])
            elif s2.get("nb_read_packets"):
                num, _, den = str(s2.get("r_frame_rate", "24/1")).partition("/")
                fps_est = float(num) / max(1.0, float(den or 1.0))
                dur = float(s2["nb_read_packets"]) / max(1.0, fps_est)
    return {
        "width": int(stream.get("width") or 1440),
        "height": int(stream.get("height") or 900),
        "codec": str(stream.get("codec_name") or ""),
        "duration_s": dur,
    }


def _apply_idle_speedup_ffmpeg(
    input_video: Path,
    output_video: Path,
    *,
    duration_s: float,
    intervals: list[IdleInterval],
    fps: int,
) -> Path:
    """Apply lossless-grade segment speed compression to idle spans."""
    if not intervals:
        return input_video
    parts: list[tuple[float, float, float]] = []
    cursor = 0.0
    for iv in intervals:
        if iv.start_s > cursor + 0.02:
            parts.append((cursor, iv.start_s, 1.0))
        parts.append((iv.start_s, iv.end_s, iv.speed))
        cursor = iv.end_s
    if duration_s > cursor + 0.02:
        parts.append((cursor, duration_s, 1.0))

    filter_lines: list[str] = []
    labels: list[str] = []
    for idx, (s0, s1, spd) in enumerate(parts):
        lbl = f"v{idx}"
        filter_lines.append(
            f"[0:v]trim=start={s0:.4f}:end={s1:.4f},setpts=(PTS-STARTPTS)/{spd:.4f}[{lbl}]"
        )
        labels.append(f"[{lbl}]")
    filter_lines.append(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0,fps={fps}[vout]")

    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tf:
        tf.write(";\n".join(filter_lines))
        script_path = Path(tf.name)
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(input_video),
                "-filter_complex_script",
                str(script_path),
                "-map",
                "[vout]",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "14",
                "-pix_fmt",
                "yuv420p",
                str(output_video),
            ],
            check=True,
        )
    finally:
        script_path.unlink(missing_ok=True)
    return output_video


# Standalone worker invoked under a Pillow-capable Python for exact sub-pixel 1080p Studio framing.
_PIL_STUDIO_WORKER = r"""
import json, math, subprocess, sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont


def make_studio_backdrop(w, h, center_rgb, edge_rgb):
    # Render subtle radial Studio neutral vignette at 1/4 res then smoothly upscale.
    sw, sh = max(2, w // 4), max(2, h // 4)
    img = Image.new("RGB", (sw, sh), center_rgb)
    px = img.load()
    cx, cy = sw * 0.5, sh * 0.44
    max_r = math.hypot(sw * 0.62, sh * 0.62)
    cr, cg, cb = center_rgb
    er, eg, eb = edge_rgb
    for y in range(sh):
        dy = y - cy
        for x in range(sw):
            r = min(1.0, math.hypot(x - cx, dy) / max_r)
            t = r * r
            px[x, y] = (
                int(cr + (er - cr) * t),
                int(cg + (eg - cg) * t),
                int(cb + (eb - cb) * t),
            )
    return img.resize((w, h), resample=Image.Resampling.BICUBIC)


def build_stage_assets(
    canvas_w, canvas_h, fx, fy, fw, fh, radius, center_rgb, edge_rgb, border_rgb
):
    base = make_studio_backdrop(canvas_w, canvas_h, center_rgb, edge_rgb).convert("RGBA")

    # Dual-layer shadow stack: broad ambient elevation + tight contact shadow.
    for offset_y, blur_r, alpha, spread in (
        (26, 44, 42, 2),
        (8, 16, 26, 0),
        (2, 4, 22, 0),
    ):
        shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(shadow)
        draw.rounded_rectangle(
            [fx - spread, fy + offset_y - spread, fx + fw + spread, fy + fh + offset_y + spread],
            radius=radius + spread,
            fill=(15, 17, 22, alpha),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=blur_r))
        base = Image.alpha_composite(base, shadow)

    # Subtle 1px neutral frame hairline behind the rounded window.
    ring = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    rdraw = ImageDraw.Draw(ring)
    rdraw.rounded_rectangle(
        [fx - 1, fy - 1, fx + fw + 1, fy + fh + 1],
        radius=radius + 1,
        outline=(border_rgb[0], border_rgb[1], border_rgb[2], 210),
        width=1,
    )
    base = Image.alpha_composite(base, ring)

    # 4x supersampled antialiased rounded-rect mask for razor-sharp corners.
    scale = 4
    mask_hi = Image.new("L", (fw * scale, fh * scale), 0)
    mdraw = ImageDraw.Draw(mask_hi)
    mdraw.rounded_rectangle(
        [0, 0, fw * scale - 1, fh * scale - 1],
        radius=radius * scale,
        fill=255,
    )
    mask = mask_hi.resize((fw, fh), resample=Image.Resampling.LANCZOS)
    return base.convert("RGB"), mask


def render_main(cfg_path):
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    src_w, src_h = cfg["src_w"], cfg["src_h"]
    canvas_w, canvas_h = cfg["canvas_w"], cfg["canvas_h"]
    fx, fy, fw, fh = cfg["frame_rect"]
    fps = cfg["fps"]
    poses = cfg["poses"]

    backdrop, mask = build_stage_assets(
        canvas_w,
        canvas_h,
        fx,
        fy,
        fw,
        fh,
        cfg["corner_radius"],
        tuple(cfg["bg_center_rgb"]),
        tuple(cfg["bg_edge_rgb"]),
        tuple(cfg["border_rgb"]),
    )

    dec = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            cfg["input_video"],
            "-vf",
            f"fps={fps},scale={src_w}:{src_h}:flags=lanczos",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        stdout=subprocess.PIPE,
    )
    enc = subprocess.Popen(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{canvas_w}x{canvas_h}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-c:v",
            "libx264",
            "-preset",
            cfg["preset"],
            "-crf",
            str(cfg["crf"]),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            cfg["output_mp4"],
        ],
        stdin=subprocess.PIPE,
    )

    frame_bytes = src_w * src_h * 3
    idx = 0
    last_pose = poses[-1] if poses else [0.0, 0.0, float(src_w), float(src_h)]
    try:
        while True:
            raw = dec.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            pose = poses[idx] if idx < len(poses) else last_pose
            idx += 1
            src_img = Image.frombytes("RGB", (src_w, src_h), raw)
            # Floating-point sub-pixel crop + BICUBIC resize eliminates integer-pixel jitter.
            cropped = src_img.resize(
                (fw, fh),
                resample=Image.Resampling.BICUBIC,
                box=(pose[0], pose[1], pose[2], pose[3]),
            )
            frame = backdrop.copy()
            frame.paste(cropped, (fx, fy), mask)
            enc.stdin.write(frame.tobytes())
    finally:
        if dec.stdout:
            dec.stdout.close()
        if enc.stdin:
            enc.stdin.close()
        dec_rc = dec.wait()
        enc_rc = enc.wait()
    if dec_rc != 0 or enc_rc != 0:
        raise RuntimeError(f"ffmpeg pipeline failed (dec={dec_rc}, enc={enc_rc})")


def render_title_card(cfg_path):
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    w, h = cfg["canvas_w"], cfg["canvas_h"]
    fps = cfg["fps"]
    duration_s = float(cfg["duration_s"])
    bg = tuple(cfg["card_bg_rgb"])
    fg = tuple(cfg["card_fg_rgb"])
    muted = tuple(cfg["card_muted_rgb"])
    accent = tuple(cfg["card_accent_rgb"])
    font_path = cfg.get("font_path")

    def load_font(size):
        if font_path and Path(font_path).exists():
            try:
                return ImageFont.truetype(font_path, size=size)
            except Exception:
                pass
        return ImageFont.load_default()

    # Subtle neutral dark slate gradient for T3/Linear keynote restraint.
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)

    # Restrained minimal Olympus emblem (3 clean geometric pillars) above title.
    cx, cy = w // 2, int(h * 0.41)
    pillar_w, pillar_h, gap = 7, 26, 9
    for off in (-1, 0, 1):
        px0 = cx + off * (pillar_w + gap) - pillar_w // 2
        py0 = cy - 118 + (0 if off == 0 else 4)
        draw.rounded_rectangle(
            [px0, py0, px0 + pillar_w, py0 + pillar_h - (0 if off == 0 else 4)],
            radius=2,
            fill=accent,
        )

    badge_font = load_font(18)
    title_font = load_font(56)
    sub_font = load_font(26)

    badge = cfg.get("badge", "OLYMPUS4SWE")
    title = cfg.get("title", "")
    subtitle = cfg.get("subtitle", "")

    if badge:
        bbox = draw.textbbox((0, 0), badge, font=badge_font)
        tw = bbox[2] - bbox[0]
        draw.text((cx - tw // 2, cy - 72), badge, fill=muted, font=badge_font)

    if title:
        bbox = draw.textbbox((0, 0), title, font=title_font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text((cx - tw // 2, cy - 18), title, fill=fg, font=title_font)
        line_y = cy - 18 + th + 30
    else:
        line_y = cy + 36

    draw.rectangle([cx - 36, line_y, cx + 36, line_y + 2], fill=(64, 68, 78))

    if subtitle:
        bbox = draw.textbbox((0, 0), subtitle, font=sub_font)
        tw = bbox[2] - bbox[0]
        draw.text((cx - tw // 2, line_y + 24), subtitle, fill=muted, font=sub_font)

    card_png = Path(cfg["card_png"])
    img.save(card_png)

    fade_s = min(0.35, duration_s * 0.25)
    fade_out_start = max(0.0, duration_s - fade_s)
    vf = (
        f"fade=t=in:st=0:d={fade_s:.3f}:color=0x0f1013,"
        f"fade=t=out:st={fade_out_start:.3f}:d={fade_s:.3f}:color=0x0f1013"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-loop",
            "1",
            "-i",
            str(card_png),
            "-t",
            f"{duration_s:.3f}",
            "-r",
            str(fps),
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            cfg["output_mp4"],
        ],
        check=True,
    )


def render_readme_loop(cfg_path):
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    src = Image.open(cfg["input_image"]).convert("RGB")
    crop = cfg.get("source_crop")
    if crop:
        src = src.crop((int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3])))
    cw, ch = int(cfg["canvas_w"]), int(cfg["canvas_h"])
    fx, fy, fw, fh = [int(v) for v in cfg["frame_rect"]]
    bg, mask = build_stage_assets(
        cw,
        ch,
        fx,
        fy,
        fw,
        fh,
        int(cfg["corner_radius"]),
        tuple(cfg["bg_center_rgb"]),
        tuple(cfg["bg_edge_rgb"]),
        tuple(cfg["border_rgb"]),
    )
    poses = cfg["poses"]
    fps = max(1, int(cfg["fps"]))
    frame_ms = max(20, int(round(1000.0 / fps)))
    frames = []
    for x0, y0, x1, y1 in poses:
        cropped = src.crop((float(x0), float(y0), float(x1), float(y1)))
        resized = cropped.resize((fw, fh), resample=Image.Resampling.LANCZOS)
        canvas = bg.copy()
        canvas.paste(resized, (fx, fy), mask)
        frames.append(canvas)

    # Deduplicate consecutive static frames into extended frame durations so WebP stays
    # razor-sharp and ultra-compact (well under 1.8 MB) without losing timing fidelity.
    dedup_frames = []
    durations = []
    prev_pose = None
    for pose, frame in zip(poses, frames):
        rounded = tuple(round(float(v), 2) for v in pose)
        if prev_pose is not None and rounded == prev_pose and durations:
            durations[-1] += frame_ms
        else:
            dedup_frames.append(frame)
            durations.append(frame_ms)
            prev_pose = rounded

    dedup_frames[0].save(
        cfg["output_webp"],
        format="WEBP",
        save_all=True,
        append_images=dedup_frames[1:],
        duration=durations,
        loop=0,
        lossless=False,
        quality=int(cfg.get("quality", 75)),
        method=int(cfg.get("compression_level", 6)),
        minimize_size=True,
    )


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "studio":
        render_main(sys.argv[2])
    elif mode == "card":
        render_title_card(sys.argv[2])
    elif mode == "readme_loop":
        render_readme_loop(sys.argv[2])
    else:
        raise SystemExit(f"Unknown mode: {mode}")
"""


def render_title_card_mp4(
    title: str,
    subtitle: str,
    output_mp4: Path,
    *,
    style: StudioStyle | None = None,
    duration_s: float = 2.0,
    badge: str = "OLYMPUS4SWE",
) -> Path:
    """Render a minimal T3/Linear-style monochrome title card (zero audio, crisp fade)."""
    st = style or StudioStyle()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    font_path = find_cjk_font()
    pil_py = _find_pillow_python()

    if pil_py is not None:
        with tempfile.TemporaryDirectory(prefix="o4s_card_") as tmp:
            tmp_dir = Path(tmp)
            worker_py = tmp_dir / "worker.py"
            worker_py.write_text(_PIL_STUDIO_WORKER, encoding="utf-8")
            cfg_path = tmp_dir / "card_cfg.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "canvas_w": st.canvas_width,
                        "canvas_h": st.canvas_height,
                        "fps": st.fps,
                        "duration_s": duration_s,
                        "card_bg_rgb": list(st.card_bg_rgb),
                        "card_fg_rgb": list(st.card_fg_rgb),
                        "card_muted_rgb": list(st.card_muted_rgb),
                        "card_accent_rgb": list(st.card_accent_rgb),
                        "font_path": font_path,
                        "badge": badge,
                        "title": title,
                        "subtitle": subtitle,
                        "card_png": str(tmp_dir / "card.png"),
                        "output_mp4": str(output_mp4),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            subprocess.run([pil_py, str(worker_py), "card", str(cfg_path)], check=True)
        return output_mp4

    # Pure-ffmpeg fallback when Pillow is unavailable on minimal hosts.
    with tempfile.TemporaryDirectory(prefix="o4s_card_ff_") as tmp:
        tmp_dir = Path(tmp)
        title_txt = tmp_dir / "title.txt"
        sub_txt = tmp_dir / "sub.txt"
        title_txt.write_text(title, encoding="utf-8")
        sub_txt.write_text(subtitle, encoding="utf-8")
        font_opt = f":fontfile='{font_path}'" if font_path else ""
        fade_s = min(0.35, duration_s * 0.25)
        fade_out = max(0.0, duration_s - fade_s)
        filters = [
            f"drawtext=textfile='{title_txt}'{font_opt}:fontcolor=0xF7F7F5:fontsize=54:"
            "x=(w-text_w)/2:y=(h-text_h)/2-24",
        ]
        if subtitle:
            filters.append(
                f"drawtext=textfile='{sub_txt}'{font_opt}:fontcolor=0x989BA3:fontsize=26:"
                "x=(w-text_w)/2:y=(h-text_h)/2+48"
            )
        filters.append(f"fade=t=in:st=0:d={fade_s:.3f}:color=0x0f1013")
        filters.append(f"fade=t=out:st={fade_out:.3f}:d={fade_s:.3f}:color=0x0f1013")
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                (
                    f"color=c=0x0f1013:s={st.canvas_width}x{st.canvas_height}:"
                    f"d={duration_s:.3f}:r={st.fps}"
                ),
                "-vf",
                ",".join(filters),
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "16",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(output_mp4),
            ],
            check=True,
        )
    return output_mp4


def _render_ffmpeg_fallback_studio(
    input_video: Path,
    output_mp4: Path,
    *,
    style: StudioStyle,
    src_w: int,
    src_h: int,
    segments: list[ZoomSegment],
    filter_script_path: Path,
) -> None:
    """Fallback Studio renderer using pure ffmpeg when Pillow is absent."""
    fx, fy, fw, fh = style.frame_rect
    bg_hex = (
        f"0x{style.bg_center_rgb[0]:02x}{style.bg_center_rgb[1]:02x}{style.bg_center_rgb[2]:02x}"
    )
    # Build piecewise zoompan expression over frames at target fps.
    fps = style.fps
    z_terms = ["1"]
    x_terms = [f"{src_w / 2.0:.2f}"]
    y_terms = [f"{src_h / 2.0:.2f}"]
    for seg in segments:
        t0, t1, t2, t3 = seg.t_in_start, seg.t_hold_start, seg.t_hold_end, seg.t_out_end
        if t3 <= t0:
            continue
        p_in = f"((on/{fps:.1f}-{t0:.4f})/{max(0.05, t1 - t0):.4f})"
        e_in = f"({p_in}*{p_in}*(3-2*{p_in}))"
        p_out = f"((on/{fps:.1f}-{t2:.4f})/{max(0.05, t3 - t2):.4f})"
        e_out = f"({p_out}*{p_out}*(3-2*{p_out}))"
        dz = seg.target_zoom - 1.0
        z_seg = (
            f"if(between(on/{fps:.1f},{t0:.4f},{t1:.4f}),1+{dz:.4f}*{e_in},"
            f"if(between(on/{fps:.1f},{t1:.4f},{t2:.4f}),{seg.target_zoom:.4f},"
            f"if(between(on/{fps:.1f},{t2:.4f},{t3:.4f}),{seg.target_zoom:.4f}-{dz:.4f}*{e_out},1)))"
        )
        z_terms.append(z_seg)
        x_terms.append(f"if(between(on/{fps:.1f},{t0:.4f},{t3:.4f}),{seg.focus_x:.2f},0)")
        y_terms.append(f"if(between(on/{fps:.1f},{t0:.4f},{t3:.4f}),{seg.focus_y:.2f},0)")

    z_expr = "max(" + ",".join(z_terms) + ")" if len(z_terms) == 2 else z_terms[-1]
    if len(z_terms) > 2:
        expr = "1"
        for term in reversed(z_terms[1:]):
            expr = f"max({term},{expr})"
        z_expr = expr
    cx_expr = "+".join(x_terms[1:]) if len(x_terms) > 1 else f"{src_w / 2.0:.2f}"
    cy_expr = "+".join(y_terms[1:]) if len(y_terms) > 1 else f"{src_h / 2.0:.2f}"

    fc = (
        f"color=c={bg_hex}:s={style.canvas_width}x{style.canvas_height}:r={fps}[bg];\n"
        f"[0:v]fps={fps},"
        f"zoompan=z='{z_expr}':"
        f"x='clip(({cx_expr})-iw/zoom/2,0,iw-iw/zoom)':"
        f"y='clip(({cy_expr})-ih/zoom/2,0,ih-ih/zoom)':"
        f"d=1:s={fw}x{fh}:fps={fps}[win];\n"
        f"[bg][win]overlay={fx}:{fy}:shortest=1[vout]\n"
    )
    filter_script_path.write_text(fc, encoding="utf-8")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(input_video),
            "-filter_complex_script",
            str(filter_script_path),
            "-map",
            "[vout]",
            "-c:v",
            "libx264",
            "-preset",
            style.preset,
            "-crf",
            str(style.crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(output_mp4),
        ],
        check=True,
    )


def _concat_mp4_clips(clips: list[Path], output_mp4: Path, *, style: StudioStyle) -> Path:
    """Concatenate normalized Studio MP4 clips with crisp fade transitions."""
    if len(clips) == 1:
        shutil.copy2(clips[0], output_mp4)
        return output_mp4
    with tempfile.TemporaryDirectory(prefix="o4s_concat_") as tmp:
        list_file = Path(tmp) / "concat.txt"
        lines = [f"file '{c.resolve().as_posix()}'" for c in clips]
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_file),
                "-c:v",
                "libx264",
                "-preset",
                style.preset,
                "-crf",
                str(style.crf),
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(output_mp4),
            ],
            check=True,
        )
    return output_mp4


def export_preview_webp(
    mp4_path: Path,
    webp_path: Path,
    *,
    width: int = 960,
    fps: int = 12,
    quality: int = 72,
) -> Path:
    """Export a lightweight looping animated WebP preview from a rendered MP4."""
    webp_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(mp4_path),
            "-vf",
            f"fps={fps},scale={width}:-2:flags=lanczos",
            "-vcodec",
            "libwebp",
            "-lossless",
            "0",
            "-compression_level",
            "4",
            "-q:v",
            str(quality),
            "-loop",
            "0",
            "-an",
            str(webp_path),
        ],
        check=True,
    )
    return webp_path


def render_demo_video(
    raw_video_path: Path,
    camera_track: CameraTrack,
    output_mp4: Path,
    *,
    title: str = "",
    subtitle: str = "",
    outro_title: str = "",
    outro_subtitle: str = "",
    style: StudioStyle | None = None,
    enable_idle_speedup: bool = True,
    idle_threshold_s: float = 3.5,
    export_webp: bool = False,
    work_dir: Path | None = None,
) -> DemoRenderResult:
    """Render a raw browser recording + camera track into a 1080p Studio-grade MP4."""
    st = style or StudioStyle()
    output_mp4 = output_mp4.resolve()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    scratch = (work_dir or output_mp4.parent / f".work_{camera_track.script_id}").resolve()
    scratch.mkdir(parents=True, exist_ok=True)

    probe = _probe_media_info(raw_video_path)
    src_w = probe["width"] or camera_track.viewport_width
    src_h = probe["height"] or camera_track.viewport_height
    raw_dur_s = max(probe["duration_s"], camera_track.duration_ms / 1000.0, 0.5)

    active_video = raw_video_path
    active_track = camera_track
    if enable_idle_speedup:
        idles = detect_idle_intervals(camera_track, idle_threshold_s=idle_threshold_s)
        if idles:
            sped_path = scratch / "sped_source.mp4"
            active_video = _apply_idle_speedup_ffmpeg(
                raw_video_path,
                sped_path,
                duration_s=raw_dur_s,
                intervals=idles,
                fps=st.fps,
            )
            active_track = remap_camera_track_for_speedup(camera_track, idles)
            raw_dur_s = max(_probe_media_info(active_video)["duration_s"], 0.5)

    active_track.save_json(scratch / "effective_camera_track.json")

    segments = plan_zoom_segments(active_track)
    total_frames = max(1, int(math.ceil(raw_dur_s * st.fps)) + 2)
    poses: list[list[float]] = []
    for i in range(total_frames):
        pose = evaluate_camera_pose(i / float(st.fps), segments, src_w, src_h)
        poses.append([pose.crop_x0, pose.crop_y0, pose.crop_x1, pose.crop_y1])

    poses_manifest = scratch / "camera_poses.json"
    poses_manifest.write_text(
        json.dumps(
            {
                "script_id": camera_track.script_id,
                "fps": st.fps,
                "src_size": [src_w, src_h],
                "canvas_size": [st.canvas_width, st.canvas_height],
                "frame_rect": list(st.frame_rect),
                "zoom_segments": [
                    {
                        "t_in_start": s.t_in_start,
                        "t_hold_start": s.t_hold_start,
                        "t_hold_end": s.t_hold_end,
                        "t_out_end": s.t_out_end,
                        "focus": [s.focus_x, s.focus_y],
                        "zoom": s.target_zoom,
                    }
                    for s in segments
                ],
                "total_frames": total_frames,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    body_mp4 = scratch / "studio_body.mp4"
    pil_py = _find_pillow_python()
    filter_artifact: Path = poses_manifest

    if pil_py is not None:
        worker_py = scratch / "pil_studio_worker.py"
        worker_py.write_text(_PIL_STUDIO_WORKER, encoding="utf-8")
        cfg_path = scratch / "studio_cfg.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "input_video": str(active_video),
                    "output_mp4": str(body_mp4),
                    "src_w": src_w,
                    "src_h": src_h,
                    "canvas_w": st.canvas_width,
                    "canvas_h": st.canvas_height,
                    "frame_rect": list(st.frame_rect),
                    "corner_radius": st.corner_radius,
                    "bg_center_rgb": list(st.bg_center_rgb),
                    "bg_edge_rgb": list(st.bg_edge_rgb),
                    "border_rgb": list(st.border_rgb),
                    "fps": st.fps,
                    "crf": st.crf,
                    "preset": st.preset,
                    "poses": poses,
                }
            ),
            encoding="utf-8",
        )
        subprocess.run([pil_py, str(worker_py), "studio", str(cfg_path)], check=True)
    else:
        filter_artifact = scratch / "zoompan_filter.txt"
        _render_ffmpeg_fallback_studio(
            active_video,
            body_mp4,
            style=st,
            src_w=src_w,
            src_h=src_h,
            segments=segments,
            filter_script_path=filter_artifact,
        )

    clips: list[Path] = []
    chapters_count = 0
    if title:
        intro_mp4 = scratch / "intro_card.mp4"
        render_title_card_mp4(
            title,
            subtitle,
            intro_mp4,
            style=st,
            duration_s=2.0,
        )
        clips.append(intro_mp4)
        chapters_count += 1

    # Add subtle fade-in/fade-out on main body so chapter cards blend softly.
    body_dur = max(_probe_media_info(body_mp4)["duration_s"], 0.6)
    faded_body = scratch / "studio_body_faded.mp4"
    fade_d = min(0.32, body_dur * 0.15)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(body_mp4),
            "-vf",
            (
                f"fade=t=in:st=0:d={fade_d:.3f}:color=0x0f1013,"
                f"fade=t=out:st={max(0.0, body_dur - fade_d):.3f}:d={fade_d:.3f}:color=0x0f1013"
            ),
            "-c:v",
            "libx264",
            "-preset",
            st.preset,
            "-crf",
            str(st.crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(faded_body),
        ],
        check=True,
    )
    clips.append(faded_body)

    if outro_title:
        outro_mp4 = scratch / "outro_card.mp4"
        render_title_card_mp4(
            outro_title,
            outro_subtitle,
            outro_mp4,
            style=st,
            duration_s=1.8,
        )
        clips.append(outro_mp4)
        chapters_count += 1

    _concat_mp4_clips(clips, output_mp4, style=st)

    webp_path: Path | None = None
    if export_webp:
        webp_path = output_mp4.with_suffix(".webp")
        export_preview_webp(output_mp4, webp_path)

    final_probe = _probe_media_info(output_mp4)
    return DemoRenderResult(
        script_id=camera_track.script_id,
        mp4_path=str(output_mp4),
        webp_path=str(webp_path) if webp_path else None,
        filter_script_path=str(filter_artifact),
        width=final_probe["width"] or st.canvas_width,
        height=final_probe["height"] or st.canvas_height,
        fps=st.fps,
        duration_s=max(0.1, final_probe["duration_s"]),
        file_size_bytes=output_mp4.stat().st_size,
        zoom_segments_count=len(segments),
        chapters_count=chapters_count,
    )


def assemble_promo(
    clip_paths: list[Path],
    output_mp4: Path,
    *,
    intro_title: str = "Olympus4SWE",
    intro_subtitle: str = "Agent-Native Full-Lifecycle Software Engineering",
    outro_title: str = "Verified End-to-End",
    outro_subtitle: str = "Deterministic Control Plane · Independent Verification",
    chapter_titles: list[tuple[str, str]] | None = None,
    style: StudioStyle | None = None,
    export_webp: bool = False,
) -> DemoRenderResult:
    """Assemble multiple highlight clips into a single continuous promo video."""
    if not clip_paths:
        raise ValueError("assemble_promo requires at least one clip path")
    for p in clip_paths:
        if not p.exists():
            raise FileNotFoundError(f"Clip not found: {p}")

    st = style or StudioStyle()
    output_mp4 = output_mp4.resolve()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="o4s_promo_") as tmp:
        tmp_dir = Path(tmp)
        sequence: list[Path] = []
        chapters_count = 0

        if intro_title:
            intro = tmp_dir / "00_intro.mp4"
            render_title_card_mp4(intro_title, intro_subtitle, intro, style=st, duration_s=2.2)
            sequence.append(intro)
            chapters_count += 1

        for idx, clip in enumerate(clip_paths):
            if chapter_titles and idx < len(chapter_titles):
                ctitle, csub = chapter_titles[idx]
                card = tmp_dir / f"{idx:02d}_chapter.mp4"
                render_title_card_mp4(ctitle, csub, card, style=st, duration_s=1.8)
                sequence.append(card)
                chapters_count += 1

            norm = tmp_dir / f"{idx:02d}_clip.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(clip),
                    "-vf",
                    (
                        f"fps={st.fps},"
                        f"scale={st.canvas_width}:{st.canvas_height}:"
                        "force_original_aspect_ratio=decrease,"
                        f"pad={st.canvas_width}:{st.canvas_height}:(ow-iw)/2:(oh-ih)/2:color=0x0f1013"
                    ),
                    "-c:v",
                    "libx264",
                    "-preset",
                    st.preset,
                    "-crf",
                    str(st.crf),
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    str(norm),
                ],
                check=True,
            )
            sequence.append(norm)

        if outro_title:
            outro = tmp_dir / "99_outro.mp4"
            render_title_card_mp4(outro_title, outro_subtitle, outro, style=st, duration_s=2.0)
            sequence.append(outro)
            chapters_count += 1

        _concat_mp4_clips(sequence, output_mp4, style=st)

    webp_path: Path | None = None
    if export_webp:
        webp_path = output_mp4.with_suffix(".webp")
        export_preview_webp(output_mp4, webp_path)

    info = _probe_media_info(output_mp4)
    return DemoRenderResult(
        script_id="promo_assembled",
        mp4_path=str(output_mp4),
        webp_path=str(webp_path) if webp_path else None,
        filter_script_path=None,
        width=info["width"] or st.canvas_width,
        height=info["height"] or st.canvas_height,
        fps=st.fps,
        duration_s=max(0.1, info["duration_s"]),
        file_size_bytes=output_mp4.stat().st_size,
        zoom_segments_count=len(clip_paths),
        chapters_count=chapters_count,
    )


@dataclass(frozen=True)
class FocusWaypoint:
    """Normalized focus keybeat for seamless Orca-style README focus-pan WebP loops.

    ``t_s`` is the timestamp in seconds; ``fx``/``fy`` are normalized coordinates
    in ``[0.0, 1.0]`` inside the (cropped) UI frame; ``zoom >= 1.0`` is the target zoom.
    """

    t_s: float
    fx: float = 0.5
    fy: float = 0.5
    zoom: float = 1.0


def evaluate_focus_loop_poses(
    waypoints: list[FocusWaypoint],
    *,
    src_w: int,
    src_h: int,
    duration_s: float,
    fps: int = 14,
) -> list[list[float]]:
    """Evaluate 240Hz damped-spring camera crop rectangles for a seamless focus loop."""
    if len(waypoints) < 2:
        raise ValueError("waypoints must contain at least 2 entries")
    ordered = sorted(waypoints, key=lambda w: w.t_s)
    total_frames = max(2, int(round(duration_s * fps)))
    poses: list[list[float]] = []

    for frame_idx in range(total_frames):
        t = (frame_idx / float(total_frames)) * duration_s
        if t <= ordered[0].t_s:
            fx, fy, zoom = ordered[0].fx, ordered[0].fy, ordered[0].zoom
        elif t >= ordered[-1].t_s:
            fx, fy, zoom = ordered[-1].fx, ordered[-1].fy, ordered[-1].zoom
        else:
            prev_w = ordered[0]
            next_w = ordered[-1]
            for a, b in zip(ordered, ordered[1:], strict=False):
                if a.t_s <= t <= b.t_s:
                    prev_w, next_w = a, b
                    break
            span = max(1e-6, next_w.t_s - prev_w.t_s)
            p = (t - prev_w.t_s) / span
            eased = sample_spring_ease(p, duration_s=min(0.85, span))
            fx = prev_w.fx + (next_w.fx - prev_w.fx) * eased
            fy = prev_w.fy + (next_w.fy - prev_w.fy) * eased
            zoom = prev_w.zoom + (next_w.zoom - prev_w.zoom) * eased

        _, _, x0, y0, x1, y1 = _clamp_crop(fx * src_w, fy * src_h, max(1.0, zoom), src_w, src_h)
        poses.append([x0, y0, x1, y1])
    return poses


def render_readme_loop_webp(
    source_image: Path,
    output_webp: Path,
    *,
    waypoints: list[FocusWaypoint],
    duration_s: float = 7.0,
    fps: int = 14,
    canvas_width: int = 1000,
    margin_px: int = 16,
    corner_radius: int = 12,
    source_crop: tuple[int, int, int, int] | None = None,
    quality: int = 75,
    max_bytes: int = 1_800_000,
    style: StudioStyle | None = None,
) -> dict[str, Any]:
    """Render an Orca-style seamless focus-pan WebP loop (Frame 1 = real UI, zero title cards)."""
    source_image = source_image.resolve()
    if not source_image.exists():
        raise FileNotFoundError(f"Source image not found: {source_image}")
    output_webp = output_webp.resolve()
    output_webp.parent.mkdir(parents=True, exist_ok=True)
    pil_py = _find_pillow_python()
    if pil_py is None:
        raise RuntimeError("Pillow-capable Python is required for render_readme_loop_webp")

    st = style or StudioStyle()
    # Probe source dimensions using Pillow helper so crop geometry is exact.
    dim_out = subprocess.check_output(
        [
            pil_py,
            "-c",
            (
                "import json, sys; from PIL import Image; "
                "im = Image.open(sys.argv[1]); print(json.dumps(list(im.size)))"
            ),
            str(source_image),
        ],
        text=True,
    )
    orig_w, orig_h = json.loads(dim_out)
    if source_crop is not None:
        cx0, cy0, cx1, cy1 = source_crop
        src_w, src_h = max(16, cx1 - cx0), max(16, cy1 - cy0)
    else:
        src_w, src_h = int(orig_w), int(orig_h)

    fw = max(64, (canvas_width - 2 * margin_px) // 2 * 2)
    fh = max(64, int(round(fw * (src_h / float(src_w)))) // 2 * 2)
    canvas_w = fw + 2 * margin_px
    canvas_h = fh + 2 * margin_px
    frame_rect = [margin_px, margin_px, fw, fh]
    poses = evaluate_focus_loop_poses(
        waypoints,
        src_w=src_w,
        src_h=src_h,
        duration_s=duration_s,
        fps=fps,
    )

    with tempfile.TemporaryDirectory(prefix="o4s_readme_loop_") as tmp:
        tmp_dir = Path(tmp)
        worker_py = tmp_dir / "pil_studio_worker.py"
        worker_py.write_text(_PIL_STUDIO_WORKER, encoding="utf-8")
        cfg_path = tmp_dir / "loop_cfg.json"

        chosen_q = quality
        for q_try in (quality, 70, 64, 58, 50, 42):
            chosen_q = q_try
            cfg_path.write_text(
                json.dumps(
                    {
                        "input_image": str(source_image),
                        "source_crop": list(source_crop) if source_crop is not None else None,
                        "output_webp": str(output_webp),
                        "canvas_w": canvas_w,
                        "canvas_h": canvas_h,
                        "frame_rect": frame_rect,
                        "corner_radius": corner_radius,
                        "bg_center_rgb": list(st.bg_center_rgb),
                        "bg_edge_rgb": list(st.bg_edge_rgb),
                        "border_rgb": list(st.border_rgb),
                        "fps": fps,
                        "quality": q_try,
                        "compression_level": 6,
                        "poses": poses,
                    }
                ),
                encoding="utf-8",
            )
            subprocess.run([pil_py, str(worker_py), "readme_loop", str(cfg_path)], check=True)
            if output_webp.stat().st_size <= max_bytes:
                break

    size_bytes = output_webp.stat().st_size
    return {
        "webp_path": str(output_webp),
        "width": canvas_w,
        "height": canvas_h,
        "fps": fps,
        "duration_s": round(len(poses) / float(fps), 2),
        "frames": len(poses),
        "quality": chosen_q,
        "file_size_bytes": size_bytes,
        "within_limit": size_bytes <= max_bytes,
    }


def export_clip_focus_webp(
    source_mp4: Path,
    output_webp: Path,
    *,
    start_s: float = 0.0,
    duration_s: float = 10.0,
    crop_rect: tuple[int, int, int, int] | None = None,
    width: int = 960,
    fps: int = 10,
    quality: int = 75,
    speedup: float = 1.0,
    max_bytes: int = 1_800_000,
) -> dict[str, Any]:
    """Export a live-motion, title-card-free looping WebP from a rendered video segment.

    Uses ``libwebp_anim`` inter-frame compression so UI demos stay razor-sharp while
    remaining compact. Frame 1 immediately displays real UI motion (no title card, no
    gray backdrop). Steps down quality/fps/width automatically to stay ``<= max_bytes``.
    """
    src = source_mp4.resolve()
    if not src.exists():
        raise FileNotFoundError(f"Source MP4 not found: {src}")
    out = output_webp.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    speed = max(0.5, speedup)

    candidates: list[tuple[int, int, int]] = [
        (width, fps, quality),
        (width, fps, min(quality, 66)),
        (width, max(8, fps - 2), 62),
        (min(width, 880), max(8, fps - 2), 58),
        (min(width, 800), 8, 52),
        (min(width, 720), 6, 46),
    ]

    chosen = candidates[0]
    for try_w, try_fps, try_q in candidates:
        chosen = (try_w, try_fps, try_q)
        vf_parts: list[str] = []
        if abs(speed - 1.0) > 1e-3:
            vf_parts.append(f"setpts=PTS/{speed:.4f}")
        vf_parts.append(f"fps={try_fps}")
        if crop_rect is not None:
            cx, cy, cw, ch = crop_rect
            vf_parts.append(f"crop={cw}:{ch}:{cx}:{cy}")
        vf_parts.append(f"scale={try_w}:-2:flags=lanczos")
        vf_str = ",".join(vf_parts)

        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-ss",
                f"{max(0.0, start_s):.3f}",
                "-t",
                f"{max(0.5, duration_s):.3f}",
                "-i",
                str(src),
                "-vf",
                vf_str,
                "-vcodec",
                "libwebp_anim",
                "-lossless",
                "0",
                "-compression_level",
                "5",
                "-q:v",
                str(try_q),
                "-loop",
                "0",
                "-an",
                str(out),
            ],
            check=True,
        )
        if out.stat().st_size <= max_bytes:
            break

    size_bytes = out.stat().st_size
    return {
        "webp_path": str(out),
        "start_s": round(start_s, 3),
        "duration_s": round(duration_s / speed, 3),
        "width": chosen[0],
        "fps": chosen[1],
        "quality": chosen[2],
        "file_size_bytes": size_bytes,
        "within_limit": size_bytes <= max_bytes,
    }

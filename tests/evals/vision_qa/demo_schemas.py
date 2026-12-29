"""Typed Pydantic contracts for deterministic demo recording, rendering, and QA."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tests.evals.vision_qa.schemas import SessionConfig, StepRecord, utc_now_iso

DemoActionType = Literal[
    "open",
    "click",
    "double_click",
    "hover",
    "type",
    "press",
    "scroll",
    "wait",
    "chapter",
]

CameraEventType = Literal[
    "start",
    "chapter",
    "move",
    "click",
    "double_click",
    "hover",
    "type",
    "press",
    "scroll",
    "wait",
    "end",
]


class DemoStep(BaseModel):
    """One deterministic demo interaction or chapter beat.

    Hybrid locator contract:
    - ``selector`` locates the live semantic UI target (CSS/Playwright selector).
    - ``fallback_xy`` provides a visual anchor in viewport CSS pixels.
    - When both are supplied with ``max_drift_px``, the replayer fails closed if
      the semantic element drifts beyond ``max_drift_px`` from the anchor.
    """

    model_config = ConfigDict(extra="forbid")

    action: DemoActionType
    selector: str | None = None
    fallback_xy: tuple[float, float] | None = None
    focus_selector: str | None = None
    focus_xy: tuple[float, float] | None = None
    park_cursor_xy: tuple[float, float] | None = None
    max_drift_px: float | None = Field(default=None, gt=0.0, le=2000.0)
    require_visible: bool = True
    url: str | None = None
    text: str | None = None
    clear: bool = False
    press_enter: bool = False
    key: str | None = None
    dx: float = 0.0
    dy: float = 0.0
    type_delay_ms: int = Field(default=48, ge=5, le=500)
    move_duration_ms: int = Field(default=420, ge=50, le=3000)
    zoom: float = Field(default=1.0, ge=1.0, le=2.5)
    zoom_hold_ms: int = Field(default=1200, ge=0, le=60000)
    pause_after_ms: int = Field(default=900, ge=0, le=60000)
    keep_realtime: bool = False
    caption: str = ""
    chapter_title: str | None = None
    chapter_subtitle: str | None = None

    @model_validator(mode="after")
    def _validate_action_requirements(self) -> DemoStep:
        if self.action in {"click", "double_click", "hover"} and (
            not self.selector and self.fallback_xy is None
        ):
            raise ValueError(
                f"action={self.action!r} requires at least one of selector or fallback_xy"
            )
        if self.action == "type" and not self.text:
            raise ValueError("action='type' requires non-empty text")
        if self.action == "press" and not self.key:
            raise ValueError("action='press' requires non-empty key")
        if self.action == "chapter" and not self.chapter_title:
            raise ValueError("action='chapter' requires non-empty chapter_title")
        if self.fallback_xy is not None:
            x, y = self.fallback_xy
            if x < 0 or y < 0:
                raise ValueError("fallback_xy coordinates must be non-negative")
        if self.focus_xy is not None:
            fx, fy = self.focus_xy
            if fx < 0 or fy < 0:
                raise ValueError("focus_xy coordinates must be non-negative")
        if self.park_cursor_xy is not None:
            px, py = self.park_cursor_xy
            if px < 0 or py < 0:
                raise ValueError("park_cursor_xy coordinates must be non-negative")
        return self


class DemoScript(BaseModel):
    """Portable, deterministic demo script consumed by both Backend A and Backend B."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default="1.0", min_length=1)
    script_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    subtitle: str = ""
    base_url: str = Field(..., min_length=1)
    viewport_width: int = Field(default=1440, ge=640, le=3840)
    viewport_height: int = Field(default=900, ge=360, le=2160)
    fps: int = Field(default=24, ge=10, le=60)
    enable_idle_speedup: bool = True
    steps: list[DemoStep] = Field(..., min_length=1)
    source_journey_id: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)

    def save_json(self, path: Path) -> Path:
        """Persist the demo script as deterministic UTF-8 JSON."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path

    @classmethod
    def load_json(cls, path: Path) -> DemoScript:
        """Load and strictly validate a ``DemoScript`` from disk."""
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls.model_validate(raw)


class CameraKeyframe(BaseModel):
    """Millisecond-precision pointer & camera telemetry recorded during replay."""

    model_config = ConfigDict(extra="forbid")

    t_ms: int = Field(..., ge=0)
    x: float = Field(..., ge=0.0)
    y: float = Field(..., ge=0.0)
    focus_x: float | None = Field(default=None, ge=0.0)
    focus_y: float | None = Field(default=None, ge=0.0)
    zoom: float = Field(default=1.0, ge=1.0, le=2.5)
    event: CameraEventType
    step_index: int = Field(default=-1, ge=-1)
    caption: str = ""
    zoom_hold_ms: int = Field(default=0, ge=0, le=60000)
    keep_realtime: bool = False

    @property
    def effective_focus(self) -> tuple[float, float]:
        """Return explicit camera focus coordinates if decoupled, else pointer ``(x, y)``."""
        return (
            self.focus_x if self.focus_x is not None else self.x,
            self.focus_y if self.focus_y is not None else self.y,
        )


class ChapterMarker(BaseModel):
    """Chapter interstitial metadata aligned to replay timestamps."""

    model_config = ConfigDict(extra="forbid")

    t_ms: int = Field(..., ge=0)
    title: str = Field(..., min_length=1)
    subtitle: str = ""
    duration_ms: int = Field(default=1600, ge=400, le=6000)


class CameraTrack(BaseModel):
    """Complete camera and pointer timeline exported by a capture backend."""

    model_config = ConfigDict(extra="forbid")

    script_id: str = Field(..., min_length=1)
    viewport_width: int = Field(..., ge=640, le=3840)
    viewport_height: int = Field(..., ge=360, le=2160)
    duration_ms: int = Field(..., ge=0)
    keyframes: list[CameraKeyframe] = Field(default_factory=list)
    chapters: list[ChapterMarker] = Field(default_factory=list)

    def save_json(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path

    @classmethod
    def load_json(cls, path: Path) -> CameraTrack:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls.model_validate(raw)


class DemoCaptureResult(BaseModel):
    """Artifacts emitted by Backend A deterministic Playwright capture."""

    model_config = ConfigDict(extra="forbid")

    script_id: str
    raw_video_path: str
    camera_track_path: str
    forensics_path: str
    forensic_errors_count: int = Field(..., ge=0)
    duration_ms: int = Field(..., ge=0)
    steps_executed: int = Field(..., ge=0)
    viewport_width: int = Field(..., ge=640, le=3840)
    viewport_height: int = Field(..., ge=360, le=2160)
    captured_at: str = Field(default_factory=utc_now_iso)


class DemoRenderResult(BaseModel):
    """Rendered deliverable video metadata emitted by the cinematographer."""

    model_config = ConfigDict(extra="forbid")

    script_id: str
    mp4_path: str
    webp_path: str | None = None
    filter_script_path: str | None = None
    width: int = Field(..., ge=320, le=3840)
    height: int = Field(..., ge=240, le=2160)
    fps: int = Field(..., ge=10, le=60)
    duration_s: float = Field(..., gt=0.0)
    file_size_bytes: int = Field(..., gt=0)
    zoom_segments_count: int = Field(..., ge=0)
    chapters_count: int = Field(..., ge=0)
    rendered_at: str = Field(default_factory=utc_now_iso)


class DemoQAFrameCheck(BaseModel):
    """Deterministic visual quality measurements for one extracted frame."""

    model_config = ConfigDict(extra="forbid")

    frame_index: int = Field(..., ge=0)
    label: str = Field(..., min_length=1)
    timestamp_s: float = Field(..., ge=0.0)
    image_path: str = Field(..., min_length=1)
    is_title_card: bool = False
    mean_luma: float = Field(..., ge=0.0, le=255.0)
    luma_std: float = Field(..., ge=0.0, le=255.0)
    edge_sharpness: float = Field(..., ge=0.0)
    black_pixel_ratio: float = Field(..., ge=0.0, le=1.0)
    white_pixel_ratio: float = Field(..., ge=0.0, le=1.0)
    passed: bool
    issues: list[str] = Field(default_factory=list)


class DemoQAReport(BaseModel):
    """Post-render verification summary written to ``demo_qa_report.md``."""

    model_config = ConfigDict(extra="forbid")

    script_id: str
    video_path: str
    report_path: str
    storyboard_path: str | None = None
    status: Literal["PASS", "FAIL"]
    width: int = Field(..., ge=0)
    height: int = Field(..., ge=0)
    fps: float = Field(..., ge=0.0)
    duration_s: float = Field(..., ge=0.0)
    codec: str = ""
    file_size_bytes: int = Field(..., ge=0)
    forensic_errors_count: int = Field(default=0, ge=0)
    motion_coverage_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    frames: list[DemoQAFrameCheck] = Field(default_factory=list)
    failure_reasons: list[str] = Field(default_factory=list)
    verified_at: str = Field(default_factory=utc_now_iso)


def _read_jsonl_models(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line:
            rows.append(dict(json.loads(line)))
    return rows


def export_journey_script(
    session_dir: Path,
    *,
    script_id: str | None = None,
    title: str | None = None,
    subtitle: str = "",
    selector_overrides: dict[int, str] | None = None,
    default_click_zoom: float = 1.55,
    max_wait_pause_ms: int = 1600,
    output_path: Path | None = None,
) -> DemoScript:
    """Export a deterministic ``DemoScript`` from an existing Vision QA session directory.

    Reads ``session_config.json`` and ``steps.jsonl`` produced by
    ``tests.evals.vision_qa.daemon``. Non-interactive diagnostic actions
    (``snap``, ``record_finding``, ``finish``) are skipped, and long async
    ``wait_change`` steps are compressed into crisp demo beats.
    """
    resolved = session_dir.resolve()
    cfg_path = resolved / "session_config.json"
    steps_path = resolved / "steps.jsonl"
    if not cfg_path.exists():
        raise FileNotFoundError(f"Missing session_config.json in {resolved}")
    if not steps_path.exists():
        raise FileNotFoundError(f"Missing steps.jsonl in {resolved}")

    config = SessionConfig.model_validate_json(cfg_path.read_text(encoding="utf-8"))
    raw_steps = [StepRecord.model_validate(item) for item in _read_jsonl_models(steps_path)]
    overrides = selector_overrides or {}

    demo_steps: list[DemoStep] = []
    for rec in raw_steps:
        params = rec.params
        selector = overrides.get(rec.step)
        action = rec.action

        if action == "open":
            demo_steps.append(
                DemoStep(
                    action="open",
                    url=str(params.get("url") or config.url),
                    pause_after_ms=1000,
                    caption=rec.note or "打开工作台",
                )
            )
        elif action == "click":
            is_double = bool(params.get("double", False))
            xy = (float(params["x"]), float(params["y"]))
            demo_steps.append(
                DemoStep(
                    action="double_click" if is_double else "click",
                    selector=selector,
                    fallback_xy=xy,
                    max_drift_px=120.0 if selector else None,
                    zoom=default_click_zoom,
                    zoom_hold_ms=1300,
                    pause_after_ms=950,
                    caption=rec.note or "点击交互",
                )
            )
        elif action == "hover":
            xy = (float(params["x"]), float(params["y"]))
            demo_steps.append(
                DemoStep(
                    action="hover",
                    selector=selector,
                    fallback_xy=xy,
                    max_drift_px=120.0 if selector else None,
                    zoom=1.25,
                    zoom_hold_ms=800,
                    pause_after_ms=650,
                    caption=rec.note or "悬停查看",
                )
            )
        elif action == "type":
            text = str(params.get("text") or "")
            if not text:
                continue
            demo_steps.append(
                DemoStep(
                    action="type",
                    selector=selector,
                    text=text,
                    clear=bool(params.get("clear", False)),
                    press_enter=bool(params.get("enter", False)),
                    zoom=default_click_zoom,
                    zoom_hold_ms=1100,
                    pause_after_ms=900,
                    caption=rec.note or "输入指令",
                )
            )
        elif action == "press":
            key = str(params.get("key") or "")
            if not key:
                continue
            demo_steps.append(
                DemoStep(
                    action="press",
                    key=key,
                    pause_after_ms=700,
                    caption=rec.note or f"按键 {key}",
                )
            )
        elif action == "scroll":
            xy = (
                (float(params["x"]), float(params["y"]))
                if params.get("x") is not None and params.get("y") is not None
                else None
            )
            demo_steps.append(
                DemoStep(
                    action="scroll",
                    fallback_xy=xy,
                    dx=float(params.get("dx", 0.0)),
                    dy=float(params.get("dy", 0.0)),
                    pause_after_ms=850,
                    caption=rec.note or "滚动视图",
                )
            )
        elif action in {"wait_change", "wait"}:
            wait_ms = min(max(int(rec.waited_s * 1000), 600), max_wait_pause_ms)
            demo_steps.append(
                DemoStep(
                    action="wait",
                    pause_after_ms=wait_ms,
                    caption=rec.note or "等待状态更新",
                )
            )

    if not demo_steps:
        demo_steps.append(
            DemoStep(
                action="open",
                url=config.url,
                pause_after_ms=1200,
                caption="打开工作台",
            )
        )

    script = DemoScript(
        script_id=script_id or f"demo_{config.journey_id}",
        title=title or f"Olympus4SWE · {config.journey_id}",
        subtitle=subtitle or "Deterministic replay exported from Vision QA",
        base_url=config.url,
        viewport_width=config.width,
        viewport_height=config.height,
        steps=demo_steps,
        source_journey_id=config.journey_id,
    )
    if output_path is not None:
        script.save_json(output_path)
    return script

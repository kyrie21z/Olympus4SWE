"""Backend A: Deterministic Playwright replayer with Bezier cursor & fail-closed drift checks."""

from __future__ import annotations

import contextlib
import json
import math
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.evals.vision_qa.demo_schemas import (
    CameraKeyframe,
    CameraTrack,
    ChapterMarker,
    DemoCaptureResult,
    DemoScript,
    DemoStep,
)
from tests.evals.vision_qa.schemas import ForensicEvent


class DemoReplayDriftError(RuntimeError):
    """Raised immediately (fail-closed) when a target element is missing, hidden, or drifted."""

    def __init__(
        self,
        *,
        step_index: int,
        reason: str,
        selector: str | None = None,
        fallback_xy: tuple[float, float] | None = None,
        screenshot_path: str | None = None,
    ) -> None:
        self.step_index = step_index
        self.reason = reason
        self.selector = selector
        self.fallback_xy = fallback_xy
        self.screenshot_path = screenshot_path
        parts = [f"Demo replay fail-closed at step {step_index}: {reason}"]
        if selector:
            parts.append(f"selector={selector!r}")
        if fallback_xy is not None:
            parts.append(f"fallback_xy={fallback_xy}")
        if screenshot_path:
            parts.append(f"screenshot={screenshot_path}")
        super().__init__(" | ".join(parts))


@dataclass(frozen=True)
class TargetBox:
    """Resolved target geometry in viewport CSS coordinates."""

    x: float
    y: float
    width: float
    height: float
    visible: bool = True

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2.0, self.y + self.height / 2.0)


def visible_box_center(
    box: TargetBox,
    *,
    viewport_width: int,
    viewport_height: int,
) -> tuple[float, float] | None:
    """Return center of ``box`` intersected with viewport bounds, or ``None`` if off-screen."""
    x0 = max(0.0, min(float(viewport_width), box.x))
    y0 = max(0.0, min(float(viewport_height), box.y))
    x1 = max(0.0, min(float(viewport_width), box.x + box.width))
    y1 = max(0.0, min(float(viewport_height), box.y + box.height))
    if x1 - x0 <= 0.0 or y1 - y0 <= 0.0:
        return None
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)


def validate_target_box(
    box: TargetBox | None,
    *,
    step_index: int,
    viewport_width: int,
    viewport_height: int,
    selector: str | None = None,
    fallback_xy: tuple[float, float] | None = None,
    max_drift_px: float | None = None,
    require_visible: bool = True,
    screenshot_path: str | None = None,
) -> tuple[float, float]:
    """Fail-closed validation of a resolved target bounding box.

    Returns the verified ``(cx, cy)`` target center or raises
    ``DemoReplayDriftError``.
    """
    if box is None:
        raise DemoReplayDriftError(
            step_index=step_index,
            selector=selector,
            fallback_xy=fallback_xy,
            reason="target element not found or has no layout box",
            screenshot_path=screenshot_path,
        )
    if require_visible and not box.visible:
        raise DemoReplayDriftError(
            step_index=step_index,
            selector=selector,
            fallback_xy=fallback_xy,
            reason="target element is not visible",
            screenshot_path=screenshot_path,
        )
    if box.width <= 0.0 or box.height <= 0.0:
        raise DemoReplayDriftError(
            step_index=step_index,
            selector=selector,
            fallback_xy=fallback_xy,
            reason=f"target element has degenerate size ({box.width:.1f}x{box.height:.1f})",
            screenshot_path=screenshot_path,
        )
    cx, cy = box.center
    if not (0.0 <= cx <= float(viewport_width) and 0.0 <= cy <= float(viewport_height)):
        raise DemoReplayDriftError(
            step_index=step_index,
            selector=selector,
            fallback_xy=fallback_xy,
            reason=(
                f"target center ({cx:.1f}, {cy:.1f}) is outside viewport "
                f"{viewport_width}x{viewport_height}"
            ),
            screenshot_path=screenshot_path,
        )
    if fallback_xy is not None and max_drift_px is not None:
        drift = math.hypot(cx - fallback_xy[0], cy - fallback_xy[1])
        if drift > max_drift_px:
            raise DemoReplayDriftError(
                step_index=step_index,
                selector=selector,
                fallback_xy=fallback_xy,
                reason=(
                    f"target drifted {drift:.1f}px from anchor {fallback_xy} "
                    f"(limit {max_drift_px:.1f}px, resolved=({cx:.1f}, {cy:.1f}))"
                ),
                screenshot_path=screenshot_path,
            )
    return (cx, cy)


def smoothstep_cubic(t: float) -> float:
    """Clamp ``t`` into ``[0, 1]`` and apply C1 smoothstep ``3t^2 - 2t^3``."""
    u = max(0.0, min(1.0, t))
    return u * u * (3.0 - 2.0 * u)


def cubic_bezier_points(
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    steps: int = 24,
    arc_ratio: float = 0.14,
    bounds: tuple[float, float] | None = None,
) -> list[tuple[float, float]]:
    """Generate deterministic smoothstep-paced points along a natural cubic Bezier curve.

    When ``bounds=(max_x, max_y)`` is supplied, intermediate samples are clamped
    into ``[0, max_x] x [0, max_y]`` so edge-to-edge arcs never drift outside
    the viewport while exact ``start`` and ``end`` remain unchanged.
    """
    if steps < 1:
        raise ValueError("steps must be >= 1")
    x0, y0 = start
    x3, y3 = end
    dx = x3 - x0
    dy = y3 - y0
    dist = math.hypot(dx, dy)
    if dist < 1e-6:
        return [(x3, y3)] * (steps + 1)

    # Subtle perpendicular offset for human-like arc without overshooting the viewport.
    nx = -dy / dist
    ny = dx / dist
    offset = min(dist * arc_ratio, 64.0)
    c1 = (x0 + dx * 0.32 + nx * offset * 0.65, y0 + dy * 0.32 + ny * offset * 0.65)
    c2 = (x0 + dx * 0.72 + nx * offset * 0.35, y0 + dy * 0.72 + ny * offset * 0.35)

    points: list[tuple[float, float]] = []
    for i in range(steps + 1):
        u = smoothstep_cubic(i / steps)
        inv = 1.0 - u
        px = (inv**3) * x0 + 3.0 * (inv**2) * u * c1[0] + 3.0 * inv * (u**2) * c2[0] + (u**3) * x3
        py = (inv**3) * y0 + 3.0 * (inv**2) * u * c1[1] + 3.0 * inv * (u**2) * c2[1] + (u**3) * y3
        if bounds is not None and 0 < i < steps:
            px = max(0.0, min(bounds[0], px))
            py = max(0.0, min(bounds[1], py))
        points.append((px, py))
    points[0] = (x0, y0)
    points[-1] = (x3, y3)
    return points


# Non-intrusive demo-mode overlay injected strictly inside the Playwright replay context.
# Never touches application code or business DOM.
DEMO_CURSOR_INIT_SCRIPT = r"""
(() => {
  if (window.__o4sDemoCursorInstalled) return;
  window.__o4sDemoCursorInstalled = true;

  function ensureLayer() {
    if (document.getElementById("__o4s_demo_cursor_root")) return;
    if (!document.body) return;
    const style = document.createElement("style");
    style.id = "__o4s_demo_cursor_style";
    style.textContent = `
      #__o4s_demo_cursor_root {
        position: fixed;
        inset: 0;
        pointer-events: none;
        z-index: 2147483647;
        overflow: hidden;
      }
      #__o4s_demo_cursor {
        position: fixed;
        left: 0;
        top: 0;
        width: 24px;
        height: 24px;
        transform: translate3d(-100px, -100px, 0);
        filter: drop-shadow(0 2px 4px rgba(15, 23, 42, 0.28))
                drop-shadow(0 1px 1px rgba(15, 23, 42, 0.18));
        will-change: transform;
      }
      #__o4s_demo_cursor svg {
        display: block;
        transform-origin: 4px 3px;
        transition: transform 110ms cubic-bezier(0.22, 1, 0.36, 1);
      }
      #__o4s_demo_cursor.__o4s_clicking svg {
        transform: scale(0.84);
      }
      .__o4s_demo_ripple {
        position: fixed;
        width: 14px;
        height: 14px;
        margin-left: -7px;
        margin-top: -7px;
        border-radius: 9999px;
        border: 1.75px solid rgba(24, 24, 27, 0.42);
        box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.65);
        opacity: 0.9;
        transform: scale(0.5);
        animation: __o4s_ripple_expand 280ms cubic-bezier(0.16, 1, 0.3, 1) forwards;
      }
      @keyframes __o4s_ripple_expand {
        0% { transform: scale(0.5); opacity: 0.9; }
        100% { transform: scale(2.8); opacity: 0; }
      }
    `;
    document.head.appendChild(style);

    const root = document.createElement("div");
    root.id = "__o4s_demo_cursor_root";
    const cursor = document.createElement("div");
    cursor.id = "__o4s_demo_cursor";
    cursor.innerHTML = `
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
        <path d="M4.2 2.4L19.4 11.4L12.1 12.9L8.9 19.8L4.2 2.4Z"
              fill="#0B0B0D" stroke="#FFFFFF" stroke-width="1.8" stroke-linejoin="round"/>
      </svg>
    `;
    root.appendChild(cursor);
    document.body.appendChild(root);
  }

  window.__o4sMoveCursor = (x, y) => {
    ensureLayer();
    const el = document.getElementById("__o4s_demo_cursor");
    if (el) {
      el.style.transform = `translate3d(${x - 4}px, ${y - 2}px, 0)`;
    }
  };

  window.__o4sPulseClick = (x, y) => {
    ensureLayer();
    const root = document.getElementById("__o4s_demo_cursor_root");
    const cursor = document.getElementById("__o4s_demo_cursor");
    if (cursor) {
      cursor.classList.add("__o4s_clicking");
      setTimeout(() => cursor.classList.remove("__o4s_clicking"), 140);
    }
    if (!root) return;
    const ring = document.createElement("div");
    ring.className = "__o4s_demo_ripple";
    ring.style.left = `${x}px`;
    ring.style.top = `${y}px`;
    root.appendChild(ring);
    setTimeout(() => ring.remove(), 320);
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ensureLayer, { once: true });
  } else {
    ensureLayer();
  }
})();
"""


def _safe_move_overlay(page: Any, x: float, y: float) -> None:
    with contextlib.suppress(Exception):
        page.evaluate(
            "([px, py]) => window.__o4sMoveCursor && window.__o4sMoveCursor(px, py)", [x, y]
        )


def _safe_pulse_overlay(page: Any, x: float, y: float) -> None:
    with contextlib.suppress(Exception):
        page.evaluate(
            "([px, py]) => window.__o4sPulseClick && window.__o4sPulseClick(px, py)", [x, y]
        )


def _capture_drift_screenshot(page: Any, output_dir: Path, step_index: int) -> str | None:
    shot = output_dir / f"drift_step_{step_index:03d}.png"
    try:
        page.screenshot(path=str(shot), full_page=False)
        return str(shot)
    except Exception:
        return None


def _resolve_step_target(
    page: Any,
    step: DemoStep,
    *,
    step_index: int,
    viewport_width: int,
    viewport_height: int,
    output_dir: Path,
    timeout_ms: int = 8000,
) -> tuple[float, float]:
    """Resolve and fail-closed validate a step's target coordinates."""
    if step.selector:
        locator = page.locator(step.selector).first
        try:
            if step.require_visible:
                locator.wait_for(state="visible", timeout=timeout_ms)
            else:
                locator.wait_for(state="attached", timeout=timeout_ms)
        except Exception as exc:
            shot = _capture_drift_screenshot(page, output_dir, step_index)
            raise DemoReplayDriftError(
                step_index=step_index,
                selector=step.selector,
                fallback_xy=step.fallback_xy,
                reason=f"selector wait failed ({type(exc).__name__}): {exc}",
                screenshot_path=shot,
            ) from exc

        raw_box = locator.bounding_box()
        is_vis = bool(locator.is_visible())
        tbox = (
            TargetBox(
                x=float(raw_box["x"]),
                y=float(raw_box["y"]),
                width=float(raw_box["width"]),
                height=float(raw_box["height"]),
                visible=is_vis,
            )
            if raw_box is not None
            else None
        )
        shot: str | None = None
        try:
            return validate_target_box(
                tbox,
                step_index=step_index,
                viewport_width=viewport_width,
                viewport_height=viewport_height,
                selector=step.selector,
                fallback_xy=step.fallback_xy,
                max_drift_px=step.max_drift_px,
                require_visible=step.require_visible,
            )
        except DemoReplayDriftError as err:
            shot = _capture_drift_screenshot(page, output_dir, step_index)
            raise DemoReplayDriftError(
                step_index=err.step_index,
                selector=err.selector,
                fallback_xy=err.fallback_xy,
                reason=err.reason,
                screenshot_path=shot,
            ) from err

    if step.fallback_xy is not None:
        fx, fy = step.fallback_xy
        tbox = TargetBox(x=fx - 1.0, y=fy - 1.0, width=2.0, height=2.0, visible=True)
        try:
            return validate_target_box(
                tbox,
                step_index=step_index,
                viewport_width=viewport_width,
                viewport_height=viewport_height,
                selector=None,
                fallback_xy=step.fallback_xy,
                max_drift_px=None,
                require_visible=False,
            )
        except DemoReplayDriftError as err:
            shot = _capture_drift_screenshot(page, output_dir, step_index)
            raise DemoReplayDriftError(
                step_index=err.step_index,
                selector=None,
                fallback_xy=err.fallback_xy,
                reason=err.reason,
                screenshot_path=shot,
            ) from err

    raise DemoReplayDriftError(
        step_index=step_index,
        reason="step has neither selector nor fallback_xy",
    )


def _resolve_step_focus(
    page: Any,
    step: DemoStep,
    *,
    step_index: int,
    viewport_width: int,
    viewport_height: int,
    output_dir: Path,
    timeout_ms: int = 8000,
) -> tuple[float, float] | None:
    """Resolve optional decoupled camera focus coordinates (content-first framing)."""
    if step.focus_selector:
        locator = page.locator(step.focus_selector).first
        try:
            locator.wait_for(state="visible", timeout=min(timeout_ms, 5000))
            raw_box = locator.bounding_box()
        except Exception as exc:
            if step.focus_xy is not None:
                return step.focus_xy
            shot = _capture_drift_screenshot(page, output_dir, step_index)
            raise DemoReplayDriftError(
                step_index=step_index,
                selector=step.focus_selector,
                fallback_xy=step.focus_xy,
                reason=f"focus_selector wait failed ({type(exc).__name__}): {exc}",
                screenshot_path=shot,
            ) from exc

        if raw_box is not None:
            tbox = TargetBox(
                x=float(raw_box["x"]),
                y=float(raw_box["y"]),
                width=float(raw_box["width"]),
                height=float(raw_box["height"]),
                visible=bool(locator.is_visible()),
            )
            center = visible_box_center(
                tbox,
                viewport_width=viewport_width,
                viewport_height=viewport_height,
            )
            if center is not None:
                return center
        if step.focus_xy is not None:
            return step.focus_xy
        shot = _capture_drift_screenshot(page, output_dir, step_index)
        raise DemoReplayDriftError(
            step_index=step_index,
            selector=step.focus_selector,
            reason="focus_selector has no visible intersection with viewport",
            screenshot_path=shot,
        )

    if step.focus_xy is not None:
        fx, fy = step.focus_xy
        return (
            max(0.0, min(float(viewport_width), fx)),
            max(0.0, min(float(viewport_height), fy)),
        )
    return None


def record_demo_script(
    script: DemoScript,
    output_dir: Path,
    *,
    headless: bool = True,
    step_timeout_ms: int = 8000,
    fail_on_forensic_error: bool = False,
) -> DemoCaptureResult:
    """Execute a ``DemoScript`` deterministically in Playwright and capture raw video + track."""
    from playwright.sync_api import sync_playwright

    out_dir = output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_video_dir = out_dir / "_pw_video"
    if raw_video_dir.exists():
        shutil.rmtree(raw_video_dir)
    raw_video_dir.mkdir(parents=True, exist_ok=True)

    keyframes: list[CameraKeyframe] = []
    chapters: list[ChapterMarker] = []
    forensics: list[ForensicEvent] = []
    current_step_ref = [0]
    cursor_pos = [script.viewport_width * 0.5, script.viewport_height * 0.5]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(
            viewport={"width": script.viewport_width, "height": script.viewport_height},
            device_scale_factor=1,
            record_video_dir=str(raw_video_dir),
            record_video_size={"width": script.viewport_width, "height": script.viewport_height},
        )
        context.add_init_script(DEMO_CURSOR_INIT_SCRIPT)
        page = context.new_page()

        def _on_console(msg: Any) -> None:
            if msg.type == "error":
                forensics.append(
                    ForensicEvent(
                        step=current_step_ref[0],
                        kind="console_error",
                        summary=msg.text[:300],
                    )
                )

        def _on_pageerror(err: Any) -> None:
            forensics.append(
                ForensicEvent(
                    step=current_step_ref[0],
                    kind="pageerror",
                    summary=str(err)[:300],
                )
            )

        def _on_response(resp: Any) -> None:
            if resp.status >= 400:
                forensics.append(
                    ForensicEvent(
                        step=current_step_ref[0],
                        kind="http_error",
                        summary=f"{resp.request.method} {resp.status} {resp.url}",
                    )
                )

        page.on("console", _on_console)
        page.on("pageerror", _on_pageerror)
        page.on("response", _on_response)

        t0 = time.monotonic()

        def now_ms() -> int:
            return max(0, int((time.monotonic() - t0) * 1000))

        def move_smooth(tx: float, ty: float, duration_ms: int) -> None:
            steps_count = max(10, min(36, duration_ms // 18))
            pts = cubic_bezier_points(
                (cursor_pos[0], cursor_pos[1]),
                (tx, ty),
                steps=steps_count,
                bounds=(float(script.viewport_width), float(script.viewport_height)),
            )
            step_sleep_ms = max(8, duration_ms // max(1, len(pts) - 1))
            for px, py in pts[1:]:
                page.mouse.move(px, py)
                _safe_move_overlay(page, px, py)
                page.wait_for_timeout(step_sleep_ms)
            cursor_pos[0] = tx
            cursor_pos[1] = ty

        try:
            # Ensure we start on base_url if step 0 is not already an explicit open.
            if script.steps[0].action != "open":
                page.goto(script.base_url, wait_until="networkidle", timeout=20000)
                page.wait_for_timeout(450)
                _safe_move_overlay(page, cursor_pos[0], cursor_pos[1])

            keyframes.append(
                CameraKeyframe(
                    t_ms=now_ms(),
                    x=cursor_pos[0],
                    y=cursor_pos[1],
                    zoom=1.0,
                    event="start",
                    step_index=0,
                    caption=script.title,
                )
            )

            for idx, step in enumerate(script.steps):
                current_step_ref[0] = idx
                if step.action == "open":
                    target_url = step.url or script.base_url
                    page.goto(target_url, wait_until="networkidle", timeout=20000)
                    page.wait_for_timeout(350)
                    _safe_move_overlay(page, cursor_pos[0], cursor_pos[1])
                    keyframes.append(
                        CameraKeyframe(
                            t_ms=now_ms(),
                            x=cursor_pos[0],
                            y=cursor_pos[1],
                            zoom=step.zoom,
                            event="start",
                            step_index=idx,
                            caption=step.caption,
                            zoom_hold_ms=step.zoom_hold_ms,
                        )
                    )
                elif step.action == "chapter":
                    chapters.append(
                        ChapterMarker(
                            t_ms=now_ms(),
                            title=step.chapter_title or step.caption or script.title,
                            subtitle=step.chapter_subtitle or "",
                            duration_ms=max(1000, min(3200, step.pause_after_ms or 1600)),
                        )
                    )
                    keyframes.append(
                        CameraKeyframe(
                            t_ms=now_ms(),
                            x=script.viewport_width / 2.0,
                            y=script.viewport_height / 2.0,
                            zoom=1.0,
                            event="chapter",
                            step_index=idx,
                            caption=step.chapter_title or step.caption,
                        )
                    )
                elif step.action in {"click", "double_click", "hover"}:
                    tx, ty = _resolve_step_target(
                        page,
                        step,
                        step_index=idx,
                        viewport_width=script.viewport_width,
                        viewport_height=script.viewport_height,
                        output_dir=out_dir,
                        timeout_ms=step_timeout_ms,
                    )
                    move_smooth(tx, ty, step.move_duration_ms)
                    action_t = now_ms()
                    if step.action == "click":
                        _safe_pulse_overlay(page, tx, ty)
                        page.mouse.click(tx, ty)
                    elif step.action == "double_click":
                        _safe_pulse_overlay(page, tx, ty)
                        page.mouse.dblclick(tx, ty)
                    if step.focus_selector:
                        page.wait_for_timeout(160)
                    focus_pt = _resolve_step_focus(
                        page,
                        step,
                        step_index=idx,
                        viewport_width=script.viewport_width,
                        viewport_height=script.viewport_height,
                        output_dir=out_dir,
                        timeout_ms=step_timeout_ms,
                    )
                    if step.park_cursor_xy is not None:
                        move_smooth(step.park_cursor_xy[0], step.park_cursor_xy[1], 220)
                    keyframes.append(
                        CameraKeyframe(
                            t_ms=action_t,
                            x=tx,
                            y=ty,
                            focus_x=focus_pt[0] if focus_pt is not None else None,
                            focus_y=focus_pt[1] if focus_pt is not None else None,
                            zoom=step.zoom,
                            event=step.action,
                            step_index=idx,
                            caption=step.caption,
                            zoom_hold_ms=step.zoom_hold_ms,
                            keep_realtime=step.keep_realtime,
                        )
                    )
                elif step.action == "type":
                    if step.selector or step.fallback_xy is not None:
                        tx, ty = _resolve_step_target(
                            page,
                            step,
                            step_index=idx,
                            viewport_width=script.viewport_width,
                            viewport_height=script.viewport_height,
                            output_dir=out_dir,
                            timeout_ms=step_timeout_ms,
                        )
                        move_smooth(tx, ty, step.move_duration_ms)
                        _safe_pulse_overlay(page, tx, ty)
                        page.mouse.click(tx, ty)
                    if step.clear:
                        page.keyboard.press("Control+A")
                        page.keyboard.press("Backspace")
                    action_t = now_ms()
                    focus_pt = _resolve_step_focus(
                        page,
                        step,
                        step_index=idx,
                        viewport_width=script.viewport_width,
                        viewport_height=script.viewport_height,
                        output_dir=out_dir,
                        timeout_ms=step_timeout_ms,
                    )
                    keyframes.append(
                        CameraKeyframe(
                            t_ms=action_t,
                            x=cursor_pos[0],
                            y=cursor_pos[1],
                            focus_x=focus_pt[0] if focus_pt is not None else None,
                            focus_y=focus_pt[1] if focus_pt is not None else None,
                            zoom=step.zoom,
                            event="type",
                            step_index=idx,
                            caption=step.caption,
                            zoom_hold_ms=max(
                                step.zoom_hold_ms,
                                len(step.text or "") * step.type_delay_ms + 500,
                            ),
                            keep_realtime=step.keep_realtime,
                        )
                    )
                    page.keyboard.type(step.text or "", delay=step.type_delay_ms)
                    if step.press_enter:
                        page.keyboard.press("Enter")
                    if step.park_cursor_xy is not None:
                        move_smooth(step.park_cursor_xy[0], step.park_cursor_xy[1], 220)
                elif step.action == "press":
                    page.keyboard.press(step.key or "Escape")
                    if step.focus_selector:
                        page.wait_for_timeout(160)
                    focus_pt = _resolve_step_focus(
                        page,
                        step,
                        step_index=idx,
                        viewport_width=script.viewport_width,
                        viewport_height=script.viewport_height,
                        output_dir=out_dir,
                        timeout_ms=step_timeout_ms,
                    )
                    if step.park_cursor_xy is not None:
                        move_smooth(step.park_cursor_xy[0], step.park_cursor_xy[1], 220)
                    keyframes.append(
                        CameraKeyframe(
                            t_ms=now_ms(),
                            x=cursor_pos[0],
                            y=cursor_pos[1],
                            focus_x=focus_pt[0] if focus_pt is not None else None,
                            focus_y=focus_pt[1] if focus_pt is not None else None,
                            zoom=step.zoom,
                            event="press",
                            step_index=idx,
                            caption=step.caption,
                            zoom_hold_ms=step.zoom_hold_ms,
                            keep_realtime=step.keep_realtime,
                        )
                    )
                elif step.action == "scroll":
                    if step.selector or step.fallback_xy is not None:
                        tx, ty = _resolve_step_target(
                            page,
                            step,
                            step_index=idx,
                            viewport_width=script.viewport_width,
                            viewport_height=script.viewport_height,
                            output_dir=out_dir,
                            timeout_ms=step_timeout_ms,
                        )
                        move_smooth(tx, ty, min(step.move_duration_ms, 320))
                    # Split scroll into 5 smooth increments for crisp video motion.
                    increments = 5
                    for _ in range(increments):
                        page.mouse.wheel(step.dx / increments, step.dy / increments)
                        page.wait_for_timeout(55)
                    action_t = now_ms()
                    focus_pt = _resolve_step_focus(
                        page,
                        step,
                        step_index=idx,
                        viewport_width=script.viewport_width,
                        viewport_height=script.viewport_height,
                        output_dir=out_dir,
                        timeout_ms=step_timeout_ms,
                    )
                    if step.park_cursor_xy is not None:
                        move_smooth(step.park_cursor_xy[0], step.park_cursor_xy[1], 220)
                    keyframes.append(
                        CameraKeyframe(
                            t_ms=action_t,
                            x=cursor_pos[0],
                            y=cursor_pos[1],
                            focus_x=focus_pt[0] if focus_pt is not None else None,
                            focus_y=focus_pt[1] if focus_pt is not None else None,
                            zoom=step.zoom,
                            event="scroll",
                            step_index=idx,
                            caption=step.caption,
                            zoom_hold_ms=step.zoom_hold_ms,
                            keep_realtime=step.keep_realtime,
                        )
                    )
                elif step.action == "wait":
                    if step.park_cursor_xy is not None:
                        move_smooth(step.park_cursor_xy[0], step.park_cursor_xy[1], 220)
                    focus_pt = _resolve_step_focus(
                        page,
                        step,
                        step_index=idx,
                        viewport_width=script.viewport_width,
                        viewport_height=script.viewport_height,
                        output_dir=out_dir,
                        timeout_ms=step_timeout_ms,
                    )
                    keyframes.append(
                        CameraKeyframe(
                            t_ms=now_ms(),
                            x=cursor_pos[0],
                            y=cursor_pos[1],
                            focus_x=focus_pt[0] if focus_pt is not None else None,
                            focus_y=focus_pt[1] if focus_pt is not None else None,
                            zoom=step.zoom,
                            event="wait",
                            step_index=idx,
                            caption=step.caption,
                            zoom_hold_ms=step.zoom_hold_ms,
                            keep_realtime=step.keep_realtime,
                        )
                    )

                if step.pause_after_ms > 0 and step.action != "chapter":
                    page.wait_for_timeout(step.pause_after_ms)

            total_ms = now_ms()
            keyframes.append(
                CameraKeyframe(
                    t_ms=total_ms,
                    x=cursor_pos[0],
                    y=cursor_pos[1],
                    zoom=1.0,
                    event="end",
                    step_index=len(script.steps) - 1,
                    caption="end",
                )
            )
            video_handle = page.video
            context.close()
            browser.close()
        except Exception:
            with contextlib.suppress(Exception):
                context.close()
            with contextlib.suppress(Exception):
                browser.close()
            raise

    recorded_files = sorted(raw_video_dir.glob("*.webm"))
    if not recorded_files and video_handle is not None:
        recorded_files = [Path(video_handle.path())]
    if not recorded_files:
        raise RuntimeError(f"Playwright produced no video file in {raw_video_dir}")

    raw_video_path = out_dir / "raw_recording.webm"
    shutil.move(str(recorded_files[0]), str(raw_video_path))
    shutil.rmtree(raw_video_dir, ignore_errors=True)

    track = CameraTrack(
        script_id=script.script_id,
        viewport_width=script.viewport_width,
        viewport_height=script.viewport_height,
        duration_ms=total_ms,
        keyframes=keyframes,
        chapters=chapters,
    )
    track_path = track.save_json(out_dir / "camera_track.json")

    forensics_path = out_dir / "sidecar_forensics.json"
    forensics_path.write_text(
        json.dumps([ev.model_dump(mode="json") for ev in forensics], ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )

    if fail_on_forensic_error and forensics:
        raise RuntimeError(
            f"Demo replay captured {len(forensics)} forensic error(s): {forensics[0].summary}"
        )

    result = DemoCaptureResult(
        script_id=script.script_id,
        raw_video_path=str(raw_video_path),
        camera_track_path=str(track_path),
        forensics_path=str(forensics_path),
        forensic_errors_count=len(forensics),
        duration_ms=total_ms,
        steps_executed=len(script.steps),
        viewport_width=script.viewport_width,
        viewport_height=script.viewport_height,
    )
    (out_dir / "capture_result.json").write_text(
        json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result

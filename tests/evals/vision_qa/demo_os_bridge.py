"""Backend B: Windows OS-level mouse/keyboard replay bridge for Recordly capture."""

from __future__ import annotations

import ctypes
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from tests.evals.vision_qa.demo_replayer import DemoReplayDriftError, cubic_bezier_points
from tests.evals.vision_qa.demo_schemas import DemoScript


class _Win32MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_int32),
        ("dy", ctypes.c_int32),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _Win32KeybdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _Win32HardwareInput(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class _Win32InputUnion(ctypes.Union):
    _fields_ = [
        ("mi", _Win32MouseInput),
        ("ki", _Win32KeybdInput),
        ("hi", _Win32HardwareInput),
    ]


class _Win32Input(ctypes.Structure):
    """Exact Win32 ``tagINPUT`` ABI layout (40 bytes on 64-bit, 28 bytes on 32-bit)."""

    _anonymous_ = ("_union",)
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("_union", _Win32InputUnion),
    ]


@dataclass(frozen=True)
class WindowBounds:
    """Browser client-area geometry on the target OS desktop."""

    left: int
    top: int
    width: int
    height: int
    dpi_scale: float = 1.0
    screen_width: int = 1920
    screen_height: int = 1080

    def validate(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"Window dimensions must be positive, got {self.width}x{self.height}")
        if self.dpi_scale <= 0.0:
            raise ValueError(f"dpi_scale must be positive, got {self.dpi_scale}")
        if self.screen_width <= 0 or self.screen_height <= 0:
            raise ValueError("Screen dimensions must be positive")


@dataclass(frozen=True)
class ScreenPoint:
    """Mapped physical pixel coordinate and Windows SendInput absolute coordinate."""

    x: int
    y: int
    abs_x: int
    abs_y: int


def map_viewport_to_screen(
    x: float,
    y: float,
    *,
    viewport_width: int,
    viewport_height: int,
    window: WindowBounds,
    step_index: int = 0,
) -> ScreenPoint:
    """Map viewport CSS coordinates to desktop coordinates with fail-closed bounds checks."""
    window.validate()
    if not (0.0 <= x <= float(viewport_width) and 0.0 <= y <= float(viewport_height)):
        raise DemoReplayDriftError(
            step_index=step_index,
            fallback_xy=(x, y),
            reason=(
                f"viewport coordinate ({x:.1f}, {y:.1f}) outside {viewport_width}x{viewport_height}"
            ),
        )
    scale_x = (window.width * window.dpi_scale) / float(viewport_width)
    scale_y = (window.height * window.dpi_scale) / float(viewport_height)
    sx = int(round(window.left * window.dpi_scale + x * scale_x))
    sy = int(round(window.top * window.dpi_scale + y * scale_y))
    if not (0 <= sx < window.screen_width and 0 <= sy < window.screen_height):
        raise DemoReplayDriftError(
            step_index=step_index,
            fallback_xy=(x, y),
            reason=(
                f"mapped screen coordinate ({sx}, {sy}) outside desktop "
                f"{window.screen_width}x{window.screen_height}"
            ),
        )
    abs_x = int(round(sx * 65535 / max(1, window.screen_width - 1)))
    abs_y = int(round(sy * 65535 / max(1, window.screen_height - 1)))
    return ScreenPoint(x=sx, y=sy, abs_x=abs_x, abs_y=abs_y)


def validate_script_for_os_replay(script: DemoScript, *, window: WindowBounds) -> None:
    """Fail-closed preflight validating every step's pointer coordinates against ``window``."""
    window.validate()
    # Validate viewport center (initial pointer position).
    map_viewport_to_screen(
        script.viewport_width / 2.0,
        script.viewport_height / 2.0,
        viewport_width=script.viewport_width,
        viewport_height=script.viewport_height,
        window=window,
        step_index=0,
    )
    for idx, step in enumerate(script.steps):
        if step.action in {"click", "double_click", "hover"}:
            if step.fallback_xy is None:
                raise DemoReplayDriftError(
                    step_index=idx,
                    selector=step.selector,
                    reason="OS bridge requires fallback_xy coordinates on pointer steps",
                )
            map_viewport_to_screen(
                step.fallback_xy[0],
                step.fallback_xy[1],
                viewport_width=script.viewport_width,
                viewport_height=script.viewport_height,
                window=window,
                step_index=idx,
            )
        elif step.action in {"type", "scroll"} and step.fallback_xy is not None:
            map_viewport_to_screen(
                step.fallback_xy[0],
                step.fallback_xy[1],
                viewport_width=script.viewport_width,
                viewport_height=script.viewport_height,
                window=window,
                step_index=idx,
            )


class OSInputBackend(Protocol):
    """Abstract OS input injector so Windows SendInput and mock tests share one replay loop."""

    def move_to(self, pt: ScreenPoint) -> None: ...
    def click(self, pt: ScreenPoint, *, double: bool = False) -> None: ...
    def type_text(self, text: str, *, delay_ms: int = 48) -> None: ...
    def press_key(self, key: str) -> None: ...
    def scroll(self, pt: ScreenPoint, *, dx: float = 0.0, dy: float = 0.0) -> None: ...
    def sleep_ms(self, ms: int) -> None: ...


@dataclass
class DryRunOSBackend:
    """In-memory recording backend used for unit tests and trajectory dry-runs."""

    events: list[tuple[str, dict[str, object]]] = field(default_factory=list)
    total_sleep_ms: int = 0

    def move_to(self, pt: ScreenPoint) -> None:
        self.events.append(("move", {"x": pt.x, "y": pt.y}))

    def click(self, pt: ScreenPoint, *, double: bool = False) -> None:
        self.events.append(("double_click" if double else "click", {"x": pt.x, "y": pt.y}))

    def type_text(self, text: str, *, delay_ms: int = 48) -> None:
        self.events.append(("type", {"text": text, "delay_ms": delay_ms}))

    def press_key(self, key: str) -> None:
        self.events.append(("press", {"key": key}))

    def scroll(self, pt: ScreenPoint, *, dx: float = 0.0, dy: float = 0.0) -> None:
        self.events.append(("scroll", {"x": pt.x, "y": pt.y, "dx": dx, "dy": dy}))

    def sleep_ms(self, ms: int) -> None:
        self.total_sleep_ms += max(0, ms)


class WindowsSendInputBackend:
    """Zero-dependency Windows ``user32.SendInput`` backend for real OS cursor replay."""

    _INPUT_MOUSE = 0
    _INPUT_KEYBOARD = 1
    _MOUSEEVENTF_MOVE = 0x0001
    _MOUSEEVENTF_LEFTDOWN = 0x0002
    _MOUSEEVENTF_LEFTUP = 0x0004
    _MOUSEEVENTF_WHEEL = 0x0800
    _MOUSEEVENTF_ABSOLUTE = 0x8000
    _KEYEVENTF_UNICODE = 0x0004
    _KEYEVENTF_KEYUP = 0x0002

    _VK_MAP = {
        "Enter": 0x0D,
        "Escape": 0x1B,
        "Tab": 0x09,
        "Backspace": 0x08,
        "Space": 0x20,
    }

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError(
                "WindowsSendInputBackend requires Windows (win32). "
                "Use generate_windows_replay_script() from WSL2 to run on the Windows host."
            )
        self._user32 = ctypes.windll.user32  # type: ignore[attr-defined]

    def _dispatch_input(self, inp: _Win32Input) -> None:
        sent = self._user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_Win32Input))
        if sent != 1:
            raise OSError(f"user32.SendInput failed (sent={sent}, cbSize={ctypes.sizeof(inp)})")

    def _send_mouse(self, flags: int, dx: int = 0, dy: int = 0, mouse_data: int = 0) -> None:
        inp = _Win32Input(
            type=self._INPUT_MOUSE,
            mi=_Win32MouseInput(
                dx=dx, dy=dy, mouseData=mouse_data, dwFlags=flags, time=0, dwExtraInfo=0
            ),
        )
        self._dispatch_input(inp)

    def _send_key(self, *, vk: int = 0, scan: int = 0, flags: int = 0) -> None:
        inp = _Win32Input(
            type=self._INPUT_KEYBOARD,
            ki=_Win32KeybdInput(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0),
        )
        self._dispatch_input(inp)

    def move_to(self, pt: ScreenPoint) -> None:
        self._send_mouse(
            self._MOUSEEVENTF_MOVE | self._MOUSEEVENTF_ABSOLUTE,
            dx=pt.abs_x,
            dy=pt.abs_y,
        )

    def click(self, pt: ScreenPoint, *, double: bool = False) -> None:
        self.move_to(pt)
        reps = 2 if double else 1
        for i in range(reps):
            self._send_mouse(self._MOUSEEVENTF_LEFTDOWN)
            self.sleep_ms(30)
            self._send_mouse(self._MOUSEEVENTF_LEFTUP)
            if i == 0 and double:
                self.sleep_ms(80)

    def type_text(self, text: str, *, delay_ms: int = 48) -> None:
        for ch in text:
            code = ord(ch)
            self._send_key(scan=code, flags=self._KEYEVENTF_UNICODE)
            self._send_key(scan=code, flags=self._KEYEVENTF_UNICODE | self._KEYEVENTF_KEYUP)
            self.sleep_ms(delay_ms)

    def press_key(self, key: str) -> None:
        vk = self._VK_MAP.get(key)
        if vk is None:
            raise ValueError(f"Unsupported OS key name: {key!r}")
        self._send_key(vk=vk, flags=0)
        self.sleep_ms(25)
        self._send_key(vk=vk, flags=self._KEYEVENTF_KEYUP)

    def scroll(self, pt: ScreenPoint, *, dx: float = 0.0, dy: float = 0.0) -> None:
        del dx
        self.move_to(pt)
        delta = int(round(-dy))
        self._send_mouse(self._MOUSEEVENTF_WHEEL, mouse_data=delta & 0xFFFFFFFF)

    def sleep_ms(self, ms: int) -> None:
        if ms > 0:
            time.sleep(ms / 1000.0)


def replay_script_os(
    script: DemoScript,
    *,
    window: WindowBounds,
    backend: OSInputBackend,
    countdown_s: int = 3,
    move_steps: int = 24,
) -> int:
    """Replay a ``DemoScript`` using real OS pointer coordinates for Recordly capture."""
    validate_script_for_os_replay(script, window=window)
    if countdown_s > 0:
        for sec in range(countdown_s, 0, -1):
            print(
                f"[Recordly OS Bridge] Starting in {sec}s — focus the browser window...",
                flush=True,
            )
            backend.sleep_ms(1000)

    cur_vx = script.viewport_width / 2.0
    cur_vy = script.viewport_height / 2.0
    bounds = (float(script.viewport_width), float(script.viewport_height))
    executed = 0

    for idx, step in enumerate(script.steps):
        if step.action in {"open", "chapter"}:
            executed += 1
            continue

        if step.action in {"click", "double_click", "hover"}:
            assert step.fallback_xy is not None
            tx, ty = step.fallback_xy
            dest_pt = map_viewport_to_screen(
                tx,
                ty,
                viewport_width=script.viewport_width,
                viewport_height=script.viewport_height,
                window=window,
                step_index=idx,
            )
            pts = cubic_bezier_points((cur_vx, cur_vy), (tx, ty), steps=move_steps, bounds=bounds)
            step_sleep = max(6, step.move_duration_ms // max(1, len(pts) - 1))
            for px, py in pts[1:]:
                sp = map_viewport_to_screen(
                    px,
                    py,
                    viewport_width=script.viewport_width,
                    viewport_height=script.viewport_height,
                    window=window,
                    step_index=idx,
                )
                backend.move_to(sp)
                backend.sleep_ms(step_sleep)
            cur_vx, cur_vy = tx, ty
            if step.action == "click":
                backend.click(dest_pt, double=False)
            elif step.action == "double_click":
                backend.click(dest_pt, double=True)
        elif step.action == "type":
            if step.fallback_xy is not None:
                tx, ty = step.fallback_xy
                dest_pt = map_viewport_to_screen(
                    tx,
                    ty,
                    viewport_width=script.viewport_width,
                    viewport_height=script.viewport_height,
                    window=window,
                    step_index=idx,
                )
                backend.click(dest_pt)
                cur_vx, cur_vy = tx, ty
            backend.type_text(step.text or "", delay_ms=step.type_delay_ms)
            if step.press_enter:
                backend.press_key("Enter")
        elif step.action == "press":
            backend.press_key(step.key or "Escape")
        elif step.action == "scroll":
            tx, ty = step.fallback_xy or (cur_vx, cur_vy)
            dest_pt = map_viewport_to_screen(
                tx,
                ty,
                viewport_width=script.viewport_width,
                viewport_height=script.viewport_height,
                window=window,
                step_index=idx,
            )
            backend.scroll(dest_pt, dx=step.dx, dy=step.dy)
            cur_vx, cur_vy = tx, ty

        if step.pause_after_ms > 0:
            backend.sleep_ms(step.pause_after_ms)
        executed += 1

    return executed


def generate_windows_replay_script(
    script: DemoScript,
    output_py_path: Path,
    *,
    window: WindowBounds,
    countdown_s: int = 3,
) -> Path:
    """Emit a self-contained Windows Python script (stdlib-only) to drive Recordly capture.

    Fails closed at generation time if any step lacks required coordinates or
    maps outside the target desktop screen bounds.
    """
    validate_script_for_os_replay(script, window=window)
    output_py_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(script.model_dump(mode="json"), ensure_ascii=False, indent=2)
    win_json = json.dumps(
        {
            "left": window.left,
            "top": window.top,
            "width": window.width,
            "height": window.height,
            "dpi_scale": window.dpi_scale,
            "screen_width": window.screen_width,
            "screen_height": window.screen_height,
        },
        indent=2,
    )
    source = f'''"""Auto-generated Windows Recordly OS-cursor replay script (stdlib only)."""
import ctypes, json, sys, time

SCRIPT = json.loads({payload!r})
WINDOW = json.loads({win_json!r})
COUNTDOWN_S = {countdown_s}
VK_MAP = {{"Enter": 0x0D, "Escape": 0x1B, "Tab": 0x09, "Backspace": 0x08, "Space": 0x20}}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_int32),
        ("dy", ctypes.c_int32),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [("type", ctypes.c_uint32), ("_u", INPUTUNION)]


def map_pt(vx, vy, step_idx=0):
    vw, vh = SCRIPT["viewport_width"], SCRIPT["viewport_height"]
    if not (0.0 <= vx <= float(vw) and 0.0 <= vy <= float(vh)):
        raise RuntimeError(f"Step {{step_idx}}: viewport ({{vx}}, {{vy}}) outside {{vw}}x{{vh}}")
    scale_x = (WINDOW["width"] * WINDOW["dpi_scale"]) / float(vw)
    scale_y = (WINDOW["height"] * WINDOW["dpi_scale"]) / float(vh)
    sx = int(round(WINDOW["left"] * WINDOW["dpi_scale"] + vx * scale_x))
    sy = int(round(WINDOW["top"] * WINDOW["dpi_scale"] + vy * scale_y))
    sw, sh = WINDOW["screen_width"], WINDOW["screen_height"]
    if not (0 <= sx < sw and 0 <= sy < sh):
        raise RuntimeError(f"Step {{step_idx}}: screen ({{sx}}, {{sy}}) outside {{sw}}x{{sh}}")
    ax = int(round(sx * 65535 / max(1, sw - 1)))
    ay = int(round(sy * 65535 / max(1, sh - 1)))
    return ax, ay


def dispatch(inp):
    sent = ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if sent != 1:
        raise OSError(f"SendInput failed (sent={{sent}})")


def send_mouse(flags, dx=0, dy=0, data=0):
    dispatch(INPUT(0, mi=MOUSEINPUT(dx, dy, data, flags, 0, 0)))


def send_key(vk=0, scan=0, flags=0):
    dispatch(INPUT(1, ki=KEYBDINPUT(vk, scan, flags, 0, 0)))


def press_key(key):
    vk = VK_MAP.get(key)
    if vk is None:
        raise ValueError(f"Unsupported OS key: {{key!r}}")
    send_key(vk=vk, flags=0)
    time.sleep(0.025)
    send_key(vk=vk, flags=0x0002)


def type_text(text, delay_ms=48):
    for ch in text:
        code = ord(ch)
        send_key(scan=code, flags=0x0004)
        send_key(scan=code, flags=0x0004 | 0x0002)
        time.sleep(max(0.005, delay_ms / 1000.0))


def move_smooth(p0, p1, duration_ms, step_idx=0):
    steps = 24
    for i in range(1, steps + 1):
        t = i / steps
        u = t * t * (3.0 - 2.0 * t)
        vx = p0[0] + (p1[0] - p0[0]) * u
        vy = p0[1] + (p1[1] - p0[1]) * u
        ax, ay = map_pt(vx, vy, step_idx)
        send_mouse(0x0001 | 0x8000, ax, ay)
        time.sleep(max(0.006, duration_ms / 1000.0 / steps))


def main():
    if sys.platform != "win32":
        raise SystemExit("Run this script on Windows alongside Recordly.")
    for s in range(COUNTDOWN_S, 0, -1):
        print(f"Starting Recordly OS replay in {{s}}s...", flush=True)
        time.sleep(1.0)
    cur = (SCRIPT["viewport_width"] / 2.0, SCRIPT["viewport_height"] / 2.0)
    for idx, step in enumerate(SCRIPT["steps"]):
        act = step["action"]
        xy = step.get("fallback_xy")
        if act in ("open", "chapter"):
            continue
        if act in ("click", "double_click", "hover"):
            if not xy:
                raise RuntimeError(f"Step {{idx}}: action={{act}} requires fallback_xy")
            move_smooth(cur, tuple(xy), step.get("move_duration_ms", 420), idx)
            cur = tuple(xy)
            if act in ("click", "double_click"):
                for r in range(2 if act == "double_click" else 1):
                    send_mouse(0x0002)
                    time.sleep(0.03)
                    send_mouse(0x0004)
                    if r == 0 and act == "double_click":
                        time.sleep(0.08)
        elif act == "type":
            if xy:
                ax, ay = map_pt(xy[0], xy[1], idx)
                send_mouse(0x0001 | 0x8000, ax, ay)
                send_mouse(0x0002)
                time.sleep(0.03)
                send_mouse(0x0004)
                cur = tuple(xy)
            type_text(step.get("text") or "", step.get("type_delay_ms", 48))
            if step.get("press_enter"):
                press_key("Enter")
        elif act == "press":
            press_key(step.get("key") or "Escape")
        elif act == "scroll":
            tx, ty = tuple(xy) if xy else cur
            ax, ay = map_pt(tx, ty, idx)
            send_mouse(0x0001 | 0x8000, ax, ay)
            send_mouse(0x0800, data=int(round(-step.get("dy", 0.0))) & 0xFFFFFFFF)
            cur = (tx, ty)
        time.sleep(step.get("pause_after_ms", 900) / 1000.0)
    print("Replay finished.")


if __name__ == "__main__":
    main()
'''
    output_py_path.write_text(source, encoding="utf-8")
    return output_py_path

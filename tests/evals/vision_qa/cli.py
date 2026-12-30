"""Backward-compatible ``python -m tests.evals.vision_qa`` CLI wrapper.

Delegates all runtime operations to ``olympus.harness.vision_qa.client``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from olympus.harness.vision_qa.client import (
    _send_rpc,
    _try_launch_systemd_user,
    send_rpc,
    start_session,
)
from olympus.harness.vision_qa.daemon import socket_path_for_session

__all__ = [
    "_build_parser",
    "_send_rpc",
    "_try_launch_systemd_user",
    "main",
    "send_rpc",
    "socket_path_for_session",
    "start_session",
]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vision_qa",
        description="Pure-vision, zero-API black-box frontend QA CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Launch a black-box Playwright browser session.")
    p_start.add_argument("--url", required=True)
    p_start.add_argument("--out-dir", required=True)
    p_start.add_argument("--journey", required=True)
    p_start.add_argument("--width", type=int, default=1440)
    p_start.add_argument("--height", type=int, default=900)
    p_start.add_argument("--headed", action="store_true")

    def _add_session_arg(p: argparse.ArgumentParser) -> None:
        p.add_argument("--session", required=True, help="Session output directory.")

    p_snap = sub.add_parser("snap", help="Capture current viewport PNG with coordinate grid.")
    _add_session_arg(p_snap)
    p_snap.add_argument("--note", default="")

    p_click = sub.add_parser("click", help="Click at pixel coordinates (x, y).")
    _add_session_arg(p_click)
    p_click.add_argument("x", type=float)
    p_click.add_argument("y", type=float)
    p_click.add_argument("--button", choices=["left", "right", "middle"], default="left")
    p_click.add_argument("--double", action="store_true")
    p_click.add_argument("--settle-ms", type=int, default=800)
    p_click.add_argument("--note", default="")

    p_type = sub.add_parser("type", help="Type literal text into currently focused control.")
    _add_session_arg(p_type)
    p_type.add_argument("text")
    p_type.add_argument("--clear", action="store_true")
    p_type.add_argument("--enter", action="store_true")
    p_type.add_argument("--settle-ms", type=int, default=600)
    p_type.add_argument("--note", default="")

    p_press = sub.add_parser("press", help="Press a single key (e.g. Enter, Escape, Tab).")
    _add_session_arg(p_press)
    p_press.add_argument("key")
    p_press.add_argument("--settle-ms", type=int, default=500)
    p_press.add_argument("--note", default="")

    p_scroll = sub.add_parser("scroll", help="Scroll mouse wheel at (x, y).")
    _add_session_arg(p_scroll)
    p_scroll.add_argument("--dy", type=float, required=True, help="Vertical delta (+down, -up).")
    p_scroll.add_argument("--dx", type=float, default=0.0)
    p_scroll.add_argument("--x", type=float, default=None)
    p_scroll.add_argument("--y", type=float, default=None)
    p_scroll.add_argument("--settle-ms", type=int, default=500)
    p_scroll.add_argument("--note", default="")

    p_hover = sub.add_parser("hover", help="Move mouse pointer to (x, y).")
    _add_session_arg(p_hover)
    p_hover.add_argument("x", type=float)
    p_hover.add_argument("y", type=float)
    p_hover.add_argument("--settle-ms", type=int, default=400)
    p_hover.add_argument("--note", default="")

    p_reload = sub.add_parser("reload", help="Reload browser page (F5).")
    _add_session_arg(p_reload)
    p_reload.add_argument("--settle-ms", type=int, default=1200)
    p_reload.add_argument("--note", default="")

    p_back = sub.add_parser("back", help="Navigate browser back.")
    _add_session_arg(p_back)
    p_back.add_argument("--settle-ms", type=int, default=1000)
    p_back.add_argument("--note", default="")

    p_wait = sub.add_parser("wait-change", help="Zero-token pixel-diff wait until screen changes.")
    _add_session_arg(p_wait)
    p_wait.add_argument("--poll", type=float, default=5.0)
    p_wait.add_argument("--max-wait", type=float, default=90.0)
    p_wait.add_argument("--settle", type=float, default=3.0)
    p_wait.add_argument("--threshold", type=float, default=0.004)
    p_wait.add_argument("--note", default="")

    p_find = sub.add_parser("record-finding", help="Log a visual defect without ending session.")
    _add_session_arg(p_find)
    p_find.add_argument("--severity", choices=["P0", "P1", "P2"], required=True)
    p_find.add_argument("--title", required=True)
    p_find.add_argument("--detail", required=True)

    p_fin = sub.add_parser("finish", help="Close browser, flush recording & render report.md.")
    _add_session_arg(p_fin)
    p_fin.add_argument("--status", choices=["PASS", "FAIL", "STALLED"], required=True)
    p_fin.add_argument("--summary", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    ns = parser.parse_args(argv)

    if ns.command == "start":
        res = start_session(
            url=ns.url,
            out_dir=Path(ns.out_dir),
            journey_id=ns.journey,
            width=ns.width,
            height=ns.height,
            headed=ns.headed,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    session_dir = Path(ns.session).resolve()
    cmd_map: dict[str, dict[str, Any]] = {
        "snap": {"cmd": "snap", "note": getattr(ns, "note", "")},
        "click": {
            "cmd": "click",
            "x": getattr(ns, "x", 0),
            "y": getattr(ns, "y", 0),
            "button": getattr(ns, "button", "left"),
            "double": getattr(ns, "double", False),
            "settle_ms": getattr(ns, "settle_ms", 800),
            "note": getattr(ns, "note", ""),
        },
        "type": {
            "cmd": "type",
            "text": getattr(ns, "text", ""),
            "clear": getattr(ns, "clear", False),
            "enter": getattr(ns, "enter", False),
            "settle_ms": getattr(ns, "settle_ms", 600),
            "note": getattr(ns, "note", ""),
        },
        "press": {
            "cmd": "press",
            "key": getattr(ns, "key", ""),
            "settle_ms": getattr(ns, "settle_ms", 500),
            "note": getattr(ns, "note", ""),
        },
        "scroll": {
            "cmd": "scroll",
            "dx": getattr(ns, "dx", 0.0),
            "dy": getattr(ns, "dy", 0.0),
            "x": getattr(ns, "x", None),
            "y": getattr(ns, "y", None),
            "settle_ms": getattr(ns, "settle_ms", 500),
            "note": getattr(ns, "note", ""),
        },
        "hover": {
            "cmd": "hover",
            "x": getattr(ns, "x", 0),
            "y": getattr(ns, "y", 0),
            "settle_ms": getattr(ns, "settle_ms", 400),
            "note": getattr(ns, "note", ""),
        },
        "reload": {
            "cmd": "reload",
            "settle_ms": getattr(ns, "settle_ms", 1200),
            "note": getattr(ns, "note", ""),
        },
        "back": {
            "cmd": "back",
            "settle_ms": getattr(ns, "settle_ms", 1000),
            "note": getattr(ns, "note", ""),
        },
        "wait-change": {
            "cmd": "wait_change",
            "poll_s": getattr(ns, "poll", 5.0),
            "max_wait_s": getattr(ns, "max_wait", 90.0),
            "settle_s": getattr(ns, "settle", 3.0),
            "threshold": getattr(ns, "threshold", 0.004),
            "note": getattr(ns, "note", ""),
        },
        "record-finding": {
            "cmd": "record_finding",
            "severity": getattr(ns, "severity", "P1"),
            "title": getattr(ns, "title", ""),
            "detail": getattr(ns, "detail", ""),
        },
        "finish": {
            "cmd": "finish",
            "status": getattr(ns, "status", "PASS"),
            "summary": getattr(ns, "summary", ""),
        },
    }
    payload = cmd_map[ns.command]
    timeout = float(payload.get("max_wait_s", 0)) + 60.0 if ns.command == "wait-change" else 180.0
    res = send_rpc(session_dir, payload, timeout=timeout)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

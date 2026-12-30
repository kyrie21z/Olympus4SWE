"""Deterministic ``olympus vision-qa`` CLI subcommand group for Argus black-box QA.

Strictly honors Invariant #7: exposes deterministic browser pixel-action and
session-lifecycle primitives for external multimodal ``AgentDriver``s with zero
built-in Python LLM or agent loop.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal

import typer

from olympus.harness.vision_qa.client import (
    click as vqa_click,
)
from olympus.harness.vision_qa.client import (
    finish_session as vqa_finish,
)
from olympus.harness.vision_qa.client import (
    go_back as vqa_back,
)
from olympus.harness.vision_qa.client import (
    hover as vqa_hover,
)
from olympus.harness.vision_qa.client import (
    press_key as vqa_press,
)
from olympus.harness.vision_qa.client import (
    record_finding as vqa_record_finding,
)
from olympus.harness.vision_qa.client import (
    reload_page as vqa_reload,
)
from olympus.harness.vision_qa.client import (
    scroll as vqa_scroll,
)
from olympus.harness.vision_qa.client import (
    session_status as vqa_status,
)
from olympus.harness.vision_qa.client import (
    snap as vqa_snap,
)
from olympus.harness.vision_qa.client import (
    start_session as vqa_start,
)
from olympus.harness.vision_qa.client import (
    type_text as vqa_type,
)
from olympus.harness.vision_qa.client import (
    wait_change as vqa_wait_change,
)
from olympus.harness.vision_qa.daemon import probe_playwright_chromium

vision_qa_app = typer.Typer(
    name="vision-qa",
    help="Deterministic pure-vision black-box browser QA tools for Argus verification.",
    no_args_is_help=True,
)

SessionOpt = Annotated[
    Path,
    typer.Option("--session", "-s", help="Vision QA session output directory."),
]


def _emit_and_exit(payload: dict[str, Any]) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False))
    if payload.get("ok"):
        return
    if payload.get("unavailable"):
        raise typer.Exit(code=2)
    raise typer.Exit(code=1)


def _run_action(fn: Any, *args: Any, **kwargs: Any) -> None:
    try:
        res = fn(*args, **kwargs)
    except (RuntimeError, OSError, TimeoutError, ValueError) as exc:
        typer.echo(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        raise typer.Exit(code=1) from None
    _emit_and_exit(res)


@vision_qa_app.command("probe")
def cmd_probe(
    no_sandbox: Annotated[
        bool | None,
        typer.Option(
            "--no-sandbox/--sandbox",
            help="Force Chromium --no-sandbox flags on/off (default: auto-detect sandbox).",
        ),
    ] = None,
) -> None:
    """Check Playwright/Chromium availability and resolved sandbox flags."""
    avail = probe_playwright_chromium(no_sandbox=no_sandbox)
    payload = avail.model_dump(mode="json")
    typer.echo(json.dumps(payload, ensure_ascii=False))
    if not avail.available:
        raise typer.Exit(code=2)


@vision_qa_app.command("start")
def cmd_start(
    url: Annotated[str, typer.Option("--url", help="Target Web UI URL to open.")],
    out_dir: Annotated[
        Path,
        typer.Option(
            "--out-dir",
            "--session-dir",
            help="Directory for Vision QA artifacts (e.g. <artifacts_dir>/vision_qa/<journey>).",
        ),
    ],
    journey: Annotated[
        str,
        typer.Option("--journey", help="Short identifier for this verification journey."),
    ] = "argus-verify",
    width: Annotated[int, typer.Option("--width", help="Viewport width in CSS pixels.")] = 1440,
    height: Annotated[int, typer.Option("--height", help="Viewport height in CSS pixels.")] = 900,
    headed: Annotated[
        bool,
        typer.Option("--headed", help="Run Chromium in headed mode instead of headless."),
    ] = False,
    no_sandbox: Annotated[
        bool | None,
        typer.Option(
            "--no-sandbox/--sandbox",
            help="Force Chromium --no-sandbox flags on/off (default: auto-detect sandbox).",
        ),
    ] = None,
    idle_timeout: Annotated[
        float,
        typer.Option(
            "--idle-timeout",
            help="Auto-close daemon after this many idle seconds (0 disables).",
        ),
    ] = 600.0,
    startup_timeout: Annotated[
        float,
        typer.Option("--startup-timeout", help="Maximum seconds to wait for daemon startup."),
    ] = 30.0,
) -> None:
    """Launch a black-box Headless Chromium session and capture the initial grid frame."""
    _run_action(
        vqa_start,
        url=url,
        out_dir=out_dir,
        journey_id=journey,
        width=width,
        height=height,
        headed=headed,
        no_sandbox=no_sandbox,
        idle_timeout_s=idle_timeout,
        startup_timeout_s=startup_timeout,
    )


@vision_qa_app.command("status")
def cmd_status(session: SessionOpt) -> None:
    """Inspect read-only Actor-plane status for a Vision QA session."""
    _run_action(vqa_status, session)


@vision_qa_app.command("snap")
def cmd_snap(
    session: SessionOpt,
    note: Annotated[str, typer.Option("--note", help="Short visual observation note.")] = "",
) -> None:
    """Capture the current viewport PNG with coordinate grid."""
    _run_action(vqa_snap, session, note=note)


@vision_qa_app.command("click")
def cmd_click(
    session: SessionOpt,
    x: Annotated[float, typer.Argument(help="Target X coordinate in CSS pixels.")],
    y: Annotated[float, typer.Argument(help="Target Y coordinate in CSS pixels.")],
    button: Annotated[
        Literal["left", "right", "middle"],
        typer.Option("--button", help="Mouse button."),
    ] = "left",
    double: Annotated[bool, typer.Option("--double", help="Perform a double click.")] = False,
    settle_ms: Annotated[int, typer.Option("--settle-ms", help="Post-action settle time (ms).")] = (
        800
    ),
    note: Annotated[str, typer.Option("--note", help="Short description of this click.")] = "",
) -> None:
    """Click at viewport pixel coordinates (x, y)."""
    _run_action(
        vqa_click,
        session,
        x=x,
        y=y,
        button=button,
        double=double,
        settle_ms=settle_ms,
        note=note,
    )


@vision_qa_app.command("double-click")
def cmd_double_click(
    session: SessionOpt,
    x: Annotated[float, typer.Argument(help="Target X coordinate in CSS pixels.")],
    y: Annotated[float, typer.Argument(help="Target Y coordinate in CSS pixels.")],
    button: Annotated[
        Literal["left", "right", "middle"],
        typer.Option("--button", help="Mouse button."),
    ] = "left",
    settle_ms: Annotated[int, typer.Option("--settle-ms", help="Post-action settle time (ms).")] = (
        800
    ),
    note: Annotated[str, typer.Option("--note", help="Short description of this double click.")] = (
        ""
    ),
) -> None:
    """Double-click at viewport pixel coordinates (x, y)."""
    _run_action(
        vqa_click,
        session,
        x=x,
        y=y,
        button=button,
        double=True,
        settle_ms=settle_ms,
        note=note,
    )


@vision_qa_app.command("type")
def cmd_type(
    session: SessionOpt,
    text: Annotated[str, typer.Argument(help="Literal text to type into focused control.")],
    clear: Annotated[bool, typer.Option("--clear", help="Select-all and clear before typing.")] = (
        False
    ),
    enter: Annotated[bool, typer.Option("--enter", help="Press Enter after typing.")] = False,
    settle_ms: Annotated[int, typer.Option("--settle-ms", help="Post-action settle time (ms).")] = (
        600
    ),
    note: Annotated[str, typer.Option("--note", help="Short description of this input.")] = "",
) -> None:
    """Type literal text into the currently focused element."""
    _run_action(
        vqa_type,
        session,
        text=text,
        clear=clear,
        enter=enter,
        settle_ms=settle_ms,
        note=note,
    )


@vision_qa_app.command("press")
def cmd_press(
    session: SessionOpt,
    key: Annotated[str, typer.Argument(help="Keyboard key name (e.g. Enter, Escape, Tab).")],
    settle_ms: Annotated[int, typer.Option("--settle-ms", help="Post-action settle time (ms).")] = (
        500
    ),
    note: Annotated[str, typer.Option("--note", help="Short description of this key press.")] = "",
) -> None:
    """Press a single keyboard key."""
    _run_action(vqa_press, session, key=key, settle_ms=settle_ms, note=note)


@vision_qa_app.command("scroll")
def cmd_scroll(
    session: SessionOpt,
    dy: Annotated[float, typer.Option("--dy", help="Vertical scroll delta (+down, -up).")],
    dx: Annotated[float, typer.Option("--dx", help="Horizontal scroll delta.")] = 0.0,
    x: Annotated[float | None, typer.Option("--x", help="Optional wheel X coordinate.")] = None,
    y: Annotated[float | None, typer.Option("--y", help="Optional wheel Y coordinate.")] = None,
    settle_ms: Annotated[int, typer.Option("--settle-ms", help="Post-action settle time (ms).")] = (
        500
    ),
    note: Annotated[str, typer.Option("--note", help="Short description of this scroll.")] = "",
) -> None:
    """Scroll the mouse wheel at (x, y) or viewport center."""
    _run_action(
        vqa_scroll,
        session,
        dy=dy,
        dx=dx,
        x=x,
        y=y,
        settle_ms=settle_ms,
        note=note,
    )


@vision_qa_app.command("hover")
def cmd_hover(
    session: SessionOpt,
    x: Annotated[float, typer.Argument(help="Target X coordinate in CSS pixels.")],
    y: Annotated[float, typer.Argument(help="Target Y coordinate in CSS pixels.")],
    settle_ms: Annotated[int, typer.Option("--settle-ms", help="Post-action settle time (ms).")] = (
        400
    ),
    note: Annotated[str, typer.Option("--note", help="Short description of this hover.")] = "",
) -> None:
    """Move mouse cursor to (x, y)."""
    _run_action(vqa_hover, session, x=x, y=y, settle_ms=settle_ms, note=note)


@vision_qa_app.command("reload")
def cmd_reload(
    session: SessionOpt,
    settle_ms: Annotated[int, typer.Option("--settle-ms", help="Post-reload settle time (ms).")] = (
        1200
    ),
    note: Annotated[str, typer.Option("--note", help="Short description of reload.")] = "",
) -> None:
    """Reload the active browser page."""
    _run_action(vqa_reload, session, settle_ms=settle_ms, note=note)


@vision_qa_app.command("back")
def cmd_back(
    session: SessionOpt,
    settle_ms: Annotated[int, typer.Option("--settle-ms", help="Post-back settle time (ms).")] = (
        1000
    ),
    note: Annotated[str, typer.Option("--note", help="Short description of navigation back.")] = "",
) -> None:
    """Navigate back in browser history."""
    _run_action(vqa_back, session, settle_ms=settle_ms, note=note)


@vision_qa_app.command("wait-change")
def cmd_wait_change(
    session: SessionOpt,
    poll: Annotated[float, typer.Option("--poll", help="Polling interval in seconds.")] = 5.0,
    max_wait: Annotated[float, typer.Option("--max-wait", help="Maximum wait in seconds.")] = 90.0,
    settle: Annotated[
        float, typer.Option("--settle", help="Post-change settle interval in seconds.")
    ] = 3.0,
    threshold: Annotated[
        float, typer.Option("--threshold", help="Changed-pixel ratio threshold.")
    ] = 0.004,
    note: Annotated[str, typer.Option("--note", help="Short description of awaited change.")] = "",
) -> None:
    """Wait until viewport pixels change beyond threshold."""
    _run_action(
        vqa_wait_change,
        session,
        poll_s=poll,
        max_wait_s=max_wait,
        settle_s=settle,
        threshold=threshold,
        note=note,
    )


@vision_qa_app.command("finding")
def cmd_finding(
    session: SessionOpt,
    severity: Annotated[
        Literal["P0", "P1", "P2"],
        typer.Option("--severity", help="Visual finding severity."),
    ],
    title: Annotated[str, typer.Option("--title", help="Short defect title.")],
    detail: Annotated[str, typer.Option("--detail", help="Detailed defect observation.")],
) -> None:
    """Record a visual defect finding without closing the session."""
    _run_action(vqa_record_finding, session, severity=severity, title=title, detail=detail)


@vision_qa_app.command("record-finding", hidden=True)
def cmd_record_finding_alias(
    session: SessionOpt,
    severity: Annotated[
        Literal["P0", "P1", "P2"],
        typer.Option("--severity", help="Visual finding severity."),
    ],
    title: Annotated[str, typer.Option("--title", help="Short defect title.")],
    detail: Annotated[str, typer.Option("--detail", help="Detailed defect observation.")],
) -> None:
    """Alias for ``finding`` preserving eval CLI muscle memory."""
    _run_action(vqa_record_finding, session, severity=severity, title=title, detail=detail)


@vision_qa_app.command("finish")
def cmd_finish(
    session: SessionOpt,
    status: Annotated[
        Literal["PASS", "FAIL", "STALLED"],
        typer.Option("--status", help="Final journey verdict status."),
    ] = "PASS",
    summary: Annotated[str, typer.Option("--summary", help="Concise verdict summary.")] = "",
) -> None:
    """Close browser, flush sidecar forensics & video, and render report.md."""
    _run_action(vqa_finish, session, status=status, summary=summary)

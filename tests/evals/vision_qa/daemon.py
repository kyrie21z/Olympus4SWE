"""Persistent Playwright black-box Vision QA daemon.

Exposes only human-perspective pixel actions over a local Unix socket and keeps
DOM/HTML/console/network data strictly off the Actor plane.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import signal
import socket
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from tests.evals.vision_qa.compositor import VisualCompositor
from tests.evals.vision_qa.report import render_report_markdown
from tests.evals.vision_qa.schemas import (
    FindingRecord,
    FinishSummary,
    ForensicEvent,
    SessionConfig,
    StepRecord,
    append_jsonl,
)

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, ConsoleMessage, Page, Response


def socket_path_for_session(session_dir: Path) -> Path:
    """Return a short Linux-safe AF_UNIX socket path derived from session_dir."""
    digest = hashlib.sha1(str(session_dir.resolve()).encode("utf-8")).hexdigest()[:12]
    return Path(f"/tmp/o4s-vqa-{digest}.sock")


class VisionQASession:
    """Single-threaded Playwright black-box session controller."""

    def __init__(self, config: SessionConfig) -> None:
        self.config = config
        self.session_dir = Path(config.out_dir).resolve()
        self.steps_dir = self.session_dir / "steps"
        self.video_tmp_dir = self.session_dir / "_video_tmp"
        self.trace_path = self.session_dir / "trace.jsonl"
        self.findings_path = self.session_dir / "findings.jsonl"
        self.forensics_path = self.session_dir / "sidecar_forensics.json"
        self.report_path = self.session_dir / "report.md"

        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.steps_dir.mkdir(parents=True, exist_ok=True)
        self.video_tmp_dir.mkdir(parents=True, exist_ok=True)
        (self.session_dir / "config.json").write_text(
            config.model_dump_json(indent=2),
            encoding="utf-8",
        )

        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser: Browser = self._pw.chromium.launch(headless=not config.headed)
        self._compositor = VisualCompositor(
            self._browser,
            width=config.width,
            height=config.height,
        )
        self._context: BrowserContext = self._browser.new_context(
            viewport={"width": config.width, "height": config.height},
            device_scale_factor=1,
            record_video_dir=str(self.video_tmp_dir),
            record_video_size={"width": config.width, "height": config.height},
        )
        self._pages: list[Page] = []
        self._step = 0
        self._last_raw_bytes: bytes | None = None
        self._last_raw_path: Path | None = None
        self._last_act_path: Path | None = None
        self._steps: list[StepRecord] = []
        self._findings: list[FindingRecord] = []
        self._forensics: list[ForensicEvent] = []
        self._closed = False

        self._page: Page = self._context.new_page()
        self._attach_page_listeners(self._page)
        self._pages.append(self._page)
        self._context.on("page", self._on_new_page)

        self._page.goto(config.url, wait_until="domcontentloaded", timeout=30_000)
        with contextlib.suppress(Exception):
            self._page.wait_for_load_state("networkidle", timeout=5_000)
        self._page.wait_for_timeout(1_000)
        self._capture_step(action="open", params={"url": config.url}, note="初始页面加载")

    def _attach_page_listeners(self, page: Page) -> None:
        def on_console(msg: ConsoleMessage) -> None:
            if msg.type not in ("error", "warning"):
                return
            kind: Literal["console_error", "console_warning"] = (
                "console_error" if msg.type == "error" else "console_warning"
            )
            self._forensics.append(
                ForensicEvent(
                    step=self._step,
                    kind=kind,
                    summary=msg.text[:300],
                    detail={"type": msg.type, "location": str(msg.location)},
                )
            )

        def on_pageerror(err: Any) -> None:
            self._forensics.append(
                ForensicEvent(
                    step=self._step,
                    kind="pageerror",
                    summary=str(err)[:300],
                )
            )

        def on_response(resp: Response) -> None:
            if resp.status < 400:
                return
            body_preview = ""
            try:
                ctype = (resp.headers.get("content-type") or "").lower()
                if "json" in ctype or "text" in ctype:
                    body_preview = resp.text()[:300]
            except Exception:
                body_preview = ""
            self._forensics.append(
                ForensicEvent(
                    step=self._step,
                    kind="http_error",
                    summary=f"{resp.request.method} {resp.status} {resp.url}",
                    detail={
                        "method": resp.request.method,
                        "status": resp.status,
                        "url": resp.url,
                        "body_preview": body_preview,
                    },
                )
            )

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("response", on_response)

    def _on_new_page(self, new_page: Page) -> None:
        self._attach_page_listeners(new_page)
        self._pages.append(new_page)
        self._page = new_page
        with contextlib.suppress(Exception):
            new_page.wait_for_load_state("domcontentloaded", timeout=10_000)
        self._forensics.append(
            ForensicEvent(
                step=self._step,
                kind="tab_opened",
                summary=f"Switched focus to newly opened tab ({new_page.url})",
                detail={"url": new_page.url},
            )
        )

    def _active_page(self) -> Page:
        if self._page.is_closed():
            for p in reversed(self._pages):
                if not p.is_closed():
                    self._page = p
                    break
        return self._page

    def _capture_step(
        self,
        *,
        action: str,
        params: dict[str, Any],
        note: str,
        act_bytes: bytes | None = None,
        waited_s: float = 0.0,
    ) -> dict[str, Any]:
        step_idx = self._step
        raw_bytes = self._active_page().screenshot(type="png")
        diff_ratio = (
            self._compositor.diff_ratio(self._last_raw_bytes, raw_bytes)
            if self._last_raw_bytes is not None
            else 1.0
        )
        actor_bytes = self._compositor.render_actor_grid(raw_bytes)

        raw_path = self.steps_dir / f"{step_idx:03d}_raw.png"
        actor_path = self.steps_dir / f"{step_idx:03d}_actor.png"
        raw_path.write_bytes(raw_bytes)
        actor_path.write_bytes(actor_bytes)

        act_path: Path | None = None
        if act_bytes is not None:
            act_path = self.steps_dir / f"{step_idx:03d}_act.png"
            act_path.write_bytes(act_bytes)

        record = StepRecord(
            step=step_idx,
            action=action,
            params=params,
            note=note,
            raw_image=str(raw_path),
            actor_image=str(actor_path),
            act_image=str(act_path) if act_path else None,
            diff_ratio=round(diff_ratio, 6),
            waited_s=round(waited_s, 2),
        )
        self._steps.append(record)
        append_jsonl(self.trace_path, record)

        self._last_raw_bytes = raw_bytes
        self._last_raw_path = raw_path
        self._last_act_path = act_path
        self._step += 1

        # Strictly visual-only response (zero DOM/HTML/console/HTTP leakage).
        resp: dict[str, Any] = {
            "ok": True,
            "step": step_idx,
            "actor_image": str(actor_path),
            "viewport": {"width": self.config.width, "height": self.config.height},
            "diff_ratio": round(diff_ratio, 6),
        }
        if act_path is not None:
            resp["act_image"] = str(act_path)
        if waited_s > 0:
            resp["waited_s"] = round(waited_s, 2)
        return resp

    def handle(self, req: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Handle one RPC command. Returns ``(response, should_stop_daemon)``."""
        cmd = str(req.get("cmd") or "").strip()
        if cmd == "ping":
            return {
                "ok": True,
                "step": max(0, self._step - 1),
                "actor_image": str(self.steps_dir / f"{max(0, self._step - 1):03d}_actor.png"),
                "viewport": {"width": self.config.width, "height": self.config.height},
            }, False

        if cmd == "snap":
            return self._capture_step(
                action="snap",
                params={},
                note=str(req.get("note") or ""),
            ), False

        if cmd == "click":
            x = float(req["x"])
            y = float(req["y"])
            button = str(req.get("button") or "left")
            double = bool(req.get("double", False))
            settle_ms = int(req.get("settle_ms", 800))
            note = str(req.get("note") or "")
            pre_raw = self._active_page().screenshot(type="png")
            label = f"{'dblclick' if double else 'click'}({int(round(x))}, {int(round(y))})"
            act_bytes = self._compositor.render_action_annotation(
                pre_raw,
                step=self._step,
                action_label=label,
                note=note,
                x=x,
                y=y,
            )
            page = self._active_page()
            page.mouse.move(x, y, steps=8)
            if double:
                page.mouse.dblclick(x, y, button=button)  # type: ignore[arg-type]
            else:
                page.mouse.click(x, y, button=button)  # type: ignore[arg-type]
            self._active_page().wait_for_timeout(settle_ms)
            return self._capture_step(
                action="dblclick" if double else "click",
                params={"x": int(round(x)), "y": int(round(y)), "button": button},
                note=note,
                act_bytes=act_bytes,
            ), False

        if cmd == "type":
            text = str(req["text"])
            clear = bool(req.get("clear", False))
            enter = bool(req.get("enter", False))
            settle_ms = int(req.get("settle_ms", 600))
            note = str(req.get("note") or "")
            pre_raw = self._active_page().screenshot(type="png")
            preview_txt = text if len(text) <= 28 else text[:25] + "..."
            act_bytes = self._compositor.render_action_annotation(
                pre_raw,
                step=self._step,
                action_label=f'type("{preview_txt}")',
                note=note,
            )
            page = self._active_page()
            if clear:
                page.keyboard.press("Control+a")
                page.keyboard.press("Backspace")
            if text.isascii():
                page.keyboard.type(text, delay=12)
            else:
                page.keyboard.insert_text(text)
            if enter:
                page.keyboard.press("Enter")
            self._active_page().wait_for_timeout(settle_ms)
            return self._capture_step(
                action="type",
                params={"text": preview_txt, "clear": clear, "enter": enter},
                note=note,
                act_bytes=act_bytes,
            ), False

        if cmd == "press":
            key = str(req["key"])
            settle_ms = int(req.get("settle_ms", 500))
            note = str(req.get("note") or "")
            pre_raw = self._active_page().screenshot(type="png")
            act_bytes = self._compositor.render_action_annotation(
                pre_raw,
                step=self._step,
                action_label=f"press({key})",
                note=note,
            )
            self._active_page().keyboard.press(key)
            self._active_page().wait_for_timeout(settle_ms)
            return self._capture_step(
                action="press",
                params={"key": key},
                note=note,
                act_bytes=act_bytes,
            ), False

        if cmd == "scroll":
            dy = float(req.get("dy", 0))
            dx = float(req.get("dx", 0))
            x = float(req["x"]) if req.get("x") is not None else self.config.width / 2
            y = float(req["y"]) if req.get("y") is not None else self.config.height / 2
            settle_ms = int(req.get("settle_ms", 500))
            note = str(req.get("note") or "")
            pre_raw = self._active_page().screenshot(type="png")
            act_bytes = self._compositor.render_action_annotation(
                pre_raw,
                step=self._step,
                action_label=f"scroll(dy={int(round(dy))}, dx={int(round(dx))})",
                note=note,
                x=x,
                y=y,
            )
            page = self._active_page()
            page.mouse.move(x, y)
            page.mouse.wheel(dx, dy)
            self._active_page().wait_for_timeout(settle_ms)
            return self._capture_step(
                action="scroll",
                params={
                    "dx": int(round(dx)),
                    "dy": int(round(dy)),
                    "x": int(round(x)),
                    "y": int(round(y)),
                },
                note=note,
                act_bytes=act_bytes,
            ), False

        if cmd == "hover":
            x = float(req["x"])
            y = float(req["y"])
            settle_ms = int(req.get("settle_ms", 400))
            note = str(req.get("note") or "")
            pre_raw = self._active_page().screenshot(type="png")
            act_bytes = self._compositor.render_action_annotation(
                pre_raw,
                step=self._step,
                action_label=f"hover({int(round(x))}, {int(round(y))})",
                note=note,
                x=x,
                y=y,
            )
            page = self._active_page()
            page.mouse.move(x, y, steps=6)
            page.wait_for_timeout(settle_ms)
            return self._capture_step(
                action="hover",
                params={"x": int(round(x)), "y": int(round(y))},
                note=note,
                act_bytes=act_bytes,
            ), False

        if cmd == "reload":
            settle_ms = int(req.get("settle_ms", 1200))
            note = str(req.get("note") or "刷新页面")
            self._active_page().reload(wait_until="domcontentloaded", timeout=20_000)
            self._active_page().wait_for_timeout(settle_ms)
            return self._capture_step(action="reload", params={}, note=note), False

        if cmd == "back":
            settle_ms = int(req.get("settle_ms", 1000))
            note = str(req.get("note") or "浏览器返回")
            self._active_page().go_back(wait_until="domcontentloaded", timeout=15_000)
            self._active_page().wait_for_timeout(settle_ms)
            return self._capture_step(action="back", params={}, note=note), False

        if cmd == "wait_change":
            return self._handle_wait_change(req), False

        if cmd == "record_finding":
            finding_id = f"DEF-{len(self._findings) + 1:03d}"
            finding = FindingRecord(
                finding_id=finding_id,
                step=max(0, self._step - 1),
                severity=req["severity"],
                title=str(req["title"]),
                detail=str(req["detail"]),
                evidence_raw=str(self._last_raw_path) if self._last_raw_path else None,
                evidence_annotated=str(self._last_act_path) if self._last_act_path else None,
            )
            self._findings.append(finding)
            append_jsonl(self.findings_path, finding)
            return {
                "ok": True,
                "finding_id": finding_id,
                "step": finding.step,
            }, False

        if cmd == "finish":
            summary = self.close_and_report(
                status=req.get("status", "PASS"),
                summary=str(req.get("summary") or ""),
            )
            return {"ok": True, **summary.model_dump()}, True

        return {"ok": False, "error": f"Unknown command: {cmd}"}, False

    def _handle_wait_change(self, req: dict[str, Any]) -> dict[str, Any]:
        poll_s = max(0.2, float(req.get("poll_s", 5.0)))
        max_wait_s = max(0.5, float(req.get("max_wait_s", 90.0)))
        settle_s = max(0.2, float(req.get("settle_s", 3.0)))
        threshold = max(0.0005, float(req.get("threshold", 0.004)))
        note = str(req.get("note") or "")

        baseline = self._last_raw_bytes or self._active_page().screenshot(type="png")
        start_t = time.monotonic()
        changed = False
        timed_out = False
        last_poll_frame = baseline

        while True:
            elapsed = time.monotonic() - start_t
            if elapsed >= max_wait_s:
                timed_out = True
                break
            sleep_ms = int(min(poll_s, max_wait_s - elapsed) * 1000)
            self._active_page().wait_for_timeout(max(50, sleep_ms))
            curr = self._active_page().screenshot(type="png")
            ratio = self._compositor.diff_ratio(baseline, curr)
            if ratio >= threshold:
                changed = True
                last_poll_frame = curr
                # Wait briefly for transition/rendering to settle
                settle_deadline = min(start_t + max_wait_s, time.monotonic() + settle_s * 2)
                while time.monotonic() < settle_deadline:
                    self._active_page().wait_for_timeout(int(min(settle_s, 1.5) * 1000))
                    settled = self._active_page().screenshot(type="png")
                    delta = self._compositor.diff_ratio(last_poll_frame, settled)
                    last_poll_frame = settled
                    if delta < threshold / 2:
                        break
                break

        waited_s = time.monotonic() - start_t
        resp = self._capture_step(
            action="wait_change",
            params={"poll_s": poll_s, "max_wait_s": max_wait_s, "threshold": threshold},
            note=note,
            waited_s=waited_s,
        )
        resp["changed"] = changed
        resp["timed_out"] = timed_out
        return resp

    def close_and_report(
        self,
        *,
        status: Any = "PASS",
        summary: str = "",
    ) -> FinishSummary:
        if self._closed:
            return FinishSummary(
                journey_id=self.config.journey_id,
                url=self.config.url,
                status=status,
                summary=summary,
                started_at=self.config.started_at,
                total_steps=len(self._steps),
                findings_count=len(self._findings),
                forensic_errors_count=len(self._forensics),
                video_path=str(self.session_dir / "video.webm")
                if (self.session_dir / "video.webm").exists()
                else None,
                report_path=str(self.report_path),
                forensics_path=str(self.forensics_path),
            )
        self._closed = True

        # Close pages and context first so Playwright flushes video.webm.
        primary_video_path: Path | None = None
        try:
            for p in list(self._pages):
                if not p.is_closed():
                    p.close()
        finally:
            self._context.close()
            self._compositor.close()
            self._browser.close()
            self._pw.stop()

        webm_files = sorted(
            self.video_tmp_dir.glob("*.webm"),
            key=lambda p: p.stat().st_size,
            reverse=True,
        )
        final_video: Path | None = None
        if webm_files:
            primary_video_path = self.session_dir / "video.webm"
            shutil.move(str(webm_files[0]), str(primary_video_path))
            final_video = primary_video_path
            for idx, extra in enumerate(webm_files[1:], start=2):
                shutil.move(str(extra), str(self.session_dir / f"video_tab{idx}.webm"))
        shutil.rmtree(self.video_tmp_dir, ignore_errors=True)

        self.forensics_path.write_text(
            json.dumps([ev.model_dump() for ev in self._forensics], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        finish = FinishSummary(
            journey_id=self.config.journey_id,
            url=self.config.url,
            status=status,
            summary=summary or f"Session completed with status {status}.",
            started_at=self.config.started_at,
            total_steps=len(self._steps),
            findings_count=len(self._findings),
            forensic_errors_count=len(self._forensics),
            video_path=str(final_video) if final_video else None,
            report_path=str(self.report_path),
            forensics_path=str(self.forensics_path),
        )
        (self.session_dir / "summary.json").write_text(
            finish.model_dump_json(indent=2),
            encoding="utf-8",
        )
        report_md = render_report_markdown(
            session_dir=self.session_dir,
            config=self.config,
            finish=finish,
            steps=self._steps,
            findings=self._findings,
            forensics=self._forensics,
        )
        self.report_path.write_text(report_md, encoding="utf-8")
        return finish


def run_daemon(config: SessionConfig) -> None:
    """Launch the black-box Playwright daemon and serve requests over AF_UNIX."""
    session_dir = Path(config.out_dir).resolve()
    sock_path = socket_path_for_session(session_dir)
    if sock_path.exists():
        sock_path.unlink()

    session = VisionQASession(config)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    server.listen(4)
    server.settimeout(1.0)

    runtime_info = {
        "pid": os.getpid(),
        "socket_path": str(sock_path),
        "session_dir": str(session_dir),
    }
    (session_dir / "session_runtime.json").write_text(
        json.dumps(runtime_info, indent=2),
        encoding="utf-8",
    )

    stop_requested = False

    def _handle_sig(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    try:
        while not stop_requested:
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            with conn:
                conn.settimeout(180.0)
                buf = bytearray()
                while True:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if b"\n" in chunk:
                        break
                raw_line = bytes(buf).split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
                if not raw_line:
                    continue
                try:
                    req = json.loads(raw_line)
                    resp, should_stop = session.handle(req)
                except Exception as exc:
                    resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                    should_stop = False
                conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                if should_stop:
                    break
    finally:
        if not session._closed:
            session.close_and_report(status="STALLED", summary="Daemon terminated before finish.")
        server.close()
        if sock_path.exists():
            sock_path.unlink()


def main(argv: list[str] | None = None) -> int:
    """Entrypoint invoked by ``cli.py start`` as a detached background process."""
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        sys.stderr.write("Usage: python -m tests.evals.vision_qa.daemon <config.json>\n")
        return 2
    config_path = Path(args[0])
    config = SessionConfig.model_validate_json(config_path.read_text(encoding="utf-8"))
    run_daemon(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Persistent Playwright black-box Vision QA daemon.

Exposes only human-perspective pixel actions over a local AF_UNIX socket and
keeps DOM/HTML/console/network data strictly off the Actor plane while writing
read-only sidecar forensics to disk for deterministic Argus adjudication.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import shutil
import signal
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Literal

from olympus.harness.vision_qa.compositor import VisualCompositor
from olympus.harness.vision_qa.report import render_report_markdown
from olympus.harness.vision_qa.schemas import (
    FindingRecord,
    FinishSummary,
    ForensicEvent,
    RuntimeAvailability,
    SessionConfig,
    StepRecord,
    append_jsonl,
)

_MAX_UNIX_SOCKET_BYTES = 104
_TRUTHY_ENV = {"1", "true", "yes", "on"}
_FALSY_ENV = {"0", "false", "no", "off"}


class VisionQAUnavailableError(RuntimeError):
    """Raised when Playwright or its Chromium binary is unavailable on the host."""

    def __init__(self, reason: str, *, error_code: str = "playwright_unavailable") -> None:
        super().__init__(reason)
        self.reason = reason
        self.error_code = error_code


def detect_restricted_sandbox() -> bool:
    """Return True when running inside bwrap, a container, or a restricted Linux user-ns."""
    if os.name != "posix":
        return False
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return True
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return True
    if os.environ.get("OLYMPUS_SANDBOX") == "1" or any(
        k.lower() == "container" and v for k, v in os.environ.items()
    ):
        return True

    status_path = Path("/proc/self/status")
    if status_path.is_file():
        with contextlib.suppress(OSError):
            for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("NoNewPrivs:") and line.split(":", 1)[1].strip() == "1":
                    return True

    uid_map_path = Path("/proc/self/uid_map")
    if uid_map_path.is_file():
        with contextlib.suppress(OSError):
            lines = [
                ln.strip()
                for ln in uid_map_path.read_text(encoding="utf-8", errors="ignore").splitlines()
                if ln.strip()
            ]
            if lines:
                parts = lines[0].split()
                if len(parts) >= 3:
                    with contextlib.suppress(ValueError):
                        mapped_len = int(parts[2])
                        if mapped_len < 4294967295:
                            return True

    cgroup_path = Path("/proc/1/cgroup")
    if cgroup_path.is_file():
        with contextlib.suppress(OSError):
            cg = cgroup_path.read_text(encoding="utf-8", errors="ignore").lower()
            if any(tok in cg for tok in ("docker", "lxc", "kubepods", "containerd")):
                return True

    return False


def build_chromium_launch_args(*, no_sandbox: bool | None = None) -> list[str]:
    """Resolve deterministic Chromium launch flags for host or bwrap/container sandboxes."""
    use_no_sandbox: bool
    if no_sandbox is not None:
        use_no_sandbox = no_sandbox
    else:
        env_raw = os.environ.get("VISION_QA_NO_SANDBOX", "").strip().lower()
        if env_raw in _TRUTHY_ENV:
            use_no_sandbox = True
        elif env_raw in _FALSY_ENV:
            use_no_sandbox = False
        else:
            use_no_sandbox = detect_restricted_sandbox()

    if use_no_sandbox:
        return ["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"]
    return []


def _resolve_chromium_executable(pw_exec_path: str, *, headed: bool = False) -> Path | None:
    """Resolve an installed Chromium or headless-shell binary from Playwright's expected path."""
    if not pw_exec_path:
        return None
    full_path = Path(pw_exec_path)
    if full_path.is_file():
        return full_path
    if headed:
        return None

    # Playwright headless mode runs chromium_headless_shell-<rev> even when the full
    # headed chromium-<rev> bundle was omitted (e.g. `playwright install --only-shell`).
    for ancestor in full_path.parents:
        if ancestor.name.startswith("chromium-"):
            rev = ancestor.name.removeprefix("chromium-")
            shell_dir = ancestor.parent / f"chromium_headless_shell-{rev}"
            if shell_dir.is_dir():
                for rel in (
                    "chrome-headless-shell-linux64/chrome-headless-shell",
                    "chrome-linux/headless_shell",
                    "chrome-headless-shell-mac-arm64/chrome-headless-shell",
                    "chrome-headless-shell-mac-x64/chrome-headless-shell",
                    "chrome-headless-shell-win64/chrome-headless-shell.exe",
                ):
                    cand = shell_dir / rel
                    if cand.is_file():
                        return cand
                for cand in shell_dir.rglob("chrome-headless-shell*"):
                    if cand.is_file() and os.access(cand, os.X_OK):
                        return cand
            break
    return None


def probe_playwright_chromium(
    *,
    no_sandbox: bool | None = None,
    headed: bool = False,
) -> RuntimeAvailability:
    """Check whether Playwright and its Chromium binary are installed and runnable."""
    in_sandbox = detect_restricted_sandbox()
    launch_args = build_chromium_launch_args(no_sandbox=no_sandbox)
    try:
        pw_sync_api = importlib.import_module("playwright.sync_api")
    except Exception as exc:
        return RuntimeAvailability(
            available=False,
            playwright_installed=False,
            in_restricted_sandbox=in_sandbox,
            launch_args=launch_args,
            reason=(
                "Playwright Python package is not installed in this environment "
                f"({type(exc).__name__}: {exc}). Install the 'browser' dependency group "
                "or mark visual verification items as 'unverified'."
            ),
        )

    sync_playwright = getattr(pw_sync_api, "sync_playwright", None)
    if sync_playwright is None:
        return RuntimeAvailability(
            available=False,
            playwright_installed=False,
            in_restricted_sandbox=in_sandbox,
            launch_args=launch_args,
            reason="playwright.sync_api does not expose sync_playwright.",
        )

    try:
        with sync_playwright() as pw:
            exec_path = str(pw.chromium.executable_path or "")
    except Exception as exc:
        return RuntimeAvailability(
            available=False,
            playwright_installed=True,
            in_restricted_sandbox=in_sandbox,
            launch_args=launch_args,
            reason=(
                f"Failed to initialize Playwright runtime ({type(exc).__name__}: {exc}). "
                "Mark visual verification items as 'unverified'."
            ),
        )

    resolved_exec = _resolve_chromium_executable(exec_path, headed=headed)
    if resolved_exec is None:
        return RuntimeAvailability(
            available=False,
            playwright_installed=True,
            chromium_executable=exec_path or None,
            in_restricted_sandbox=in_sandbox,
            launch_args=launch_args,
            reason=(
                f"Playwright Chromium executable not found at {exec_path or '<unset>'}. "
                "Install Chromium with `uv run playwright install chromium` or mark visual "
                "verification items as 'unverified'."
            ),
        )

    return RuntimeAvailability(
        available=True,
        playwright_installed=True,
        chromium_executable=str(resolved_exec),
        in_restricted_sandbox=in_sandbox,
        launch_args=launch_args,
        reason=None,
    )


def _is_writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        return path.is_dir() and os.access(path, os.W_OK | os.X_OK)
    except OSError:
        return False


def socket_path_for_session(session_dir: Path) -> Path:
    """Return a short Linux-safe (<108B) writable AF_UNIX socket path for ``session_dir``."""
    resolved = session_dir.resolve()
    digest = hashlib.sha1(str(resolved).encode("utf-8")).hexdigest()[:12]
    sock_name = f"o4s-vqa-{digest}.sock"

    candidates: list[Path] = []
    override = os.environ.get("VISION_QA_SOCKET_DIR", "").strip()
    if override:
        candidates.append(Path(override).expanduser())
    candidates.append(Path("/tmp"))
    tmp_dir = Path(tempfile.gettempdir())
    if tmp_dir != Path("/tmp"):
        candidates.append(tmp_dir)
    candidates.append(resolved)

    for base in candidates:
        candidate = base / sock_name
        if len(str(candidate).encode("utf-8")) <= _MAX_UNIX_SOCKET_BYTES and _is_writable_dir(
            base
        ):
            return candidate

    return Path(f"/tmp/{sock_name}")


def _import_sync_playwright() -> Any:
    try:
        pw_sync_api = importlib.import_module("playwright.sync_api")
    except Exception as exc:
        raise VisionQAUnavailableError(
            f"Playwright Python package is unavailable ({type(exc).__name__}: {exc})."
        ) from exc
    sync_playwright = getattr(pw_sync_api, "sync_playwright", None)
    if sync_playwright is None:
        raise VisionQAUnavailableError("playwright.sync_api does not expose sync_playwright.")
    return sync_playwright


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

        sync_playwright = _import_sync_playwright()
        self._pw: Any = None
        self._browser: Any = None
        self._compositor: VisualCompositor | None = None
        self._context: Any = None
        self._pages: list[Any] = []
        self._step = 0
        self._last_raw_bytes: bytes | None = None
        self._last_raw_path: Path | None = None
        self._last_act_path: Path | None = None
        self._steps: list[StepRecord] = []
        self._findings: list[FindingRecord] = []
        self._forensics: list[ForensicEvent] = []
        self._closed = False
        self._launch_args = build_chromium_launch_args(no_sandbox=config.no_sandbox)
        # Persist initial empty forensics file immediately so sidecar state is on disk
        # even if the external verifier never calls `finish`.
        self._flush_forensics_atomic()

        try:
            try:
                self._pw = sync_playwright().start()
            except Exception as exc:
                raise VisionQAUnavailableError(
                    f"Failed to start Playwright runtime ({type(exc).__name__}: {exc}). "
                    "Mark visual verification items as 'unverified'."
                ) from exc

            exec_path = str(self._pw.chromium.executable_path or "")
            if _resolve_chromium_executable(exec_path, headed=config.headed) is None:
                raise VisionQAUnavailableError(
                    f"Playwright Chromium executable not found at {exec_path or '<unset>'}. "
                    "Install Chromium or mark visual verification items as 'unverified'."
                )

            try:
                self._browser = self._pw.chromium.launch(
                    headless=not config.headed,
                    args=self._launch_args,
                )
            except Exception as exc:
                raise VisionQAUnavailableError(
                    f"Playwright Chromium failed to launch ({type(exc).__name__}: {exc}). "
                    "Check host shared libraries/browser installation or mark visual "
                    "verification items as 'unverified'."
                ) from exc

            self._compositor = VisualCompositor(
                self._browser,
                width=config.width,
                height=config.height,
            )
            self._context = self._browser.new_context(
                viewport={"width": config.width, "height": config.height},
                device_scale_factor=1,
                record_video_dir=str(self.video_tmp_dir),
                record_video_size={"width": config.width, "height": config.height},
            )
            self._page: Any = self._context.new_page()
            self._attach_page_listeners(self._page)
            self._pages.append(self._page)
            self._context.on("page", self._on_new_page)

            self._page.goto(config.url, wait_until="domcontentloaded", timeout=30_000)
            with contextlib.suppress(Exception):
                self._page.wait_for_load_state("networkidle", timeout=5_000)
            self._page.wait_for_timeout(1_000)
            self._capture_step(action="open", params={"url": config.url}, note="初始页面加载")
        except Exception:
            self._teardown_browser_resources()
            raise

    def _teardown_browser_resources(self) -> None:
        """Deterministically close pages, contexts, browser, and Playwright driver."""
        for p in list(self._pages):
            with contextlib.suppress(Exception):
                if not p.is_closed():
                    p.close()
        if self._context is not None:
            with contextlib.suppress(Exception):
                self._context.close()
            self._context = None
        if self._compositor is not None:
            self._compositor.close()
            self._compositor = None
        if self._browser is not None:
            with contextlib.suppress(Exception):
                self._browser.close()
            self._browser = None
        if self._pw is not None:
            with contextlib.suppress(Exception):
                self._pw.stop()
            self._pw = None

    def _flush_forensics_atomic(self) -> None:
        """Atomically persist the current sidecar forensics list to disk."""
        payload = json.dumps(
            [ev.model_dump() for ev in self._forensics],
            ensure_ascii=False,
            indent=2,
        )
        tmp_path = self.session_dir / f".sidecar_forensics.{os.getpid()}.tmp"
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.forensics_path)

    def _record_forensic_event(self, event: ForensicEvent) -> None:
        """Append one Observer-plane event and flush atomically to disk."""
        self._forensics.append(event)
        with contextlib.suppress(OSError):
            self._flush_forensics_atomic()

    def _attach_page_listeners(self, page: Any) -> None:
        def on_console(msg: Any) -> None:
            msg_type = getattr(msg, "type", "")
            if msg_type not in ("error", "warning"):
                return
            kind: Literal["console_error", "console_warning"] = (
                "console_error" if msg_type == "error" else "console_warning"
            )
            text = str(getattr(msg, "text", ""))
            location = str(getattr(msg, "location", ""))
            self._record_forensic_event(
                ForensicEvent(
                    step=self._step,
                    kind=kind,
                    summary=text[:300],
                    detail={"type": msg_type, "location": location},
                )
            )

        def on_pageerror(err: Any) -> None:
            self._record_forensic_event(
                ForensicEvent(
                    step=self._step,
                    kind="pageerror",
                    summary=str(err)[:300],
                )
            )

        def on_response(resp: Any) -> None:
            status = int(getattr(resp, "status", 0))
            if status < 400:
                return
            body_preview = ""
            try:
                headers = getattr(resp, "headers", {}) or {}
                ctype = str(headers.get("content-type") or "").lower()
                if "json" in ctype or "text" in ctype:
                    body_preview = str(resp.text())[:300]
            except Exception:
                body_preview = ""
            req_obj = getattr(resp, "request", None)
            method = str(getattr(req_obj, "method", "GET"))
            url = str(getattr(resp, "url", ""))
            self._record_forensic_event(
                ForensicEvent(
                    step=self._step,
                    kind="http_error",
                    summary=f"{method} {status} {url}",
                    detail={
                        "method": method,
                        "status": status,
                        "url": url,
                        "body_preview": body_preview,
                    },
                )
            )

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("response", on_response)

    def _on_new_page(self, new_page: Any) -> None:
        self._attach_page_listeners(new_page)
        self._pages.append(new_page)
        self._page = new_page
        with contextlib.suppress(Exception):
            new_page.wait_for_load_state("domcontentloaded", timeout=10_000)
        self._record_forensic_event(
            ForensicEvent(
                step=self._step,
                kind="tab_opened",
                summary=f"Switched focus to newly opened tab ({new_page.url})",
                detail={"url": str(new_page.url)},
            )
        )

    def _active_page(self) -> Any:
        if self._page.is_closed():
            for p in reversed(self._pages):
                if not p.is_closed():
                    self._page = p
                    break
        return self._page

    def _require_compositor(self) -> VisualCompositor:
        assert self._compositor is not None
        return self._compositor

    def _capture_step(
        self,
        *,
        action: str,
        params: dict[str, Any],
        note: str,
        act_bytes: bytes | None = None,
        waited_s: float = 0.0,
    ) -> dict[str, Any]:
        compositor = self._require_compositor()
        step_idx = self._step
        raw_bytes = bytes(self._active_page().screenshot(type="png"))
        diff_ratio = (
            compositor.diff_ratio(self._last_raw_bytes, raw_bytes)
            if self._last_raw_bytes is not None
            else 1.0
        )
        actor_bytes = compositor.render_actor_grid(raw_bytes)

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
        last_step = max(0, self._step - 1)
        last_actor = str(self.steps_dir / f"{last_step:03d}_actor.png")

        if cmd == "ping":
            return {
                "ok": True,
                "step": last_step,
                "actor_image": last_actor,
                "viewport": {"width": self.config.width, "height": self.config.height},
            }, False

        if cmd == "status":
            return {
                "ok": True,
                "running": not self._closed,
                "pid": os.getpid(),
                "session_dir": str(self.session_dir),
                "journey_id": self.config.journey_id,
                "url": self.config.url,
                "step": last_step,
                "total_steps": len(self._steps),
                "findings_count": len(self._findings),
                "actor_image": last_actor,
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
            pre_raw = bytes(self._active_page().screenshot(type="png"))
            label = f"{'dblclick' if double else 'click'}({int(round(x))}, {int(round(y))})"
            act_bytes = self._require_compositor().render_action_annotation(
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
                page.mouse.dblclick(x, y, button=button)
            else:
                page.mouse.click(x, y, button=button)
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
            pre_raw = bytes(self._active_page().screenshot(type="png"))
            preview_txt = text if len(text) <= 28 else text[:25] + "..."
            act_bytes = self._require_compositor().render_action_annotation(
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
            pre_raw = bytes(self._active_page().screenshot(type="png"))
            act_bytes = self._require_compositor().render_action_annotation(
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
            pre_raw = bytes(self._active_page().screenshot(type="png"))
            act_bytes = self._require_compositor().render_action_annotation(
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
            pre_raw = bytes(self._active_page().screenshot(type="png"))
            act_bytes = self._require_compositor().render_action_annotation(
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
                step=last_step,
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
        compositor = self._require_compositor()
        poll_s = max(0.2, float(req.get("poll_s", 5.0)))
        max_wait_s = max(0.5, float(req.get("max_wait_s", 90.0)))
        settle_s = max(0.2, float(req.get("settle_s", 3.0)))
        threshold = max(0.0005, float(req.get("threshold", 0.004)))
        note = str(req.get("note") or "")

        baseline = self._last_raw_bytes or bytes(self._active_page().screenshot(type="png"))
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
            curr = bytes(self._active_page().screenshot(type="png"))
            ratio = compositor.diff_ratio(baseline, curr)
            if ratio >= threshold:
                changed = True
                last_poll_frame = curr
                settle_deadline = min(start_t + max_wait_s, time.monotonic() + settle_s * 2)
                while time.monotonic() < settle_deadline:
                    self._active_page().wait_for_timeout(int(min(settle_s, 1.5) * 1000))
                    settled = bytes(self._active_page().screenshot(type="png"))
                    delta = compositor.diff_ratio(last_poll_frame, settled)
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

        # Close pages and context first so Playwright flushes video.webm cleanly.
        self._teardown_browser_resources()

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

        self._flush_forensics_atomic()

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
    session_dir.mkdir(parents=True, exist_ok=True)
    sock_path = socket_path_for_session(session_dir)
    if sock_path.exists():
        with contextlib.suppress(OSError):
            sock_path.unlink()

    startup_err_path = session_dir / "startup_error.json"
    with contextlib.suppress(OSError):
        if startup_err_path.exists():
            startup_err_path.unlink()

    try:
        session = VisionQASession(config)
    except VisionQAUnavailableError as exc:
        err_tmp = session_dir / f".startup_error.{os.getpid()}.tmp"
        err_tmp.write_text(
            json.dumps(
                {
                    "ok": False,
                    "unavailable": True,
                    "status": "unverified",
                    "error_code": exc.error_code,
                    "reason": exc.reason,
                    "error": exc.reason,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        os.replace(err_tmp, startup_err_path)
        raise

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(sock_path))
        server.listen(4)
        server.settimeout(1.0)
    except Exception:
        server.close()
        session.close_and_report(status="STALLED", summary="Failed to bind daemon socket.")
        raise

    runtime_path = session_dir / "session_runtime.json"
    runtime_info = {
        "pid": os.getpid(),
        "socket_path": str(sock_path),
        "session_dir": str(session_dir),
        "launch_args": session._launch_args,
    }
    runtime_path.write_text(json.dumps(runtime_info, indent=2), encoding="utf-8")

    stop_requested = False
    stop_reason = "Daemon terminated before finish."

    def _handle_sig(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _handle_sig)

    last_activity = time.monotonic()

    try:
        while not stop_requested:
            try:
                conn, _ = server.accept()
            except TimeoutError:
                if (
                    config.idle_timeout_s > 0
                    and (time.monotonic() - last_activity) >= config.idle_timeout_s
                ):
                    stop_reason = (
                        f"Vision QA daemon reached idle timeout ({config.idle_timeout_s:.0f}s)."
                    )
                    break
                continue
            last_activity = time.monotonic()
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
            session.close_and_report(status="STALLED", summary=stop_reason)
        with contextlib.suppress(OSError):
            server.close()
        with contextlib.suppress(OSError):
            if sock_path.exists():
                sock_path.unlink()
        with contextlib.suppress(OSError):
            closed_runtime = {**runtime_info, "closed": True}
            rt_tmp = session_dir / f".session_runtime.{os.getpid()}.tmp"
            rt_tmp.write_text(json.dumps(closed_runtime, indent=2), encoding="utf-8")
            os.replace(rt_tmp, runtime_path)


def main(argv: list[str] | None = None) -> int:
    """Entrypoint invoked by ``client.start_session`` as a detached background process."""
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        sys.stderr.write("Usage: python -m olympus.harness.vision_qa.daemon <config.json>\n")
        return 2
    config_path = Path(args[0])
    config = SessionConfig.model_validate_json(config_path.read_text(encoding="utf-8"))
    try:
        run_daemon(config)
    except VisionQAUnavailableError as exc:
        sys.stderr.write(f"{exc.reason}\n")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

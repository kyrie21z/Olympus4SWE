"""Production pure-vision black-box QA runtime for Argus independent verification.

Provides deterministic browser pixel-action primitives, silent Observer-plane
forensics capture, and sandbox-hardened daemon lifecycle management with zero
CLI/web framework imports (Invariant #4) and zero built-in LLM loops
(Invariant #7).
"""

from __future__ import annotations

from olympus.harness.vision_qa.client import (
    click,
    finish_session,
    go_back,
    hover,
    press_key,
    reap_active_vision_qa_sessions,
    record_finding,
    reload_page,
    scroll,
    send_rpc,
    session_status,
    snap,
    start_session,
    type_text,
    wait_change,
)
from olympus.harness.vision_qa.compositor import VisualCompositor
from olympus.harness.vision_qa.daemon import (
    VisionQASession,
    VisionQAUnavailableError,
    build_chromium_launch_args,
    detect_restricted_sandbox,
    probe_playwright_chromium,
    run_daemon,
    socket_path_for_session,
)
from olympus.harness.vision_qa.forensics import (
    SIDECAR_FORENSICS_FILENAME,
    discover_forensics_files,
    load_sidecar_forensics_bundles,
)
from olympus.harness.vision_qa.report import render_report_markdown
from olympus.harness.vision_qa.schemas import (
    FindingRecord,
    FinishSummary,
    ForensicEvent,
    RuntimeAvailability,
    SessionConfig,
    StepRecord,
    append_jsonl,
    utc_now_iso,
)

__all__ = [
    "FindingRecord",
    "FinishSummary",
    "ForensicEvent",
    "RuntimeAvailability",
    "SIDECAR_FORENSICS_FILENAME",
    "SessionConfig",
    "StepRecord",
    "VisionQASession",
    "VisionQAUnavailableError",
    "VisualCompositor",
    "append_jsonl",
    "build_chromium_launch_args",
    "click",
    "detect_restricted_sandbox",
    "discover_forensics_files",
    "finish_session",
    "go_back",
    "hover",
    "load_sidecar_forensics_bundles",
    "press_key",
    "probe_playwright_chromium",
    "reap_active_vision_qa_sessions",
    "record_finding",
    "reload_page",
    "render_report_markdown",
    "run_daemon",
    "scroll",
    "send_rpc",
    "session_status",
    "snap",
    "socket_path_for_session",
    "start_session",
    "type_text",
    "utc_now_iso",
    "wait_change",
]

"""Compatibility re-export of the Vision QA daemon from ``olympus.harness.vision_qa``."""

from __future__ import annotations

from olympus.harness.vision_qa.daemon import (
    VisionQASession,
    VisionQAUnavailableError,
    build_chromium_launch_args,
    detect_restricted_sandbox,
    main,
    probe_playwright_chromium,
    run_daemon,
    socket_path_for_session,
)

__all__ = [
    "VisionQASession",
    "VisionQAUnavailableError",
    "build_chromium_launch_args",
    "detect_restricted_sandbox",
    "main",
    "probe_playwright_chromium",
    "run_daemon",
    "socket_path_for_session",
]

if __name__ == "__main__":
    raise SystemExit(main())

"""Typed data contracts for the pure-vision black-box QA runtime."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(UTC).isoformat(timespec="seconds")


class SessionConfig(BaseModel):
    """Immutable session launch settings persisted at start time."""

    model_config = ConfigDict(extra="forbid")

    journey_id: str = Field(..., min_length=1)
    url: str = Field(..., min_length=1)
    out_dir: str = Field(..., min_length=1)
    width: int = Field(default=1440, ge=320, le=3840)
    height: int = Field(default=900, ge=240, le=2160)
    headed: bool = False
    no_sandbox: bool | None = None
    idle_timeout_s: float = Field(default=600.0, ge=0.0)
    started_at: str = Field(default_factory=utc_now_iso)


class StepRecord(BaseModel):
    """One recorded human-perspective browser step."""

    model_config = ConfigDict(extra="forbid")

    step: int = Field(..., ge=0)
    timestamp: str = Field(default_factory=utc_now_iso)
    action: str = Field(..., min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    note: str = ""
    raw_image: str
    actor_image: str
    act_image: str | None = None
    diff_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    waited_s: float = Field(default=0.0, ge=0.0)


class ForensicEvent(BaseModel):
    """Read-only observer event captured silently in the sidecar plane.

    Never exposed to the Vision Actor during execution.
    """

    model_config = ConfigDict(extra="forbid")

    timestamp: str = Field(default_factory=utc_now_iso)
    step: int = Field(..., ge=0)
    kind: Literal["console_error", "console_warning", "pageerror", "http_error", "tab_opened"]
    summary: str
    detail: dict[str, Any] = Field(default_factory=dict)


class FindingRecord(BaseModel):
    """Defect or UX anomaly logged by the Vision Actor from visual evidence."""

    model_config = ConfigDict(extra="forbid")

    finding_id: str = Field(..., min_length=1)
    timestamp: str = Field(default_factory=utc_now_iso)
    step: int = Field(..., ge=0)
    severity: Literal["P0", "P1", "P2"]
    title: str = Field(..., min_length=1)
    detail: str = Field(..., min_length=1)
    evidence_raw: str | None = None
    evidence_annotated: str | None = None


class FinishSummary(BaseModel):
    """Final verdict written when a Vision QA session closes."""

    model_config = ConfigDict(extra="forbid")

    journey_id: str
    url: str
    status: Literal["PASS", "FAIL", "STALLED"]
    summary: str
    started_at: str
    finished_at: str = Field(default_factory=utc_now_iso)
    total_steps: int = Field(..., ge=0)
    findings_count: int = Field(..., ge=0)
    forensic_errors_count: int = Field(..., ge=0)
    video_path: str | None = None
    report_path: str
    forensics_path: str


class RuntimeAvailability(BaseModel):
    """Structured Playwright/Chromium runtime probe result."""

    model_config = ConfigDict(extra="forbid")

    available: bool
    playwright_installed: bool
    chromium_executable: str | None = None
    in_restricted_sandbox: bool = False
    launch_args: list[str] = Field(default_factory=list)
    reason: str | None = None


def append_jsonl(path: Path, model: BaseModel) -> None:
    """Append one serialized Pydantic model as a single JSONL line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(model.model_dump_json() + "\n")

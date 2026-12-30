"""Evaluation-side Vision QA facade and Demo Studio recording pipeline.

Core black-box runtime modules live in ``olympus.harness.vision_qa`` and are
re-exported here for backward compatibility; ``demo_*`` and ``journeys`` stay
exclusively under ``tests/evals/vision_qa/``.
"""

from __future__ import annotations

from tests.evals.vision_qa.demo_replayer import DemoReplayDriftError
from tests.evals.vision_qa.demo_schemas import (
    CameraKeyframe,
    CameraTrack,
    DemoCaptureResult,
    DemoQAReport,
    DemoRenderResult,
    DemoScript,
    DemoStep,
    export_journey_script,
)
from tests.evals.vision_qa.schemas import (
    FindingRecord,
    FinishSummary,
    ForensicEvent,
    SessionConfig,
    StepRecord,
)

__all__ = [
    "CameraKeyframe",
    "CameraTrack",
    "DemoCaptureResult",
    "DemoQAReport",
    "DemoRenderResult",
    "DemoReplayDriftError",
    "DemoScript",
    "DemoStep",
    "FindingRecord",
    "FinishSummary",
    "ForensicEvent",
    "SessionConfig",
    "StepRecord",
    "export_journey_script",
]

"""Pure-vision, zero-business-API black-box frontend QA harness.

Strictly isolated under ``tests/evals/vision_qa/`` so production code under
``src/olympus/`` never depends on evaluation tooling.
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

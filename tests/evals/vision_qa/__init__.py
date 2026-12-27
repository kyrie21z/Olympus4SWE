"""Pure-vision, zero-business-API black-box frontend QA harness.

Strictly isolated under ``tests/evals/vision_qa/`` so production code under
``src/olympus/`` never depends on evaluation tooling.
"""

from __future__ import annotations

from tests.evals.vision_qa.schemas import (
    FindingRecord,
    FinishSummary,
    ForensicEvent,
    SessionConfig,
    StepRecord,
)

__all__ = [
    "FindingRecord",
    "FinishSummary",
    "ForensicEvent",
    "SessionConfig",
    "StepRecord",
]

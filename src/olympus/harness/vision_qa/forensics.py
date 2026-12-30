"""Disk discovery and fail-closed loading for Vision QA ``sidecar_forensics.json`` bundles."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SIDECAR_FORENSICS_FILENAME = "sidecar_forensics.json"


def discover_forensics_files(artifacts_dir: Path) -> list[Path]:
    """Return sorted resolved paths to all ``sidecar_forensics.json`` files under artifacts_dir."""
    if not artifacts_dir.is_dir():
        return []
    return sorted(
        path.resolve()
        for path in artifacts_dir.rglob(SIDECAR_FORENSICS_FILENAME)
        if path.is_file()
    )


def load_sidecar_forensics_bundles(
    artifacts_dir: Path,
) -> tuple[list[tuple[str, list[dict[str, Any]]]], list[tuple[str, str]]]:
    """Read every ``sidecar_forensics.json`` under ``artifacts_dir`` with fail-closed validation.

    Returns ``(bundles, integrity_errors)`` where:
    - ``bundles`` contains valid ``(evidence_ref, event_dicts)`` pairs;
    - ``integrity_errors`` contains ``(evidence_ref, error_reason)`` pairs for any
      unreadable, malformed JSON, non-list, or non-object-element forensics file so
      ``validate_and_normalize_receipt`` deterministically blocks silent ``pass``.
    """
    bundles: list[tuple[str, list[dict[str, Any]]]] = []
    integrity_errors: list[tuple[str, str]] = []
    for path in discover_forensics_files(artifacts_dir):
        ref = str(path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            integrity_errors.append(
                (ref, f"Failed to read or parse Vision QA sidecar forensics JSON: {exc}")
            )
            continue
        if not isinstance(raw, list):
            integrity_errors.append(
                (
                    ref,
                    "Vision QA sidecar forensics must be a JSON list of event objects "
                    f"(got {type(raw).__name__}).",
                )
            )
            continue
        invalid_indices = [idx for idx, entry in enumerate(raw) if not isinstance(entry, dict)]
        if invalid_indices:
            integrity_errors.append(
                (
                    ref,
                    "Vision QA sidecar forensics contains non-object entries at index(es) "
                    f"{invalid_indices[:5]}.",
                )
            )
            continue
        bundles.append((ref, list(raw)))
    return bundles, integrity_errors

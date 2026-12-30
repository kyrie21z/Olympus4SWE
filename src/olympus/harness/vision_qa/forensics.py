"""Disk discovery and loading for Vision QA ``sidecar_forensics.json`` bundles."""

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
) -> tuple[list[tuple[str, list[dict[str, Any]]]], list[str]]:
    """Read every ``sidecar_forensics.json`` under ``artifacts_dir`` into pure event bundles.

    Returns ``(bundles, warnings)`` where each bundle is ``(evidence_ref, event_dicts)``
    ready to be passed into ``olympus.core.verification_contracts.validate_and_normalize_receipt``.
    """
    bundles: list[tuple[str, list[dict[str, Any]]]] = []
    warnings: list[str] = []
    for path in discover_forensics_files(artifacts_dir):
        ref = str(path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(f"Failed to read Vision QA sidecar forensics at {ref}: {exc}")
            continue
        if not isinstance(raw, list):
            warnings.append(
                f"Vision QA sidecar forensics at {ref} is not a JSON list; ignored."
            )
            continue
        events = [entry for entry in raw if isinstance(entry, dict)]
        bundles.append((ref, events))
    return bundles, warnings

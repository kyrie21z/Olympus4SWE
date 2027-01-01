"""Local-first lifecycle telemetry, frontmatter status authority, and staleness decay."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from olympus.memory.contracts import LifecycleRecord, LifecycleStatus

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

DEFAULT_STALE_AFTER_DAYS = 45
DEFAULT_STALE_DECAY = 0.65
DEFAULT_LIFECYCLE_FILENAME = "lifecycle_stats.json"
_LIFECYCLE_STORE_VERSION = 1

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
_VALID_STATUSES: frozenset[str] = frozenset({"active", "stale", "archived"})
_STATUS_ALIASES: Mapping[str, LifecycleStatus] = {
    "active": "active",
    "stale": "stale",
    "archived": "archived",
    "retired": "archived",
}


def strip_frontmatter(text: str) -> tuple[str, str]:
    """Return ``(frontmatter_raw, body)`` from a Markdown document."""
    cleaned = text.lstrip("\ufeff")
    match = _FRONTMATTER_RE.match(cleaned)
    if not match:
        return "", cleaned
    return match.group(1), cleaned[match.end() :]


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def _format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_timestamp(raw: str) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        if len(text) >= 10:
            try:
                dt = datetime.fromisoformat(text[:10])
            except ValueError:
                return None
        else:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _days_between(anchor: datetime | None, now: datetime) -> int:
    if anchor is None:
        return 0
    delta = now - anchor
    return max(0, int(delta.total_seconds() // 86400))


def _unquote_yaml_scalar(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    if cleaned[0] in ("'", '"'):
        quote = cleaned[0]
        end = cleaned.find(quote, 1)
        if end != -1:
            return cleaned[1:end].strip()
    if " #" in cleaned:
        cleaned = cleaned.split(" #", 1)[0].strip()
    return cleaned


def parse_frontmatter_lifecycle(raw_frontmatter: str) -> dict[str, str]:
    """Parse lifecycle fields from YAML frontmatter using pure stdlib.

    Maps ``retired -> archived`` for ``status`` and normalizes reason/date aliases.
    Returns a dict with keys ``status``, ``superseded_by``, ``deprecated_reason``,
    and ``updated_at``.
    """
    result = {
        "status": "",
        "superseded_by": "",
        "deprecated_reason": "",
        "updated_at": "",
    }
    if not raw_frontmatter or not raw_frontmatter.strip():
        return result

    updated_at = ""
    created_at = ""
    deprecated_reason = ""
    retired_reason = ""

    for raw_line in raw_frontmatter.splitlines():
        if not raw_line or raw_line[0].isspace():
            continue
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, raw_val = stripped.split(":", 1)
        norm_key = key.strip().lower().replace("-", "_")
        val = _unquote_yaml_scalar(raw_val)
        if not val or val.lower() in {"null", "none", "~"}:
            continue

        if norm_key == "status":
            mapped = _STATUS_ALIASES.get(val.lower())
            if mapped is not None:
                result["status"] = mapped
        elif norm_key == "superseded_by":
            result["superseded_by"] = val
        elif norm_key in ("deprecated_reason", "deprecation_reason") and not deprecated_reason:
            deprecated_reason = val
        elif norm_key == "retired_reason" and not retired_reason:
            retired_reason = val
        elif (
            norm_key in ("updated_at", "updated", "last_updated", "last_verified")
            and not updated_at
        ):
            updated_at = val
        elif norm_key in ("created_at", "created", "date") and not created_at:
            created_at = val

    result["deprecated_reason"] = deprecated_reason or retired_reason
    result["updated_at"] = updated_at or created_at
    return result


def resolve_entry_lifecycle(
    *,
    fm_status: str = "",
    superseded_by: str = "",
    deprecated_reason: str = "",
    updated_at: str = "",
    mtime_epoch: float = 0.0,
    record: LifecycleRecord | None = None,
    stale_after_days: int = DEFAULT_STALE_AFTER_DAYS,
    now: datetime | None = None,
) -> tuple[LifecycleStatus, str, int]:
    """Resolve effective lifecycle state combining Markdown authority and local telemetry.

    Authority precedence:
    1. Frontmatter ``status`` (``active`` | ``stale`` | ``archived``; ``retired -> archived``)
    2. Frontmatter ``superseded_by`` -> ``archived``
    3. Telemetry ``archived``
    4. Telemetry ``stale`` with explicit ``deprecated_reason``
    5. ``unused_days >= stale_after_days`` -> ``stale`` (``auto_stale``)
    6. ``active``

    Returns ``(status, status_source, unused_days)``.
    """
    current = _utc_now(now)
    first_seen_at = record.first_seen_at if record is not None else ""
    last_hit_at = record.last_hit_at if record is not None else ""

    telemetry_anchor = _parse_timestamp(last_hit_at) or _parse_timestamp(first_seen_at)
    fm_anchor = _parse_timestamp(updated_at) if updated_at else None
    anchors = [ts for ts in (telemetry_anchor, fm_anchor) if ts is not None]
    if anchors:
        anchor: datetime | None = max(anchors)
    elif mtime_epoch > 0.0:
        anchor = datetime.fromtimestamp(mtime_epoch, tz=UTC)
    else:
        anchor = None

    unused_days = _days_between(anchor, current)
    mapped_fm = _STATUS_ALIASES.get(fm_status.strip().lower()) if fm_status else None

    if mapped_fm in _VALID_STATUSES:
        return mapped_fm, "frontmatter", unused_days
    if superseded_by.strip():
        return "archived", "frontmatter", unused_days
    if record is not None and record.status == "archived":
        return "archived", "telemetry", unused_days
    if record is not None and record.status == "stale" and record.deprecated_reason.strip():
        return "stale", "telemetry", unused_days
    if unused_days >= max(1, stale_after_days):
        return "stale", "auto_stale", unused_days
    # Keep explicit deprecated_reason visible only as metadata; active unless flagged above.
    _ = deprecated_reason
    return "active", "active", unused_days


@contextmanager
def _acquire_file_lock(lock_path: Path, *, timeout_s: float = 0.05) -> Iterator[bool]:
    """Acquire an advisory inter-process lock with a short non-blocking timeout (fail-open)."""
    if fcntl is None:  # pragma: no cover - non-POSIX fallback
        yield True
        return
    try:
        if lock_path.is_symlink():
            yield False
            return
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        yield False
        return

    acquired = False
    deadline = time.monotonic() + max(0.0, timeout_s)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.002)
            except OSError:
                break
        yield acquired
    finally:
        if acquired:
            with suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        with suppress(OSError):
            os.close(fd)


def _parse_record(key: str, raw: Mapping[str, Any]) -> LifecycleRecord | None:
    entry_id = str(raw.get("entry_id") or "").strip()
    if not entry_id:
        entry_id = key.split(":", 1)[1] if ":" in key else key
    kind = str(raw.get("kind") or "").strip()
    if not kind:
        kind = "lesson" if key.startswith("lesson:") else "project"
    try:
        hits = max(0, int(raw.get("hits", 0)))
    except (TypeError, ValueError):
        hits = 0
    try:
        unused = max(0, int(raw.get("consecutive_unused_days", 0)))
    except (TypeError, ValueError):
        unused = 0
    raw_status = str(raw.get("status") or "active").strip().lower()
    status: LifecycleStatus = _STATUS_ALIASES.get(raw_status, "active")
    return LifecycleRecord(
        entry_id=entry_id,
        kind=kind,
        hits=hits,
        first_seen_at=str(raw.get("first_seen_at") or ""),
        last_hit_at=str(raw.get("last_hit_at") or ""),
        consecutive_unused_days=unused,
        status=status,
        deprecated_reason=str(raw.get("deprecated_reason") or ""),
    )


def load_lifecycle_stats(path: Path) -> dict[str, LifecycleRecord]:
    """Load persisted lifecycle telemetry JSON; returns an empty dict on missing/corrupt files."""
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return {}
    records: dict[str, LifecycleRecord] = {}
    for raw_key, value in entries.items():
        if not isinstance(raw_key, str) or not isinstance(value, Mapping):
            continue
        parsed = _parse_record(raw_key, value)
        if parsed is not None:
            records[raw_key] = parsed
    return records


def _write_lifecycle_stats_atomic(
    path: Path,
    records: Mapping[str, LifecycleRecord],
    *,
    now: datetime,
) -> bool:
    if path.is_symlink():
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False

    payload = {
        "version": _LIFECYCLE_STORE_VERSION,
        "updated_at": _format_iso_utc(now),
        "entries": {k: records[k].model_dump(mode="json") for k in sorted(records)},
    }
    tid = threading.get_ident()
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{tid}.tmp")
    try:
        tmp_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
        return True
    except OSError:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        return False


def record_lifecycle_hits(
    path: Path,
    hits: Sequence[tuple[str, str, str]],
    *,
    now: datetime | None = None,
    stale_after_days: int = DEFAULT_STALE_AFTER_DAYS,
    lock_timeout_s: float = 0.05,
    read_only: bool = False,
    record_telemetry: bool = True,
) -> bool:
    """Atomically increment hit counters and timestamps for recalled entries.

    Each hit tuple is ``(doc_id, entry_id, kind)``. Never raises on I/O or lock
    contention, never writes when ``read_only=True`` or ``record_telemetry=False``,
    and never mutates Markdown truth files.
    """
    if read_only or not record_telemetry:
        return False

    deduped: list[tuple[str, str, str]] = []
    seen_keys: set[str] = set()
    for key, entry_id, kind in hits:
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append((key, entry_id, kind))
    if not deduped:
        return False

    current = _utc_now(now)
    now_iso = _format_iso_utc(current)
    lock_path = path.with_suffix(".lock")

    with _acquire_file_lock(lock_path, timeout_s=lock_timeout_s) as acquired:
        if not acquired:
            return False

        records = load_lifecycle_stats(path)

        refreshed: dict[str, LifecycleRecord] = {}
        for key, rec in records.items():
            anchor = _parse_timestamp(rec.last_hit_at) or _parse_timestamp(rec.first_seen_at)
            unused = _days_between(anchor, current)
            status = rec.status
            if status == "active" and unused >= max(1, stale_after_days):
                status = "stale"
            refreshed[key] = LifecycleRecord(
                entry_id=rec.entry_id,
                kind=rec.kind,
                hits=rec.hits,
                first_seen_at=rec.first_seen_at,
                last_hit_at=rec.last_hit_at,
                consecutive_unused_days=unused,
                status=status,
                deprecated_reason=rec.deprecated_reason,
            )

        for key, entry_id, kind in deduped:
            existing = refreshed.get(key)
            if existing is None:
                refreshed[key] = LifecycleRecord(
                    entry_id=entry_id,
                    kind=kind,
                    hits=1,
                    first_seen_at=now_iso,
                    last_hit_at=now_iso,
                    consecutive_unused_days=0,
                    status="active",
                    deprecated_reason="",
                )
            else:
                next_status: LifecycleStatus = existing.status
                if next_status == "stale" and not existing.deprecated_reason.strip():
                    next_status = "active"
                refreshed[key] = LifecycleRecord(
                    entry_id=entry_id or existing.entry_id,
                    kind=kind or existing.kind,
                    hits=existing.hits + 1,
                    first_seen_at=existing.first_seen_at or now_iso,
                    last_hit_at=now_iso,
                    consecutive_unused_days=0,
                    status=next_status,
                    deprecated_reason=existing.deprecated_reason,
                )

        return _write_lifecycle_stats_atomic(path, refreshed, now=current)

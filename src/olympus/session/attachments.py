"""Validated image attachment storage under ``$OLYMPUS_HOME/attachments/``.

Implements the dual-stage lifecycle:
1. Upload writes atomically via ``.part`` -> ``pending-<uuid>.<ext>`` after
   magic-byte sniffing (PNG, JPEG, GIF, WebP only; SVG strictly rejected).
2. Message submission / steering binds pending attachments atomically to a
   thread as ``<safeThread>-<uuid>.<ext>``, returning absolute paths for
   driver forwarding and safe read-only URLs for web playback.
3. Stale ``.part`` files (>1h) and unclaimed ``pending-*`` files (>24h) are
   swept automatically without touching claimed thread attachments.
"""

from __future__ import annotations

import contextlib
import email.parser
import email.policy
import os
import re
import threading
import time
import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Literal

from olympus.core.contracts import ZeusAttachment

AllowedImageMime = Literal["image/png", "image/jpeg", "image/gif", "image/webp"]

MAX_ATTACHMENT_BYTES: int = 10 * 1024 * 1024  # 10 MiB
MAX_ATTACHMENTS_PER_MESSAGE: int = 6
MAX_PENDING_ATTACHMENTS: int = 64
MAX_PENDING_TOTAL_BYTES: int = 128 * 1024 * 1024  # 128 MiB
PART_TTL_SECONDS: int = 3600  # 1 hour
PENDING_TTL_SECONDS: int = 24 * 3600  # 24 hours
MULTIPART_OVERHEAD_BYTES: int = 64 * 1024  # header framing allowance

_STORE_LOCKS_GUARD = threading.Lock()
_STORE_LOCKS: dict[Path, threading.Lock] = {}


def _store_lock(root_resolved: Path) -> threading.Lock:
    """Return a process-wide mutex keyed by canonical attachments directory."""
    with _STORE_LOCKS_GUARD:
        lock = _STORE_LOCKS.get(root_resolved)
        if lock is None:
            lock = threading.Lock()
            _STORE_LOCKS[root_resolved] = lock
        return lock

_ALLOWED_EXTENSIONS = ("png", "jpg", "gif", "webp")
_ATTACHMENT_ID_RE = re.compile(
    r"^(?P<prefix>[A-Za-z0-9_-]{1,64})-(?P<uid>[0-9a-f]{32})\.(?P<ext>png|jpg|gif|webp)$"
)
_SAFE_THREAD_RE = re.compile(r"[^A-Za-z0-9_-]+")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\"\\\r\n]+")

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_GIF87A_MAGIC = b"GIF87a"
_GIF89A_MAGIC = b"GIF89a"


class AttachmentError(ValueError):
    """Base error for attachment validation, limits, or storage failures."""


class AttachmentValidationError(AttachmentError):
    """Raised when uploaded bytes, MIME magic, name, or attachment ID are invalid."""


class AttachmentTooLargeError(AttachmentError):
    """Raised when an attachment exceeds MAX_ATTACHMENT_BYTES."""


class AttachmentNotFoundError(AttachmentError):
    """Raised when a referenced attachment does not exist or is out of bounds."""


def sniff_image_magic(header: bytes) -> tuple[AllowedImageMime, str]:
    """Identify image MIME type and canonical extension solely from file magic bytes.

    Rejects SVG, XML, HTML, empty payloads, and any unsupported or spoofed formats.
    """
    if not header:
        raise AttachmentValidationError("Attachment payload is empty.")
    if header.startswith(_PNG_MAGIC):
        return "image/png", "png"
    if header.startswith(_JPEG_MAGIC):
        return "image/jpeg", "jpg"
    if header.startswith(_GIF87A_MAGIC) or header.startswith(_GIF89A_MAGIC):
        return "image/gif", "gif"
    if len(header) >= 12 and header[0:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp", "webp"
    raise AttachmentValidationError(
        "Unsupported image format; only PNG, JPEG, GIF, and WebP are allowed (SVG is forbidden)."
    )


def sanitize_attachment_name(raw_name: str | None, ext: str) -> str:
    """Produce a safe, single-segment display name for an uploaded image."""
    clean_ext = ext.lstrip(".").lower()
    if clean_ext not in _ALLOWED_EXTENSIONS:
        clean_ext = "png"
    if raw_name:
        # Take only the final path component across both POSIX and Windows separators.
        leaf = raw_name.replace("\\", "/").rsplit("/", 1)[-1]
        leaf = _CONTROL_CHARS_RE.sub("", leaf).strip().lstrip(".")
        if leaf:
            if len(leaf) > 120:
                stem, _, suffix = leaf.rpartition(".")
                if stem and suffix and len(suffix) <= 8:
                    leaf = f"{stem[: 120 - len(suffix) - 1]}.{suffix}"
                else:
                    leaf = leaf[:120]
            return leaf
    return f"pasted-image.{clean_ext}"


def sanitize_thread_segment(thread_id: str) -> str:
    """Sanitize a thread ID into a safe filename prefix distinct from ``pending``."""
    cleaned = _SAFE_THREAD_RE.sub("-", thread_id.strip()).strip("-_")
    if not cleaned:
        cleaned = "thread"
    if len(cleaned) > 48:
        cleaned = cleaned[:48].rstrip("-_") or "thread"
    if cleaned.lower() == "pending":
        cleaned = "t-pending"
    return cleaned


def attachment_url(attachment_id: str) -> str:
    """Canonical read-only HTTP URL for an attachment ID."""
    return f"/api/zeus/attachments/{attachment_id}"


def parse_multipart_first_file(body: bytes, content_type: str) -> tuple[bytes, str | None]:
    """Extract the first uploaded file from a ``multipart/form-data`` payload using stdlib."""
    if not content_type or "multipart/form-data" not in content_type.lower():
        raise AttachmentValidationError("Expected multipart/form-data Content-Type.")
    header_block = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    message = email.parser.BytesParser(policy=email.policy.default).parsebytes(
        header_block + body
    )
    if not message.is_multipart():
        raise AttachmentValidationError("Malformed multipart/form-data request body.")
    fallback_part: tuple[bytes, str | None] | None = None
    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        filename = part.get_filename()
        field_name = part.get_param("name", header="content-disposition")
        if filename is not None:
            return payload, str(filename)
        if field_name in ("file", "image", "attachment") and fallback_part is None:
            fallback_part = (payload, None)
    if fallback_part is not None:
        return fallback_part
    raise AttachmentValidationError("No image file found in multipart/form-data payload.")


class ZeusAttachmentStore:
    """Manages validated image attachments under ``$OLYMPUS_HOME/attachments/``."""

    def __init__(
        self,
        olympus_home: Path | str,
        *,
        max_pending_files: int = MAX_PENDING_ATTACHMENTS,
        max_pending_bytes: int = MAX_PENDING_TOTAL_BYTES,
    ) -> None:
        self._olympus_home = Path(olympus_home).expanduser().resolve()
        self._root = self._olympus_home / "attachments"
        self._max_pending_files = max(1, int(max_pending_files))
        self._max_pending_bytes = max(1, int(max_pending_bytes))

    @property
    def root_dir(self) -> Path:
        return self._root

    def _ensure_root(self) -> Path:
        self._root.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self._root, 0o700)
        return self._root.resolve()

    @staticmethod
    def validate_attachment_id(attachment_id: str) -> re.Match[str]:
        """Validate attachment ID syntax against traversal, null bytes, and unknown extensions."""
        if not attachment_id or "\x00" in attachment_id:
            raise AttachmentValidationError("Invalid attachment ID.")
        if "/" in attachment_id or "\\" in attachment_id or ".." in attachment_id:
            raise AttachmentValidationError("Invalid attachment ID.")
        match = _ATTACHMENT_ID_RE.fullmatch(attachment_id)
        if match is None:
            raise AttachmentValidationError(f"Invalid attachment ID format: {attachment_id!r}")
        return match

    def resolve_existing_path(self, attachment_id: str) -> tuple[Path, AllowedImageMime, int]:
        """Resolve an attachment ID safely within ``attachments/`` and verify magic bytes."""
        self.validate_attachment_id(attachment_id)
        if not self._root.exists() or self._root.is_symlink():
            raise AttachmentNotFoundError(f"Attachment {attachment_id!r} not found.")
        root_resolved = self._root.resolve()
        candidate = root_resolved / attachment_id
        if candidate.is_symlink():
            raise AttachmentValidationError("Symlink attachments are forbidden.")
        if not candidate.exists():
            raise AttachmentNotFoundError(f"Attachment {attachment_id!r} not found.")
        resolved = candidate.resolve()
        if resolved.parent != root_resolved or not resolved.is_file():
            raise AttachmentValidationError("Attachment path escapes attachments directory.")
        try:
            stat = resolved.stat()
            if stat.st_size <= 0:
                raise AttachmentValidationError("Attachment file is empty.")
            if stat.st_size > MAX_ATTACHMENT_BYTES:
                raise AttachmentTooLargeError(
                    f"Attachment exceeds maximum size of {MAX_ATTACHMENT_BYTES} bytes."
                )
            with resolved.open("rb") as fh:
                header = fh.read(32)
        except FileNotFoundError as exc:
            raise AttachmentNotFoundError(f"Attachment {attachment_id!r} not found.") from exc
        mime_type, _ = sniff_image_magic(header)
        return resolved, mime_type, stat.st_size

    def _enforce_pending_quota_locked(self, root_resolved: Path, *, incoming_bytes: int) -> None:
        """Evict oldest unclaimed ``pending-*`` files to stay within file-count and byte quotas."""
        if incoming_bytes > self._max_pending_bytes:
            raise AttachmentTooLargeError(
                "Image exceeds pending attachment storage quota."
            )
        pending_entries: list[tuple[float, int, Path]] = []
        total_pending_bytes = 0
        for entry in root_resolved.iterdir():
            if entry.is_symlink() or not entry.is_file():
                continue
            if not entry.name.startswith("pending-"):
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            pending_entries.append((st.st_mtime, st.st_size, entry))
            total_pending_bytes += st.st_size

        pending_entries.sort(key=lambda item: item[0])
        remaining_count = len(pending_entries)
        for _mtime, size, path in pending_entries:
            if (
                remaining_count < self._max_pending_files
                and total_pending_bytes + incoming_bytes <= self._max_pending_bytes
            ):
                break
            with contextlib.suppress(OSError):
                path.unlink()
                remaining_count -= 1
                total_pending_bytes -= size

    def save_pending(
        self,
        data: bytes | Iterable[bytes],
        *,
        filename: str | None = None,
    ) -> ZeusAttachment:
        """Stream-validate bytes via ``.part`` and atomically publish ``pending-<uuid>.<ext>``."""
        root_resolved = self._ensure_root()
        uid = uuid.uuid4().hex
        part_path = root_resolved / f".{uid}.part"
        chunks: Iterable[bytes] = (
            (bytes(data),) if isinstance(data, (bytes, bytearray, memoryview)) else data
        )

        total_bytes = 0
        header_buf = bytearray()
        try:
            with part_path.open("wb") as fh:
                for raw_chunk in chunks:
                    if not raw_chunk:
                        continue
                    chunk = bytes(raw_chunk)
                    total_bytes += len(chunk)
                    if total_bytes > MAX_ATTACHMENT_BYTES:
                        raise AttachmentTooLargeError(
                            f"Image exceeds maximum allowed size of "
                            f"{MAX_ATTACHMENT_BYTES // (1024 * 1024)} MiB."
                        )
                    if len(header_buf) < 32:
                        need = 32 - len(header_buf)
                        header_buf.extend(chunk[:need])
                    fh.write(chunk)
            if total_bytes == 0:
                raise AttachmentValidationError("Attachment payload is empty.")
            mime_type, ext = sniff_image_magic(bytes(header_buf))
            attachment_id = f"pending-{uid}.{ext}"
            final_path = root_resolved / attachment_id
            with _store_lock(root_resolved):
                with contextlib.suppress(OSError):
                    self.cleanup_expired()
                self._enforce_pending_quota_locked(root_resolved, incoming_bytes=total_bytes)
                os.replace(part_path, final_path)
                with contextlib.suppress(OSError):
                    os.chmod(final_path, 0o600)
        except Exception:
            with contextlib.suppress(OSError):
                part_path.unlink(missing_ok=True)
            raise

        display_name = sanitize_attachment_name(filename, ext)
        return ZeusAttachment(
            attachment_id=attachment_id,
            name=display_name,
            mime_type=mime_type,
            size_bytes=total_bytes,
            url=attachment_url(attachment_id),
        )

    def claim_attachments(
        self,
        thread_id: str,
        refs: Sequence[tuple[str, str | None]],
    ) -> list[tuple[ZeusAttachment, Path]]:
        """Atomically promote pending attachments to ``<safeThread>-<uuid>.<ext>``.

        Idempotently accepts attachments already claimed by the same ``thread_id``,
        and rejects attachments belonging to other threads, invalid IDs, symlinks,
        missing files, or counts above ``MAX_ATTACHMENTS_PER_MESSAGE``.
        """
        if not refs:
            return []
        if len(refs) > MAX_ATTACHMENTS_PER_MESSAGE:
            raise AttachmentValidationError(
                f"At most {MAX_ATTACHMENTS_PER_MESSAGE} image attachments are allowed per message."
            )
        safe_thread = sanitize_thread_segment(thread_id)
        root_resolved = self._ensure_root()

        deduped: list[tuple[str, str | None]] = []
        seen_ids: set[str] = set()
        for raw_id, raw_name in refs:
            if raw_id in seen_ids:
                continue
            seen_ids.add(raw_id)
            deduped.append((raw_id, raw_name))

        with _store_lock(root_resolved):
            # Phase 1: validate every reference before mutating any file on disk.
            planned: list[tuple[str, Path, Path, str, str, AllowedImageMime, int, bool]] = []
            for raw_id, raw_name in deduped:
                match = self.validate_attachment_id(raw_id)
                prefix = match.group("prefix")
                uid = match.group("uid")
                ext = match.group("ext")
                src_path, mime_type, size_bytes = self.resolve_existing_path(raw_id)
                if prefix == "pending":
                    claimed_id = f"{safe_thread}-{uid}.{ext}"
                    dst_path = root_resolved / claimed_id
                    if dst_path.is_symlink():
                        raise AttachmentValidationError(
                            "Destination attachment path is a symlink."
                        )
                    needs_move = True
                elif prefix == safe_thread:
                    claimed_id = raw_id
                    dst_path = src_path
                    needs_move = False
                else:
                    raise AttachmentValidationError(
                        f"Attachment {raw_id!r} belongs to another thread and cannot be reused."
                    )
                display_name = sanitize_attachment_name(raw_name, ext)
                planned.append(
                    (
                        raw_id,
                        src_path,
                        dst_path,
                        claimed_id,
                        display_name,
                        mime_type,
                        size_bytes,
                        needs_move,
                    )
                )

            # Phase 2: atomic rename for pending files, with rollback on failure.
            results: list[tuple[ZeusAttachment, Path]] = []
            moved: list[tuple[Path, Path]] = []
            for (
                raw_id,
                src_path,
                dst_path,
                claimed_id,
                display_name,
                mime_type,
                size_bytes,
                needs_move,
            ) in planned:
                if needs_move:
                    try:
                        os.replace(src_path, dst_path)
                        moved.append((src_path, dst_path))
                    except FileNotFoundError as exc:
                        for prev_src, prev_dst in reversed(moved):
                            with contextlib.suppress(OSError):
                                os.replace(prev_dst, prev_src)
                        raise AttachmentNotFoundError(
                            f"Attachment {raw_id!r} not found."
                        ) from exc
                    except OSError as exc:
                        for prev_src, prev_dst in reversed(moved):
                            with contextlib.suppress(OSError):
                                os.replace(prev_dst, prev_src)
                        raise AttachmentValidationError(
                            f"Failed to bind attachment {raw_id!r}."
                        ) from exc
                results.append(
                    (
                        ZeusAttachment(
                            attachment_id=claimed_id,
                            name=display_name,
                            mime_type=mime_type,
                            size_bytes=size_bytes,
                            url=attachment_url(claimed_id),
                        ),
                        dst_path.resolve(),
                    )
                )
            return results

    def read_attachment(self, attachment_id: str) -> tuple[bytes, AllowedImageMime, bool]:
        """Read validated attachment bytes and return ``(data, mime_type, is_claimed)``."""
        match = self.validate_attachment_id(attachment_id)
        path, mime_type, _ = self.resolve_existing_path(attachment_id)
        is_claimed = match.group("prefix") != "pending"
        return path.read_bytes(), mime_type, is_claimed

    def cleanup_expired(
        self,
        *,
        now: float | None = None,
        part_ttl_seconds: int = PART_TTL_SECONDS,
        pending_ttl_seconds: int = PENDING_TTL_SECONDS,
    ) -> int:
        """Delete stale ``.part`` (>1h) and unclaimed ``pending-*`` (>24h) files."""
        if not self._root.is_dir() or self._root.is_symlink():
            return 0
        current = time.time() if now is None else float(now)
        removed = 0
        for entry in self._root.iterdir():
            if entry.is_symlink() or not entry.is_file():
                continue
            name = entry.name
            if name.endswith(".part"):
                ttl = part_ttl_seconds
            elif name.startswith("pending-"):
                ttl = pending_ttl_seconds
            else:
                continue
            try:
                age = current - entry.stat().st_mtime
            except OSError:
                continue
            if age >= ttl:
                with contextlib.suppress(OSError):
                    entry.unlink()
                    removed += 1
        return removed

"""Markdown-first atomic GlobalContextStore under <olympus_home>/context/."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

from olympus.core.provisioning_rules import (
    ProvisioningValidationError,
    validate_project_slug,
)

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


def _thread_lock_for(path: Path) -> threading.Lock:
    key = str(path)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock

ContextWriteMode = Literal["replace", "append"]

DEFAULT_PROFILE_MAX_CHARS = 8_000
DEFAULT_HANDOFF_MAX_CHARS = 12_000
DEFAULT_PROJECT_CONTEXT_MAX_CHARS = 16_000
DEFAULT_FRESH_PROJECT_CONTEXT_MAX_CHARS = 2_000

_H2_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_H1_HEADING_RE = re.compile(r"^#\s+")
_DATED_BULLET_RE = re.compile(r"^-\s+\*\*(\d{4}-\d{2}-\d{2})\*\*")
_PRIORITY_PROJECT_SECTIONS = frozenset(
    {"summary", "ruling preferences", "recent verified deliveries"}
)


def _extract_bullet_date(line: str) -> str | None:
    match = _DATED_BULLET_RE.match(line.lstrip())
    return match.group(1) if match else None


def _split_bullet_section(lines: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Split section body into (leading_non_bullets, bullets_newest_first, trailing_non_bullets)."""
    leading: list[str] = []
    bullets: list[str] = []
    trailing: list[str] = []
    seen_bullet = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if line.lstrip().startswith("- "):
            seen_bullet = True
            bullets.append(line.rstrip())
        elif not seen_bullet:
            leading.append(line.rstrip())
        else:
            trailing.append(line.rstrip())
    if len(bullets) >= 2:
        first_date = _extract_bullet_date(bullets[0])
        last_date = _extract_bullet_date(bullets[-1])
        if first_date and last_date and last_date > first_date:
            bullets.reverse()
    return leading, bullets, trailing


def _clip_line(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3].rstrip() + "..."


@dataclass
class _ParsedSection:
    heading: str
    key: str
    is_bullet_priority: bool = False
    leading: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)
    trailing: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


def extract_fresh_project_context(
    content: str,
    *,
    max_chars: int = DEFAULT_FRESH_PROJECT_CONTEXT_MAX_CHARS,
) -> str:
    """Return a freshness-preserving bounded view of ``projects/<slug>.md``.

    Prioritizes ``## Summary``, newest ``## Ruling Preferences``, and newest
    ``## Recent Verified Deliveries``. When trimming is needed, drops non-priority
    sections first, then trims oldest bullets (bottom of each newest-first list),
    and only clips ``## Summary`` as a last resort so the latest verified delivery
    is never silently chopped off by naive prefix slicing.
    """
    if max_chars < 1:
        raise GlobalContextError("max_chars must be >= 1.")
    if not content or len(content) <= max_chars:
        return content

    raw_lines_all = content.splitlines()
    preamble: list[str] = []
    raw_sections: list[tuple[str, str, list[str]]] = []
    cur_heading: str | None = None
    cur_key: str = ""
    cur_lines: list[str] = []

    for line in raw_lines_all:
        match = _H2_HEADING_RE.match(line)
        if match:
            if cur_heading is not None:
                raw_sections.append((cur_heading, cur_key, cur_lines))
            cur_heading = line.rstrip()
            cur_key = match.group(1).strip().lower()
            cur_lines = []
        elif cur_heading is None:
            preamble.append(line.rstrip())
        else:
            cur_lines.append(line.rstrip())
    if cur_heading is not None:
        raw_sections.append((cur_heading, cur_key, cur_lines))

    if not raw_sections:
        return content[:max_chars]

    while preamble and not preamble[0].strip():
        preamble.pop(0)
    while preamble and not preamble[-1].strip():
        preamble.pop()

    parsed_sections: list[_ParsedSection] = []
    for heading, key, sec_lines in raw_sections:
        while sec_lines and not sec_lines[0].strip():
            sec_lines.pop(0)
        while sec_lines and not sec_lines[-1].strip():
            sec_lines.pop()
        if key in ("ruling preferences", "recent verified deliveries"):
            leading, bullets, trailing = _split_bullet_section(sec_lines)
            parsed_sections.append(
                _ParsedSection(
                    heading=heading,
                    key=key,
                    is_bullet_priority=True,
                    leading=leading,
                    bullets=bullets,
                    trailing=trailing,
                    lines=sec_lines,
                )
            )
        else:
            parsed_sections.append(
                _ParsedSection(
                    heading=heading,
                    key=key,
                    is_bullet_priority=False,
                    lines=sec_lines,
                )
            )

    def _render_doc(pre: list[str], secs: list[_ParsedSection]) -> str:
        blocks: list[str] = []
        if pre:
            blocks.append("\n".join(pre))
        for item in secs:
            if item.is_bullet_priority:
                body_parts = [*item.leading, *item.bullets, *item.trailing]
            else:
                body_parts = list(item.lines)
            if not body_parts:
                continue
            blocks.append(f"{item.heading}\n\n" + "\n".join(body_parts))
        return "\n\n".join(blocks)

    rendered = _render_doc(preamble, parsed_sections)
    if len(rendered) <= max_chars:
        return rendered

    # Pass 1: Trim or drop non-priority sections (oldest/last first)
    for idx in range(len(parsed_sections) - 1, -1, -1):
        sec = parsed_sections[idx]
        if sec.key in _PRIORITY_PROJECT_SECTIONS:
            continue
        while sec.lines and len(_render_doc(preamble, parsed_sections)) > max_chars:
            sec.lines.pop()
        if len(_render_doc(preamble, parsed_sections)) <= max_chars:
            return _render_doc(preamble, parsed_sections)

    # Pass 2: Trim oldest bullets (bottom of newest-first list) from priority bullet sections,
    # keeping at least the newest 1 bullet in each section.
    ruling_sec = next((s for s in parsed_sections if s.key == "ruling preferences"), None)
    delivery_sec = next(
        (s for s in parsed_sections if s.key == "recent verified deliveries"), None
    )
    for priority_sec in (ruling_sec, delivery_sec):
        if priority_sec is not None:
            priority_sec.leading = []
            priority_sec.trailing = []

    while len(_render_doc(preamble, parsed_sections)) > max_chars:
        r_bullets = ruling_sec.bullets if ruling_sec is not None else []
        d_bullets = delivery_sec.bullets if delivery_sec is not None else []
        can_drop_r = len(r_bullets) > 1
        can_drop_d = len(d_bullets) > 1
        if not can_drop_r and not can_drop_d:
            break
        if can_drop_d and (not can_drop_r or len(d_bullets) > len(r_bullets)):
            d_bullets.pop()
        else:
            r_bullets.pop()

    rendered = _render_doc(preamble, parsed_sections)
    if len(rendered) <= max_chars:
        return rendered

    # Pass 3: Compact preamble to H1 only if needed
    h1_only = [line for line in preamble if _H1_HEADING_RE.match(line)][:1]
    if h1_only != preamble:
        preamble = h1_only
        rendered = _render_doc(preamble, parsed_sections)
        if len(rendered) <= max_chars:
            return rendered

    # Pass 4: Preserve newest delivery & ruling preference while trimming oversized Summary
    summary_sec = next((s for s in parsed_sections if s.key == "summary"), None)
    if delivery_sec is not None and delivery_sec.bullets:
        d_cap = max(80, min(len(delivery_sec.bullets[0]), max_chars // 2))
        delivery_sec.bullets[0] = _clip_line(delivery_sec.bullets[0], d_cap)
    if ruling_sec is not None and ruling_sec.bullets:
        r_cap = max(60, min(len(ruling_sec.bullets[0]), max_chars // 3))
        ruling_sec.bullets[0] = _clip_line(ruling_sec.bullets[0], r_cap)

    rendered = _render_doc(preamble, parsed_sections)
    if len(rendered) <= max_chars:
        return rendered

    if summary_sec is not None:
        summary_text = "\n".join(summary_sec.lines).strip()
        summary_sec.lines = []
        without_summary = _render_doc(preamble, parsed_sections)
        heading_overhead = len(summary_sec.heading) + 4
        remaining_for_summary = max_chars - len(without_summary) - heading_overhead
        if remaining_for_summary >= 24 and summary_text:
            summary_sec.lines = [_clip_line(summary_text, remaining_for_summary)]
        rendered = _render_doc(preamble, parsed_sections)
        if len(rendered) <= max_chars:
            return rendered

    # Pass 5: If still over budget (very tight max_chars), drop preamble then ruling_sec
    if preamble:
        preamble = []
        rendered = _render_doc(preamble, parsed_sections)
        if len(rendered) <= max_chars:
            return rendered

    if ruling_sec is not None and ruling_sec.bullets and delivery_sec is not None:
        ruling_sec.bullets = []
        rendered = _render_doc(preamble, parsed_sections)
        if len(rendered) <= max_chars:
            return rendered

    return _clip_line(rendered, max_chars)


class GlobalContextError(ValueError):
    """Raised on invalid global context operations, symlink escapes, or size limit violations."""


class GlobalContextStore:
    """Manages Markdown global context files with atomic replacement and symlink rejection."""

    def __init__(
        self,
        olympus_home: Path | str,
        *,
        profile_max_chars: int = DEFAULT_PROFILE_MAX_CHARS,
        handoff_max_chars: int = DEFAULT_HANDOFF_MAX_CHARS,
        project_max_chars: int = DEFAULT_PROJECT_CONTEXT_MAX_CHARS,
    ) -> None:
        if profile_max_chars < 1 or handoff_max_chars < 1 or project_max_chars < 1:
            raise GlobalContextError("Context max_chars limits must be >= 1.")
        self.olympus_home = Path(olympus_home).expanduser().resolve()
        self.context_dir = self.olympus_home / "context"
        self.projects_dir = self.context_dir / "projects"
        self.locks_dir = self.context_dir / ".locks"
        self.profile_max_chars = profile_max_chars
        self.handoff_max_chars = handoff_max_chars
        self.project_max_chars = project_max_chars

    @property
    def profile_path(self) -> Path:
        return self.context_dir / "profile.md"

    @property
    def handoff_path(self) -> Path:
        return self.context_dir / "handoff.md"

    def project_context_path(self, slug: str) -> Path:
        try:
            validated = validate_project_slug(slug)
        except ProvisioningValidationError as exc:
            raise GlobalContextError(str(exc)) from exc
        target = self.projects_dir / f"{validated}.md"
        if target.parent != self.projects_dir:
            raise GlobalContextError(f"Invalid project context path for slug {slug!r}.")
        return target

    def _assert_no_symlinks(self, path: Path) -> None:
        """Reject symlinks along context directories and the target file itself."""
        dirs_to_check = [self.context_dir, self.locks_dir]
        if path.parent == self.projects_dir:
            dirs_to_check.append(self.projects_dir)
        for directory in dirs_to_check:
            if directory.is_symlink():
                raise GlobalContextError(
                    f"Context directory {directory} must not be a symbolic link."
                )
        if path.is_symlink():
            raise GlobalContextError(
                f"Context file {path} must not be a symbolic link."
            )

    @contextmanager
    def _document_lock(self, path: Path) -> Iterator[None]:
        """Serialize concurrent read-modify-write updates per context document."""
        self._assert_no_symlinks(path)
        self.locks_dir.mkdir(parents=True, exist_ok=True)
        self._assert_no_symlinks(path)
        lock_name = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:24] + ".lock"
        lock_path = self.locks_dir / lock_name
        if lock_path.is_symlink():
            raise GlobalContextError(f"Lock file {lock_path} must not be a symbolic link.")

        thread_lock = _thread_lock_for(path)
        with thread_lock:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _read_bounded(self, path: Path, *, max_chars: int | None) -> str:
        self._assert_no_symlinks(path)
        if not path.exists():
            return ""
        if not path.is_file():
            raise GlobalContextError(f"Context target {path} is not a regular file.")
        content = path.read_text(encoding="utf-8")
        if max_chars is not None and len(content) > max_chars:
            return content[:max_chars]
        return content

    @staticmethod
    def _atomic_write_text(path: Path, text: str) -> None:
        fd, tmp_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def _write_file_unlocked(
        self,
        path: Path,
        content: str,
        *,
        mode: ContextWriteMode,
        max_chars: int,
        backup_prev: bool,
    ) -> Path:
        self._assert_no_symlinks(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._assert_no_symlinks(path)

        existing = ""
        existed = path.exists()
        if existed:
            if not path.is_file():
                raise GlobalContextError(f"Context target {path} is not a regular file.")
            existing = path.read_text(encoding="utf-8")

        if mode == "append" and existing.strip():
            combined = existing.rstrip("\n") + "\n\n" + content.lstrip("\n")
        else:
            combined = content

        if len(combined) > max_chars:
            raise GlobalContextError(
                f"Context content length ({len(combined)} chars) exceeds limit ({max_chars} chars) "
                f"for {path.name}."
            )

        if backup_prev and existed:
            prev_path = path.with_name(f"{path.name}.prev")
            if prev_path.is_symlink():
                raise GlobalContextError(
                    f"Backup file {prev_path} must not be a symbolic link."
                )
            self._atomic_write_text(prev_path, existing)

        self._atomic_write_text(path, combined)
        return path

    def _write_file(
        self,
        path: Path,
        content: str,
        *,
        mode: ContextWriteMode,
        max_chars: int,
        backup_prev: bool,
    ) -> Path:
        if mode not in ("replace", "append"):
            raise GlobalContextError(f"Unsupported write mode {mode!r}; use 'replace' or 'append'.")
        if max_chars < 1:
            raise GlobalContextError("max_chars must be >= 1.")

        with self._document_lock(path):
            return self._write_file_unlocked(
                path,
                content,
                mode=mode,
                max_chars=max_chars,
                backup_prev=backup_prev,
            )

    # ---- Public API -------------------------------------------------------

    def read_profile(self, *, max_chars: int | None = None) -> str:
        limit = self.profile_max_chars if max_chars is None else max_chars
        return self._read_bounded(self.profile_path, max_chars=limit)

    def read_handoff(self, *, max_chars: int | None = None) -> str:
        limit = self.handoff_max_chars if max_chars is None else max_chars
        return self._read_bounded(self.handoff_path, max_chars=limit)

    def read_project_context(self, slug: str, *, max_chars: int | None = None) -> str:
        limit = self.project_max_chars if max_chars is None else max_chars
        return self._read_bounded(self.project_context_path(slug), max_chars=limit)

    def read_project_context_fresh(
        self,
        slug: str,
        *,
        max_chars: int = DEFAULT_FRESH_PROJECT_CONTEXT_MAX_CHARS,
    ) -> str:
        """Read ``projects/<slug>.md`` preserving Summary and newest deliveries/rulings."""
        if max_chars < 1:
            raise GlobalContextError("max_chars must be >= 1.")
        raw = self._read_bounded(self.project_context_path(slug), max_chars=self.project_max_chars)
        if not raw:
            return ""
        return extract_fresh_project_context(raw, max_chars=max_chars)

    def write_profile(
        self,
        content: str,
        *,
        mode: ContextWriteMode = "replace",
        max_chars: int | None = None,
    ) -> Path:
        limit = self.profile_max_chars if max_chars is None else max_chars
        return self._write_file(
            self.profile_path,
            content,
            mode=mode,
            max_chars=limit,
            backup_prev=True,
        )

    def write_handoff(
        self,
        content: str,
        *,
        mode: ContextWriteMode = "replace",
        max_chars: int | None = None,
    ) -> Path:
        limit = self.handoff_max_chars if max_chars is None else max_chars
        return self._write_file(
            self.handoff_path,
            content,
            mode=mode,
            max_chars=limit,
            backup_prev=True,
        )

    def write_project_context(
        self,
        slug: str,
        content: str,
        *,
        mode: ContextWriteMode = "replace",
        max_chars: int | None = None,
    ) -> Path:
        limit = self.project_max_chars if max_chars is None else max_chars
        return self._write_file(
            self.project_context_path(slug),
            content,
            mode=mode,
            max_chars=limit,
            backup_prev=False,
        )

    def render_project_context_seed(
        self,
        slug: str,
        *,
        name: str,
        root_path: Path | str,
        description: str = "",
    ) -> str:
        """Render and validate the initial Markdown template for a project context file."""
        path = self.project_context_path(slug)
        canonical_root = str(Path(root_path).expanduser().resolve())
        lines = [
            f"# {name.strip()}",
            "",
            f"- Slug: `{slug}`",
            f"- Root: `{canonical_root}`",
            "",
            "## Summary",
            "",
            description.strip() or "No summary recorded yet.",
            "",
        ]
        template = "\n".join(lines)
        if len(template) > self.project_max_chars:
            raise GlobalContextError(
                f"Context content length ({len(template)} chars) exceeds limit "
                f"({self.project_max_chars} chars) for {path.name}."
            )
        return template

    def ensure_project_context(
        self,
        slug: str,
        *,
        name: str,
        root_path: Path | str,
        description: str = "",
    ) -> tuple[Path, bool]:
        """Ensure context/projects/<slug>.md exists; returns (path, created)."""
        path = self.project_context_path(slug)
        template = self.render_project_context_seed(
            slug,
            name=name,
            root_path=root_path,
            description=description,
        )
        with self._document_lock(path):
            self._assert_no_symlinks(path)
            if path.exists():
                if not path.is_file():
                    raise GlobalContextError(f"Context target {path} is not a regular file.")
                return path, False
            self._write_file_unlocked(
                path,
                template,
                mode="replace",
                max_chars=self.project_max_chars,
                backup_prev=False,
            )
            return path, True

    def sync_project_context_heading(
        self,
        slug: str,
        *,
        old_name: str,
        new_name: str,
    ) -> bool:
        """Update the first H1 heading only when it exactly matches ``# <old_name>``."""
        path = self.project_context_path(slug)
        with self._document_lock(path):
            self._assert_no_symlinks(path)
            if not path.exists() or not path.is_file():
                return False
            content = path.read_text(encoding="utf-8")
            lines = content.splitlines(keepends=True)
            if not lines:
                return False
            first_line = lines[0]
            stripped_first = first_line.rstrip("\r\n")
            if stripped_first != f"# {old_name}" or new_name == old_name:
                return False
            line_ending = first_line[len(stripped_first) :]
            lines[0] = f"# {new_name}{line_ending}"
            self._write_file_unlocked(
                path,
                "".join(lines),
                mode="replace",
                max_chars=self.project_max_chars,
                backup_prev=False,
            )
            return True

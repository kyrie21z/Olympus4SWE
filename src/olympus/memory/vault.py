"""Nyx Vault: local-first 3-tier pure-Markdown context store under <olympus_home>/context/."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

from olympus.core.global_context import (
    ContextWriteMode,
    GlobalContextError,
    GlobalContextStore,
)
from olympus.core.provisioning_rules import (
    ProvisioningValidationError,
    validate_project_slug,
)
from olympus.memory.contracts import (
    LESSON_MAX_CHARS,
    PROFILE_RECOMMENDED_MAX_CHARS,
    LessonRecord,
    LessonScope,
    LessonSource,
    LessonStatus,
    NyxMemoryError,
    OverrideStatus,
    ZeusRulingOverride,
    assert_no_secrets,
    build_lesson_id,
    today_iso_date,
    utcnow_iso,
    validate_lesson_id,
)

_VAULT_THREAD_LOCKS_GUARD = threading.Lock()
_VAULT_THREAD_LOCKS: dict[str, threading.Lock] = {}


def _vault_thread_lock_for(path: Path) -> threading.Lock:
    key = str(path)
    with _VAULT_THREAD_LOCKS_GUARD:
        lock = _VAULT_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _VAULT_THREAD_LOCKS[key] = lock
        return lock


def render_lesson_markdown(record: LessonRecord) -> str:
    """Serialize a LessonRecord to deterministic YAML frontmatter + Markdown."""
    frontmatter: dict[str, Any] = {
        "id": record.lesson_id,
        "title": record.title,
        "status": record.status,
        "scope": record.scope,
        "project_slug": record.project_slug,
        "trigger": record.trigger,
        "rule": record.rule,
        "tags": list(record.tags),
        "source": record.source,
        "grounding_refs": list(record.grounding_refs),
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }
    if record.retired_at is not None:
        frontmatter["retired_at"] = record.retired_at
    if record.retired_reason is not None:
        frontmatter["retired_reason"] = record.retired_reason
    if record.deprecated_reason is not None:
        frontmatter["deprecated_reason"] = record.deprecated_reason
    if record.superseded_by is not None:
        frontmatter["superseded_by"] = record.superseded_by

    yaml_text = yaml.safe_dump(
        frontmatter,
        sort_keys=False,
        allow_unicode=True,
        width=100,
    ).strip()

    lines = [
        "---",
        yaml_text,
        "---",
        "",
        f"# {record.title}",
        "",
        f"- **ID**: `{record.lesson_id}`",
        f"- **Status**: `{record.status}`",
        f"- **Scope**: `{f'project:{record.project_slug}' if record.project_slug else 'global'}`",
        f"- **When**: {record.trigger}",
        f"- **Rule**: {record.rule}",
    ]
    if record.retired_reason:
        lines.append(f"- **Retired Reason**: {record.retired_reason}")
    if record.superseded_by:
        lines.append(f"- **Superseded By**: `{record.superseded_by}`")
    if record.body.strip():
        lines.extend(["", "## Notes", "", record.body.strip()])
    lines.append("")
    return "\n".join(lines)


def parse_lesson_markdown(text: str, *, expected_id: str | None = None) -> LessonRecord:
    """Parse a LessonRecord from YAML-frontmatter Markdown."""
    stripped = text.lstrip("\ufeff")
    if not stripped.startswith("---\n") and not stripped.startswith("---\r\n"):
        raise NyxMemoryError("Lesson file is missing YAML frontmatter header ('---').")

    lines = stripped.splitlines()
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].rstrip("\r") == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise NyxMemoryError("Lesson file frontmatter is not closed with '---'.")

    raw_yaml = "\n".join(lines[1:end_idx])
    try:
        meta = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise NyxMemoryError(f"Invalid YAML frontmatter in lesson file: {exc}") from exc
    if not isinstance(meta, dict):
        raise NyxMemoryError("Lesson frontmatter must be a YAML mapping.")

    lesson_id = str(meta.get("id") or meta.get("lesson_id") or "").strip()
    if expected_id is not None and lesson_id != expected_id:
        raise NyxMemoryError(
            f"Lesson frontmatter id {lesson_id!r} does not match filename id {expected_id!r}."
        )

    body_text = "\n".join(lines[end_idx + 1 :])
    notes_body = ""
    notes_marker = "\n## Notes\n"
    if notes_marker in body_text:
        notes_body = body_text.split(notes_marker, 1)[1].strip()

    raw_tags = meta.get("tags")
    if isinstance(raw_tags, str):
        parsed_tags = [raw_tags]
    elif isinstance(raw_tags, list):
        parsed_tags = [str(item) for item in raw_tags]
    else:
        parsed_tags = []

    raw_refs = meta.get("grounding_refs")
    if isinstance(raw_refs, str):
        parsed_refs = [raw_refs]
    elif isinstance(raw_refs, list):
        parsed_refs = [str(item) for item in raw_refs]
    else:
        parsed_refs = []

    raw_retired_at = meta.get("retired_at")
    parsed_retired_at = str(raw_retired_at) if raw_retired_at is not None else None
    raw_retired_reason = meta.get("retired_reason")
    raw_deprecated_reason = meta.get("deprecated_reason") or meta.get("deprecation_reason")
    parsed_retired_reason = str(raw_retired_reason) if raw_retired_reason is not None else None
    parsed_deprecated_reason = (
        str(raw_deprecated_reason) if raw_deprecated_reason is not None else None
    )

    try:
        return LessonRecord(
            lesson_id=lesson_id,
            title=str(meta.get("title") or ""),
            status=meta.get("status", "active"),
            scope=meta.get("scope", "global"),
            project_slug=meta.get("project_slug"),
            trigger=str(meta.get("trigger") or ""),
            rule=str(meta.get("rule") or ""),
            tags=parsed_tags,
            source=meta.get("source", "cli"),
            grounding_refs=parsed_refs,
            created_at=str(meta.get("created_at") or today_iso_date()),
            updated_at=str(meta.get("updated_at") or today_iso_date()),
            retired_at=parsed_retired_at,
            retired_reason=parsed_retired_reason,
            deprecated_reason=parsed_deprecated_reason,
            superseded_by=meta.get("superseded_by"),
            body=notes_body,
        )
    except Exception as exc:
        raise NyxMemoryError(f"Invalid lesson metadata: {exc}") from exc


class NyxVault:
    """Local-first, symlink-safe 3-tier Markdown context vault composing GlobalContextStore."""

    def __init__(
        self,
        olympus_home: Path | str,
        *,
        context_store: GlobalContextStore | None = None,
        lesson_max_chars: int = LESSON_MAX_CHARS,
    ) -> None:
        if lesson_max_chars < 200:
            raise NyxMemoryError("lesson_max_chars must be >= 200.")
        self.context_store = context_store or GlobalContextStore(olympus_home)
        self.olympus_home = self.context_store.olympus_home
        self.context_dir = self.context_store.context_dir
        self.projects_dir = self.context_store.projects_dir
        self.lessons_dir = self.context_dir / "lessons"
        self.index_dir = self.context_dir / ".index"
        self.dream_dir = self.context_dir / ".dream"
        self.locks_dir = self.context_store.locks_dir
        self.lesson_max_chars = lesson_max_chars

    @property
    def profile_path(self) -> Path:
        return self.context_store.profile_path

    @property
    def handoff_path(self) -> Path:
        return self.context_store.handoff_path

    @property
    def lessons_index_path(self) -> Path:
        return self.lessons_dir / "INDEX.md"

    @property
    def index_db_path(self) -> Path:
        return self.index_dir / "nyx_fts.sqlite"

    @property
    def overrides_path(self) -> Path:
        return self.context_dir / "overrides.jsonl"

    @property
    def dream_state_path(self) -> Path:
        return self.dream_dir / "state.json"

    @property
    def dream_runs_dir(self) -> Path:
        return self.dream_dir / "runs"

    def lesson_path(self, lesson_id: str) -> Path:
        validated = validate_lesson_id(lesson_id)
        target = self.lessons_dir / f"{validated}.md"
        if target.parent != self.lessons_dir:
            raise NyxMemoryError(f"Invalid lesson path for {lesson_id!r}.")
        return target

    def project_path(self, slug: str) -> Path:
        try:
            return self.context_store.project_context_path(slug)
        except GlobalContextError as exc:
            raise NyxMemoryError(str(exc)) from exc

    def _assert_no_symlinks(self, path: Path) -> None:
        dirs_to_check = [
            self.context_dir,
            self.projects_dir,
            self.locks_dir,
            self.lessons_dir,
            self.index_dir,
            self.dream_dir,
            self.dream_runs_dir,
        ]
        for directory in dirs_to_check:
            if directory.is_symlink():
                raise NyxMemoryError(
                    f"Nyx context directory {directory} must not be a symbolic link."
                )
        if path.is_symlink():
            raise NyxMemoryError(f"Nyx context file {path} must not be a symbolic link.")

    @contextmanager
    def _document_lock(self, path: Path) -> Iterator[None]:
        self._assert_no_symlinks(path)
        self.locks_dir.mkdir(parents=True, exist_ok=True)
        self._assert_no_symlinks(path)
        lock_name = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:24] + ".lock"
        lock_path = self.locks_dir / lock_name
        if lock_path.is_symlink():
            raise NyxMemoryError(f"Lock file {lock_path} must not be a symbolic link.")

        thread_lock = _vault_thread_lock_for(path)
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

    # ---- Tier 1 & Tier 2 wrappers (guarded with secret scanner) -----------

    def read_profile(self, *, max_chars: int | None = None) -> str:
        try:
            return self.context_store.read_profile(max_chars=max_chars)
        except GlobalContextError as exc:
            raise NyxMemoryError(str(exc)) from exc

    def write_profile(
        self,
        content: str,
        *,
        mode: ContextWriteMode = "replace",
        max_chars: int | None = None,
    ) -> Path:
        assert_no_secrets(content, context_label="profile.md")
        try:
            return self.context_store.write_profile(content, mode=mode, max_chars=max_chars)
        except GlobalContextError as exc:
            raise NyxMemoryError(str(exc)) from exc

    def read_handoff(self, *, max_chars: int | None = None) -> str:
        try:
            return self.context_store.read_handoff(max_chars=max_chars)
        except GlobalContextError as exc:
            raise NyxMemoryError(str(exc)) from exc

    def write_handoff(
        self,
        content: str,
        *,
        mode: ContextWriteMode = "replace",
        max_chars: int | None = None,
    ) -> Path:
        assert_no_secrets(content, context_label="handoff.md")
        try:
            return self.context_store.write_handoff(content, mode=mode, max_chars=max_chars)
        except GlobalContextError as exc:
            raise NyxMemoryError(str(exc)) from exc

    def read_project(self, slug: str, *, max_chars: int | None = None) -> str:
        try:
            return self.context_store.read_project_context(slug, max_chars=max_chars)
        except GlobalContextError as exc:
            raise NyxMemoryError(str(exc)) from exc

    def read_project_fresh(self, slug: str, *, max_chars: int = 2_000) -> str:
        try:
            return self.context_store.read_project_context_fresh(slug, max_chars=max_chars)
        except GlobalContextError as exc:
            raise NyxMemoryError(str(exc)) from exc

    def write_project(
        self,
        slug: str,
        content: str,
        *,
        mode: ContextWriteMode = "replace",
        max_chars: int | None = None,
    ) -> Path:
        assert_no_secrets(content, context_label=f"projects/{slug}.md")
        try:
            return self.context_store.write_project_context(
                slug,
                content,
                mode=mode,
                max_chars=max_chars,
            )
        except GlobalContextError as exc:
            raise NyxMemoryError(str(exc)) from exc

    def _update_context_doc_atomic(
        self,
        path: Path,
        transform: Callable[[str], str | None],
        *,
        context_label: str,
        max_chars: int,
        backup_prev: bool,
        on_committed: Callable[[], None] | None = None,
    ) -> tuple[bool, Path]:
        """Atomically read-modify-write a context Markdown document under its single lock."""
        try:
            with self.context_store._document_lock(path):
                existing = self.context_store._read_bounded(path, max_chars=None)
                updated = transform(existing)
                if updated is None or updated == existing:
                    return False, path
                assert_no_secrets(updated, context_label=context_label)
                self.context_store._write_file_unlocked(
                    path,
                    updated,
                    mode="replace",
                    max_chars=max_chars,
                    backup_prev=backup_prev,
                )
                if on_committed is not None:
                    on_committed()
                return True, path
        except GlobalContextError as exc:
            raise NyxMemoryError(str(exc)) from exc

    def update_profile_atomic(
        self,
        transform: Callable[[str], str | None],
        *,
        max_chars: int | None = None,
        on_committed: Callable[[], None] | None = None,
    ) -> tuple[bool, Path]:
        limit = self.context_store.profile_max_chars if max_chars is None else max_chars
        return self._update_context_doc_atomic(
            self.profile_path,
            transform,
            context_label="profile.md",
            max_chars=limit,
            backup_prev=True,
            on_committed=on_committed,
        )

    def update_handoff_atomic(
        self,
        transform: Callable[[str], str | None],
        *,
        max_chars: int | None = None,
        on_committed: Callable[[], None] | None = None,
    ) -> tuple[bool, Path]:
        limit = self.context_store.handoff_max_chars if max_chars is None else max_chars
        return self._update_context_doc_atomic(
            self.handoff_path,
            transform,
            context_label="handoff.md",
            max_chars=limit,
            backup_prev=True,
            on_committed=on_committed,
        )

    def update_project_atomic(
        self,
        slug: str,
        transform: Callable[[str], str | None],
        *,
        max_chars: int | None = None,
        on_committed: Callable[[], None] | None = None,
    ) -> tuple[bool, Path]:
        path = self.project_path(slug)
        limit = self.context_store.project_max_chars if max_chars is None else max_chars
        return self._update_context_doc_atomic(
            path,
            transform,
            context_label=f"projects/{slug}.md",
            max_chars=limit,
            backup_prev=False,
            on_committed=on_committed,
        )

    def list_project_slugs(self) -> list[str]:
        self._assert_no_symlinks(self.projects_dir)
        if not self.projects_dir.exists():
            return []
        slugs: list[str] = []
        for entry in sorted(self.projects_dir.iterdir()):
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.suffix != ".md" or entry.name.endswith(".md.prev"):
                continue
            try:
                slugs.append(validate_project_slug(entry.stem))
            except ProvisioningValidationError:
                continue
        return slugs

    # ---- Tier 3: Lessons (append/update/retire, NEVER delete) -------------

    def get_lesson(self, lesson_id: str) -> LessonRecord | None:
        path = self.lesson_path(lesson_id)
        self._assert_no_symlinks(path)
        if not path.exists():
            return None
        if not path.is_file():
            raise NyxMemoryError(f"Lesson target {path} is not a regular file.")
        return parse_lesson_markdown(
            path.read_text(encoding="utf-8"),
            expected_id=validate_lesson_id(lesson_id),
        )

    def list_lessons(
        self,
        *,
        status: LessonStatus | None = "active",
        project_slug: str | None = None,
        include_global: bool = True,
        global_only: bool = False,
    ) -> list[LessonRecord]:
        self._assert_no_symlinks(self.lessons_dir)
        if not self.lessons_dir.exists():
            return []

        normalized_slug: str | None = None
        if project_slug is not None and project_slug.strip():
            try:
                normalized_slug = validate_project_slug(project_slug)
            except ProvisioningValidationError as exc:
                raise NyxMemoryError(str(exc)) from exc

        records: list[LessonRecord] = []
        for entry in sorted(self.lessons_dir.iterdir()):
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.name == "INDEX.md" or entry.suffix != ".md":
                continue
            if not entry.stem.startswith("L-"):
                continue
            try:
                expected = validate_lesson_id(entry.stem)
                record = parse_lesson_markdown(
                    entry.read_text(encoding="utf-8"),
                    expected_id=expected,
                )
            except NyxMemoryError:
                continue
            if status is not None:
                if status == "archived":
                    if record.status not in ("archived", "retired"):
                        continue
                elif record.status != status:
                    continue
            if global_only:
                if record.scope != "global":
                    continue
            elif normalized_slug is not None:
                if record.scope == "project" and record.project_slug != normalized_slug:
                    continue
                if record.scope == "global" and not include_global:
                    continue
            records.append(record)

        records.sort(key=lambda r: (r.updated_at, r.lesson_id), reverse=True)
        return records

    def upsert_lesson(
        self,
        *,
        title: str,
        trigger: str,
        rule: str,
        lesson_id: str | None = None,
        project_slug: str | None = None,
        tags: list[str] | None = None,
        source: LessonSource = "cli",
        grounding_refs: list[str] | None = None,
        body: str = "",
        date_str: str | None = None,
    ) -> tuple[LessonRecord, Path]:
        """Create or update a Tier-3 lesson atomically, preserving history via .prev backup."""
        for candidate in (title, trigger, rule, body):
            if candidate:
                assert_no_secrets(candidate, context_label="lessons")
        today = date_str or today_iso_date()
        scope: LessonScope = "project" if (project_slug and project_slug.strip()) else "global"
        resolved_slug = project_slug.strip() if scope == "project" and project_slug else None
        resolved_id = (
            validate_lesson_id(lesson_id)
            if lesson_id is not None and lesson_id.strip()
            else build_lesson_id(title, date_str=today)
        )

        # Avoid silent overwrite if an auto-generated ID collides with a different title.
        if lesson_id is None:
            candidate_path = self.lesson_path(resolved_id)
            if candidate_path.exists():
                existing = self.get_lesson(resolved_id)
                if existing is not None and existing.title.strip().lower() != title.strip().lower():
                    suffix = hashlib.sha256(f"{title}:{trigger}".encode()).hexdigest()[:6]
                    base_slug = resolved_id[len("L-YYYYMMDD-") :][:52].rstrip("-")
                    resolved_id = validate_lesson_id(
                        f"{resolved_id[:11]}{base_slug}-{suffix}"
                    )

        path = self.lesson_path(resolved_id)
        with self._document_lock(self.lessons_index_path):
            with self._document_lock(path):
                self._assert_no_symlinks(path)
                self.lessons_dir.mkdir(parents=True, exist_ok=True)
                self._assert_no_symlinks(path)

                existing_record: LessonRecord | None = None
                existing_raw = ""
                if path.exists():
                    if not path.is_file():
                        raise NyxMemoryError(f"Lesson target {path} is not a regular file.")
                    existing_raw = path.read_text(encoding="utf-8")
                    existing_record = parse_lesson_markdown(existing_raw, expected_id=resolved_id)

                merged_refs = list(grounding_refs or [])
                if existing_record is not None:
                    for ref in existing_record.grounding_refs:
                        if ref not in merged_refs:
                            merged_refs.append(ref)

                try:
                    record = LessonRecord(
                        lesson_id=resolved_id,
                        title=title,
                        status="active",
                        scope=scope,
                        project_slug=resolved_slug,
                        trigger=trigger,
                        rule=rule,
                        tags=list(tags or (existing_record.tags if existing_record else [])),
                        source=source,
                        grounding_refs=merged_refs,
                        created_at=existing_record.created_at if existing_record else today,
                        updated_at=today,
                        retired_at=None,
                        retired_reason=None,
                        superseded_by=None,
                        body=(
                            body.strip()
                            if body
                            else (existing_record.body if existing_record else "")
                        ),
                    )
                except Exception as exc:
                    raise NyxMemoryError(f"Invalid lesson fields: {exc}") from exc

                rendered = render_lesson_markdown(record)
                assert_no_secrets(rendered, context_label=f"lessons/{resolved_id}.md")
                if len(rendered) > self.lesson_max_chars:
                    raise NyxMemoryError(
                        f"Lesson content length ({len(rendered)} chars) exceeds limit "
                        f"({self.lesson_max_chars} chars) for {resolved_id}."
                    )
                parse_lesson_markdown(rendered, expected_id=resolved_id)

                if existing_raw:
                    prev_path = path.with_name(f"{path.name}.prev")
                    if prev_path.is_symlink():
                        raise NyxMemoryError(
                            f"Backup file {prev_path} must not be a symbolic link."
                        )
                    self._atomic_write_text(prev_path, existing_raw)

                self._atomic_write_text(path, rendered)

            self._refresh_lessons_index_unlocked()
        return record, path

    def retire_lesson(
        self,
        lesson_id: str,
        *,
        reason: str,
        superseded_by: str | None = None,
        date_str: str | None = None,
    ) -> tuple[LessonRecord, Path]:
        """Retire a lesson in-place (status='retired'); lessons are never physically deleted."""
        cleaned_reason = reason.strip()
        if not cleaned_reason:
            raise NyxMemoryError("retire_lesson requires a non-empty reason.")
        assert_no_secrets(cleaned_reason, context_label=f"lessons/{lesson_id}.md")

        resolved_id = validate_lesson_id(lesson_id)
        today = date_str or today_iso_date()
        path = self.lesson_path(resolved_id)

        with self._document_lock(self.lessons_index_path):
            with self._document_lock(path):
                self._assert_no_symlinks(path)
                if not path.exists():
                    raise NyxMemoryError(f"Lesson {resolved_id!r} not found.")
                if not path.is_file():
                    raise NyxMemoryError(f"Lesson target {path} is not a regular file.")
                existing_raw = path.read_text(encoding="utf-8")
                existing = parse_lesson_markdown(existing_raw, expected_id=resolved_id)

                try:
                    retired = existing.model_copy(
                        update={
                            "status": "retired",
                            "updated_at": today,
                            "retired_at": today,
                            "retired_reason": cleaned_reason,
                            "superseded_by": (
                                validate_lesson_id(superseded_by)
                                if superseded_by and superseded_by.strip()
                                else None
                            ),
                        }
                    )
                    # Re-validate cross-field constraints (e.g. superseded_by != lesson_id).
                    retired = LessonRecord.model_validate(retired.model_dump())
                except Exception as exc:
                    raise NyxMemoryError(f"Cannot retire lesson {resolved_id!r}: {exc}") from exc

                rendered = render_lesson_markdown(retired)
                parse_lesson_markdown(rendered, expected_id=resolved_id)
                prev_path = path.with_name(f"{path.name}.prev")
                if prev_path.is_symlink():
                    raise NyxMemoryError(f"Backup file {prev_path} must not be a symbolic link.")
                self._atomic_write_text(prev_path, existing_raw)
                self._atomic_write_text(path, rendered)

            self._refresh_lessons_index_unlocked()
        return retired, path

    def _refresh_lessons_index_unlocked(self) -> Path:
        self._assert_no_symlinks(self.lessons_index_path)
        self.lessons_dir.mkdir(parents=True, exist_ok=True)
        all_lessons = self.list_lessons(status=None)
        active = [item for item in all_lessons if item.status == "active"]
        retired = [item for item in all_lessons if item.status in ("retired", "archived")]

        lines = [
            "# Nyx Lessons Index",
            "",
            f"- Active: {len(active)} | Retired: {len(retired)} "
            f"(retired lessons are retained for audit, never deleted)",
            "",
            "## Active Lessons",
            "",
        ]
        if not active:
            lines.append("(none recorded yet)")
        else:
            for item in active:
                scope_tag = f"project:{item.project_slug}" if item.project_slug else "global"
                tag_str = f" [{', '.join(item.tags)}]" if item.tags else ""
                lines.append(
                    f"- [`{item.lesson_id}`]({item.lesson_id}.md) "
                    f"({scope_tag}){tag_str} **{item.title}** — When: {item.trigger}"
                )
        lines.append("")
        self._atomic_write_text(self.lessons_index_path, "\n".join(lines))
        return self.lessons_index_path

    def refresh_lessons_index(self) -> Path:
        """Deterministically regenerate lessons/INDEX.md from on-disk lesson cards."""
        with self._document_lock(self.lessons_index_path):
            return self._refresh_lessons_index_unlocked()

    def profile_over_recommended_budget(self) -> bool:
        """Return True when profile.md exceeds the recommended hot-path budget (2,000 chars)."""
        return len(self.read_profile()) > PROFILE_RECOMMENDED_MAX_CHARS

    # ---- Ruling Override Log (Zeus Digest -> Nyx Dream FB-xx loop) --------

    def list_ruling_overrides(
        self,
        *,
        status: OverrideStatus | None = None,
    ) -> list[ZeusRulingOverride]:
        """Read recorded Zeus ruling overrides from overrides.jsonl without mutating disk."""
        self._assert_no_symlinks(self.overrides_path)
        if not self.overrides_path.exists():
            return []
        if not self.overrides_path.is_file():
            raise NyxMemoryError(
                f"Overrides log {self.overrides_path} is not a regular file."
            )

        records: list[ZeusRulingOverride] = []
        for raw_line in self.overrides_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
                item = ZeusRulingOverride.model_validate(payload)
            except Exception as exc:
                raise NyxMemoryError(
                    f"Corrupted entry in {self.overrides_path.name}: {exc}"
                ) from exc
            if status is not None and item.status != status:
                continue
            records.append(item)
        return records

    def record_ruling_override(
        self,
        *,
        escalation_id: str,
        user_reason: str,
        preferred_rule: str = "",
        project_slug: str | None = None,
        original_resolution_source: str | None = None,
        original_ruling: str = "",
        original_grounding_refs: Sequence[str] = (),
    ) -> tuple[ZeusRulingOverride, Path]:
        """Atomically persist a user override of a Zeus ruling to overrides.jsonl."""
        for text in (
            escalation_id,
            user_reason,
            preferred_rule,
            original_resolution_source or "",
            original_ruling,
            *(str(ref) for ref in original_grounding_refs),
        ):
            if text:
                assert_no_secrets(text, context_label="overrides.jsonl")

        cleaned_refs = [str(ref).strip() for ref in original_grounding_refs if str(ref).strip()]
        try:
            record = ZeusRulingOverride(
                escalation_id=escalation_id,
                project_slug=project_slug,
                original_resolution_source=original_resolution_source,
                original_ruling=original_ruling.strip()[:600],
                original_grounding_refs=cleaned_refs[:16],
                user_reason=user_reason,
                preferred_rule=preferred_rule.strip(),
            )
        except Exception as exc:
            raise NyxMemoryError(f"Invalid ruling override fields: {exc}") from exc

        with self._document_lock(self.overrides_path):
            self._assert_no_symlinks(self.overrides_path)
            self.context_dir.mkdir(parents=True, exist_ok=True)
            existing = self.list_ruling_overrides(status=None)
            existing.append(record)
            serialized = (
                "\n".join(item.model_dump_json() for item in existing) + "\n"
            )
            self._atomic_write_text(self.overrides_path, serialized)
        return record, self.overrides_path

    def mark_overrides_processed(
        self,
        override_ids: Sequence[str],
        *,
        dream_id: str,
    ) -> int:
        """Atomically transition processed override IDs from 'pending' to 'processed'."""
        target_ids = {str(oid).strip() for oid in override_ids if str(oid).strip()}
        if not target_ids:
            return 0
        with self._document_lock(self.overrides_path):
            self._assert_no_symlinks(self.overrides_path)
            if not self.overrides_path.exists():
                return 0
            existing = self.list_ruling_overrides(status=None)
            now = utcnow_iso()
            updated_count = 0
            rewritten: list[ZeusRulingOverride] = []
            for item in existing:
                if item.override_id in target_ids and item.status != "processed":
                    rewritten.append(
                        item.model_copy(
                            update={
                                "status": "processed",
                                "processed_at": now,
                                "processed_dream_id": dream_id,
                            }
                        )
                    )
                    updated_count += 1
                else:
                    rewritten.append(item)
            if updated_count > 0:
                serialized = (
                    "\n".join(item.model_dump_json() for item in rewritten) + "\n"
                )
                self._atomic_write_text(self.overrides_path, serialized)
            return updated_count

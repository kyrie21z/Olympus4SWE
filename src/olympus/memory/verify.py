"""Deterministic verify_memory gate and atomic Vault snapshot/rollback for Nyx Dream."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from olympus.core.provisioning_rules import (
    ProvisioningValidationError,
    validate_project_slug,
)
from olympus.memory.contracts import (
    PROFILE_RECOMMENDED_MAX_CHARS,
    LessonRecord,
    MemorySecretLeakError,
    MemoryVerificationReport,
    NyxMemoryError,
    VerificationIssue,
    assert_no_secrets,
    validate_lesson_id,
)
from olympus.memory.vault import NyxVault, parse_lesson_markdown

_RELATIVE_DATE_RE = re.compile(
    r"(?:\b(?:today|yesterday|tomorrow)\b|今天|昨天|明天)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class VaultSnapshot:
    """In-memory byte snapshot of all Markdown truth files under NyxVault for atomic rollback."""

    profile_bytes: bytes | None
    handoff_bytes: bytes | None
    project_files: dict[str, bytes]
    lesson_files: dict[str, bytes]
    lessons_index_bytes: bytes | None
    lesson_ids: frozenset[str]


def capture_vault_snapshot(vault: NyxVault) -> VaultSnapshot:
    """Capture exact raw bytes of every Markdown truth file prior to consolidation."""
    vault._assert_no_symlinks(vault.context_dir)

    profile_bytes: bytes | None = None
    if vault.profile_path.exists():
        vault._assert_no_symlinks(vault.profile_path)
        if not vault.profile_path.is_file():
            raise NyxMemoryError(f"Profile target {vault.profile_path} is not a regular file.")
        profile_bytes = vault.profile_path.read_bytes()

    handoff_bytes: bytes | None = None
    if vault.handoff_path.exists():
        vault._assert_no_symlinks(vault.handoff_path)
        if not vault.handoff_path.is_file():
            raise NyxMemoryError(f"Handoff target {vault.handoff_path} is not a regular file.")
        handoff_bytes = vault.handoff_path.read_bytes()

    project_files: dict[str, bytes] = {}
    if vault.projects_dir.exists():
        vault._assert_no_symlinks(vault.projects_dir)
        for entry in sorted(vault.projects_dir.iterdir()):
            if entry.is_symlink():
                raise NyxMemoryError(f"Project context file {entry} must not be a symbolic link.")
            if entry.is_file() and entry.suffix == ".md":
                project_files[entry.name] = entry.read_bytes()

    lesson_files: dict[str, bytes] = {}
    lesson_ids: set[str] = set()
    lessons_index_bytes: bytes | None = None
    if vault.lessons_dir.exists():
        vault._assert_no_symlinks(vault.lessons_dir)
        for entry in sorted(vault.lessons_dir.iterdir()):
            if entry.is_symlink():
                raise NyxMemoryError(f"Lesson file {entry} must not be a symbolic link.")
            if not entry.is_file():
                continue
            if entry.name == "INDEX.md":
                lessons_index_bytes = entry.read_bytes()
            elif entry.suffix == ".md" and entry.stem.startswith("L-"):
                lesson_files[entry.name] = entry.read_bytes()
                lesson_ids.add(entry.stem)

    return VaultSnapshot(
        profile_bytes=profile_bytes,
        handoff_bytes=handoff_bytes,
        project_files=project_files,
        lesson_files=lesson_files,
        lessons_index_bytes=lessons_index_bytes,
        lesson_ids=frozenset(lesson_ids),
    )


def _restore_single_file(vault: NyxVault, path: Path, content: bytes | None) -> None:
    vault._assert_no_symlinks(path)
    if content is None:
        if path.exists() and path.is_file():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    vault._atomic_write_text(path, content.decode("utf-8"))


def restore_vault_snapshot(vault: NyxVault, snapshot: VaultSnapshot) -> None:
    """Atomically restore NyxVault Markdown truth to a previously captured VaultSnapshot."""
    vault._assert_no_symlinks(vault.context_dir)

    _restore_single_file(vault, vault.profile_path, snapshot.profile_bytes)
    _restore_single_file(vault, vault.handoff_path, snapshot.handoff_bytes)

    if vault.projects_dir.exists():
        vault._assert_no_symlinks(vault.projects_dir)
        for entry in sorted(vault.projects_dir.iterdir()):
            if entry.is_symlink():
                raise NyxMemoryError(f"Project context file {entry} must not be a symbolic link.")
            if (
                entry.is_file()
                and entry.suffix == ".md"
                and entry.name not in snapshot.project_files
            ):
                entry.unlink()
    for name, raw in snapshot.project_files.items():
        _restore_single_file(vault, vault.projects_dir / name, raw)

    if vault.lessons_dir.exists():
        vault._assert_no_symlinks(vault.lessons_dir)
        for entry in sorted(vault.lessons_dir.iterdir()):
            if entry.is_symlink():
                raise NyxMemoryError(f"Lesson file {entry} must not be a symbolic link.")
            if (
                entry.is_file()
                and entry.suffix == ".md"
                and entry.name != "INDEX.md"
                and entry.name not in snapshot.lesson_files
            ):
                entry.unlink()
    for name, raw in snapshot.lesson_files.items():
        _restore_single_file(vault, vault.lessons_dir / name, raw)
    _restore_single_file(vault, vault.lessons_index_path, snapshot.lessons_index_bytes)


def verify_vault(
    vault: NyxVault,
    *,
    baseline_lesson_ids: Collection[str] | None = None,
    strict_profile_budget: bool = False,
) -> MemoryVerificationReport:
    """Deterministically verify NyxVault integrity, budgets, secrets, and non-deletion rules."""
    errors: list[VerificationIssue] = []
    warnings: list[VerificationIssue] = []
    checked_files = 0
    profile_chars = 0

    try:
        vault._assert_no_symlinks(vault.context_dir)
    except NyxMemoryError as exc:
        errors.append(
            VerificationIssue(
                severity="error",
                code="symlink_violation",
                path=str(vault.context_dir),
                message=str(exc),
            )
        )
        return MemoryVerificationReport(
            passed=False,
            checked_files=0,
            errors=errors,
            warnings=warnings,
        )

    # 1. Verify profile.md
    if vault.profile_path.exists():
        checked_files += 1
        if vault.profile_path.is_symlink():
            errors.append(
                VerificationIssue(
                    severity="error",
                    code="symlink_violation",
                    path=str(vault.profile_path),
                    message="profile.md must not be a symbolic link.",
                )
            )
        elif not vault.profile_path.is_file():
            errors.append(
                VerificationIssue(
                    severity="error",
                    code="invalid_file_type",
                    path=str(vault.profile_path),
                    message="profile.md is not a regular file.",
                )
            )
        else:
            profile_text = vault.profile_path.read_text(encoding="utf-8")
            profile_chars = len(profile_text)
            try:
                assert_no_secrets(profile_text, context_label="profile.md")
            except MemorySecretLeakError as exc:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="secret_leak",
                        path=str(vault.profile_path),
                        message=str(exc),
                    )
                )
            hard_limit = vault.context_store.profile_max_chars
            if profile_chars > hard_limit:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="profile_hard_budget_exceeded",
                        path=str(vault.profile_path),
                        message=(
                            f"profile.md ({profile_chars} chars) exceeds hard limit "
                            f"({hard_limit} chars)."
                        ),
                    )
                )
            elif profile_chars > PROFILE_RECOMMENDED_MAX_CHARS:
                issue = VerificationIssue(
                    severity="error" if strict_profile_budget else "warning",
                    code="profile_recommended_budget_exceeded",
                    path=str(vault.profile_path),
                    message=(
                        f"profile.md ({profile_chars} chars) exceeds recommended "
                        f"hot-path budget ({PROFILE_RECOMMENDED_MAX_CHARS} chars)."
                    ),
                )
                if strict_profile_budget:
                    errors.append(issue)
                else:
                    warnings.append(issue)

    # 2. Verify handoff.md
    if vault.handoff_path.exists():
        checked_files += 1
        if vault.handoff_path.is_symlink():
            errors.append(
                VerificationIssue(
                    severity="error",
                    code="symlink_violation",
                    path=str(vault.handoff_path),
                    message="handoff.md must not be a symbolic link.",
                )
            )
        elif vault.handoff_path.is_file():
            handoff_text = vault.handoff_path.read_text(encoding="utf-8")
            try:
                assert_no_secrets(handoff_text, context_label="handoff.md")
            except MemorySecretLeakError as exc:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="secret_leak",
                        path=str(vault.handoff_path),
                        message=str(exc),
                    )
                )
            if len(handoff_text) > vault.context_store.handoff_max_chars:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="handoff_budget_exceeded",
                        path=str(vault.handoff_path),
                        message=(
                            f"handoff.md ({len(handoff_text)} chars) exceeds hard limit "
                            f"({vault.context_store.handoff_max_chars} chars)."
                        ),
                    )
                )

    # 3. Verify projects/<slug>.md
    if vault.projects_dir.exists():
        for entry in sorted(vault.projects_dir.iterdir()):
            if entry.is_symlink():
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="symlink_violation",
                        path=str(entry),
                        message=f"Project context file {entry.name} must not be a symbolic link.",
                    )
                )
                continue
            if not entry.is_file() or entry.suffix != ".md":
                continue
            checked_files += 1
            try:
                validate_project_slug(entry.stem)
            except ProvisioningValidationError as exc:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="invalid_project_slug",
                        path=str(entry),
                        message=str(exc),
                    )
                )
            text = entry.read_text(encoding="utf-8")
            try:
                assert_no_secrets(text, context_label=f"projects/{entry.name}")
            except MemorySecretLeakError as exc:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="secret_leak",
                        path=str(entry),
                        message=str(exc),
                    )
                )
            if len(text) > vault.context_store.project_max_chars:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="project_budget_exceeded",
                        path=str(entry),
                        message=(
                            f"projects/{entry.name} ({len(text)} chars) exceeds limit "
                            f"({vault.context_store.project_max_chars} chars)."
                        ),
                    )
                )

    # 4. Verify lessons/L-*.md & INDEX.md
    parsed_lessons: dict[str, LessonRecord] = {}
    present_lesson_ids: set[str] = set()
    if vault.lessons_dir.exists():
        for entry in sorted(vault.lessons_dir.iterdir()):
            if entry.is_symlink():
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="symlink_violation",
                        path=str(entry),
                        message=f"Lesson file {entry.name} must not be a symbolic link.",
                    )
                )
                continue
            if not entry.is_file() or entry.suffix != ".md" or entry.name == "INDEX.md":
                continue
            if not entry.stem.startswith("L-"):
                continue
            checked_files += 1
            present_lesson_ids.add(entry.stem)
            raw = entry.read_text(encoding="utf-8")
            try:
                assert_no_secrets(raw, context_label=f"lessons/{entry.name}")
            except MemorySecretLeakError as exc:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="secret_leak",
                        path=str(entry),
                        message=str(exc),
                    )
                )
            if len(raw) > vault.lesson_max_chars:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="lesson_budget_exceeded",
                        path=str(entry),
                        message=(
                            f"lessons/{entry.name} ({len(raw)} chars) exceeds limit "
                            f"({vault.lesson_max_chars} chars)."
                        ),
                    )
                )
            try:
                expected_id = validate_lesson_id(entry.stem)
                record = parse_lesson_markdown(raw, expected_id=expected_id)
            except NyxMemoryError as exc:
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="invalid_lesson_markdown",
                        path=str(entry),
                        message=str(exc),
                    )
                )
                continue

            parsed_lessons[record.lesson_id] = record
            if record.status == "retired" and not (record.retired_reason or "").strip():
                errors.append(
                    VerificationIssue(
                        severity="error",
                        code="missing_retired_reason",
                        path=str(entry),
                        message=f"Retired lesson {record.lesson_id} is missing retired_reason.",
                    )
                )
            if record.status == "active" and (
                _RELATIVE_DATE_RE.search(record.trigger) or _RELATIVE_DATE_RE.search(record.rule)
            ):
                warnings.append(
                    VerificationIssue(
                        severity="warning",
                        code="relative_temporal_reference",
                        path=str(entry),
                        message=(
                            f"Lesson {record.lesson_id} contains a relative date word; "
                            "prefer explicit YYYY-MM-DD dates."
                        ),
                    )
                )

    # 5. Cross-lesson checks: non-deletion & superseded_by existence
    if baseline_lesson_ids is not None:
        missing = sorted(set(baseline_lesson_ids) - present_lesson_ids)
        for missing_id in missing:
            errors.append(
                VerificationIssue(
                    severity="error",
                    code="lesson_deleted",
                    path=str(vault.lessons_dir / f"{missing_id}.md"),
                    message=(
                        f"Lesson {missing_id} was deleted; Nyx lessons must only be retired, "
                        "never physically removed."
                    ),
                )
            )

    for lesson in parsed_lessons.values():
        if lesson.superseded_by and lesson.superseded_by not in present_lesson_ids:
            errors.append(
                VerificationIssue(
                    severity="error",
                    code="dangling_superseded_by",
                    path=str(vault.lesson_path(lesson.lesson_id)),
                    message=(
                        f"Lesson {lesson.lesson_id} references missing superseded_by "
                        f"{lesson.superseded_by!r}."
                    ),
                )
            )

    # 6. Verify lessons/INDEX.md lists all active lessons
    active_ids = sorted(
        item.lesson_id for item in parsed_lessons.values() if item.status == "active"
    )
    retired_count = sum(1 for item in parsed_lessons.values() if item.status == "retired")
    if parsed_lessons:
        if not vault.lessons_index_path.is_file():
            errors.append(
                VerificationIssue(
                    severity="error",
                    code="missing_lessons_index",
                    path=str(vault.lessons_index_path),
                    message="lessons/INDEX.md is missing while lesson files exist.",
                )
            )
        else:
            checked_files += 1
            index_text = vault.lessons_index_path.read_text(encoding="utf-8")
            for active_id in active_ids:
                if active_id not in index_text:
                    errors.append(
                        VerificationIssue(
                            severity="error",
                            code="stale_lessons_index",
                            path=str(vault.lessons_index_path),
                            message=f"Active lesson {active_id} is missing from lessons/INDEX.md.",
                        )
                    )

    return MemoryVerificationReport(
        passed=len(errors) == 0,
        checked_files=checked_files,
        active_lessons=len(active_ids),
        retired_lessons=retired_count,
        profile_chars=profile_chars,
        errors=errors,
        warnings=warnings,
    )

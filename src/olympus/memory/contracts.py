"""Pure Pydantic contracts, budget constants, and secret guards for Nyx memory."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from olympus.core.contracts import StrictModel
from olympus.core.provisioning_rules import (
    ProvisioningValidationError,
    validate_project_slug,
)

LessonStatus = Literal["active", "retired"]
LessonScope = Literal["global", "project"]
LessonSource = Literal["user_feedback", "zeus_hotpath", "hermes_signal", "cli", "nyx_dream"]
MemoryDocumentKind = Literal["profile", "project", "lesson"]

PROFILE_RECOMMENDED_MAX_CHARS = 2_000
LESSON_MAX_CHARS = 4_000
RECALL_DEFAULT_MAX_CHARS = 1_800
INDEX_MAX_LESSONS = 500

LESSON_ID_RE = re.compile(r"^L-\d{8}-[a-z0-9][a-z0-9-]{1,62}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key_block",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    (
        "openai_or_anthropic_key",
        re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "github_token",
        re.compile(r"\b(?:(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    ),
    (
        "aws_access_key_id",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    (
        "slack_token",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    ),
    (
        "google_api_key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ),
)


class NyxMemoryError(ValueError):
    """Raised on invalid Nyx memory operations, schema violations, or filesystem guard failures."""


class MemorySecretLeakError(NyxMemoryError):
    """Raised when deterministic pre-write scanning detects a secret credential in memory text."""


def today_iso_date() -> str:
    """Return today's UTC date formatted as YYYY-MM-DD."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


def assert_no_secrets(text: str, *, context_label: str = "memory") -> None:
    """Deterministically reject high-confidence secret credentials before writing memory files."""
    if not text:
        return
    for rule_name, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            raise MemorySecretLeakError(
                f"Blocked write to {context_label}: detected potential secret ({rule_name}). "
                "Remove credentials or tokens before persisting to Nyx context."
            )


def validate_lesson_id(lesson_id: str) -> str:
    """Validate and return a canonical Lesson ID (`L-YYYYMMDD-<slug>`)."""
    cleaned = lesson_id.strip()
    if not LESSON_ID_RE.match(cleaned):
        raise NyxMemoryError(
            f"Invalid lesson_id {lesson_id!r}; expected format 'L-YYYYMMDD-<kebab-slug>'."
        )
    return cleaned


def slugify_lesson_topic(text: str, *, max_len: int = 44) -> str:
    """Derive a deterministic kebab-case ASCII slug from an arbitrary (ASCII or CJK) topic."""
    lowered = text.strip().lower()
    ascii_tokens = re.findall(r"[a-z0-9]+", lowered)
    joined = "-".join(ascii_tokens)
    joined = re.sub(r"-{2,}", "-", joined).strip("-")
    if len(joined) >= 2:
        slug = joined[:max_len].rstrip("-")
        if len(slug) >= 2 and slug[0].isalnum():
            return slug
    digest = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:10]
    return f"note-{digest}"


def build_lesson_id(title_or_topic: str, *, date_str: str | None = None) -> str:
    """Construct a valid canonical lesson ID (`L-YYYYMMDD-<slug>`)."""
    resolved_date = date_str or today_iso_date()
    if not ISO_DATE_RE.match(resolved_date):
        raise NyxMemoryError(f"Invalid ISO date {resolved_date!r}; expected YYYY-MM-DD.")
    compact_date = resolved_date.replace("-", "")
    slug = slugify_lesson_topic(title_or_topic)
    return validate_lesson_id(f"L-{compact_date}-{slug}")


def _normalize_tags(raw_tags: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_tags:
        candidate = re.sub(r"\s+", "-", str(item).strip().lower())
        candidate = re.sub(r"[^a-z0-9_-]", "", candidate).strip("-_")
        if not candidate or not _TAG_RE.match(candidate):
            continue
        if candidate not in seen:
            seen.add(candidate)
            normalized.append(candidate)
        if len(normalized) >= 12:
            break
    return normalized


class LessonRecord(StrictModel):
    """Canonical structured contract for one Nyx Tier-3 lesson card."""

    lesson_id: str
    title: str = Field(..., min_length=1, max_length=140)
    status: LessonStatus = "active"
    scope: LessonScope = "global"
    project_slug: str | None = None
    trigger: str = Field(..., min_length=1, max_length=300)
    rule: str = Field(..., min_length=1, max_length=600)
    tags: list[str] = Field(default_factory=list)
    source: LessonSource = "cli"
    grounding_refs: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=today_iso_date)
    updated_at: str = Field(default_factory=today_iso_date)
    retired_at: str | None = None
    retired_reason: str | None = None
    superseded_by: str | None = None
    body: str = ""

    @field_validator("lesson_id")
    @classmethod
    def _validate_lesson_id(cls, value: str) -> str:
        return validate_lesson_id(value)

    @field_validator("title", "trigger", "rule")
    @classmethod
    def _strip_required_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must be a non-empty string.")
        return cleaned

    @field_validator("created_at", "updated_at")
    @classmethod
    def _validate_iso_date(cls, value: str) -> str:
        cleaned = value.strip()
        if not ISO_DATE_RE.match(cleaned):
            raise ValueError(f"Expected YYYY-MM-DD date, got {value!r}.")
        return cleaned

    @field_validator("retired_at")
    @classmethod
    def _validate_retired_at(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not ISO_DATE_RE.match(cleaned):
            raise ValueError(f"Expected YYYY-MM-DD retired_at date, got {value!r}.")
        return cleaned

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        return _normalize_tags(value)

    @field_validator("grounding_refs")
    @classmethod
    def _clean_refs(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            ref = str(item).strip()
            if ref and ref not in seen:
                seen.add(ref)
                cleaned.append(ref)
            if len(cleaned) >= 16:
                break
        return cleaned

    @field_validator("superseded_by")
    @classmethod
    def _validate_superseded_by(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_lesson_id(cleaned)

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> LessonRecord:
        if self.scope == "project":
            if not self.project_slug or not self.project_slug.strip():
                raise ValueError("project_slug is required when scope='project'.")
            try:
                self.project_slug = validate_project_slug(self.project_slug)
            except ProvisioningValidationError as exc:
                raise ValueError(str(exc)) from exc
        else:
            if self.project_slug is not None and self.project_slug.strip():
                raise ValueError("project_slug must be omitted when scope='global'.")
            self.project_slug = None

        if self.superseded_by is not None and self.superseded_by == self.lesson_id:
            raise ValueError("superseded_by must not reference the lesson itself.")

        return self

    @property
    def citation(self) -> str:
        """Canonical grounding citation token recognized by escalation gating."""
        return f"lesson:{self.lesson_id}"


class MemorySearchHit(StrictModel):
    """Single ranked hit returned by Nyx local search/recall."""

    doc_id: str
    kind: MemoryDocumentKind
    title: str
    path: str
    project_slug: str | None = None
    status: str = "active"
    score: float
    snippet: str
    trigger: str = ""
    rule: str = ""
    tags: list[str] = Field(default_factory=list)
    citation: str = ""


class RecallBundle(StrictModel):
    """Budget-capped context bundle recalled for Zeus or Hermes hot-path prompts."""

    query: str = ""
    project_slug: str | None = None
    profile_snippet: str = ""
    project_snippet: str = ""
    lessons: list[MemorySearchHit] = Field(default_factory=list)
    total_chars: int = 0
    truncated: bool = False

    def rendered_lessons_markdown(self, *, max_chars: int = RECALL_DEFAULT_MAX_CHARS) -> str:
        """Render recalled lessons as compact, citation-tagged Markdown within max_chars."""
        if not self.lessons or max_chars < 1:
            return ""
        lines: list[str] = []
        used = 0
        for hit in self.lessons:
            cite = hit.citation or hit.doc_id
            scope_tag = f"project:{hit.project_slug}" if hit.project_slug else "global"
            if hit.trigger and hit.rule:
                entry = (
                    f"- `[{cite}]` ({scope_tag}) **{hit.title}** — "
                    f"When: {hit.trigger} -> {hit.rule}"
                )
            else:
                entry = f"- `[{cite}]` ({scope_tag}) **{hit.title}**: {hit.snippet}"
            sep = 1 if lines else 0
            if used + sep + len(entry) > max_chars:
                remaining = max_chars - used - sep
                if remaining >= 48:
                    lines.append(entry[: remaining - 3].rstrip() + "...")
                break
            lines.append(entry)
            used += sep + len(entry)
        return "\n".join(lines)


class VaultStatus(StrictModel):
    """Deterministic snapshot of Nyx Vault storage, budget pressure, and index health."""

    olympus_home: str
    context_dir: str
    profile_exists: bool
    profile_chars: int
    profile_recommended_max_chars: int = PROFILE_RECOMMENDED_MAX_CHARS
    profile_over_recommended: bool
    handoff_exists: bool
    handoff_chars: int
    project_count: int
    project_slugs: list[str] = Field(default_factory=list)
    active_lessons: int
    retired_lessons: int
    index_path: str
    index_exists: bool
    index_backend: str = "unknown"
    indexed_docs: int = 0

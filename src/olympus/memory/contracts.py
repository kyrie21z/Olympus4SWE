"""Pure Pydantic contracts, budget constants, and secret guards for Nyx memory."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import Field, field_validator, model_validator

from olympus.core.contracts import StrictModel
from olympus.core.provisioning_rules import (
    ProvisioningValidationError,
    validate_project_slug,
)

LessonStatus = Literal["active", "stale", "archived", "retired"]
LifecycleStatus = Literal["active", "stale", "archived"]
LessonScope = Literal["global", "project"]
LessonLayerClass = Literal["product_or_ruling", "coding_or_toolchain", "general"]
LessonSource = Literal[
    "user_feedback",
    "zeus_hotpath",
    "hermes_signal",
    "cli",
    "nyx_dream",
    "argus_red_to_green",
]
MemoryDocumentKind = Literal["profile", "project", "lesson", "transcript"]
RetrievalSource = Literal["memory", "transcripts"]
RetrievalMode = Literal["fts5", "grep", "vector", "signature", "bm25", "bge_uds"]
PreTurnRecallScope = Literal["zeus", "council", "hermes", "worker", "verifier", "argus"]
PreTurnRecallMode = Literal[
    "hybrid_3ch",
    "offline_2ch",
    "skipped_trivial",
    "skipped_duplicate",
    "skipped_empty",
    "denied_role",
]
RetrievalGateReason = Literal[
    "open_escalations",
    "retrospective_cue",
    "high_relevance_hit",
    "explicit_query",
    "skipped_low_signal",
    "empty_vault",
]
OverrideStatus = Literal["pending", "processed"]
DreamSignalKind = Literal[
    "zeus_override",
    "escalation_profile_suggestion",
    "escalation_user_ruling",
    "approval_rejection",
    "user_feedback",
]
FeedbackTriageDisposition = Literal[
    "memory_update",
    "already_resolved",
    "engineering_proposal",
    "false_positive",
]
VerificationSeverity = Literal["error", "warning"]
DreamRunStatus = Literal["applied", "dry_run", "rolled_back", "no_changes"]

PROFILE_RECOMMENDED_MAX_CHARS = 2_000
LESSON_MAX_CHARS = 4_000
RECALL_DEFAULT_MAX_CHARS = 1_800
INDEX_MAX_LESSONS = 500
MAX_RECENT_VERIFIED_DELIVERIES = 5
MAX_RULING_PREFERENCES = 5
ALIGN_NYX_CONTEXT_DEFAULT_MAX_CHARS = 2_000
ALIGN_NYX_PROFILE_DEFAULT_MAX_CHARS = 600
ALIGN_NYX_DEFAULT_MAX_LESSONS = 3
WORKER_NYX_DEFAULT_MAX_LESSONS = 2
WORKER_NYX_DEFAULT_MAX_CHARS = 800

LESSON_ID_RE = re.compile(r"^L-\d{8}-[a-z0-9][a-z0-9-]{1,62}$")
DREAM_ID_RE = re.compile(r"^dream-[a-z0-9][a-z0-9-]{1,62}$")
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


def redact_secrets(text: str) -> str:
    """Deterministically redact high-confidence secret credentials from untrusted/log text."""
    if not text:
        return text
    sanitized = text
    for _, pattern in _SECRET_PATTERNS:
        sanitized = pattern.sub("[REDACTED_SECRET]", sanitized)
    return sanitized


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
    deprecated_reason: str | None = None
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


_COUNCIL_PRESERVE_TAGS: frozenset[str] = frozenset(
    {
        "override",
        "ruling",
        "user_ruling",
        "user-ruling",
        "product",
        "ux",
        "ui",
        "requirement",
        "requirements",
        "spec",
        "goalspec",
        "goal-spec",
        "business",
        "business-rule",
        "business_rule",
        "domain",
        "policy",
        "redline",
        "product-redline",
        "architecture-redline",
        "preference",
        "user_preference",
        "user-preference",
        "workflow-policy",
    }
)

_COUNCIL_PRESERVE_TEXT_RE = re.compile(
    r"(?:"
    r"(?<![a-z0-9_])(?:user\s+override|user\s+ruling|human\s+ruling|"
    r"product\s+redline|architecture\s+redline)(?![a-z0-9_])"
    r"|用户裁决|产品红线|架构红线"
    r")",
    re.IGNORECASE,
)

_CODING_TOOLCHAIN_TAGS: frozenset[str] = frozenset(
    {
        "coding",
        "code",
        "toolchain",
        "harness",
        "git",
        "worktree",
        "diff_gate",
        "diff-gate",
        "sqlite",
        "build",
        "build-script",
        "build_script",
        "test-runner",
        "test_runner",
        "pytest",
        "ruff",
        "mypy",
        "pnpm",
        "npm",
        "vite",
        "eslint",
        "tsc",
        "sandbox",
        "bwrap",
        "shell",
        "cli",
        "ci",
        "docker",
        "uv",
        "pip",
        "argus",
        "red-to-green",
        "red_to_green",
        "implementation",
        "impl",
        "refactor",
        "lint",
        "typecheck",
        "packaging",
        "env",
        "runtime",
    }
)

_CODING_TOOLCHAIN_TEXT_RE = re.compile(
    r"(?:"
    r"(?<![a-z0-9_])(?:"
    r"pytest|ruff|mypy|pnpm|npm|vite|eslint|tsc|uv\s+run|"
    r"git\s+worktree|worktree|diff_gate|diff-gate|bwrap|bubblewrap|"
    r"sqlite3?|wal\s+mode|pragma|subprocess|traceback|"
    r"dockerfile|makefile|pyproject\.toml|package\.json|tsconfig\.json|"
    r"test[- ]runner|build[- ]script|sandbox|harness|symlink|monkeypatch|"
    r"circular\s+import|import\s+cycle"
    r")(?![a-z0-9_])"
    r"|工具链|构建脚本|测试运行器|沙盒隔离|工作树|单元测试|类型检查|导入循环|编译报错|打包脚本"
    r")",
    re.IGNORECASE,
)


def classify_lesson_layer(record: LessonRecord) -> LessonLayerClass:
    """Deterministically classify a lesson into product/ruling, coding/toolchain, or general.

    Explicit user rulings, overrides, and product/architecture redlines take highest
    precedence so they are never stripped from Olympus Council even when mentioning
    technical terms.
    """
    normalized_tags = {tag.strip().lower() for tag in record.tags if tag.strip()}
    combined_text = f"{record.title}\n{record.trigger}\n{record.rule}"

    if (
        normalized_tags & _COUNCIL_PRESERVE_TAGS
        or any(ref.strip().lower().startswith("override:") for ref in record.grounding_refs)
        or _COUNCIL_PRESERVE_TEXT_RE.search(combined_text)
    ):
        return "product_or_ruling"

    if (
        normalized_tags & _CODING_TOOLCHAIN_TAGS
        or record.source == "argus_red_to_green"
        or _CODING_TOOLCHAIN_TEXT_RE.search(combined_text)
    ):
        return "coding_or_toolchain"

    return "general"


def is_council_eligible_lesson(record: LessonRecord) -> bool:
    """Return True when a lesson is safe to inject into L1.5 Olympus Council (100% WHAT)."""
    return classify_lesson_layer(record) != "coding_or_toolchain"


class MemorySearchHit(StrictModel):
    """Single ranked hit returned by Nyx local search/recall."""

    doc_id: str
    kind: MemoryDocumentKind
    source: RetrievalSource = "memory"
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
    matched_by: list[RetrievalMode] = Field(default_factory=list)
    lifecycle_status: LifecycleStatus = "active"
    exact_id: bool = False
    high_confidence: bool = False
    pre_decay_score: float | None = None


class LifecycleRecord(StrictModel):
    """Persisted local hit telemetry for one Nyx knowledge entry."""

    entry_id: str
    kind: str
    hits: int = Field(default=0, ge=0)
    first_seen_at: str = ""
    last_hit_at: str = ""
    consecutive_unused_days: int = Field(default=0, ge=0)
    status: LifecycleStatus = "active"
    deprecated_reason: str = ""


class PreTurnRecallConfig(StrictModel):
    """Configuration contract for deterministic Pre-Turn Lightweight Recall."""

    top_k: int = Field(default=3, ge=1, le=20)
    max_results: int = Field(default=4, ge=1, le=20)
    max_chars: int = Field(default=1_100, ge=120, le=16_000)
    per_item_max_chars: int = Field(default=350, ge=60, le=4_000)
    refresh_interval_turns: int = Field(default=8, ge=1, le=1_000)
    stale_decay: float = Field(default=0.65, gt=0.0, le=1.0)
    stale_after_days: int = Field(default=45, ge=1, le=3_650)
    rrf_k: int = Field(default=60, ge=1, le=1_000)
    vector_solo_min_score: float = Field(default=0.60, ge=0.0, le=1.0)
    min_rrf_score: float = Field(default=0.012, ge=0.0, le=1.0)
    mmr_lambda: float = Field(default=0.7, ge=0.0, le=1.0)
    mmr_dup_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    bge_socket_path: str | None = None
    bge_hot_timeout_s: float = Field(default=0.25, gt=0.0, le=10.0)
    record_telemetry: bool = True


class PreTurnRecallHit(StrictModel):
    """Single selected hit injected by Pre-Turn Lightweight Recall."""

    doc_id: str
    entry_id: str
    kind: str
    title: str
    path: str
    citation: str = ""
    project_slug: str | None = None
    lifecycle_status: LifecycleStatus = "active"
    score: float
    channels: list[str] = Field(default_factory=list)
    high_confidence: bool = False
    exact_id: bool = False
    refreshed: bool = False
    snippet: str = ""


class PreTurnRecallResult(StrictModel):
    """Deterministic result of one Pre-Turn Lightweight Recall execution."""

    session_id: str
    scope: PreTurnRecallScope
    project_slug: str | None = None
    query: str = ""
    mode: PreTurnRecallMode
    hits: list[PreTurnRecallHit] = Field(default_factory=list)
    dedup_skipped: int = Field(default=0, ge=0)
    refreshed_count: int = Field(default=0, ge=0)
    bge_used: bool = False
    bge_fallback_reason: str | None = None
    latency_ms: float = Field(default=0.0, ge=0.0)
    rendered_xml: str = ""
    total_chars: int = Field(default=0, ge=0)
    truncated: bool = False

    def to_event_payload(self) -> dict[str, Any]:
        """Return compact structured telemetry payload for observability logs."""
        channels = sorted({ch for hit in self.hits for ch in hit.channels})
        return {
            "session_id": self.session_id,
            "scope": self.scope,
            "project_slug": self.project_slug,
            "mode": self.mode,
            "hit_count": len(self.hits),
            "hit_ids": [hit.entry_id for hit in self.hits],
            "hit_doc_ids": [hit.doc_id for hit in self.hits],
            "channels": channels,
            "dedup_skipped": self.dedup_skipped,
            "refreshed_count": self.refreshed_count,
            "bge_used": self.bge_used,
            "bge_fallback_reason": self.bge_fallback_reason,
            "latency_ms": self.latency_ms,
            "total_chars": self.total_chars,
            "truncated": self.truncated,
        }


class RetrievalGateDecision(StrictModel):
    """Deterministic L1 decision explaining whether and why passive retrieval fired."""

    should_retrieve: bool
    reason: RetrievalGateReason
    triggered_sources: list[RetrievalSource] = Field(default_factory=list)
    triggered_modes: list[RetrievalMode] = Field(default_factory=list)
    top_score: float = 0.0


class RecallBundle(StrictModel):
    """Budget-capped context bundle recalled for Zeus or Hermes hot-path prompts."""

    query: str = ""
    project_slug: str | None = None
    profile_snippet: str = ""
    project_snippet: str = ""
    lessons_map_snippet: str = ""
    lessons: list[MemorySearchHit] = Field(default_factory=list)
    transcript_hits: list[MemorySearchHit] = Field(default_factory=list)
    gate_decision: RetrievalGateDecision | None = None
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

    def rendered_transcripts_markdown(
        self, *, max_chars: int = RECALL_DEFAULT_MAX_CHARS
    ) -> str:
        """Render recalled raw transcript excerpts as compact citation-tagged Markdown."""
        if not self.transcript_hits or max_chars < 1:
            return ""
        lines: list[str] = []
        used = 0
        for hit in self.transcript_hits:
            cite = hit.citation or hit.doc_id
            scope_tag = f"project:{hit.project_slug}" if hit.project_slug else "global"
            modes_tag = ",".join(hit.matched_by) if hit.matched_by else "fts5"
            entry = f"- `[{cite}]` ({scope_tag}, {modes_tag}) **{hit.title}**: {hit.snippet}"
            sep = 1 if lines else 0
            if used + sep + len(entry) > max_chars:
                remaining = max_chars - used - sep
                if remaining >= 48:
                    lines.append(entry[: remaining - 3].rstrip() + "...")
                break
            lines.append(entry)
            used += sep + len(entry)
        return "\n".join(lines)


class AlignNyxContextBundle(StrictModel):
    """Read-only, requirements-layer Nyx context bundle for Four-Agent Align.

    Strictly capped at ``<= 2,000`` chars by default and contains ONLY:
    1. Current project profile (freshness-preserving read of ``projects/<slug>.md``)
    2. Global user preferences excerpt (``profile.md``, <= 600 chars)
    3. Current-project-only Top-N active lessons (title + single-sentence core rule)
    """

    project_slug: str
    project_context: str = ""
    profile_excerpt: str = ""
    lesson_ids: list[str] = Field(default_factory=list)
    lesson_lines: list[str] = Field(default_factory=list)
    filtered_out_lesson_ids: list[str] = Field(default_factory=list)
    rendered_brief: str = ""
    total_chars: int = Field(default=0, ge=0)
    truncated: bool = False

    def to_meta(self) -> dict[str, Any]:
        """Return observable audit metadata for deliberation events and telemetry."""
        return {
            "project_slug": self.project_slug,
            "nyx_context_injected": bool(self.rendered_brief),
            "nyx_context_chars": len(self.rendered_brief),
            "nyx_lesson_ids": list(self.lesson_ids),
            "filtered_out_lesson_ids": list(self.filtered_out_lesson_ids),
            "has_project_context": bool(self.project_context),
            "has_profile_excerpt": bool(self.profile_excerpt),
            "truncated": self.truncated,
        }


class WorkerNyxContextBundle(StrictModel):
    """Read-only, precision-scoped project coding lessons bundle for L2 Hephaestus workers."""

    project_slug: str
    lesson_ids: list[str] = Field(default_factory=list)
    lesson_lines: list[str] = Field(default_factory=list)
    rendered_brief: str = ""
    total_chars: int = Field(default=0, ge=0)
    truncated: bool = False

    def to_meta(self) -> dict[str, Any]:
        """Return observable audit metadata for worker spawn events and telemetry."""
        return {
            "project_slug": self.project_slug,
            "nyx_worker_context_injected": bool(self.rendered_brief),
            "nyx_worker_context_chars": len(self.rendered_brief),
            "nyx_worker_lesson_ids": list(self.lesson_ids),
            "truncated": self.truncated,
        }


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


def utcnow_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat()


class ZeusRulingOverride(StrictModel):
    """Durable user override of a Zeus ruling, feeding Nyx Dream's FB-xx root-cause loop."""

    override_id: str = Field(default_factory=lambda: f"ovr-{uuid4().hex[:12]}")
    escalation_id: str = Field(..., min_length=1, max_length=120)
    project_slug: str | None = None
    original_resolution_source: str | None = None
    original_ruling: str = ""
    original_grounding_refs: list[str] = Field(default_factory=list)
    user_reason: str = Field(..., min_length=1, max_length=1_000)
    preferred_rule: str = Field(default="", max_length=600)
    status: OverrideStatus = "pending"
    created_at: str = Field(default_factory=utcnow_iso)
    processed_at: str | None = None
    processed_dream_id: str | None = None

    @field_validator("escalation_id", "user_reason")
    @classmethod
    def _strip_required_override_fields(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must be non-empty.")
        return cleaned

    @field_validator("project_slug")
    @classmethod
    def _validate_override_project_slug(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            return validate_project_slug(value)
        except ProvisioningValidationError as exc:
            raise ValueError(str(exc)) from exc


class DreamSignal(StrictModel):
    """Normalized read-only signal harvested from Olympus SQLite stores and overrides.jsonl."""

    signal_id: str = Field(..., min_length=1)
    kind: DreamSignalKind
    priority: int = Field(default=2, ge=0, le=5)
    requires_fb_triage: bool = False
    project_slug: str | None = None
    source_ref: str = Field(..., min_length=1)
    summary: str = Field(..., min_length=1, max_length=600)
    grounding_refs: list[str] = Field(default_factory=list)
    preferred_rule: str = ""
    override_id: str | None = None
    created_at: str = Field(default_factory=utcnow_iso)


class FeedbackTriageRecord(StrictModel):
    """Mandatory 3-step FB-xx root-cause triage record produced by Nyx Dream."""

    signal_id: str = Field(..., min_length=1)
    root_cause: str = Field(..., min_length=1, max_length=500)
    executable_solution: str = Field(..., min_length=1, max_length=600)
    triage: FeedbackTriageDisposition
    target_refs: list[str] = Field(default_factory=list)


class ProjectContextUpdate(StrictModel):
    """Bounded update to context/projects/<slug>.md emitted by Nyx Dream."""

    project_slug: str = Field(..., min_length=1)
    content: str = Field(..., min_length=1)
    mode: Literal["append", "replace"] = "append"

    @field_validator("project_slug")
    @classmethod
    def _validate_update_slug(cls, value: str) -> str:
        try:
            return validate_project_slug(value)
        except ProvisioningValidationError as exc:
            raise ValueError(str(exc)) from exc


class LessonUpsertOp(StrictModel):
    """Structured lesson create/update operation emitted by Nyx Dream."""

    lesson_id: str | None = None
    title: str = Field(..., min_length=1, max_length=140)
    trigger: str = Field(..., min_length=1, max_length=300)
    rule: str = Field(..., min_length=1, max_length=600)
    project_slug: str | None = None
    tags: list[str] = Field(default_factory=list)
    grounding_refs: list[str] = Field(default_factory=list)
    body: str = ""

    @field_validator("lesson_id")
    @classmethod
    def _validate_optional_lesson_id(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return validate_lesson_id(value)

    @field_validator("project_slug")
    @classmethod
    def _validate_optional_slug(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            return validate_project_slug(value)
        except ProvisioningValidationError as exc:
            raise ValueError(str(exc)) from exc


class LessonRetireOp(StrictModel):
    """Structured non-destructive lesson retirement operation emitted by Nyx Dream."""

    lesson_id: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1, max_length=500)
    superseded_by: str | None = None

    @field_validator("lesson_id")
    @classmethod
    def _validate_retire_id(cls, value: str) -> str:
        return validate_lesson_id(value)

    @field_validator("superseded_by")
    @classmethod
    def _validate_retire_supersede(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return validate_lesson_id(value)


class DreamPlan(StrictModel):
    """Structured consolidation plan produced deterministically or by an LLM provider."""

    summary: str = ""
    feedback_triage: list[FeedbackTriageRecord] = Field(default_factory=list)
    profile_update: str | None = None
    project_updates: list[ProjectContextUpdate] = Field(default_factory=list)
    lesson_upserts: list[LessonUpsertOp] = Field(default_factory=list)
    lesson_retirements: list[LessonRetireOp] = Field(default_factory=list)
    engineering_proposals: list[str] = Field(default_factory=list)


class VerificationIssue(StrictModel):
    """Single deterministic check finding emitted by verify_vault."""

    severity: VerificationSeverity
    code: str = Field(..., min_length=1)
    path: str = ""
    message: str = Field(..., min_length=1)


class MemoryVerificationReport(StrictModel):
    """Deterministic verification gate report for Nyx Vault."""

    passed: bool
    checked_files: int = 0
    active_lessons: int = 0
    retired_lessons: int = 0
    profile_chars: int = 0
    errors: list[VerificationIssue] = Field(default_factory=list)
    warnings: list[VerificationIssue] = Field(default_factory=list)


class DreamReport(StrictModel):
    """Audit receipt persisted for each Nyx Dream consolidation run."""

    dream_id: str = Field(default_factory=lambda: f"dream-{uuid4().hex[:12]}")
    status: DreamRunStatus
    mode: Literal["deterministic", "llm_assisted"]
    dry_run: bool = False
    started_at: str = Field(default_factory=utcnow_iso)
    finished_at: str = Field(default_factory=utcnow_iso)
    signals_harvested: int = 0
    fb_signals_count: int = 0
    overrides_processed: list[str] = Field(default_factory=list)
    upserted_lesson_ids: list[str] = Field(default_factory=list)
    retired_lesson_ids: list[str] = Field(default_factory=list)
    updated_projects: list[str] = Field(default_factory=list)
    profile_updated: bool = False
    feedback_triage: list[FeedbackTriageRecord] = Field(default_factory=list)
    engineering_proposals: list[str] = Field(default_factory=list)
    verification: MemoryVerificationReport
    rollback_reason: str | None = None
    summary: str = ""
    report_path: str | None = None

    @field_validator("dream_id")
    @classmethod
    def _validate_dream_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not DREAM_ID_RE.match(cleaned):
            raise ValueError(
                f"Invalid dream_id {value!r}; expected format 'dream-<alnum-slug>'."
            )
        return cleaned


class OverrideDistillResult(StrictModel):
    """Outcome of deterministic pending override distillation into Nyx."""

    dream_id: str | None = None
    processed_override_ids: list[str] = Field(default_factory=list)
    upserted_lesson_ids: list[str] = Field(default_factory=list)
    retired_lesson_ids: list[str] = Field(default_factory=list)
    updated_projects: list[str] = Field(default_factory=list)
    profile_updated: bool = False
    index_rebuilt: bool = False


class PostDeliveryCaptureResult(StrictModel):
    """Outcome of deterministic post-delivery Nyx capture after Argus verification pass."""

    project_slug: str
    run_id: str
    receipt_id: str
    verdict: str
    project_updated: bool = False
    summary_backfilled: bool = False
    handoff_updated: bool = False
    deduplicated: bool = False
    lesson_ids_created: list[str] = Field(default_factory=list)
    lesson_ids_skipped: list[str] = Field(default_factory=list)
    overrides_processed: list[str] = Field(default_factory=list)
    override_dream_id: str | None = None
    index_rebuilt: bool = False

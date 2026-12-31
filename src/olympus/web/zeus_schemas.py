"""Strict Pydantic v2 request/response contracts for Zeus, Escalations, and Nyx Context APIs.

All models inherit :class:`olympus.core.contracts.StrictModel` (``extra="forbid"``) so
the exported OpenAPI schema and generated TypeScript bindings remain concrete and
drift-free.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from olympus.core.contracts import (
    DelegationKind,
    DelegationStatus,
    ProjectIconColor,
    ProjectIconKind,
    ProjectIconPresetName,
    StrictModel,
    UnresolvedBlockerInfo,
    WorkspaceModeName,
)
from olympus.core.global_contracts import (
    EscalationCategory,
    EscalationResolutionSource,
    EscalationRiskTier,
    EscalationScope,
    EscalationStatus,
    FourAgentProgressSnapshot,
    FourAgentSpecPreview,
    PostApproveAction,
)
from olympus.core.locale import UiLocale

ZeusThreadState = Literal["idle", "running", "awaiting_user"]
ZeusTurnState = Literal["running", "completed", "failed", "cancelled"]
ZeusSteerMode = Literal["steer", "queue"]
ZeusSteerAction = Literal["steered", "soft_steered", "queued", "started"]
NyxDocKind = Literal["profile", "handoff", "project", "lesson"]
NyxSearchSource = Literal["memory", "transcripts"]
NyxSearchMode = Literal["fts5", "grep", "vector"]
NyxProfileWriteMode = Literal["replace", "append"]
ZeusSideChatRole = Literal["user", "assistant"]
GitDiffFileStatus = Literal[
    "modified",
    "added",
    "deleted",
    "renamed",
    "untracked",
    "copied",
    "unmerged",
]


# ---- Escalations ------------------------------------------------------------


class SymmetricOptionView(StrictModel):
    """Balanced option presented on an escalation card."""

    option_id: str
    label: str
    summary: str
    failure_cost: str
    is_do_nothing_baseline: bool = False


class EscalationView(StrictModel):
    """Typed HTTP projection of :class:`olympus.core.global_contracts.EscalationPacket`."""

    escalation_id: str
    delegation_id: str
    zeus_thread_id: str
    project_id: str | None = None
    project_slug: str | None = None
    stage_label: str | None = None
    hermes_thread_id: str | None = None
    run_id: str | None = None
    gate: str | None = None
    artifact_hash: str = ""
    pause_kind: str = "clarify"
    category: EscalationCategory
    risk_tier: EscalationRiskTier
    scope: EscalationScope
    status: EscalationStatus
    round_index: int
    question_summary: str
    raw_error: str = ""
    recommended_option_id: str | None = None
    options: list[SymmetricOptionView] = Field(default_factory=list)
    spec_preview: FourAgentSpecPreview | None = None
    unresolved_blockers: list[UnresolvedBlockerInfo] = Field(default_factory=list)
    hermes_evidence: list[str] = Field(default_factory=list)
    known_limitations: list[str] = Field(default_factory=list)
    residual_risk: str = ""
    ruling_request_id: str | None = None
    resolution_source: EscalationResolutionSource | None = None
    grounding_refs: list[str] = Field(default_factory=list)
    ruling_payload: dict[str, Any] = Field(default_factory=dict)
    profile_rule_suggestion: str | None = None
    ack_at: str | None = None
    stale_after_seconds: int
    created_at: str
    updated_at: str
    applied_at: str | None = None


class EscalationListResponse(StrictModel):
    ok: Literal[True] = True
    escalations: list[EscalationView]
    pending_user_count: int


class EscalationResponse(StrictModel):
    ok: Literal[True] = True
    escalation: EscalationView


class ResolveEscalationRequest(StrictModel):
    ruling_request_id: str = Field(..., min_length=1)
    expected_project_id: str | None = None
    selected_option_id: str | None = None
    ruling_message: str = ""
    approve_gate: bool | None = None
    fork_rulings: dict[str, str] = Field(default_factory=dict)
    post_approve_action: PostApproveAction | None = None
    accept_risk: bool = False
    risk_reason: str = ""
    save_profile_rule: bool = False
    profile_rule_text: str | None = None
    locale: UiLocale | None = None


class EscalationResolveResponse(StrictModel):
    ok: Literal[True] = True
    escalation: EscalationView
    idempotent_replay: bool
    profile_updated: bool
    downstream_applied: bool


class OverrideEscalationRequest(StrictModel):
    ruling_message: str
    override_reason: str = ""
    selected_option_id: str | None = None


class EscalationOverrideResponse(StrictModel):
    ok: Literal[True] = True
    escalation: EscalationView
    override_id: str


# ---- Zeus -------------------------------------------------------------------


class ZeusThreadSummary(StrictModel):
    thread_id: str
    title: str
    status: ZeusThreadState
    pinned: bool = False
    generation: int
    message_count: int
    created_at: str
    updated_at: str
    active_turn_id: str | None = None
    pending_escalation_count: int = 0


class ZeusAttachmentView(StrictModel):
    attachment_id: str
    name: str
    mime_type: Literal["image/png", "image/jpeg", "image/gif", "image/webp"]
    size_bytes: int
    url: str


class ZeusAttachmentRef(StrictModel):
    attachment_id: str = Field(min_length=1)
    name: str | None = None
    mime_type: str | None = None
    size_bytes: int | None = None
    url: str | None = None


class ZeusAttachmentUploadResponse(StrictModel):
    ok: Literal[True] = True
    attachment: ZeusAttachmentView


class ZeusMessageView(StrictModel):
    message_id: str
    thread_id: str
    generation: int = 0
    role: Literal["user", "assistant"]
    content: str
    project_id: str | None = None
    project_slug: str | None = None
    attachments: list[ZeusAttachmentView] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class ZeusDigestView(StrictModel):
    digest_id: str
    thread_id: str
    generation: int
    trigger: Literal["idle_auto", "gap_auto", "manual_handoff"]
    summary_markdown: str
    decisions: list[str] = Field(default_factory=list)
    project_highlights: dict[str, list[str]] = Field(default_factory=dict)
    open_loops: list[str] = Field(default_factory=list)
    message_count: int = 0
    first_message_at: str | None = None
    last_message_at: str | None = None
    created_at: str


class ZeusDelegationView(StrictModel):
    delegation_id: str
    zeus_thread_id: str
    project_id: str | None = None
    project_slug: str | None = None
    stage_label: str | None = None
    kind: DelegationKind
    objective: str
    status: DelegationStatus
    hermes_thread_id: str | None = None
    dispatched_run_ids: list[str] = Field(default_factory=list)
    four_agent_progress: FourAgentProgressSnapshot | None = None
    summary: str | None = None
    created_at: str
    updated_at: str


class ZeusTurnStatus(StrictModel):
    turn_id: str
    thread_id: str
    status: ZeusTurnState
    created_at: str
    updated_at: str
    error: str | None = None
    assistant_message_id: str | None = None
    delegation_ids: list[str] = Field(default_factory=list)
    escalation_ids: list[str] = Field(default_factory=list)
    resolved_project_id: str | None = None
    resolved_project_slug: str | None = None
    routing_source: str | None = None
    routing_reason: str | None = None
    supports_steer: bool = False
    cancel_requested: bool = False
    steer_count: int = 0


class ZeusQueuedMessageView(StrictModel):
    queue_id: str
    thread_id: str
    message: str
    mode: ZeusSteerMode
    attachments: list[ZeusAttachmentView] = Field(default_factory=list)
    created_at: str


class ZeusProjectRunSummary(StrictModel):
    run_id: str
    title: str
    status: str
    workflow_name: str = ""
    updated_at: str = ""
    created_at: str = ""
    has_pending_escalation: bool = False
    delegation_id: str | None = None


class ZeusProjectIconView(StrictModel):
    kind: ProjectIconKind = "default"
    preset_name: ProjectIconPresetName | None = None
    preset_color: ProjectIconColor | None = None
    custom_url: str | None = None


class UpdateProjectIconRequest(StrictModel):
    kind: Literal["default", "preset"]
    preset_name: ProjectIconPresetName | None = None
    preset_color: ProjectIconColor | None = None

    @model_validator(mode="after")
    def _validate_request(self) -> UpdateProjectIconRequest:
        if self.kind == "preset":
            if self.preset_name is None:
                raise ValueError("preset_name is required when kind is 'preset'.")
            if self.preset_color is None:
                self.preset_color = "slate"
        elif self.preset_name is not None or self.preset_color is not None:
            raise ValueError("preset_name and preset_color must be omitted when kind is 'default'.")
        return self


class ZeusProjectView(StrictModel):
    project_id: str
    slug: str
    name: str
    root_path: str
    description: str = ""
    default_workspace_mode: WorkspaceModeName
    aliases: list[str] = Field(default_factory=list)
    icon: ZeusProjectIconView = Field(default_factory=ZeusProjectIconView)
    message_count: int = 0
    is_archived: bool
    updated_at: str
    active_delegation_count: int = 0
    active_run_count: int = 0
    pending_escalation_count: int = 0
    latest_run_id: str | None = None
    recent_runs: list[ZeusProjectRunSummary] = Field(default_factory=list)


class ZeusDriverStatus(StrictModel):
    name: str
    available: bool
    detail: str | None = None


class ZeusBudgetSummary(StrictModel):
    total_runs: int
    active_runs: int
    total_cost_usd: float
    total_tokens: int
    total_cache_read_tokens: int


class ZeusEngineStatusResponse(StrictModel):
    ok: Literal[True] = True
    olympus_home: str
    drivers: list[ZeusDriverStatus]
    providers: list[dict[str, Any]]
    budget: ZeusBudgetSummary


class ZeusThreadListResponse(StrictModel):
    ok: Literal[True] = True
    threads: list[ZeusThreadSummary]


class CreateZeusThreadRequest(StrictModel):
    title: str | None = None


class UpdateZeusThreadRequest(StrictModel):
    title: str


class ZeusHandoffRequest(StrictModel):
    summary: str | None = None
    next_title: str | None = None


class ZeusThreadResponse(StrictModel):
    ok: Literal[True] = True
    thread: ZeusThreadSummary


class ZeusThreadDetailResponse(StrictModel):
    ok: Literal[True] = True
    thread: ZeusThreadSummary
    messages: list[ZeusMessageView]
    delegations: list[ZeusDelegationView]
    escalations: list[EscalationView]
    digests: list[ZeusDigestView] = Field(default_factory=list)
    active_turn: ZeusTurnStatus | None = None
    queued_messages: list[ZeusQueuedMessageView] = Field(default_factory=list)


class SendZeusMessageRequest(StrictModel):
    message: str = ""
    attachments: list[ZeusAttachmentRef] = Field(default_factory=list)
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    record_only: bool = False
    target_project_slug: str | None = None
    router_provider: str | None = None
    router_model: str | None = None
    idle_distill_minutes: int | None = None
    locale: UiLocale | None = None


class SteerZeusThreadRequest(StrictModel):
    message: str = ""
    attachments: list[ZeusAttachmentRef] = Field(default_factory=list)
    mode: ZeusSteerMode = "steer"
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    record_only: bool = False
    target_project_slug: str | None = None
    router_provider: str | None = None
    router_model: str | None = None
    idle_distill_minutes: int | None = None
    locale: UiLocale | None = None


class ZeusSteerResponse(StrictModel):
    ok: Literal[True] = True
    action: ZeusSteerAction
    turn: ZeusTurnStatus | None = None
    queued_message: ZeusQueuedMessageView | None = None
    message_id: str | None = None


class CancelZeusTurnRequest(StrictModel):
    reason: str | None = None
    clear_queue: bool = False


class ZeusTurnAcceptedResponse(StrictModel):
    ok: Literal[True] = True
    turn: ZeusTurnStatus


class ZeusTurnStatusResponse(StrictModel):
    ok: Literal[True] = True
    turn: ZeusTurnStatus


class ZeusProjectListResponse(StrictModel):
    ok: Literal[True] = True
    projects: list[ZeusProjectView]


class ZeusProjectResponse(StrictModel):
    ok: Literal[True] = True
    project: ZeusProjectView


class UpdateProjectAliasesRequest(StrictModel):
    aliases: list[str] = Field(default_factory=list)


class RenameProjectRequest(StrictModel):
    name: str = Field(min_length=1)
    keep_old_alias: bool = True


class ArchiveProjectRequest(StrictModel):
    force: bool = False


class ZeusProjectMessagesResponse(StrictModel):
    ok: Literal[True] = True
    project: ZeusProjectView
    messages: list[ZeusMessageView]
    summary_excerpt: str = ""
    active_delegations: list[ZeusDelegationView] = Field(default_factory=list)
    total_count: int = 0


class ZeusDigestListResponse(StrictModel):
    ok: Literal[True] = True
    digests: list[ZeusDigestView]


class ZeusDigestResponse(StrictModel):
    ok: Literal[True] = True
    digest: ZeusDigestView | None = None
    thread: ZeusThreadSummary


class ZeusRuntimeConfig(StrictModel):
    idle_distill_minutes: int = Field(default=20, ge=0, le=240)
    router_provider: str | None = None
    router_model: str | None = None
    auto_pull_project_drawer: bool = True


class UpdateZeusRuntimeConfigRequest(StrictModel):
    idle_distill_minutes: int | None = Field(default=None, ge=0, le=240)
    router_provider: str | None = None
    router_model: str | None = None
    clear_router: bool = False
    auto_pull_project_drawer: bool | None = None


class ZeusRuntimeConfigResponse(StrictModel):
    ok: Literal[True] = True
    config: ZeusRuntimeConfig


class ZeusStreamSnapshot(StrictModel):
    ok: Literal[True] = True
    threads: list[ZeusThreadSummary]
    projects: list[ZeusProjectView]
    active_turns: list[ZeusTurnStatus]
    queued_messages: list[ZeusQueuedMessageView] = Field(default_factory=list)
    pending_escalations: list[EscalationView]
    recent_delegations: list[ZeusDelegationView] = Field(default_factory=list)
    recent_digests: list[ZeusDigestView] = Field(default_factory=list)
    pending_escalation_count: int
    running_delegation_count: int


# ---- Nyx Context ------------------------------------------------------------


class NyxDocSummary(StrictModel):
    kind: NyxDocKind
    slug: str
    title: str
    rel_path: str
    exists: bool
    updated_at: str | None = None
    status: str | None = None
    tags: list[str] = Field(default_factory=list)
    preview: str = ""
    trigger: str | None = None
    rule: str | None = None
    project_slug: str | None = None


class NyxDocResponse(StrictModel):
    ok: Literal[True] = True
    doc: NyxDocSummary
    content: str
    vault_root: str


class NyxDocListResponse(StrictModel):
    ok: Literal[True] = True
    vault_root: str
    docs: list[NyxDocSummary]


class UpdateProfileRequest(StrictModel):
    content: str
    mode: NyxProfileWriteMode = "replace"


class UpdateNyxProjectRequest(StrictModel):
    content: str
    mode: NyxProfileWriteMode = "replace"


class UpsertNyxLessonRequest(StrictModel):
    lesson_id: str | None = None
    title: str
    trigger: str = ""
    rule: str = ""
    body: str = ""
    project_slug: str | None = None
    tags: list[str] = Field(default_factory=list)
    grounding_refs: list[str] = Field(default_factory=list)


def _default_search_sources() -> list[NyxSearchSource]:
    return ["memory"]


def _default_search_modes() -> list[NyxSearchMode]:
    return ["fts5", "grep"]


class NyxSearchRequest(StrictModel):
    query: str
    sources: list[NyxSearchSource] = Field(default_factory=_default_search_sources)
    modes: list[NyxSearchMode] = Field(default_factory=_default_search_modes)
    project_slug: str | None = None
    include_retired: bool = False
    limit: int = Field(default=12, ge=1, le=50)


class NyxSearchHitView(StrictModel):
    source: str
    doc_id: str
    title: str
    rel_path: str
    snippet: str
    score: float
    matched_modes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class NyxSearchResponse(StrictModel):
    ok: Literal[True] = True
    query: str
    hits: list[NyxSearchHitView]
    total: int


class NyxDreamReportSummary(StrictModel):
    dream_id: str
    status: str
    created_at: str
    summary: str
    lessons_created: int
    lessons_updated: int
    overrides_processed: int


class NyxVerifySummary(StrictModel):
    ok: bool
    issue_count: int
    warning_count: int
    issues: list[str] = Field(default_factory=list)


class NyxContextStatusResponse(StrictModel):
    ok: Literal[True] = True
    vault_root: str
    profile_exists: bool
    handoff_exists: bool
    project_count: int
    active_lesson_count: int
    retired_lesson_count: int
    override_count: int
    unprocessed_override_count: int
    verify: NyxVerifySummary
    recent_dreams: list[NyxDreamReportSummary]


class NyxOverrideEntryView(StrictModel):
    override_id: str
    escalation_id: str
    project_slug: str | None = None
    original_ruling: str
    user_override: str
    reason: str
    processed: bool
    created_at: str


class NyxOverridesResponse(StrictModel):
    ok: Literal[True] = True
    overrides: list[NyxOverrideEntryView]


# ---- Read-only Side Chat & Project Git Diff ---------------------------------


class ZeusSideChatMessage(StrictModel):
    role: ZeusSideChatRole
    content: str = Field(..., min_length=1, max_length=16000)


class ZeusSideChatRequest(StrictModel):
    messages: list[ZeusSideChatMessage] = Field(..., min_length=1, max_length=24)
    project_slug: str | None = Field(default=None, max_length=120)
    run_id: str | None = Field(default=None, max_length=120)
    quoted_excerpt: str | None = Field(default=None, max_length=4000)
    quoted_message_id: str | None = Field(default=None, max_length=120)
    idempotency_key: str | None = Field(default=None, max_length=128)
    locale: UiLocale | None = None

    @model_validator(mode="after")
    def _validate_last_message_is_user(self) -> ZeusSideChatRequest:
        if not self.messages or self.messages[-1].role != "user":
            raise ValueError("The last side chat message must have role 'user'.")
        if not self.messages[-1].content.strip():
            raise ValueError("The last side chat message must be non-empty.")
        return self


class ZeusSideChatResponse(StrictModel):
    ok: Literal[True] = True
    reply: str
    idempotency_key: str | None = None
    model: str | None = None
    project_slug: str | None = None
    run_id: str | None = None


class ProjectGitDiffFileView(StrictModel):
    path: str
    old_path: str | None = None
    status: GitDiffFileStatus
    staged: bool = False
    unstaged: bool = False
    additions: int = 0
    deletions: int = 0
    is_binary: bool = False
    truncated: bool = False
    diff: str = ""


class ProjectGitDiffResponse(StrictModel):
    ok: Literal[True] = True
    project_slug: str
    project_name: str
    root_path: str
    is_git_repo: bool
    branch: str | None = None
    clean: bool
    total_files: int
    total_additions: int
    total_deletions: int
    truncated: bool = False
    files: list[ProjectGitDiffFileView] = Field(default_factory=list)


__all__ = [
    "CancelZeusTurnRequest",
    "CreateZeusThreadRequest",
    "EscalationListResponse",
    "EscalationOverrideResponse",
    "EscalationResolveResponse",
    "EscalationResponse",
    "EscalationView",
    "FourAgentProgressSnapshot",
    "FourAgentSpecPreview",
    "GitDiffFileStatus",
    "PostApproveAction",
    "ProjectGitDiffFileView",
    "ProjectGitDiffResponse",
    "NyxContextStatusResponse",
    "NyxDocKind",
    "NyxDocListResponse",
    "NyxDocResponse",
    "NyxDocSummary",
    "NyxDreamReportSummary",
    "NyxOverrideEntryView",
    "NyxOverridesResponse",
    "NyxProfileWriteMode",
    "NyxSearchHitView",
    "NyxSearchMode",
    "NyxSearchRequest",
    "NyxSearchResponse",
    "NyxSearchSource",
    "NyxVerifySummary",
    "OverrideEscalationRequest",
    "RenameProjectRequest",
    "ResolveEscalationRequest",
    "SendZeusMessageRequest",
    "SteerZeusThreadRequest",
    "SymmetricOptionView",
    "UpdateNyxProjectRequest",
    "UpdateProfileRequest",
    "UpdateProjectAliasesRequest",
    "UpdateProjectIconRequest",
    "UpdateZeusRuntimeConfigRequest",
    "UpdateZeusThreadRequest",
    "UpsertNyxLessonRequest",
    "ZeusBudgetSummary",
    "ZeusDelegationView",
    "ZeusDigestListResponse",
    "ZeusDigestResponse",
    "ZeusDigestView",
    "ZeusDriverStatus",
    "ZeusEngineStatusResponse",
    "ZeusHandoffRequest",
    "ZeusMessageView",
    "ZeusProjectIconView",
    "ZeusProjectListResponse",
    "ZeusProjectMessagesResponse",
    "ZeusProjectResponse",
    "ZeusProjectRunSummary",
    "ZeusProjectView",
    "ZeusQueuedMessageView",
    "ZeusRuntimeConfig",
    "ZeusRuntimeConfigResponse",
    "ZeusSideChatMessage",
    "ZeusSideChatRequest",
    "ZeusSideChatResponse",
    "ZeusSideChatRole",
    "ZeusSteerAction",
    "ZeusSteerMode",
    "ZeusSteerResponse",
    "ZeusStreamSnapshot",
    "ZeusThreadDetailResponse",
    "ZeusThreadListResponse",
    "ZeusThreadResponse",
    "ZeusThreadState",
    "ZeusThreadSummary",
    "ZeusTurnAcceptedResponse",
    "ZeusTurnState",
    "ZeusTurnStatus",
    "ZeusTurnStatusResponse",
]

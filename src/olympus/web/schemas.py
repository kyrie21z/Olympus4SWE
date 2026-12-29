"""Strict Pydantic v2 request/response contracts for the Ariadne HTTP API.

Every payload that crosses the HTTP seam is modeled here so that
``create_fastapi_app(...).openapi()`` exposes concrete schemas and the
checked-in ``openapi.json`` snapshot can guard against contract drift.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from olympus.core.contracts import (
    AcceptanceCheck,
    CodeConflictItem,
    CritiqueNote,
    DeliberationChoice,
    DesignSpec,
    DirectionDecision,
    DissentDisposition,
    DissentDispositionRecord,
    DivergencePoint,
    FourAgentDeliberation,
    GoalSpec,
    OptionRevision,
    ProviderTimeoutRetry,
    RepoContextBrief,
    ReviewVerdict,
    RunEvent,
    TaskPlan,
    UnresolvedBlockerInfo,
)
from olympus.core.locale import UiLocale
from olympus.harness.catalog import (
    ModelCatalogItem,
    ModelOptionSpec,
    ModelSlotConfig,
    RoleModelDefaults,
)
from olympus.web.deliberation_theater import DeliberationTheaterProjection
from olympus.web.zeus_schemas import (
    CreateZeusThreadRequest,
    EscalationListResponse,
    EscalationOverrideResponse,
    EscalationResolveResponse,
    EscalationResponse,
    EscalationView,
    NyxContextStatusResponse,
    NyxDocKind,
    NyxDocListResponse,
    NyxDocResponse,
    NyxDocSummary,
    NyxDreamReportSummary,
    NyxOverrideEntryView,
    NyxOverridesResponse,
    NyxProfileWriteMode,
    NyxSearchHitView,
    NyxSearchMode,
    NyxSearchRequest,
    NyxSearchResponse,
    NyxSearchSource,
    NyxVerifySummary,
    OverrideEscalationRequest,
    ResolveEscalationRequest,
    SendZeusMessageRequest,
    SymmetricOptionView,
    UpdateProfileRequest,
    ZeusBudgetSummary,
    ZeusDelegationView,
    ZeusDriverStatus,
    ZeusEngineStatusResponse,
    ZeusMessageView,
    ZeusProjectListResponse,
    ZeusProjectView,
    ZeusStreamSnapshot,
    ZeusThreadDetailResponse,
    ZeusThreadListResponse,
    ZeusThreadResponse,
    ZeusThreadState,
    ZeusThreadSummary,
    ZeusTurnAcceptedResponse,
    ZeusTurnState,
    ZeusTurnStatus,
    ZeusTurnStatusResponse,
)


def _omit_none(value: Any) -> bool:
    """Serialization predicate for fields that were absent in the legacy wire shape."""
    return value is None


class StrictModel(BaseModel):
    """Base model that rejects unexpected fields at the API boundary."""

    model_config = ConfigDict(extra="forbid")


class ErrorResponse(StrictModel):
    ok: Literal[False] = False
    error: str
    error_code: str | None = Field(default=None, exclude_if=_omit_none)
    unresolved_blockers: list[UnresolvedBlockerInfo] | None = Field(
        default=None, exclude_if=_omit_none
    )


class ConflictResponse(StrictModel):
    ok: Literal[False] = False
    conflict: Literal[True] = True
    error: str
    projection: RunProjection | None = Field(default=None, exclude_if=_omit_none)


class HealthResponse(StrictModel):
    ok: Literal[True] = True
    service: str
    version: str


class RunSummary(StrictModel):
    run_id: str
    title: str
    mode: str
    status: str
    state_revision: int
    workflow_name: str
    created_at: str
    updated_at: str
    workspace_id: str | None = None
    workspace_name: str
    workspace_mode: WorkspaceMode
    task_type: TaskType
    ball_holder: BallHolder
    active_god: PantheonGod
    pending_action: PendingAction | None = None
    worktree_branch: str | None = None
    status_badge: str
    is_archived: bool


class PantheonSeatSummary(StrictModel):
    god: PantheonGod
    role_label: str
    state: SeatState
    active_count: int
    waiting_count: int
    oracle_ids: list[str]


class RunListResponse(StrictModel):
    ok: Literal[True] = True
    runs: list[RunSummary]
    default_run_id: str | None = None
    pantheon: list[PantheonSeatSummary]
    pending_ruling_total: int
    active_workspace_id: str | None = None


class PauseInfo(StrictModel):
    node: str | None = None
    reason: str | None = None


class ProviderConfig(StrictModel):
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    env_file: str | None = None
    providers_file: str | None = None


WorkspaceMode = Literal["brownfield", "greenfield", "spec_only"]
TaskType = Literal["feature", "fix", "refactor", "blueprint"]
BallHolder = Literal["human", "agent", "done"]
PantheonGod = Literal["prometheus", "athena", "hephaestus", "momus", "argus"]
PendingAction = Literal[
    "clarify",
    "approve_spec",
    "approve_design",
    "approve_plan",
    "resolve_blocker",
    "review_delivery",
]
SeatState = Literal["idle", "working", "waiting_on_human"]


class WorkspaceSummary(StrictModel):
    workspace_id: str
    name: str
    root_path: str
    is_git_repo: bool
    default_branch: str | None = None
    created_at: str
    updated_at: str
    active_oracle_count: int = 0
    pending_ruling_count: int = 0
    is_archived: bool = False


class WorkspaceListResponse(StrictModel):
    ok: Literal[True] = True
    workspaces: list[WorkspaceSummary]


class CreateWorkspaceRequest(StrictModel):
    name: str | None = None
    root_path: str = Field(min_length=1)
    create_if_missing: bool = False
    init_git: bool = False

    @field_validator("root_path")
    @classmethod
    def _validate_root_path(cls, value: str) -> str:
        return _strip_non_empty(value)


class WorkspaceResponse(StrictModel):
    ok: Literal[True] = True
    workspace: WorkspaceSummary


class QuickRoot(StrictModel):
    label: str
    path: str


class FilesystemBrowseEntry(StrictModel):
    name: str
    path: str
    is_git_repo: bool
    default_branch: str | None = None
    already_registered: bool = False


class FilesystemBrowseQuery(StrictModel):
    partial_path: str | None = None
    show_hidden: bool = False


class FilesystemBrowseResponse(StrictModel):
    ok: Literal[True] = True
    current_path: str
    parent_path: str | None = None
    prefix: str = ""
    path_missing: bool = False
    quick_roots: list[QuickRoot]
    entries: list[FilesystemBrowseEntry]


class CloneWorkspaceRequest(StrictModel):
    remote_url: str = Field(min_length=1)
    parent_dir: str = Field(min_length=1)
    folder_name: str | None = None
    name: str | None = None

    @field_validator("remote_url", "parent_dir")
    @classmethod
    def _validate_required_text(cls, value: str) -> str:
        return _strip_non_empty(value)


class DeleteWorkspaceResponse(StrictModel):
    ok: Literal[True] = True
    workspace_id: str
    deleted: bool = True


class CreateRunRequest(StrictModel):
    raw_input: str | None = None
    goal: str | None = None
    demo_id: str | None = None
    title: str | None = None
    workflow_name: str | None = None
    provider_config: ProviderConfig = Field(default_factory=ProviderConfig)
    stage_driver: str | None = None
    worker_driver: str | None = None
    reviewer_driver: str | None = None
    thinking_level: str | None = None
    pi_provider: str | None = None
    auto_approve: bool = False
    sync: bool = False
    constraints: list[str] | None = None
    workspace_root: str | None = None
    workspace_id: str | None = None
    workspace_mode: WorkspaceMode | None = None
    task_type: TaskType | None = None
    base_ref: str | None = None
    scope_paths: list[str] | None = None
    hillclimb_config: dict[str, Any] | None = None
    init_git: bool = False
    locale: UiLocale | None = None


class WorkflowRunResult(StrictModel):
    run_id: str | None = None
    workflow: str | None = None
    topology: str | None = None
    stop_after: str | None = None
    status: str | None = None
    state_revision: int | None = None
    paused: PauseInfo | None = None
    error: str | None = None
    coalesced: bool | None = None
    deduplicated: bool | None = None
    complete: bool | None = Field(default=None, exclude_if=_omit_none)


class CreateRunResponse(StrictModel):
    ok: Literal[True] = True
    run_id: str
    workflow: str | None = Field(default=None, exclude_if=_omit_none)
    topology: str | None = Field(default=None, exclude_if=_omit_none)
    stop_after: str | None = Field(default=None, exclude_if=_omit_none)
    status: str | None = Field(default=None, exclude_if=_omit_none)
    state_revision: int | None = Field(default=None, exclude_if=_omit_none)
    paused: PauseInfo | None = None
    error: str | None = Field(default=None, exclude_if=_omit_none)
    coalesced: bool | None = Field(default=None, exclude_if=_omit_none)
    complete: bool | None = Field(default=None, exclude_if=_omit_none)


class SeedDemoResponse(StrictModel):
    ok: Literal[True] = True
    seeded: list[str]
    runs: list[RunSummary]
    default_run_id: str | None = None
    pantheon: list[PantheonSeatSummary]
    pending_ruling_total: int
    active_workspace_id: str | None = None


class EventsResponse(StrictModel):
    ok: Literal[True] = True
    run_id: str
    state_revision: int
    status: str
    events: list[RunEvent]


class AttemptArtifactsResponse(StrictModel):
    ok: Literal[True] = True
    artifacts: RecordedAttemptArtifacts


def _strip_non_empty(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("value must not be blank")
    return cleaned


class _CommandBase(StrictModel):
    action: str
    operation_id: str | None = None
    actor: str | None = None
    expected_state_revision: int | None = None
    target_hash: str | None = None
    auto_advance: bool = True
    sync: bool = False


class PauseCommand(_CommandBase):
    action: Literal["pause"]


class ResumeCommand(_CommandBase):
    action: Literal["resume"]


class ApproveSpecCommand(_CommandBase):
    action: Literal["approve_spec"]
    accept_risk: bool = False
    reason: str = ""
    risk_reason: str = ""


class ApproveDesignCommand(_CommandBase):
    action: Literal["approve_design"]
    reason: str = ""


class ApprovePlanCommand(_CommandBase):
    action: Literal["approve_plan"]
    reason: str = ""


class ClarifyCommand(_CommandBase):
    action: Literal["clarify"]
    answers: dict[str, str] = Field(default_factory=dict)
    resolutions: dict[str, str] = Field(default_factory=dict)
    out_of_scope: list[str] = Field(default_factory=list)
    clarification_note: str = ""


class RequestRevisionCommand(_CommandBase):
    action: Literal["request_revision"]
    feedback: str = Field(min_length=1)

    @field_validator("feedback")
    @classmethod
    def _validate_feedback(cls, value: str) -> str:
        return _strip_non_empty(value)


class ReopenRunCommand(_CommandBase):
    action: Literal["reopen_run"]
    feedback: str = Field(min_length=1)

    @field_validator("feedback")
    @classmethod
    def _validate_feedback(cls, value: str) -> str:
        return _strip_non_empty(value)


class RetryTaskCommand(_CommandBase):
    action: Literal["retry_task"]
    task_id: str = Field(min_length=1)
    hint: str = ""

    @field_validator("task_id")
    @classmethod
    def _validate_task_id(cls, value: str) -> str:
        return _strip_non_empty(value)


class AcceptRiskCommand(_CommandBase):
    action: Literal["accept_risk"]
    task_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)

    @field_validator("task_id", "reason")
    @classmethod
    def _validate_non_empty(cls, value: str) -> str:
        return _strip_non_empty(value)


class ReassignHumanCommand(_CommandBase):
    action: Literal["reassign_human"]
    task_id: str = Field(min_length=1)
    note: str = ""

    @field_validator("task_id")
    @classmethod
    def _validate_task_id(cls, value: str) -> str:
        return _strip_non_empty(value)


class RetryWorkflowCommand(_CommandBase):
    action: Literal["retry_workflow"]


class PromoteToExecuteCommand(_CommandBase):
    action: Literal["promote_to_execute"]
    workflow_name: str | None = None
    max_llm_calls: int | None = Field(default=None, ge=1)


class AskAndRepairCommand(_CommandBase):
    action: Literal["ask_and_repair"]
    stage: Literal["align_deliberation", "design_deliberation", "design_spec"] = (
        "design_deliberation"
    )
    target_id: str | None = None
    message: str = Field(min_length=1)

    @field_validator("message")
    @classmethod
    def _validate_message(cls, value: str) -> str:
        return _strip_non_empty(value)


class SelectDirectionCommand(_CommandBase):
    action: Literal["select_direction"]
    selected_option_id: str = Field(min_length=1)
    absorbed_points: list[str] = Field(default_factory=list)
    instructions: str = ""
    dissent_dispositions: list[DissentDispositionRecord] = Field(default_factory=list)

    @field_validator("selected_option_id")
    @classmethod
    def _validate_selected_option_id(cls, value: str) -> str:
        return _strip_non_empty(value)


class DisposeDissentCommand(_CommandBase):
    action: Literal["dispose_dissent"]
    dispositions: list[DissentDispositionRecord] = Field(default_factory=list)
    challenge_id: str | None = None
    note_id: str | None = None
    disposition: DissentDisposition | None = None
    reason: str = ""

    @model_validator(mode="after")
    def _normalize_dispositions(self) -> DisposeDissentCommand:
        target = (self.challenge_id or self.note_id or "").strip()
        if not self.dispositions and target and self.disposition is not None:
            cleaned_reason = _strip_non_empty(self.reason)
            self.dispositions = [
                DissentDispositionRecord(
                    challenge_id=target,
                    disposition=self.disposition,
                    reason=cleaned_reason,
                )
            ]
        if not self.dispositions:
            raise ValueError("dispose_dissent requires dispositions or target+disposition+reason")
        return self


class AddOptionCommand(_CommandBase):
    action: Literal["add_option"]
    constraint_description: str = Field(min_length=1)
    option_id: str | None = None

    @field_validator("constraint_description")
    @classmethod
    def _validate_constraint_description(cls, value: str) -> str:
        return _strip_non_empty(value)


CommandRequest = Annotated[
    PauseCommand
    | ResumeCommand
    | ApproveSpecCommand
    | ApproveDesignCommand
    | ApprovePlanCommand
    | ClarifyCommand
    | RetryTaskCommand
    | AcceptRiskCommand
    | ReassignHumanCommand
    | RetryWorkflowCommand
    | PromoteToExecuteCommand
    | RequestRevisionCommand
    | ReopenRunCommand
    | AskAndRepairCommand
    | SelectDirectionCommand
    | DisposeDissentCommand
    | AddOptionCommand,
    Field(discriminator="action"),
]


class CommandResult(StrictModel):
    """Union of recorded HITL command results; serializes only fields present in the outcome."""

    model_config = ConfigDict(extra="allow")

    run_id: str | None = None
    status: str | None = None
    state_revision: int | None = None
    task_id: str | None = None
    spec_id: str | None = None
    spec_hash: str | None = None
    version: int | None = None
    remaining_blockers: list[str] | None = None
    approval_id: str | None = None
    target: str | None = None
    target_id: str | None = None
    target_hash: str | None = None
    approver: str | None = None
    decision: str | None = None
    reason: str | None = None
    created_at: str | None = None
    from_workflow: str | None = None
    workflow: WorkflowRunResult | str | None = None
    budget_max_calls: int | None = None
    deduplicated: bool | None = None
    selected_option_id: str | None = None
    decision_id: str | None = None
    option_id: str | None = None
    repair_round_id: str | None = None
    stage: str | None = None

    @model_serializer(mode="wrap")
    def _serialize_present_fields(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        rendered: dict[str, Any] = dict(handler(self))
        present = self.model_fields_set | set((self.model_extra or {}).keys())
        return {key: value for key, value in rendered.items() if key in present}


class ReviewEntry(StrictModel):
    ref: str
    text: str
    label: str | None = Field(default=None, exclude_if=_omit_none)
    cost: str | None = Field(default=None, exclude_if=_omit_none)
    provenance: Literal["agent_high_impact", "unknown"] | None = Field(
        default=None, exclude_if=_omit_none
    )
    change: Literal["changed", "added", "removed", "affected"] | None = Field(
        default=None, exclude_if=_omit_none
    )
    previous: ReviewEntry | None = Field(default=None, exclude_if=_omit_none)
    related: bool | None = Field(default=None, exclude_if=_omit_none)


class ReviewSection(StrictModel):
    title: str
    entries: list[ReviewEntry]
    empty_text: str | None = Field(default=None, exclude_if=_omit_none)


class ApprovalReview(StrictModel):
    artifact: Literal["spec", "design", "plan"]
    target_hash: str
    sections: list[ReviewSection]
    baseline: GoalSpec | DesignSpec | TaskPlan | None = Field(default=None, exclude_if=_omit_none)
    unchanged_sections: list[ReviewSection] | None = Field(default=None, exclude_if=_omit_none)
    comparison_gap: str | None = Field(default=None, exclude_if=_omit_none)


class StagePipelineItem(StrictModel):
    id: str
    label: str
    status: str


class BudgetSummary(StrictModel):
    calls_used: int
    calls_reserved: int
    max_calls: int | None = None
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_hit_rate: float = 0.0
    total_tokens: int
    unknown_outcome_calls: int


class ProgressSummary(StrictModel):
    accepted_tasks: int
    verified_tasks: int
    total_tasks: int
    ratio_text: str


class HitlBanner(StrictModel):
    kind: str
    tone: str
    task_id: str | None = None
    failed_node: str | None = Field(default=None, exclude_if=_omit_none)
    headline: str
    detail: str
    actions: list[str]
    affected_task_ids: list[str] | None = Field(default=None, exclude_if=_omit_none)


class TriageView(StrictModel):
    maturity: str
    reasons: list[str]
    has_goal: bool = False
    has_design: bool = False


class RunProgressItem(StrictModel):
    event_seq: int
    created_at: str
    event_type: str
    node: str | None = None
    task_id: str | None = None
    to: str | None = None
    summary: str | None = Field(default=None, exclude_if=_omit_none)
    detail_available: bool | None = Field(default=None, exclude_if=_omit_none)


class KeyOutputItem(StrictModel):
    event_seq: int
    created_at: str
    event_type: str
    node: str | None = None
    task_id: str | None = None
    to: str | None = None
    key: str
    kind: str
    artifact_id: str
    version: int | None = None
    content_hash: str | None = Field(default=None, exclude_if=_omit_none)
    current: bool
    summary: str
    detail_available: bool | None = Field(default=None, exclude_if=_omit_none)


class WorkflowGraphNode(StrictModel):
    name: str
    kind: str
    max_visits: int
    on_error: str | None = None
    routed: bool
    god: str | None = None
    phase: str | None = None
    role: str | None = None
    skill_refs: list[str] = Field(default_factory=list)


class WorkflowGraphEdge(StrictModel):
    source: str
    target: str
    conditional: bool


class WorkflowGraph(StrictModel):
    name: str
    start: list[str]
    nodes: list[WorkflowGraphNode]
    edges: list[WorkflowGraphEdge]
    routers: list[str]


class WorkflowNodeStatus(StrictModel):
    name: str
    status: str


class TraversedEdge(StrictModel):
    source: str
    target: str


class WorkflowPause(StrictModel):
    node: str | None = None
    stage: str | None = Field(default=None, exclude_if=_omit_none)
    pause_kind: str | None = Field(default=None, exclude_if=_omit_none)
    reason: str | None = None
    event_seq: int | None = Field(default=None, exclude_if=_omit_none)
    event_type: str | None = Field(default=None, exclude_if=_omit_none)


class FailureSummary(StrictModel):
    failure_count: int = 0
    human_intervention_count: int = 0
    active_pause_blocked: bool = False


class WorkflowView(StrictModel):
    name: str
    family: str = "sdlc"
    autonomy: str = "gated"
    topology: str | None = None
    stop_after: str | None = None
    graph: WorkflowGraph | None = None
    nodes: list[WorkflowNodeStatus]
    node_statuses: dict[str, str]
    traversed_edges: list[TraversedEdge]
    current_node: str | None = None
    paused: WorkflowPause | None = None
    failed_node: str | None = None
    last_error: str | None = None
    finished: bool


class CurrentTool(StrictModel):
    step: int
    tool: str
    target_hint: str


class RecentTool(StrictModel):
    step: int
    tool: str
    status: str
    duration_ms: int


class LiveProgress(StrictModel):
    driver_name: str | None = None
    current_tool: CurrentTool | None = None
    last_event_at: str | None = None
    recent_tools: list[RecentTool]
    steer_count: int
    preview: str | None = Field(default=None, exclude_if=_omit_none)


class ProviderRetryRecord(ProviderTimeoutRetry):
    event_seq: int
    actor: str


class TaskBlocker(StrictModel):
    task_id: str
    headline: str
    detail: str
    affected_task_ids: list[str]
    actions: list[str]


class SubagentStep(StrictModel):
    tool: str
    target: str
    status: str
    duration_ms: int


class ReceiptLLM(StrictModel):
    calls: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0


class ReceiptTool(StrictModel):
    tool: str
    status: str
    duration_ms: int


class ReceiptArtifacts(StrictModel):
    diff_added: int
    diff_removed: int
    checks_passed: int
    checks_total: int


class TurnReceipt(StrictModel):
    turn_id: str
    actor: str
    task_id: str | None = None
    llm: ReceiptLLM
    tools: list[ReceiptTool]
    artifacts: ReceiptArtifacts
    one_line: str


class ToolCallItem(StrictModel):
    step: int
    tool: str
    target: str
    status: str
    is_error: bool
    duration_ms: int
    output_preview: str


class TaskArtifacts(StrictModel):
    attempt_dir: str | None = None
    diff_patch: str
    check_logs: dict[str, str]
    verdicts: list[ReviewVerdict]
    tool_calls: list[ToolCallItem]
    manifest_md: str


class RecordedAttemptArtifacts(StrictModel):
    diff_patch: str
    manifest_md: str
    check_logs: dict[str, str]
    verdicts: list[ReviewVerdict]


class DagNode(StrictModel):
    task_id: str
    title: str
    objective: str
    status: str
    layer: int
    critical: bool
    attempt: int
    review_cycle: int
    max_cycles: int
    requirement_refs: list[str]
    design_refs: list[str]
    role: str
    kind: str
    deliverables: list[str]
    depends_on: list[str]
    write_scope: list[str]
    read_scope: list[str]
    last_error: str | None = None
    provider_retry: ProviderTimeoutRetry | None = None
    provider_retry_history: list[ProviderRetryRecord]
    live_progress: LiveProgress
    blocked_by: list[str]
    blocker: TaskBlocker | None = None
    accepted_risk_reason: str | None = None
    executor: str
    diagnostic_tool: str
    diagnostic_output: str
    diagnostic_attribution: str
    acceptance_checks: list[AcceptanceCheck]
    subagent_stream: list[SubagentStep]
    terminal_lines: list[str]
    receipt: TurnReceipt
    manifest_md: str
    artifacts: TaskArtifacts
    review_deferred: bool = False
    escape_hatch_rejections: int = 0
    escape_hatch_findings: list[str] = Field(default_factory=list)


class DagEdge(StrictModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source: str = Field(alias="from")
    target: str = Field(alias="to")
    critical: bool
    blocked_edge: bool


class DagView(StrictModel):
    nodes: list[DagNode]
    edges: list[DagEdge]


class SwimlaneItem(StrictModel):
    id: str
    task_id: str | None = None
    label: str
    status: str
    attempts: int
    summary: str
    actor: str


class SwimlaneRow(StrictModel):
    actor: str
    items: list[SwimlaneItem]


class WaterfallTurn(StrictModel):
    turn_id: str
    actor: str
    task_id: str | None = None
    title: str
    status: str
    summary: str
    duration_ms: int
    steps: int
    offset_pct: float
    width_pct: float
    receipt: TurnReceipt | None = None
    manifest_md: str


class DesignModuleRef(StrictModel):
    id: str
    name: str


class TraceabilityMatrix(StrictModel):
    requirement_id: str
    description: str
    source_ref: str
    acceptance_criteria: list[str]
    design_module_ids: list[str]
    design_modules: list[DesignModuleRef]
    task_ids: list[str]
    verification_status: str
    verification_label: str
    evidence_note: str


class DeliveryEvidence(StrictModel):
    delivery_version: str
    event_seq: int
    receipt_id: str
    check_position: int
    log_hash: str
    exit_code: int
    log: str


class DeliveryCriterion(StrictModel):
    requirement_id: str
    criterion_index: int
    text: str
    status: str
    reason: str
    risk_accepted: bool
    evidence: DeliveryEvidence | None = None


class DeliveryCounts(StrictModel):
    passed: int
    failed: int
    unverified: int


class DeliveryOutputView(StrictModel):
    output_dir: str
    windows_output_dir: str | None = None
    workspace_root: str
    same_as_workspace: bool = False
    file_count: int = 0
    top_level_entries: list[str] = Field(default_factory=list)
    deliverable_kind: str | None = None
    entrypoint: str | None = None
    launch_command: str | None = None
    windows_launch_command: str | None = None


class DeliveryAcceptance(StrictModel):
    spec_id: str
    spec_version: int
    spec_hash: str
    counts: DeliveryCounts
    criteria: list[DeliveryCriterion]
    output: DeliveryOutputView | None = None


class PostDagRoundItem(StrictModel):
    sequence: int
    reported_round: int
    event_seq: int
    created_at: str
    phase: Literal["verify", "recheck", "review", "repair"]
    outcome: Literal["passed", "failed", "applied", "rejected", "completed"]
    summary: str
    changed_paths: list[str] = Field(default_factory=list)
    repro_checked: int | None = None
    repro_failed: int | None = None


class PostDagSummary(StrictModel):
    status: Literal[
        "idle", "verifying", "repairing", "passed", "paused", "failed", "awaiting_human"
    ]
    total_rounds: int
    rounds: list[PostDagRoundItem] = Field(default_factory=list)
    latest_argus_verdict: ReviewVerdict | None = None


class ClarificationNoteView(StrictModel):
    event_seq: int
    created_at: str
    feedback: str
    consumed: bool


class DeliberationInterjectionView(StrictModel):
    stage: str
    target_id: str | None = None
    message: str
    repair_round_id: str | None = None
    actor: str = "human"
    created_at: str | None = None


class DeliberationStage1View(StrictModel):
    choices: list[DeliberationChoice] = Field(default_factory=list)
    code_conflicts: list[CodeConflictItem] = Field(default_factory=list)
    blocking_notes: list[CritiqueNote] = Field(default_factory=list)
    merged_notes: list[CritiqueNote] = Field(default_factory=list)
    interjections: list[DeliberationInterjectionView] = Field(default_factory=list)
    suppressed_duplicates: int = 0
    unresolved_blocking_ids: list[str] = Field(default_factory=list)
    four_agent: FourAgentDeliberation | None = None
    corruption_error: str | None = None


class DeliberationRoundView(StrictModel):
    stage: str
    round_index: int
    trigger: str
    status: Literal["started", "completed"] = "completed"
    target_id: str | None = None
    started_at: str | None = None
    completed_at: str | None = None


class DeliberationOptionView(StrictModel):
    option_id: str
    constraint_axis: str
    custom_constraint: str | None = None
    summary: str
    target_paths: list[str]
    key_seams: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    tradeoffs: list[str] = Field(default_factory=list)
    estimated_blast_radius: str = "medium"
    revision_index: int = 0
    near_duplicate_warning: str | None = None
    invalidated: bool = False
    invalidated_reason: str | None = None
    model: str | None = None
    revisions: list[OptionRevision] = Field(default_factory=list)


class DeliberationChallengeView(StrictModel):
    challenge_id: str
    target_option_id: str
    kind: Literal["fact_verification", "risk"]
    severity: str
    summary: str
    evidence_refs: list[str] = Field(default_factory=list)
    fact_verified: bool = False
    affected_premise: str | None = None
    resolved: bool = False
    disposition: DissentDisposition | None = None
    resolution_note: str | None = None


class DeliberationStage2View(StrictModel):
    spec_id: str | None = None
    spec_hash: str | None = None
    repo_facts: RepoContextBrief | None = None
    rounds: list[DeliberationRoundView] = Field(default_factory=list)
    options: list[DeliberationOptionView] = Field(default_factory=list)
    challenges: list[DeliberationChallengeView] = Field(default_factory=list)
    divergences: list[DivergencePoint] = Field(default_factory=list)
    interjections: list[DeliberationInterjectionView] = Field(default_factory=list)
    decision: DirectionDecision | None = None
    unresolved_blocking_ids: list[str] = Field(default_factory=list)


class DeliberationView(StrictModel):
    stage1: DeliberationStage1View | None = None
    stage2: DeliberationStage2View | None = None


class HermesWorkerView(StrictModel):
    worker_id: str
    thread_id: str
    delegation_id: str | None = None
    title: str
    role: str
    status: str
    workflow_name: str = ""
    driver_name: str = ""
    model: str | None = None
    workspace_isolation: str = "worktree"
    read_only: bool = False
    step_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    worktree_label: str | None = None
    worktree_path: str | None = None
    write_scope: list[str] = Field(default_factory=list)
    skill_refs: list[str] = Field(default_factory=list)
    task_prompt: str = ""
    stop_reason: str | None = None
    summary: str = ""
    last_action: str = ""
    last_activity_at: str | None = None
    changed_files_count: int = 0
    changed_files: list[str] = Field(default_factory=list)
    diff_stat: str = ""
    promoted: bool = False
    plan_step_id: str | None = None
    started_at: str
    updated_at: str
    finished_at: str | None = None


class DynamicGraphActionItem(StrictModel):
    event_seq: int
    event_type: str
    label: str
    detail: str = ""
    tool_name: str | None = None
    status: Literal["ok", "running", "warn", "error", "info"] = "info"
    duration_ms: int | None = None
    created_at: str


class DynamicGraphNode(StrictModel):
    node_id: str
    kind: Literal["zeus", "hermes", "worker", "argus", "delivery"]
    role: str
    god: str
    title: str
    subtitle: str = ""
    status: Literal[
        "pending",
        "running",
        "completed",
        "passed",
        "failed",
        "warning",
        "paused",
        "cancelled",
    ]
    is_planned: bool = False
    node_state: Literal["actual", "planned", "fence_pending"] = "actual"
    plan_step_id: str | None = None
    plan_phase: Literal["discover", "implement", "verify", "other"] | None = None
    plan_depends_on: list[str] = Field(default_factory=list)
    trigger_condition: str = ""
    verdict: Literal["pass", "fail", "partial", "unverified_only", "stop_loss"] | None = None
    round_index: int | None = None
    max_rounds: int | None = None
    worker_id: str | None = None
    delegation_id: str | None = None
    driver_name: str | None = None
    model: str | None = None
    step_count: int = 0
    tool_calls_count: int = 0
    duration_ms: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    summary: str = ""
    changed_files_count: int = 0
    blocking_count: int = 0
    advisory_count: int = 0
    unverified_count: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    actions: list[DynamicGraphActionItem] = Field(default_factory=list)


class DynamicGraphEdge(StrictModel):
    edge_id: str
    source: str
    target: str
    kind: Literal["dispatch", "spawn", "verify", "escalate", "plan_flow", "fence_flow"]
    label: str = ""
    is_planned: bool = False


class DynamicPlanProgress(StrictModel):
    completed_facts: int = 0
    running_facts: int = 0
    planned_remaining: int = 0
    includes_verify_fence: bool = False
    has_soft_plan: bool = False
    next_step_label: str | None = None


class DynamicRoleTokenBreakdown(StrictModel):
    role_id: Literal["zeus", "hermes", "hephaestus", "argus"]
    label: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    duration_ms: int = 0
    node_count: int = 0


class DynamicBenchmarkGuardView(StrictModel):
    guard_id: str = ""
    direction: str = "lower_is_better"
    baseline: float | None = None
    best: float | None = None
    current: float | None = None
    delta_pct: float | None = None
    rounds: int = 0
    kept_count: int = 0
    reverted_count: int = 0
    latest_decision: str = ""
    latest_hypothesis: str = ""


class DynamicExecutionGraph(StrictModel):
    mode: Literal["dynamic_hermes"] = "dynamic_hermes"
    nodes: list[DynamicGraphNode] = Field(default_factory=list)
    edges: list[DynamicGraphEdge] = Field(default_factory=list)
    role_breakdown: list[DynamicRoleTokenBreakdown] = Field(default_factory=list)
    total_tool_calls: int = 0
    total_tokens: int = 0
    total_duration_ms: int = 0
    latest_verdict: Literal[
        "pass", "fail", "partial", "unverified_only", "stop_loss"
    ] | None = None
    latest_round: int = 0
    stop_loss_triggered: bool = False
    benchmark_guard: DynamicBenchmarkGuardView | None = None
    plan_progress: DynamicPlanProgress = Field(default_factory=DynamicPlanProgress)


class RunProjection(StrictModel):
    run_id: str
    title: str
    raw_input: str
    workspace_root: str
    mode: str
    status: str
    status_badge: str = ""
    state_revision: int
    created_at: str
    updated_at: str
    workflow_name: str
    workflow: WorkflowView
    blueprint_completed: bool
    triage: TriageView | None = None
    recent_progress: RunProgressItem | None = None
    key_outputs: list[KeyOutputItem]
    spec_approved: bool
    design_approved: bool
    plan_approved: bool
    stage_pipeline: list[StagePipelineItem]
    budget: BudgetSummary
    progress: ProgressSummary
    hitl_banner: HitlBanner | None = None
    active_pause: WorkflowPause | None = None
    failure_summary: FailureSummary = Field(default_factory=FailureSummary)
    approval_reviews: dict[str, ApprovalReview]
    pending_resynthesis: bool = False
    resynthesis_error: str | None = None
    unresolved_blockers: list[UnresolvedBlockerInfo] = Field(default_factory=list)
    clarification_notes: list[ClarificationNoteView] = Field(default_factory=list)
    deliberation: DeliberationView | None = None
    deliberation_theater: DeliberationTheaterProjection | None = None
    spec: GoalSpec | None = None
    design: DesignSpec | None = None
    plan: TaskPlan | None = None
    dag: DagView
    swimlanes: list[SwimlaneRow]
    waterfall_turns: list[WaterfallTurn]
    traceability_matrix: list[TraceabilityMatrix]
    delivery_acceptance: DeliveryAcceptance | None = None
    post_dag: PostDagSummary | None = None
    hermes_workers: list[HermesWorkerView] = Field(default_factory=list)
    dynamic_execution_graph: DynamicExecutionGraph | None = None
    events: list[RunEvent]
    latest_event_seq: int


class RunProjectionResponse(StrictModel):
    ok: Literal[True] = True
    projection: RunProjection


class CommandResponse(StrictModel):
    ok: Literal[True] = True
    command_result: CommandResult
    projection: RunProjection


class ProviderStatus(StrictModel):
    id: str
    dialect: str = ""
    default_model: str = ""
    configured: bool = False
    env_vars: list[str] = Field(default_factory=list)
    kind: Literal["api", "driver"] = "api"
    label: str = ""
    available: bool = False
    models: list[ModelCatalogItem] = Field(default_factory=list)
    error: str | None = None
    supports_control_plane: bool = True


class ProvidersResponse(StrictModel):
    ok: Literal[True] = True
    providers: list[ProviderStatus]


class UpdateModelDefaultsRequest(StrictModel):
    primary: ModelSlotConfig | None = None
    worker: ModelSlotConfig | None = None
    reset: bool = False


class ModelDefaultsResponse(StrictModel):
    ok: Literal[True] = True
    defaults: RoleModelDefaults


class WorkflowSummary(StrictModel):
    name: str
    description: str
    family: str = "sdlc"
    autonomy: str = "gated"
    applicable_scenarios: list[str] = Field(default_factory=list)
    anti_patterns: list[str] = Field(default_factory=list)
    stop_after: str
    topology: str
    gates: dict[str, bool]
    graph: WorkflowGraph


class WorkflowsResponse(StrictModel):
    ok: Literal[True] = True
    workflows: list[WorkflowSummary]
    default_workflows: dict[str, str] = Field(default_factory=dict)


class DemoPreset(StrictModel):
    id: str
    case_id: str
    label: str
    title: str
    raw_input: str
    constraints: list[str]
    default_workflow: str
    workspace_summary: str
    clarification_hints: list[str]


class DemosResponse(StrictModel):
    ok: Literal[True] = True
    demos: list[DemoPreset]


class ActivityPreviews(StrictModel):
    attempt: int
    preview: str


class ActivityFrame(StrictModel):
    run_id: str
    previews: dict[str, ActivityPreviews]


# Forward references declared before their targets (ConflictResponse,
# AttemptArtifactsResponse) need an explicit rebuild once the module is complete.
ConflictResponse.model_rebuild()
AttemptArtifactsResponse.model_rebuild()


__all__ = [
    "AcceptRiskCommand",
    "ActivityFrame",
    "ActivityPreviews",
    "AddOptionCommand",
    "ApprovalReview",
    "ApproveDesignCommand",
    "ApprovePlanCommand",
    "ApproveSpecCommand",
    "AskAndRepairCommand",
    "AttemptArtifactsResponse",
    "BallHolder",
    "BudgetSummary",
    "ClarificationNoteView",
    "ClarifyCommand",
    "CommandRequest",
    "CommandResponse",
    "CommandResult",
    "ConflictResponse",
    "CreateRunRequest",
    "CreateRunResponse",
    "CreateWorkspaceRequest",
    "DagEdge",
    "DagNode",
    "DagView",
    "DeliberationChallengeView",
    "DeliberationInterjectionView",
    "DeliberationOptionView",
    "DeliberationRoundView",
    "DeliberationStage1View",
    "DeliberationStage2View",
    "DeliberationView",
    "DeliveryAcceptance",
    "DeliveryOutputView",
    "DeleteWorkspaceResponse",
    "DemoPreset",
    "DemosResponse",
    "DisposeDissentCommand",
    "ErrorResponse",
    "EventsResponse",
    "FilesystemBrowseEntry",
    "FilesystemBrowseQuery",
    "FilesystemBrowseResponse",
    "HealthResponse",
    "HitlBanner",
    "KeyOutputItem",
    "LiveProgress",
    "PantheonGod",
    "PantheonSeatSummary",
    "PauseCommand",
    "PauseInfo",
    "PendingAction",
    "PostDagRoundItem",
    "PostDagSummary",
    "PromoteToExecuteCommand",
    "ProviderConfig",
    "ProviderStatus",
    "ProvidersResponse",
    "ReassignHumanCommand",
    "ReopenRunCommand",
    "RequestRevisionCommand",
    "ResumeCommand",
    "RetryTaskCommand",
    "RetryWorkflowCommand",
    "RunListResponse",
    "RunProjection",
    "RunProjectionResponse",
    "RunProgressItem",
    "RunSummary",
    "SeatState",
    "SeedDemoResponse",
    "ModelCatalogItem",
    "ModelDefaultsResponse",
    "ModelOptionSpec",
    "ModelSlotConfig",
    "RoleModelDefaults",
    "UpdateModelDefaultsRequest",
    "SelectDirectionCommand",
    "StagePipelineItem",
    "SwimlaneRow",
    "TaskType",
    "TraceabilityMatrix",
    "WaterfallTurn",
    "WorkspaceListResponse",
    "WorkspaceMode",
    "WorkspaceResponse",
    "WorkspaceSummary",
    "WorkflowSummary",
    "WorkflowView",
    "WorkflowsResponse",
    "CreateZeusThreadRequest",
    "EscalationListResponse",
    "EscalationOverrideResponse",
    "EscalationResolveResponse",
    "EscalationResponse",
    "EscalationView",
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
    "ResolveEscalationRequest",
    "SendZeusMessageRequest",
    "SymmetricOptionView",
    "UpdateProfileRequest",
    "ZeusBudgetSummary",
    "ZeusDelegationView",
    "ZeusDriverStatus",
    "ZeusEngineStatusResponse",
    "ZeusMessageView",
    "ZeusProjectListResponse",
    "ZeusProjectView",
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

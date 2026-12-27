"""Pure Pydantic contracts and deterministic rules for Phase B Independent Verification.

This module stays inside ``olympus.core`` with zero sibling imports and zero
subprocess/filesystem side effects:
- Entity 1: ``AcceptanceSpec`` + built-in scenario ``PILOT_CHECKLIST_CATALOG``
- Entity 2: ``LaunchCard``, ``HoldoutCase``, ``HoldoutManifest``,
  ``HoldoutMutationProposal``, ``HoldoutApprovalRecord`` + hash-bound unlock checks
- Entity 3 & 4: ``LocalFastCheckReport`` + ``VerificationReceipt`` with
  deterministic anti-hallucination normalization and 2-round stop-loss bounds
- Phase B+ read-only event payload schema and ``project_verification_summary``
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from olympus.core.contracts import FingerprintedModel, StrictModel, new_id, utc_now

VERIFICATION_EVENT_SCHEMA_VERSION = 1
MAX_VERIFICATION_ROUNDS = 2

VerificationRiskTier = Literal["light", "standard", "full"]
AppKind = Literal["web", "api", "cli", "library", "fullstack"]
HoldoutKind = Literal["command", "http", "browser", "hybrid"]
HoldoutMutationAction = Literal["add", "update", "disable"]
IsolationLevel = Literal["os_bwrap", "policy_plus_integrity"]
VerificationItemStatus = Literal["passed", "failed", "unverified", "skipped"]
FindingSeverity = Literal["blocking", "advisory"]
VerificationVerdict = Literal["pass", "fail", "partial", "unverified_only"]
PilotCategory = Literal[
    "money_concurrency",
    "auth_permissions",
    "forms_edge_inputs",
    "data_migration",
    "ui_navigation",
    "external_degradation",
]

VERIFICATION_EVENT_SPEC_FROZEN = "verification.spec_frozen"
VERIFICATION_EVENT_FAST_CHECK_COMPLETED = "verification.fast_check_completed"
VERIFICATION_EVENT_ROUND_STARTED = "verification.round_started"
VERIFICATION_EVENT_ROUND_COMPLETED = "verification.round_completed"
VERIFICATION_EVENT_STOP_LOSS_ESCALATED = "verification.stop_loss_escalated"
VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED = "verification.extra_round_unlocked"
VERIFICATION_EVENT_HOLDOUT_PROPOSED = "verification.holdout_proposed"
VERIFICATION_EVENT_HOLDOUT_UPDATED = "verification.holdout_updated"


class PilotChecklistItem(StrictModel):
    """One reusable scenario pitfall check from the built-in Pilot Checklist."""

    item_id: str = Field(min_length=1)
    category: PilotCategory
    title: str = Field(min_length=1)
    check_prompt: str = Field(min_length=1)
    keywords: tuple[str, ...] = ()
    default_risk_tiers: tuple[VerificationRiskTier, ...] = ("standard", "full")
    recommended_evidence: str = ""


PILOT_CHECKLIST_CATALOG: tuple[PilotChecklistItem, ...] = (
    PilotChecklistItem(
        item_id="pilot-money-idempotency",
        category="money_concurrency",
        title="Double-submit & concurrent redemption guard",
        check_prompt=(
            "Rapid duplicate clicks or concurrent requests must not double-charge, "
            "double-redeem coupons, or create duplicate ledger records."
        ),
        keywords=(
            "coupon",
            "discount",
            "payment",
            "pay",
            "order",
            "checkout",
            "wallet",
            "balance",
            "billing",
            "refund",
            "concurrent",
            "race",
            "优惠券",
            "支付",
            "扣款",
            "下单",
            "余额",
            "并发",
            "退款",
        ),
        default_risk_tiers=("full",),
        recommended_evidence=(
            "Concurrent HTTP/API request log showing exactly one success "
            "and rejected duplicates."
        ),
    ),
    PilotChecklistItem(
        item_id="pilot-money-precision",
        category="money_concurrency",
        title="Exact rounding, threshold & partial refund math",
        check_prompt=(
            "Boundary thresholds (e.g., exact minimum spend, zero/negative totals, "
            "fractional cents, partial refunds) must stay exact without float drift."
        ),
        keywords=(
            "price",
            "amount",
            "coupon",
            "discount",
            "tax",
            "refund",
            "currency",
            "invoice",
            "decimal",
            "金额",
            "满减",
            "优惠券",
            "退款",
            "精度",
        ),
        default_risk_tiers=("full",),
        recommended_evidence=(
            "Automated test output covering exact threshold, boundary-1, "
            "and partial refund assertions."
        ),
    ),
    PilotChecklistItem(
        item_id="pilot-auth-cross-tenant",
        category="auth_permissions",
        title="Cross-user / cross-tenant ownership isolation",
        check_prompt=(
            "User B must receive 403/404 when reading, editing, or deleting resources "
            "owned by User A or another team/workspace."
        ),
        keywords=(
            "auth",
            "permission",
            "role",
            "admin",
            "user",
            "team",
            "tenant",
            "token",
            "delete",
            "api",
            "login",
            "权限",
            "鉴权",
            "越权",
            "租户",
            "登录",
            "删除",
        ),
        default_risk_tiers=("standard", "full"),
        recommended_evidence=(
            "API/HTTP response log for cross-user access returning 403 or 404 "
            "with target intact."
        ),
    ),
    PilotChecklistItem(
        item_id="pilot-auth-unauthenticated",
        category="auth_permissions",
        title="Unauthenticated & expired-session rejection",
        check_prompt=(
            "Protected routes, mutations, and APIs must reject missing or expired "
            "credentials cleanly without leaking sensitive payloads."
        ),
        keywords=(
            "auth",
            "session",
            "cookie",
            "jwt",
            "login",
            "token",
            "api",
            "endpoint",
            "权限",
            "登录",
            "会话",
        ),
        default_risk_tiers=("full",),
        recommended_evidence="HTTP status 401/302 trace for unauthenticated request.",
    ),
    PilotChecklistItem(
        item_id="pilot-form-empty-utf8",
        category="forms_edge_inputs",
        title="Empty, whitespace, extreme & non-ASCII/UTF-8 input safety",
        check_prompt=(
            "Empty strings, null fields, trailing slashes, special characters, and "
            "CJK/UTF-8 payloads must not crash parsers, validators, or storage."
        ),
        keywords=(
            "form",
            "input",
            "parse",
            "import",
            "email",
            "search",
            "filter",
            "url",
            "utf",
            "unicode",
            "csv",
            "json",
            "表单",
            "输入",
            "空值",
            "导入",
            "中文",
            "搜索",
            "筛选",
        ),
        default_risk_tiers=("light", "standard", "full"),
        recommended_evidence=(
            "Test or live request log exercising empty, malformed, "
            "and UTF-8/CJK inputs."
        ),
    ),
    PilotChecklistItem(
        item_id="pilot-form-preserve-on-error",
        category="forms_edge_inputs",
        title="Validation failure preserves user input & clear feedback",
        check_prompt=(
            "Invalid submission must show actionable field errors without wiping "
            "already-filled fields or silently discarding edits."
        ),
        keywords=(
            "form",
            "edit",
            "modal",
            "dialog",
            "save",
            "submit",
            "channel",
            "settings",
            "表单",
            "弹窗",
            "编辑",
            "校验",
            "保存",
        ),
        default_risk_tiers=("standard", "full"),
        recommended_evidence=(
            "Browser screenshot or DOM trace after invalid submit showing "
            "preserved values and error text."
        ),
    ),
    PilotChecklistItem(
        item_id="pilot-migration-legacy-rows",
        category="data_migration",
        title="Backward compatibility with pre-existing database rows",
        check_prompt=(
            "Running migrations on existing records created before this change must "
            "populate safe defaults and render/query old rows with zero errors."
        ),
        keywords=(
            "migration",
            "migrate",
            "schema",
            "column",
            "table",
            "sqlite",
            "postgres",
            "database",
            "db",
            "model",
            "field",
            "迁移",
            "数据库",
            "老数据",
            "表结构",
            "字段",
        ),
        default_risk_tiers=("full",),
        recommended_evidence="Migration log + query/page verification on seeded pre-change rows.",
    ),
    PilotChecklistItem(
        item_id="pilot-migration-dedup-integrity",
        category="data_migration",
        title="Import/write normalization & uniqueness integrity",
        check_prompt=(
            "Duplicate or normalized-equivalent keys (e.g. trailing slash URLs, case "
            "variants) must not leave corrupted or uneditable records."
        ),
        keywords=(
            "import",
            "dedup",
            "unique",
            "constraint",
            "url",
            "slug",
            "tag",
            "sync",
            "去重",
            "唯一",
            "导入",
        ),
        default_risk_tiers=("standard", "full"),
        recommended_evidence="Test log verifying duplicate import followed by clean edit/read.",
    ),
    PilotChecklistItem(
        item_id="pilot-ui-state-persistence",
        category="ui_navigation",
        title="Reload, pagination, scroll & modal echo fidelity",
        check_prompt=(
            "After saving or navigating back, updated values echo accurately and "
            "pagination/query parameters/scroll position do not unexpectedly reset."
        ),
        keywords=(
            "ui",
            "page",
            "modal",
            "dialog",
            "pagination",
            "scroll",
            "tag",
            "list",
            "view",
            "frontend",
            "button",
            "css",
            "style",
            "copy",
            "文案",
            "样式",
            "弹窗",
            "分页",
            "滚动",
            "页面",
            "前端",
        ),
        default_risk_tiers=("light", "standard", "full"),
        recommended_evidence="Playwright/browser screenshot before & after save/navigation.",
    ),
    PilotChecklistItem(
        item_id="pilot-ui-regression-smoke",
        category="ui_navigation",
        title="Primary user flow renders cleanly with zero console/500 errors",
        check_prompt=(
            "Key landing/detail views load cleanly with no unhandled JS exceptions, "
            "broken layouts, or HTTP 5xx responses."
        ),
        keywords=(
            "ui",
            "web",
            "frontend",
            "page",
            "css",
            "layout",
            "theme",
            "component",
            "样式",
            "文案",
            "页面",
            "界面",
        ),
        default_risk_tiers=("light", "standard", "full"),
        recommended_evidence="Browser screenshot + zero console error / 5xx log.",
    ),
    PilotChecklistItem(
        item_id="pilot-external-honest-unverified",
        category="external_degradation",
        title="External service failure & sandbox-unreachable honesty",
        check_prompt=(
            "Timeouts or 5xx responses from external APIs/webhooks degrade safely; "
            "external flows unreachable in sandbox are explicitly marked unverified."
        ),
        keywords=(
            "webhook",
            "notify",
            "notification",
            "smtp",
            "email",
            "stripe",
            "wechat",
            "alipay",
            "slack",
            "gotify",
            "apprise",
            "oauth",
            "third-party",
            "external",
            "通知",
            "外部",
            "微信",
            "邮件",
            "回调",
        ),
        default_risk_tiers=("standard", "full"),
        recommended_evidence=(
            "Error-handling test log + explicit unverified tag "
            "for real external gateway."
        ),
    ),
)

_FULL_RISK_KEYWORDS: tuple[str, ...] = (
    "payment",
    "billing",
    "checkout",
    "coupon",
    "discount",
    "refund",
    "wallet",
    "balance",
    "ledger",
    "auth",
    "permission",
    "rbac",
    "tenant",
    "security",
    "migration",
    "migrate",
    "schema",
    "database",
    "concurrent",
    "race",
    "delete",
    "支付",
    "扣款",
    "优惠券",
    "满减",
    "退款",
    "金额",
    "权限",
    "越权",
    "迁移",
    "数据库",
    "并发",
    "删除",
)

_LIGHT_RISK_KEYWORDS: tuple[str, ...] = (
    "typo",
    "copy",
    "readme",
    "docs",
    "doc ",
    "comment",
    "css",
    "style",
    "color",
    "label",
    "tooltip",
    "文案",
    "错别字",
    "样式",
    "颜色",
    "文档",
    "注释",
)

_HIGH_RISK_PATH_RE = re.compile(
    r"(migration|migrate|schema|auth|permission|billing|payment|checkout|security|sql)",
    re.IGNORECASE,
)
_LIGHT_PATH_RE = re.compile(
    r"(\.(md|css|scss|less|svg|txt)$|docs/|README)",
    re.IGNORECASE,
)


def infer_verification_risk_tier(
    task_text: str,
    changed_paths: Sequence[str] = (),
) -> VerificationRiskTier:
    """Deterministically classify task risk tier for verification cost control."""
    lowered = task_text.lower()
    if any(kw in lowered for kw in _FULL_RISK_KEYWORDS):
        return "full"
    if any(_HIGH_RISK_PATH_RE.search(path) for path in changed_paths):
        return "full"
    if changed_paths and all(_LIGHT_PATH_RE.search(path) for path in changed_paths):
        return "light"
    if any(kw in lowered for kw in _LIGHT_RISK_KEYWORDS):
        return "light"
    return "standard"


def select_pilot_checklist(
    task_text: str,
    *,
    risk_tier: VerificationRiskTier | None = None,
    changed_paths: Sequence[str] = (),
    max_items: int = 5,
) -> list[PilotChecklistItem]:
    """Select 3-5 relevant built-in Pilot Checklist items (1-2 for light tier)."""
    tier = risk_tier or infer_verification_risk_tier(task_text, changed_paths)
    haystack = f"{task_text} {' '.join(changed_paths)}".lower()
    target_count = min(max_items, 2 if tier == "light" else 5)
    min_count = 1 if tier == "light" else min(3, target_count)

    scored: list[tuple[int, int, PilotChecklistItem]] = []
    for index, item in enumerate(PILOT_CHECKLIST_CATALOG):
        hits = sum(1 for kw in item.keywords if kw in haystack)
        tier_bonus = 2 if tier in item.default_risk_tiers else 0
        score = hits * 3 + tier_bonus
        scored.append((score, -index, item))

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    selected: list[PilotChecklistItem] = []
    seen_ids: set[str] = set()
    for score, _neg_idx, item in scored:
        if len(selected) >= target_count:
            break
        if score <= 0 and len(selected) >= min_count:
            continue
        if item.item_id not in seen_ids:
            selected.append(item)
            seen_ids.add(item.item_id)

    for _score, _neg_idx, item in scored:
        if len(selected) >= min_count:
            break
        if item.item_id not in seen_ids:
            selected.append(item)
            seen_ids.add(item.item_id)
    return selected


class AcceptanceCriterion(StrictModel):
    """One verifiable acceptance requirement frozen into an AcceptanceSpec."""

    criterion_id: str = Field(default_factory=lambda: new_id("crit"), min_length=1)
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    category: PilotCategory | Literal["custom"] = "custom"
    must_verify: bool = True
    external_dep_name: str | None = None
    pilot_item_id: str | None = None


class AcceptanceSpec(FingerprintedModel):
    """Entity 1: Frozen pre-work acceptance checklist (read-only to builders)."""

    spec_id: str = Field(default_factory=lambda: new_id("aspec"), min_length=1)
    project_slug: str = Field(min_length=1)
    task_summary: str = Field(min_length=1)
    risk_tier: VerificationRiskTier = "standard"
    criteria: list[AcceptanceCriterion] = Field(min_length=1)
    pilot_checklist_ids: list[str] = Field(default_factory=list)
    frozen_by: Literal["user", "hermes_low_risk_auto"] = "user"
    frozen_at: datetime = Field(default_factory=utc_now)
    source_goal_spec_hash: str | None = None
    source_run_id: str | None = None

    def _hash_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "project_slug": self.project_slug,
            "task_summary": self.task_summary,
            "risk_tier": self.risk_tier,
            "criteria": [c.model_dump(mode="python") for c in self.criteria],
            "pilot_checklist_ids": sorted(self.pilot_checklist_ids),
        }
        if self.source_goal_spec_hash is not None:
            payload["source_goal_spec_hash"] = self.source_goal_spec_hash
        if self.source_run_id is not None:
            payload["source_run_id"] = self.source_run_id
        return payload


class FastCheckSpec(StrictModel):
    """One left-shifted local fast check command declared in a project's LaunchCard."""

    name: str = Field(min_length=1)
    command: str = Field(min_length=1)
    timeout_s: int = Field(default=60, ge=5, le=600)
    category: Literal["lint", "typecheck", "unit_test", "build", "custom"] = "custom"
    remediation_hint: str = ""


class UnavailableDependency(StrictModel):
    """An external service/gateway unreachable inside the local verification sandbox."""

    name: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    affected_flows: list[str] = Field(default_factory=list)
    fallback_note: str = ""


class LaunchCard(FingerprintedModel):
    """Project launch card under $OLYMPUS_HOME/projects/<slug>/verification/launch_card.yaml."""

    project_slug: str = Field(min_length=1)
    app_kind: AppKind = "cli"
    start_command: str | None = None
    healthcheck_url: str | None = None
    startup_timeout_s: int = Field(default=30, ge=3, le=300)
    seed_command: str | None = None
    fast_check_commands: list[FastCheckSpec] = Field(default_factory=list)
    unavailable_external_deps: list[UnavailableDependency] = Field(default_factory=list)
    browser_runtime: Literal["none", "playwright", "chromium"] = "none"
    env_allowlist: list[str] = Field(default_factory=list)
    auto_accept_new_holdout: bool = False
    require_os_holdout_isolation_for_full: bool = True
    notes: str = ""

    def _hash_payload(self) -> dict[str, Any]:
        return {
            "project_slug": self.project_slug,
            "app_kind": self.app_kind,
            "start_command": self.start_command,
            "healthcheck_url": self.healthcheck_url,
            "startup_timeout_s": self.startup_timeout_s,
            "seed_command": self.seed_command,
            "fast_check_commands": [c.model_dump(mode="python") for c in self.fast_check_commands],
            "unavailable_external_deps": [
                d.model_dump(mode="python") for d in self.unavailable_external_deps
            ],
            "browser_runtime": self.browser_runtime,
            "env_allowlist": sorted(self.env_allowlist),
            "auto_accept_new_holdout": self.auto_accept_new_holdout,
            "require_os_holdout_isolation_for_full": self.require_os_holdout_isolation_for_full,
            "notes": self.notes,
        }


class HoldoutCase(FingerprintedModel):
    """Entity 2: One out-of-repo holdout regression case hidden from builder workers."""

    case_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    title: str = Field(min_length=1)
    domain: str = Field(default="core", min_length=1)
    kind: HoldoutKind = "command"
    command: str | None = None
    steps: list[str] = Field(default_factory=list)
    expected_assertions: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    active: bool = True
    added_from_run_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_executable_or_steps(self) -> HoldoutCase:
        if not (self.command and self.command.strip()) and not self.steps:
            raise ValueError(
                "HoldoutCase requires either a non-empty command or at least one step."
            )
        return self

    def _hash_payload(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "title": self.title,
            "domain": self.domain,
            "kind": self.kind,
            "command": self.command,
            "steps": list(self.steps),
            "expected_assertions": list(self.expected_assertions),
            "tags": sorted(self.tags),
            "active": self.active,
        }


class HoldoutManifest(FingerprintedModel):
    """Deterministic SHA-256 manifest protecting holdout cases, launch card, and frozen specs."""

    project_slug: str = Field(min_length=1)
    version: int = Field(default=1, ge=1)
    case_hashes: dict[str, str] = Field(default_factory=dict)
    spec_hashes: dict[str, str] = Field(default_factory=dict)
    launch_card_hash: str = ""
    updated_at: datetime = Field(default_factory=utc_now)

    def _hash_payload(self) -> dict[str, Any]:
        return {
            "project_slug": self.project_slug,
            "version": self.version,
            "case_hashes": dict(sorted(self.case_hashes.items())),
            "spec_hashes": dict(sorted(self.spec_hashes.items())),
            "launch_card_hash": self.launch_card_hash,
        }


class HoldoutMutationProposal(FingerprintedModel):
    """Proposal to add a new holdout case or (with human unlock) update/disable an existing one."""

    proposal_id: str = Field(default_factory=lambda: new_id("hprop"), min_length=1)
    project_slug: str = Field(min_length=1)
    action: HoldoutMutationAction
    case_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    proposed_case: HoldoutCase | None = None
    rationale: str = Field(min_length=1)
    base_manifest_hash: str = Field(min_length=1)
    before_case_hash: str | None = None
    source_run_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_action_fields(self) -> HoldoutMutationProposal:
        if self.action in {"add", "update"}:
            if self.proposed_case is None:
                raise ValueError(f"action={self.action!r} requires proposed_case.")
            if self.proposed_case.case_id != self.case_id:
                raise ValueError(
                    f"proposed_case.case_id ({self.proposed_case.case_id!r}) "
                    f"must match proposal.case_id ({self.case_id!r})."
                )
        if self.action in {"update", "disable"} and not self.before_case_hash:
            raise ValueError(f"action={self.action!r} requires before_case_hash.")
        return self

    def _hash_payload(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "project_slug": self.project_slug,
            "action": self.action,
            "case_id": self.case_id,
            "proposed_case_hash": (
                self.proposed_case.content_hash if self.proposed_case is not None else None
            ),
            "rationale": self.rationale,
            "base_manifest_hash": self.base_manifest_hash,
            "before_case_hash": self.before_case_hash,
        }


class HoldoutApprovalRecord(StrictModel):
    """Human-only hash-bound approval unlocking a holdout proposal."""

    approval_id: str = Field(default_factory=lambda: new_id("hapr"), min_length=1)
    proposal_id: str = Field(min_length=1)
    proposal_hash: str = Field(min_length=1)
    base_manifest_hash: str = Field(min_length=1)
    approval_source: Literal["user"] = "user"
    approver: str = Field(default="user", min_length=1)
    note: str = ""
    escalation_id: str | None = None
    approved_at: datetime = Field(default_factory=utc_now)


def verify_holdout_approval(
    proposal: HoldoutMutationProposal,
    current_manifest: HoldoutManifest,
    approval: HoldoutApprovalRecord | None,
    *,
    auto_accept_new: bool = False,
) -> tuple[bool, str]:
    """Deterministically enforce asymmetric holdout governance.

    - ``add``: allowed automatically ONLY when ``auto_accept_new=True`` AND
      ``proposal.base_manifest_hash == current_manifest.content_hash``; otherwise
      requires a matching human ``HoldoutApprovalRecord``.
    - ``update`` / ``disable``: NEVER auto-accepted; strictly requires a matching
      human ``HoldoutApprovalRecord`` bound to both ``proposal.content_hash`` and
      ``current_manifest.content_hash``.
    """
    if proposal.base_manifest_hash != current_manifest.content_hash:
        return (
            False,
            "Stale holdout proposal: base_manifest_hash does not match current manifest.",
        )

    if proposal.action == "add":
        if proposal.case_id in current_manifest.case_hashes:
            return (
                False,
                f"Holdout case {proposal.case_id!r} already exists; "
                "use action='update' with human unlock.",
            )
        if auto_accept_new and approval is None:
            return True, "auto_accepted_new_case"
    else:
        existing_hash = current_manifest.case_hashes.get(proposal.case_id)
        if existing_hash is None:
            return False, f"Cannot {proposal.action} missing holdout case {proposal.case_id!r}."
        if existing_hash != proposal.before_case_hash:
            return (
                False,
                f"Stale holdout mutation: before_case_hash does not match "
                f"current case {proposal.case_id!r}.",
            )

    if approval is None:
        return (
            False,
            f"Human approval is required to {proposal.action} holdout case {proposal.case_id!r}.",
        )
    if approval.approval_source != "user":
        return False, "Holdout unlock rejected: approval_source must be 'user'."
    if approval.proposal_id != proposal.proposal_id:
        return False, "Holdout unlock rejected: approval.proposal_id mismatch."
    if approval.proposal_hash != proposal.content_hash:
        return False, "Holdout unlock rejected: approval.proposal_hash mismatch."
    if approval.base_manifest_hash != current_manifest.content_hash:
        return False, "Holdout unlock rejected: approval.base_manifest_hash mismatch."
    return True, "user_approved"


class LocalFastCheckItem(StrictModel):
    """Result of one left-shifted local fast check with an actionable remediation hint."""

    name: str = Field(min_length=1)
    command: str = Field(min_length=1)
    category: Literal["lint", "typecheck", "unit_test", "build", "custom"] = "custom"
    passed: bool
    exit_code: int
    duration_ms: int = Field(default=0, ge=0)
    output_excerpt: str = ""
    remediation_hint: str = ""


class LocalFastCheckReport(StrictModel):
    """Aggregated local fast-check report returned before heavy independent verification."""

    passed: bool
    total_duration_ms: int = Field(default=0, ge=0)
    checks: list[LocalFastCheckItem] = Field(default_factory=list)
    remediation_summary: str = ""


class VerificationItemResult(StrictModel):
    """Per-item verification status bound to real evidence or an honest unverified reason."""

    item_id: str = Field(min_length=1)
    source: Literal["acceptance_spec", "holdout", "exploratory"] = "acceptance_spec"
    title: str = Field(min_length=1)
    status: VerificationItemStatus
    evidence_ref: str = ""
    observed: str = ""
    unverified_reason: str = ""
    external_dep_name: str | None = None


class VerificationFinding(StrictModel):
    """Actionable defect reported by the Independent Verifier (blocking vs advisory)."""

    finding_id: str = Field(default_factory=lambda: new_id("vfind"), min_length=1)
    severity: FindingSeverity
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    repro_steps: list[str] = Field(default_factory=list)
    remediation_hint: str = ""
    evidence_ref: str = ""
    related_item_id: str | None = None


class VerificationReceipt(FingerprintedModel):
    """Entity 4: Structured, evidence-bound delivery receipt from one verification round."""

    receipt_id: str = Field(default_factory=lambda: new_id("vrcpt"), min_length=1)
    run_id: str = Field(min_length=1)
    project_slug: str = Field(min_length=1)
    round_index: int = Field(ge=1)
    max_rounds: int = Field(default=MAX_VERIFICATION_ROUNDS, ge=1)
    risk_tier: VerificationRiskTier = "standard"
    acceptance_spec_hash: str | None = None
    holdout_manifest_hash: str = ""
    isolation_level: IsolationLevel = "os_bwrap"
    verifier_driver: str = ""
    verifier_model: str | None = None
    verdict: VerificationVerdict = "fail"
    items: list[VerificationItemResult] = Field(default_factory=list)
    findings: list[VerificationFinding] = Field(default_factory=list)
    artifact_paths: list[str] = Field(default_factory=list)
    acceptance_total: int = Field(default=0, ge=0)
    acceptance_passed: int = Field(default=0, ge=0)
    acceptance_failed: int = Field(default=0, ge=0)
    acceptance_unverified: int = Field(default=0, ge=0)
    holdout_passed: int = Field(default=0, ge=0)
    holdout_failed: int = Field(default=0, ge=0)
    holdout_total: int = Field(default=0, ge=0)
    unverified_dependencies: list[str] = Field(default_factory=list)
    summary: str = ""
    duration_ms: int = Field(default=0, ge=0)
    budget_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    created_at: datetime = Field(default_factory=utc_now)

    @property
    def isolation_mode(self) -> IsolationLevel:
        return self.isolation_level

    @property
    def blocking_findings(self) -> list[VerificationFinding]:
        return [f for f in self.findings if f.severity == "blocking"]

    @property
    def advisory_findings(self) -> list[VerificationFinding]:
        return [f for f in self.findings if f.severity == "advisory"]

    @property
    def unverified_items(self) -> list[VerificationItemResult]:
        return [item for item in self.items if item.status == "unverified"]

    def _hash_payload(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "run_id": self.run_id,
            "project_slug": self.project_slug,
            "round_index": self.round_index,
            "risk_tier": self.risk_tier,
            "acceptance_spec_hash": self.acceptance_spec_hash,
            "holdout_manifest_hash": self.holdout_manifest_hash,
            "isolation_level": self.isolation_level,
            "verdict": self.verdict,
            "items": [i.model_dump(mode="python") for i in self.items],
            "findings": [f.model_dump(mode="python") for f in self.findings],
            "artifact_paths": sorted(self.artifact_paths),
            "acceptance_total": self.acceptance_total,
            "acceptance_passed": self.acceptance_passed,
            "acceptance_failed": self.acceptance_failed,
            "acceptance_unverified": self.acceptance_unverified,
            "holdout_passed": self.holdout_passed,
            "holdout_failed": self.holdout_failed,
            "holdout_total": self.holdout_total,
            "unverified_dependencies": sorted(self.unverified_dependencies),
        }


def validate_and_normalize_receipt(
    receipt: VerificationReceipt,
    *,
    acceptance_spec: AcceptanceSpec | None = None,
    required_criterion_ids: Sequence[str] = (),
    required_holdout_cases: Sequence[HoldoutCase] = (),
    unavailable_dep_names: Sequence[str] = (),
    existing_artifact_paths: Sequence[str] | None = None,
) -> tuple[VerificationReceipt, list[str]]:
    """Deterministically enforce anti-hallucination and strict coverage verdict rules.

    - Any ``passed`` item without a non-empty ``evidence_ref`` is downgraded to
      ``unverified``.
    - If ``existing_artifact_paths`` is provided, any ``passed`` item whose
      ``evidence_ref`` points to a missing file path (looks like a path with ``/``
      or file suffix) is downgraded to ``unverified``.
    - Any ``passed`` item tied to a dependency listed in ``unavailable_dep_names``
      is downgraded to ``unverified``.
    - If ``acceptance_spec`` or ``required_criterion_ids`` is supplied, any missing
      required criterion is synthesized explicitly as ``unverified``.
    - ``acceptance_*``, ``holdout_*``, ``unverified_dependencies``, and ``verdict``
      are recomputed deterministically:
      * any ``failed`` item or ``blocking`` finding -> ``"fail"``
      * zero ``passed`` items -> ``"unverified_only"``
      * any ``unverified`` item, skipped acceptance/holdout item, incomplete holdout,
        or bound ``acceptance_spec_hash`` with zero acceptance items -> ``"partial"``
      * only complete verified coverage -> ``"pass"``.
    """
    warnings: list[str] = []
    unavail_lower = {
        name.strip().lower(): name.strip()
        for name in unavailable_dep_names
        if name.strip()
    }
    known_artifacts = set(existing_artifact_paths) if existing_artifact_paths is not None else None
    normalized_items: list[VerificationItemResult] = []
    unverified_deps = set(receipt.unverified_dependencies)

    for item in receipt.items:
        dep_hit: str | None = None
        if item.external_dep_name and item.external_dep_name.strip().lower() in unavail_lower:
            dep_hit = unavail_lower[item.external_dep_name.strip().lower()]
        else:
            haystack = f"{item.title} {item.observed}".lower()
            for key, canonical in unavail_lower.items():
                if key in haystack:
                    dep_hit = canonical
                    break

        if item.status == "passed" and dep_hit is not None:
            unverified_deps.add(dep_hit)
            warnings.append(
                f"Downgraded item {item.item_id!r} to unverified: external dependency "
                f"{dep_hit!r} is declared unavailable in sandbox."
            )
            normalized_items.append(
                item.model_copy(
                    update={
                        "status": "unverified",
                        "external_dep_name": dep_hit,
                        "unverified_reason": (
                            item.unverified_reason
                            or f"External dependency '{dep_hit}' is unavailable in sandbox."
                        ),
                    }
                )
            )
            continue

        if item.status == "passed":
            ref = item.evidence_ref.strip()
            if not ref:
                warnings.append(
                    f"Downgraded item {item.item_id!r} to unverified: missing evidence_ref."
                )
                normalized_items.append(
                    item.model_copy(
                        update={
                            "status": "unverified",
                            "unverified_reason": (
                                "No verifiable evidence reference provided "
                                "(anti-hallucination guard)."
                            ),
                        }
                    )
                )
                continue
            looks_like_path = "/" in ref or ref.endswith(
                (".png", ".jpg", ".log", ".txt", ".json")
            )
            if known_artifacts is not None and looks_like_path and ref not in known_artifacts:
                warnings.append(
                    f"Downgraded item {item.item_id!r} to unverified: "
                    f"artifact path {ref!r} not found."
                )
                normalized_items.append(
                    item.model_copy(
                        update={
                            "status": "unverified",
                            "unverified_reason": (
                                f"Cited evidence artifact not found on disk: {ref}"
                            ),
                        }
                    )
                )
                continue

        if item.status == "unverified" and dep_hit is not None:
            unverified_deps.add(dep_hit)
        normalized_items.append(item)

    seen_acceptance_ids = {
        item.item_id for item in normalized_items if item.source == "acceptance_spec"
    }
    if acceptance_spec is not None:
        for criterion in acceptance_spec.criteria:
            if not criterion.must_verify or criterion.criterion_id in seen_acceptance_ids:
                continue
            dep_hit = None
            if (
                criterion.external_dep_name
                and criterion.external_dep_name.strip().lower() in unavail_lower
            ):
                dep_hit = unavail_lower[criterion.external_dep_name.strip().lower()]
                unverified_deps.add(dep_hit)
            warnings.append(
                f"Missing required acceptance criterion {criterion.criterion_id!r} "
                f"({criterion.title}); marked unverified."
            )
            normalized_items.append(
                VerificationItemResult(
                    item_id=criterion.criterion_id,
                    source="acceptance_spec",
                    title=criterion.title,
                    status="unverified",
                    external_dep_name=dep_hit or criterion.external_dep_name,
                    unverified_reason=(
                        f"External dependency '{dep_hit}' is unavailable in sandbox."
                        if dep_hit is not None
                        else (
                            "Required acceptance_spec criterion was not covered "
                            "by verifier output."
                        )
                    ),
                )
            )
            seen_acceptance_ids.add(criterion.criterion_id)

    for raw_cid in required_criterion_ids:
        cid = raw_cid.strip()
        if not cid or cid in seen_acceptance_ids:
            continue
        warnings.append(
            f"Missing required acceptance criterion {cid!r}; marked unverified."
        )
        normalized_items.append(
            VerificationItemResult(
                item_id=cid,
                source="acceptance_spec",
                title=cid,
                status="unverified",
                unverified_reason=(
                    "Required acceptance_spec criterion was not covered by verifier output."
                ),
            )
        )
        seen_acceptance_ids.add(cid)

    seen_holdout_ids = {item.item_id for item in normalized_items if item.source == "holdout"}
    for hcase in required_holdout_cases:
        if hcase.case_id in seen_holdout_ids:
            continue
        warnings.append(
            f"Missing required holdout case {hcase.case_id!r} ({hcase.title}); marked unverified."
        )
        normalized_items.append(
            VerificationItemResult(
                item_id=hcase.case_id,
                source="holdout",
                title=hcase.title,
                status="unverified",
                unverified_reason=(
                    "Required out-of-repo holdout case was not covered by verifier output."
                ),
            )
        )
        seen_holdout_ids.add(hcase.case_id)

    acceptance_items = [i for i in normalized_items if i.source == "acceptance_spec"]
    acceptance_total = len(acceptance_items)
    acceptance_passed = sum(1 for i in acceptance_items if i.status == "passed")
    acceptance_failed = sum(1 for i in acceptance_items if i.status == "failed")
    acceptance_unverified = sum(
        1 for i in acceptance_items if i.status in {"unverified", "skipped"}
    )

    holdout_items = [i for i in normalized_items if i.source == "holdout"]
    holdout_total = max(len(holdout_items), receipt.holdout_total)
    holdout_passed = (
        sum(1 for i in holdout_items if i.status == "passed")
        if holdout_items
        else min(receipt.holdout_passed, holdout_total)
    )
    holdout_failed = (
        sum(1 for i in holdout_items if i.status == "failed")
        if holdout_items
        else min(receipt.holdout_failed, max(0, holdout_total - holdout_passed))
    )

    has_blocking = (
        any(f.severity == "blocking" for f in receipt.findings)
        or any(i.status == "failed" for i in normalized_items)
        or holdout_failed > 0
    )
    has_passed = any(i.status == "passed" for i in normalized_items)
    has_unverified = any(i.status == "unverified" for i in normalized_items)
    has_skipped_required = any(
        i.status == "skipped" and i.source in {"acceptance_spec", "holdout"}
        for i in normalized_items
    )
    missing_bound_acceptance = (
        bool(receipt.acceptance_spec_hash)
        or acceptance_spec is not None
        or bool(required_criterion_ids)
    ) and acceptance_total == 0
    incomplete_holdout = holdout_total > 0 and holdout_passed < holdout_total
    has_incomplete_coverage = (
        has_unverified
        or has_skipped_required
        or missing_bound_acceptance
        or incomplete_holdout
    )

    verdict: VerificationVerdict
    if has_blocking:
        verdict = "fail"
    elif not has_passed:
        verdict = "unverified_only"
        if not normalized_items:
            warnings.append("Receipt had zero verified items; marked unverified_only.")
        elif not any(i.status == "unverified" for i in normalized_items):
            warnings.append("Receipt had zero passed items; marked unverified_only.")
    elif has_incomplete_coverage:
        verdict = "partial"
        warnings.append(
            "Receipt has incomplete verification coverage (unverified, skipped, or missing "
            "acceptance/holdout items); marked partial instead of pass."
        )
    else:
        verdict = "pass"

    filtered_artifacts = (
        [p for p in receipt.artifact_paths if p in known_artifacts]
        if known_artifacts is not None
        else list(receipt.artifact_paths)
    )

    normalized = receipt.model_copy(
        update={
            "items": normalized_items,
            "artifact_paths": filtered_artifacts,
            "acceptance_total": acceptance_total,
            "acceptance_passed": acceptance_passed,
            "acceptance_failed": acceptance_failed,
            "acceptance_unverified": acceptance_unverified,
            "holdout_passed": holdout_passed,
            "holdout_failed": holdout_failed,
            "holdout_total": holdout_total,
            "unverified_dependencies": sorted(unverified_deps),
            "verdict": verdict,
        }
    )
    return normalized, warnings


class VerificationStatusProjection(StrictModel):
    """Phase B+ read-only status projection consumed by the L0 live status card."""

    schema_version: int = VERIFICATION_EVENT_SCHEMA_VERSION
    current_phase: Literal[
        "idle",
        "spec_frozen",
        "fast_checking",
        "verifying",
        "passed",
        "failed_retrying",
        "stop_loss_escalated",
    ] = "idle"
    spec_hash: str | None = None
    risk_tier: VerificationRiskTier | None = None
    fast_check_passed: bool | None = None
    current_round: int = 0
    max_rounds: int = MAX_VERIFICATION_ROUNDS
    verdict: VerificationVerdict | None = None
    blocking_count: int = 0
    advisory_count: int = 0
    unverified_count: int = 0
    acceptance_total: int = 0
    acceptance_passed: int = 0
    acceptance_failed: int = 0
    acceptance_unverified: int = 0
    holdout_passed: int = 0
    holdout_failed: int = 0
    holdout_total: int = 0
    isolation_level: IsolationLevel | None = None
    isolation_mode: IsolationLevel | None = None
    stop_loss_triggered: bool = False
    escalation_id: str | None = None
    latest_receipt_path: str | None = None
    latest_receipt_hash: str | None = None
    artifact_paths: list[str] = Field(default_factory=list)
    pending_holdout_proposals: list[str] = Field(default_factory=list)
    duration_ms: int = 0
    budget_ratio: float | None = None


def project_verification_summary(
    events: Sequence[Mapping[str, Any]],
) -> VerificationStatusProjection:
    """Fold verification SQLite RunEvents into a Phase B+ L0 dashboard snapshot."""
    state: dict[str, Any] = {
        "schema_version": VERIFICATION_EVENT_SCHEMA_VERSION,
        "current_phase": "idle",
        "max_rounds": MAX_VERIFICATION_ROUNDS,
        "artifact_paths": [],
        "pending_holdout_proposals": [],
    }
    pending_proposals: list[str] = []

    for event in events:
        event_type = str(event.get("event_type") or "")
        raw_payload = event.get("payload")
        payload: Mapping[str, Any] = raw_payload if isinstance(raw_payload, Mapping) else {}

        if event_type == VERIFICATION_EVENT_SPEC_FROZEN:
            state["current_phase"] = "spec_frozen"
            state["spec_hash"] = payload.get("spec_hash")
            if payload.get("risk_tier") in {"light", "standard", "full"}:
                state["risk_tier"] = payload["risk_tier"]
        elif event_type == VERIFICATION_EVENT_FAST_CHECK_COMPLETED:
            state["fast_check_passed"] = bool(payload.get("passed", False))
            state["current_phase"] = "fast_checking"
            state["duration_ms"] = int(payload.get("duration_ms", 0) or 0)
        elif event_type == VERIFICATION_EVENT_ROUND_STARTED:
            state["current_phase"] = "verifying"
            state["current_round"] = int(payload.get("round", 0) or 0)
            state["max_rounds"] = int(
                payload.get("max_rounds", MAX_VERIFICATION_ROUNDS) or MAX_VERIFICATION_ROUNDS
            )
            if payload.get("risk_tier") in {"light", "standard", "full"}:
                state["risk_tier"] = payload["risk_tier"]
            if payload.get("isolation_level") in {"os_bwrap", "policy_plus_integrity"}:
                state["isolation_level"] = payload["isolation_level"]
                state["isolation_mode"] = payload["isolation_level"]
            if "holdout_count" in payload:
                state["holdout_total"] = int(payload.get("holdout_count", 0) or 0)
        elif event_type == VERIFICATION_EVENT_ROUND_COMPLETED:
            verdict = payload.get("verdict")
            state["current_round"] = int(payload.get("round", state.get("current_round", 0)) or 0)
            state["max_rounds"] = int(
                payload.get("max_rounds", MAX_VERIFICATION_ROUNDS) or MAX_VERIFICATION_ROUNDS
            )
            if verdict in {"pass", "fail", "partial", "unverified_only"}:
                state["verdict"] = verdict
            state["blocking_count"] = int(payload.get("blocking_count", 0) or 0)
            state["advisory_count"] = int(payload.get("advisory_count", 0) or 0)
            state["unverified_count"] = int(payload.get("unverified_count", 0) or 0)
            if "acceptance_total" in payload:
                state["acceptance_total"] = int(payload.get("acceptance_total", 0) or 0)
            if "acceptance_passed" in payload:
                state["acceptance_passed"] = int(payload.get("acceptance_passed", 0) or 0)
            if "acceptance_failed" in payload:
                state["acceptance_failed"] = int(payload.get("acceptance_failed", 0) or 0)
            if "acceptance_unverified" in payload:
                state["acceptance_unverified"] = int(payload.get("acceptance_unverified", 0) or 0)
            state["holdout_passed"] = int(payload.get("holdout_passed", 0) or 0)
            if "holdout_failed" in payload:
                state["holdout_failed"] = int(payload.get("holdout_failed", 0) or 0)
            state["holdout_total"] = int(
                payload.get("holdout_total", state.get("holdout_total", 0)) or 0
            )
            iso_val = payload.get("isolation_level") or payload.get("isolation_mode")
            if iso_val in {"os_bwrap", "policy_plus_integrity"}:
                state["isolation_level"] = iso_val
                state["isolation_mode"] = iso_val
            state["latest_receipt_path"] = payload.get("receipt_path")
            state["latest_receipt_hash"] = payload.get("receipt_hash")
            artifacts = payload.get("artifact_paths")
            if isinstance(artifacts, list):
                state["artifact_paths"] = [str(p) for p in artifacts]
            state["duration_ms"] = int(payload.get("duration_ms", 0) or 0)
            if payload.get("budget_ratio") is not None:
                state["budget_ratio"] = float(payload["budget_ratio"])
            if verdict == "pass":
                state["current_phase"] = "passed"
            elif verdict in {"fail", "partial", "unverified_only"}:
                state["current_phase"] = (
                    "stop_loss_escalated"
                    if state["current_round"] >= state["max_rounds"]
                    else "failed_retrying"
                )
            else:
                state["current_phase"] = "verifying"
        elif event_type == VERIFICATION_EVENT_STOP_LOSS_ESCALATED:
            state["current_phase"] = "stop_loss_escalated"
            state["stop_loss_triggered"] = True
            state["escalation_id"] = payload.get("escalation_id")
            if payload.get("receipt_hash"):
                state["latest_receipt_hash"] = payload["receipt_hash"]
            artifacts = payload.get("artifact_paths")
            if isinstance(artifacts, list):
                state["artifact_paths"] = [str(p) for p in artifacts]
        elif event_type == VERIFICATION_EVENT_HOLDOUT_PROPOSED:
            prop_id = str(payload.get("proposal_id") or "")
            if prop_id and prop_id not in pending_proposals:
                pending_proposals.append(prop_id)
        elif event_type == VERIFICATION_EVENT_HOLDOUT_UPDATED:
            prop_id = str(payload.get("proposal_id") or "")
            if prop_id in pending_proposals:
                pending_proposals.remove(prop_id)

    state["pending_holdout_proposals"] = pending_proposals
    return VerificationStatusProjection.model_validate(state)

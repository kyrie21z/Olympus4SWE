"""Pure Pydantic contracts and deterministic rules for Phase B Independent Verification.

This module stays inside ``olympus.core`` with zero sibling imports and zero
subprocess/filesystem side effects:
- Entity 1: ``AcceptanceSpec`` + deterministic risk-tier inference
- Entity 2: minimal ``LaunchCard``, ``HoldoutCase``, and ``HoldoutManifest``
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
IsolationLevel = Literal["os_bwrap", "policy_plus_integrity"]
VerificationItemStatus = Literal["passed", "failed", "unverified", "skipped"]
FindingSeverity = Literal["blocking", "advisory"]
VerificationVerdict = Literal["pass", "fail", "partial", "unverified_only"]

VERIFICATION_EVENT_SPEC_FROZEN = "verification.spec_frozen"
VERIFICATION_EVENT_FAST_CHECK_COMPLETED = "verification.fast_check_completed"
VERIFICATION_EVENT_ROUND_STARTED = "verification.round_started"
VERIFICATION_EVENT_ROUND_COMPLETED = "verification.round_completed"
VERIFICATION_EVENT_STOP_LOSS_ESCALATED = "verification.stop_loss_escalated"
VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED = "verification.extra_round_unlocked"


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


class AcceptanceCriterion(StrictModel):
    """One verifiable acceptance requirement frozen into an AcceptanceSpec."""

    criterion_id: str = Field(default_factory=lambda: new_id("crit"), min_length=1)
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    category: str = "custom"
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


_HTTP_STATUS_RE = re.compile(r"\b([45]\d{2})\b")
_CHROMIUM_4XX_CONSOLE_RE = re.compile(
    r"^Failed to load resource: the server responded with a status of (4\d{2})\b",
    re.IGNORECASE,
)


def _extract_forensic_http_status(
    detail: Mapping[str, Any],
    summary: str,
) -> int | None:
    raw_status = detail.get("status")
    if isinstance(raw_status, int):
        return raw_status
    if isinstance(raw_status, str) and raw_status.strip().isdigit():
        return int(raw_status.strip())
    match = _HTTP_STATUS_RE.search(summary)
    if match:
        return int(match.group(1))
    return None


def evaluate_forensic_events(
    events: Sequence[Mapping[str, Any]],
    *,
    evidence_ref: str = "",
) -> tuple[list[VerificationFinding], list[str]]:
    """Deterministically adjudicate Vision QA sidecar forensic events.

    - ``pageerror``, ``console_error``, and ``http_error`` with HTTP status >= 500
      produce ``blocking`` findings so receipts cannot silently pass.
    - ``http_error`` with HTTP 4xx produces a consolidated ``advisory`` finding
      preserving audit context without falsely blocking intentional negative/auth tests.
    """
    blocking_buckets: dict[tuple[str, str], list[int]] = {}
    advisory_4xx: dict[str, list[int]] = {}

    for ev in events:
        if not isinstance(ev, Mapping):
            continue
        kind = str(ev.get("kind") or "").strip().lower()
        summary = str(ev.get("summary") or "").strip()
        raw_step = ev.get("step")
        step_num = raw_step if isinstance(raw_step, int) and raw_step >= 0 else 0
        raw_detail = ev.get("detail")
        detail: Mapping[str, Any] = raw_detail if isinstance(raw_detail, Mapping) else {}

        if kind == "pageerror":
            key = ("pageerror", summary or "Unspecified pageerror")
            blocking_buckets.setdefault(key, []).append(step_num)
        elif kind == "console_error":
            if _CHROMIUM_4XX_CONSOLE_RE.match(summary):
                advisory_4xx.setdefault(summary, []).append(step_num)
            else:
                key = ("console_error", summary or "Unspecified console_error")
                blocking_buckets.setdefault(key, []).append(step_num)
        elif kind == "http_error":
            status = _extract_forensic_http_status(detail, summary)
            if status is not None and status >= 500:
                key = ("http_5xx", summary or f"HTTP {status}")
                blocking_buckets.setdefault(key, []).append(step_num)
            elif status is not None and 400 <= status < 500:
                label = summary or f"HTTP {status}"
                advisory_4xx.setdefault(label, []).append(step_num)

    findings: list[VerificationFinding] = []
    warnings: list[str] = []

    title_map = {
        "pageerror": "Vision QA sidecar detected uncaught pageerror",
        "console_error": "Vision QA sidecar detected browser console_error",
        "http_5xx": "Vision QA sidecar detected HTTP 5xx server error",
    }
    hint_map = {
        "pageerror": (
            "Fix the uncaught frontend runtime exception captured in sidecar_forensics.json "
            "and re-verify with Vision QA."
        ),
        "console_error": (
            "Resolve the runtime browser console.error captured in sidecar_forensics.json "
            "and confirm clean execution."
        ),
        "http_5xx": (
            "Fix the backend/API 5xx failure captured in sidecar_forensics.json and confirm "
            "the request succeeds cleanly."
        ),
    }

    for (category, summary), steps in blocking_buckets.items():
        unique_steps = sorted(set(steps))
        step_label = ", ".join(str(s) for s in unique_steps[:5])
        count_note = f" (x{len(steps)} at step(s) {step_label})" if steps else ""
        title = title_map[category]
        findings.append(
            VerificationFinding(
                severity="blocking",
                title=f"{title}: {summary[:96]}",
                description=(
                    f"Deterministic Vision QA sidecar forensics recorded {category}{count_note}: "
                    f"{summary}"
                ),
                repro_steps=[
                    f"Inspect Vision QA sidecar forensics artifact: {evidence_ref}"
                    if evidence_ref
                    else "Inspect Vision QA sidecar_forensics.json artifact.",
                    f"Reproduce step(s) {step_label} where `{category}` occurred.",
                ],
                remediation_hint=hint_map[category],
                evidence_ref=evidence_ref,
            )
        )
        warnings.append(
            f"Deterministic Vision QA forensics gate attached blocking finding for "
            f"{category}{count_note}: {summary[:120]}"
        )

    if advisory_4xx:
        samples = [
            f"{label} (step(s) {', '.join(str(s) for s in sorted(set(steps))[:4])})"
            for label, steps in list(advisory_4xx.items())[:8]
        ]
        extra_note = (
            f" (+{len(advisory_4xx) - 8} more unique 4xx signatures)"
            if len(advisory_4xx) > 8
            else ""
        )
        findings.append(
            VerificationFinding(
                severity="advisory",
                title=(
                    f"Vision QA sidecar observed {len(advisory_4xx)} HTTP 4xx "
                    "response signature(s) (non-blocking)"
                ),
                description=(
                    "Observed HTTP 4xx response(s) during Vision QA exploration: "
                    + "; ".join(samples)
                    + extra_note
                    + ". Retained as non-blocking advisory context so expected negative/auth "
                    "checks (e.g. 401/403/404) do not cause false-positive blocks."
                ),
                repro_steps=[
                    f"Review HTTP 4xx entries in {evidence_ref}"
                    if evidence_ref
                    else "Review HTTP 4xx entries in sidecar_forensics.json."
                ],
                remediation_hint=(
                    "Confirm whether each 4xx response was triggered intentionally by "
                    "negative/auth verification cases; fix any unintended client error."
                ),
                evidence_ref=evidence_ref,
            )
        )

    return findings, warnings


def validate_and_normalize_receipt(
    receipt: VerificationReceipt,
    *,
    acceptance_spec: AcceptanceSpec | None = None,
    required_criterion_ids: Sequence[str] = (),
    required_holdout_cases: Sequence[HoldoutCase] = (),
    unavailable_dep_names: Sequence[str] = (),
    existing_artifact_paths: Sequence[str] | None = None,
    sidecar_forensics_bundles: Sequence[tuple[str, Sequence[Mapping[str, Any]]]] = (),
    sidecar_forensics_errors: Sequence[tuple[str, str]] = (),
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

    normalized_findings: list[VerificationFinding] = list(receipt.findings)
    seen_finding_keys = {
        (f.severity, f.title, f.evidence_ref) for f in normalized_findings
    }
    for evidence_ref, events in sidecar_forensics_bundles:
        forensic_findings, forensic_warnings = evaluate_forensic_events(
            events,
            evidence_ref=evidence_ref,
        )
        warnings.extend(forensic_warnings)
        for finding in forensic_findings:
            finding_key = (finding.severity, finding.title, finding.evidence_ref)
            if finding_key not in seen_finding_keys:
                seen_finding_keys.add(finding_key)
                normalized_findings.append(finding)

    for evidence_ref, err_reason in sidecar_forensics_errors:
        integrity_finding = VerificationFinding(
            severity="blocking",
            title="Vision QA sidecar forensics integrity failure",
            description=(
                "Deterministic Vision QA forensics gate failed closed because "
                f"sidecar_forensics.json could not be validated: {err_reason}"
            ),
            repro_steps=[
                f"Inspect Vision QA sidecar forensics file: {evidence_ref}"
                if evidence_ref
                else "Inspect Vision QA sidecar_forensics.json file."
            ],
            remediation_hint=(
                "Re-run Vision QA to produce a valid JSON list in sidecar_forensics.json; "
                "corrupted or malformed forensics artifacts cannot pass verification."
            ),
            evidence_ref=evidence_ref,
        )
        integrity_key = (
            integrity_finding.severity,
            integrity_finding.title,
            integrity_finding.evidence_ref,
        )
        if integrity_key not in seen_finding_keys:
            seen_finding_keys.add(integrity_key)
            normalized_findings.append(integrity_finding)
        warnings.append(
            f"Deterministic Vision QA forensics gate failed closed on {evidence_ref}: {err_reason}"
        )

    has_blocking = (
        any(f.severity == "blocking" for f in normalized_findings)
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
            "findings": normalized_findings,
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
    }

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

    return VerificationStatusProjection.model_validate(state)

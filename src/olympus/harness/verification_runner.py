"""Local fast checks, deterministic holdout commands, and Independent Verifier helpers.

Strictly honors Invariant #7 (zero custom coding agent): heavy independent
verification always executes through an external ``AgentDriver`` spawned by
``WorkerOrchestrator`` with a fresh context and read-only access to the
out-of-repo holdout suite.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from olympus.core.locale import build_verifier_language_directive
from olympus.core.verification_contracts import (
    MAX_VERIFICATION_ROUNDS,
    AcceptanceSpec,
    FastCheckSpec,
    HoldoutCase,
    IsolationLevel,
    LaunchCard,
    LocalFastCheckItem,
    LocalFastCheckReport,
    VerificationFinding,
    VerificationItemResult,
    VerificationReceipt,
    VerificationRiskTier,
    validate_and_normalize_receipt,
)
from olympus.harness.parsing import extract_json_payload
from olympus.harness.vision_qa.client import reap_active_vision_qa_sessions
from olympus.harness.vision_qa.forensics import load_sidecar_forensics_bundles
from olympus.tools.aci import build_sandbox_env

_MAX_EXCERPT_CHARS = 1800
_NODE_ID_RE = re.compile(r"FAILED\s+([^\s]+)")
_FILE_LINE_RE = re.compile(r"([A-Za-z0-9_./-]+\.py:\d+)")
_WEB_UI_CRITERION_MARKERS: tuple[str, ...] = (
    "web ui",
    "frontend",
    "webpage",
    "browser",
    "playwright",
    "viewport",
    "screenshot",
    "visual qa",
    "网页",
    "前端界面",
    "页面渲染",
    "视觉验收",
    "浏览器",
)


def should_guide_vision_qa(
    *,
    launch_card: LaunchCard | None,
    acceptance_spec: AcceptanceSpec | None,
    holdout_cases: Sequence[HoldoutCase] = (),
) -> bool:
    """Return True only when the verification target exposes a runnable Web UI surface.

    Pure CLI, backend API, and library projects return False so Argus does not waste
    steps launching Headless Chromium.
    """
    if launch_card is not None:
        if launch_card.app_kind in {"web", "fullstack"}:
            return True
        if launch_card.browser_runtime in {"playwright", "chromium"}:
            return True
    if any(case.kind in {"browser", "hybrid"} for case in holdout_cases):
        return True
    if (
        launch_card is not None
        and launch_card.app_kind in {"cli", "library", "api"}
        and launch_card.browser_runtime == "none"
    ):
        return False
    if acceptance_spec is not None:
        text_parts = [acceptance_spec.task_summary]
        for criterion in acceptance_spec.criteria:
            text_parts.append(criterion.title)
            text_parts.append(criterion.description)
        blob = " ".join(part for part in text_parts if part).lower()
        if any(marker in blob for marker in _WEB_UI_CRITERION_MARKERS):
            return True
    return False


def derive_remediation_hint(
    command: str,
    output: str,
    *,
    custom_hint: str = "",
) -> str:
    """Attach an OpenAI-Harness-style actionable remediation hint to a failed fast check."""
    hints: list[str] = []
    if custom_hint.strip():
        hints.append(custom_hint.strip())

    lowered = f"{command}\n{output}".lower()
    if "test_architecture_invariants" in lowered:
        hints.append(
            "Architecture invariant failed: verify AGENTS.md layering rules (core purity, "
            "SDK isolation in providers/, no web/cli imports in runtime, Zeus 11-tool cap) "
            "and relocate cross-layer imports."
        )
    elif "ruff" in lowered or re.search(r"\b(e501|f401|i001|b\d{3}|sim\d{3})\b", lowered):
        file_ref = _FILE_LINE_RE.search(output)
        loc = f" starting at {file_ref.group(1)}" if file_ref else ""
        hints.append(
            f"Lint violation detected{loc}: fix the reported style/import issues "
            "(or run `uv run ruff check --fix .`) and re-run."
        )
    elif "mypy" in lowered or "error:" in lowered and ".py:" in output:
        file_ref = _FILE_LINE_RE.search(output)
        loc = f" at {file_ref.group(1)}" if file_ref else ""
        hints.append(
            f"Type-check error{loc}: align parameter/return types or narrow Optional values, "
            "then re-run mypy."
        )
    elif "pytest" in lowered or "assertionerror" in lowered or "failed " in lowered:
        node_match = _NODE_ID_RE.search(output)
        repro = f"Re-run `{node_match.group(1)}` to reproduce. " if node_match else ""
        hints.append(
            f"{repro}Fix the underlying defect in production code rather than weakening "
            "test assertions, then re-run."
        )
    elif "modulenotfounderror" in lowered or "importerror" in lowered:
        hints.append(
            "Import resolution failed: check module path, exported symbol names, and "
            "project virtualenv dependencies."
        )
    elif "timed out" in lowered or "timeout" in lowered:
        hints.append(
            "Check timed out: inspect blocking I/O, infinite retries, or background server "
            "processes left running during test teardown."
        )

    if not hints:
        hints.append(
            f"Inspect the failure excerpt from `{command}`, fix the root cause, and re-run."
        )
    return " ".join(hints)


def run_local_fast_checks(
    workspace_root: Path | str,
    *,
    launch_card: LaunchCard | None = None,
    extra_checks: Sequence[FastCheckSpec] = (),
    env_root: Path | str | None = None,
) -> LocalFastCheckReport:
    """Run left-shifted local fast checks with structured OpenAI-Harness remediation hints."""
    ws = Path(workspace_root).resolve()
    checks: list[FastCheckSpec] = []
    if launch_card is not None:
        checks.extend(launch_card.fast_check_commands)
    checks.extend(extra_checks)

    if not checks:
        return LocalFastCheckReport(
            passed=True,
            total_duration_ms=0,
            checks=[],
            remediation_summary="",
        )

    env = build_sandbox_env(ws, env_root or ws, strip_olympus_home=True)
    results: list[LocalFastCheckItem] = []
    remediation_lines: list[str] = []
    total_ms = 0

    for spec in checks:
        started = time.monotonic()
        try:
            proc = subprocess.run(
                ["bash", "-lc", spec.command],
                cwd=ws,
                env=env,
                capture_output=True,
                text=True,
                timeout=spec.timeout_s,
                check=False,
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            excerpt = combined[-_MAX_EXCERPT_CHARS:]
            passed = proc.returncode == 0
            hint = (
                ""
                if passed
                else derive_remediation_hint(
                    spec.command,
                    excerpt,
                    custom_hint=spec.remediation_hint,
                )
            )
            exit_code = proc.returncode
        except subprocess.TimeoutExpired as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            excerpt = f"Command timed out after {spec.timeout_s}s: {exc}"
            passed = False
            exit_code = 124
            hint = derive_remediation_hint(
                spec.command,
                excerpt,
                custom_hint=spec.remediation_hint,
            )

        total_ms += elapsed_ms
        results.append(
            LocalFastCheckItem(
                name=spec.name,
                command=spec.command,
                category=spec.category,
                passed=passed,
                exit_code=exit_code,
                duration_ms=elapsed_ms,
                output_excerpt=excerpt,
                remediation_hint=hint,
            )
        )
        if not passed:
            remediation_lines.append(f"[{spec.name}] {hint}")

    return LocalFastCheckReport(
        passed=all(item.passed for item in results),
        total_duration_ms=total_ms,
        checks=results,
        remediation_summary="\n".join(remediation_lines),
    )


def select_holdout_cases_for_tier(
    cases: Sequence[HoldoutCase],
    *,
    risk_tier: VerificationRiskTier,
    focus_domains: Sequence[str] = (),
) -> list[HoldoutCase]:
    """Select active holdout cases according to risk tier (cost vs. depth control)."""
    active = [c for c in cases if c.active]
    if risk_tier == "light":
        return []
    if risk_tier == "full" or not focus_domains:
        return active
    wanted = {d.strip().lower() for d in focus_domains if d.strip()}
    matched = [
        c
        for c in active
        if c.domain.lower() in wanted or any(tag.lower() in wanted for tag in c.tags)
    ]
    return matched if matched else active


def run_deterministic_holdout_commands(
    workspace_root: Path | str,
    cases: Sequence[HoldoutCase],
    *,
    artifacts_dir: Path,
    env_root: Path | str | None = None,
    timeout_s: int = 120,
) -> tuple[list[VerificationItemResult], list[VerificationFinding], list[str]]:
    """Execute command-based out-of-repo holdout cases directly and persist log artifacts."""
    ws = Path(workspace_root).resolve()
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    env = build_sandbox_env(ws, env_root or ws, strip_olympus_home=True)

    items: list[VerificationItemResult] = []
    findings: list[VerificationFinding] = []
    artifact_paths: list[str] = []

    for case in cases:
        if case.kind != "command" or not (case.command and case.command.strip()):
            continue
        log_path = artifacts_dir / f"holdout_{case.case_id}.log"
        started = time.monotonic()
        try:
            proc = subprocess.run(
                ["bash", "-lc", case.command],
                cwd=ws,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            body = (
                f"$ {case.command}\n"
                f"exit_code={proc.returncode} duration_ms={elapsed_ms}\n"
                f"--- STDOUT ---\n{proc.stdout or ''}\n"
                f"--- STDERR ---\n{proc.stderr or ''}\n"
            )
            passed = proc.returncode == 0
            excerpt = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-600:]
        except subprocess.TimeoutExpired as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            body = f"$ {case.command}\nTIMED OUT after {timeout_s}s ({elapsed_ms}ms): {exc}\n"
            passed = False
            excerpt = f"Timed out after {timeout_s}s"

        log_path.write_text(body, encoding="utf-8")
        artifact_str = str(log_path.resolve())
        artifact_paths.append(artifact_str)

        if passed:
            items.append(
                VerificationItemResult(
                    item_id=case.case_id,
                    source="holdout",
                    title=case.title,
                    status="passed",
                    evidence_ref=artifact_str,
                    observed=f"Holdout command exited 0 ({elapsed_ms}ms).",
                )
            )
        else:
            hint = derive_remediation_hint(case.command, excerpt)
            items.append(
                VerificationItemResult(
                    item_id=case.case_id,
                    source="holdout",
                    title=case.title,
                    status="failed",
                    evidence_ref=artifact_str,
                    observed=excerpt or "Holdout command exited non-zero.",
                )
            )
            findings.append(
                VerificationFinding(
                    severity="blocking",
                    title=f"Holdout regression failed: {case.title} ({case.case_id})",
                    description=(
                        "Existing out-of-repo holdout regression case failed against "
                        "the candidate workspace."
                    ),
                    repro_steps=[
                        f"Re-run out-of-repo holdout check '{case.case_id}' ({case.title}) "
                        "through the Independent Verifier.",
                        f"Review captured holdout failure output in {log_path.name}.",
                    ],
                    remediation_hint=hint,
                    evidence_ref=artifact_str,
                    related_item_id=case.case_id,
                )
            )

    return items, findings, artifact_paths




def _collect_verifier_text_samples(
    *,
    acceptance_spec: AcceptanceSpec | None,
    holdout_cases: Sequence[HoldoutCase],
    user_request: str | None = None,
) -> list[str]:
    samples: list[str] = []
    if acceptance_spec is not None:
        if acceptance_spec.task_summary:
            samples.append(acceptance_spec.task_summary)
        for criterion in acceptance_spec.criteria:
            if criterion.title:
                samples.append(criterion.title)
            if criterion.description:
                samples.append(criterion.description)
    if user_request and user_request.strip():
        samples.append(user_request.strip())
    for case in holdout_cases:
        if case.title:
            samples.append(case.title)
        samples.extend(step for step in case.steps if step)
        samples.extend(assertion for assertion in case.expected_assertions if assertion)
    return samples


def build_verifier_prompts(
    *,
    project_slug: str,
    run_id: str,
    round_index: int,
    risk_tier: VerificationRiskTier,
    acceptance_spec: AcceptanceSpec | None,
    launch_card: LaunchCard | None,
    holdout_cases: Sequence[HoldoutCase],
    artifacts_dir: Path,
    changed_files: Sequence[str] = (),
    deterministic_holdout_items: Sequence[VerificationItemResult] = (),
    test_diff_audit: Mapping[str, Any] | None = None,
    locale: str | None = None,
    user_request: str | None = None,
) -> tuple[str, str]:
    """Build fresh-context system and user prompts for the external Independent Verifier."""
    language_directive = build_verifier_language_directive(
        locale=locale,
        text_samples=_collect_verifier_text_samples(
            acceptance_spec=acceptance_spec,
            holdout_cases=holdout_cases,
            user_request=user_request,
        ),
        scope="independent_verifier",
    )
    vision_qa_applicable = should_guide_vision_qa(
        launch_card=launch_card,
        acceptance_spec=acceptance_spec,
        holdout_cases=holdout_cases,
    )
    vision_qa_dir = artifacts_dir / "vision_qa"
    if vision_qa_applicable:
        vision_qa_system_rule = (
            "6. BLACK-BOX VISION QA (WEB UI ONLY): Because this target exposes a Web UI, "
            "drive visual end-to-end exploration via deterministic `olympus vision-qa` CLI "
            "commands instead of DOM scraping:\n"
            f"   - Start: `olympus vision-qa start --url <url> --out-dir {vision_qa_dir}/<journey> "
            "--journey <journey>`\n"
            "   - Inspect returned `actor_image` PNGs and drive pixel actions (`click`, "
            "`double-click`, `type`, `press`, `scroll`, `wait-change`, `finding`, `status`), "
            "then close with `olympus vision-qa finish --session <dir> "
            '--status <PASS|FAIL|STALLED> --summary "..."` so `steps/*.png`, '
            "`sidecar_forensics.json`, and `report.md` persist under `artifacts_dir`.\n"
            "   - Sidecar forensics (`pageerror`, `console_error`, `HTTP >= 500`) are enforced "
            "deterministically after your turn; HTTP 4xx is recorded as non-blocking advisory "
            "context for negative/auth tests.\n"
            "   - If `olympus vision-qa start` returns `unavailable: true` (Playwright/Chromium "
            "missing), do NOT crash or fake-pass: mark affected visual items "
            "`status='unverified'` with `external_dep_name='playwright_chromium'` and cite "
            "the returned `reason`.\n"
            "7. OUTPUT FORMAT: End your turn with a single ```json ... ``` block matching the "
            "requested VerificationReceipt schema.\n"
            f"8. {language_directive}"
        )
    else:
        vision_qa_system_rule = (
            "6. NO UNNECESSARY BROWSER LAUNCH: This target is a non-Web-UI deliverable "
            "(CLI/API/library). Do NOT invoke `olympus vision-qa` or launch Chromium; verify "
            "directly via real CLI/HTTP/test commands.\n"
            "7. OUTPUT FORMAT: End your turn with a single ```json ... ``` block matching the "
            "requested VerificationReceipt schema.\n"
            f"8. {language_directive}"
        )

    system_prompt = (
        "You are an INDEPENDENT VERIFIER running with a completely fresh context. "
        "You did NOT write the candidate code and must NOT trust any claim that it works.\n"
        "Core Verification Rules:\n"
        "1. READ-ONLY REPO POLICY: Do not modify repository source files. Write real evidence "
        f"artifacts (screenshots, HTTP traces, command logs) ONLY inside {artifacts_dir}.\n"
        "2. NO EVIDENCE = NOT PASSED: Every item marked 'passed' MUST cite a concrete "
        "evidence_ref (real artifact path under the artifacts directory or exact captured "
        "command exit/output).\n"
        "3. HONEST UNVERIFIED: Any flow depending on an external dependency unavailable in "
        "sandbox (listed in LaunchCard.unavailable_external_deps or unreachable at runtime) "
        "MUST be marked status='unverified' with a clear unverified_reason — NEVER fake green.\n"
        "4. SEVERITY SPLIT: Classify defects strictly as 'blocking' (red card: crashes, wrong "
        "behavior, regressions, security/permission/data bugs) or 'advisory' (yellow card: "
        "minor polish/suggestions that should not block delivery). Include concrete repro_steps "
        "and remediation_hint for every blocking finding.\n"
        "5. EXISTING TEST-DIFF AUDIT (ALLOW SPEC-ALIGNED UPDATES, BLOCK SILENT TEST WEAKENING): "
        "When `test_diff_audit.entries` is non-empty, audit every modified or deleted existing "
        "test file against the latest frozen GoalSpec / `acceptance_spec`: "
        "(a) If the old test genuinely became outdated because the frozen GoalSpec contract "
        "evolved, ALLOW it and explicitly note in your receipt `summary` how many existing "
        "tests were updated to match the new specification (e.g. 'Updated N existing test(s) "
        "to match the evolved GoalSpec / 随新规格更新了 N 处既有测试'). "
        "(b) If there is NO contract basis in the frozen GoalSpec — e.g., assertions were "
        "loosened, `skip`/`xfail` markers were added, or existing tests were deleted to force "
        "a green build — REJECT with a `blocking` (red card) finding citing the exact file, "
        "removed/altered assertions, and concrete `repro_steps`.\n"
        f"{vision_qa_system_rule}"
    )

    payload: dict[str, Any] = {
        "project_slug": project_slug,
        "run_id": run_id,
        "round_index": round_index,
        "max_rounds": MAX_VERIFICATION_ROUNDS,
        "risk_tier": risk_tier,
        "artifacts_dir": str(artifacts_dir),
        "vision_qa_applicable": vision_qa_applicable,
        "changed_files": list(changed_files),
        "launch_card": launch_card.model_dump(mode="json") if launch_card is not None else None,
        "acceptance_spec": (
            acceptance_spec.model_dump(mode="json") if acceptance_spec is not None else None
        ),
        "holdout_cases_read_only": [c.model_dump(mode="json") for c in holdout_cases],
        "already_executed_holdout_items": [
            i.model_dump(mode="json") for i in deterministic_holdout_items
        ],
    }
    if vision_qa_applicable:
        payload["vision_qa_artifacts_dir"] = str(vision_qa_dir)
    if test_diff_audit is not None:
        payload["test_diff_audit"] = dict(test_diff_audit)

    output_schema_hint = {
        "summary": "One-paragraph factual verification summary.",
        "items": [
            {
                "item_id": "criterion_id or holdout case_id",
                "source": "acceptance_spec | holdout | exploratory",
                "title": "Short requirement title",
                "status": "passed | failed | unverified | skipped",
                "evidence_ref": "Absolute path inside artifacts_dir or concrete command trace",
                "observed": "What you actually observed at runtime",
                "unverified_reason": "Required when status == 'unverified'",
                "external_dep_name": "Optional unavailable external dep name",
            }
        ],
        "findings": [
            {
                "severity": "blocking | advisory",
                "title": "Defect title",
                "description": "What failed and why it matters",
                "repro_steps": ["Step 1", "Step 2"],
                "remediation_hint": "Exact guidance on how the builder should fix it",
                "evidence_ref": "Absolute path inside artifacts_dir or command output",
                "related_item_id": "Optional criterion_id or case_id",
            }
        ],
        "artifact_paths": ["Absolute paths of real screenshots/logs created inside artifacts_dir"],
        "unverified_dependencies": ["Names of external services not verifiable in sandbox"],
    }

    user_prompt = (
        "Execute independent verification against the current workspace using the launch card, "
        "frozen acceptance criteria, and read-only out-of-repo holdout suite below.\n\n"
        "--- Verification Context (JSON) ---\n"
        f"{json.dumps(payload, indent=2, ensure_ascii=False)}\n\n"
        "--- Required Final Output JSON Shape ---\n"
        f"```json\n{json.dumps(output_schema_hint, indent=2, ensure_ascii=False)}\n```\n"
        "Run the real software (web browser/Playwright screenshots, HTTP/API concurrency & edge "
        "requests, or CLI artifact checks as applicable), save raw evidence files into "
        f"{artifacts_dir}, and return the final JSON receipt.\n"
        f"{language_directive}"
    )
    return system_prompt, user_prompt


def _collect_existing_artifacts(artifacts_dir: Path) -> set[str]:
    if not artifacts_dir.is_dir():
        return set()
    return {str(p.resolve()) for p in artifacts_dir.rglob("*") if p.is_file()}


def parse_verifier_receipt_output(
    raw_text: str,
    *,
    run_id: str,
    project_slug: str,
    round_index: int,
    max_rounds: int = MAX_VERIFICATION_ROUNDS,
    risk_tier: VerificationRiskTier,
    acceptance_spec_hash: str | None,
    holdout_manifest_hash: str,
    isolation_level: IsolationLevel,
    verifier_driver: str,
    verifier_model: str | None,
    unavailable_dep_names: Sequence[str],
    artifacts_dir: Path,
    acceptance_spec: AcceptanceSpec | None = None,
    required_holdout_cases: Sequence[HoldoutCase] = (),
    deterministic_holdout_items: Sequence[VerificationItemResult] = (),
    deterministic_holdout_findings: Sequence[VerificationFinding] = (),
    deterministic_artifact_paths: Sequence[str] = (),
    duration_ms: int = 0,
    budget_ratio: float | None = None,
) -> tuple[VerificationReceipt, list[str]]:
    """Parse external verifier text output and enforce deterministic anti-hallucination rules."""
    reap_warnings = reap_active_vision_qa_sessions(artifacts_dir)
    existing_artifacts = _collect_existing_artifacts(artifacts_dir) | set(
        deterministic_artifact_paths
    )
    payload_str = extract_json_payload(raw_text)
    parse_error: str | None = None
    parsed: dict[str, Any] = {}
    if not payload_str:
        parse_error = "Independent verifier returned empty output with no JSON receipt."
    else:
        try:
            loaded = json.loads(payload_str)
            if not isinstance(loaded, dict):
                parse_error = "Independent verifier JSON output must be a JSON object."
            else:
                parsed = loaded
        except json.JSONDecodeError as exc:
            parse_error = f"Independent verifier returned malformed JSON receipt: {exc}"

    items: list[VerificationItemResult] = list(deterministic_holdout_items)
    seen_source_ids = {(i.source, i.item_id) for i in items}
    findings: list[VerificationFinding] = list(deterministic_holdout_findings)
    artifact_paths: list[str] = list(deterministic_artifact_paths)
    unverified_deps: list[str] = []
    summary = ""

    if parse_error is not None:
        findings.append(
            VerificationFinding(
                severity="blocking",
                title="Independent verifier receipt parse failure",
                description=parse_error,
                repro_steps=["Inspect verifier raw output and ensure valid JSON receipt format."],
                remediation_hint=(
                    "Re-run verification ensuring the external verifier outputs the required "
                    "structured JSON receipt block."
                ),
            )
        )
        summary = parse_error
    else:
        summary = str(parsed.get("summary") or "").strip()
        raw_items = parsed.get("items") or []
        if isinstance(raw_items, list):
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                try:
                    item = VerificationItemResult.model_validate(entry)
                except Exception:
                    continue
                if (item.source, item.item_id) in seen_source_ids and item.source == "holdout":
                    continue
                seen_source_ids.add((item.source, item.item_id))
                items.append(item)

        raw_findings = parsed.get("findings") or []
        if isinstance(raw_findings, list):
            for entry in raw_findings:
                if not isinstance(entry, dict):
                    continue
                try:
                    findings.append(VerificationFinding.model_validate(entry))
                except Exception:
                    continue

        raw_artifacts = parsed.get("artifact_paths") or []
        if isinstance(raw_artifacts, list):
            for p in raw_artifacts:
                p_str = str(p).strip()
                if p_str and p_str not in artifact_paths:
                    artifact_paths.append(p_str)

        raw_unavail = parsed.get("unverified_dependencies") or []
        if isinstance(raw_unavail, list):
            unverified_deps = [str(d).strip() for d in raw_unavail if str(d).strip()]

    # Always include every real artifact saved under artifacts_dir so evidence is discoverable.
    for real_path in sorted(existing_artifacts):
        if real_path not in artifact_paths:
            artifact_paths.append(real_path)

    raw_receipt = VerificationReceipt(
        run_id=run_id,
        project_slug=project_slug,
        round_index=round_index,
        max_rounds=max_rounds,
        risk_tier=risk_tier,
        acceptance_spec_hash=acceptance_spec_hash,
        holdout_manifest_hash=holdout_manifest_hash,
        isolation_level=isolation_level,
        verifier_driver=verifier_driver,
        verifier_model=verifier_model,
        items=items,
        findings=findings,
        artifact_paths=artifact_paths,
        unverified_dependencies=unverified_deps,
        summary=summary or "Independent verification completed.",
        duration_ms=duration_ms,
        budget_ratio=budget_ratio,
    )
    forensics_bundles, forensics_errors = load_sidecar_forensics_bundles(artifacts_dir)
    normalized, warnings = validate_and_normalize_receipt(
        raw_receipt,
        acceptance_spec=acceptance_spec,
        required_holdout_cases=required_holdout_cases,
        unavailable_dep_names=unavailable_dep_names,
        existing_artifact_paths=sorted(existing_artifacts),
        sidecar_forensics_bundles=forensics_bundles,
        sidecar_forensics_errors=forensics_errors,
    )
    return normalized, [*reap_warnings, *warnings]


def build_stop_loss_escalation_draft(
    receipt: VerificationReceipt,
    *,
    receipt_path: Path | str,
    acceptance_spec_hash: str | None = None,
) -> dict[str, Any]:
    """Build a Zeus-compatible high-risk escalation draft when 2-round stop-loss trips."""
    blocking_titles = [f.title for f in receipt.blocking_findings[:5]]
    unverified_titles = [
        f"{item.item_id} ({item.title})" for item in receipt.unverified_items[:5]
    ]
    evidence: list[str] = [
        f"Consumed rounds: {receipt.round_index}/{receipt.max_rounds} (verdict={receipt.verdict})",
        f"Verification receipt: {receipt_path} (hash={receipt.content_hash})",
        (
            f"Acceptance coverage: {receipt.acceptance_passed}/{receipt.acceptance_total} passed, "
            f"{receipt.acceptance_failed} failed, {receipt.acceptance_unverified} unverified; "
            f"holdout: {receipt.holdout_passed}/{receipt.holdout_total} passed "
            f"({receipt.holdout_failed} failed)"
        ),
    ]
    if acceptance_spec_hash:
        evidence.append(f"Frozen acceptance_spec_hash: {acceptance_spec_hash}")
    repro_steps_flat: list[str] = []
    for finding in receipt.blocking_findings[:3]:
        repro_str = " -> ".join(step.strip() for step in finding.repro_steps[:3] if step.strip())
        if repro_str:
            repro_steps_flat.append(f"{finding.title}: {repro_str}")
            evidence.append(
                f"[BLOCKING] {finding.title}: {finding.description} | Repro: {repro_str}"
            )
        else:
            evidence.append(f"[BLOCKING] {finding.title}: {finding.description}")
    for item in receipt.unverified_items[:3]:
        reason = item.unverified_reason or item.observed or "not verified"
        evidence.append(f"[UNVERIFIED] {item.item_id} ({item.title}): {reason}")
    for path in receipt.artifact_paths[:3]:
        evidence.append(f"Evidence artifact: {path}")

    limitations = [
        f"Unverified external dependency in sandbox: {dep}"
        for dep in receipt.unverified_dependencies
    ]
    if receipt.isolation_level != "os_bwrap":
        limitations.append(f"Holdout isolation ran in degraded mode: {receipt.isolation_level}")

    detail_parts: list[str] = []
    if blocking_titles:
        detail_parts.append("; ".join(blocking_titles))
    if unverified_titles:
        detail_parts.append("unverified: " + "; ".join(unverified_titles))
    detail_str = " | ".join(detail_parts) if detail_parts else receipt.summary
    summary = (
        f"Independent verification hit the {receipt.max_rounds}-round stop-loss cap "
        f"(consumed {receipt.round_index}/{receipt.max_rounds} rounds, verdict={receipt.verdict}, "
        f"{len(receipt.blocking_findings)} blocking, "
        f"{len(receipt.unverified_items)} unverified): {detail_str}"
    )
    return {
        "pause_kind": "verification_stop_loss",
        "category": "blocked",
        "risk_tier": "high",
        "artifact_hash": receipt.content_hash,
        "consumed_rounds": receipt.round_index,
        "max_rounds": receipt.max_rounds,
        "verdict": receipt.verdict,
        "failure_summary": receipt.summary,
        "repro_steps": repro_steps_flat,
        "question_summary": summary,
        "recommended_option_id": "unlock_extra_round",
        "options": [
            {
                "option_id": "unlock_extra_round",
                "label": "解锁再修 1 轮 (Unlock 1 extra remediation round)",
                "summary": (
                    "Unlock one additional builder fix + independent verification round "
                    "focused strictly on the remaining blocking defects."
                ),
                "failure_cost": "Consumes additional token/time budget and may still fail.",
                "is_do_nothing_baseline": False,
            },
            {
                "option_id": "takeover_or_pause",
                "label": "暂停保留现场人工接管 (Pause & preserve workspace for human takeover)",
                "summary": (
                    "Freeze the current worktree and evidence bundle so a human engineer "
                    "can inspect artifacts and finish or override manually."
                ),
                "failure_cost": "Requires manual engineering time to inspect and resume.",
                "is_do_nothing_baseline": False,
            },
            {
                "option_id": "abort_delivery",
                "label": "终止本次交付 (Abort delivery & keep workspace unpromoted)",
                "summary": (
                    "Halt automated retries and discard/hold unverified changes without "
                    "promoting them into the main checkout."
                ),
                "failure_cost": "Task remains incomplete until manually redesigned.",
                "is_do_nothing_baseline": True,
            },
        ],
        "hermes_evidence": evidence,
        "known_limitations": limitations,
        "residual_risk": (
            "Promoting unverified code while blocking findings remain risks user-facing "
            "regressions or data/security defects."
        ),
    }

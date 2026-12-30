"""Deterministic completion evidence extraction, screenshot selection, and fallback reporting.

All filesystem and SQLite access in this module is strictly read-only. Security invariants
for verification artifact paths (symlink rejection, ``receipts/<run_id>/artifacts/...``
confinement, extension allowlist, size limit, URL encoding) are reused directly from
``olympus.web.verification_api``.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from olympus.core.contracts import ProjectRecord, ZeusMessage
from olympus.core.global_contracts import fence_untrusted_data
from olympus.core.global_store import open_sqlite_readonly
from olympus.core.verification_contracts import VerificationReceipt
from olympus.web.verification_api import (
    _SAFE_RUN_ID_RE,
    IMAGE_ARTIFACT_EXTENSIONS,
    MAX_VERIFICATION_ARTIFACT_BYTES,
    _has_symlink_below,
    _load_run_to_delegation_map,
    _resolve_safe_artifact_entry,
    _resolve_verification_dir,
    redact_sensitive_text,
)

MAX_COMPLETION_SCREENSHOTS = 4
_MAX_DISK_SCAN_FILES = 64
_MD_IMAGE_LINK_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_VERIFICATION_URL_PREFIX = "/api/projects/"

_HIGH_PRIORITY_IMAGE_KEYWORDS: tuple[str, ...] = (
    "final",
    "overview",
    "home",
    "main",
    "hero",
    "vision",
    "keyframe",
    "after",
    "result",
    "summary",
    "desktop",
    "light",
    "dark",
    "acceptance",
    "verify",
    "pass",
    "fail",
    "error",
)


@dataclass(frozen=True)
class CompletionScreenshotItem:
    """Verified on-disk image artifact safe to embed in a Zeus Markdown reply."""

    url: str
    relpath: str
    filename: str
    caption: str
    priority: int
    size_bytes: int


@dataclass(frozen=True)
class CompletionReceiptStats:
    """Deterministic summary extracted from the latest Argus VerificationReceipt."""

    receipt_id: str
    run_id: str
    round_index: int
    max_rounds: int
    verdict: str
    passed_count: int
    failed_count: int
    unverified_count: int
    total_items: int
    acceptance_passed: int
    acceptance_total: int
    holdout_passed: int
    holdout_total: int
    blocking_summaries: tuple[str, ...] = ()
    advisory_summaries: tuple[str, ...] = ()
    summary: str = ""


@dataclass(frozen=True)
class CompletionRunFact:
    """Read-only status snapshot of one dispatched project run."""

    run_id: str
    status: str
    workflow_name: str | None = None


@dataclass(frozen=True)
class CompletionDossier:
    """Complete deterministic factual bundle passed to Zeus for readonly completion reporting."""

    delegation_id: str
    zeus_thread_id: str
    project_id: str
    project_slug: str
    project_name: str
    status: Literal["completed", "failed"]
    objective: str
    assistant_reply: str
    summary: str
    error: str | None = None
    merged_run_ids: tuple[str, ...] = ()
    run_facts: tuple[CompletionRunFact, ...] = ()
    receipt_stats: CompletionReceiptStats | None = None
    screenshots: tuple[CompletionScreenshotItem, ...] = ()


def completion_report_message_id(delegation_id: str) -> str:
    """Return the deterministic primary key for a delegation's Zeus completion report."""
    return f"zmsg_complete_{delegation_id}"


def _humanize_screenshot_caption(filename: str, fallback: str = "") -> str:
    cleaned_fallback = " ".join(fallback.split()).strip()
    if cleaned_fallback:
        return cleaned_fallback[:96]
    stem = Path(filename).stem
    readable = re.sub(r"[_\-]+", " ", stem).strip()
    return (readable or filename)[:96]


def _read_project_run_facts(
    project: ProjectRecord,
    run_ids: Sequence[str],
) -> tuple[CompletionRunFact, ...]:
    if not run_ids or not project.state_dir:
        return ()
    db_path = Path(project.state_dir).expanduser().resolve() / "olympus.db"
    if not db_path.is_file():
        return ()
    placeholders = ",".join("?" for _ in run_ids)
    facts_by_id: dict[str, CompletionRunFact] = {}
    try:
        with contextlib.closing(open_sqlite_readonly(db_path, timeout=2.0)) as conn:
            rows = conn.execute(
                f"SELECT run_id, status, workflow_name FROM runs WHERE run_id IN ({placeholders})",
                tuple(run_ids),
            ).fetchall()
            for row in rows:
                rid = str(row["run_id"])
                facts_by_id[rid] = CompletionRunFact(
                    run_id=rid,
                    status=str(row["status"] or "unknown"),
                    workflow_name=(
                        str(row["workflow_name"]) if row["workflow_name"] is not None else None
                    ),
                )
    except (sqlite3.Error, OSError):
        return ()
    return tuple(facts_by_id[rid] for rid in run_ids if rid in facts_by_id)


def _load_receipts_for_runs(
    *,
    verification_dir: Path,
    target_run_ids: Sequence[str],
) -> list[VerificationReceipt]:
    receipts_root = verification_dir / "receipts"
    if not receipts_root.is_dir() or _has_symlink_below(verification_dir, receipts_root):
        return []

    seen_ids: set[str] = set()
    receipts: list[VerificationReceipt] = []
    for raw_run_id in target_run_ids:
        cleaned = raw_run_id.strip()
        if not cleaned or ".." in cleaned or not _SAFE_RUN_ID_RE.match(cleaned):
            continue
        run_dir = receipts_root / cleaned
        if not run_dir.is_dir() or _has_symlink_below(verification_dir, run_dir):
            continue
        try:
            if not run_dir.resolve().is_relative_to(verification_dir):
                continue
            files = sorted(run_dir.glob("round_*.json"), key=lambda p: p.name)
        except OSError:
            continue
        for receipt_file in files:
            if _has_symlink_below(verification_dir, receipt_file):
                continue
            try:
                resolved = receipt_file.resolve()
                if not resolved.is_relative_to(verification_dir) or not resolved.is_file():
                    continue
                payload = json.loads(resolved.read_text(encoding="utf-8"))
                receipt = VerificationReceipt.model_validate(payload)
            except Exception:  # noqa: BLE001 - skip corrupt or partial receipt files
                continue
            if receipt.receipt_id in seen_ids:
                continue
            seen_ids.add(receipt.receipt_id)
            receipts.append(receipt)

    def _sort_key(r: VerificationReceipt) -> tuple[float, int, str]:
        ts = r.created_at.timestamp() if isinstance(r.created_at, datetime) else 0.0
        return (ts, int(r.round_index), r.receipt_id)

    receipts.sort(key=_sort_key, reverse=True)
    return receipts


def _extract_receipt_stats(
    receipt: VerificationReceipt,
    *,
    verification_dir: Path,
    olympus_home: Path,
) -> CompletionReceiptStats:
    passed = sum(1 for item in receipt.items if item.status == "passed")
    failed = sum(1 for item in receipt.items if item.status == "failed")
    unverified = sum(1 for item in receipt.items if item.status == "unverified")
    total_items = len(receipt.items)

    def _clean(text: str, limit: int = 180) -> str:
        redacted = redact_sensitive_text(
            text,
            verification_dir=verification_dir,
            olympus_home=olympus_home,
        )
        return " ".join(redacted.split()).strip()[:limit]

    blocking: list[str] = []
    for finding in receipt.blocking_findings[:3]:
        headline = _clean(finding.title or finding.description)
        detail = _clean(finding.description)
        if detail and detail != headline:
            blocking.append(f"{headline}: {detail}"[:200])
        elif headline:
            blocking.append(headline)

    advisory: list[str] = []
    for finding in receipt.advisory_findings[:3]:
        headline = _clean(finding.title or finding.description)
        if headline:
            advisory.append(headline)

    return CompletionReceiptStats(
        receipt_id=receipt.receipt_id,
        run_id=receipt.run_id,
        round_index=int(receipt.round_index),
        max_rounds=int(receipt.max_rounds),
        verdict=str(receipt.verdict),
        passed_count=passed,
        failed_count=failed,
        unverified_count=unverified,
        total_items=total_items,
        acceptance_passed=int(receipt.acceptance_passed),
        acceptance_total=int(receipt.acceptance_total),
        holdout_passed=int(receipt.holdout_passed),
        holdout_total=int(receipt.holdout_total),
        blocking_summaries=tuple(blocking),
        advisory_summaries=tuple(advisory),
        summary=_clean(receipt.summary, limit=300),
    )


def _score_image_filename(filename: str) -> int:
    lower = filename.lower()
    for idx, kw in enumerate(_HIGH_PRIORITY_IMAGE_KEYWORDS):
        if kw in lower:
            return idx
    return len(_HIGH_PRIORITY_IMAGE_KEYWORDS) + 1


def _select_representative_screenshots(
    *,
    slug: str,
    verification_dir: Path,
    latest_receipt: VerificationReceipt | None,
    target_run_ids: Sequence[str],
    is_failure: bool,
    max_screenshots: int = MAX_COMPLETION_SCREENSHOTS,
) -> tuple[CompletionScreenshotItem, ...]:
    candidates: dict[str, CompletionScreenshotItem] = {}

    def _consider(raw_ref: str, *, priority: int, caption_hint: str = "") -> None:
        entry = _resolve_safe_artifact_entry(
            raw_ref,
            slug=slug,
            verification_dir=verification_dir,
            max_bytes=MAX_VERIFICATION_ARTIFACT_BYTES,
        )
        if entry is None or not entry.is_image:
            return
        caption = _humanize_screenshot_caption(entry.filename, fallback=caption_hint)
        existing = candidates.get(entry.relpath)
        if existing is None or priority < existing.priority or (
            priority == existing.priority and caption_hint and not existing.caption
        ):
            candidates[entry.relpath] = CompletionScreenshotItem(
                url=entry.url,
                relpath=entry.relpath,
                filename=entry.filename,
                caption=caption,
                priority=priority,
                size_bytes=entry.size_bytes,
            )

    if latest_receipt is not None:
        for finding in latest_receipt.findings:
            if not finding.evidence_ref:
                continue
            prio = (0 if is_failure else 1) if finding.severity == "blocking" else 2
            _consider(
                finding.evidence_ref,
                priority=prio,
                caption_hint=finding.title or finding.description,
            )
        for item in latest_receipt.items:
            if not item.evidence_ref:
                continue
            if item.status == "failed" and is_failure:
                prio = 0
            elif item.source == "acceptance_spec":
                prio = 1
            else:
                prio = 2
            _consider(item.evidence_ref, priority=prio, caption_hint=item.title)
        for raw_path in latest_receipt.artifact_paths:
            _consider(raw_path, priority=3)

    # Also inspect on-disk receipts/<run_id>/artifacts/ for real exported visuals / keyframes
    # that may not have been explicitly echoed into artifact_paths.
    receipts_root = verification_dir / "receipts"
    scan_runs = list(
        dict.fromkeys(
            ([latest_receipt.run_id] if latest_receipt is not None else [])
            + list(target_run_ids)
        )
    )
    scanned = 0
    for rid in scan_runs:
        if scanned >= _MAX_DISK_SCAN_FILES:
            break
        cleaned = rid.strip()
        if not cleaned or ".." in cleaned or not _SAFE_RUN_ID_RE.match(cleaned):
            continue
        artifacts_dir = receipts_root / cleaned / "artifacts"
        if not artifacts_dir.is_dir() or _has_symlink_below(verification_dir, artifacts_dir):
            continue
        try:
            for path in sorted(artifacts_dir.rglob("*"), key=lambda p: p.as_posix()):
                if scanned >= _MAX_DISK_SCAN_FILES:
                    break
                if path.suffix.lower() not in IMAGE_ARTIFACT_EXTENSIONS:
                    continue
                if _has_symlink_below(verification_dir, path) or not path.is_file():
                    continue
                scanned += 1
                _consider(str(path), priority=4)
        except OSError:
            continue

    ranked = sorted(
        candidates.values(),
        key=lambda item: (
            item.priority,
            _score_image_filename(item.filename),
            -item.size_bytes,
            item.relpath,
        ),
    )
    return tuple(ranked[: max(1, int(max_screenshots))])


def extract_completion_dossier(
    *,
    olympus_home: Path,
    project: ProjectRecord,
    delegation_id: str,
    zeus_thread_id: str,
    status: Literal["completed", "failed"],
    objective: str,
    assistant_reply: str,
    summary: str,
    merged_run_ids: Sequence[str] = (),
    error: str | None = None,
    max_screenshots: int = MAX_COMPLETION_SCREENSHOTS,
) -> CompletionDossier:
    """Deterministically gather real delivery facts, receipt stats, and screenshot URLs."""
    resolved_home = olympus_home.expanduser().resolve()
    deduped_runs = list(dict.fromkeys(r.strip() for r in merged_run_ids if r and r.strip()))

    # Supplement run_ids via GlobalStore read-only run->delegation map if none were passed.
    run_to_del = _load_run_to_delegation_map(resolved_home, project.slug)
    mapped_runs = [rid for rid, did in run_to_del.items() if did == delegation_id]
    target_run_ids = list(dict.fromkeys([*deduped_runs, *mapped_runs]))

    run_facts = _read_project_run_facts(project, target_run_ids)

    verification_dir = _resolve_verification_dir(resolved_home, project.slug)
    latest_receipt: VerificationReceipt | None = None
    receipt_stats: CompletionReceiptStats | None = None
    screenshots: tuple[CompletionScreenshotItem, ...] = ()

    if verification_dir is not None and target_run_ids:
        receipts = _load_receipts_for_runs(
            verification_dir=verification_dir,
            target_run_ids=target_run_ids,
        )
        if receipts:
            latest_receipt = receipts[0]
            receipt_stats = _extract_receipt_stats(
                latest_receipt,
                verification_dir=verification_dir,
                olympus_home=resolved_home,
            )
        is_failure = status == "failed" or (
            latest_receipt is not None and latest_receipt.verdict in ("fail", "partial")
        )
        screenshots = _select_representative_screenshots(
            slug=project.slug,
            verification_dir=verification_dir,
            latest_receipt=latest_receipt,
            target_run_ids=target_run_ids,
            is_failure=is_failure,
            max_screenshots=max_screenshots,
        )

    cleaned_reply = redact_sensitive_text(
        assistant_reply.strip(),
        verification_dir=verification_dir,
        olympus_home=resolved_home,
    )
    cleaned_summary = redact_sensitive_text(
        summary.strip(),
        verification_dir=verification_dir,
        olympus_home=resolved_home,
    )
    cleaned_error = (
        redact_sensitive_text(
            error.strip(),
            verification_dir=verification_dir,
            olympus_home=resolved_home,
        )
        if error
        else None
    )

    return CompletionDossier(
        delegation_id=delegation_id,
        zeus_thread_id=zeus_thread_id,
        project_id=project.project_id,
        project_slug=project.slug,
        project_name=project.name or project.slug,
        status=status,
        objective=objective.strip(),
        assistant_reply=cleaned_reply,
        summary=cleaned_summary,
        error=cleaned_error,
        merged_run_ids=tuple(target_run_ids),
        run_facts=run_facts,
        receipt_stats=receipt_stats,
        screenshots=screenshots,
    )


def build_completion_summary_prompts(
    dossier: CompletionDossier,
    *,
    recent_history: Sequence[ZeusMessage] = (),
    locale: str = "zh",
) -> tuple[str, str]:
    """Build strictly read-only system instructions and grounded user prompt for Zeus."""
    is_en = locale.strip().lower().startswith("en")
    if is_en:
        system_instructions = (
            "You are Zeus (Global Chief-of-Staff) delivering an automatic, read-only "
            "completion report for an asynchronous project delegation.\n"
            "Strict rules:\n"
            "1. Report concisely and factually: whether the project task succeeded or failed, "
            "what was delivered, and key Argus verification receipt results.\n"
            "2. You are in READ-ONLY reporting mode: take ZERO extra actions, do NOT initiate "
            "any new delegation or project operation, do NOT claim to run tools, "
            "and avoid filler.\n"
            "3. Embed every verified screenshot listed in the dossier directly using standard "
            "Markdown image syntax `![caption](exact_url)` with the EXACT URL provided. "
            "Never invent or modify any screenshot URL.\n"
            "4. Keep the report compact (typically 3-6 concise lines plus screenshots)."
        )
    else:
        system_instructions = (
            "你是 Olympus4SWE 的全局幕僚长 Zeus，正在以**纯只读自动汇报模式**"
            "向用户总结一条刚结束的异步项目委托。\n"
            "硬性约束：\n"
            "1. 克制、简练、基于事实汇报：明确说明项目任务已完成还是失败、"
            "实际交付了什么、以及 Argus 验货收据的关键结果（如有）。\n"
            "2. 禁止多余动作：不要主动发起新一轮派单、不要承诺或声称执行任何工具/修改、"
            "不要寒暄扯淡。\n"
            "3. 如卷宗中提供了已核验的真实截图，直接用标准 Markdown 图片语法 "
            "`![简洁说明](精确URL)` 嵌入正文，必须原样使用卷宗里的精确 URL，"
            "严禁伪造或改写任何图片链接。\n"
            "4. 篇幅克制（通常 3–6 行精炼要点 + 截图直出），语言使用简体中文。"
        )

    lines: list[str] = [
        f"Project: {dossier.project_name} (`{dossier.project_slug}`)",
        f"Delegation ID: `{dossier.delegation_id}`",
        f"Terminal Status: `{dossier.status}`",
        f"Objective: {dossier.objective or '(not specified)'}",
    ]
    if dossier.error:
        lines.append(f"Failure Error: {dossier.error[:600]}")
    if dossier.run_facts:
        run_summary = ", ".join(
            f"{rf.run_id}={rf.status}"
            + (f" ({rf.workflow_name})" if rf.workflow_name else "")
            for rf in dossier.run_facts[:6]
        )
        lines.append(f"Dispatched Runs: {run_summary}")
    if dossier.receipt_stats is not None:
        rs = dossier.receipt_stats
        lines.append(
            f"Latest Argus VerificationReceipt ({rs.receipt_id}, run={rs.run_id}, "
            f"round {rs.round_index}/{rs.max_rounds}): verdict={rs.verdict}, "
            f"items passed={rs.passed_count} / failed={rs.failed_count} / "
            f"unverified={rs.unverified_count} (total={rs.total_items}), "
            f"acceptance={rs.acceptance_passed}/{rs.acceptance_total}, "
            f"holdout={rs.holdout_passed}/{rs.holdout_total}"
        )
        if rs.summary:
            lines.append(f"Receipt Summary: {rs.summary}")
        if rs.blocking_summaries:
            lines.append("Blocking Findings:")
            for item in rs.blocking_summaries:
                lines.append(f"  - {item}")
        if rs.advisory_summaries:
            lines.append("Advisory Findings:")
            for item in rs.advisory_summaries:
                lines.append(f"  - {item}")
    else:
        lines.append("Latest Argus VerificationReceipt: none recorded for this delegation.")

    reply_body = dossier.assistant_reply or dossier.summary
    if reply_body:
        lines.append("Project Hermes Delivery Reply:")
        lines.append(reply_body[:3200])

    if dossier.screenshots:
        lines.append(
            "Verified Real Screenshots (use these EXACT URLs in Markdown `![caption](url)`):"
        )
        for shot in dossier.screenshots:
            lines.append(f"  - ![{shot.caption}]({shot.url})")
    else:
        lines.append("Verified Real Screenshots: none.")

    history_lines: list[str] = []
    for msg in list(recent_history)[-4:]:
        snippet = " ".join((msg.content or "").split()).strip()[:200]
        if snippet:
            history_lines.append(f"- [{msg.role}] {snippet}")

    prompt_parts: list[str] = []
    if history_lines:
        prompt_parts.append(
            "Recent L0 thread context (for tone continuity only):\n"
            + fence_untrusted_data("recent_thread_context", "\n".join(history_lines))
        )
    prompt_parts.append(
        "Deterministic delivery dossier (ground truth):\n"
        + fence_untrusted_data("delegation_completion_dossier", "\n".join(lines))
    )
    prompt_parts.append(
        "Write the concise final completion report for the user now."
        if is_en
        else "请立即生成面向用户的精炼完工汇报。"
    )
    return system_instructions, "\n\n".join(prompt_parts)


def reconcile_completion_markdown(
    llm_text: str,
    dossier: CompletionDossier,
) -> str:
    """Enforce verified screenshot URL integrity on LLM-generated completion prose."""
    cleaned = llm_text.strip()
    allowed_urls = {shot.url for shot in dossier.screenshots}

    def _filter_image_match(match: re.Match[str]) -> str:
        url = match.group(1).strip()
        if url.startswith(_VERIFICATION_URL_PREFIX) and url not in allowed_urls:
            return ""
        return match.group(0)

    sanitized = _MD_IMAGE_LINK_RE.sub(_filter_image_match, cleaned).strip()

    if not dossier.screenshots:
        return sanitized

    missing = [shot for shot in dossier.screenshots if shot.url not in sanitized]
    if not missing:
        return sanitized

    gallery_lines = [f"![{shot.caption}]({shot.url})" for shot in missing]
    return f"{sanitized}\n\n" + "\n".join(gallery_lines) if sanitized else "\n".join(gallery_lines)


def build_deterministic_completion_report(
    dossier: CompletionDossier,
    *,
    locale: str = "zh",
) -> str:
    """Build a crisp deterministic fallback report when Zeus LLM summarization fails/times out."""
    is_en = locale.strip().lower().startswith("en")
    lines: list[str] = []

    if is_en:
        headline = (
            f"**{dossier.project_name}** (`{dossier.project_slug}`) completed."
            if dossier.status == "completed"
            else f"**{dossier.project_name}** (`{dossier.project_slug}`) failed."
        )
        lines.append(headline)
        if dossier.objective:
            lines.append(f"- **Task**: {dossier.objective[:220]}")
        reply_excerpt = (dossier.assistant_reply or dossier.summary or dossier.error or "").strip()
        if reply_excerpt:
            lines.append(f"- **Delivery summary**: {reply_excerpt[:600]}")
        if dossier.receipt_stats is not None:
            rs = dossier.receipt_stats
            lines.append(
                f"- **Argus verification (`{rs.verdict}`)**: "
                f"{rs.passed_count} passed / {rs.failed_count} failed / "
                f"{rs.unverified_count} unverified (round {rs.round_index}/{rs.max_rounds})"
            )
            for item in rs.blocking_summaries:
                lines.append(f"  - Blocking: {item}")
            for item in rs.advisory_summaries:
                lines.append(f"  - Advisory: {item}")
    else:
        headline = (
            f"**{dossier.project_name}**（`{dossier.project_slug}`）异步任务已完成。"
            if dossier.status == "completed"
            else f"**{dossier.project_name}**（`{dossier.project_slug}`）异步任务执行失败。"
        )
        lines.append(headline)
        if dossier.objective:
            lines.append(f"- **任务目标**：{dossier.objective[:220]}")
        reply_excerpt = (dossier.assistant_reply or dossier.summary or dossier.error or "").strip()
        if reply_excerpt:
            lines.append(f"- **交付摘要**：{reply_excerpt[:600]}")
        if dossier.receipt_stats is not None:
            rs = dossier.receipt_stats
            lines.append(
                f"- **Argus 验货收据（`{rs.verdict}`）**："
                f"通过 {rs.passed_count} / 失败 {rs.failed_count} / 未验证 {rs.unverified_count}"
                f"（第 {rs.round_index}/{rs.max_rounds} 轮）"
            )
            for item in rs.blocking_summaries:
                lines.append(f"  - 阻塞项：{item}")
            for item in rs.advisory_summaries:
                lines.append(f"  - 提示项：{item}")

    if dossier.screenshots:
        lines.append("")
        for shot in dossier.screenshots:
            lines.append(f"![{shot.caption}]({shot.url})")

    return "\n".join(lines).strip()

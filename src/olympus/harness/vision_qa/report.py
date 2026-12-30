"""Structured Markdown report generator for Vision QA evidence packs."""

from __future__ import annotations

from pathlib import Path

from olympus.harness.vision_qa.schemas import (
    FindingRecord,
    FinishSummary,
    ForensicEvent,
    SessionConfig,
    StepRecord,
)


def _rel(session_dir: Path, target: str | None) -> str:
    if not target:
        return "-"
    p = Path(target)
    try:
        return p.relative_to(session_dir).as_posix()
    except ValueError:
        return p.as_posix()


def render_report_markdown(
    *,
    session_dir: Path,
    config: SessionConfig,
    finish: FinishSummary,
    steps: list[StepRecord],
    findings: list[FindingRecord],
    forensics: list[ForensicEvent],
) -> str:
    """Build a presentation-ready Markdown report with embedded step evidence."""
    lines: list[str] = [
        f"# Vision QA Report — `{config.journey_id}`",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Status | **{finish.status}** |",
        f"| Target URL | `{config.url}` |",
        f"| Viewport | `{config.width}x{config.height}` (1x CSS, pure pixel input) |",
        f"| Started / Finished (UTC) | `{finish.started_at}` → `{finish.finished_at}` |",
        f"| Total Steps | `{finish.total_steps}` |",
        f"| Visual Findings | `{len(findings)}` |",
        f"| Sidecar Forensic Events | `{len(forensics)}` |",
        f"| Full Recording | `{_rel(session_dir, finish.video_path)}` |",
        "",
        "## Verdict Summary",
        "",
        finish.summary,
        "",
    ]

    lines.extend(["## Visual Defect Findings (Actor Plane)", ""])
    if not findings:
        lines.append("_No defects recorded during this journey._")
        lines.append("")
    else:
        for f in findings:
            lines.append(f"### [{f.severity}] {f.finding_id} — {f.title} (Step {f.step:03d})")
            lines.append("")
            lines.append(f.detail)
            lines.append("")
            img_ref = _rel(session_dir, f.evidence_annotated or f.evidence_raw)
            if img_ref != "-":
                lines.append(f"![{f.finding_id}]({img_ref})")
                lines.append("")

    lines.extend(["## Step-by-Step Visual Trace", ""])
    lines.append("| Step | Action | Diff | Note | Annotated / Raw Frame |")
    lines.append("| --- | --- | --- | --- | --- |")
    for s in steps:
        note_clean = s.note.replace("|", "\\|").replace("\n", " ")
        frame_rel = _rel(session_dir, s.act_image or s.raw_image)
        param_bits = []
        for k, v in s.params.items():
            val_str = str(v).replace("|", "\\|").replace("\n", " ")
            if len(val_str) > 40:
                val_str = val_str[:37] + "..."
            param_bits.append(f"{k}={val_str}")
        action_desc = f"`{s.action}({', '.join(param_bits)})`" if param_bits else f"`{s.action}`"
        lines.append(
            f"| {s.step:03d} | {action_desc} | {s.diff_ratio:.1%} | {note_clean} "
            f"| [{frame_rel}]({frame_rel}) |"
        )
    lines.append("")

    lines.extend(
        [
            "## Forensic Sidecar (Observer Plane — Hidden from Actor)",
            "",
            "> Captured silently by Playwright listeners (`console`, `pageerror`, `HTTP >= 400`). "
            "Never exposed to the Vision Actor during interaction.",
            "",
        ]
    )
    if not forensics:
        lines.append("_No console errors, page errors, or HTTP >= 400 responses captured._")
        lines.append("")
    else:
        lines.append("| Step | Kind | Summary |")
        lines.append("| --- | --- | --- |")
        for ev in forensics:
            summary_clean = ev.summary.replace("|", "\\|").replace("\n", " ")
            if len(summary_clean) > 160:
                summary_clean = summary_clean[:157] + "..."
            lines.append(f"| {ev.step:03d} | `{ev.kind}` | {summary_clean} |")
        lines.append("")

    return "\n".join(lines)

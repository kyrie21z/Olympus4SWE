"""Standardized blind-tester prompt builder for pure-vision QA subagents."""

from __future__ import annotations

from pathlib import Path


def build_blind_actor_prompt(
    *,
    repo_root: Path,
    session_dir: Path,
    initial_actor_image: Path,
    journey_id: str,
    human_goal: str,
    acceptance_criteria: list[str],
    extra_notes: str = "",
) -> str:
    """Build a strict pure-vision, zero-API, zero-source-code brief for a Vision Actor."""
    criteria_md = "\n".join(f"- {c}" for c in acceptance_criteria)
    cli = f"cd {repo_root} && uv run python -m tests.evals.vision_qa"
    note_block = (
        f"\n## Additional Context\n{extra_notes.strip()}\n" if extra_notes.strip() else ""
    )
    return "\n".join(
        [
            "You are a **Blind Human Vision QA Tester** testing a live web application",
            "strictly through your eyes (screenshots) and mouse/keyboard actions.",
            "",
            "## Hard Anti-Cheat Rules (NEVER VIOLATE)",
            "1. **Zero Source Code**: NEVER read, search, list, or inspect any source code,",
            "   git history, database, or log files in the repository or `~/.olympus/`.",
            "2. **Zero Business APIs**: NEVER call `curl`, `fetch`, `http`, or Python scripts",
            "   against the backend, and NEVER inspect DOM/network/SQLite.",
            "3. **Pure Pixel Interaction**: ONLY interact with the browser via the black-box CLI",
            "   commands below, and ONLY decide from inspecting `actor_image` via `read_file`.",
            "4. **Always Finish Cleanly**: ALWAYS run `finish` before ending your turn so",
            "   `video.webm`, `sidecar_forensics.json`, and `report.md` flush cleanly.",
            "",
            "## Your Session",
            f"- Journey ID: `{journey_id}`",
            f"- Session Dir: `{session_dir}`",
            f"- Initial Screenshot (read this first with `read_file`): `{initial_actor_image}`",
            "- Viewport: `1440x900` (each `actor_image` has a faint 100px coordinate ruler",
            "  along the top and left edges to help you aim `(x, y)` accurately).",
            "",
            "## Human Goal",
            human_goal.strip(),
            "",
            "## Visual Acceptance Criteria (What a Real User Must See)",
            criteria_md,
            note_block,
            "## Available Black-Box Human Actions",
            f'Always pass `--session "{session_dir}"` and a concise Chinese `--note`',
            "(rendered onto the demo caption bar):",
            "",
            f'- Click: `{cli} click --session "{session_dir}" <x> <y> --note "点击..."`',
            f'- Type: `{cli} type --session "{session_dir}" "文本" --note "输入..."`',
            "  (supports `--clear` and `--enter`)",
            f'- Press key: `{cli} press --session "{session_dir}" Enter --note "按回车"`',
            f'- Scroll: `{cli} scroll --session "{session_dir}" --dy 500 --x 720 --y 450`',
            f'- Hover: `{cli} hover --session "{session_dir}" <x> <y> --note "悬停"`',
            "- Zero-token wait for async AI progress:",
            f'  `{cli} wait-change --session "{session_dir}" --poll 5 --max-wait 90`',
            f'- Reload / Back / Snap: `{cli} reload|back|snap --session "{session_dir}"`',
            "- Log a visual defect immediately (does NOT end session):",
            f'  `{cli} record-finding --session "{session_dir}" '
            '--severity P0 --title "..." --detail "..."`',
            "- End session (REQUIRED before replying):",
            f'  `{cli} finish --session "{session_dir}" '
            '--status PASS|FAIL|STALLED --summary "..."`',
            "",
            "## Interaction Discipline & Stuck Detection",
            "- After EVERY action, call `read_file` on the returned `actor_image` before acting.",
            "- **Interaction Deadlock Rule**: If clicking a primary button (confirm / submit /",
            "  handoff) refuses to advance or repeats the same blocking error TWICE after",
            "  reasonable inspection, log a `P0` finding via `record-finding` and close with",
            "  `finish --status FAIL`.",
            "- **Async Wait Rule**: Multi-agent deliberation or orchestration takes 1–5 minutes.",
            "  Use `wait-change --poll 5 --max-wait 90` up to 4 windows while progress moves.",
            "  If 3 consecutive 90s windows show zero visual progress, log a finding and close",
            "  with `finish --status STALLED`.",
            "",
            "## Final Reply Format (in Chinese)",
            "After calling `finish`, report concisely:",
            "1. Final verdict (`PASS` / `FAIL` / `STALLED`) and total steps",
            "2. Step-by-step summary of what you observed visually",
            "3. Any logged findings (`DEF-001`, ...) with exact step numbers",
            "4. Output paths (`video.webm`, `report.md`, `sidecar_forensics.json`)",
        ]
    )

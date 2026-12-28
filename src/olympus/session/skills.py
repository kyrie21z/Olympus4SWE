"""Zero-friction read-only discovery of project-level Markdown skills and playbooks.

Supports plain Markdown files with or without YAML frontmatter across:
1. ``.olympus/skills/**/*.md`` (native Olympus project playbooks)
2. ``.claude/skills/**/SKILL.md`` and ``.agents/skills/**/SKILL.md`` (ecosystem skills)
3. ``AGENTS.md`` and ``CLAUDE.md`` at repository root
4. ``$OLYMPUS_HOME/projects/<slug>/skills/*.md`` (out-of-repo personal Nyx skills)
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

import yaml

from olympus.core.contracts import ProjectSkillEntry, ProjectSkillSource

_DEFAULT_MAX_SCAN_BYTES = 16_384
_DEFAULT_MAX_ENTRIES = 20
_DEFAULT_MAX_INDEX_CHARS = 2_500
_DEFAULT_SUMMARY_CHARS = 160
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
BUILTIN_PSTACK_SKILLS_DIR: Path = Path(__file__).resolve().parent.parent / "skills" / "pstack"


def _is_contained(candidate: Path, allowed_root: Path) -> bool:
    try:
        resolved_root = allowed_root.resolve()
        resolved_candidate = candidate.resolve()
    except OSError:
        return False
    return resolved_candidate.is_relative_to(resolved_root) and resolved_candidate.is_file()


def _read_bounded_text(path: Path, max_bytes: int) -> str | None:
    try:
        with path.open("rb") as fh:
            raw = fh.read(max_bytes)
    except OSError:
        return None
    if b"\x00" in raw:
        return None
    return raw.decode("utf-8", errors="replace")


def _extract_frontmatter(text: str) -> tuple[dict[str, object], str]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    body = text[match.end() :]
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        return {}, body
    if not isinstance(parsed, dict):
        return {}, body
    return {str(k): v for k, v in parsed.items()}, body


def _fallback_name(path: Path) -> str:
    if path.name.upper() == "SKILL.MD" and path.parent.name:
        return path.parent.name
    return path.stem


def _extract_heading_and_summary(body: str, *, max_summary_chars: int) -> tuple[str | None, str]:
    heading: str | None = None
    summary_parts: list[str] = []
    in_code_block = False
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block or not line:
            if summary_parts and not line:
                break
            continue
        if line.startswith("#"):
            cleaned = line.lstrip("#").strip()
            if heading is None and cleaned:
                heading = cleaned
            continue
        if line.startswith(">"):
            line = line.lstrip(">").strip()
        if line:
            summary_parts.append(line)
            if sum(len(part) for part in summary_parts) >= max_summary_chars:
                break
    summary = " ".join(summary_parts).strip()
    if len(summary) > max_summary_chars:
        summary = summary[: max_summary_chars - 1].rstrip() + "…"
    return heading, summary


def _parse_triggers(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()][:8]
    if isinstance(raw, str) and raw.strip():
        return [part.strip() for part in raw.split(",") if part.strip()][:8]
    return []


def _build_entry(
    path: Path,
    *,
    display_path: str,
    source: ProjectSkillSource,
    max_scan_bytes: int,
) -> ProjectSkillEntry | None:
    text = _read_bounded_text(path, max_scan_bytes)
    if text is None or not text.strip():
        return None
    meta, body = _extract_frontmatter(text)
    heading, body_summary = _extract_heading_and_summary(
        body, max_summary_chars=_DEFAULT_SUMMARY_CHARS
    )
    raw_name = str(meta.get("name") or "").strip()
    name = raw_name or heading or _fallback_name(path)
    raw_desc = str(meta.get("description") or "").strip()
    summary = raw_desc or body_summary
    if len(summary) > _DEFAULT_SUMMARY_CHARS:
        summary = summary[: _DEFAULT_SUMMARY_CHARS - 1].rstrip() + "…"
    triggers = _parse_triggers(meta.get("triggers"))
    return ProjectSkillEntry(
        name=name,
        display_path=display_path,
        abs_path=str(path.resolve()),
        source=source,
        summary=summary,
        triggers=triggers,
    )


def discover_project_skills(
    workspace_root: Path | None,
    *,
    nyx_skills_dir: Path | None = None,
    max_entries: int = _DEFAULT_MAX_ENTRIES,
    max_scan_bytes: int = _DEFAULT_MAX_SCAN_BYTES,
) -> list[ProjectSkillEntry]:
    """Deterministically discover project-level Markdown skills & playbooks (read-only)."""
    entries: list[ProjectSkillEntry] = []
    seen_real_paths: set[Path] = set()
    cap = max(1, max_entries)

    def _add_candidate(
        candidate: Path,
        *,
        allowed_root: Path,
        display_path: str,
        source: ProjectSkillSource,
    ) -> None:
        if len(entries) >= cap:
            return
        if not _is_contained(candidate, allowed_root):
            return
        resolved = candidate.resolve()
        if resolved in seen_real_paths:
            return
        entry = _build_entry(
            candidate,
            display_path=display_path,
            source=source,
            max_scan_bytes=max_scan_bytes,
        )
        if entry is None:
            return
        seen_real_paths.add(resolved)
        entries.append(entry)

    if workspace_root is not None and workspace_root.is_dir():
        root = workspace_root.resolve()
        # 1. Native .olympus/skills/**/*.md
        olympus_dir = root / ".olympus" / "skills"
        if olympus_dir.is_dir():
            for path in sorted(olympus_dir.rglob("*.md")):
                rel = path.relative_to(root).as_posix()
                _add_candidate(path, allowed_root=root, display_path=rel, source="olympus")

        # 2. Ecosystem .claude/skills/**/SKILL.md and .agents/skills/**/SKILL.md
        for subdir, src_label in (
            (".claude", "claude"),
            (".agents", "agents"),
        ):
            eco_dir = root / subdir / "skills"
            if eco_dir.is_dir():
                for path in sorted(eco_dir.rglob("SKILL.md")):
                    rel = path.relative_to(root).as_posix()
                    _add_candidate(
                        path,
                        allowed_root=root,
                        display_path=rel,
                        source=src_label,  # type: ignore[arg-type]
                    )

        # 3. Root project instruction docs
        for doc_name in ("AGENTS.md", "CLAUDE.md"):
            doc_path = root / doc_name
            if doc_path.is_file():
                _add_candidate(
                    doc_path,
                    allowed_root=root,
                    display_path=doc_name,
                    source="root_doc",
                )

    # 4. Out-of-repo personal Nyx skills ($OLYMPUS_HOME/projects/<slug>/skills/*.md)
    if nyx_skills_dir is not None and nyx_skills_dir.is_dir():
        nyx_root = nyx_skills_dir.resolve()
        for path in sorted(nyx_root.glob("*.md")):
            _add_candidate(
                path,
                allowed_root=nyx_root,
                display_path=f"nyx-skill:{path.name}",
                source="nyx",
            )

    return entries


def discover_builtin_pstack_skills(
    *,
    skills_dir: Path | None = None,
    max_scan_bytes: int = _DEFAULT_MAX_SCAN_BYTES,
) -> list[ProjectSkillEntry]:
    """Discover built-in Olympus ``pstack/*.md`` cognitive playbook skills (read-only)."""
    root = (skills_dir or BUILTIN_PSTACK_SKILLS_DIR).resolve()
    if not root.is_dir():
        return []
    entries: list[ProjectSkillEntry] = []
    for path in sorted(root.glob("*.md")):
        if not _is_contained(path, root):
            continue
        display = f"pstack/{path.stem}"
        entry = _build_entry(
            path,
            display_path=display,
            source="olympus",
            max_scan_bytes=max_scan_bytes,
        )
        if entry is None:
            continue
        entries.append(entry.model_copy(update={"name": display}))
    return entries


def format_builtin_pstack_skills_index(
    entries: Sequence[ProjectSkillEntry],
    *,
    max_chars: int = _DEFAULT_MAX_INDEX_CHARS,
) -> str:
    """Format built-in ``pstack/*.md`` playbooks as a compact L0 index for Rail->Fence mode."""
    if not entries:
        return ""
    lines: list[str] = [
        "Built-in Olympus Rail->Fence playbooks (pass any `pstack/<name>` ref in "
        "`spawn_worker.skill_refs` and pair with deterministic physical primitives):"
    ]
    used = len(lines[0])
    for entry in entries:
        summary_part = f" — {entry.summary}" if entry.summary else ""
        line = f"- `{entry.display_path}`{summary_part}"
        if used + len(line) + 1 > max_chars:
            lines.append("- ...(additional built-in playbooks truncated)")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def format_project_skills_index(
    entries: Sequence[ProjectSkillEntry],
    *,
    max_chars: int = _DEFAULT_MAX_INDEX_CHARS,
) -> str:
    """Format discovered skills as a compact L0 index for Hermes's context preamble."""
    if not entries:
        return ""
    lines: list[str] = [
        "Discovered project playbooks & skills (L0 index — use read_file on repo paths "
        "to inspect details, or pass any path/name—including nyx-skill:*—in "
        "spawn_worker.skill_refs):"
    ]
    used = len(lines[0])
    for entry in entries:
        summary_part = f" — {entry.summary}" if entry.summary else ""
        line = f"- [{entry.source}] {entry.name} (`{entry.display_path}`){summary_part}"
        if used + len(line) + 1 > max_chars:
            lines.append("- ...(additional skills truncated to protect context budget)")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def load_skill_ref_contents(
    skill_refs: Sequence[str],
    *,
    workspace_root: Path | None,
    nyx_skills_dir: Path | None = None,
    discovered: Sequence[ProjectSkillEntry] | None = None,
    max_chars_per_skill: int = 12_000,
    max_total_chars: int = 30_000,
) -> list[tuple[str, str]]:
    """Safely load full Markdown content for requested skill refs (containment-checked).

    Accepts repo-relative paths, ``nyx-skill:<file>`` identifiers, or discovered skill names.
    Raises ``ValueError`` if any reference escapes allowed roots or does not exist.
    """
    if not skill_refs:
        return []

    known = (
        list(discovered)
        if discovered is not None
        else discover_project_skills(workspace_root, nyx_skills_dir=nyx_skills_dir)
    )
    by_name = {entry.name.lower(): entry for entry in known}
    by_display = {entry.display_path: entry for entry in known}
    by_abs = {entry.abs_path: entry for entry in known}

    root = workspace_root.resolve() if workspace_root is not None else None
    nyx_root = nyx_skills_dir.resolve() if nyx_skills_dir is not None else None
    builtin_pstack_root = BUILTIN_PSTACK_SKILLS_DIR.resolve()

    loaded: list[tuple[str, str]] = []
    seen_resolved: set[Path] = set()
    total_chars = 0

    for raw_ref in skill_refs:
        ref = raw_ref.strip()
        if not ref:
            continue
        target_path: Path | None = None
        allowed_root: Path | None = None
        display = ref

        matched = by_display.get(ref) or by_abs.get(ref) or by_name.get(ref.lower())
        if matched is not None:
            target_path = Path(matched.abs_path)
            display = matched.display_path
            allowed_root = nyx_root if matched.source == "nyx" else root
        elif ref.startswith("pstack/") and builtin_pstack_root.is_dir():
            rel_name = ref.removeprefix("pstack/").strip()
            if rel_name and "/" not in rel_name and "\\" not in rel_name and ".." not in rel_name:
                fname = rel_name if rel_name.endswith(".md") else f"{rel_name}.md"
                target_path = builtin_pstack_root / fname
                allowed_root = builtin_pstack_root
                display = f"pstack/{Path(fname).stem}"
        elif ref.startswith("nyx-skill:") and nyx_root is not None:
            fname = ref.removeprefix("nyx-skill:").strip()
            target_path = nyx_root / fname
            allowed_root = nyx_root
        elif root is not None:
            candidate = Path(ref)
            target_path = candidate if candidate.is_absolute() else (root / candidate)
            allowed_root = root
            display = ref

        if target_path is None or allowed_root is None or not _is_contained(
            target_path, allowed_root
        ):
            raise ValueError(
                f"Skill reference '{ref}' does not exist or escapes allowed skill roots."
            )

        resolved = target_path.resolve()
        if resolved in seen_resolved:
            continue
        seen_resolved.add(resolved)

        text = _read_bounded_text(resolved, max_chars_per_skill * 4)
        if text is None:
            raise ValueError(f"Skill reference '{ref}' is not a readable UTF-8 text file.")
        if len(text) > max_chars_per_skill:
            text = text[:max_chars_per_skill].rstrip() + "\n...(truncated)"
        remaining = max_total_chars - total_chars
        if remaining <= 0:
            break
        if len(text) > remaining:
            text = text[:remaining].rstrip() + "\n...(truncated)"
        loaded.append((display, text))
        total_chars += len(text)

    return loaded

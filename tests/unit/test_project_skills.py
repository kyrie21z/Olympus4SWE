"""Unit tests for zero-friction project Markdown skill/playbook discovery."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from olympus.session.skills import (
    discover_project_skills,
    format_project_skills_index,
    load_skill_ref_contents,
)


def test_discover_plain_markdown_and_frontmatter_across_sources(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".olympus" / "skills").mkdir(parents=True)
    (repo / ".claude" / "skills" / "deploy-check").mkdir(parents=True)
    (repo / ".agents" / "skills" / "lint-fix").mkdir(parents=True)
    nyx_skills = tmp_path / "olympus_home" / "projects" / "demo" / "skills"
    nyx_skills.mkdir(parents=True)

    # Plain Markdown with NO frontmatter
    (repo / ".olympus" / "skills" / "release.md").write_text(
        "# Release Playbook\n\nRun unit tests first, then bump the version tag cleanly.\n",
        encoding="utf-8",
    )
    # Frontmatter skill in .claude
    (repo / ".claude" / "skills" / "deploy-check" / "SKILL.md").write_text(
        "---\n"
        "name: deploy-check\n"
        "description: Verify staging health endpoints before rollout\n"
        "triggers: [deploy, staging]\n"
        "---\n"
        "# Deploy Check\nCheck /healthz.\n",
        encoding="utf-8",
    )
    # Ecosystem .agents skill without frontmatter
    (repo / ".agents" / "skills" / "lint-fix" / "SKILL.md").write_text(
        "Fix ruff and mypy issues in touched modules.\n",
        encoding="utf-8",
    )
    # Root doc
    (repo / "AGENTS.md").write_text(
        "# Repo Guide\n\nUse uv run pytest for all checks.\n",
        encoding="utf-8",
    )
    # Out-of-repo Nyx personal skill
    (nyx_skills / "personal.md").write_text(
        "# Personal Checklist\n\nAlways capture screenshots for UI PRs.\n",
        encoding="utf-8",
    )

    entries = discover_project_skills(repo, nyx_skills_dir=nyx_skills)
    sources = [(e.source, e.name, e.display_path) for e in entries]
    assert sources == [
        ("olympus", "Release Playbook", ".olympus/skills/release.md"),
        ("claude", "deploy-check", ".claude/skills/deploy-check/SKILL.md"),
        ("agents", "lint-fix", ".agents/skills/lint-fix/SKILL.md"),
        ("root_doc", "Repo Guide", "AGENTS.md"),
        ("nyx", "Personal Checklist", "nyx-skill:personal.md"),
    ]
    assert "Run unit tests first" in entries[0].summary
    assert entries[1].triggers == ["deploy", "staging"]

    index_text = format_project_skills_index(entries)
    assert "Release Playbook" in index_text
    assert ".olympus/skills/release.md" in index_text
    assert "nyx-skill:personal.md" in index_text


def test_discover_and_load_reject_escaping_symlinks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    skills_dir = repo / ".olympus" / "skills"
    skills_dir.mkdir(parents=True)
    outside = tmp_path / "secret.md"
    outside.write_text("# Secret\nDo not leak\n", encoding="utf-8")

    escape_link = skills_dir / "escape.md"
    os.symlink(outside, escape_link)
    safe_file = skills_dir / "safe.md"
    safe_file.write_text("# Safe\nStay inside repo.\n", encoding="utf-8")

    entries = discover_project_skills(repo)
    assert [e.display_path for e in entries] == [".olympus/skills/safe.md"]

    with pytest.raises(ValueError, match="escapes|does not exist"):
        load_skill_ref_contents([".olympus/skills/escape.md"], workspace_root=repo)

    with pytest.raises(ValueError, match="escapes|does not exist"):
        load_skill_ref_contents(["../secret.md"], workspace_root=repo)


def test_load_skill_ref_contents_by_name_path_and_nyx(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".olympus" / "skills").mkdir(parents=True)
    (repo / ".olympus" / "skills" / "api.md").write_text(
        "# API Conventions\n\nAlways validate inputs with Pydantic.\n",
        encoding="utf-8",
    )
    nyx_skills = tmp_path / "nyx"
    nyx_skills.mkdir()
    (nyx_skills / "ops.md").write_text("# Ops\nNever drop tables.\n", encoding="utf-8")

    loaded = load_skill_ref_contents(
        ["API Conventions", "nyx-skill:ops.md"],
        workspace_root=repo,
        nyx_skills_dir=nyx_skills,
    )
    assert len(loaded) == 2
    assert loaded[0][0] == ".olympus/skills/api.md"
    assert "Pydantic" in loaded[0][1]
    assert loaded[1][0] == "nyx-skill:ops.md"
    assert "Never drop tables" in loaded[1][1]


def test_format_project_skills_index_truncates_to_budget(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    skills_dir = repo / ".olympus" / "skills"
    skills_dir.mkdir(parents=True)
    for idx in range(8):
        (skills_dir / f"skill_{idx:02d}.md").write_text(
            f"# Skill {idx}\n\n" + ("detailed guideline " * 10) + "\n",
            encoding="utf-8",
        )
    entries = discover_project_skills(repo)
    compact = format_project_skills_index(entries, max_chars=420)
    assert "truncated" in compact
    assert len(compact) <= 520

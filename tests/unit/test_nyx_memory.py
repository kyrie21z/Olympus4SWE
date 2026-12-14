"""Unit tests for Nyx Phase 1: Vault, FTS5/CJK index, grounding_refs, Zeus/Hermes hot-path & CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from olympus.cli.app import app
from olympus.core.global_contracts import (
    EscalationPacket,
    check_auto_resolve_allowed,
    is_valid_grounding_ref,
)
from olympus.core.store import RunStore
from olympus.memory import (
    MemorySecretLeakError,
    NyxIndex,
    NyxMemoryError,
    NyxVault,
    build_recall_bundle,
    parse_lesson_markdown,
)
from olympus.providers.types import LLMResponse, MockLLMProvider, ToolCall, UsageStats
from olympus.session.hermes import (
    HermesConfig,
    HermesService,
    resolve_hermes_memory_lessons,
)
from olympus.session.zeus import ZeusConfig, ZeusService


def _resp(
    content: str = "",
    *,
    tool_calls: tuple[ToolCall, ...] = (),
) -> LLMResponse:
    return LLMResponse(
        content=content,
        tool_calls=tool_calls,
        usage=UsageStats(input_tokens=20, output_tokens=10),
    )


# ---- 1. NyxVault tests ----------------------------------------------------


def test_vault_lesson_upsert_cjk_id_backup_index_and_retire(tmp_path: Path) -> None:
    vault = NyxVault(tmp_path / "olympus-home")

    # ASCII lesson
    rec1, path1 = vault.upsert_lesson(
        title="Keep Zeus tool surface bounded",
        trigger="When adding a new capability to Zeus",
        rule="Extend existing control-plane tools; never add repo read tools.",
        tags=["zeus", "Architecture"],
        source="zeus_hotpath",
        grounding_refs=["profile.md"],
        date_str="2026-12-13",
    )
    assert rec1.lesson_id == "L-20261213-keep-zeus-tool-surface-bounded"
    assert rec1.tags == ["zeus", "architecture"]
    assert path1.is_file()
    assert vault.lessons_index_path.is_file()
    assert rec1.lesson_id in vault.lessons_index_path.read_text(encoding="utf-8")

    # CJK-only title produces deterministic valid ASCII ID
    rec_cjk, path_cjk = vault.upsert_lesson(
        title="禁止直接删除历史经验",
        trigger="当规则过时或被用户推翻时",
        rule="只允许 retire 并记录原因，绝不物理删除 Markdown 文件。",
        project_slug="alpha-app",
        tags=["nyx"],
        date_str="2026-12-13",
    )
    assert rec_cjk.lesson_id.startswith("L-20261213-note-")
    assert rec_cjk.scope == "project"
    assert rec_cjk.project_slug == "alpha-app"
    assert path_cjk.is_file()

    # Updating creates .prev backup and preserves created_at
    updated, _ = vault.upsert_lesson(
        lesson_id=rec1.lesson_id,
        title=rec1.title,
        trigger=rec1.trigger,
        rule="Strictly keep ZEUS_TOOL_NAMES at 9 tools; never import WorkspaceToolkit.",
        date_str="2026-12-14",
    )
    assert updated.created_at == "2026-12-13"
    assert updated.updated_at == "2026-12-14"
    assert path1.with_name(f"{path1.name}.prev").is_file()

    # Retiring preserves file on disk and removes from active list
    retired, retired_path = vault.retire_lesson(
        rec1.lesson_id,
        reason="Superseded by newer architecture invariant.",
        superseded_by=rec_cjk.lesson_id,
        date_str="2026-12-15",
    )
    assert retired_path.is_file()
    assert retired.status == "retired"
    assert retired.superseded_by == rec_cjk.lesson_id
    assert [r.lesson_id for r in vault.list_lessons(status="active")] == [rec_cjk.lesson_id]
    assert [r.lesson_id for r in vault.list_lessons(status="retired")] == [rec1.lesson_id]
    parsed = parse_lesson_markdown(
        retired_path.read_text(encoding="utf-8"),
        expected_id=rec1.lesson_id,
    )
    assert parsed.status == "retired"

    # Reject self-supersede and empty reason
    with pytest.raises(NyxMemoryError):
        vault.retire_lesson(rec_cjk.lesson_id, reason="   ")
    with pytest.raises(NyxMemoryError):
        vault.retire_lesson(
            rec_cjk.lesson_id,
            reason="loop",
            superseded_by=rec_cjk.lesson_id,
        )


def test_vault_secret_leak_guard_blocks_all_tiers(tmp_path: Path) -> None:
    vault = NyxVault(tmp_path / "olympus-home")

    with pytest.raises(MemorySecretLeakError):
        vault.write_profile("Use token ghp_1234567890abcdefghij1234567890 for git")
    assert not vault.profile_path.exists()

    with pytest.raises(MemorySecretLeakError):
        vault.write_project("demo", "OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz123456")
    assert not vault.project_path("demo").exists()

    with pytest.raises(MemorySecretLeakError):
        vault.upsert_lesson(
            title="SSH key",
            trigger="When logging in",
            rule="Use -----BEGIN OPENSSH PRIVATE KEY-----",
        )
    assert not vault.lessons_dir.exists()


def test_vault_rejects_symlinks_and_path_traversal(tmp_path: Path) -> None:
    vault = NyxVault(tmp_path / "olympus-home")
    with pytest.raises(NyxMemoryError):
        vault.lesson_path("../escape")

    outside = tmp_path / "outside"
    outside.mkdir()
    vault.context_dir.mkdir(parents=True, exist_ok=True)
    vault.lessons_dir.symlink_to(outside)

    with pytest.raises(NyxMemoryError, match="symbolic link"):
        vault.upsert_lesson(
            title="Blocked",
            trigger="When symlink exists",
            rule="Fail closed.",
        )


# ---- 2. NyxIndex (FTS5 + CJK + lexical fallback + read-only) --------------


@pytest.mark.parametrize("force_lexical", [False, True])
def test_index_search_cjk_english_scope_and_retired(
    tmp_path: Path, force_lexical: bool
) -> None:
    vault = NyxVault(tmp_path / "olympus-home")
    vault.write_profile("用中文交流，所有工程修改走 Issue -> Branch -> PR。")
    vault.write_project("alpha", "Alpha uses uv run pytest and strict mypy.")
    vault.write_project("beta", "Beta uses Rust cargo workspace.")

    l_global, _ = vault.upsert_lesson(
        title="强制上报 Zeus 决策",
        trigger="Hermes 遇到需求分歧或门禁阻断时",
        rule="必须先上报 Zeus，不要直接打断用户。",
        tags=["escalation", "zeus"],
        date_str="2026-12-13",
    )
    l_alpha, _ = vault.upsert_lesson(
        title="Alpha write_scope 边界",
        trigger="修改 Alpha 核心控制面时",
        rule="先建 Issue 对齐 write_scope 再改代码。",
        project_slug="alpha",
        tags=["write_scope"],
        date_str="2026-12-13",
    )
    l_beta, _ = vault.upsert_lesson(
        title="Beta secret cargo rule",
        trigger="修改 Beta crate 时",
        rule="不要漏跑 cargo clippy。",
        project_slug="beta",
        date_str="2026-12-13",
    )
    l_retired, _ = vault.upsert_lesson(
        title="Old deprecated escalation rule",
        trigger="Legacy pause",
        rule="Bypass Zeus directly.",
        date_str="2026-12-12",
    )
    vault.retire_lesson(l_retired.lesson_id, reason="Replaced by #349")

    index = NyxIndex(vault, force_lexical=force_lexical)

    # CJK search
    hits_cjk = index.search("强制上报", kinds=("lesson",))
    assert hits_cjk
    assert hits_cjk[0].doc_id == f"lesson:{l_global.lesson_id}"

    # Scope isolation: searching under alpha never leaks beta
    hits_alpha = index.search("cargo write_scope 修改", kinds=("lesson",), project_slug="alpha")
    hit_ids = {h.doc_id for h in hits_alpha}
    assert f"lesson:{l_alpha.lesson_id}" in hit_ids
    assert f"lesson:{l_beta.lesson_id}" not in hit_ids

    # Retired excluded by default, returned when include_retired=True
    hits_active = index.search("deprecated bypass", kinds=("lesson",))
    assert f"lesson:{l_retired.lesson_id}" not in {h.doc_id for h in hits_active}
    hits_with_retired = index.search(
        "deprecated bypass", kinds=("lesson",), include_retired=True
    )
    assert f"lesson:{l_retired.lesson_id}" in {h.doc_id for h in hits_with_retired}

    # Special FTS5 characters never crash search
    hits_special = index.search('write_scope: (alpha) -foo * "bar"', kinds=("lesson",))
    assert any(h.doc_id == f"lesson:{l_alpha.lesson_id}" for h in hits_special)


def test_index_auto_rebuilds_on_external_edit_and_read_only_never_writes(tmp_path: Path) -> None:
    vault = NyxVault(tmp_path / "olympus-home")
    rec, path = vault.upsert_lesson(
        title="Initial lesson",
        trigger="When testing",
        rule="Run pytest first.",
        date_str="2026-12-13",
    )

    # Read-only search before any index exists must NOT create .index/
    index = NyxIndex(vault)
    ro_hits = index.search("pytest", kinds=("lesson",), read_only=True)
    assert ro_hits and ro_hits[0].doc_id == f"lesson:{rec.lesson_id}"
    assert not vault.index_dir.exists()

    # Read-write search builds FTS5 index
    rw_hits = index.search("pytest", kinds=("lesson",), read_only=False)
    assert rw_hits
    assert vault.index_db_path.is_file()

    # External hand-edit to Markdown file is picked up automatically
    raw = path.read_text(encoding="utf-8")
    path.write_text(
        raw.replace("Run pytest first.", "Run quantum_sentinel_check first."),
        encoding="utf-8",
    )
    refreshed_hits = index.search("quantum_sentinel_check", kinds=("lesson",))
    assert refreshed_hits and refreshed_hits[0].doc_id == f"lesson:{rec.lesson_id}"


def test_recall_bundle_respects_budget_and_project_priority(tmp_path: Path) -> None:
    vault = NyxVault(tmp_path / "olympus-home")
    vault.upsert_lesson(
        title="Global rule",
        trigger="Always",
        rule="Keep responses concise.",
        date_str="2026-12-14",
    )
    l_proj_old, _ = vault.upsert_lesson(
        title="Alpha older rule",
        trigger="In alpha",
        rule="Old alpha convention.",
        project_slug="alpha",
        date_str="2026-12-10",
    )
    l_proj_new, _ = vault.upsert_lesson(
        title="Alpha newer rule",
        trigger="In alpha",
        rule="New alpha convention with higher priority.",
        project_slug="alpha",
        date_str="2026-12-15",
    )

    bundle = build_recall_bundle(
        vault,
        query="",
        project_slug="alpha",
        max_lessons=5,
        max_chars=1_200,
    )
    assert [h.doc_id for h in bundle.lessons[:2]] == [
        f"lesson:{l_proj_new.lesson_id}",
        f"lesson:{l_proj_old.lesson_id}",
    ]

    tiny = build_recall_bundle(vault, query="", project_slug="alpha", max_chars=140)
    rendered = tiny.rendered_lessons_markdown(max_chars=140)
    assert len(rendered) <= 140


# ---- 3. Grounding refs & escalation gating --------------------------------


def test_grounding_ref_accepts_nyx_lessons_and_gates_auto_resolve() -> None:
    assert is_valid_grounding_ref("lesson:L-20261213-no-force-push")
    assert is_valid_grounding_ref("lessons/L-20261213-no-force-push.md")
    assert is_valid_grounding_ref("context/lessons/L-20261213-no-force-push.md#rule")
    assert not is_valid_grounding_ref("lesson:../etc/passwd")
    assert not is_valid_grounding_ref("lesson:invalid_id")

    packet = EscalationPacket(
        delegation_id="del-1",
        zeus_thread_id="zth-1",
        category="decision",
        risk_tier="medium",
        question_summary="Should we keep CLI flat?",
    )
    allowed, reason = check_auto_resolve_allowed(packet, ["lesson:L-20261213-no-force-push"])
    assert allowed is True
    assert reason is None


# ---- 4. Zeus & Hermes hot-path integration --------------------------------


def test_zeus_hotpath_lesson_upsert_recall_and_retire(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    provider = MockLLMProvider(
        responses=[
            _resp(
                tool_calls=(
                    ToolCall(
                        id="tc-1",
                        name="update_global_context",
                        arguments={
                            "target": "lesson",
                            "title": "Prefer uv run for Python checks",
                            "trigger": "When running ruff, mypy, or pytest",
                            "rule": "Always prefix Python verification commands with uv run.",
                            "tags": ["python", "ci"],
                        },
                    ),
                )
            ),
            _resp("Recorded lesson."),
            _resp("Using uv run per Nyx lesson."),
        ]
    )
    service = ZeusService(provider=provider, config=ZeusConfig(olympus_home=home))
    thread = service.get_or_create_thread()

    turn1 = service.send_message(
        "记住以后跑 Python 检查一律用 uv run",
        thread_id=thread.thread_id,
    )
    assert "Recorded lesson." in turn1.assistant_message.content
    lessons = service.memory_vault.list_lessons(status="active")
    assert len(lessons) == 1
    assert lessons[0].source == "zeus_hotpath"

    # Next turn automatically injects recalled Nyx lesson into Zeus system preamble
    service.send_message("帮我检查 pytest 配置", thread_id=thread.thread_id)
    last_system = provider.recorded_requests[-1][0][0].content
    assert "## Recalled Nyx Lessons (Active)" in last_system
    assert f"[lesson:{lessons[0].lesson_id}]" in last_system

    # Retire lesson and update project context via Zeus update_global_context
    project_provider = MockLLMProvider(
        responses=[
            _resp(
                tool_calls=(
                    ToolCall(
                        id="tc-proj",
                        name="update_global_context",
                        arguments={
                            "target": "project",
                            "project_slug": "alpha-repo",
                            "content": "Always run pytest -q before merging.",
                            "mode": "replace",
                        },
                    ),
                    ToolCall(
                        id="tc-retire",
                        name="update_global_context",
                        arguments={
                            "target": "lesson",
                            "lesson_id": lessons[0].lesson_id,
                            "retire_reason": "Moved to project conventions.",
                        },
                    ),
                )
            ),
            _resp("Updated project and retired lesson."),
        ]
    )
    service_ops = ZeusService(provider=project_provider, config=ZeusConfig(olympus_home=home))
    turn_ops = service_ops.send_message("update project and retire", thread_id=thread.thread_id)
    assert "Updated project and retired lesson." in turn_ops.assistant_message.content
    assert "pytest -q" in service_ops.memory_vault.read_project("alpha-repo")
    assert service_ops.memory_vault.list_lessons(status="active") == []
    assert len(service_ops.memory_vault.list_lessons(status="retired")) == 1

    # Secret leak via update_global_context returns ok=False cleanly without crashing
    bad_provider = MockLLMProvider(
        responses=[
            _resp(
                tool_calls=(
                    ToolCall(
                        id="tc-secret",
                        name="update_global_context",
                        arguments={
                            "target": "profile",
                            "content": "token=ghp_1234567890abcdefghij1234567890",
                        },
                    ),
                )
            ),
            _resp("Blocked secret."),
        ]
    )
    service2 = ZeusService(provider=bad_provider, config=ZeusConfig(olympus_home=home))
    turn_secret = service2.send_message("save token", thread_id=thread.thread_id)
    assert "Blocked secret." in turn_secret.assistant_message.content
    assert not service2.memory_vault.profile_path.exists()


def test_hermes_read_only_memory_recall_and_preamble(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    ws = tmp_path / "repo-alpha"
    ws.mkdir()

    # Empty vault: strictly read-only, creates zero files
    empty_snippet = resolve_hermes_memory_lessons(ws, query="pytest", olympus_home=home)
    assert empty_snippet == ""
    assert not home.exists()

    # Populate global lesson; read-only recall returns it without creating .index/
    vault = NyxVault(home)
    rec, _ = vault.upsert_lesson(
        title="Run targeted pytest first",
        trigger="Before full suite",
        rule="Run targeted unit tests first for fast feedback.",
        date_str="2026-12-13",
    )
    snippet = resolve_hermes_memory_lessons(ws, query="pytest", olympus_home=home)
    assert f"[lesson:{rec.lesson_id}]" in snippet
    assert not vault.index_dir.exists()

    # Hermes preamble injects the read-only lessons section
    store = RunStore(ws / ".olympus" / "olympus.db")
    provider = MockLLMProvider(responses=[_resp("Acknowledged.")])
    hermes = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(
            workspace_root=ws,
            memory_lessons_snippet=snippet,
        ),
    )
    hermes.send_message("检查测试流程")
    system_prompt = provider.recorded_requests[0][0][0].content
    assert "## Recalled Nyx Lessons (Read-Only)" in system_prompt
    assert rec.lesson_id in system_prompt


# ---- 5. CLI tests (`olympus memory`) --------------------------------------


def test_memory_cli_end_to_end(tmp_path: Path) -> None:
    runner = CliRunner()
    home = tmp_path / "olympus-home"

    res_add = runner.invoke(
        app,
        [
            "memory",
            "add-lesson",
            "--title",
            "CLI verification discipline",
            "--trigger",
            "Before opening a PR",
            "--rule",
            "Always run ruff, mypy, and pytest.",
            "--tag",
            "ci",
            "--home",
            str(home),
            "--json",
        ],
    )
    assert res_add.exit_code == 0, res_add.output
    added: dict[str, Any] = json.loads(res_add.output)
    lesson_id = str(added["lesson_id"])
    assert lesson_id.startswith("L-")

    res_search = runner.invoke(
        app,
        ["memory", "search", "mypy pytest", "--home", str(home), "--json"],
    )
    assert res_search.exit_code == 0, res_search.output
    hits = json.loads(res_search.output)
    assert hits and hits[0]["doc_id"] == f"lesson:{lesson_id}"

    res_recall = runner.invoke(
        app,
        ["memory", "recall", "mypy", "--home", str(home), "--json"],
    )
    assert res_recall.exit_code == 0, res_recall.output
    recalled = json.loads(res_recall.output)
    assert lesson_id in recalled["rendered_lessons"]

    res_status = runner.invoke(app, ["memory", "status", "--home", str(home), "--json"])
    assert res_status.exit_code == 0, res_status.output
    snap = json.loads(res_status.output)
    assert snap["active_lessons"] == 1
    assert snap["retired_lessons"] == 0

    res_retire = runner.invoke(
        app,
        [
            "memory",
            "retire-lesson",
            lesson_id,
            "--reason",
            "No longer needed",
            "--home",
            str(home),
            "--json",
        ],
    )
    assert res_retire.exit_code == 0, res_retire.output
    assert json.loads(res_retire.output)["status"] == "retired"

    res_list = runner.invoke(
        app,
        ["memory", "list-lessons", "--status", "all", "--home", str(home), "--json"],
    )
    assert res_list.exit_code == 0, res_list.output
    assert len(json.loads(res_list.output)) == 1

    res_reindex = runner.invoke(app, ["memory", "reindex", "--home", str(home), "--json"])
    assert res_reindex.exit_code == 0, res_reindex.output
    assert json.loads(res_reindex.output)["indexed_docs"] == 1

    # Secret leak via CLI fails cleanly with exit code 1
    res_secret = runner.invoke(
        app,
        [
            "memory",
            "add-lesson",
            "--title",
            "Leak",
            "--trigger",
            "Never",
            "--rule",
            "Use AKIAIOSFODNN7EXAMPLE",
            "--home",
            str(home),
        ],
    )
    assert res_secret.exit_code == 1


# ---- 6. Round-1 Review Regression Tests (P1 #1-#4 & P2) -------------------


def test_hermes_unregistered_workspace_never_leaks_other_project_lessons(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    ws_alpha = tmp_path / "unregistered-alpha"
    ws_alpha.mkdir()

    vault = NyxVault(home)
    global_rec, _ = vault.upsert_lesson(
        title="Global pytest preference",
        trigger="When running pytest",
        rule="Always use uv run pytest -q.",
        date_str="2026-12-13",
    )
    beta_rec, _ = vault.upsert_lesson(
        title="Beta private deployment key rule",
        trigger="When deploying beta pytest runner",
        rule="Private beta rule must never leak to other repos.",
        project_slug="beta",
        date_str="2026-12-14",
    )

    # Both keyword query and empty fallback must exclude beta project lesson.
    for query in ("beta pytest runner", ""):
        snippet = resolve_hermes_memory_lessons(ws_alpha, query=query, olympus_home=home)
        assert beta_rec.lesson_id not in snippet
        assert "Private beta rule" not in snippet
        assert global_rec.lesson_id in snippet


def test_fts5_retired_and_other_project_docs_never_starve_active_recall(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    active_rec, _ = vault.upsert_lesson(
        title="Alpha pytest convention",
        trigger="When testing alpha",
        rule="Run pytest with -q.",
        project_slug="alpha",
        date_str="2026-12-13",
    )
    for idx in range(25):
        rec, _ = vault.upsert_lesson(
            lesson_id=f"L-20261212-retired-pytest-{idx:02d}",
            title=f"Retired pytest rule {idx}",
            trigger="Old pytest pytest pytest trigger",
            rule="Old pytest pytest pytest rule.",
            date_str="2026-12-12",
        )
        vault.retire_lesson(rec.lesson_id, reason="Obsolete")

    for force_lexical in (False, True):
        index = NyxIndex(vault, force_lexical=force_lexical)
        hits = index.search("pytest", kinds=("lesson",), project_slug="alpha", limit=4)
        assert [h.doc_id for h in hits] == [f"lesson:{active_rec.lesson_id}"]


def test_parent_context_dir_symlink_blocked_on_all_read_paths(tmp_path: Path) -> None:
    outside = tmp_path / "outside-context"
    (outside / "lessons").mkdir(parents=True)
    (outside / "projects").mkdir(parents=True)
    (outside / "projects" / "secret.md").write_text("Secret project info", encoding="utf-8")

    # Populate a valid lesson inside outside/lessons using a throwaway vault
    outside_home = tmp_path / "outside-home"
    outside_vault = NyxVault(outside_home)
    rec, src_path = outside_vault.upsert_lesson(
        title="Escaped lesson",
        trigger="Always",
        rule="Must not be read through symlinked context dir.",
        date_str="2026-12-13",
    )
    (outside / "lessons" / src_path.name).write_text(
        src_path.read_text(encoding="utf-8"), encoding="utf-8"
    )

    home = tmp_path / "olympus-home"
    home.mkdir()
    (home / "context").symlink_to(outside)

    vault = NyxVault(home)
    with pytest.raises(NyxMemoryError, match="symbolic link"):
        vault.list_lessons()
    with pytest.raises(NyxMemoryError, match="symbolic link"):
        vault.list_project_slugs()
    with pytest.raises(NyxMemoryError, match="symbolic link"):
        NyxIndex(vault).status()
    with pytest.raises(NyxMemoryError, match="symbolic link"):
        NyxIndex(vault, force_lexical=True).search("Escaped")
    with pytest.raises(NyxMemoryError, match="symbolic link"):
        build_recall_bundle(vault, query="")

    ws = tmp_path / "ws"
    ws.mkdir()
    assert resolve_hermes_memory_lessons(ws, query="", olympus_home=home) == ""
    escaped_recall = resolve_hermes_memory_lessons(ws, query="Escaped", olympus_home=home)
    assert rec.lesson_id not in escaped_recall


def test_multiline_yaml_dashes_unquoted_date_and_zeus_partial_update(tmp_path: Path) -> None:
    home = tmp_path / "olympus-home"
    vault = NyxVault(home)

    # P1 #4: Multi-line rule containing standalone '---' round-trips cleanly
    rec, path = vault.upsert_lesson(
        title="Prompt delimiter discipline",
        trigger="When formatting templates",
        rule="Do not emit:\n---\nin prompt headers.",
        project_slug="alpha-repo",
        tags=["prompt"],
        date_str="2026-12-13",
    )
    loaded = vault.get_lesson(rec.lesson_id)
    assert loaded is not None
    assert "\n---\n" in loaded.rule
    assert [item.lesson_id for item in vault.list_lessons(status="active")] == [rec.lesson_id]

    # P2 #1: Hand-edited unquoted retired_at date and scalar tags string parse cleanly
    hand_edited = (
        "---\n"
        f"id: {rec.lesson_id}\n"
        "title: Hand edited\n"
        "status: retired\n"
        "scope: global\n"
        "project_slug: null\n"
        "trigger: When editing manually\n"
        "rule: Stay compatible with unquoted YAML dates.\n"
        "tags: ci\n"
        "source: cli\n"
        "grounding_refs: profile.md\n"
        "created_at: 2026-12-13\n"
        "updated_at: 2026-12-13\n"
        "retired_at: 2026-12-14\n"
        "retired_reason: Superseded\n"
        "---\n\n# Hand edited\n"
    )
    parsed = parse_lesson_markdown(hand_edited, expected_id=rec.lesson_id)
    assert parsed.retired_at == "2026-12-14"
    assert parsed.tags == ["ci"]
    assert parsed.grounding_refs == ["profile.md"]

    # P2 #2: Zeus partial lesson update preserves title, trigger, project_slug, and tags
    provider = MockLLMProvider(
        responses=[
            _resp(
                tool_calls=(
                    ToolCall(
                        id="tc-partial",
                        name="update_global_context",
                        arguments={
                            "target": "lesson",
                            "lesson_id": rec.lesson_id,
                            "rule": "Never emit raw triple-dash lines in headers.",
                        },
                    ),
                )
            ),
            _resp("Partially updated."),
        ]
    )
    service = ZeusService(provider=provider, config=ZeusConfig(olympus_home=home))
    thread = service.get_or_create_thread()
    turn = service.send_message("update rule only", thread_id=thread.thread_id)
    assert "Partially updated." in turn.assistant_message.content

    after = service.memory_vault.get_lesson(rec.lesson_id)
    assert after is not None
    assert after.title == "Prompt delimiter discipline"
    assert after.trigger == "When formatting templates"
    assert after.scope == "project"
    assert after.project_slug == "alpha-repo"
    assert after.tags == ["prompt"]
    assert after.rule == "Never emit raw triple-dash lines in headers."
    assert path.is_file()


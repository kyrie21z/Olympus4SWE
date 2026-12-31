"""Unit and HTTP contract tests for Side Chat and Project Git Diff APIs (Issue #739)."""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from olympus.core.contracts import (
    BudgetPolicy,
    GoalSpec,
    ProjectRecord,
    RequirementItem,
    RunMode,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.harness.driver import DriverTurnRequest, TurnOutcome
from olympus.memory.vault import NyxVault
from olympus.providers.types import LLMResponse, MockLLMProvider
from olympus.session.zeus import ZeusConfig, ZeusService
from olympus.web.project_git_diff import MAX_FILE_DIFF_BYTES
from olympus.web.server import AriadneApp, create_fastapi_app


class _FakeReadOnlyDriver:
    """Fake external AgentDriver capturing DriverTurnRequest for side-chat assertions."""

    name = "fake-pi"
    supports_mcp_servers = True

    def __init__(self, reply: str = "Read-only side chat reply", model: str = "fake-model") -> None:
        self.reply = reply
        self.model = model
        self.requests: list[DriverTurnRequest] = []

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_handle: Any = None,
    ) -> TurnOutcome:
        del on_handle
        self.requests.append(request)
        return TurnOutcome(
            completed=True,
            stop_reason="end_turn",
            final_content=self.reply,
            steps_taken=1,
            driver_name=self.name,
            receipt={"model": self.model},
        )


def _make_client(
    tmp_path: Path,
    *,
    olympus_home: Path | None = None,
    zeus_service_factory: Callable[..., Any] | None = None,
) -> tuple[AriadneApp, TestClient]:
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    store = RunStore(ws / ".olympus" / "state.db")
    app = AriadneApp(
        store=store,
        workspace_root=ws,
        olympus_home=olympus_home,
        zeus_service_factory=zeus_service_factory,
    )
    client = TestClient(create_fastapi_app(app))
    return app, client


def _register_project(
    olympus_home: Path,
    *,
    slug: str,
    name: str,
    root_path: Path,
    is_git_repo: bool = False,
) -> ProjectRecord:
    store = GlobalStore(olympus_home / "global.db", read_only=False)
    state_dir = olympus_home / "projects" / slug / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    context_path = olympus_home / "context" / "projects" / f"{slug}.md"
    context_path.parent.mkdir(parents=True, exist_ok=True)
    if not context_path.exists():
        context_path.write_text(f"# {name}\n", encoding="utf-8")
    record = ProjectRecord(
        project_id=f"proj-{slug}",
        slug=slug,
        name=name,
        root_path=str(root_path.resolve()),
        state_dir=str(state_dir.resolve()),
        context_path=str(context_path.resolve()),
        is_git_repo=is_git_repo,
    )
    return store.create_project(record)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@olympus.local")
    _git(repo, "config", "user.name", "Olympus Test")


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_side_chat_external_driver_readonly_fence_and_zero_mutations(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"
    proj_root = tmp_path / "demo_repo"
    proj_root.mkdir(parents=True, exist_ok=True)
    _register_project(
        olympus_home,
        slug="demo-app",
        name="Demo App",
        root_path=proj_root,
    )

    # Seed existing thread, message, and Nyx vault state to verify zero mutations.
    store = GlobalStore(olympus_home / "global.db", read_only=False)
    thread = store.get_or_create_zeus_thread(title="Main Thread")
    store.append_zeus_message(thread_id=thread.thread_id, role="user", content="Hello Zeus")
    vault = NyxVault(olympus_home)
    vault.context_store.write_profile("# Profile\n- Prefer concise answers.\n")

    before_threads = len(store.list_zeus_threads())
    before_messages = len(store.list_zeus_messages(thread.thread_id))
    before_delegations = len(store.list_delegations())
    before_escalations = len(store.list_escalations())
    before_nyx = _snapshot_tree(olympus_home / "context")

    fake_driver = _FakeReadOnlyDriver(
        reply="The quoted function validates the DAG before dispatch.",
        model="gemini-readonly-test",
    )

    def _factory(**kwargs: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(model_name="mock-fallback"),
            host_driver=fake_driver,  # type: ignore[arg-type]
            config=ZeusConfig(
                olympus_home=kwargs["olympus_home"],
                use_external_host_driver=True,
            ),
        )

    app, client = _make_client(
        tmp_path,
        olympus_home=olympus_home,
        zeus_service_factory=_factory,
    )
    run_id = app.store.create_run(
        title="Refactor scheduler",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
    )
    app.store.save_spec(
        run_id,
        GoalSpec(
            goal="Tighten scheduler invariants",
            requirements=[
                RequirementItem(
                    id="REQ-1",
                    description="Scheduler enforces write_scope invariants",
                    acceptance_criteria=["Tests pass"],
                )
            ],
        ),
    )

    payload = {
        "messages": [
            {"role": "user", "content": "What does this excerpt mean?"},
            {"role": "assistant", "content": "It checks scope ownership."},
            {"role": "user", "content": "Does it write to SQLite?"},
        ],
        "project_slug": "demo-app",
        "run_id": run_id,
        "quoted_excerpt": "def validate_write_scope(plan): ...",
        "quoted_message_id": "msg-42",
        "idempotency_key": "sidechat-idem-1",
        "locale": "en",
    }
    resp = client.post("/api/zeus/side-chat", json=payload)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body == {
        "ok": True,
        "reply": "The quoted function validates the DAG before dispatch.",
        "idempotency_key": "sidechat-idem-1",
        "model": "gemini-readonly-test",
        "project_slug": "demo-app",
        "run_id": run_id,
    }

    # Verify external AgentDriver strict read-only fence.
    assert len(fake_driver.requests) == 1
    req = fake_driver.requests[0]
    assert req.read_only is True
    assert req.disable_tools is True
    assert req.strict_scope is True
    assert req.write_scope == []
    assert req.max_steps == 1
    assert req.isolation_profile == "native"
    assert req.mcp_servers == []
    assert req.session_dir is None
    assert req.session_id is None
    assert req.extra_env == {}
    assert req.host_exec_mode is False
    assert req.workspace_path == proj_root.resolve()

    # Verify quoted excerpt, project, and run context injected into system prompt.
    assert "def validate_write_scope(plan): ..." in req.system_prompt
    assert "msg-42" in req.system_prompt
    assert "demo-app" in req.system_prompt
    assert "Demo App" in req.system_prompt
    assert "Tighten scheduler invariants" in req.system_prompt

    # Verify multi-turn ephemeral history preserved in user_prompt.
    assert "<side_chat_history>" in req.user_prompt
    assert "What does this excerpt mean?" in req.user_prompt
    assert "It checks scope ownership." in req.user_prompt
    assert "Does it write to SQLite?" in req.user_prompt

    # Verify ZERO mutations to GlobalStore and Nyx memory files.
    assert len(store.list_zeus_threads()) == before_threads
    assert len(store.list_zeus_messages(thread.thread_id)) == before_messages
    assert len(store.list_delegations()) == before_delegations
    assert len(store.list_escalations()) == before_escalations
    assert _snapshot_tree(olympus_home / "context") == before_nyx


def test_side_chat_idempotency_deduplication_and_empty_home_safety(tmp_path: Path) -> None:
    fake_driver = _FakeReadOnlyDriver(reply="Cached answer", model="fake-cached-model")

    def _factory(**kwargs: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(),
            host_driver=fake_driver,  # type: ignore[arg-type]
            config=ZeusConfig(
                olympus_home=kwargs["olympus_home"],
                use_external_host_driver=True,
            ),
        )

    app, client = _make_client(tmp_path, zeus_service_factory=_factory)
    assert not (app.olympus_home / "global.db").exists()

    first = client.post(
        "/api/zeus/side-chat",
        json={
            "messages": [{"role": "user", "content": "Explain read-only mode"}],
            "idempotency_key": "idem-abc",
        },
    )
    assert first.status_code == 200, first.text
    second = client.post(
        "/api/zeus/side-chat",
        json={
            "messages": [{"role": "user", "content": "Explain read-only mode"}],
            "idempotency_key": "idem-abc",
        },
    )
    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    assert len(fake_driver.requests) == 1

    # Different idempotency key invokes the driver again.
    third = client.post(
        "/api/zeus/side-chat",
        json={
            "messages": [{"role": "user", "content": "Another question"}],
            "idempotency_key": "idem-xyz",
        },
    )
    assert third.status_code == 200, third.text
    assert len(fake_driver.requests) == 2

    # Uninitialized olympus_home must have zero persisted rows and no Nyx vault writes.
    ro_store = GlobalStore(app.olympus_home / "global.db", read_only=True)
    assert ro_store.list_zeus_threads() == []
    assert ro_store.list_delegations() == []
    assert ro_store.list_escalations() == []
    assert not (app.olympus_home / "context").exists()


def test_side_chat_provider_fallback_and_secret_redaction(tmp_path: Path) -> None:
    provider = MockLLMProvider(
        responses=[
            LLMResponse(
                content="Detected leaked key sk-1234567890abcdef1234567890abcdef in snippet.",
                raw_model="mock-sidechat-v2",
            )
        ],
        model_name="mock-sidechat-v2",
    )

    def _factory(**kwargs: Any) -> ZeusService:
        return ZeusService(
            provider=provider,
            config=ZeusConfig(
                olympus_home=kwargs["olympus_home"],
                use_external_host_driver=False,
            ),
        )

    _, client = _make_client(tmp_path, zeus_service_factory=_factory)
    resp = client.post(
        "/api/zeus/side-chat",
        json={
            "messages": [
                {"role": "user", "content": "Check this snippet"},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["model"] == "mock-sidechat-v2"
    assert "sk-1234567890abcdef1234567890abcdef" not in body["reply"]
    assert len(provider.recorded_requests) == 1
    sent_messages, sent_tools = provider.recorded_requests[0]
    assert sent_tools == ()
    assert sent_messages[0].role == "system"
    assert sent_messages[-1].role == "user"


def test_side_chat_invalid_payloads_and_cancellation(tmp_path: Path) -> None:
    fake_driver = _FakeReadOnlyDriver()

    def _factory(**kwargs: Any) -> ZeusService:
        return ZeusService(
            provider=MockLLMProvider(),
            host_driver=fake_driver,  # type: ignore[arg-type]
            config=ZeusConfig(
                olympus_home=kwargs["olympus_home"],
                use_external_host_driver=True,
            ),
        )

    _, client = _make_client(tmp_path, zeus_service_factory=_factory)

    # Empty messages rejected (server maps RequestValidationError / ValueError to 400).
    empty_resp = client.post("/api/zeus/side-chat", json={"messages": []})
    assert empty_resp.status_code == 400

    # Last message not from user rejected.
    trailing_assistant = client.post(
        "/api/zeus/side-chat",
        json={
            "messages": [
                {"role": "user", "content": "Hi"},
                {"role": "assistant", "content": "Hello"},
            ]
        },
    )
    assert trailing_assistant.status_code == 400

    # Whitespace-only last message rejected.
    blank_user = client.post(
        "/api/zeus/side-chat",
        json={"messages": [{"role": "user", "content": "   "}]},
    )
    assert blank_user.status_code == 400

    # Extra unknown field rejected by StrictModel.
    extra_field = client.post(
        "/api/zeus/side-chat",
        json={
            "messages": [{"role": "user", "content": "Hello"}],
            "unexpected_key": True,
        },
    )
    assert extra_field.status_code == 400
    assert len(fake_driver.requests) == 0

    # Direct ZeusService pre-cancelled guard.
    svc = ZeusService(
        provider=MockLLMProvider(),
        config=ZeusConfig(
            olympus_home=tmp_path / "direct_home",
            use_external_host_driver=False,
        ),
    )
    cancel_ev = threading.Event()
    cancel_ev.set()
    with pytest.raises(RuntimeError, match="cancelled"):
        svc.run_readonly_side_chat(
            messages=[("user", "hello")],
            system_instructions="sys",
            cancel_event=cancel_ev,
        )


def test_project_git_diff_unknown_non_git_and_clean_repo(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"
    non_git_dir = tmp_path / "plain_folder"
    non_git_dir.mkdir(parents=True, exist_ok=True)
    _register_project(
        olympus_home,
        slug="plain-proj",
        name="Plain Project",
        root_path=non_git_dir,
        is_git_repo=False,
    )

    clean_repo = tmp_path / "clean_repo"
    _init_git_repo(clean_repo)
    (clean_repo / "README.md").write_text("# Clean\n", encoding="utf-8")
    _git(clean_repo, "add", "README.md")
    _git(clean_repo, "commit", "-m", "initial")
    _register_project(
        olympus_home,
        slug="clean-proj",
        name="Clean Project",
        root_path=clean_repo,
        is_git_repo=True,
    )

    _, client = _make_client(tmp_path, olympus_home=olympus_home)

    # Unknown slug -> 404.
    missing = client.get("/api/projects/does-not-exist/git/diff")
    assert missing.status_code == 404

    # Non-git directory -> is_git_repo=False, clean=True.
    non_git = client.get("/api/projects/plain-proj/git/diff")
    assert non_git.status_code == 200, non_git.text
    assert non_git.json() == {
        "ok": True,
        "project_slug": "plain-proj",
        "project_name": "Plain Project",
        "root_path": str(non_git_dir.resolve()),
        "is_git_repo": False,
        "branch": None,
        "clean": True,
        "total_files": 0,
        "total_additions": 0,
        "total_deletions": 0,
        "truncated": False,
        "files": [],
    }

    # Clean git repo -> is_git_repo=True, clean=True.
    clean = client.get("/api/projects/clean-proj/git/diff")
    assert clean.status_code == 200, clean.text
    clean_body = clean.json()
    assert clean_body["ok"] is True
    assert clean_body["is_git_repo"] is True
    assert clean_body["branch"]
    assert clean_body["clean"] is True
    assert clean_body["total_files"] == 0
    assert clean_body["files"] == []


def test_project_git_diff_dirty_repo_binary_and_symlink_escape_protection(
    tmp_path: Path,
) -> None:
    olympus_home = tmp_path / "olympus_home"
    repo = tmp_path / "dirty_repo"
    _init_git_repo(repo)
    (repo / "staged.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    (repo / "unstaged.py").write_text("a = 10\nb = 20\n", encoding="utf-8")
    (repo / "tracked.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
    _git(repo, "add", "staged.py", "unstaged.py", "tracked.bin")
    _git(repo, "commit", "-m", "base commit")

    # 1. Staged modification.
    (repo / "staged.py").write_text("x = 1\ny = 3\nz = 4\n", encoding="utf-8")
    _git(repo, "add", "staged.py")

    # 2. Unstaged modification.
    (repo / "unstaged.py").write_text("a = 99\nb = 20\n", encoding="utf-8")

    # 3. Untracked text file.
    (repo / "notes.txt").write_text("line one\nline two\n", encoding="utf-8")

    # 4. Untracked binary file and modified tracked binary file.
    (repo / "untracked.bin").write_bytes(b"\x00\x01\x02binary-payload\x00")
    (repo / "tracked.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff\xfe")

    # 5. Symlink escaping outside root_path MUST NOT leak external contents.
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET_OUTSIDE_CONTENT_DO_NOT_LEAK\n", encoding="utf-8")
    (repo / "escape_link.txt").symlink_to(outside_secret)

    _register_project(
        olympus_home,
        slug="dirty-proj",
        name="Dirty Project",
        root_path=repo,
        is_git_repo=True,
    )
    _, client = _make_client(tmp_path, olympus_home=olympus_home)

    resp = client.get("/api/projects/dirty-proj/git/diff")
    assert resp.status_code == 200, resp.text
    assert "TOP_SECRET_OUTSIDE_CONTENT_DO_NOT_LEAK" not in resp.text

    body = resp.json()
    assert body["ok"] is True
    assert body["is_git_repo"] is True
    assert body["clean"] is False
    assert body["truncated"] is False

    by_path = {item["path"]: item for item in body["files"]}
    assert "escape_link.txt" not in by_path

    staged_file = by_path["staged.py"]
    assert staged_file["status"] == "modified"
    assert staged_file["staged"] is True
    assert staged_file["unstaged"] is False
    assert staged_file["additions"] == 2
    assert staged_file["deletions"] == 1
    assert "+z = 4" in staged_file["diff"]

    unstaged_file = by_path["unstaged.py"]
    assert unstaged_file["status"] == "modified"
    assert unstaged_file["staged"] is False
    assert unstaged_file["unstaged"] is True
    assert unstaged_file["additions"] == 1
    assert unstaged_file["deletions"] == 1
    assert "+a = 99" in unstaged_file["diff"]

    untracked_text = by_path["notes.txt"]
    assert untracked_text["status"] == "untracked"
    assert untracked_text["staged"] is False
    assert untracked_text["unstaged"] is True
    assert untracked_text["is_binary"] is False
    assert untracked_text["additions"] == 2
    assert untracked_text["deletions"] == 0
    assert untracked_text["diff"].startswith("--- /dev/null\n+++ b/notes.txt\n")
    assert "+line one\n+line two\n" in untracked_text["diff"]

    untracked_bin = by_path["untracked.bin"]
    assert untracked_bin["status"] == "untracked"
    assert untracked_bin["is_binary"] is True
    assert untracked_bin["diff"] == ""
    assert untracked_bin["additions"] == 0

    tracked_bin = by_path["tracked.bin"]
    assert tracked_bin["status"] == "modified"
    assert tracked_bin["is_binary"] is True
    assert tracked_bin["diff"] == ""
    assert tracked_bin["additions"] == 0
    assert tracked_bin["deletions"] == 0

    assert body["total_files"] == len(body["files"])
    assert body["total_additions"] == 5
    assert body["total_deletions"] == 2


def test_project_git_diff_large_file_truncation_and_unborn_head(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus_home"

    # Large untracked + tracked files exceed MAX_FILE_DIFF_BYTES.
    repo = tmp_path / "large_repo"
    _init_git_repo(repo)
    (repo / "big.txt").write_text("seed\n", encoding="utf-8")
    _git(repo, "add", "big.txt")
    _git(repo, "commit", "-m", "init")
    (repo / "big.txt").write_text(
        "".join(f"line-{i:05d}-{'x' * 64}\n" for i in range(1500)),
        encoding="utf-8",
    )
    (repo / "big_untracked.txt").write_text(
        "".join(f"new-{i:05d}-{'y' * 64}\n" for i in range(1500)),
        encoding="utf-8",
    )
    _register_project(
        olympus_home,
        slug="large-proj",
        name="Large Project",
        root_path=repo,
        is_git_repo=True,
    )

    # Unborn HEAD repo with staged file.
    unborn_repo = tmp_path / "unborn_repo"
    _init_git_repo(unborn_repo)
    (unborn_repo / "first.py").write_text("print('hello')\n", encoding="utf-8")
    _git(unborn_repo, "add", "first.py")
    _register_project(
        olympus_home,
        slug="unborn-proj",
        name="Unborn Project",
        root_path=unborn_repo,
        is_git_repo=True,
    )

    _, client = _make_client(tmp_path, olympus_home=olympus_home)

    large_resp = client.get("/api/projects/large-proj/git/diff")
    assert large_resp.status_code == 200, large_resp.text
    large_body = large_resp.json()
    assert large_body["truncated"] is True
    by_path = {item["path"]: item for item in large_body["files"]}
    for name in ("big.txt", "big_untracked.txt"):
        assert by_path[name]["truncated"] is True
        assert len(by_path[name]["diff"].encode("utf-8")) <= MAX_FILE_DIFF_BYTES

    unborn_resp = client.get("/api/projects/unborn-proj/git/diff")
    assert unborn_resp.status_code == 200, unborn_resp.text
    unborn_body = unborn_resp.json()
    assert unborn_body["is_git_repo"] is True
    assert unborn_body["branch"]
    assert unborn_body["clean"] is False
    assert len(unborn_body["files"]) == 1
    assert unborn_body["files"][0]["path"] == "first.py"
    assert unborn_body["files"][0]["status"] == "added"
    assert unborn_body["files"][0]["staged"] is True
    assert unborn_body["files"][0]["additions"] == 1

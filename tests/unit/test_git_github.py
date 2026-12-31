"""Unit and API contract tests for deterministic Git & GitHub PR/CI integration."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from olympus.core.global_store import GlobalStore, ProjectRecord
from olympus.core.store import RunStore
from olympus.harness.git_github import (
    CliResult,
    GitHubActionGuardError,
    GitHubActionRequest,
    GitHubProjectService,
    build_gh_env,
    group_checks,
    parse_github_remote_url,
    requires_default_branch_confirmation,
    should_disable_dbus_session_bus,
)
from olympus.web.server import AriadneApp, create_fastapi_app


class FakeCliRunner:
    """Deterministic fake CLI runner recording every argv and env passed."""

    def __init__(
        self,
        *,
        available_binaries: set[str] | None = None,
        handler: Any = None,
    ) -> None:
        self.available_binaries = (
            set(available_binaries) if available_binaries is not None else {"git", "gh"}
        )
        self.handler = handler
        self.calls: list[tuple[list[str], Path, dict[str, str] | None]] = []

    def is_available(self, binary: str) -> bool:
        return binary in self.available_binaries

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        timeout_seconds: float = 15.0,
    ) -> CliResult:
        del timeout_seconds
        cmd = [str(part) for part in argv]
        self.calls.append((cmd, cwd, dict(env) if env is not None else None))
        if self.handler is not None:
            return self.handler(cmd, cwd, env)
        return CliResult(ok=False, returncode=1, stdout="", stderr="unhandled command")


def _sample_pr_json(
    *,
    number: int = 735,
    title: str = "feat(web): GitHub PR status popover",
    state: str = "OPEN",
    is_draft: bool = False,
    head_ref: str = "feat/github-pr-ci-integration",
    base_ref: str = "main",
    mergeable: str = "MERGEABLE",
    rollup: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "url": f"https://github.com/kyrie21z/Olympus4SWE/pull/{number}",
        "state": state,
        "isDraft": is_draft,
        "baseRefName": base_ref,
        "headRefName": head_ref,
        "headRefOid": "abc123def456",
        "mergeable": mergeable,
        "updatedAt": "2026-12-31T08:00:00Z",
        "statusCheckRollup": rollup
        if rollup is not None
        else [
            {"name": "ruff", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"name": "mypy", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"name": "pytest", "status": "COMPLETED", "conclusion": "SUCCESS"},
        ],
    }


def _make_git_handler(
    *,
    branch: str = "feat/github-pr-ci-integration",
    default_branch: str = "main",
    dirty_lines: list[str] | None = None,
    ahead: int = 1,
    behind: int = 0,
    has_upstream: bool = True,
    origin_url: str | None = "https://github.com/kyrie21z/Olympus4SWE.git",
    gh_pr_list: list[dict[str, Any]] | None = None,
    gh_pr_list_error: CliResult | None = None,
    gh_pr_view: dict[str, Any] | None = None,
    gh_checks_result: CliResult | None = None,
    extra_handler: Any = None,
):
    def _handle(cmd: list[str], cwd: Path, env: Mapping[str, str] | None) -> CliResult:
        if extra_handler is not None:
            res = extra_handler(cmd, cwd, env)
            if res is not None:
                return res

        if cmd[:3] == ["git", "rev-parse", "--is-inside-work-tree"]:
            return CliResult(ok=True, returncode=0, stdout="true\n", stderr="")
        if cmd[:4] == ["git", "status", "--porcelain=v2", "--branch"]:
            lines = [f"# branch.head {branch}"]
            if has_upstream:
                lines.append(f"# branch.upstream origin/{branch}")
                lines.append(f"# branch.ab +{ahead} -{behind}")
            if dirty_lines:
                lines.extend(dirty_lines)
            return CliResult(ok=True, returncode=0, stdout="\n".join(lines) + "\n", stderr="")
        if cmd[:4] == ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"]:
            return CliResult(ok=True, returncode=0, stdout=f"origin/{default_branch}\n", stderr="")
        if cmd[:4] == ["git", "remote", "get-url", "origin"]:
            if origin_url is None:
                return CliResult(ok=False, returncode=2, stdout="", stderr="fatal: No such remote")
            return CliResult(ok=True, returncode=0, stdout=f"{origin_url}\n", stderr="")
        if cmd[:3] == ["git", "remote", "-v"]:
            if origin_url is None:
                return CliResult(ok=True, returncode=0, stdout="", stderr="")
            return CliResult(
                ok=True,
                returncode=0,
                stdout=f"origin\t{origin_url} (fetch)\n",
                stderr="",
            )
        if cmd[:3] == ["gh", "pr", "list"]:
            if gh_pr_list_error is not None:
                return gh_pr_list_error
            payload = gh_pr_list if gh_pr_list is not None else [_sample_pr_json(head_ref=branch)]
            return CliResult(ok=True, returncode=0, stdout=json.dumps(payload), stderr="")
        if cmd[:3] == ["gh", "pr", "view"]:
            target = gh_pr_view or _sample_pr_json(head_ref=branch)
            return CliResult(ok=True, returncode=0, stdout=json.dumps(target), stderr="")
        if cmd[:3] == ["gh", "pr", "checks"]:
            if gh_checks_result is not None:
                return gh_checks_result
            return CliResult(ok=True, returncode=0, stdout="[]", stderr="")
        if cmd[:3] == ["git", "add", "-A"]:
            return CliResult(ok=True, returncode=0, stdout="", stderr="")
        if cmd[:3] == ["git", "commit", "-m"]:
            return CliResult(ok=True, returncode=0, stdout="[feat abc1234] committed\n", stderr="")
        if cmd[:4] == ["git", "rev-parse", "--short", "HEAD"]:
            return CliResult(ok=True, returncode=0, stdout="abc1234\n", stderr="")
        if cmd[:2] == ["git", "push"]:
            return CliResult(ok=True, returncode=0, stdout="Everything up-to-date\n", stderr="")
        if cmd[:3] == ["gh", "pr", "create"]:
            return CliResult(
                ok=True,
                returncode=0,
                stdout="https://github.com/kyrie21z/Olympus4SWE/pull/740\n",
                stderr="",
            )
        if cmd[:3] == ["gh", "pr", "merge"]:
            return CliResult(ok=True, returncode=0, stdout="Merged pull request #735\n", stderr="")
        if cmd[:3] == ["gh", "run", "rerun"]:
            return CliResult(ok=True, returncode=0, stdout="Requested rerun\n", stderr="")
        return CliResult(ok=False, returncode=1, stdout="", stderr=f"unexpected cmd: {cmd}")

    return _handle


# ---------------------------------------------------------------------------
# 1. WSL D-Bus leak guard (T3 Code gitHubCliProcess.ts parity)
# ---------------------------------------------------------------------------


def test_wsl_dbus_guard_disables_bus_when_missing_or_autolaunch(tmp_path: Path) -> None:
    runtime_base = tmp_path / "run_user"
    runtime_base.mkdir()

    assert should_disable_dbus_session_bus(
        {}, platform="linux", uid=1000, runtime_dir_base=runtime_base
    )
    assert should_disable_dbus_session_bus(
        {"DBUS_SESSION_BUS_ADDRESS": "autolaunch:"},
        platform="linux",
        uid=1000,
        runtime_dir_base=runtime_base,
    )

    env = build_gh_env({}, platform="linux", uid=1000, runtime_dir_base=runtime_base)
    assert env["DBUS_SESSION_BUS_ADDRESS"] == "disabled:"
    assert env["GH_PROMPT_DISABLED"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_wsl_dbus_guard_preserves_valid_bus_and_darwin(tmp_path: Path) -> None:
    runtime_base = tmp_path / "run_user"
    uid_dir = runtime_base / "1000"
    uid_dir.mkdir(parents=True)

    # Existing explicit address is preserved
    assert not should_disable_dbus_session_bus(
        {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus"},
        platform="linux",
        uid=1000,
        runtime_dir_base=runtime_base,
    )
    # macOS never disables
    assert not should_disable_dbus_session_bus(
        {}, platform="darwin", uid=1000, runtime_dir_base=runtime_base
    )

    # Empty dbus-session still triggers disable
    (uid_dir / "dbus-session").write_text("DBUS_SESSION_BUS_ADDRESS=\r\n", encoding="utf-8")
    assert should_disable_dbus_session_bus(
        {}, platform="linux", uid=1000, runtime_dir_base=runtime_base
    )

    # Valid dbus-session keeps bus enabled
    (uid_dir / "dbus-session").write_text(
        "DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/custom-bus\n", encoding="utf-8"
    )
    assert not should_disable_dbus_session_bus(
        {}, platform="linux", uid=1000, runtime_dir_base=runtime_base
    )

    # Existing socket file keeps bus enabled
    (uid_dir / "dbus-session").unlink()
    (uid_dir / "bus").write_text("", encoding="utf-8")
    assert not should_disable_dbus_session_bus(
        {}, platform="linux", uid=1000, runtime_dir_base=runtime_base
    )


# ---------------------------------------------------------------------------
# 2. Remote parsing & graceful degradation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("https://github.com/kyrie21z/Olympus4SWE.git", "kyrie21z/Olympus4SWE"),
        ("https://github.com/kyrie21z/Olympus4SWE", "kyrie21z/Olympus4SWE"),
        ("git@github.com:kyrie21z/Olympus4SWE.git", "kyrie21z/Olympus4SWE"),
        ("ssh://git@github.com:22/kyrie21z/Olympus4SWE.git", "kyrie21z/Olympus4SWE"),
        ("https://gitlab.com/org/repo.git", None),
        ("/tmp/local-bare.git", None),
        ("", None),
    ],
)
def test_parse_github_remote_url(raw_url: str, expected: str | None) -> None:
    parsed = parse_github_remote_url(raw_url)
    assert (parsed.full_name if parsed else None) == expected


def test_graceful_degradation_when_no_github_remote(tmp_path: Path) -> None:
    runner = FakeCliRunner(
        handler=_make_git_handler(
            branch="feature/local",
            origin_url=None,
            dirty_lines=["1 .M N... 100644 100644 100644 000 000 foo.py"],
            ahead=2,
            behind=0,
        )
    )
    service = GitHubProjectService(runner=runner, status_ttl_seconds=20.0)
    status = service.get_status(project_slug="local-app", repo_root=tmp_path)

    assert status.is_git_repo is True
    assert status.available is False
    assert status.unavailable_reason == "no_github_remote"
    assert status.branch == "feature/local"
    assert status.dirty_files_count == 1
    assert status.ahead == 2
    assert status.current_pr is None


def test_graceful_degradation_when_gh_missing_or_unauthenticated(tmp_path: Path) -> None:
    missing_runner = FakeCliRunner(
        available_binaries={"git"},
        handler=_make_git_handler(branch="main"),
    )
    svc_missing = GitHubProjectService(runner=missing_runner)
    st_missing = svc_missing.get_status(project_slug="demo", repo_root=tmp_path)
    assert st_missing.available is False
    assert st_missing.unavailable_reason == "gh_not_installed"
    assert st_missing.repo is not None and st_missing.repo.full_name == "kyrie21z/Olympus4SWE"

    unauth_runner = FakeCliRunner(
        handler=_make_git_handler(
            branch="main",
            gh_pr_list_error=CliResult(
                ok=False,
                returncode=4,
                stdout="",
                stderr="To get started with GitHub CLI, please run: gh auth login",
            ),
        )
    )
    svc_unauth = GitHubProjectService(runner=unauth_runner)
    st_unauth = svc_unauth.get_status(project_slug="demo", repo_root=tmp_path)
    assert st_unauth.available is False
    assert st_unauth.unavailable_reason == "gh_not_authenticated"


# ---------------------------------------------------------------------------
# 3. Checks 3-state normalization & caching
# ---------------------------------------------------------------------------


def test_group_checks_normalizes_attention_running_completed() -> None:
    raw = [
        {
            "name": "backend-pytest",
            "workflow": "CI",
            "bucket": "fail",
            "state": "FAILURE",
            "link": "https://github.com/kyrie21z/Olympus4SWE/actions/runs/9001/job/1",
        },
        {
            "name": "playwright-e2e",
            "workflow": "CI",
            "bucket": "pending",
            "state": "IN_PROGRESS",
            "link": "https://github.com/kyrie21z/Olympus4SWE/actions/runs/9001/job/2",
        },
        {
            "name": "ruff-lint",
            "workflow": "CI",
            "bucket": "pass",
            "state": "SUCCESS",
            "link": "https://github.com/kyrie21z/Olympus4SWE/actions/runs/9001/job/3",
        },
        {
            "name": "docs-only",
            "workflow": "CI",
            "bucket": "skipping",
            "state": "SKIPPED",
        },
    ]
    attention, running, completed, summary = group_checks(raw)
    assert [item.name for item in attention] == ["backend-pytest"]
    assert [item.name for item in running] == ["playwright-e2e"]
    assert [item.name for item in completed] == ["ruff-lint", "docs-only"]
    assert summary.failed == 1
    assert summary.pending == 1
    assert summary.passed == 2
    assert summary.total == 4
    assert summary.state == "failed"


def test_checks_handles_gh_exit_code_8_pending_and_uses_ttl_cache(tmp_path: Path) -> None:
    checks_payload = [
        {"name": "unit-tests", "bucket": "pending", "state": "IN_PROGRESS"},
        {"name": "ruff", "bucket": "pass", "state": "SUCCESS"},
    ]
    runner = FakeCliRunner(
        handler=_make_git_handler(
            gh_checks_result=CliResult(
                ok=False,
                returncode=8,  # gh pr checks returns 8 while checks are pending
                stdout=json.dumps(checks_payload),
                stderr="",
            )
        )
    )
    service = GitHubProjectService(runner=runner, checks_ttl_seconds=30.0)
    first = service.get_pr_checks(project_slug="olympus", repo_root=tmp_path, pr_number=735)
    calls_after_first = len(runner.calls)
    second = service.get_pr_checks(project_slug="olympus", repo_root=tmp_path, pr_number=735)

    assert first.available is True
    assert first.cached is False
    assert first.summary.pending == 1
    assert first.summary.passed == 1
    assert second.cached is True
    assert len(runner.calls) == calls_after_first


# ---------------------------------------------------------------------------
# 4. Guardrails: default branch, command injection, merge_pr, rerun
# ---------------------------------------------------------------------------


def test_default_branch_confirmation_guard_blocks_until_explicit_confirm(tmp_path: Path) -> None:
    assert requires_default_branch_confirmation("commit", True) is True
    assert requires_default_branch_confirmation("push", True) is True
    assert requires_default_branch_confirmation("create_pr", True) is True
    assert requires_default_branch_confirmation("merge_pr", True) is False
    assert requires_default_branch_confirmation("push", False) is False

    runner = FakeCliRunner(
        handler=_make_git_handler(
            branch="main",
            default_branch="main",
            dirty_lines=["1 .M N... 100644 100644 100644 000 000 a.py"],
            gh_pr_list=[],
        )
    )
    service = GitHubProjectService(runner=runner)

    with pytest.raises(GitHubActionGuardError) as exc_info:
        service.run_action(
            project_slug="olympus",
            repo_root=tmp_path,
            payload=GitHubActionRequest(action="push"),
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "default_branch_confirmation_required"

    # Explicit confirmation allows non-force push on default branch
    res = service.run_action(
        project_slug="olympus",
        repo_root=tmp_path,
        payload=GitHubActionRequest(action="push", confirm_default_branch=True),
    )
    assert res.ok is True
    push_cmds = [cmd for cmd, _, _ in runner.calls if cmd[:2] == ["git", "push"]]
    assert push_cmds == [["git", "push", "origin", "--", "main"]]
    assert all(flag not in push_cmds[0] for flag in ("--force", "-f", "--force-with-lease"))


def test_command_injection_and_invalid_inputs_are_rejected(tmp_path: Path) -> None:
    runner = FakeCliRunner(
        handler=_make_git_handler(
            branch="feat/safe",
            default_branch="main",
            dirty_lines=["1 .M N... 100644 100644 100644 000 000 a.py"],
            gh_pr_list=[],
        )
    )
    service = GitHubProjectService(runner=runner)

    # Leading-dash pr_base rejected as invalid ref
    with pytest.raises(GitHubActionGuardError) as bad_ref:
        service.run_action(
            project_slug="olympus",
            repo_root=tmp_path,
            payload=GitHubActionRequest(
                action="create_pr",
                pr_title="valid title",
                pr_base="--upload-pack=evil",
            ),
        )
    assert bad_ref.value.status_code == 400
    assert bad_ref.value.code == "invalid_git_ref"

    # Control characters in commit message rejected
    with pytest.raises(GitHubActionGuardError) as bad_msg:
        service.run_action(
            project_slug="olympus",
            repo_root=tmp_path,
            payload=GitHubActionRequest(
                action="commit",
                commit_message="fix: clean\x00bad",
            ),
        )
    assert bad_msg.value.status_code == 400
    assert bad_msg.value.code == "invalid_control_character"


@pytest.mark.parametrize("malicious_branch", ["--web", "--jq=.number", "-R", "feat/..bad"])
def test_get_status_skips_gh_pr_view_for_flag_like_branch_name(
    tmp_path: Path, malicious_branch: str
) -> None:
    runner = FakeCliRunner(
        handler=_make_git_handler(
            branch=malicious_branch,
            default_branch="main",
            gh_pr_list=[],
        )
    )
    service = GitHubProjectService(runner=runner)
    status = service.get_status(project_slug="olympus", repo_root=tmp_path)

    assert status.is_git_repo is True
    assert status.available is True
    assert status.branch == malicious_branch
    assert status.current_pr is None
    pr_view_cmds = [cmd for cmd, _, _ in runner.calls if cmd[:3] == ["gh", "pr", "view"]]
    assert pr_view_cmds == []


def test_merge_pr_guardrails_block_draft_conflicts_and_failing_checks(tmp_path: Path) -> None:
    # 1. Draft PR is hard-blocked even with confirm_merge_override=True
    draft_runner = FakeCliRunner(
        handler=_make_git_handler(
            gh_pr_view=_sample_pr_json(is_draft=True, mergeable="MERGEABLE"),
        )
    )
    with pytest.raises(GitHubActionGuardError) as draft_exc:
        GitHubProjectService(runner=draft_runner).run_action(
            project_slug="olympus",
            repo_root=tmp_path,
            payload=GitHubActionRequest(
                action="merge_pr",
                pr_number=735,
                confirm_merge_override=True,
            ),
        )
    assert draft_exc.value.code == "pr_is_draft"

    # 2. Conflicting PR is hard-blocked even with confirm_merge_override=True
    conflict_runner = FakeCliRunner(
        handler=_make_git_handler(
            gh_pr_view=_sample_pr_json(mergeable="CONFLICTING"),
        )
    )
    with pytest.raises(GitHubActionGuardError) as conflict_exc:
        GitHubProjectService(runner=conflict_runner).run_action(
            project_slug="olympus",
            repo_root=tmp_path,
            payload=GitHubActionRequest(
                action="merge_pr",
                pr_number=735,
                confirm_merge_override=True,
            ),
        )
    assert conflict_exc.value.code == "pr_has_conflicts"

    # 3. Failing CI blocks unless confirm_merge_override=True
    failing_runner = FakeCliRunner(
        handler=_make_git_handler(
            gh_pr_view=_sample_pr_json(
                mergeable="MERGEABLE",
                rollup=[{"name": "pytest", "status": "COMPLETED", "conclusion": "FAILURE"}],
            ),
        )
    )
    with pytest.raises(GitHubActionGuardError) as ci_exc:
        GitHubProjectService(runner=failing_runner).run_action(
            project_slug="olympus",
            repo_root=tmp_path,
            payload=GitHubActionRequest(action="merge_pr", pr_number=735),
        )
    assert ci_exc.value.code == "pr_merge_guard_blocked"

    # 4. Green MERGEABLE open PR succeeds with requested merge method and never passes --admin
    ok_runner = FakeCliRunner(handler=_make_git_handler(gh_pr_view=_sample_pr_json()))
    res = GitHubProjectService(runner=ok_runner).run_action(
        project_slug="olympus",
        repo_root=tmp_path,
        payload=GitHubActionRequest(action="merge_pr", pr_number=735, merge_method="squash"),
    )
    assert res.ok is True
    merge_cmds = [cmd for cmd, _, _ in ok_runner.calls if cmd[:3] == ["gh", "pr", "merge"]]
    assert merge_cmds == [
        ["gh", "pr", "merge", "735", "--repo", "kyrie21z/Olympus4SWE", "--squash"]
    ]


def test_rerun_failed_checks_deduplicates_workflow_run_ids(tmp_path: Path) -> None:
    checks_payload = [
        {
            "name": "pytest-py313",
            "bucket": "fail",
            "state": "FAILURE",
            "link": "https://github.com/kyrie21z/Olympus4SWE/actions/runs/55501/job/101",
        },
        {
            "name": "mypy",
            "bucket": "fail",
            "state": "FAILURE",
            "link": "https://github.com/kyrie21z/Olympus4SWE/actions/runs/55501/job/102",
        },
        {
            "name": "web-build",
            "bucket": "fail",
            "state": "FAILURE",
            "link": "https://github.com/kyrie21z/Olympus4SWE/actions/runs/55502/job/201",
        },
    ]
    runner = FakeCliRunner(
        handler=_make_git_handler(
            gh_checks_result=CliResult(
                ok=False, returncode=1, stdout=json.dumps(checks_payload), stderr=""
            )
        )
    )
    res = GitHubProjectService(runner=runner).run_action(
        project_slug="olympus",
        repo_root=tmp_path,
        payload=GitHubActionRequest(action="rerun_failed_checks", pr_number=735),
    )
    assert res.ok is True
    rerun_cmds = [cmd for cmd, _, _ in runner.calls if cmd[:3] == ["gh", "run", "rerun"]]
    assert rerun_cmds == [
        ["gh", "run", "rerun", "55501", "--failed", "--repo", "kyrie21z/Olympus4SWE"],
        ["gh", "run", "rerun", "55502", "--failed", "--repo", "kyrie21z/Olympus4SWE"],
    ]


# ---------------------------------------------------------------------------
# 5. FastAPI endpoint contract tests
# ---------------------------------------------------------------------------


def test_fastapi_github_endpoints_contract(tmp_path: Path) -> None:
    olympus_home = tmp_path / "olympus-home"
    olympus_home.mkdir()
    repo_dir = tmp_path / "repo-olympus"
    repo_dir.mkdir()

    global_store = GlobalStore(olympus_home / "global.db")
    global_store.create_project(
        ProjectRecord(
            project_id="proj-olympus",
            slug="olympus4swe",
            name="Olympus4SWE",
            root_path=str(repo_dir),
            state_dir=str(olympus_home / "projects" / "olympus4swe"),
            context_path=str(olympus_home / "context" / "projects" / "olympus4swe.md"),
        )
    )

    checks_payload = [
        {
            "name": "ci/fail",
            "bucket": "fail",
            "state": "FAILURE",
            "link": "https://github.com/kyrie21z/Olympus4SWE/actions/runs/7001/job/1",
        },
        {"name": "ci/run", "bucket": "pending", "state": "IN_PROGRESS"},
        {"name": "ci/pass", "bucket": "pass", "state": "SUCCESS"},
    ]
    runner = FakeCliRunner(
        handler=_make_git_handler(
            branch="feat/github-pr-ci-integration",
            dirty_lines=["1 .M N... 100644 100644 100644 000 000 README.md"],
            gh_checks_result=CliResult(
                ok=False, returncode=1, stdout=json.dumps(checks_payload), stderr=""
            ),
        )
    )
    app_service = AriadneApp(
        store=RunStore(tmp_path / "runs.db"),
        workspace_root=repo_dir,
        olympus_home=olympus_home,
    )
    app_service.github_service = GitHubProjectService(runner=runner)  # type: ignore[attr-defined]
    client = TestClient(create_fastapi_app(app_service))

    # Unknown project -> 404
    not_found = client.get("/api/projects/does-not-exist/github/status")
    assert not_found.status_code == 404
    assert not_found.json()["error_code"] == "project_not_found"

    # Status endpoint
    status_resp = client.get("/api/projects/olympus4swe/github/status")
    assert status_resp.status_code == 200
    status_data = status_resp.json()
    assert status_data["available"] is True
    assert status_data["branch"] == "feat/github-pr-ci-integration"
    assert status_data["dirty_files_count"] == 1
    assert status_data["current_pr"]["number"] == 735
    assert status_data["current_pr"]["checks_summary"]["passed"] == 3

    # Lazy checks endpoint
    checks_resp = client.get("/api/projects/olympus4swe/github/pulls/735/checks")
    assert checks_resp.status_code == 200
    checks_data = checks_resp.json()
    assert len(checks_data["attention"]) == 1
    assert len(checks_data["running"]) == 1
    assert len(checks_data["completed"]) == 1
    assert checks_data["summary"]["total"] == 3

    # Controlled commit action
    action_resp = client.post(
        "/api/projects/olympus4swe/github/actions",
        json={"action": "commit", "commit_message": "chore: test commit"},
    )
    assert action_resp.status_code == 200
    action_data = action_resp.json()
    assert action_data["ok"] is True
    assert action_data["commit_sha"] == "abc1234"
    assert action_data["duration_ms"] >= 0
    assert action_data["status"]["branch"] == "feat/github-pr-ci-integration"

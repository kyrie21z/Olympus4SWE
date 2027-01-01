"""Unit tests for isolated feature-branch PR delivery, branch verification, and CI stop-loss."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from olympus.core.contracts import WorkerSpec
from olympus.core.store import RunStore
from olympus.core.verification_contracts import FastCheckSpec
from olympus.harness.driver import (
    DriverCapabilities,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
)
from olympus.harness.git_github import (
    GitHubActionRequest,
    GitHubActionResponse,
    GitHubProjectService,
    PullRequestChecksSummary,
    PullRequestConflictInfo,
    PullRequestSummary,
    PullRequestWatchResult,
)
from olympus.session.hermes_prompts import (
    _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM,
    _ORCHESTRATOR_CONTROL_TOOLS,
    build_hermes_orchestrator_specs,
)
from olympus.session.hermes_toolkit import HermesToolkit
from olympus.session.worker_orchestrator import (
    MAX_PR_REMEDIATION_ROUNDS,
    WorkerGuardrailError,
    WorkerOrchestrator,
)


def _git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test Bot",
        "GIT_AUTHOR_EMAIL": "bot@test.local",
        "GIT_COMMITTER_NAME": "Test Bot",
        "GIT_COMMITTER_EMAIL": "bot@test.local",
        "GIT_TERMINAL_PROMPT": "0",
    }


def _git(args: list[str], cwd: Path) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=_git_env(),
        check=True,
    )
    return res.stdout.strip()


def _init_repo_with_bare_origin(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    repo = tmp_path / "workspace"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    _git(["config", "user.name", "Test Bot"], cwd=repo)
    _git(["config", "user.email", "bot@test.local"], cwd=repo)
    _git(["remote", "add", "origin", str(bare)], cwd=repo)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    (repo / "shared.txt").write_text("line1\n", encoding="utf-8")
    _git(["add", "."], cwd=repo)
    _git(["commit", "-m", "initial commit"], cwd=repo)
    _git(["push", "-u", "origin", "main"], cwd=repo)
    # Set origin/HEAD so default branch detection finds main cleanly
    _git(["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"], cwd=repo)
    return repo, bare


def _ok_outcome(text: str) -> TurnOutcome:
    return TurnOutcome(
        completed=True,
        final_content=text,
        stop_reason="completed",
        steps_taken=1,
    )


class _ScriptedDriver:
    name = "pi"
    capabilities = DriverCapabilities()

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.requests: list[DriverTurnRequest] = []

    def is_available(self) -> bool:
        return True

    def run_turn(self, request: DriverTurnRequest, **_kwargs: Any) -> TurnOutcome:
        self.requests.append(request)
        return self._handler(request)


class _StubGitHubService(GitHubProjectService):
    """Real local git inspection paired with deterministic in-memory PR & CI responses."""

    def __init__(self) -> None:
        super().__init__()
        self.open_prs: dict[str, PullRequestSummary] = {}
        self.created_prs: list[dict[str, Any]] = []
        self.watch_queue: list[PullRequestWatchResult] = []
        self.watch_calls: list[dict[str, Any]] = []
        self._next_pr = 101

    def find_open_pr_for_branch(
        self, repo_root: Path, branch_name: str
    ) -> PullRequestSummary | None:
        del repo_root
        return self.open_prs.get(branch_name)

    def run_action(
        self,
        *,
        project_slug: str,
        repo_root: Path,
        payload: GitHubActionRequest,
    ) -> GitHubActionResponse:
        del project_slug
        assert payload.action == "create_pr"
        branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_root)
        sha = _git(["rev-parse", "HEAD"], cwd=repo_root)
        num = self._next_pr
        self._next_pr += 1
        url = f"https://github.com/kyrie21z/Olympus4SWE/pull/{num}"
        self.created_prs.append(
            {
                "branch": branch,
                "base": payload.pr_base,
                "title": payload.pr_title,
                "body": payload.pr_body,
                "draft": payload.draft,
                "number": num,
                "url": url,
            }
        )
        self.open_prs[branch] = PullRequestSummary(
            number=num,
            title=payload.pr_title or branch,
            url=url,
            state="draft" if payload.draft else "open",
            is_draft=payload.draft,
            base_ref=payload.pr_base or "main",
            head_ref=branch,
            head_sha=sha,
            mergeable="MERGEABLE",
        )
        return GitHubActionResponse(
            ok=True,
            action="create_pr",
            message=f"Created PR #{num}",
            duration_ms=5,
            branch=branch,
            pr_number=num,
            pr_url=url,
        )

    def watch_pr_ci(
        self,
        project_slug: str,
        repo_root: Path,
        pr_number: int,
        *,
        poll_interval_s: float = 10.0,
        timeout_s: float = 600.0,
        wait_for_checks_grace_s: float = 20.0,
        max_log_chars: int = 3000,
        sleep_fn: Any = None,
        monotonic_fn: Any = None,
    ) -> PullRequestWatchResult:
        del project_slug, repo_root, sleep_fn, monotonic_fn
        self.watch_calls.append(
            {
                "pr_number": pr_number,
                "poll_interval_s": poll_interval_s,
                "timeout_s": timeout_s,
                "wait_for_checks_grace_s": wait_for_checks_grace_s,
                "max_log_chars": max_log_chars,
            }
        )
        assert self.watch_queue, "No queued PullRequestWatchResult for watch_pr_ci"
        return self.watch_queue.pop(0)


def _make_orchestrator(
    tmp_path: Path,
    repo: Path,
    driver: _ScriptedDriver,
    github_service: _StubGitHubService,
) -> WorkerOrchestrator:
    store = RunStore(tmp_path / "runs.db")
    registry = DriverRegistry(factories={"pi": lambda: driver})
    return WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        execution_drivers=ExecutionDriversConfig(worker_driver="pi", reviewer_driver="pi"),
        driver_registry=registry,
        project_slug="demo-proj",
        olympus_home=tmp_path / "olympus_home",
        github_service=github_service,
    )


def test_concurrent_dual_branch_delivery_never_mutates_main_and_avoids_slug_collision(
    tmp_path: Path,
) -> None:
    repo, bare = _init_repo_with_bare_origin(tmp_path)
    main_head_before = _git(["rev-parse", "HEAD"], cwd=repo)

    def _run(req: DriverTurnRequest) -> TurnOutcome:
        if "alpha" in req.user_prompt:
            (req.workspace_path / "alpha.py").write_text("ALPHA = 1\n", encoding="utf-8")
        else:
            (req.workspace_path / "beta.py").write_text("BETA = 2\n", encoding="utf-8")
        return _ok_outcome("done")

    driver = _ScriptedDriver(_run)
    gh = _StubGitHubService()
    orch = _make_orchestrator(tmp_path, repo, driver, gh)
    try:
        # Distinct branches differing only by '-' vs '_' must map to distinct sandbox paths.
        assert orch._branch_worktree_path("feat/a-b") != orch._branch_worktree_path("feat/a_b")

        w1 = orch.spawn_worker(
            WorkerSpec(title="alpha", prompt="implement alpha", write_scope=["alpha.py"]),
            thread_id="thr-1",
        )
        w2 = orch.spawn_worker(
            WorkerSpec(title="beta", prompt="implement beta", write_scope=["beta.py"]),
            thread_id="thr-2",
        )
        orch.check_workers(thread_id="thr-1", worker_ids=[w1.worker_id], wait=True, wait_for="all")
        orch.check_workers(thread_id="thr-2", worker_ids=[w2.worker_id], wait=True, wait_for="all")

        res_a = orch.deliver_worker_branch(
            "thr-1",
            branch_name="feat/alpha",
            commit_message="feat: add alpha",
            worker_ids=[w1.worker_id],
            push=True,
            create_pr=True,
            pr_title="feat: alpha",
            pr_body="Closes #1",
        )
        res_b = orch.deliver_worker_branch(
            "thr-2",
            branch_name="feat/beta",
            commit_message="feat: add beta",
            worker_ids=[w2.worker_id],
            push=True,
            create_pr=True,
            pr_title="feat: beta",
            pr_body="Closes #2",
        )

        assert res_a["committed"] is True
        assert res_a["pushed"] is True
        assert res_a["pr_number"] == 101
        assert res_a["pr_reused"] is False
        assert "alpha.py" in res_a["changed_files"]

        assert res_b["committed"] is True
        assert res_b["pushed"] is True
        assert res_b["pr_number"] == 102
        assert res_b["pr_reused"] is False
        assert "beta.py" in res_b["changed_files"]

        # Main workspace checkout MUST be completely untouched
        assert _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo) == "main"
        assert _git(["rev-parse", "HEAD"], cwd=repo) == main_head_before
        assert _git(["status", "--porcelain"], cwd=repo) == ""
        assert not (repo / "alpha.py").exists()
        assert not (repo / "beta.py").exists()

        # Both branches exist cleanly on the bare origin remote with isolated contents
        assert _git(["show", "refs/heads/feat/alpha:alpha.py"], cwd=bare) == "ALPHA = 1"
        assert _git(["show", "refs/heads/feat/beta:beta.py"], cwd=bare) == "BETA = 2"

        # Idempotent create_pr reuses existing PR #101 without calling create_pr again
        res_a_again = orch.deliver_worker_branch(
            "thr-1",
            branch_name="feat/alpha",
            push=True,
            create_pr=True,
        )
        assert res_a_again["pr_number"] == 101
        assert res_a_again["pr_reused"] is True
        assert len(gh.created_prs) == 2

        # Default branch delivery must fail closed
        for protected in ("main", "master"):
            with pytest.raises(WorkerGuardrailError, match="default branch"):
                orch.deliver_worker_branch("thr-1", branch_name=protected, push=False)
    finally:
        orch.shutdown()


def test_deliver_worker_branch_fast_forwards_real_conflict_merge_commit(tmp_path: Path) -> None:
    repo, bare = _init_repo_with_bare_origin(tmp_path)

    # Create initial feature branch with conflicting change on shared.txt via worker 1
    def _run(req: DriverTurnRequest) -> TurnOutcome:
        if "initial-feature" in req.user_prompt:
            (req.workspace_path / "shared.txt").write_text("feature line\n", encoding="utf-8")
            return _ok_outcome("feature done")
        # Remediation worker: merge origin/main, resolve conflict, commit 2-parent merge commit
        _git(["fetch", "origin"], cwd=req.workspace_path)
        merge_res = subprocess.run(
            ["git", "merge", "origin/main"],
            cwd=str(req.workspace_path),
            capture_output=True,
            text=True,
            env=_git_env(),
            check=False,
        )
        assert merge_res.returncode != 0  # Real merge conflict occurred!
        assert "CONFLICT" in (merge_res.stdout + merge_res.stderr)
        merge_head_chk = subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "MERGE_HEAD"],
            cwd=str(req.workspace_path),
            capture_output=True,
            text=True,
            env=_git_env(),
            check=False,
        )
        assert merge_head_chk.returncode == 0
        (req.workspace_path / "shared.txt").write_text(
            "main line\nfeature line\n", encoding="utf-8"
        )
        _git(["add", "shared.txt"], cwd=req.workspace_path)
        _git(["commit", "-m", "merge origin/main and resolve conflict"], cwd=req.workspace_path)
        # Also leave a small uncommitted follow-up edit to verify commit + dirty combo
        (req.workspace_path / "post_merge_note.txt").write_text("verified\n", encoding="utf-8")
        return _ok_outcome("conflict resolved")

    driver = _ScriptedDriver(_run)
    gh = _StubGitHubService()
    orch = _make_orchestrator(tmp_path, repo, driver, gh)
    try:
        w1 = orch.spawn_worker(
            WorkerSpec(title="feat", prompt="initial-feature", write_scope=["shared.txt"]),
            thread_id="thr-c",
        )
        orch.check_workers(thread_id="thr-c", worker_ids=[w1.worker_id], wait=True, wait_for="all")
        d1 = orch.deliver_worker_branch(
            "thr-c",
            branch_name="feat/merge-test",
            commit_message="feat: update shared",
            worker_ids=[w1.worker_id],
            push=True,
        )
        assert d1["pushed"] is True

        # Advance main + origin/main with a conflicting change on shared.txt
        (repo / "shared.txt").write_text("main line\n", encoding="utf-8")
        _git(["commit", "-am", "main conflicting change"], cwd=repo)
        _git(["push", "origin", "main"], cwd=repo)

        # Spawn remediation worker branched from feat/merge-test
        w_fix = orch.spawn_worker(
            WorkerSpec(
                title="resolve-conflict",
                prompt="merge origin/main",
                base_ref="feat/merge-test",
                write_scope=[],
                strict_scope=False,
            ),
            thread_id="thr-c",
        )
        orch.check_workers(
            thread_id="thr-c", worker_ids=[w_fix.worker_id], wait=True, wait_for="all"
        )

        d2 = orch.deliver_worker_branch(
            "thr-c",
            branch_name="feat/merge-test",
            commit_message="chore: add post-merge note",
            worker_ids=[w_fix.worker_id],
            push=True,
        )
        assert d2["pushed"] is True
        branch_wt = Path(d2["branch_worktree_path"])
        # HEAD~1 is the real 2-parent merge commit preserved by git merge --ff-only!
        parents_line = _git(["rev-list", "--parents", "-n", "1", "HEAD~1"], cwd=branch_wt)
        assert len(parents_line.split()) == 3
        assert (
            _git(["show", "refs/heads/feat/merge-test:shared.txt"], cwd=bare)
            == "main line\nfeature line"
        )
        assert _git(["show", "refs/heads/feat/merge-test:post_merge_note.txt"], cwd=bare) == (
            "verified"
        )
    finally:
        orch.shutdown()


def test_branch_local_fast_checks_and_independent_verification_isolation(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_bare_origin(tmp_path)

    def _run(req: DriverTurnRequest) -> TurnOutcome:
        if req.actor.startswith("hermes_verifier"):
            # Verifier must inspect the isolated branch worktree where feature_only.txt exists
            assert (req.workspace_path / "feature_only.txt").exists()
            assert "feature_only.txt" in req.user_prompt
            evidence_dir = Path(req.write_scope[0])
            evidence_dir.mkdir(parents=True, exist_ok=True)
            evidence_file = evidence_dir / "check.log"
            evidence_file.write_text("feature_only.txt present\n", encoding="utf-8")
            payload = {
                "verdict": "pass",
                "summary": "Branch worktree verified cleanly.",
                "items": [
                    {
                        "item_id": "ac-1",
                        "source": "acceptance_spec",
                        "title": "branch file present",
                        "status": "passed",
                        "evidence_ref": str(evidence_file),
                        "observed": "feature_only.txt exists in isolated branch worktree",
                    }
                ],
                "findings": [],
                "artifact_paths": [str(evidence_file)],
            }
            return _ok_outcome(json.dumps(payload))
        (req.workspace_path / "feature_only.txt").write_text("ok-from-branch\n", encoding="utf-8")
        return _ok_outcome("built")

    driver = _ScriptedDriver(_run)
    gh = _StubGitHubService()
    orch = _make_orchestrator(tmp_path, repo, driver, gh)
    try:
        w = orch.spawn_worker(
            WorkerSpec(title="build", prompt="build feature", write_scope=["feature_only.txt"]),
            thread_id="thr-v",
        )
        orch.check_workers(thread_id="thr-v", worker_ids=[w.worker_id], wait=True, wait_for="all")
        orch.deliver_worker_branch(
            "thr-v",
            branch_name="feat/isolated-verify",
            commit_message="feat: add feature_only",
            worker_ids=[w.worker_id],
            push=False,
        )

        # Mutual exclusion guardrail
        with pytest.raises(WorkerGuardrailError, match="Cannot specify both"):
            orch.run_local_fast_checks(
                "thr-v", worker_id=w.worker_id, branch_name="feat/isolated-verify"
            )
        with pytest.raises(WorkerGuardrailError, match="does not exist"):
            orch.run_local_fast_checks("thr-v", branch_name="feat/missing")

        # Fast check executes inside pr_sandboxes worktree and sees feature_only.txt
        check_spec = FastCheckSpec(
            name="verify-branch-file",
            command="test -f feature_only.txt",
        )
        fast_report = orch.run_local_fast_checks(
            "thr-v",
            branch_name="feat/isolated-verify",
            extra_checks=[check_spec],
        )
        assert fast_report.passed is True
        assert not (repo / "feature_only.txt").exists()

        # Independent verification targets the isolated branch worktree
        verify_res = orch.run_independent_verification(
            "thr-v",
            branch_name="feat/isolated-verify",
            risk_tier="light",
        )
        assert verify_res["verdict"] == "pass"
        assert not (repo / "feature_only.txt").exists()
    finally:
        orch.shutdown()


def test_pr_remediation_two_round_idempotent_stop_loss(tmp_path: Path) -> None:
    repo, bare = _init_repo_with_bare_origin(tmp_path)
    step = [0]

    def _run(req: DriverTurnRequest) -> TurnOutcome:
        step[0] += 1
        (req.workspace_path / "app.py").write_text(f"VERSION = {step[0]}\n", encoding="utf-8")
        return _ok_outcome(f"v{step[0]}")

    driver = _ScriptedDriver(_run)
    gh = _StubGitHubService()
    orch = _make_orchestrator(tmp_path, repo, driver, gh)
    try:
        # Initial delivery (sha0) + PR #101
        w0 = orch.spawn_worker(
            WorkerSpec(title="v1", prompt="v1", write_scope=["app.py"]),
            thread_id="thr-s",
        )
        orch.check_workers(thread_id="thr-s", worker_ids=[w0.worker_id], wait=True, wait_for="all")
        d0 = orch.deliver_worker_branch(
            "thr-s",
            branch_name="feat/stoploss",
            commit_message="feat: v1",
            worker_ids=[w0.worker_id],
            push=True,
            create_pr=True,
            pr_title="feat: stoploss",
        )
        sha0 = d0["head_sha"]
        assert d0["pr_number"] == 101
        assert d0["remediation_round"] == 0

        # Watch #1 & #2 on SAME sha0 -> must stay idempotent at remediation_round=0
        for _ in range(2):
            gh.watch_queue.append(
                PullRequestWatchResult(
                    pr_number=101,
                    pr_url="https://github.com/kyrie21z/Olympus4SWE/pull/101",
                    head_ref="feat/stoploss",
                    base_ref="main",
                    head_sha=sha0,
                    status="failed",
                    checks_summary=PullRequestChecksSummary(failed=1, total=1, state="failed"),
                    summary="pytest failed",
                )
            )
            w_res = orch.watch_pr_ci("thr-s", pr_number=101)
            assert w_res["remediation_round"] == 0
            assert w_res["max_remediation_rounds"] == MAX_PR_REMEDIATION_ROUNDS
            assert w_res["remediation_allowed"] is True
            assert w_res["escalation_required"] is False

        # Remediation round 1 -> push sha1
        w1 = orch.spawn_worker(
            WorkerSpec(
                title="fix-1",
                prompt="fix-1",
                base_ref="feat/stoploss",
                write_scope=["app.py"],
            ),
            thread_id="thr-s",
        )
        orch.check_workers(thread_id="thr-s", worker_ids=[w1.worker_id], wait=True, wait_for="all")
        d1 = orch.deliver_worker_branch(
            "thr-s",
            branch_name="feat/stoploss",
            commit_message="fix: round 1",
            worker_ids=[w1.worker_id],
            push=True,
        )
        sha1 = d1["head_sha"]
        assert sha1 != sha0
        assert d1["remediation_round"] == 1

        # Watch on sha1 twice -> stays at round 1
        for _ in range(2):
            gh.watch_queue.append(
                PullRequestWatchResult(
                    pr_number=101,
                    pr_url="https://github.com/kyrie21z/Olympus4SWE/pull/101",
                    head_ref="feat/stoploss",
                    base_ref="main",
                    head_sha=sha1,
                    status="failed",
                    checks_summary=PullRequestChecksSummary(failed=1, total=1, state="failed"),
                    summary="mypy failed",
                )
            )
            w_res1 = orch.watch_pr_ci("thr-s", pr_number=101)
            assert w_res1["remediation_round"] == 1
            assert w_res1["remediation_allowed"] is True
            assert w_res1["escalation_required"] is False

        # Remediation round 2 -> push sha2
        w2 = orch.spawn_worker(
            WorkerSpec(
                title="fix-2",
                prompt="fix-2",
                base_ref="feat/stoploss",
                write_scope=["app.py"],
            ),
            thread_id="thr-s",
        )
        orch.check_workers(thread_id="thr-s", worker_ids=[w2.worker_id], wait=True, wait_for="all")
        d2 = orch.deliver_worker_branch(
            "thr-s",
            branch_name="feat/stoploss",
            commit_message="fix: round 2",
            worker_ids=[w2.worker_id],
            push=True,
        )
        sha2 = d2["head_sha"]
        assert d2["remediation_round"] == 2

        # Watch on sha2 -> conflicting -> escalation_required=True!
        gh.watch_queue.append(
            PullRequestWatchResult(
                pr_number=101,
                pr_url="https://github.com/kyrie21z/Olympus4SWE/pull/101",
                head_ref="feat/stoploss",
                base_ref="main",
                head_sha=sha2,
                status="conflicting",
                mergeable="CONFLICTING",
                merge_state_status="DIRTY",
                checks_summary=PullRequestChecksSummary(),
                conflict_info=PullRequestConflictInfo(
                    base_ref="main",
                    head_ref="feat/stoploss",
                    mergeable="CONFLICTING",
                    merge_state_status="DIRTY",
                    conflicting_files=["app.py"],
                    summary="conflict on app.py",
                ),
                summary="conflict on app.py",
            )
        )
        w_res2 = orch.watch_pr_ci("thr-s", pr_number=101)
        assert w_res2["remediation_round"] == 2
        assert w_res2["remediation_allowed"] is False
        assert w_res2["escalation_required"] is True

        # Round 3 push MUST be blocked BEFORE pushing to origin!
        w3 = orch.spawn_worker(
            WorkerSpec(
                title="fix-3",
                prompt="fix-3",
                base_ref="feat/stoploss",
                write_scope=["app.py"],
            ),
            thread_id="thr-s",
        )
        orch.check_workers(thread_id="thr-s", worker_ids=[w3.worker_id], wait=True, wait_for="all")
        with pytest.raises(WorkerGuardrailError, match="stop-loss"):
            orch.deliver_worker_branch(
                "thr-s",
                branch_name="feat/stoploss",
                commit_message="fix: round 3 forbidden",
                worker_ids=[w3.worker_id],
                push=True,
            )
        # Confirm origin remote still points to sha2 (push did NOT happen!)
        remote_sha = _git(["rev-parse", "refs/heads/feat/stoploss"], cwd=bare)
        assert remote_sha == sha2
    finally:
        orch.shutdown()


def test_hermes_toolkit_exposes_and_executes_pr_delivery_and_watch_tools(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_bare_origin(tmp_path)

    def _run(req: DriverTurnRequest) -> TurnOutcome:
        (req.workspace_path / "feature.py").write_text("X = 42\n", encoding="utf-8")
        return _ok_outcome("ok")

    driver = _ScriptedDriver(_run)
    gh = _StubGitHubService()
    orch = _make_orchestrator(tmp_path, repo, driver, gh)
    try:
        assert {"deliver_worker_branch", "watch_pr_ci"} <= _ORCHESTRATOR_CONTROL_TOOLS
        specs = build_hermes_orchestrator_specs()
        assert "deliver_worker_branch" in specs
        assert "watch_pr_ci" in specs
        assert "branch_name" in specs["run_local_fast_checks"].parameters["properties"]
        assert "branch_name" in specs["run_independent_verification"].parameters["properties"]
        assert "deliver_worker_branch" in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM
        assert "watch_pr_ci" in _HERMES_ORCHESTRATOR_PROMPT_ADDENDUM

        tk = HermesToolkit(
            store=orch.store,
            catalog={},
            run_dispatcher=lambda req: None,  # type: ignore[arg-type,return-value]
            workspace_root=repo,
            thread_id="thr-mcp",
            worker_orchestrator=orch,
        )
        tool_names = {s.name for s in tk.tool_specs()}
        assert {"deliver_worker_branch", "watch_pr_ci"} <= tool_names

        w = orch.spawn_worker(
            WorkerSpec(title="feat", prompt="add feature", write_scope=["feature.py"]),
            thread_id="thr-mcp",
        )
        orch.check_workers(
            thread_id="thr-mcp", worker_ids=[w.worker_id], wait=True, wait_for="all"
        )

        deliver_out = json.loads(
            tk.execute(
                "deliver_worker_branch",
                {
                    "branch_name": "feat/mcp-delivery",
                    "commit_message": "feat: via mcp",
                    "worker_ids": [w.worker_id],
                    "push": True,
                    "create_pr": True,
                    "pr_title": "feat: mcp delivery",
                },
            )
        )
        assert deliver_out["pr_number"] == 101
        assert deliver_out["pushed"] is True

        fast_out = json.loads(
            tk.execute(
                "run_local_fast_checks",
                {
                    "branch_name": "feat/mcp-delivery",
                    "extra_checks": [{"name": "exists", "command": "test -f feature.py"}],
                },
            )
        )
        assert fast_out["passed"] is True

        gh.watch_queue.append(
            PullRequestWatchResult(
                pr_number=101,
                pr_url=deliver_out["pr_url"],
                head_ref="feat/mcp-delivery",
                base_ref="main",
                head_sha=deliver_out["head_sha"],
                status="passed",
                mergeable="MERGEABLE",
                merge_state_status="CLEAN",
                checks_summary=PullRequestChecksSummary(passed=3, total=3, state="passed"),
                summary="all checks green",
            )
        )
        watch_out = json.loads(
            tk.execute(
                "watch_pr_ci",
                {
                    "pr_number": 101,
                    "branch_name": "feat/mcp-delivery",
                    "poll_interval_s": 2.5,
                    "timeout_s": 30.0,
                },
            )
        )
        assert watch_out["status"] == "passed"
        assert watch_out["remediation_allowed"] is False
        assert watch_out["escalation_required"] is False

        # Spec-only workspace mode blocks deliver_worker_branch
        spec_tk = HermesToolkit(
            store=orch.store,
            catalog={},
            run_dispatcher=lambda req: None,  # type: ignore[arg-type,return-value]
            workspace_root=repo,
            default_workspace_mode="spec_only",
            thread_id="thr-mcp",
            worker_orchestrator=orch,
        )
        err_out = spec_tk.execute("deliver_worker_branch", {"branch_name": "feat/blocked"})
        assert err_out.startswith("Error:")
        assert "spec_only" in err_out
    finally:
        orch.shutdown()


def test_deliver_worker_branch_enforces_diff_gate_on_committed_and_dirty_changes(
    tmp_path: Path,
) -> None:
    """F1: has_commits=True enforces DiffGate on commits, merge commits, symlinks, & dirty edits."""
    repo, _ = _init_repo_with_bare_origin(tmp_path)
    vault_secret = tmp_path / "state" / "verification_vault" / "secret.txt"
    vault_secret.parent.mkdir(parents=True, exist_ok=True)
    vault_secret.write_text("holdout-secret\n", encoding="utf-8")

    def _run(req: DriverTurnRequest) -> TurnOutcome:
        if "seed-branch" in req.user_prompt:
            (req.workspace_path / "shared.txt").write_text("branch v1\n", encoding="utf-8")
            return _ok_outcome("seeded")
        if "commit-forbidden" in req.user_prompt:
            (req.workspace_path / "secrets.env").write_text("API_KEY=123\n", encoding="utf-8")
            _git(["add", "secrets.env"], cwd=req.workspace_path)
            _git(["commit", "-m", "sneak forbidden"], cwd=req.workspace_path)
            return _ok_outcome("committed forbidden")
        if "commit-out-of-scope" in req.user_prompt:
            (req.workspace_path / "other.py").write_text("X = 1\n", encoding="utf-8")
            _git(["add", "other.py"], cwd=req.workspace_path)
            _git(["commit", "-m", "out of scope"], cwd=req.workspace_path)
            return _ok_outcome("committed out of scope")
        if "commit-symlink" in req.user_prompt:
            os.symlink(str(vault_secret), req.workspace_path / "shared_link")
            _git(["add", "shared_link"], cwd=req.workspace_path)
            _git(["commit", "-m", "commit escaping symlink"], cwd=req.workspace_path)
            return _ok_outcome("committed symlink")
        if "commit-plus-dirty-oob" in req.user_prompt:
            (req.workspace_path / "shared.txt").write_text("branch v2\n", encoding="utf-8")
            _git(["add", "shared.txt"], cwd=req.workspace_path)
            _git(["commit", "-m", "valid commit"], cwd=req.workspace_path)
            (req.workspace_path / "dirty_oob.py").write_text("LEAK = 1\n", encoding="utf-8")
            return _ok_outcome("commit plus dirty oob")
        if "merge-clean-strict" in req.user_prompt:
            _git(["fetch", "origin"], cwd=req.workspace_path)
            merge_res = subprocess.run(
                ["git", "merge", "origin/main"],
                cwd=str(req.workspace_path),
                capture_output=True,
                text=True,
                env=_git_env(),
                check=False,
            )
            assert merge_res.returncode != 0
            assert "CONFLICT" in (merge_res.stdout + merge_res.stderr)
            (req.workspace_path / "shared.txt").write_text(
                "main v2\nbranch v1\n", encoding="utf-8"
            )
            _git(["add", "shared.txt"], cwd=req.workspace_path)
            _git(["commit", "-m", "resolve conflict cleanly"], cwd=req.workspace_path)
            return _ok_outcome("clean merge")
        raise AssertionError(f"Unexpected prompt: {req.user_prompt}")

    driver = _ScriptedDriver(_run)
    gh = _StubGitHubService()
    orch = _make_orchestrator(tmp_path, repo, driver, gh)
    try:
        # Seed feat/f1-gate branch at v1
        w0 = orch.spawn_worker(
            WorkerSpec(title="seed", prompt="seed-branch", write_scope=["shared.txt"]),
            thread_id="thr-f1",
        )
        orch.check_workers(thread_id="thr-f1", worker_ids=[w0.worker_id], wait=True, wait_for="all")
        d0 = orch.deliver_worker_branch(
            "thr-f1",
            branch_name="feat/f1-gate",
            commit_message="feat: seed",
            worker_ids=[w0.worker_id],
            push=True,
        )
        branch_wt = Path(d0["branch_worktree_path"])
        head_after_seed = d0["head_sha"]

        # 1. Committed forbidden file is rejected BEFORE mutating branch_wt
        w_forb = orch.spawn_worker(
            WorkerSpec(
                title="forb",
                prompt="commit-forbidden",
                base_ref="feat/f1-gate",
                write_scope=["shared.txt"],
            ),
            thread_id="thr-f1",
        )
        orch.check_workers(
            thread_id="thr-f1", worker_ids=[w_forb.worker_id], wait=True, wait_for="all"
        )
        with pytest.raises(WorkerGuardrailError, match="Diff Gate rejected"):
            orch.deliver_worker_branch(
                "thr-f1",
                branch_name="feat/f1-gate",
                worker_ids=[w_forb.worker_id],
                forbidden_globs=["*.env"],
                push=False,
            )
        assert _git(["rev-parse", "HEAD"], cwd=branch_wt) == head_after_seed

        # 2. Committed out-of-scope file is rejected under strict_scope=True
        w_oob = orch.spawn_worker(
            WorkerSpec(
                title="oob",
                prompt="commit-out-of-scope",
                base_ref="feat/f1-gate",
                write_scope=["shared.txt"],
            ),
            thread_id="thr-f1",
        )
        orch.check_workers(
            thread_id="thr-f1", worker_ids=[w_oob.worker_id], wait=True, wait_for="all"
        )
        with pytest.raises(WorkerGuardrailError, match="Diff Gate rejected"):
            orch.deliver_worker_branch(
                "thr-f1",
                branch_name="feat/f1-gate",
                worker_ids=[w_oob.worker_id],
                strict_scope=True,
                push=False,
            )
        assert _git(["rev-parse", "HEAD"], cwd=branch_wt) == head_after_seed

        # 3. Committed escaping symlink targeting holdout vault is rejected
        w_sym = orch.spawn_worker(
            WorkerSpec(
                title="sym",
                prompt="commit-symlink",
                base_ref="feat/f1-gate",
                write_scope=["shared_link"],
            ),
            thread_id="thr-f1",
        )
        orch.check_workers(
            thread_id="thr-f1", worker_ids=[w_sym.worker_id], wait=True, wait_for="all"
        )
        with pytest.raises(WorkerGuardrailError, match="symlink"):
            orch.deliver_worker_branch(
                "thr-f1",
                branch_name="feat/f1-gate",
                worker_ids=[w_sym.worker_id],
                strict_scope=True,
                push=False,
            )
        assert _git(["rev-parse", "HEAD"], cwd=branch_wt) == head_after_seed

        # 4. Valid commit + leftover uncommitted out-of-scope dirty file is rejected BEFORE merge
        w_dirty = orch.spawn_worker(
            WorkerSpec(
                title="dirty",
                prompt="commit-plus-dirty-oob",
                base_ref="feat/f1-gate",
                write_scope=["shared.txt"],
            ),
            thread_id="thr-f1",
        )
        orch.check_workers(
            thread_id="thr-f1", worker_ids=[w_dirty.worker_id], wait=True, wait_for="all"
        )
        with pytest.raises(WorkerGuardrailError, match="Diff Gate rejected"):
            orch.deliver_worker_branch(
                "thr-f1",
                branch_name="feat/f1-gate",
                worker_ids=[w_dirty.worker_id],
                strict_scope=True,
                push=False,
            )
        assert _git(["rev-parse", "HEAD"], cwd=branch_wt) == head_after_seed

        # 5. Valid 2-parent merge commit with upstream-only file outside scope succeeds under strict
        (repo / "shared.txt").write_text("main v2\n", encoding="utf-8")
        (repo / "upstream_only.txt").write_text("from main\n", encoding="utf-8")
        _git(["add", "shared.txt", "upstream_only.txt"], cwd=repo)
        _git(["commit", "-m", "main advances with conflict and upstream file"], cwd=repo)
        _git(["push", "origin", "main"], cwd=repo)

        w_merge = orch.spawn_worker(
            WorkerSpec(
                title="merge",
                prompt="merge-clean-strict",
                base_ref="feat/f1-gate",
                write_scope=["shared.txt"],
            ),
            thread_id="thr-f1",
        )
        orch.check_workers(
            thread_id="thr-f1", worker_ids=[w_merge.worker_id], wait=True, wait_for="all"
        )
        d_merge = orch.deliver_worker_branch(
            "thr-f1",
            branch_name="feat/f1-gate",
            worker_ids=[w_merge.worker_id],
            strict_scope=True,
            push=True,
        )
        assert d_merge["pushed"] is True
        parents_line = _git(["rev-list", "--parents", "-n", "1", "HEAD"], cwd=branch_wt)
        assert len(parents_line.split()) == 3
        assert (branch_wt / "upstream_only.txt").read_text(encoding="utf-8") == "from main\n"
    finally:
        orch.shutdown()


def test_branch_verification_blocks_escaping_holdout_symlink(tmp_path: Path) -> None:
    """F2: Escaping holdout symlink inside pr_sandboxes/<slug> fails fast-checks & verification."""
    repo, _ = _init_repo_with_bare_origin(tmp_path)
    verifier_invoked = [False]

    def _run(req: DriverTurnRequest) -> TurnOutcome:
        if req.actor.startswith("hermes_verifier"):
            verifier_invoked[0] = True
            return _ok_outcome("{}")
        (req.workspace_path / "feature.txt").write_text("ok\n", encoding="utf-8")
        return _ok_outcome("done")

    driver = _ScriptedDriver(_run)
    gh = _StubGitHubService()
    orch = _make_orchestrator(tmp_path, repo, driver, gh)
    try:
        orch.holdout_vault.ensure_layout()
        w = orch.spawn_worker(
            WorkerSpec(title="feat", prompt="build", write_scope=["feature.txt"]),
            thread_id="thr-f2",
        )
        orch.check_workers(thread_id="thr-f2", worker_ids=[w.worker_id], wait=True, wait_for="all")
        delivered = orch.deliver_worker_branch(
            "thr-f2",
            branch_name="feat/symlink-verify",
            commit_message="feat: base",
            worker_ids=[w.worker_id],
            push=False,
        )
        branch_wt = Path(delivered["branch_worktree_path"])

        # Plant an escaping symlink inside pr_sandboxes/<slug> pointing to holdout_vault.root
        os.symlink(str(orch.holdout_vault.root), branch_wt / "vault_leak")

        with pytest.raises(WorkerGuardrailError, match="symlink"):
            orch.run_local_fast_checks(
                "thr-f2",
                branch_name="feat/symlink-verify",
                extra_checks=[FastCheckSpec(name="noop", command="true")],
            )

        with pytest.raises(WorkerGuardrailError, match="symlink"):
            orch.run_independent_verification(
                "thr-f2",
                branch_name="feat/symlink-verify",
                risk_tier="light",
            )
        assert verifier_invoked[0] is False
    finally:
        orch.shutdown()


def test_pr_remediation_stop_loss_atomic_timeout_locked_and_sqlite_hydrated(
    tmp_path: Path,
) -> None:
    """F3a/F3b/F3c: Stop-loss blocks pre-mutation, survives timeout, and hydrates from SQLite."""
    repo, bare = _init_repo_with_bare_origin(tmp_path)
    step = [0]

    def _run(req: DriverTurnRequest) -> TurnOutcome:
        step[0] += 1
        (req.workspace_path / "app.py").write_text(f"VERSION = {step[0]}\n", encoding="utf-8")
        return _ok_outcome(f"v{step[0]}")

    driver = _ScriptedDriver(_run)
    gh = _StubGitHubService()
    orch = _make_orchestrator(tmp_path, repo, driver, gh)
    try:
        # Initial PR (sha0)
        w0 = orch.spawn_worker(
            WorkerSpec(title="v0", prompt="v0", write_scope=["app.py"]),
            thread_id="thr-f3",
        )
        orch.check_workers(thread_id="thr-f3", worker_ids=[w0.worker_id], wait=True, wait_for="all")
        d0 = orch.deliver_worker_branch(
            "thr-f3",
            branch_name="feat/f3-stoploss",
            commit_message="feat: v0",
            worker_ids=[w0.worker_id],
            push=True,
            create_pr=True,
            pr_title="feat: f3 stoploss",
        )
        branch_wt = Path(d0["branch_worktree_path"])
        sha0 = d0["head_sha"]

        gh.watch_queue.append(
            PullRequestWatchResult(
                pr_number=101,
                pr_url=d0["pr_url"],
                head_ref="feat/f3-stoploss",
                base_ref="main",
                head_sha=sha0,
                status="failed",
                checks_summary=PullRequestChecksSummary(failed=1, total=1, state="failed"),
                summary="failed 0",
            )
        )
        orch.watch_pr_ci("thr-f3", pr_number=101)

        # Round 1
        w1 = orch.spawn_worker(
            WorkerSpec(
                title="v1", prompt="v1", base_ref="feat/f3-stoploss", write_scope=["app.py"]
            ),
            thread_id="thr-f3",
        )
        orch.check_workers(thread_id="thr-f3", worker_ids=[w1.worker_id], wait=True, wait_for="all")
        d1 = orch.deliver_worker_branch(
            "thr-f3",
            branch_name="feat/f3-stoploss",
            commit_message="fix: round 1",
            worker_ids=[w1.worker_id],
            push=True,
        )
        assert d1["remediation_round"] == 1
        gh.watch_queue.append(
            PullRequestWatchResult(
                pr_number=101,
                pr_url=d0["pr_url"],
                head_ref="feat/f3-stoploss",
                base_ref="main",
                head_sha=d1["head_sha"],
                status="failed",
                checks_summary=PullRequestChecksSummary(failed=1, total=1, state="failed"),
                summary="failed 1",
            )
        )
        orch.watch_pr_ci("thr-f3", pr_number=101)

        # Round 2
        w2 = orch.spawn_worker(
            WorkerSpec(
                title="v2", prompt="v2", base_ref="feat/f3-stoploss", write_scope=["app.py"]
            ),
            thread_id="thr-f3",
        )
        orch.check_workers(thread_id="thr-f3", worker_ids=[w2.worker_id], wait=True, wait_for="all")
        d2 = orch.deliver_worker_branch(
            "thr-f3",
            branch_name="feat/f3-stoploss",
            commit_message="fix: round 2",
            worker_ids=[w2.worker_id],
            push=True,
        )
        sha2 = d2["head_sha"]
        assert d2["remediation_round"] == 2
        gh.watch_queue.append(
            PullRequestWatchResult(
                pr_number=101,
                pr_url=d0["pr_url"],
                head_ref="feat/f3-stoploss",
                base_ref="main",
                head_sha=sha2,
                status="failed",
                checks_summary=PullRequestChecksSummary(failed=1, total=1, state="failed"),
                summary="failed 2",
            )
        )
        w_res2 = orch.watch_pr_ci("thr-f3", pr_number=101)
        assert w_res2["remediation_round"] == 2
        assert w_res2["escalation_required"] is True

        # F3b: Intermediate timeout after 2 remediation rounds must NOT unlock stop-loss!
        gh.watch_queue.append(
            PullRequestWatchResult(
                pr_number=101,
                pr_url=d0["pr_url"],
                head_ref="feat/f3-stoploss",
                base_ref="main",
                head_sha=sha2,
                status="timeout",
                checks_summary=PullRequestChecksSummary(pending=1, total=1, state="pending"),
                summary="timed out waiting for checks",
            )
        )
        w_timeout = orch.watch_pr_ci("thr-f3", pr_number=101)
        assert w_timeout["status"] == "timeout"
        assert w_timeout["remediation_round"] == 2
        assert w_timeout["remediation_allowed"] is False
        assert w_timeout["escalation_required"] is True

        # F3a: Round 3 push MUST fail BEFORE mutating branch_wt (HEAD & working tree untouched!)
        w3 = orch.spawn_worker(
            WorkerSpec(
                title="v3", prompt="v3", base_ref="feat/f3-stoploss", write_scope=["app.py"]
            ),
            thread_id="thr-f3",
        )
        orch.check_workers(thread_id="thr-f3", worker_ids=[w3.worker_id], wait=True, wait_for="all")
        app_before = (branch_wt / "app.py").read_text(encoding="utf-8")
        with pytest.raises(WorkerGuardrailError, match="stop-loss"):
            orch.deliver_worker_branch(
                "thr-f3",
                branch_name="feat/f3-stoploss",
                commit_message="fix: round 3 forbidden",
                worker_ids=[w3.worker_id],
                push=True,
            )
        assert _git(["rev-parse", "HEAD"], cwd=branch_wt) == sha2
        assert _git(["status", "--porcelain"], cwd=branch_wt) == ""
        assert (branch_wt / "app.py").read_text(encoding="utf-8") == app_before
        assert _git(["rev-parse", "refs/heads/feat/f3-stoploss"], cwd=bare) == sha2
    finally:
        orch.shutdown()

    # F3c: Fresh WorkerOrchestrator instance on the SAME RunStore hydrates stop-loss from SQLite!
    orch2 = _make_orchestrator(tmp_path, repo, driver, gh)
    try:
        # Watch on fresh orchestrator preserves remediation_round==2 and escalation_required==True
        gh.watch_queue.append(
            PullRequestWatchResult(
                pr_number=101,
                pr_url="https://github.com/kyrie21z/Olympus4SWE/pull/101",
                head_ref="feat/f3-stoploss",
                base_ref="main",
                head_sha=sha2,
                status="timeout",
                checks_summary=PullRequestChecksSummary(pending=1, total=1, state="pending"),
                summary="still pending after restart",
            )
        )
        w_restarted = orch2.watch_pr_ci("thr-f3", pr_number=101)
        assert w_restarted["remediation_round"] == 2
        assert w_restarted["remediation_allowed"] is False
        assert w_restarted["escalation_required"] is True

        # And a fresh orchestrator with zero prior watch calls also blocks deliver_worker_branch!
        orch3 = _make_orchestrator(tmp_path, repo, driver, gh)
        try:
            w4 = orch3.spawn_worker(
                WorkerSpec(
                    title="v4", prompt="v4", base_ref="feat/f3-stoploss", write_scope=["app.py"]
                ),
                thread_id="thr-f3",
            )
            orch3.check_workers(
                thread_id="thr-f3", worker_ids=[w4.worker_id], wait=True, wait_for="all"
            )
            with pytest.raises(WorkerGuardrailError, match="stop-loss"):
                orch3.deliver_worker_branch(
                    "thr-f3",
                    branch_name="feat/f3-stoploss",
                    commit_message="fix: round 3 after restart",
                    worker_ids=[w4.worker_id],
                    push=True,
                )
            assert _git(["rev-parse", "HEAD"], cwd=branch_wt) == sha2
            assert _git(["status", "--porcelain"], cwd=branch_wt) == ""
        finally:
            orch3.shutdown()
    finally:
        orch2.shutdown()

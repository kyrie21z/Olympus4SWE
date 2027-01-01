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


def _git(args: list[str], cwd: Path) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test Bot",
        "GIT_AUTHOR_EMAIL": "bot@test.local",
        "GIT_COMMITTER_NAME": "Test Bot",
        "GIT_COMMITTER_EMAIL": "bot@test.local",
        "GIT_TERMINAL_PROMPT": "0",
    }
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return res.stdout.strip()


def _init_repo_with_bare_origin(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    repo = tmp_path / "workspace"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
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
            check=False,
        )
        assert merge_res.returncode != 0  # Real merge conflict occurred!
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

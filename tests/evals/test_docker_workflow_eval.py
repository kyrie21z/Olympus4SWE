"""Unit tests for the local Docker workflow A/B evaluator."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.evals.benchmarks.docker_workflow_eval import (
    DockerBenchmarkTask,
    DockerWorkflowEvaluator,
    EvalRunOptions,
    ModelPricing,
    TrialResult,
    WorkflowArmSpec,
    build_node_trace_command,
    build_patch_capture_command,
    build_session_start_command,
    classify_failure,
    discover_tasks,
    load_key_ledger_pricing,
    main,
    parse_node_trace_stdout,
    parse_reward_text,
    render_scorecard_markdown,
    summarize_scorecard,
    write_scorecard_artifacts,
)
from tests.evals.benchmarks.local_docker_judge import DockerCli
from tests.evals.benchmarks.token_usage import BUDGET_SETTLED_DB_MARKER, zero_token_usage


def _make_task(
    root: Path,
    name: str,
    *,
    category: str = "debugging",
    difficulty: str = "medium",
    image: str = "example/bench:latest",
    instruction: str = "Fix the bug in module foo.",
    with_hillclimb: bool = False,
) -> Path:
    task_dir = root / name
    (task_dir / "tests").mkdir(parents=True)
    (task_dir / "instruction.md").write_text(instruction, encoding="utf-8")
    (task_dir / "tests" / "test.sh").write_text("#!/bin/bash\necho 1 > /logs/verifier/reward.txt\n")
    (task_dir / "task.toml").write_text(
        f"""
[metadata]
category = "{category}"
difficulty = "{difficulty}"
language = "python"

[agent]
timeout_sec = 300

[verifier]
timeout_sec = 120

[environment]
docker_image = "{image}"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    if with_hillclimb:
        (task_dir / "hillclimb_config.json").write_text(
            json.dumps({"benchmark_command": "pytest -q", "direction": "minimize"}),
            encoding="utf-8",
        )
    return task_dir


def _make_source_checkout(root: Path) -> Path:
    src = root / "olympus-src"
    (src / "src" / "olympus").mkdir(parents=True)
    (src / "pyproject.toml").write_text('[project]\nname = "olympus4swe"\n', encoding="utf-8")
    (src / "src" / "olympus" / "__init__.py").write_text("", encoding="utf-8")
    return src


class _FakeDockerRunner:
    """In-memory stub for ``subprocess.run`` driven by ``DockerCli``."""

    def __init__(
        self,
        *,
        envelope_by_workflow: dict[str, dict[str, Any]],
        reward_by_workflow: dict[str, str],
        patch_by_workflow: dict[str, str] | None = None,
        db_budget_by_workflow: dict[str, list[Any]] | None = None,
        trace_events: list[dict[str, Any]] | None = None,
        timeout_workflows: set[str] | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self.envelope_by_workflow = envelope_by_workflow
        self.reward_by_workflow = reward_by_workflow
        self.patch_by_workflow = patch_by_workflow or {}
        self.db_budget_by_workflow = db_budget_by_workflow or {}
        self.trace_events = trace_events or []
        self.timeout_workflows = timeout_workflows or set()
        self._active_workflow = "unknown"

    def __call__(
        self,
        argv: list[str],
        *,
        input: Any = None,
        capture_output: bool = True,
        text: bool = True,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        sub = argv[1] if len(argv) > 1 else ""
        if sub == "run":
            return subprocess.CompletedProcess(argv, 0, stdout="cid-123\n", stderr="")
        if sub in {"cp", "rm"}:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if sub == "exec":
            cmd = argv[-1]
            if cmd == "true":
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if "tar -xzf" in cmd:
                return subprocess.CompletedProcess(
                    argv, 0, stdout="/opt/olympus/venv/bin/olympus\n", stderr=""
                )
            if "rev-parse HEAD" in cmd:
                return subprocess.CompletedProcess(argv, 0, stdout="deadbeef\n", stderr="")
            if "find $EXISTING" in cmd or "for d in /app" in cmd:
                return subprocess.CompletedProcess(argv, 0, stdout="/app\n", stderr="")
            if " session start " in cmd:
                for wf in self.envelope_by_workflow:
                    if f"--workflow {wf}" in cmd or f"--workflow '{wf}'" in cmd:
                        self._active_workflow = wf
                        break
                if self._active_workflow in self.timeout_workflows:
                    raise subprocess.TimeoutExpired(argv, timeout or 10)
                env = self.envelope_by_workflow[self._active_workflow]
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(env), stderr="")
            if BUDGET_SETTLED_DB_MARKER in cmd:
                payload = self.db_budget_by_workflow.get(self._active_workflow)
                stdout = json.dumps(payload) if payload else ""
                return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")
            if "# OLYMPUS_NODE_TRACE" in cmd:
                return subprocess.CompletedProcess(
                    argv, 0, stdout=json.dumps(self.trace_events), stderr=""
                )
            if "--no-pager diff" in cmd:
                patch = self.patch_by_workflow.get(
                    self._active_workflow,
                    "diff --git a/foo.py b/foo.py\n--- a/foo.py\n+++ b/foo.py\n"
                    "@@ -1 +1 @@\n-old\n+new\n",
                )
                return subprocess.CompletedProcess(argv, 0, stdout=patch, stderr="")
            if "bash /tests/test.sh" in cmd:
                reward = self.reward_by_workflow.get(self._active_workflow, "0")
                exit_code = 0 if parse_reward_text(reward) >= 1.0 else 1
                stderr = "" if exit_code == 0 else "AssertionError: expected fixed behavior"
                return subprocess.CompletedProcess(
                    argv, exit_code, stdout="running tests...\n", stderr=stderr
                )
            if "/logs/verifier/reward.txt" in cmd:
                reward = self.reward_by_workflow.get(self._active_workflow, "0")
                return subprocess.CompletedProcess(argv, 0, stdout=f"{reward}\n", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


def test_discover_tasks_filters_and_sorts_deterministically(tmp_path: Path) -> None:
    _make_task(tmp_path, "swebenchpro_b", category="debugging")
    _make_task(tmp_path, "swebenchpro_a", category="debugging")
    _make_task(tmp_path, "deepswe_c", category="feature_request")
    (tmp_path / "not_a_task").mkdir()

    filtered = discover_tasks(tmp_path, categories=["debugging"], prefix="swebenchpro_")
    assert [t.task_id for t in filtered] == ["swebenchpro_a", "swebenchpro_b"]

    limited = discover_tasks(tmp_path, categories=["debugging"], limit=1)
    assert [t.task_id for t in limited] == ["swebenchpro_a"]

    explicit = discover_tasks(tmp_path, task_ids=["deepswe_c", "swebenchpro_b"])
    assert [t.task_id for t in explicit] == ["deepswe_c", "swebenchpro_b"]


def test_workflow_arm_spec_parse_and_extension_hooks() -> None:
    bugfix = WorkflowArmSpec.parse("pstack_bugfix", default_provider="bailian", default_model="m1")
    assert bugfix.label == "pstack_bugfix"
    assert bugfix.workflow == "pstack_bugfix"
    assert bugfix.model == "m1"

    arena = WorkflowArmSpec.parse("arena_fast=pstack_arena@qwen3.8-flash")
    assert arena.label == "arena_fast"
    assert arena.workflow == "pstack_arena"
    assert arena.model == "qwen3.8-flash"

    hill = WorkflowArmSpec.parse(
        "pstack_hillclimb",
        default_hillclimb_config='{"direction":"minimize"}',
    )
    assert hill.hillclimb_config == '{"direction":"minimize"}'
    cmd = build_session_start_command(
        olympus_bin="/opt/olympus/venv/bin/olympus",
        workspace="/app",
        state_dir="/tmp/state",
        arm=WorkflowArmSpec(
            label="hill",
            workflow="pstack_hillclimb",
            provider="bailian",
            model="qwen3.8-flash",
            extra_cli_args=("--thinking", "low"),
        ),
        hillclimb_config_container_path="/tmp/olympus-hillclimb-config.json",
    )
    assert "--workflow pstack_hillclimb" in cmd
    assert "--hillclimb-config /tmp/olympus-hillclimb-config.json" in cmd
    assert "--thinking low" in cmd
    assert "--message \"$MSG\"" in cmd


def test_load_key_ledger_pricing_and_cost_estimation(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        """
pools:
  bailian:
    currency: CNY
    pricing:
      qwen3.8-flash:
        currency: CNY
        input_per_1m: "0.80"
        output_per_1m: "2.70"
        cached_input_per_1m: "0.10"
        cache_write_per_1m: "1.25"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    pricing = load_key_ledger_pricing(cfg)
    assert "qwen3.8-flash" in pricing
    cost = pricing["qwen3.8-flash"].estimate(
        {
            "input_tokens": 1_000_000,
            "output_tokens": 500_000,
            "cache_read_tokens": 2_000_000,
            "cache_write_tokens": 0,
        }
    )
    assert cost == pytest.approx(0.80 + 1.35 + 0.20)


def test_helpers_parse_reward_trace_and_classify() -> None:
    assert parse_reward_text("1\n") == 1.0
    assert parse_reward_text("0.75") == 0.75
    assert parse_reward_text("invalid") == 0.0

    cmd = build_node_trace_command("/tmp/state/olympus.db", "run-1")
    assert "olympus.db" in cmd
    assert parse_node_trace_stdout('noise\n[{"seq":1,"event_type":"craft.build_completed"}]\n') == [
        {"seq": 1, "event_type": "craft.build_completed"}
    ]

    patch_cmd = build_patch_capture_command("/app", "abc123")
    assert "abc123" in patch_cmd
    assert "ls-files --others" in patch_cmd

    assert classify_failure(
        resolved=True, status="completed", patch_lines=2, timed_out=False, infra_error=False
    ) == "passed"
    assert classify_failure(
        resolved=False, status="completed", patch_lines=0, timed_out=False, infra_error=False
    ) == "empty_patch"
    assert classify_failure(
        resolved=False, status="needs_input", patch_lines=5, timed_out=False, infra_error=False
    ) == "needs_input"
    assert classify_failure(
        resolved=False, status="timeout", patch_lines=0, timed_out=True, infra_error=False
    ) == "timeout"


def test_end_to_end_matrix_resume_and_scorecard(tmp_path: Path) -> None:
    tasks_root = tmp_path / "tasks"
    _make_task(tasks_root, "bug_1", category="debugging", with_hillclimb=True)
    source_root = _make_source_checkout(tmp_path)
    providers_file = tmp_path / "providers.json"
    providers_file.write_text('{"providers": []}\n', encoding="utf-8")
    out_dir = tmp_path / "out"

    runner = _FakeDockerRunner(
        envelope_by_workflow={
            "pstack_bugfix": {
                "run_id": "run-bugfix",
                "status": "completed",
                "message": "Fixed and verified.",
                "workflow": "pstack_bugfix",
                "token_usage": {
                    "llm_calls": 4,
                    "input_tokens": 40_000,
                    "output_tokens": 6_000,
                    "reasoning_tokens": 1_000,
                    "cache_read_tokens": 10_000,
                    "cache_write_tokens": 0,
                },
            },
            "repo_fast_patch": {
                "run_id": "run-fast",
                "status": "completed",
                "message": "Patched quickly.",
                "workflow": "repo_fast_patch",
            },
        },
        db_budget_by_workflow={
            "repo_fast_patch": [
                [
                    "hephaestus",
                    {
                        "used": 2,
                        "input_tokens": 15_000,
                        "output_tokens": 2_000,
                        "reasoning_tokens": 0,
                        "cache_read_tokens": 5_000,
                        "cache_write_tokens": 0,
                    },
                ]
            ]
        },
        reward_by_workflow={"pstack_bugfix": "1", "repo_fast_patch": "0"},
        trace_events=[
            {
                "seq": 1,
                "stage": "craft",
                "event_type": "craft.verify_recorded",
                "actor": "argus",
                "created_at": "2026-11-29T00:00:00Z",
                "summary": {"node": "verify_surface", "passed": True},
            }
        ],
    )
    options = EvalRunOptions(
        output_dir=out_dir,
        source_root=source_root,
        providers_file=providers_file,
        pricing_by_model={
            "qwen3.8-flash": ModelPricing(
                input_per_1m=0.80, output_per_1m=2.70, cached_input_per_1m=0.10, currency="CNY"
            )
        },
    )
    evaluator = DockerWorkflowEvaluator(options, cli=DockerCli(runner=runner))
    tasks = discover_tasks(tasks_root)
    arms = [
        WorkflowArmSpec(
            label="pstack_bugfix",
            workflow="pstack_bugfix",
            provider="bailian",
            model="qwen3.8-flash",
        ),
        WorkflowArmSpec(
            label="repo_fast_patch",
            workflow="repo_fast_patch",
            provider="bailian",
            model="qwen3.8-flash",
        ),
    ]

    results = asyncio.run(evaluator.run_matrix(tasks, arms, concurrency=1))
    assert len(results) == 2

    by_arm = {r.arm: r for r in results}
    assert by_arm["pstack_bugfix"].resolved is True
    assert by_arm["pstack_bugfix"].token_usage["total_tokens"] == 56_000
    assert by_arm["pstack_bugfix"].last_node == "verify_surface (craft.verify_recorded)"
    assert by_arm["pstack_bugfix"].patch_lines == 2
    assert by_arm["pstack_bugfix"].patch_files == ["foo.py"]
    assert by_arm["pstack_bugfix"].estimated_cost is not None

    assert by_arm["repo_fast_patch"].resolved is False
    assert by_arm["repo_fast_patch"].failure_category == "verifier_failed"
    assert by_arm["repo_fast_patch"].token_usage["total_tokens"] == 22_000

    # Verify read-only providers mount and container cleanup happened for both trials.
    run_calls = [c for c in runner.calls if c[1] == "run"]
    assert len(run_calls) == 2
    assert any(f"{providers_file.resolve()}:/tmp/olympus-providers.json:ro" in c for c in run_calls)
    rm_calls = [c for c in runner.calls if c[1] == "rm"]
    assert len(rm_calls) == 2

    # Resume must reuse cached results without starting new Docker containers.
    calls_before = len(runner.calls)
    resumed = asyncio.run(evaluator.run_matrix(tasks, arms, concurrency=1))
    assert len(resumed) == 2
    assert len(runner.calls) == calls_before

    json_path, md_path, scorecard = write_scorecard_artifacts(
        out_dir,
        results,
        arm_order=["pstack_bugfix", "repo_fast_patch"],
        task_order=["bug_1"],
    )
    assert json_path.is_file()
    assert md_path.is_file()
    assert scorecard["head_to_head"]["only_arm_a"] == ["bug_1"]
    assert scorecard["head_to_head"]["resolve_rate_delta"] == 1.0
    md = render_scorecard_markdown(scorecard)
    assert "## Head-to-Head (`pstack_bugfix` vs `repo_fast_patch`)" in md
    assert "## Failure Trace Slices" in md


def test_agent_timeout_recorded_cleanly_and_container_cleaned(tmp_path: Path) -> None:
    tasks_root = tmp_path / "tasks"
    _make_task(tasks_root, "slow_bug")
    source_root = _make_source_checkout(tmp_path)
    out_dir = tmp_path / "out"

    runner = _FakeDockerRunner(
        envelope_by_workflow={"pstack_bugfix": {"run_id": "", "status": "failed"}},
        reward_by_workflow={"pstack_bugfix": "0"},
        patch_by_workflow={"pstack_bugfix": ""},
        timeout_workflows={"pstack_bugfix"},
    )
    evaluator = DockerWorkflowEvaluator(
        EvalRunOptions(output_dir=out_dir, source_root=source_root),
        cli=DockerCli(runner=runner),
    )
    task = DockerBenchmarkTask.from_dir(tasks_root / "slow_bug")
    arm = WorkflowArmSpec(label="pstack_bugfix", workflow="pstack_bugfix")
    result = asyncio.run(evaluator.run_trial(task, arm))

    assert result.resolved is False
    assert result.status == "timeout"
    assert result.failure_category == "timeout"
    assert any(c[1] == "rm" for c in runner.calls)


def test_cli_dry_run_and_multi_arm_scorecard_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks_root = tmp_path / "tasks"
    _make_task(tasks_root, "t1", category="debugging")
    rc = main(
        [
            "--tasks-root",
            str(tasks_root),
            "--arm",
            "pstack_bugfix",
            "--arm",
            "repo_fast_patch",
            "--arm",
            "pstack_arena",
            "--output-dir",
            str(tmp_path / "out"),
            "--dry-run",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert [a["workflow"] for a in payload["arms"]] == [
        "pstack_bugfix",
        "repo_fast_patch",
        "pstack_arena",
    ]

    sample = [
        TrialResult(
            task_id="t1",
            category="debugging",
            arm="pstack_bugfix",
            workflow="pstack_bugfix",
            model="m",
            image="img",
            resolved=True,
            reward=1.0,
            status="completed",
            failure_category="passed",
            run_id="r1",
            setup_duration_sec=5.0,
            agent_duration_sec=30.0,
            verifier_duration_sec=4.0,
            total_duration_sec=39.0,
            token_usage={
                **zero_token_usage(),
                "total_tokens": 1000,
                "input_tokens": 800,
                "output_tokens": 200,
            },
            estimated_cost=0.01,
            cost_currency="CNY",
            patch_lines=10,
            patch_files=["a.py"],
            node_trace=[],
            last_node="verify_surface",
            failure_excerpt="",
            verifier_tail="",
            artifact_dir="/tmp/t1",
        )
    ]
    sc = summarize_scorecard(sample)
    assert sc["head_to_head"] is None
    assert sc["arm_summaries"]["pstack_bugfix"]["resolve_rate"] == 1.0
